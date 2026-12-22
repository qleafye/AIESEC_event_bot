"""Писатель журнала: простой, остановка, потерянные строки, источник процесса."""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone

from config import config
from services import product_analytics as pa
from tests.product_analytics_fixtures import (
    CITY,
    EVENT_CODE,
    ROLE_PARTICIPANT,
    SEASON,
    TEST_HMAC_KEY,
    UI_VERSION,
    open_analytics_db,
)


def _attributes(event_id: str) -> dict:
    return {
        "role": ROLE_PARTICIPANT,
        "channel": "telegram",
        "entry_type": "command",
        "step": "start",
        "goal": "registration",
        "outcome": "started",
        "ui_version": UI_VERSION,
        "method_version": pa.METHOD_VERSION,
        "event_code": EVENT_CODE,
        "city": CITY,
        "season": SEASON,
        "occurred_at": "2026-03-20T09:00:00Z",
        "received_at": "2026-03-20T09:00:01Z",
        "event_id": event_id,
        "session_id": "sess-writer",
        "flow_id": "flow-writer",
    }


def _setup(path, **kwargs):
    open_analytics_db(str(path))
    pa.reset_for_tests()
    options = {
        "enabled": True,
        "hmac_key": TEST_HMAC_KEY,
        "db_path": str(path),
        "queue_max": 8,
        "write_timeout": 0.2,
    }
    options.update(kwargs)
    pa.configure(**options)


