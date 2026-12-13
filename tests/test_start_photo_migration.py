"""Старт переносит непустое фото из ключа start в start_photo_file_id и снимает старую строку."""
import asyncio
import sqlite3

from config import config
from database.db import init_db

_WITNESS = (("speakers", "other-photo"), ("start_text", "hello"))


def _prepare(tmp_path, name, rows):
    path = tmp_path / name
    config.DB_PATH = str(path)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE bot_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.executemany("INSERT INTO bot_settings (key, value) VALUES (?, ?)", rows)
    conn.commit()
    conn.close()
    return path


def _read(path):
    conn = sqlite3.connect(path)
    try:
        return dict(conn.execute("SELECT key, value FROM bot_settings"))
    finally:
        conn.close()


def _boot(tmp_path, name, rows):
    path = _prepare(tmp_path, name, rows)
    asyncio.run(init_db())
    return path, _read(path)


def test_both_rows_keep_current_photo(tmp_path):
    _, rows = _boot(tmp_path, "both.db", (
        ("start", "old-file"),
        ("start_photo_file_id", "current-file"),
        *_WITNESS,
    ))
    assert "start" not in rows
    assert rows["start_photo_file_id"] == "current-file"
    assert rows["speakers"] == "other-photo"
    assert rows["start_text"] == "hello"
    assert set(rows) == {"start_photo_file_id", "speakers", "start_text"}


def test_only_old_key_moves_photo(tmp_path):
    _, rows = _boot(tmp_path, "old.db", (("start", "legacy-file"), *_WITNESS))
    assert "start" not in rows
    assert rows["start_photo_file_id"] == "legacy-file"
    assert rows["speakers"] == "other-photo"
    assert rows["start_text"] == "hello"
    assert set(rows) == {"start_photo_file_id", "speakers", "start_text"}


def test_absent_keys_stay_absent(tmp_path):
    _, rows = _boot(tmp_path, "none.db", _WITNESS)
    assert "start" not in rows
    assert "start_photo_file_id" not in rows
    assert rows["speakers"] == "other-photo"
    assert rows["start_text"] == "hello"
    assert set(rows) == {"speakers", "start_text"}


def test_second_boot_after_delete_is_stable(tmp_path):
    path, once = _boot(tmp_path, "again.db", (("start", "legacy-file"), *_WITNESS))
    asyncio.run(init_db())
    twice = _read(path)
    assert once == twice
    assert "start" not in twice
    assert twice["start_photo_file_id"] == "legacy-file"

    with sqlite3.connect(path) as conn:
        conn.execute("DELETE FROM bot_settings WHERE key = 'start_photo_file_id'")
    conn.close()
    asyncio.run(init_db())
    assert "start_photo_file_id" not in _read(path)
