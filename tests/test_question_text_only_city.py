"""Город делегата на ответе «пришлите вопрос текстом».

Флаг per_city стоит на записи делегатского реестра и в allow-list резолвера,
не в цикле game/amb. Один get_user поднят выше проверки «это не текст».
В ui_text уходит сырой event_city. None и «*» сами дают общий текст.
Кому уходит сам вопрос, не меняется.
"""
import asyncio
import sqlite3
import time
from pathlib import Path

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
import domain.cities as cities
from domain.settings.delegate_text_fields import DELEGATE_TEXT_SCHEMA
from domain.settings.schema import SETTINGS_SCHEMA
from handlers import user_actions as ua_mod
from tests._dbtpl import fast_init_db


KEY = "ask_question_text_only_text"
SPB_MANAGER = 985201
MSK_MANAGER = 985202

_USERS = {
    "spb": 985301,
    "msk": 985302,
    "none": 985303,
    "all": 985304,
    "kzn": 985305,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_question_text_only_city.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


def _state(uid: int) -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


class _User:
    def __init__(self, uid):
        self.id = uid
        self.username = None


class _Chat:
    def __init__(self, cid):
        self.id = cid


class _Message:
    def __init__(self, text, user_id):
        self.text = text
        self.from_user = _User(user_id)
        self.chat = _Chat(user_id)
        self.answers = []

    async def answer(self, text, parse_mode=None, reply_markup=None):
        self.answers.append(text)


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        self.sent.append((chat_id, text))


def _count_questions():
    conn = sqlite3.connect(config.DB_PATH)
    try:
        return conn.execute("SELECT COUNT(*) FROM delegate_questions").fetchone()[0]
    finally:
        conn.close()


def test_text_only_reply_follows_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на ответе фото или не-тексту."""
    assert cities.is_per_city(KEY) is True
    assert DELEGATE_TEXT_SCHEMA[KEY]["per_city"] is True
    assert DELEGATE_TEXT_SCHEMA[KEY] is SETTINGS_SCHEMA[KEY]
    assert SETTINGS_SCHEMA[KEY]["group"] == "event"

    src = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    assert src.count("ask_question_text_only_text") == 1
    fn = src[src.index("async def process_question"):src.index("async def open_miniapp_button")]
    assert fn.count("await get_user(") == 1
    assert fn.index("await get_user(") < fn.index("if not message.text")
    assert 'ui_text("ask_question_text_only_text", raw_city)' in fn
    assert "normalize_city" in fn
    assert 'ui_text("ask_question_text_only_text", normalize_city' not in fn
    assert "await cities_module_on() and not _q_load_failed" in fn
    assert fn.index("create_question") < fn.index("notify_by_capability")

    schema = Path("domain/settings/schema.py").read_text(encoding="utf-8")
    loop = schema[schema.index("for _del_meta in _DELEGATE_TEXT_SCHEMA.values()"):schema.index("del _del_meta")]
    assert "ask_question_text_only_text" not in loop
    assert '("game", "amb")' in loop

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
        assert cities.default_city_code() == "msk"
        assert asyncio.run(cities.is_city_enabled("kzn")) is False
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(db.set_setting(KEY, "ОБЩТЕКСТ"))
        asyncio.run(db.set_setting(cities.per_city_key(KEY, "spb"), "СПБТЕКСТ"))
        asyncio.run(db.set_setting(cities.per_city_key(KEY, "kzn"), "КАЗТЕКСТ"))
        asyncio.run(_seed_users())

        _expect("spb", "СПБТЕКСТ")
        _expect("msk", "ОБЩТЕКСТ")
        _expect("none", "ОБЩТЕКСТ")
        _expect("all", "ОБЩТЕКСТ")
        _expect("kzn", "КАЗТЕКСТ")

        asyncio.run(db.set_setting(cities.per_city_key(KEY, "msk"), "МОСТЕКСТ"))
        _expect("none", "ОБЩТЕКСТ")
        _expect("all", "ОБЩТЕКСТ")
        asyncio.run(db.set_setting(cities.per_city_key(KEY, "msk"), ""))

        asyncio.run(db.set_setting(cities.per_city_key(KEY, "spb"), ""))
        _expect("spb", "ОБЩТЕКСТ")
        asyncio.run(db.set_setting(cities.per_city_key(KEY, "spb"), "СПБТЕКСТ"))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        _expect("spb", "ОБЩТЕКСТ")
        asyncio.run(db.set_setting("event_city_enabled", "on"))

        assert _count_questions() == 0
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def test_text_only_load_failure_keeps_reply_and_question(tmp_path, monkeypatch):
    """Сбой get_user: фото получает общий текст, текстовый вопрос всё равно уходит всем."""
    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
        ])
        cities._cities_loaded_at = time.monotonic()
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(db.set_setting(KEY, "ОБЩТЕКСТ"))
        asyncio.run(db.set_setting(cities.per_city_key(KEY, "spb"), "СПБТЕКСТ"))
        asyncio.run(db.add_staff(SPB_MANAGER, "reg_manager", 1))
        asyncio.run(db.set_staff_city(SPB_MANAGER, "spb"))
        asyncio.run(db.add_staff(MSK_MANAGER, "reg_manager", 1))
        asyncio.run(db.set_staff_city(MSK_MANAGER, "msk"))
        asyncio.run(_seed_users())

        async def _boom(_uid):
            raise RuntimeError("db down")

        monkeypatch.setattr(ua_mod, "get_user", _boom)

        photo_bot = _Bot()
        photo = _Message(None, _USERS["spb"])
        asyncio.run(ua_mod.process_question(photo, _state(_USERS["spb"]), photo_bot))
        assert photo.answers == ["ОБЩТЕКСТ"]
        assert photo_bot.sent == []
        assert _count_questions() == 0

        text_bot = _Bot()
        text = _Message("Когда дедлайн?", _USERS["spb"])
        asyncio.run(ua_mod.process_question(text, _state(_USERS["spb"]), text_bot))
        assert _count_questions() == 1
        recipients = [chat_id for chat_id, _t in text_bot.sent]
        assert SPB_MANAGER in recipients
        assert MSK_MANAGER in recipients
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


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


def _expect(kind, text):
    message = _Message(None, _USERS[kind])
    asyncio.run(ua_mod.process_question(message, _state(_USERS[kind]), _Bot()))
    assert message.answers == [text]
