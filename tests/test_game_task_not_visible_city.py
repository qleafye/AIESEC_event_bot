"""Город делегата на ответе «задание недоступно».

Флаг уже стоит. Одно и то же чтение при открытии карточки и при начале сдачи.
Битая кнопка и архив на карточке читаются с городом. На начале сдачи битая
кнопка и «не найдено» остаются без города. reject_step не менялся:
там город уже передаётся.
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


KEY = "game_task_not_visible_text"

_USERS = {
    "msk": 980101,
    "spb": 980102,
    "none": 980103,
    "all": 980104,
    "kzn": 980105,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_game_task_not_visible_city.db")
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
        self.answers_sent = []

    async def edit_text(self, text=None, parse_mode=None, reply_markup=None):
        self.edits.append(text)

    async def answer(self, text=None, parse_mode=None, reply_markup=None):
        self.answers_sent.append(text)


class _Callback:
    def __init__(self, data, user_id):
        self.data = data
        self.from_user = _User(user_id)
        self.message = _Message()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


def test_task_not_visible_text_follows_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — и при открытии карточки, и при начале сдачи."""
    assert cities.is_per_city(KEY) is True

    opened = _slice("async def mytask_open", "async def mytask_back")
    started = _slice("async def mytask_submit_start", "async def _do_cancel_submit")
    assert 'ui_text("game_task_not_visible_text", (user or {}).get("event_city"))' in opened
    assert 'ui_text("game_task_not_visible_text", city)' in started
    assert 'ui_text("game_task_invalid_text", (user or {}).get("event_city"))' in opened
    assert 'ui_text("game_task_archived_text", (user or {}).get("event_city"))' in opened
    assert 'ui_text("game_task_invalid_text")' in started
    assert 'ui_text("game_task_not_found_text")' in started
    assert 'ui_text("game_task_invalid_text",' not in started
    assert 'ui_text("game_task_not_found_text",' not in started
    reject = Path("services/game/reject_step.py").read_text(encoding="utf-8")
    assert 'return await _text("game_task_not_visible_text"), None' in reject

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    words = ("ОБЩНЕВИД", "МОСНЕВИД", "КАЗНЕВИД")
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        common, msk_word, kzn_word = words
        asyncio.run(db.set_setting(KEY, common))
        asyncio.run(db.set_setting(cities.per_city_key(KEY, "msk"), msk_word))
        asyncio.run(db.set_setting(cities.per_city_key(KEY, "kzn"), kzn_word))
        asyncio.run(_seed_users())

        _check_both(words)

        asyncio.run(db.set_setting(cities.per_city_key(KEY, "msk"), ""))
        _expect(_USERS["msk"], common)
        asyncio.run(db.set_setting(cities.per_city_key(KEY, "msk"), msk_word))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        _expect(_USERS["msk"], common)
        asyncio.run(db.set_setting("event_city_enabled", "on"))
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _slice(start_def: str, end_def: str) -> str:
    src = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    return src[src.index(start_def):src.index(end_def)]


async def _seed_users():
    rows = (
        (_USERS["msk"], "msk"),
        (_USERS["spb"], "spb"),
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


def _hidden_task():
    return asyncio.run(db.create_task(
        "Чужое", "Light", 10, "text", "2099-01-01 00:00:00", None,
        audience="ambassadors",
    ))


def _word(triple, kind):
    common, msk_word, kzn_word = triple
    return {"own": msk_word, "common": common, "kzn": kzn_word}[kind]


def _cases():
    return (
        ("own", _USERS["msk"]),
        ("common", _USERS["spb"]),
        ("common", _USERS["none"]),
        ("common", _USERS["all"]),
        ("kzn", _USERS["kzn"]),
    )


def _expect(uid, text):
    task_id = _hidden_task()
    opened = _Callback(f"gtask_open:{task_id}", uid)
    asyncio.run(ua_mod.mytask_open(opened))
    assert opened.answers == [(text, True)]
    assert opened.message.edits == []

    ua_mod._gs_pending_albums.clear()
    state = _state(uid)
    started = _Callback(f"mytask_submit:{task_id}", uid)
    asyncio.run(ua_mod.mytask_submit_start(started, state))
    assert started.answers == [(text, True)]
    assert started.message.answers_sent == []
    assert asyncio.run(state.get_state()) is None


def _check_both(triple):
    for kind, uid in _cases():
        _expect(uid, _word(triple, kind))
