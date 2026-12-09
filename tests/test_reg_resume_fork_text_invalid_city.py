"""Город делегата на ошибке ветки «Написать текстом».

`process_resume_invalid` при режиме fork и `resume_type == "text"` читает уже
загруженный `data.get("event_city")`. Подсказка «выбери кнопкой» и литерал
про файл остаются на месте. Пустое поле города отдаёт общий текст.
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
from handlers.reg import reg_flow
from handlers.states import Registration
from tests._dbtpl import fast_init_db


KEY = "reg_resume_fork_text_invalid_text"
_SRC = Path(__file__).resolve().parents[1] / "handlers" / "reg" / "reg_flow.py"
_MISSING = object()


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_reg_resume_fork_text_invalid_city.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


def _invalid_slice():
    body = _SRC.read_text(encoding="utf-8")
    start = body.index("async def process_resume_invalid")
    end = body.index("# --- Phase 4: date-type step")
    return body[start:end]


class _FakeUser:
    def __init__(self, uid):
        self.id = uid


class _FakeChat:
    def __init__(self, cid):
        self.id = cid


class _FakeMessage:
    def __init__(self, uid):
        self.chat = _FakeChat(uid)
        self.from_user = _FakeUser(uid)
        self.text = None
        self.document = None
        self.sent = []

    async def answer(self, text=None, reply_markup=None, parse_mode=None, *a, **k):
        self.sent.append(text)
        return None


def _state(uid):
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


def test_text_invalid_follows_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на ошибке «пришли текстом»."""
    assert cities.is_per_city(KEY) is True

    fn = _invalid_slice()
    call = 'get_setting_typed_for_city("reg_resume_fork_text_invalid_text", data.get("event_city"))'
    assert call in fn
    assert 'get_setting_typed("reg_resume_fork_text_invalid_text")' not in fn
    assert fn.count("state.get_data()") == 1
    assert "normalize_city" not in fn
    assert 'get_setting_typed_for_city("reg_resume_fork_pick_hint_text", data.get("event_city"))' in fn
    assert "Пришли резюме текстом или прикрепи файл (PDF или DOCX)." in fn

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

        shared = "ОБЩИЙ ТЕКСТОМ"
        own = "СПБ ТЕКСТОМ"
        disabled = "КАЗАНЬ ТЕКСТОМ"

        async def seed():
            await db.set_setting("event_city_enabled", "on")
            await db.set_setting("reg_resume_mode", "fork")
            await db.set_setting(KEY, shared)
            await db.set_setting(cities.per_city_key(KEY, "spb"), own)
            await db.set_setting(cities.per_city_key(KEY, "kzn"), disabled)
            assert await cities.is_city_enabled("kzn") is False

        asyncio.run(seed())

        assert _shown("spb") == own
        assert _shown("msk") == shared
        assert _shown(_MISSING) == shared
        assert _shown("*") == shared
        assert _shown("kzn") == disabled

        async def clear_own():
            await db.set_setting(cities.per_city_key(KEY, "spb"), "")

        asyncio.run(clear_own())
        assert _shown("spb") == shared

        async def restore_and_off():
            await db.set_setting(cities.per_city_key(KEY, "spb"), own)
            await db.set_setting("event_city_enabled", "off")

        asyncio.run(restore_and_off())
        assert _shown("spb") == shared
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _shown(city, uid=106301):
    async def go():
        state = _state(uid)
        data = {"participant_type": "full", "full_name": "Тест", "resume_type": "text"}
        if city is not _MISSING:
            data["event_city"] = city
        await state.update_data(**data)
        await state.set_state(Registration.resume)
        msg = _FakeMessage(uid)
        await reg_flow.process_resume_invalid(msg, state)
        assert len(msg.sent) == 1
        return msg.sent[0]

    return asyncio.run(go())
