"""Город делегата на пяти ответах mytask_submit_start после загрузки пользователя.

Флаг у ключей уже стоит. Проверка чужого города молчит, пока модуль городов
выключен или у задания нет своего города. {limit} подставляется после выбора
текста. Срок не блокирует сдачу: предупреждение только дописывается к подсказке.
"""
import asyncio
import time

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
import domain.cities as cities
from handlers import user_actions as ua_mod
from tests._dbtpl import fast_init_db


KEYS = (
    "game_task_other_city_text",
    "game_submit_already_text",
    "game_task_archived_submit_text",
    "game_submit_limit_text",
    "game_submit_deadline_passed_text",
)

_USERS = {
    "msk": 960101,
    "spb": 960102,
    "none": 960103,
    "all": 960104,
    "kzn": 960105,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_game_submit_start_city.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


def _state(uid: int) -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


class _User:
    def __init__(self, uid):
        self.id = uid


class _Message:
    def __init__(self):
        self.answers_sent = []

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


def test_mytask_submit_start_texts_follow_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль. Чужое задание молчит без модуля и без города задания."""
    for key in KEYS:
        assert cities.is_per_city(key) is True

    body = _submit_start_source()
    assert 'ui_text("game_task_invalid_text", city)' in body
    assert 'ui_text("game_task_not_found_text", city)' in body
    assert 'ui_text("game_task_not_visible_text", city)' in body
    for key in KEYS:
        assert f'ui_text("{key}", city)' in body

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    words = {
        "game_task_other_city_text": ("ОБЩЧУЖ", "МОСЧУЖ", "КАЗЧУЖ"),
        "game_submit_already_text": ("ОБЩУЖЕ", "МОСУЖЕ", "КАЗУЖЕ"),
        "game_task_archived_submit_text": ("ОБЩАРХ", "МОСАРХ", "КАЗАРХ"),
        "game_submit_limit_text": ("ОБЩЛИМ {limit}", "МОСЛИМ {limit}", "КАЗЛИМ {limit}"),
        "game_submit_deadline_passed_text": ("ОБЩСРОК", "МОССРОК", "КАЗСРОК"),
    }
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(db.set_setting("game_resubmit_limit", "1"))
        for key, (common, msk_word, kzn_word) in words.items():
            asyncio.run(db.set_setting(key, common))
            asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), msk_word))
            asyncio.run(db.set_setting(cities.per_city_key(key, "kzn"), kzn_word))
        asyncio.run(_seed_users())

        _check_other_city(words["game_task_other_city_text"])
        _check_alert("game_submit_already_text", words["game_submit_already_text"], _pending)
        _check_alert("game_task_archived_submit_text", words["game_task_archived_submit_text"], _archive)
        _check_alert("game_submit_limit_text", words["game_submit_limit_text"], _reject_once, limit=1)
        _check_deadline(words["game_submit_deadline_passed_text"])
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _submit_start_source() -> str:
    from pathlib import Path

    src = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    start = src.index("async def mytask_submit_start")
    end = src.index("async def _do_cancel_submit")
    return src[start:end]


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


def _make_task(event_city, deadline="2099-01-01 00:00:00"):
    return asyncio.run(db.create_task(
        "Задание", "Light", 10, "text", deadline, None, event_city=event_city,
    ))


def _drive(uid, task_id):
    ua_mod._gs_pending_albums.clear()
    state = _state(uid)
    callback = _Callback(f"mytask_submit:{task_id}", uid)
    asyncio.run(ua_mod.mytask_submit_start(callback, state))
    return callback, state


def _word(triple, kind, limit=None):
    common, msk_word, kzn_word = triple
    raw = {"own": msk_word, "common": common, "kzn": kzn_word}[kind]
    if limit is None:
        return raw
    return raw.replace("{limit}", str(limit))


def _same_city_cases():
    return (
        ("own", _USERS["msk"], "msk"),
        ("common", _USERS["spb"], "spb"),
        ("common", _USERS["none"], "msk"),
        ("common", _USERS["all"], "msk"),
        ("kzn", _USERS["kzn"], "kzn"),
    )


def _prepare(task_id, uid, setup):
    if setup is None:
        return
    asyncio.run(setup(task_id, uid))


async def _pending(task_id, uid):
    await db.create_submission(task_id, uid, "text", "готово", "2026-08-20 10:00:00")


async def _archive(task_id, uid):
    await db.archive_task(task_id)


async def _reject_once(task_id, uid):
    sub_id = await db.create_submission(task_id, uid, "text", "нет", "2026-08-20 10:00:00")
    assert sub_id
    assert await db.claim_submission(sub_id, 1, "rejected", reject_reason="нет")


def _check_alert(key, triple, setup, limit=None):
    for kind, uid, task_city in _same_city_cases():
        task_id = _make_task(task_city)
        _prepare(task_id, uid, setup)
        callback, state = _drive(uid, task_id)
        assert callback.answers[-1] == (_word(triple, kind, limit), True)
        assert callback.message.answers_sent == []
        assert asyncio.run(state.get_state()) is None

    asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), ""))
    task_id = _make_task("msk")
    _prepare(task_id, _USERS["msk"], setup)
    callback, _state_obj = _drive(_USERS["msk"], task_id)
    assert callback.answers[-1][0] == _word(triple, "common", limit)
    asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), triple[1]))

    asyncio.run(db.set_setting("event_city_enabled", "off"))
    task_id = _make_task("msk")
    _prepare(task_id, _USERS["msk"], setup)
    callback, _state_obj = _drive(_USERS["msk"], task_id)
    assert callback.answers[-1][0] == _word(triple, "common", limit)
    asyncio.run(db.set_setting("event_city_enabled", "on"))


def _check_other_city(triple):
    mismatched = (
        ("own", _USERS["msk"], "spb"),
        ("common", _USERS["spb"], "msk"),
        ("common", _USERS["none"], "spb"),
        ("common", _USERS["all"], "spb"),
        ("kzn", _USERS["kzn"], "msk"),
    )
    for kind, uid, task_city in mismatched:
        task_id = _make_task(task_city)
        callback, state = _drive(uid, task_id)
        assert callback.answers[-1] == (_word(triple, kind), True), kind
        assert asyncio.run(state.get_state()) is None

    key = "game_task_other_city_text"
    asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), ""))
    callback, _state_obj = _drive(_USERS["msk"], _make_task("spb"))
    assert callback.answers[-1][0] == _word(triple, "common")
    asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), triple[1]))

    asyncio.run(db.set_setting("event_city_enabled", "off"))
    callback, state = _drive(_USERS["spb"], _make_task("msk"))
    assert asyncio.run(state.get_state()) == "GameSubmit:proof"
    assert all(text != triple[0] and text != triple[1] for text, _alert in callback.answers)
    asyncio.run(db.set_setting("event_city_enabled", "on"))

    callback, state = _drive(_USERS["spb"], _make_task(None))
    assert asyncio.run(state.get_state()) == "GameSubmit:proof"
    assert callback.answers[-1] == (None, False)


def _check_deadline(triple):
    past = "2000-01-01 00:00:00"
    for kind, uid, task_city in _same_city_cases():
        callback, state = _drive(uid, _make_task(task_city, past))
        prompt = callback.message.answers_sent[0]
        word = _word(triple, kind)
        assert prompt.startswith(word + "\n\n")
        assert len(prompt) > len(word) + 2
        assert asyncio.run(state.get_state()) == "GameSubmit:proof"
        assert callback.answers[-1] == (None, False)

    key = "game_submit_deadline_passed_text"
    asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), ""))
    callback, state = _drive(_USERS["msk"], _make_task("msk", past))
    assert callback.message.answers_sent[0].startswith(_word(triple, "common") + "\n\n")
    assert asyncio.run(state.get_state()) == "GameSubmit:proof"
    asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), triple[1]))

    asyncio.run(db.set_setting("event_city_enabled", "off"))
    callback, state = _drive(_USERS["msk"], _make_task("msk", past))
    assert callback.message.answers_sent[0].startswith(_word(triple, "common") + "\n\n")
    assert asyncio.run(state.get_state()) == "GameSubmit:proof"
    asyncio.run(db.set_setting("event_city_enabled", "on"))
