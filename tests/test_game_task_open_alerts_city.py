"""Город делегата на алертах битой кнопки и архива при открытии карточки.

Флаги уже стоят. get_user поднят выше разбора номера и вызывается один раз.
Город — как есть из строки пользователя: None и «*» сами дают общий текст.
Пропавшее и архивное задание делят один текст. На начале сдачи битая кнопка
и «не найдено» читаются с тем же сырым city.
"""
import asyncio
import time
from pathlib import Path

from config import config
from database import db
import domain.cities as cities
from handlers import user_actions as ua_mod
from tests._dbtpl import fast_init_db


INVALID = "game_task_invalid_text"
ARCHIVED = "game_task_archived_text"

_USERS = {
    "msk": 983101,
    "spb": 983102,
    "none": 983103,
    "all": 983104,
    "kzn": 983105,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_game_task_open_alerts_city.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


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


def test_open_alerts_follow_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на обоих алертах открытия."""
    assert cities.is_per_city(INVALID) is True
    assert cities.is_per_city(ARCHIVED) is True

    opened = _slice("async def mytask_open", "async def mytask_back")
    started = _slice("async def mytask_submit_start", "async def _do_cancel_submit")
    assert opened.count("await get_user(") == 1
    assert opened.index("await get_user(") < opened.index("task_id = int(")
    assert 'ui_text("game_task_invalid_text", (user or {}).get("event_city"))' in opened
    assert 'ui_text("game_task_archived_text", (user or {}).get("event_city"))' in opened
    assert 'ui_text("game_task_not_visible_text", (user or {}).get("event_city"))' in opened
    assert "game_task_not_found_text" not in opened
    assert started.count("await get_user(") == 1
    assert started.index("await get_user(") < started.index("task_id = int(")
    assert 'ui_text("game_task_invalid_text", city)' in started
    assert 'ui_text("game_task_not_found_text", city)' in started

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    words = {
        INVALID: ("ОБЩБИТ", "МОСБИТ", "КАЗБИТ"),
        ARCHIVED: ("ОБЩАРХ", "МОСАРХ", "КАЗАРХ"),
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
        for key, (common, msk_word, kzn_word) in words.items():
            asyncio.run(db.set_setting(key, common))
            asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), msk_word))
            asyncio.run(db.set_setting(cities.per_city_key(key, "kzn"), kzn_word))
        asyncio.run(_seed_users())

        _check_both(words)

        for key in (INVALID, ARCHIVED):
            asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), ""))
        _expect(_USERS["msk"], words[INVALID][0], words[ARCHIVED][0])
        for key, (_common, msk_word, _kzn) in words.items():
            asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), msk_word))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        _expect(_USERS["msk"], words[INVALID][0], words[ARCHIVED][0])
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


def _expect(uid, invalid_text, archived_text):
    broken = _Callback("gtask_open:nope", uid)
    asyncio.run(ua_mod.mytask_open(broken))
    assert broken.answers == [(invalid_text, True)]
    assert broken.message.edits == []

    missing = _Callback("gtask_open:999999", uid)
    asyncio.run(ua_mod.mytask_open(missing))
    assert missing.answers == [(archived_text, True)]
    assert missing.message.edits == []

    task_id = asyncio.run(db.create_task(
        "Архив", "Light", 10, "text", "2099-01-01 00:00:00", None,
    ))
    asyncio.run(db.archive_task(task_id))
    archived = _Callback(f"gtask_open:{task_id}", uid)
    asyncio.run(ua_mod.mytask_open(archived))
    assert archived.answers == [(archived_text, True)]
    assert archived.answers[0][0] == missing.answers[0][0]
    assert archived.message.edits == []


def _check_both(words):
    for kind, uid in _cases():
        _expect(uid, _word(words[INVALID], kind), _word(words[ARCHIVED], kind))
