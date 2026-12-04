"""Город на итоге дня менеджерам.

Тумблер может отличаться у города. Время одно, московское, на всё событие.
Пустое поле города — общее значение. None в цикле джобы — это общее, не Москва.
"""
from __future__ import annotations

import asyncio

from config import config
from database import db
from domain.cities import enabled_cities, is_per_city, per_city_key
from services import daily_digest as dd
from tests._dbtpl import fast_init_db


def _ready(tmp_path, name):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()


def _capture(monkeypatch):
    calls = []

    async def fake_send(bot, city):
        calls.append(city)
        return 1

    monkeypatch.setattr(dd, "send_city_digest", fake_send)
    return calls


def test_digest_toggle_is_per_city_and_time_stays_one():
    assert is_per_city("daily_digest_enabled") is True
    assert is_per_city("daily_digest_time") is False


def test_city_on_when_common_off_gets_the_only_digest(tmp_path, monkeypatch):
    _ready(tmp_path, "daily_digest_city_on.db")
    calls = _capture(monkeypatch)

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("daily_digest_enabled", "off")
        await db.set_setting(per_city_key("daily_digest_enabled", "spb"), "on")
        return await dd.daily_digest_job()

    assert asyncio.run(scenario()) == 1
    assert calls == ["spb"]


def test_empty_city_field_when_common_off_sends_nothing(tmp_path, monkeypatch):
    _ready(tmp_path, "daily_digest_city_empty_off.db")
    calls = _capture(monkeypatch)

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("daily_digest_enabled", "off")
        await db.set_setting(per_city_key("daily_digest_enabled", "spb"), "")
        return await dd.daily_digest_job()

    assert asyncio.run(scenario()) == 0
    assert calls == []


def test_city_off_when_common_on_is_skipped_and_empty_field_is_sent(tmp_path, monkeypatch):
    _ready(tmp_path, "daily_digest_city_off.db")
    calls = _capture(monkeypatch)

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("daily_digest_enabled", "on")
        await db.set_setting(per_city_key("daily_digest_enabled", "spb"), "off")
        total = await dd.daily_digest_job()
        codes = [c["code"] for c in await enabled_cities()]
        return total, codes

    total, codes = asyncio.run(scenario())
    assert "spb" in codes and "msk" in codes
    assert "spb" not in calls
    assert "msk" in calls
    assert calls == [code for code in codes if code != "spb"]
    assert total == len(calls)


def test_module_off_and_common_on_sends_one_global_digest(tmp_path, monkeypatch):
    _ready(tmp_path, "daily_digest_city_module_off.db")
    calls = _capture(monkeypatch)

    async def scenario():
        await db.set_setting("daily_digest_enabled", "on")
        return await dd.daily_digest_job()

    assert asyncio.run(scenario()) == 1
    assert calls == [None]
