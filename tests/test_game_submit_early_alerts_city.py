"""Город делегата на алертах битой кнопки и ненайденного задания при сдаче.

Флаги уже стоят. get_user и сырой city подняты выше разбора номера и
вызываются один раз. None и «*» сами дают общий текст. Своя фраза — на
конкретном городе, не на пустом поле и не на городе по умолчанию.
Открытие карточки не менялось.
"""
import asyncio
import time
from pathlib import Path

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
import domain.cities as cities
from handlers import user_actions as ua_mod
from tests._dbtpl import fast_init_db


INVALID = "game_task_invalid_text"
NOT_FOUND = "game_task_not_found_text"

_USERS = {
    "spb": 984301,
    "msk": 984302,
    "none": 984303,
    "all": 984304,
    "kzn": 984305,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_game_submit_early_alerts_city.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


def _state(uid: int) -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


class _User:
    def __init__(self, uid):
        self.id = uid


class _Message:
    def __init__(self):
        self.edits = []

    async def edit_text(self, text=None, parse_mode=None, reply_markup=None):
        self.edits.append(text)


class _Callback:
    def __init__(self, data, user_id):
        self.data = data
        self.from_user = _User(user_id)
        self.message = _Message()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


def test_submit_early_alerts_follow_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на обоих алертах начала сдачи."""
    assert cities.is_per_city(INVALID) is True
    assert cities.is_per_city(NOT_FOUND) is True

    opened = _slice("async def mytask_open", "async def mytask_back")
    started = _slice("async def mytask_submit_start", "async def _do_cancel_submit")
    assert started.count("await get_user(") == 1
    assert started.index("await get_user(") < started.index("task_id = int(")
    assert 'ui_text("game_task_invalid_text", city)' in started
    assert 'ui_text("game_task_not_found_text", city)' in started
    assert 'ui_text("game_task_invalid_text", normalize_city' not in started
    assert 'ui_text("game_task_not_found_text", normalize_city' not in started
    for key in (
        "game_task_other_city_text",
        "game_task_not_visible_text",
        "game_submit_already_text",
        "game_task_archived_submit_text",
        "game_submit_limit_text",
        "game_submit_deadline_passed_text",
    ):
        assert f'ui_text("{key}", city)' in started
    assert 'ui_text("game_task_invalid_text", (user or {}).get("event_city"))' in opened
    assert "game_task_not_found_text" not in opened

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    words = {
        INVALID: ("ОБЩБИТ", "СПББИТ", "КАЗБИТ"),
        NOT_FOUND: ("ОБЩНЕТ", "СПБНЕТ", "КАЗНЕТ"),
    }
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        assert cities.default_city_code() == "msk"
        assert asyncio.run(cities.is_city_enabled("kzn")) is False
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        for key, (common, spb_word, kzn_word) in words.items():
            asyncio.run(db.set_setting(key, common))
            asyncio.run(db.set_setting(cities.per_city_key(key, "spb"), spb_word))
            asyncio.run(db.set_setting(cities.per_city_key(key, "kzn"), kzn_word))
        asyncio.run(_seed_users())

        _check_both(words)

        for key, (common, _spb, _kzn) in words.items():
            asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), "МОС" + common))
        _expect(_USERS["none"], words[INVALID][0], words[NOT_FOUND][0])
        _expect(_USERS["all"], words[INVALID][0], words[NOT_FOUND][0])
        for key in words:
            asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), ""))

        for key in (INVALID, NOT_FOUND):
            asyncio.run(db.set_setting(cities.per_city_key(key, "spb"), ""))
        _expect(_USERS["spb"], words[INVALID][0], words[NOT_FOUND][0])
        for key, (_common, spb_word, _kzn) in words.items():
            asyncio.run(db.set_setting(cities.per_city_key(key, "spb"), spb_word))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        _expect(_USERS["spb"], words[INVALID][0], words[NOT_FOUND][0])
        asyncio.run(db.set_setting("event_city_enabled", "on"))
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _slice(start_def: str, end_def: str) -> str:
    src = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    return src[src.index(start_def):src.index(end_def)]


async def _seed_users():
    rows = (
        (_USERS["spb"], "spb"),
        (_USERS["msk"], "msk"),
        (_USERS["none"], None),
        (_USERS["all"], "*"),
        (_USERS["kzn"], "kzn"),
    )
    for uid, city in rows:
        await db.add_user({
            "telegram_id": uid,
            "full_name": "D",
            "registration_date": "2026-08-01",
            "event_city": city,
        })
        await db.set_user_status(uid, "approved")


def _word(triple, kind):
    common, spb_word, kzn_word = triple
    return {"own": spb_word, "common": common, "kzn": kzn_word}[kind]


def _cases():
    return (
        ("own", _USERS["spb"]),
        ("common", _USERS["msk"]),
        ("common", _USERS["none"]),
        ("common", _USERS["all"]),
        ("kzn", _USERS["kzn"]),
    )


def _expect(uid, invalid_text, missing_text):
    broken = _Callback("mytask_submit:nope", uid)
    asyncio.run(ua_mod.mytask_submit_start(broken, _state(uid)))
    assert broken.answers == [(invalid_text, True)]
    assert broken.message.edits == []

    missing = _Callback("mytask_submit:999999", uid)
    asyncio.run(ua_mod.mytask_submit_start(missing, _state(uid)))
    assert missing.answers == [(missing_text, True)]
    assert missing.message.edits == []


def _check_both(words):
    for kind, uid in _cases():
        _expect(uid, _word(words[INVALID], kind), _word(words[NOT_FOUND], kind))
