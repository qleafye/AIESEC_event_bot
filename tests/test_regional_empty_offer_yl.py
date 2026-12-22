"""Автоматическое предложение переноса при пустой действующей настройке."""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config import config
from database import db
from domain import cities
from handlers.forum import admin_forum_functions
from services import regional_noshow_move as offers
from tests._dbtpl import fast_init_db

TEXT_KEY = "regional_noshow_offer_text"
SOURCE = "test_a"
OTHER = "test_b"
SEASON = "Тестовый сезон"
FORUM_DAY = "03.10.2026"
TICK_DAY = datetime(2026, 10, 4)
ZERO = {"sent": 0, "queued": 0, "muted": 0, "failed": 0, "total": 0}
DELEGATE = 101
OTHER_DELEGATE = 102
ALREADY_OFFERED = 103


@pytest.fixture
def local_offers(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "offers.db"))
    fast_init_db()
    send = AsyncMock()
    bot = SimpleNamespace(send_message=send)
    monkeypatch.setattr(offers, "_bot", lambda: bot)
    saved = cities.all_cities()
    try:
        yield send
    finally:
        cities.set_cities_for_test(saved)


async def _prepare():
    await db.set_setting("event_city_enabled", "on")
    await db.set_setting("event_season", SEASON)
    await db.insert_city("test_target", "Целевой город", "", 0)
    await db.insert_city(SOURCE, "Город А", "", 1)
    await db.insert_city(OTHER, "Город Б", "", 2)
    await cities.reload_cities()
    for city in (SOURCE, OTHER):
        await db.set_setting(cities.per_city_key("forum_date", city), FORUM_DAY)
    await db.set_setting("sos_active_days", "1")
    await db.set_setting("regional_noshow_offer_enabled", "on")


async def _delegate(telegram_id, city):
    await db.add_user({
        "telegram_id": telegram_id,
        "full_name": "Тестовый делегат",
        "event_city": city,
        "registration_date": "2026-10-01 10:00:00",
    })
    async with db._connect() as conn:
        await conn.execute(
            "UPDATE users SET status = 'approved', season = ? WHERE telegram_id = ?",
            (SEASON, telegram_id),
        )
        await conn.commit()


@pytest.mark.parametrize("hour", [12, 23], ids=["send-now", "quiet-hours"])
@pytest.mark.parametrize(
    ("global_text", "city_text"),
    [("", None), (" \n\t ", None), ("Общее предложение", " \n\t ")],
    ids=["empty-global", "blank-global", "blank-city-override"],
)
def test_blank_offer_tick_leaves_delegate_available(
    local_offers, monkeypatch, hour, global_text, city_text,
):
    monkeypatch.setattr(offers, "msk_now", lambda: TICK_DAY.replace(hour=hour))

    async def scenario():
        await _prepare()
        await _delegate(DELEGATE, SOURCE)
        await _delegate(ALREADY_OFFERED, SOURCE)
        assert await db.regional_noshow_move_mark_sent(ALREADY_OFFERED, SOURCE, SEASON, "2026-10-04 10:00:00")
        already_offered = await offers.get_state(ALREADY_OFFERED)
        user = await db.get_user(DELEGATE)
        await db.set_setting("quiet_hours_enabled", "on")
        await db.set_setting("quiet_hours_start", "22:00")
        await db.set_setting("quiet_hours_end", "09:00")
        await db.set_setting(TEXT_KEY, global_text)
        if city_text is not None:
            await db.set_setting(cities.per_city_key(TEXT_KEY, SOURCE), city_text)

        screen, _ = await admin_forum_functions._regional_noshow_cfg_text_kb(SOURCE)
        assert "Рассылка: ✅ Вкл" in screen
        assert "Текст предложения пуст — рассылка НЕ уйдёт" in screen
        assert await offers._run_at_for(SOURCE) == (TICK_DAY.replace(hour=12), None)
        assert await offers._city_still_valid(SOURCE)
        assert await db.regional_noshow_move_pending_ids(city_scope=cities.city_scope(SOURCE)) == [DELEGATE]

        result = await offers._run_job(SOURCE)
        deliveries = (local_offers.await_count, await db.count_pending_delayed_notifications())
        assert (result, *deliveries) == (ZERO, 0, 0)
        assert await offers.get_state(DELEGATE) is None
        assert await db.get_user(DELEGATE) == user
        assert await offers.get_state(ALREADY_OFFERED) == already_offered
        assert await offers.record_decline(ALREADY_OFFERED)

        restored = "Городское предложение {target_city}"
        await db.set_setting(cities.per_city_key(TEXT_KEY, SOURCE), restored)
        result = await offers._run_job(SOURCE)
        assert result == {**ZERO, "sent": int(hour == 12), "queued": int(hour == 23), "total": 1}
        assert await offers.get_state(DELEGATE) is not None
        if hour == 12:
            local_offers.assert_awaited_once()
            assert local_offers.await_args.args == (DELEGATE, "Городское предложение Целевой город")
        else:
            local_offers.assert_not_awaited()
            [entry] = await db.list_due_delayed_notifications("2026-10-05 09:00:00")
            assert entry["user_id"] == DELEGATE
            assert entry["payload"]["text"] == "Городское предложение Целевой город"
        assert await offers._run_job(SOURCE) == ZERO

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("common_text", "expected"),
    [
        (None, "Не получилось на форум в Город А?"),
        ("Общее предложение", "Общее предложение"),
        ("", None),
    ],
    ids=["missing-uses-default", "empty-override-inherits", "blank-inherited"],
)
def test_city_offer_is_independent(local_offers, monkeypatch, common_text, expected):
    monkeypatch.setattr(offers, "msk_now", lambda: TICK_DAY.replace(hour=12))

    async def scenario():
        await _prepare()
        await _delegate(DELEGATE, SOURCE)
        await _delegate(OTHER_DELEGATE, OTHER)
        if common_text is not None:
            await db.set_setting(TEXT_KEY, common_text)
            await db.set_setting(cities.per_city_key(TEXT_KEY, SOURCE), "")
        await db.set_setting(cities.per_city_key(TEXT_KEY, OTHER), "Предложение города Б")

        result = await offers._run_job(SOURCE)
        if expected is None:
            assert result == ZERO
            assert await offers.get_state(DELEGATE) is None
        else:
            assert result["sent"] == 1
            delegate_id, text = local_offers.await_args.args
            assert delegate_id == DELEGATE
            assert text.startswith(expected)

        assert (await offers._run_job(OTHER))["sent"] == 1
        assert local_offers.await_args.args == (OTHER_DELEGATE, "Предложение города Б")
        assert local_offers.await_count == (1 if expected is None else 2)

    asyncio.run(scenario())
