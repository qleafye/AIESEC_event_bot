"""Город черновика на тексте подтверждения «Начать заново».

Другого чтения нет. `{count}` подставляется в `tr_fmt` после выбора шаблона.
Кнопки «Да, начать заново» и «Нет, продолжить» остаются литералами.
"""
import asyncio
import time
from pathlib import Path

from config import config
from database import db
import domain.cities as cities
from handlers.reg import reg_resume
from tests._dbtpl import fast_init_db


KEY = "reg_resume_restart_confirm_text"
YES = "Да, начать заново"
NO = "Нет, продолжить"
_SRC = Path(__file__).resolve().parents[1] / "handlers" / "reg" / "reg_resume.py"
_UID = 10501


class _User:
    def __init__(self, uid):
        self.id = uid


class _Chat:
    def __init__(self, cid):
        self.id = cid


class _Message:
    def __init__(self, uid):
        self.from_user = _User(uid)
        self.chat = _Chat(uid)
        self.sent = []

    async def answer(self, text=None, reply_markup=None, parse_mode=None, *a, **k):
        self.sent.append((text, reply_markup))

    async def edit_reply_markup(self, reply_markup=None):
        return None


class _Callback:
    def __init__(self, uid):
        self.data = "reg_resume:restart"
        self.from_user = _User(uid)
        self.message = _Message(uid)

    async def answer(self, text=None, show_alert=False):
        return None


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_reg_resume_restart_confirm_city.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


def _restart_slice():
    body = _SRC.read_text(encoding="utf-8")
    start = body.index("async def reg_resume_restart")
    end = body.index("async def reg_resume_restart_yes")
    return body[start:end]


async def _fixed_steps(_probe):
    return ["phone"]


def _confirm(city):
    async def load():
        await db.delete_reg_draft(_UID)
        await db.upsert_reg_draft(
            _UID,
            kind="new",
            participant_type="full",
            event_city=city,
            step="phone",
            patch={"full_name": "Анна"},
            source="bot",
        )
        callback = _Callback(_UID)
        await reg_resume.reg_resume_restart(callback, None)
        text, markup = callback.message.sent[-1]
        labels = [
            btn.text
            for row in getattr(markup, "inline_keyboard", None) or []
            for btn in row
        ]
        return text, tuple(labels)

    return asyncio.run(load())


def test_restart_confirm_follows_draft_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на тексте подтверждения."""
    assert cities.is_per_city(KEY) is True
    assert cities.is_per_city("reg_resume_after_restart_text") is False

    fn = _restart_slice()
    call = 'get_setting_typed_for_city(\n            "reg_resume_restart_confirm_text", (draft or {}).get("event_city"),'
    assert call in fn
    assert 'get_setting_typed("reg_resume_restart_confirm_text")' not in fn
    assert fn.index(call) < fn.index("count=count")
    assert f'tr_text("{YES}"' in fn
    assert f'tr_text("{NO}"' in fn

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    saved_steps = reg_resume._get_enabled_steps
    reg_resume._get_enabled_steps = _fixed_steps
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()

        shared = "ОБЩИЙ ({count})"
        own = "ГОРОД ({count})"
        disabled = "ВЫКЛ ({count})"
        buttons = (YES, NO)

        async def seed():
            await db.set_setting("event_city_enabled", "on")
            await db.set_setting(KEY, shared)
            await db.set_setting(cities.per_city_key(KEY, "msk"), own)
            await db.set_setting(cities.per_city_key(KEY, "kzn"), disabled)

        asyncio.run(seed())

        assert _confirm("msk") == ("ГОРОД (1)", buttons)
        assert _confirm("spb") == ("ОБЩИЙ (1)", buttons)
        assert _confirm(None) == ("ОБЩИЙ (1)", buttons)
        assert _confirm("*") == ("ОБЩИЙ (1)", buttons)
        assert _confirm("kzn") == ("ВЫКЛ (1)", buttons)

        async def clear_own():
            await db.set_setting(cities.per_city_key(KEY, "msk"), "")

        asyncio.run(clear_own())
        assert _confirm("msk") == ("ОБЩИЙ (1)", buttons)

        async def restore_and_off():
            await db.set_setting(cities.per_city_key(KEY, "msk"), own)
            await db.set_setting("event_city_enabled", "off")

        asyncio.run(restore_and_off())
        assert _confirm("msk") == ("ОБЩИЙ (1)", buttons)
    finally:
        reg_resume._get_enabled_steps = saved_steps
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded
