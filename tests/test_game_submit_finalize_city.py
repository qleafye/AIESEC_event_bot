"""Город делегата на ответах «задание пропало» и «кто-то опередил».

Флаг уже стоит. Других чтений нет. Одно чтение пользователя в начале
finalize_game_submission питает оба ответа. Пустая сдача остаётся на
том же ключе и том же городе. Состояние сбрасывается, менеджерам ничего
не уходит, гонка без технической ошибки.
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
from handlers.states import GameSubmit
from tests._dbtpl import fast_init_db


GONE = "game_task_gone_text"
RACE = "game_submit_race_text"
EMPTY = "game_proof_empty_hint"

_USERS = {
    "msk": 1001101,
    "spb": 1001102,
    "none": 1001103,
    "all": 1001104,
    "kzn": 1001105,
}

_PART = [{"kind": "text", "content": "часть", "caption": None}]
_notified = []


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_game_submit_finalize_city.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


def _state(uid: int) -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


class _User:
    def __init__(self, uid):
        self.id = uid
        self.full_name = "D"


class _Message:
    def __init__(self):
        self.answers = []

    async def answer(self, text=None, parse_mode=None, reply_markup=None):
        self.answers.append(text)


class _Callback:
    def __init__(self, user_id):
        self.data = "gs_done"
        self.from_user = _User(user_id)
        self.message = _Message()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        self.sent.append((chat_id, text))


def test_finalize_answers_follow_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на обоих ответах. Пустая сдача остаётся на том же ключе."""
    assert cities.is_per_city(GONE) is True
    assert cities.is_per_city(RACE) is True

    body = _slice("async def finalize_game_submission", "async def gs_remove_last")
    assert body.count("await get_user(") == 1
    assert 'city = (await get_user(callback.from_user.id) or {}).get("event_city")' in body
    assert body.index("city = (await get_user") < body.index("if not parts")
    assert 'get_setting_typed_for_city("game_proof_empty_hint", city)' in body
    assert 'ui_text("game_task_gone_text", city)' in body
    assert 'ui_text("game_submit_race_text", city)' in body
    assert 'ui_text("game_task_gone_text")' not in body
    assert 'ui_text("game_submit_race_text")' not in body
    assert body.count("await state.set_state(None)") == 3
    assert "notify_game_submission(" in body
    assert 'city_text("game_submit_accepted_text"' in body

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    saved_notify = ua_mod.notify_game_submission
    gone_words = ("ОБЩПРОП", "МОСПРОП", "КАЗПРОП")
    race_words = ("ОБЩГОН", "МОСГОН", "КАЗГОН")
    empty_words = ("ОБЩПУСТ", "МОСПУСТ")

    async def _spy(*_args, **_kwargs):
        _notified.append(1)

    try:
        ua_mod.notify_game_submission = _spy
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(db.set_setting(GONE, gone_words[0]))
        asyncio.run(db.set_setting(RACE, race_words[0]))
        asyncio.run(db.set_setting(EMPTY, empty_words[0]))
        asyncio.run(db.set_setting(cities.per_city_key(GONE, "msk"), gone_words[1]))
        asyncio.run(db.set_setting(cities.per_city_key(RACE, "msk"), race_words[1]))
        asyncio.run(db.set_setting(cities.per_city_key(EMPTY, "msk"), empty_words[1]))
        asyncio.run(db.set_setting(cities.per_city_key(GONE, "kzn"), gone_words[2]))
        asyncio.run(db.set_setting(cities.per_city_key(RACE, "kzn"), race_words[2]))
        asyncio.run(_seed_users())

        _expect_empty(_USERS["msk"], empty_words[1])
        _expect_empty(_USERS["spb"], empty_words[0])
        _check_both(gone_words, race_words)

        asyncio.run(db.set_setting(cities.per_city_key(GONE, "msk"), ""))
        asyncio.run(db.set_setting(cities.per_city_key(RACE, "msk"), ""))
        _expect(_USERS["msk"], gone_words[0], race_words[0])
        asyncio.run(db.set_setting(cities.per_city_key(GONE, "msk"), gone_words[1]))
        asyncio.run(db.set_setting(cities.per_city_key(RACE, "msk"), race_words[1]))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        _expect(_USERS["msk"], gone_words[0], race_words[0])
        asyncio.run(db.set_setting("event_city_enabled", "on"))
    finally:
        ua_mod.notify_game_submission = saved_notify
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded
        _notified.clear()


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


def _pair(gone_words, race_words, kind):
    common_gone, msk_gone, kzn_gone = gone_words
    common_race, msk_race, kzn_race = race_words
    table = {
        "own": (msk_gone, msk_race),
        "common": (common_gone, common_race),
        "kzn": (kzn_gone, kzn_race),
    }
    return table[kind]


def _cases():
    return (
        ("own", _USERS["msk"]),
        ("common", _USERS["spb"]),
        ("common", _USERS["none"]),
        ("common", _USERS["all"]),
        ("kzn", _USERS["kzn"]),
    )


def _drive(uid, task_id, parts):
    state = _state(uid)
    asyncio.run(state.set_state(GameSubmit.proof))
    asyncio.run(state.update_data(gs_task_id=task_id, gs_parts=parts))
    callback = _Callback(uid)
    bot = _Bot()
    before = len(_notified)
    asyncio.run(ua_mod.finalize_game_submission(callback, bot, state))
    assert len(_notified) == before
    assert bot.sent == []
    return state, callback


def _expect_empty(uid, text):
    state, callback = _drive(uid, 1, [])
    assert asyncio.run(state.get_state()) == GameSubmit.proof
    assert callback.answers == [(text, True)]
    assert callback.message.answers == []


def _expect(uid, gone, race):
    state, callback = _drive(uid, 9_999_999, _PART)
    assert asyncio.run(state.get_state()) is None
    assert callback.answers == [(None, False)]
    assert callback.message.answers == [gone]
    assert "ошиб" not in gone.lower()

    task_id = asyncio.run(db.create_task(
        "Задание", "Light", 10, "text", "2099-01-01 00:00:00", None,
    ))
    asyncio.run(db.create_submission(task_id, uid, "text", "раньше", "2026-08-20 10:00:00"))
    state, callback = _drive(uid, task_id, _PART)
    assert asyncio.run(state.get_state()) is None
    assert callback.answers == [(None, False)]
    assert callback.message.answers == [race]
    assert "ошиб" not in (race or "").lower()
    rows = asyncio.run(db.list_all_submissions())
    own = [row for row in rows if row["task_id"] == task_id and row["user_id"] == uid]
    assert len(own) == 1
    assert own[0]["content"] == "раньше"


def _check_both(gone_words, race_words):
    for kind, uid in _cases():
        gone, race = _pair(gone_words, race_words, kind)
        _expect(uid, gone, race)
