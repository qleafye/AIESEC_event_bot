"""Городской тумблер тихих часов при общем «выкл».

Пустое поле города видит общий тумблер. Выключенный модуль городов читает общее
и человека в базе не ищет.
"""
from __future__ import annotations

import asyncio
from datetime import datetime

from config import config
from database import db
from domain.cities import per_city_key
import services.comms.quiet_hours as qh
from tests._dbtpl import fast_init_db

SPB = 2611281
OTHER = 2611282
NOW = datetime(2026, 9, 4, 23, 0)


def _ready(tmp_path, name):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()


def test_city_toggle_on_defers_only_that_delegate(tmp_path):
    _ready(tmp_path, "qh_city_toggle.db")

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("quiet_hours_enabled", "off")
        await db.set_setting(per_city_key("quiet_hours_enabled", "spb"), "on")
        await db.set_setting(per_city_key("quiet_hours_start", "spb"), "22:00")
        await db.set_setting(per_city_key("quiet_hours_end", "spb"), "08:00")
        await db.set_setting(per_city_key("quiet_hours_enabled", "msk"), "")
        await db.add_user({
            "telegram_id": SPB, "event_city": "spb",
            "registration_date": "2026-09-04 00:00:00",
        })
        await db.add_user({
            "telegram_id": OTHER, "event_city": "msk",
            "registration_date": "2026-09-04 00:00:00",
        })
        own = await qh.defer_until(NOW, SPB)
        other = await qh.defer_until(NOW, OTHER)
        assert own == datetime(2026, 9, 5, 8, 0)
        assert other is None

    asyncio.run(scenario())


def test_module_off_does_not_call_get_user(tmp_path, monkeypatch):
    _ready(tmp_path, "qh_city_module_off.db")
    calls = []

    async def fake_get_user(uid):
        calls.append(uid)
        return {"event_city": "spb"}

    monkeypatch.setattr(qh, "get_user", fake_get_user)

    async def scenario():
        await db.set_setting("event_city_enabled", "off")
        await db.set_setting("quiet_hours_enabled", "off")
        await db.set_setting(per_city_key("quiet_hours_enabled", "spb"), "on")
        await db.set_setting(per_city_key("quiet_hours_start", "spb"), "00:00")
        await db.set_setting(per_city_key("quiet_hours_end", "spb"), "23:59")
        return await qh.defer_until(NOW, SPB)

    assert asyncio.run(scenario()) is None
    assert calls == []


def test_missing_delegate_or_city_uses_common_quiet_hours(tmp_path):
    _ready(tmp_path, "qh_missing_city.db")

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("quiet_hours_enabled", "on")
        await db.set_setting("quiet_hours_start", "22:00")
        await db.set_setting("quiet_hours_end", "09:00")
        await db.set_setting(per_city_key("quiet_hours_enabled", "msk"), "off")
        morning = datetime(2026, 9, 5, 9, 0)
        assert await qh.defer_until(NOW, OTHER) == morning
        for city in (None, "", "   ", "*", "msk", "unknown-code"):
            await db.add_user({
                "telegram_id": OTHER, "event_city": city,
                "registration_date": "2026-09-04 00:00:00",
            })
            expected = None if city in ("msk", "unknown-code") else morning
            assert await qh.defer_until(NOW, OTHER) == expected, city

    asyncio.run(scenario())
