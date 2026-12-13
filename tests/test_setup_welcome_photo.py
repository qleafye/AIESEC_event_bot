"""Фото приветствия: Mini App отдаёт логический ключ `start`, в bot_settings лежит
`start_photo_file_id`. Старый ключ `start` читается, пока физического нет, и снимается
при сбросе. Другие фото и файлы пишутся своими ключами реестра.

Харнесс API — `tests/test_miniapp_setup_wizard_260915.py`.
"""
from __future__ import annotations

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from database import db as bot_db
from miniapp.deps import Principal
from miniapp.routers.files import can_read_file

from tests.test_miniapp_setup_wizard_260915 import (
    ADMIN_ID,
    _all_items,
    _all_resp,
    _hdr,
    _run,
    _set,
    _setup,
    _setup_resp,
    _step,
)

PHYS = "AgACAgIAAxkBAAIwelcomePhys1"
LEGACY = "AgACAgIAAxkBAAIwelcomeOld01"
NEW = "AgACAgIAAxkBAAIwelcomeNew001"
OTHER = "AgACAgIAAxkBAAIwelcomeNope01"
PROGRAM = "AgACAgIAAxkBAAIprogramPhoto1"
FILE_KEY = "start_photo_file_id"


def _raw(key):
    return _run(bot_db.get_setting(key))


def _batch(client, changes, *, base=None, confirm=None):
    body = {
        "changes": [{"key": key, "value": value} for key, value in changes],
        "base": {} if base is None else base,
        "confirm": confirm or [],
        "base_contract": "local",
    }
    return client.post("/app/api/admin/settings/batch", json=body, headers=_hdr(ADMIN_ID))


def _start_field(client) -> dict:
    setup = _setup_resp(client).json()
    return next(field for field in _step(setup, "welcome")["fields"] if field["key"] == "start")


def _all_start(client) -> dict:
    return next(item for item in _all_items(_all_resp(client).json()) if item["key"] == "start")


def _photo_button(kb) -> str:
    for row in kb.inline_keyboard:
        for button in row:
            if "Фото приветствия" in button.text:
                return button.text
    raise AssertionError("кнопки фото приветствия нет")


class _StartMessage:
    def __init__(self, user_id):
        self.chat = type("Chat", (), {"id": user_id})()
        self.from_user = type("User", (), {"id": user_id, "username": "new", "full_name": "Новый"})()
        self.text = "/start"
        self.photos = []
        self.texts = []

    async def answer(self, text, **kwargs):
        self.texts.append(text)

    async def answer_photo(self, photo, caption=None, **kwargs):
        self.photos.append(photo)


def test_api_save_writes_only_physical_key_and_api_keeps_start(tmp_path):
    client = _setup(tmp_path, "welcome_photo_save.db")
    resp = _batch(client, [("start", PHYS)], base={"start": None})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["saved"] == ["start"]
    assert body["errors"] == {} and body["stale"] == []
    assert _raw(FILE_KEY) == PHYS
    assert _raw("start") is None

    saved = next(item for item in body["items"] if item["base_key"] == "start")
    assert saved["key"] == "start" and saved["raw"] == PHYS and saved["value"] == PHYS
    field = _start_field(client)
    assert field["key"] == "start" and field["raw"] == PHYS
    listed = _all_start(client)
    assert listed["key"] == "start" and listed["raw"] == PHYS


def test_read_prefers_physical_and_falls_back_to_legacy_start(tmp_path):
    client = _setup(tmp_path, "welcome_photo_read.db")
    _set("start", LEGACY)
    assert _start_field(client)["raw"] == LEGACY
    assert _all_start(client)["raw"] == LEGACY

    _set(FILE_KEY, PHYS)
    assert _start_field(client)["raw"] == PHYS
    assert _all_start(client)["value"] == PHYS
    assert _raw("start") == LEGACY


def test_stale_uses_physical_file_id(tmp_path):
    client = _setup(tmp_path, "welcome_photo_stale.db")
    _set(FILE_KEY, PHYS)
    resp = _batch(client, [("start", NEW)], base={"start": None})
    body = resp.json()
    assert body["saved"] == []
    assert body["stale"] == [{"key": "start", "raw": PHYS, "value": PHYS}]
    assert _raw(FILE_KEY) == PHYS
    assert _raw("start") is None

    saved = _batch(client, [("start", NEW)], base={"start": None}, confirm=["start"]).json()
    assert saved["saved"] == ["start"] and saved["stale"] == []
    assert _raw(FILE_KEY) == NEW
    assert _raw("start") is None


def test_legacy_start_is_stale_until_confirmed_then_not_copied(tmp_path):
    client = _setup(tmp_path, "welcome_photo_legacy_stale.db")
    _set("start", LEGACY)
    blocked = _batch(client, [("start", PHYS)], base={"start": None}).json()
    assert blocked["saved"] == []
    assert blocked["stale"] == [{"key": "start", "raw": LEGACY, "value": LEGACY}]
    assert _raw(FILE_KEY) is None and _raw("start") == LEGACY

    saved = _batch(client, [("start", PHYS)], base={"start": LEGACY}).json()
    assert saved["saved"] == ["start"]
    assert _raw(FILE_KEY) == PHYS
    assert _raw("start") == LEGACY


def test_reset_removes_physical_and_legacy_keys(tmp_path):
    client = _setup(tmp_path, "welcome_photo_reset.db")
    _set(FILE_KEY, PHYS)
    _set("start", LEGACY)
    body = _batch(client, [("start", None)], base={"start": PHYS}).json()
    assert body["saved"] == ["start"]
    assert _raw(FILE_KEY) is None
    assert _raw("start") is None
    assert _start_field(client)["raw"] is None


def test_file_access_follows_the_photo_the_screen_shows(tmp_path):
    _setup(tmp_path, "welcome_photo_file.db")
    _set(FILE_KEY, PHYS)
    _set("start", LEGACY)
    admin = Principal(
        telegram_id=ADMIN_ID, via="initdata", caps=frozenset({"settings"}), city=None,
    )
    assert _run(can_read_file(admin, PHYS)) is True
    assert _run(can_read_file(admin, LEGACY)) is False
    assert _run(can_read_file(admin, OTHER)) is False

    _run(bot_db.delete_setting(FILE_KEY))
    assert _run(can_read_file(admin, LEGACY)) is True
    assert _run(can_read_file(admin, PHYS)) is False


def test_other_media_stays_on_its_registry_key(tmp_path):
    client = _setup(tmp_path, "welcome_photo_other.db")
    body = _batch(client, [("program", PROGRAM)], base={"program": None}).json()
    assert body["saved"] == ["program"] and body["errors"] == {}
    assert _raw("program") == PROGRAM
    assert _raw("program_photo_file_id") is None
    assert _raw(FILE_KEY) is None


def test_bot_welcome_uses_photo_saved_by_the_api(tmp_path):
    client = _setup(tmp_path, "welcome_photo_bot.db")
    body = _batch(client, [("start", PHYS)], base={"start": None}).json()
    assert body["saved"] == ["start"]

    from handlers.settings import admin_setup_wizard as wiz

    _text, kb = _run(wiz.step_screen("welcome"))
    assert _photo_button(kb).startswith("✅")

    from handlers import registration as reg

    state = FSMContext(
        storage=MemoryStorage(),
        key=StorageKey(bot_id=1, chat_id=515001, user_id=515001),
    )
    message = _StartMessage(515001)
    _run(reg.cmd_start(message, state, bot=None, command=None))
    assert message.photos[0] == PHYS
