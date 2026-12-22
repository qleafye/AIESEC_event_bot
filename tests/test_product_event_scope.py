"""Сезон и город события читаются из файла журнала, без правки строки."""
from __future__ import annotations

import asyncio
import sqlite3
import time

import pytest

from services import product_analytics as pa
from services import product_chat


@pytest.fixture(autouse=True)
def _db(tmp_path, monkeypatch):
    path = tmp_path / "scope.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE users (
            telegram_id INTEGER PRIMARY KEY,
            vk_id INTEGER,
            event_city TEXT
        );
        CREATE TABLE reg_drafts (
            telegram_id INTEGER PRIMARY KEY,
            event_city TEXT
        );
        CREATE TABLE bot_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "INSERT INTO bot_settings (key, value) VALUES ('event_season', ?)",
        ("Форум'26",),
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(pa._state, "db_path", str(path))
    return path


def _put(path, sql, params=()):
    conn = sqlite3.connect(path)
    try:
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def test_season_keeps_trusted_names():
    assert pa.season_code("Форум'26") == "Форум'26"
    assert pa.season_code("YL'26") == "YL'26"
    assert pa.season_code("YL 26") == "YL 26"
    assert pa.season_code("v1.2-final") == "v1.2-final"
    assert pa.season_code("YL_26") == "YL_26"
    assert product_chat._season("Форум'26") == "Форум'26"


def test_season_rejects_without_deleting_characters():
    assert pa.season_code("Форум'26!") is None
    assert pa.season_code(" Форум'26") is None
    assert pa.season_code("https://yl.example/s") is None
    assert pa.season_code("t.me") is None
    assert pa.season_code("desk@forum.test") is None
    assert pa.season_code("x" * 65) is None
    assert product_chat._season("YL'26 extra") == "YL'26 extra"
    assert product_chat._season("Форум'26!") is None


def test_scope_matches_user_city_and_exact_season(_db):
    _put(_db, "INSERT INTO users (telegram_id, event_city) VALUES (7, 'spb')")
    _put(
        _db,
        "INSERT INTO reg_drafts (telegram_id, event_city) VALUES (7, 'msk')",
    )
    city, season = asyncio.run(product_chat._scope_from_server("telegram", 7))
    assert (city, season) == ("spb", "Форум'26")
    city, season = asyncio.run(product_chat._scope_from_server("miniapp", "7"))
    assert (city, season) == ("spb", "Форум'26")


def test_scope_uses_draft_city_for_telegram_and_miniapp(_db):
    _put(_db, "INSERT INTO reg_drafts (telegram_id, event_city) VALUES (8, 'kzn')")
    for channel in ("telegram", "miniapp"):
        city, season = asyncio.run(product_chat._scope_from_server(channel, 8))
        assert (city, season) == ("kzn", "Форум'26")


def test_invalid_season_is_omitted_and_explicit_city_stays(_db, monkeypatch):
    _put(_db, "UPDATE bot_settings SET value = ? WHERE key = 'event_season'", ("https://bad",))
    _put(_db, "INSERT INTO users (telegram_id, event_city) VALUES (3, 'msk')")
    monkeypatch.setattr(pa, "_known_city", lambda value: value in {"spb", "msk"})
    city, season = asyncio.run(
        product_chat._scope("telegram", 3, city="spb", season=None)
    )
    assert city == "spb"
    assert season is None


def test_missing_file_is_not_created(tmp_path, monkeypatch):
    missing = tmp_path / "absent.db"
    monkeypatch.setattr(pa._state, "db_path", str(missing))
    with pytest.raises(sqlite3.Error):
        pa.read_server_scope("miniapp", 1)
    assert not missing.exists()


def test_locked_database_fails_fast(_db):
    holder = sqlite3.connect(_db)
    holder.execute("BEGIN EXCLUSIVE")
    started = time.perf_counter()
    try:
        with pytest.raises(sqlite3.OperationalError):
            pa.read_server_scope("telegram", 1)
    finally:
        holder.rollback()
        holder.close()
    assert time.perf_counter() - started < 1.0
