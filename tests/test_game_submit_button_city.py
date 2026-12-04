"""Город делегата на кнопках «Сдать» и «Назад» карточки задания.

Флаги уже стоят. На экране рейтинга волны «Назад» остаётся общей.
reject_step не менялся: там город уже передаётся.
"""
import asyncio
import time
from pathlib import Path

from config import config
from database import db
import domain.cities as cities
from handlers import user_actions as ua_mod
from tests._dbtpl import fast_init_db


KEY = "game_submit_button_text"
BACK = "game_back_button_text"

_USERS = {
    "msk": 981101,
    "spb": 981102,
    "none": 981103,
    "all": 981104,
    "kzn": 981105,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_game_submit_button_city.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


class _User:
    def __init__(self, uid):
        self.id = uid


class _Message:
    def __init__(self):
        self.edits = []

    async def edit_text(self, text=None, parse_mode=None, reply_markup=None):
        self.edits.append(reply_markup)

    async def answer(self, text=None, parse_mode=None, reply_markup=None):
        return None


class _Callback:
    def __init__(self, data, user_id):
        self.data = data
        self.from_user = _User(user_id)
        self.message = _Message()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


def test_submit_button_follows_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на обеих кнопках карточки."""
    assert cities.is_per_city(KEY) is True
    assert cities.is_per_city(BACK) is True

    opened = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    start = opened.index("async def mytask_open")
    chunk = opened[start:opened.index("async def mytask_back")]
    assert 'ui_text("game_submit_button_text", (user or {}).get("event_city"))' in chunk
    assert 'ui_text("game_back_button_text", (user or {}).get("event_city"))' in chunk
    assert 'ui_text("game_back_button_text")' not in chunk
    reject = Path("services/game/reject_step.py").read_text(encoding="utf-8")
    assert 'await _text("game_submit_button_text")' in reject

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(db.set_setting(KEY, "ОБЩСДАТЬ"))
        asyncio.run(db.set_setting(cities.per_city_key(KEY, "msk"), "МОССДАТЬ"))
        asyncio.run(db.set_setting(cities.per_city_key(KEY, "kzn"), "КАЗСДАТЬ"))
        asyncio.run(db.set_setting(BACK, "ОБЩНАЗАД"))
        asyncio.run(db.set_setting(cities.per_city_key(BACK, "msk"), "МОСНАЗАД"))
        asyncio.run(db.set_setting(cities.per_city_key(BACK, "kzn"), "КАЗНАЗАД"))
        asyncio.run(_seed_users())

        assert _labels(_USERS["msk"]) == ("МОССДАТЬ", "МОСНАЗАД")
        assert _labels(_USERS["spb"]) == ("ОБЩСДАТЬ", "ОБЩНАЗАД")
        assert _labels(_USERS["none"]) == ("ОБЩСДАТЬ", "ОБЩНАЗАД")
        assert _labels(_USERS["all"]) == ("ОБЩСДАТЬ", "ОБЩНАЗАД")
        assert _labels(_USERS["kzn"]) == ("КАЗСДАТЬ", "КАЗНАЗАД")

        asyncio.run(db.set_setting(cities.per_city_key(KEY, "msk"), ""))
        assert _labels(_USERS["msk"]) == ("ОБЩСДАТЬ", "МОСНАЗАД")
        asyncio.run(db.set_setting(cities.per_city_key(KEY, "msk"), "МОССДАТЬ"))
        asyncio.run(db.set_setting(cities.per_city_key(BACK, "msk"), ""))
        assert _labels(_USERS["msk"]) == ("МОССДАТЬ", "ОБЩНАЗАД")
        asyncio.run(db.set_setting(cities.per_city_key(BACK, "msk"), "МОСНАЗАД"))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        assert _labels(_USERS["msk"]) == ("ОБЩСДАТЬ", "ОБЩНАЗАД")
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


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


def _labels(uid):
    task_id = asyncio.run(db.create_task(
        "Текст", "Light", 10, "text", "2099-01-01 00:00:00", None,
    ))
    callback = _Callback(f"gtask_open:{task_id}", uid)
    asyncio.run(ua_mod.mytask_open(callback))
    assert callback.answers == [(None, False)]
    assert len(callback.message.edits) == 1
    rows = callback.message.edits[0].inline_keyboard
    submit = rows[0][0]
    back = rows[1][0]
    assert submit.callback_data == f"mytask_submit:{task_id}"
    assert back.callback_data == "gtasks_back:0"
    return submit.text, back.text
