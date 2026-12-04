"""Город делегата на текстах входа в задания.

«Заявка на рассмотрении» и отказ читают город уже загруженной строки.
Флаги уже стоят. not_registered_text без города: строки пользователя нет.
Лист ожидания отдельным ключом здесь не читается.
"""
import asyncio
import time
from pathlib import Path

from config import config
from database import db
import domain.cities as cities
from handlers import user_actions as ua_mod
from tests._dbtpl import fast_init_db


KEY = "pending_gate_text"
_SRC = Path(__file__).resolve().parents[1] / "handlers" / "user_actions.py"
_USERS = {
    "msk": 106101,
    "spb": 106102,
    "none": 106103,
    "all": 106104,
    "kzn": 106105,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_pending_gate_tasks_city.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


class _User:
    def __init__(self, uid):
        self.id = uid


class _Event:
    def __init__(self, uid):
        self.from_user = _User(uid)
        self.message = object()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


def _tasks_slice():
    body = _SRC.read_text(encoding="utf-8")
    start = body.index("async def ensure_tasks_registered")
    end = body.index("async def ensure_game_allowed")
    return body[start:end]


def test_pending_gate_on_tasks_follows_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на ответе «заявка на рассмотрении» при входе в задания."""
    assert cities.is_per_city(KEY) is True

    fn = _tasks_slice()
    call = 'get_setting_typed_for_city("pending_gate_text", user.get("event_city"))'
    assert call in fn
    assert 'get_setting_typed("pending_gate_text")' not in fn
    assert 'ui_text("not_registered_text")' in fn
    assert 'ui_text("not_registered_text",' not in fn
    assert 'get_setting_typed_for_city("reject_text", user.get("event_city"))' in fn
    assert 'get_setting("reject_text")' not in fn
    assert 'SETTINGS_SCHEMA["reject_text"]["default"]' in fn
    assert "waitlist_delegate_text" not in fn

    body = _SRC.read_text(encoding="utf-8")
    reg_fn = body[body.index("async def ensure_registered"):body.index("async def _say_auto_reject_again")]
    assert 'get_setting_typed_for_city("pending_gate_text", user.get("event_city"))' in reg_fn
    qr_start = body.index("async def show_my_checkin_qr")
    qr_fn = body[qr_start:body.index("\nasync def ", qr_start + 1)]
    assert 'get_setting_typed_for_city("pending_gate_text", user.get("event_city"))' in qr_fn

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

        shared = "ОБЩИЙ"
        own = "ГОРОД"
        disabled = "ВЫКЛ"

        async def seed():
            await db.set_setting("event_city_enabled", "on")
            await db.set_setting(KEY, shared)
            await db.set_setting(cities.per_city_key(KEY, "msk"), own)
            await db.set_setting(cities.per_city_key(KEY, "kzn"), disabled)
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
                await db.set_user_status(uid, "pending")

        asyncio.run(seed())

        assert _gate(_USERS["msk"]) == own
        assert _gate(_USERS["spb"]) == shared
        assert _gate(_USERS["none"]) == shared
        assert _gate(_USERS["all"]) == shared
        assert _gate(_USERS["kzn"]) == disabled

        async def clear_own():
            await db.set_setting(cities.per_city_key(KEY, "msk"), "")

        asyncio.run(clear_own())
        assert _gate(_USERS["msk"]) == shared

        async def restore_and_off():
            await db.set_setting(cities.per_city_key(KEY, "msk"), own)
            await db.set_setting("event_city_enabled", "off")

        asyncio.run(restore_and_off())
        assert _gate(_USERS["msk"]) == shared
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def test_reject_on_tasks_follows_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на тексте отказа при входе в задания."""
    key = "reject_text"
    assert cities.is_per_city(key) is True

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

        shared = "ОБЩИЙ ОТКАЗ"
        own = "СПБ ОТКАЗ"
        disabled = "КАЗАНЬ ОТКАЗ"
        users = {
            "msk": 106201,
            "spb": 106202,
            "none": 106203,
            "all": 106204,
            "kzn": 106205,
        }

        async def seed():
            await db.set_setting("event_city_enabled", "on")
            await db.set_setting(key, shared)
            await db.set_setting(cities.per_city_key(key, "spb"), own)
            await db.set_setting(cities.per_city_key(key, "kzn"), disabled)
            rows = (
                (users["msk"], "msk"),
                (users["spb"], "spb"),
                (users["none"], None),
                (users["all"], "*"),
                (users["kzn"], "kzn"),
            )
            for uid, city in rows:
                await db.add_user({
                    "telegram_id": uid,
                    "full_name": "D",
                    "registration_date": "2026-08-01",
                    "event_city": city,
                })
                await db.set_user_status(uid, "rejected")

        asyncio.run(seed())

        assert _gate(users["spb"]) == own
        assert _gate(users["msk"]) == shared
        assert _gate(users["none"]) == shared
        assert _gate(users["all"]) == shared
        assert _gate(users["kzn"]) == disabled

        async def clear_own():
            await db.set_setting(cities.per_city_key(key, "spb"), "")

        asyncio.run(clear_own())
        assert _gate(users["spb"]) == shared

        async def restore_and_off():
            await db.set_setting(cities.per_city_key(key, "spb"), own)
            await db.set_setting("event_city_enabled", "off")

        asyncio.run(restore_and_off())
        assert _gate(users["spb"]) == shared
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _gate(uid):
    event = _Event(uid)
    ok = asyncio.run(ua_mod.ensure_tasks_registered(event))
    assert ok is False
    assert len(event.answers) == 1
    text, alert = event.answers[0]
    assert alert is True
    return text