def _event_ids(path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return [row[0] for row in conn.execute(
            "SELECT event_id FROM interaction_events ORDER BY event_id"
        )]
    finally:
        conn.close()


def _loss_rows(path) -> list[tuple]:
    conn = sqlite3.connect(path)
    try:
        return list(conn.execute(
            "SELECT source, reason, started_at, ended_at, rows_lost "
            "FROM analytics_loss ORDER BY id"
        ))
    finally:
        conn.close()


def test_emit_then_shutdown_persists(tmp_path, monkeypatch):
    path = tmp_path / "life.db"
    monkeypatch.setattr(config, "DB_PATH", str(path))
    _setup(path)
    started = time.perf_counter()
    pa.record_for_actor(_attributes("evt-life-0001"), channel="telegram", raw_id="tg-1")
    pa.shutdown_producer(timeout=2)
    assert time.perf_counter() - started < 2
    assert _event_ids(path) == ["evt-life-0001"]


def test_locked_database_recovers(tmp_path, monkeypatch):
    path = tmp_path / "lock.db"
    monkeypatch.setattr(config, "DB_PATH", str(path))
    _setup(path, write_timeout=0.3)
    locker = sqlite3.connect(path, timeout=0.1)
    locker.execute("BEGIN EXCLUSIVE")
    try:
        started = time.perf_counter()
        pa.record_for_actor(_attributes("evt-lock-0001"), channel="telegram", raw_id="tg-1")
        assert time.perf_counter() - started < 0.3
    finally:
        locker.rollback()
        locker.close()
    assert pa.flush(timeout=3)
    assert _event_ids(path) == ["evt-lock-0001"]
    assert [row for row in _loss_rows(path) if row[1] == "write_failure"] == []


def test_shutdown_does_not_unlock_hold_writes(tmp_path, monkeypatch):
    path = tmp_path / "hold.db"
    monkeypatch.setattr(config, "DB_PATH", str(path))
    _setup(path, queue_max=2)
    pa.hold_writes()
    try:
        for index in range(4):
            pa.record_for_actor(
                _attributes(f"evt-hold-{index:04d}"),
                channel="telegram",
                raw_id="tg-1",
            )
        assert pa.loss_count() == 2
        pa.shutdown_producer(timeout=0.3)
        stolen = pa._state.lock.acquire(blocking=False)
        assert stolen is False
    finally:
        pa.resume_writes()


def test_loss_rows_visible_after_restart(tmp_path, monkeypatch):
    path = tmp_path / "loss.db"
    monkeypatch.setattr(config, "DB_PATH", str(path))
    _setup(path, queue_max=2)
    pa.hold_writes()
    try:
        for index in range(4):
            pa.record_for_actor(
                _attributes(f"evt-gap-{index:04d}"),
                channel="telegram",
                raw_id="tg-1",
            )
        assert pa.loss_count() == 2
    finally:
        pa.resume_writes()
    assert pa.flush(timeout=2)
    pa.shutdown_producer(timeout=1)
    pa.reset_for_tests()
    rows = [row for row in _loss_rows(path) if row[1] == "overflow"]
    assert len(rows) == 1
    assert rows[0][0] == "bot"
    assert rows[0][4] == 2
    assert rows[0][2] <= rows[0][3]


def test_write_failure_counts_rows_and_survives_restart(tmp_path, monkeypatch):
    path = tmp_path / "fail.db"
    monkeypatch.setattr(config, "DB_PATH", str(path))
    _setup(path)

    def explode(db_path, rows, timeout):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(pa, "_write_batch", explode)
    pa.record_for_actor(_attributes("evt-fail-0001"), channel="telegram", raw_id="tg-1")
    pa.record_for_actor(_attributes("evt-fail-0002"), channel="telegram", raw_id="tg-2")
    pa.shutdown_producer(timeout=2)
    pa.reset_for_tests()
    failed = [row for row in _loss_rows(path) if row[1] == "write_failure"]
    assert failed
    assert sum(row[4] for row in failed) == 2
    assert _event_ids(path) == []


def test_missing_key_and_newer_schema_stay_disabled(tmp_path, monkeypatch):
    path = tmp_path / "schema.db"
    monkeypatch.setattr(config, "DB_PATH", str(path))
    open_analytics_db(str(path))
    pa.reset_for_tests()
    pa.configure(enabled=True, hmac_key=None, db_path=str(path), source="bot")
    assert pa._state.enabled is False
    pa.record_for_actor(_attributes("evt-nokey-0001"), channel="telegram", raw_id="tg-1")
    pa.shutdown_producer(timeout=0.5)
    assert _event_ids(path) == []

    conn = sqlite3.connect(path)
    try:
        conn.execute("UPDATE analytics_schema SET version = 99 WHERE id = 1")
        conn.commit()
    finally:
        conn.close()
    pa.configure(enabled=True, hmac_key=TEST_HMAC_KEY, db_path=str(path))
    assert pa._state.enabled is False
    pa.set_enabled(True)
    assert pa._state.enabled is False
    pa.record_for_actor(_attributes("evt-newschema-01"), channel="telegram", raw_id="tg-1")
    pa.shutdown_producer(timeout=0.5)
    assert _event_ids(path) == []


def test_switch_windows_stay_distinct_per_source(tmp_path, monkeypatch):
    path = tmp_path / "switch.db"
    monkeypatch.setattr(config, "DB_PATH", str(path))
    open_analytics_db(str(path))
    pa.reset_for_tests()
    bot_on = datetime(2026, 3, 1, 8, 0, tzinfo=timezone.utc)
    bot_off = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
    app_on = datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc)
    pa.configure(
        enabled=True, hmac_key=TEST_HMAC_KEY, db_path=str(path), source="bot",
    )
    pa.set_enabled(False, at=bot_off)
    pa.configure(
        enabled=True, hmac_key=TEST_HMAC_KEY, db_path=str(path), source="miniapp",
    )
    pa.set_enabled(True, at=app_on)
    switches = [row for row in _loss_rows(path) if row[1] in {"enabled", "disabled"}]
    by_source: dict[str, list] = {"bot": [], "miniapp": []}
    for row in switches:
        by_source[row[0]].append(row)
    assert {row[1] for row in by_source["bot"]} >= {"enabled", "disabled"}
    assert {row[1] for row in by_source["miniapp"]} == {"enabled"}
    bot_disabled = [row for row in by_source["bot"] if row[1] == "disabled"]
    assert bot_disabled[0][2] == "2026-03-01T12:00:00Z"
    assert all(row[2] != bot_off.strftime("%Y-%m-%dT%H:%M:%SZ") or row[0] == "bot" for row in switches)
    pa.shutdown_producer(timeout=0.5)
    assert bot_on.tzinfo is not None


