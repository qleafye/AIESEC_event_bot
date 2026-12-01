"""Резерв стенда: снимок backup API, второй каталог, одна доставка.

Секреты в тесте вымышленные. Отпечаток сравнивает счётчики, не тексты анкет.
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

import pytest
from aiogram.fsm.storage.base import StorageKey

from config import config
from database import db
from database.fsm_storage import SqliteStorage


def _run(coro):
    return asyncio.run(coro)


def _data_part(fingerprint: dict) -> dict:
    return {
        key: fingerprint[key]
        for key in (
            "statuses", "coins_sum", "staff_by_city",
            "pending_broadcasts", "fsm_rows", "jobs",
        )
    }


def _seed(source):
    source.mkdir()
    config.DB_PATH = str(source / "forum.db")
    _run(db.init_db())
    conn = sqlite3.connect(config.DB_PATH)
    conn.execute(
        "INSERT INTO users (telegram_id, full_name, status, event_city, registration_date) "
        "VALUES (1001, 'Синтетика СПб', 'approved', 'spb', '2026-01-01 00:00:00')"
    )
    conn.execute(
        "INSERT INTO users (telegram_id, full_name, status, event_city, registration_date) "
        "VALUES (1002, 'Синтетика МСК', 'pending', 'msk', '2026-01-01 00:00:00')"
    )
    conn.executemany(
        "INSERT INTO coins (user_id, delta, reason, changed_by, timestamp) "
        "VALUES (?, ?, 'synthetic', 1, '2026-01-01 00:00:00')",
        [(1001, 10), (1001, 5), (1002, 3)],
    )
    conn.execute(
        "INSERT INTO staff (telegram_id, role, added_by, added_at, city) "
        "VALUES (501, 'reg_manager', 1, '2026-01-01 00:00:00', 'spb')"
    )
    conn.execute(
        "INSERT INTO staff (telegram_id, role, added_by, added_at, city) "
        "VALUES (502, 'reg_manager', 1, '2026-01-01 00:00:00', 'msk')"
    )
    conn.execute(
        "INSERT INTO scheduled_broadcasts (text, scheduled_at, status, created_by, created_at) "
        "VALUES ('SYN', '2027-03-12 09:00:00', 'pending', 1, '2026-01-01 00:00:00')"
    )
    conn.commit()
    conn.close()
    jobs = sqlite3.connect(source / "jobs.sqlite")
    jobs.execute(
        "CREATE TABLE apscheduler_jobs ("
        "id VARCHAR(191) PRIMARY KEY, next_run_time FLOAT, job_state BLOB NOT NULL)"
    )
    jobs.execute(
        "INSERT INTO apscheduler_jobs (id, next_run_time, job_state) VALUES ('syn-job', 1, ?)",
        (b"synthetic-pending",),
    )
    jobs.commit()
    jobs.close()

    async def fsm():
        storage = SqliteStorage(config.DB_PATH)
        await storage.set_data(
            StorageKey(bot_id=1, chat_id=1001, user_id=1001, destiny="default"),
            {"marker": "syn"},
        )
        await storage.close()

    _run(fsm())


def test_inventory_lists_compose_files_and_keeps_secrets_out():
    names = [item[0] for item in db.STAND_FILES]
    assert "data/forum.db" in names
    assert "data/jobs.sqlite" in names
    assert ".env" in names and "google_credentials.json" in names
    secret_rows = [item for item in db.STAND_FILES if item[1] == "secret"]
    assert secret_rows
    assert all("не копировать" in item[2] for item in secret_rows)


def test_second_operator_restores_copy_and_old_stand_loses_delivery(tmp_path, capsys):
    source = tmp_path / "data"
    _seed(source)
    (source / ".env").write_text("BOT_TOKEN=synthetic-not-a-token\n", encoding="utf-8")
    (source / "google_credentials.json").write_text("SECRET-MARKER", encoding="utf-8")
    (source / "resources").mkdir()
    (source / "resources" / "program.jpg").write_bytes(b"jpg")
    (source / "logs").mkdir()
    (source / "logs" / "bot.log").write_text("log", encoding="utf-8")

    busy = sqlite3.connect(source / "forum.db")
    busy.execute("BEGIN")
    busy.execute(
        "INSERT INTO users (telegram_id, full_name, status, registration_date) "
        "VALUES (909009, 'Незакоммичено', 'approved', '2026-01-01 00:00:00')"
    )

    backup_dir = tmp_path / "reserve"
    report = db.backup_stand(str(source), str(backup_dir))
    busy.rollback()
    busy.close()

    assert report["forum_integrity"] == "ok"
    assert report["jobs_integrity"] == "ok"
    assert report["secrets"] == "не копировались"
    names = {path.name for path in backup_dir.iterdir()}
    assert names <= {"forum.db", "jobs.sqlite"}
    blob = (backup_dir / "forum.db").read_bytes()
    assert b"SECRET-MARKER" not in blob
    assert b"synthetic-not-a-token" not in blob
    copied = sqlite3.connect(backup_dir / "forum.db")
    leaked = copied.execute("SELECT 1 FROM users WHERE telegram_id = 909009").fetchone()
    copied.close()
    assert leaked is None

    before = _data_part(db.stand_fingerprint(str(source / "forum.db"), str(source / "jobs.sqlite")))

    # Второму оператору виден только каталог резерва.
    restored = db.restore_stand(str(backup_dir), str(tmp_path / "stand-restored" / "data"))
    assert restored["forum_integrity"] == "ok"
    dest_db = tmp_path / "stand-restored" / "data" / "forum.db"
    config.DB_PATH = str(dest_db)
    _run(db.init_db())
    _run(db.init_db())
    after = db.stand_fingerprint(str(dest_db), str(tmp_path / "stand-restored" / "data" / "jobs.sqlite"))
    assert after["delivery"] == "off"
    assert _data_part(after) == before
    assert db.integrity_check(str(dest_db)) == "ok"

    conn = sqlite3.connect(dest_db)
    city = conn.execute("SELECT city FROM staff WHERE role = 'reg_manager' AND city = 'spb'").fetchone()
    other = conn.execute(
        "SELECT COUNT(*) FROM staff WHERE role = 'reg_manager' AND city = 'msk'"
    ).fetchone()
    conn.close()
    assert city[0] == "spb"
    assert other[0] == 1

    switched = db.switch_polling(str(source / "forum.db"), str(dest_db))
    assert switched == {
        "generation": 2,
        "source_delivery": "retired",
        "dest_delivery": "on",
        "changed": True,
    }
    source_after = db.stand_fingerprint(str(source / "forum.db"), str(source / "jobs.sqlite"))
    dest_after = db.stand_fingerprint(
        str(dest_db), str(tmp_path / "stand-restored" / "data" / "jobs.sqlite"),
    )
    assert source_after["delivery"] == "retired"
    assert dest_after["delivery"] == "on"
    assert _data_part(source_after) == before
    assert _data_part(dest_after) == before
    sent = []

    def deliver(path, instance, marker):
        if db.claim_polling(path, instance, pid=1):
            sent.append(marker)
            return True
        return False

    assert deliver(str(source / "forum.db"), "old", "old") is False
    assert deliver(str(dest_db), "new", "new") is True
    assert deliver(str(dest_db), "new", "restart") is True
    assert deliver(str(source / "forum.db"), "old-again", "old-again") is False
    assert sent == ["new", "restart"]

    print(
        f"COPY_FORUM_S={report['forum_seconds']:.6f} "
        f"FILE_RESTORE_S={restored['seconds']:.6f}"
    )
    captured = capsys.readouterr()
    assert "COPY_FORUM_S=" in captured.out
    assert "FILE_RESTORE_S=" in captured.out


def test_failed_switch_keeps_the_live_stand(tmp_path):
    source = tmp_path / "data"
    _seed(source)
    other = tmp_path / "not-standby"
    other.mkdir()
    (other / "forum.db").write_bytes((source / "forum.db").read_bytes())
    try:
        db.switch_polling(str(source / "forum.db"), str(other / "forum.db"))
    except RuntimeError as exc:
        assert "standby" in str(exc)
    else:
        raise AssertionError("переключение приняло каталог, который уже доставляет")
    assert db.stand_fingerprint(str(source / "forum.db"))["delivery"] == "on"
    assert db.claim_polling(str(source / "forum.db"), "still-live", pid=1)


def test_repeat_init_keeps_status_and_coin_sum_on_old_schema(tmp_path):
    path = tmp_path / "old.db"
    config.DB_PATH = str(path)
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE users (telegram_id INTEGER PRIMARY KEY, full_name TEXT, status TEXT)"
    )
    conn.execute(
        "INSERT INTO users (telegram_id, full_name, status) VALUES (77, 'Старая схема', 'pending')"
    )
    conn.execute(
        "CREATE TABLE coins (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, "
        "delta INTEGER NOT NULL, reason TEXT, changed_by INTEGER, timestamp TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO coins (user_id, delta, reason, changed_by, timestamp) "
        "VALUES (77, 4, 'synthetic', 1, '2026-01-01 00:00:00')"
    )
    conn.execute(
        "INSERT INTO coins (user_id, delta, reason, changed_by, timestamp) "
        "VALUES (77, 6, 'synthetic', 1, '2026-01-01 00:00:00')"
    )
    conn.commit()
    conn.close()
    _run(db.init_db())
    _run(db.init_db())
    finger = db.stand_fingerprint(str(path))
    assert finger["statuses"].get("pending") == 1
    assert finger["coins_sum"] == 10
    assert db.integrity_check(str(path)) == "ok"


def _tree_bytes(root: Path) -> dict[str, bytes]:
    found = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            found[str(path.relative_to(root))] = path.read_bytes()
    return found


def _staff_rows(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            "SELECT role, city FROM staff ORDER BY city, role"
        ).fetchall()
    finally:
        conn.close()


def test_same_or_nonempty_path_does_not_change_source(tmp_path):
    source = tmp_path / "data"
    _seed(source)
    staff = _staff_rows(source / "forum.db")
    assert staff == [("reg_manager", "msk"), ("reg_manager", "spb")]
    before = _tree_bytes(source)

    with pytest.raises(ValueError, match="совпадает"):
        db.backup_stand(str(source), str(source))
    with pytest.raises(ValueError, match="совпадает"):
        db.backup_stand(str(source), str(source / "."))
    assert _tree_bytes(source) == before
    assert _staff_rows(source / "forum.db") == staff

    occupied = tmp_path / "reserve-old"
    occupied.mkdir()
    old = sqlite3.connect(occupied / "jobs.sqlite")
    old.execute(
        "CREATE TABLE apscheduler_jobs ("
        "id VARCHAR(191) PRIMARY KEY, next_run_time FLOAT, job_state BLOB NOT NULL)"
    )
    old.execute(
        "INSERT INTO apscheduler_jobs (id, next_run_time, job_state) VALUES ('old-job', 9, ?)",
        (b"stale-job",),
    )
    old.commit()
    old.close()
    occupied_before = _tree_bytes(occupied)
    with pytest.raises(ValueError, match="не пуст"):
        db.backup_stand(str(source), str(occupied))
    assert _tree_bytes(source) == before
    assert _tree_bytes(occupied) == occupied_before
    assert _staff_rows(source / "forum.db") == staff

    ready = tmp_path / "reserve"
    db.backup_stand(str(source), str(ready))
    source_after = _tree_bytes(source)
    ready_before = _tree_bytes(ready)
    with pytest.raises(ValueError, match="совпадает"):
        db.restore_stand(str(ready), str(ready))
    with pytest.raises(ValueError, match="не пуст"):
        db.backup_stand(str(source), str(ready))
    assert _tree_bytes(ready) == ready_before
    assert _tree_bytes(source) == source_after


def test_restore_does_not_take_old_jobs(tmp_path):
    source = tmp_path / "data"
    _seed(source)
    previous = tmp_path / "reserve-previous"
    db.backup_stand(str(source), str(previous))
    assert (previous / "jobs.sqlite").is_file()

    (source / "jobs.sqlite").unlink()
    conn = sqlite3.connect(source / "forum.db")
    conn.execute(
        "INSERT INTO users (telegram_id, full_name, status, event_city, registration_date) "
        "VALUES (3001, 'После старых заданий', 'approved', 'spb', '2026-01-02 00:00:00')"
    )
    conn.commit()
    conn.close()
    source_bytes = _tree_bytes(source)
    previous_bytes = _tree_bytes(previous)
    with pytest.raises(ValueError, match="не пуст"):
        db.backup_stand(str(source), str(previous))
    assert _tree_bytes(source) == source_bytes
    assert _tree_bytes(previous) == previous_bytes

    fresh = tmp_path / "reserve-fresh"
    fresh.mkdir()
    report = db.backup_stand(str(source), str(fresh))
    assert report["jobs_seconds"] is None
    assert report["jobs_integrity"] is None
    assert {path.name for path in fresh.iterdir()} == {"forum.db"}
    assert report["fingerprint"]["jobs"] == 0
    assert report["fingerprint"]["staff_by_city"] == {"spb": 1, "msk": 1}

    planted = tmp_path / "planted"
    planted.mkdir()
    old = sqlite3.connect(planted / "jobs.sqlite")
    old.execute(
        "CREATE TABLE apscheduler_jobs ("
        "id VARCHAR(191) PRIMARY KEY, next_run_time FLOAT, job_state BLOB NOT NULL)"
    )
    old.execute(
        "INSERT INTO apscheduler_jobs (id, next_run_time, job_state) VALUES ('old-job', 4, ?)",
        (b"stale-job",),
    )
    old.commit()
    old.close()
    planted_bytes = _tree_bytes(planted)
    fresh_bytes = _tree_bytes(fresh)
    with pytest.raises(ValueError, match="не пуст"):
        db.restore_stand(str(fresh), str(planted))
    assert _tree_bytes(planted) == planted_bytes
    assert _tree_bytes(fresh) == fresh_bytes
    assert not (planted / "forum.db").exists()

    restored = tmp_path / "restored"
    result = db.restore_stand(str(fresh), str(restored))
    assert result["forum_integrity"] == "ok"
    assert result["fingerprint"]["jobs"] == 0
    assert not (restored / "jobs.sqlite").exists()
    conn = sqlite3.connect(restored / "forum.db")
    city = conn.execute(
        "SELECT event_city FROM users WHERE telegram_id = 3001"
    ).fetchone()
    conn.close()
    assert city[0] == "spb"
    jobs = sqlite3.connect(previous / "jobs.sqlite")
    previous_job = jobs.execute("SELECT id FROM apscheduler_jobs").fetchone()[0]
    jobs.close()
    assert previous_job == "syn-job"


def test_failed_copy_is_not_a_snapshot(tmp_path, monkeypatch):
    source = tmp_path / "data"
    _seed(source)
    jobs_before = (source / "jobs.sqlite").read_bytes()
    calls = {"n": 0}
    real = db.backup_sqlite

    def flaky(src, dest):
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("synthetic fail after forum")
        return real(src, dest)

    monkeypatch.setattr(db, "backup_sqlite", flaky)
    dest = tmp_path / "reserve"
    with pytest.raises(RuntimeError, match="synthetic fail after forum"):
        db.backup_stand(str(source), str(dest))
    assert calls["n"] == 2
    assert not dest.exists()
    assert not any(path.name.endswith(".partial") for path in tmp_path.iterdir())
    assert (source / "jobs.sqlite").read_bytes() == jobs_before
    with pytest.raises(FileNotFoundError):
        db.restore_stand(str(dest), str(tmp_path / "restored"))
    assert db.stand_fingerprint(str(source / "forum.db"))["delivery"] == "on"

    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "forum.db").write_bytes((source / "forum.db").read_bytes())
    (broken / ".incomplete").write_text("incomplete\n", encoding="utf-8")
    (broken / "jobs.sqlite").write_bytes(jobs_before)
    broken_before = _tree_bytes(broken)
    target = tmp_path / "from-broken"
    with pytest.raises(RuntimeError, match="не готов"):
        db.restore_stand(str(broken), str(target))
    assert not target.exists()
    assert _tree_bytes(broken) == broken_before


def test_bad_integrity_is_not_published(tmp_path, monkeypatch):
    source = tmp_path / "data"
    _seed(source)
    monkeypatch.setattr(db, "integrity_check", lambda path: "broken")
    dest = tmp_path / "reserve"
    with pytest.raises(RuntimeError, match="не готов"):
        db.backup_stand(str(source), str(dest))
    assert not dest.exists()
    assert not any(path.name.endswith(".partial") for path in tmp_path.iterdir())
    with pytest.raises(FileNotFoundError):
        db.restore_stand(str(dest), str(tmp_path / "restored"))


def test_snapshot_age_is_separate_from_copy_time(tmp_path, capsys):
    source = tmp_path / "data"
    _seed(source)
    conn = sqlite3.connect(source / "forum.db")
    conn.execute(
        "INSERT INTO users (telegram_id, full_name, status, event_city, registration_date) "
        "VALUES (3101, 'seq-before', 'approved', 'spb', '2026-01-03 00:00:00')"
    )
    conn.commit()
    conn.close()

    backup = tmp_path / "reserve"
    report = db.backup_stand(str(source), str(backup))
    backed_up = time.monotonic()
    time.sleep(0.5)
    conn = sqlite3.connect(source / "forum.db")
    conn.execute(
        "INSERT INTO users (telegram_id, full_name, status, event_city, registration_date) "
        "VALUES (3102, 'seq-after', 'pending', 'msk', '2026-01-03 00:00:01')"
    )
    conn.commit()
    conn.close()
    jobs = sqlite3.connect(source / "jobs.sqlite")
    jobs.execute(
        "INSERT INTO apscheduler_jobs (id, next_run_time, job_state) VALUES ('seq-after', 2, ?)",
        (b"after-snapshot",),
    )
    jobs.commit()
    jobs.close()
    failed_at = time.monotonic()
    age = failed_at - backed_up

    restored_dir = tmp_path / "restored"
    restored = db.restore_stand(str(backup), str(restored_dir))
    conn = sqlite3.connect(restored_dir / "forum.db")
    kept = conn.execute("SELECT event_city FROM users WHERE telegram_id = 3101").fetchone()
    lost = conn.execute("SELECT 1 FROM users WHERE telegram_id = 3102").fetchone()
    conn.close()
    jobs = sqlite3.connect(restored_dir / "jobs.sqlite")
    job_ids = [row[0] for row in jobs.execute("SELECT id FROM apscheduler_jobs ORDER BY id")]
    jobs.close()
    assert kept[0] == "spb"
    assert lost is None
    assert job_ids == ["syn-job"]
    assert age >= 0.4
    copy_forum = report["forum_seconds"]
    copy_jobs = report["jobs_seconds"]
    assert copy_forum > 0
    assert copy_jobs > 0
    assert restored["seconds"] > 0
    print(
        f"COPY_FORUM_S={copy_forum:.6f} COPY_JOBS_S={copy_jobs:.6f} "
        f"SNAPSHOT_AGE_AT_FAILURE_S={age:.6f} FILE_RESTORE_S={restored['seconds']:.6f} "
        f"KEPT_USER=3101 LOST_USER=3102 LOST_JOB=seq-after SERVICE_RTO=not_measured"
    )
    captured = capsys.readouterr()
    assert "COPY_FORUM_S=" in captured.out
    assert "SNAPSHOT_AGE_AT_FAILURE_S=" in captured.out
    assert "SERVICE_RTO=not_measured" in captured.out
    assert "RPO" not in captured.out
