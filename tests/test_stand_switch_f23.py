"""F23: холодная смена учебного резерва. Синтетические файлы, живые pid не трогаем."""
from __future__ import annotations

import asyncio
import os
import sqlite3

import pytest

from config import config
from database import db


def _lease(path, delivery: str, generation: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE polling_lease ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), "
        "generation INTEGER NOT NULL, "
        "holder TEXT, "
        "holder_pid INTEGER, "
        "delivery TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO polling_lease (id, generation, holder, holder_pid, delivery) "
        "VALUES (1, ?, NULL, NULL, ?)",
        (generation, delivery),
    )
    conn.commit()
    conn.close()


def _delivery(path) -> str | None:
    return db.stand_fingerprint(str(path))["delivery"]


def _effects(path, marker, sent):
    if db.claim_polling(str(path), "bot", pid=41):
        sent.append(marker)
        return True
    return False


def test_off_and_retired_do_not_start_delivery(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "kill", lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("os.kill")
    ))
    sent = []
    off = tmp_path / "off" / "forum.db"
    retired = tmp_path / "retired" / "forum.db"
    _lease(off, "off")
    _lease(retired, "retired")
    assert _effects(off, "off", sent) is False
    assert _effects(retired, "retired", sent) is False
    assert sent == []
    assert _delivery(off) == "off"
    assert _delivery(retired) == "retired"
    assert not hasattr(db, "_pid_alive")


def test_restart_of_live_catalog_needs_no_operator(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "kill", lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("os.kill")
    ))
    path = tmp_path / "live" / "forum.db"
    _lease(path, "on")
    sent = []
    assert _effects(path, "first", sent) is True
    assert _effects(path, "restart", sent) is True
    assert sent == ["first", "restart"]
    assert _delivery(path) == "on"


def test_same_path_and_unopenable_dest_keep_source(tmp_path, monkeypatch):
    def revive_must_not_run(path):
        raise AssertionError(f"revive {path}")

    monkeypatch.setattr(db, "_revive_retired", revive_must_not_run)
    source = tmp_path / "data" / "forum.db"
    _lease(source, "on", generation=4)
    alias = source.parent / "." / "forum.db"
    with pytest.raises(RuntimeError, match="same path"):
        db.switch_polling(str(source), str(alias))
    assert _delivery(source) == "on"
    assert db.stand_fingerprint(str(source))["generation"] == 4

    missing = tmp_path / "gone" / "forum.db"
    with pytest.raises(RuntimeError, match="not openable"):
        db.switch_polling(str(source), str(missing))
    assert not missing.exists()
    assert _delivery(source) == "on"

    garbage = tmp_path / "bad.db"
    garbage.write_bytes(b"not a sqlite database")
    before = garbage.read_bytes()
    with pytest.raises(RuntimeError, match="not openable"):
        db.switch_polling(str(source), str(garbage))
    assert garbage.read_bytes() == before
    assert _delivery(source) == "on"
    assert db.stand_fingerprint(str(source))["generation"] == 4


def test_repeat_switch_reports_state_without_writing(tmp_path):
    source = tmp_path / "data" / "forum.db"
    dest = tmp_path / "copy" / "forum.db"
    _lease(source, "on")
    _lease(dest, "off")
    first = db.switch_polling(str(source), str(dest))
    assert first["changed"] is True
    assert first["generation"] == 2
    source_bytes = source.read_bytes()
    dest_bytes = dest.read_bytes()
    second = db.switch_polling(str(source), str(dest))
    assert second == {
        "generation": 2,
        "source_delivery": "retired",
        "dest_delivery": "on",
        "changed": False,
    }
    assert source.read_bytes() == source_bytes
    assert dest.read_bytes() == dest_bytes


def test_failed_second_commit_revives_source(tmp_path, monkeypatch):
    source = tmp_path / "data" / "forum.db"
    dest = tmp_path / "copy" / "forum.db"
    _lease(source, "on", generation=3)
    _lease(dest, "off")
    real = db._sync_connect
    calls = {"n": 0}

    def wrapped(path):
        calls["n"] += 1
        if calls["n"] == 2:
            raise sqlite3.OperationalError("dest closed")
        return real(path)

    monkeypatch.setattr(db, "_sync_connect", wrapped)
    with pytest.raises(sqlite3.OperationalError, match="dest closed"):
        db.switch_polling(str(source), str(dest))
    assert _delivery(source) == "on"
    assert _delivery(dest) == "off"


def test_interrupted_gap_resumes_exactly_one_side(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "kill", lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("os.kill")
    ))
    source = tmp_path / "data" / "forum.db"
    dest = tmp_path / "copy" / "forum.db"
    _lease(source, "retired", generation=1)
    _lease(dest, "off", generation=1)
    with pytest.raises(RuntimeError, match="switch interrupted"):
        db.switch_polling(str(source), str(dest))
    assert _delivery(source) == "retired"
    assert _delivery(dest) == "off"

    kept = db.resume_interrupted_polling(str(source), str(dest), "source")
    assert kept == {
        "generation": 1,
        "source_delivery": "on",
        "dest_delivery": "off",
        "changed": True,
    }
    again = db.resume_interrupted_polling(str(source), str(dest), "source")
    assert again["changed"] is False
    assert again["source_delivery"] == "on"
    sent = []
    assert _effects(source, "old", sent) is True
    assert _effects(dest, "new", sent) is False
    assert sent == ["old"]

    _lease(source, "retired", generation=1)
    _lease(dest, "off", generation=1)
    finished = db.resume_interrupted_polling(str(source), str(dest), "destination")
    assert finished == {
        "generation": 2,
        "source_delivery": "retired",
        "dest_delivery": "on",
        "changed": True,
    }
    repeated = db.resume_interrupted_polling(str(source), str(dest), "destination")
    assert repeated["changed"] is False
    assert repeated["generation"] == 2
    sent.clear()
    assert _effects(source, "old", sent) is False
    assert _effects(dest, "new", sent) is True
    assert _delivery(source) == "retired"

    with pytest.raises(RuntimeError, match="refuse keep=source"):
        db.resume_interrupted_polling(str(source), str(dest), "source")
    assert _delivery(source) == "retired"
    assert _delivery(dest) == "on"


def test_standby_startup_stops_before_external_effects(tmp_path, monkeypatch):
    import main

    external = []

    class Boom:
        def __init__(self, *args, **kwargs):
            external.append("bot")
            raise AssertionError("bot constructed")

    async def sheets(*args, **kwargs):
        external.append("sheets")

    monkeypatch.setattr(main, "_configure_logging", lambda: None)
    monkeypatch.setattr(main, "_spawn", lambda coro: external.append("spawn"))
    monkeypatch.setattr(main, "Bot", Boom)
    monkeypatch.setattr(main, "ensure_sheet_header", sheets)
    old = config.DB_PATH
    try:
        for delivery in ("off", "retired"):
            external.clear()
            path = tmp_path / delivery / "forum.db"
            _lease(path, delivery)
            config.DB_PATH = str(path)
            asyncio.run(main.main())
            assert external == []
            assert _delivery(path) == delivery
    finally:
        config.DB_PATH = old
