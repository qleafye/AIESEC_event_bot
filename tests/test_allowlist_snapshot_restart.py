"""Список допуска переживает перезапуск: снимок в SQLite, не только память процесса.

Без сети и без файла учётных данных. Вкладка подменена.
"""
import asyncio
import sqlite3

import gspread
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
from handlers import registration as reg
from services.access import allowlist
from tests._dbtpl import fast_init_db


def _use_tmp_db(tmp_path):
    config.DB_PATH = str(tmp_path / "allowlist.db")


def _fresh_process():
    allowlist._allowlist = set()
    allowlist._snapshot_db = None
    allowlist._snapshot_present = False


def _snapshot_cell():
    conn = sqlite3.connect(config.DB_PATH)
    try:
        row = conn.execute(
            "SELECT usernames FROM allowlist_snapshot WHERE id = 1"
        ).fetchone()
    finally:
        conn.close()
    return None if row is None else row[0]


class _User:
    def __init__(self, uid, username):
        self.id = uid
        self.username = username


class _Msg:
    def __init__(self, uid, username):
        self.from_user = _User(uid, username)
        self.chat = type("Chat", (), {"id": uid})()
        self.texts = []

    async def answer(self, text=None, *a, **k):
        self.texts.append(text)
        return None

    async def answer_photo(self, *a, **k):
        self.texts.append("<photo>")
        return None

    async def edit_reply_markup(self, reply_markup=None):
        return None


def _state(uid):
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


def _locked(texts):
    return any("SENTINEL_FAIL" in (t or "") for t in texts)


def test_allowlist_snapshot_survives_restart(tmp_path, monkeypatch):
    _use_tmp_db(tmp_path)
    _fresh_process()
    sheet = {"mode": "fail", "rows": ["header"]}

    def fake_rows(tab_name):
        if sheet["mode"] == "fail":
            raise RuntimeError("sheet down")
        return list(sheet["rows"])

    def no_credentials(*_a, **_k):
        raise AssertionError("credentials file or network")

    monkeypatch.setattr(gspread, "service_account", no_credentials)
    monkeypatch.setattr("services.sheets.sheets._get_allowlist_rows_sync", fake_rows)

    async def shown(uid, username):
        msg = _Msg(uid, username)
        await reg.cmd_start(msg, _state(uid), bot=object(), command=None)
        return msg.texts

    async def go():
        fast_init_db()
        await db.set_setting("preselect_enabled", "on")
        await db.set_setting("preselect_fail_text", "SENTINEL_FAIL")
        await db.set_setting("preselect_link", "")

        # Снимка никогда не было, чтение падает — предотбор не запирает всех.
        _fresh_process()
        await allowlist.restore_allowlist_from_snapshot()
        await allowlist.refresh_allowlist()
        assert _snapshot_cell() is None
        assert _locked(await shown(910001, "stranger")) is False

        # Успешное чтение записывает снимок. Кто на живой вкладке — тот в списке.
        sheet["mode"] = "ok"
        sheet["rows"] = ["header", "@Kept"]
        await allowlist.refresh_allowlist()
        assert _snapshot_cell() == '["kept"]'
        assert allowlist.is_allowed("@Kept") is True
        assert allowlist.is_allowed("stranger") is False

        # Процесс как после рестарта, вкладка снова падает: работает последний снимок.
        _fresh_process()
        sheet["mode"] = "fail"
        await allowlist.restore_allowlist_from_snapshot()
        await allowlist.refresh_allowlist()
        assert _snapshot_cell() == '["kept"]'
        assert _locked(await shown(910002, "stranger")) is True
        assert _locked(await shown(910003, "Kept")) is False

        # Успешное чтение заменяет снимок, а не дописывает к старому.
        sheet["mode"] = "ok"
        sheet["rows"] = ["header", "Other"]
        await allowlist.refresh_allowlist()
        assert _snapshot_cell() == '["other"]'
        _fresh_process()
        sheet["mode"] = "fail"
        await allowlist.restore_allowlist_from_snapshot()
        await allowlist.refresh_allowlist()
        assert _locked(await shown(910004, "Kept")) is True
        assert _locked(await shown(910005, "Other")) is False

        # Пустая вкладка — успешное чтение пустого списка, не «снимка не было».
        sheet["mode"] = "ok"
        sheet["rows"] = ["header"]
        await allowlist.refresh_allowlist()
        assert _snapshot_cell() == "[]"
        _fresh_process()
        sheet["mode"] = "fail"
        await allowlist.restore_allowlist_from_snapshot()
        await allowlist.refresh_allowlist()
        assert _snapshot_cell() == "[]"
        assert _locked(await shown(910006, "Other")) is True
        assert _locked(await shown(910007, "stranger")) is True

    try:
        asyncio.run(go())
    finally:
        _fresh_process()
