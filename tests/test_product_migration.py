"""Схема журнала: своя точка отката и чужая версия. Без product_analytics."""
import asyncio
import sqlite3

from config import config
from database import db


def _tables(path) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    finally:
        conn.close()
    return {row[0] for row in rows}


def _version(path) -> int | None:
    conn = sqlite3.connect(path)
    try:
        row = conn.execute(
            "SELECT version FROM analytics_schema WHERE id = 1"
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
    return None if row is None else int(row[0])


def test_future_analytics_version_is_not_overwritten(tmp_path):
    path = tmp_path / "future.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE analytics_schema ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL)"
    )
    conn.execute("INSERT INTO analytics_schema (id, version) VALUES (1, 99)")
    conn.commit()
    conn.close()

    db.ensure_analytics_schema_sync(str(path))

    assert _version(path) == 99
    assert "interaction_events" not in _tables(path)


def test_sync_ddl_failure_rolls_back_analytics_only(tmp_path, monkeypatch):
    path = tmp_path / "boom.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(
        db, "_ANALYTICS_DDL", db._ANALYTICS_DDL + ("THIS IS NOT SQL",)
    )

    db.ensure_analytics_schema_sync(str(path))

    names = _tables(path)
    assert "users" in names
    assert "analytics_schema" not in names
    assert "interaction_events" not in names
    assert _version(path) is None


def test_init_db_keeps_core_when_analytics_ddl_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "core.db"))
    monkeypatch.setattr(
        db, "_ANALYTICS_DDL", db._ANALYTICS_DDL + ("THIS IS NOT SQL",)
    )

    asyncio.run(db.init_db())

    names = _tables(config.DB_PATH)
    assert "users" in names
    assert "bot_settings" in names
    assert "analytics_schema" not in names
    assert "interaction_events" not in names