def test_old_writer_does_not_take_the_new_queue(tmp_path, monkeypatch):
    first = tmp_path / "a.db"
    second = tmp_path / "b.db"
    monkeypatch.setattr(config, "DB_PATH", str(first))
    open_analytics_db(str(first))
    open_analytics_db(str(second))
    pa.reset_for_tests()
    original = pa._write_batch
    entered = []

    def slow(db_path, rows, timeout):
        entered.append(db_path)
        time.sleep(1.0)
        original(db_path, rows, timeout)

    monkeypatch.setattr(pa, "_write_batch", slow)
    pa.configure(enabled=True, hmac_key=TEST_HMAC_KEY, db_path=str(first), source="bot")
    old = pa._state.thread
    pa.record_for_actor(_attributes("evt-old-00001"), channel="telegram", raw_id="tg-1")
    deadline = time.perf_counter() + 1
    while not entered and time.perf_counter() < deadline:
        time.sleep(0.01)
    pa.shutdown_producer(timeout=0.05)
    assert old is not None and old.is_alive()
    pa.configure(enabled=True, hmac_key=TEST_HMAC_KEY, db_path=str(second), source="miniapp")
    pa.record_for_actor(_attributes("evt-new-00001"), channel="telegram", raw_id="tg-2")
    assert pa.flush(timeout=2)
    old.join(3)
    assert not old.is_alive()
    assert pa._state.thread is not old
    assert _event_ids(second) == ["evt-new-00001"]
    assert "evt-new-00001" not in _event_ids(first)
    pa.shutdown_producer(timeout=1)


def test_overflow_note_does_not_wait_on_paused_loss_write(tmp_path, monkeypatch):
    import threading

    path = tmp_path / "pause.db"
    monkeypatch.setattr(config, "DB_PATH", str(path))
    _setup(path)
    job = pa._state.job
    assert job is not None
    pa._note_loss(job, "overflow", 1)
    locker = sqlite3.connect(path, timeout=0.1)
    locker.execute("BEGIN EXCLUSIVE")
    gate = threading.Event()
    real_connect = sqlite3.connect

    class _Paused(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            if isinstance(sql, str) and "INTO analytics_loss" in sql:
                gate.set()
            return super().execute(sql, parameters)

    def connect(db_path, timeout=5.0, **kwargs):
        return real_connect(db_path, timeout=2, factory=_Paused, **kwargs)

    monkeypatch.setattr(pa.sqlite3, "connect", connect)
    try:
        worker = threading.Thread(target=pa._persist_losses, args=(job,))
        worker.start()
        assert gate.wait(1)
        time.sleep(0.05)
        started = time.perf_counter()
        pa._note_loss(job, "overflow", 3)
        elapsed = time.perf_counter() - started
        locker.rollback()
        worker.join(2)
    finally:
        locker.close()
    assert elapsed < 0.05
    assert not worker.is_alive()
    monkeypatch.setattr(pa.sqlite3, "connect", real_connect)
    pa._persist_losses(job)
    rows = [row for row in _loss_rows(path) if row[1] == "overflow"]
    assert sum(row[4] for row in rows) == 4
    pa.shutdown_producer(timeout=1)


def test_rolled_back_loss_insert_does_not_keep_rowid(tmp_path, monkeypatch):
    path = tmp_path / "rollback.db"
    monkeypatch.setattr(config, "DB_PATH", str(path))
    _setup(path)
    job = pa._state.job
    assert job is not None
    pa._note_loss(job, "overflow", 2)
    real_connect = sqlite3.connect

    class _Rollback(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            if isinstance(sql, str) and "INTO analytics_loss" in sql:
                super().execute(sql, parameters)
                raise sqlite3.OperationalError("forced rollback")
            return super().execute(sql, parameters)

    def connect(db_path, timeout=5.0, **kwargs):
        return real_connect(db_path, timeout=timeout, factory=_Rollback, **kwargs)

    monkeypatch.setattr(pa.sqlite3, "connect", connect)
    pa._persist_losses(job)
    gap = next(iter(job.gaps.values()))
    assert gap["id"] is None
    assert gap["dirty"] is True
    assert [row for row in _loss_rows(path) if row[1] == "overflow"] == []
    pa.shutdown_producer(timeout=1)
