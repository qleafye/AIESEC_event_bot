"""Срок оплаты в реальных Telegram- и Mini App-редакторах."""
import asyncio
from contextlib import closing
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from aiogram import Bot
from aiogram.types import CallbackQuery, Message

from config import config
from domain.cities import ALL_CITIES, get_setting_typed_for_city, per_city_key, set_admin_city
from domain.payment import delegate_payment_expired
from domain.settings.schema import _parse_setting
from domain.settings.validation import validate_setting_value
from handlers.access.admin_caps import DENIAL_TEXT
from handlers.states import EditSetting
from services.infra import timeutil
from tests.test_miniapp_routes import ADMIN_ID, GAME_MANAGER_ID, _cfg, _client, _hdr, _seed, _use_tmp_db
from tests.test_refac_snapshot_260816 import _full_dispatcher, _make_callback_update, _make_message_update


KEY = "payment_deadline"
SPB = "spb"
TYUMEN = "tyumen"
CITY_MANAGER = 900610
GLOBAL_MANAGER = 900611
GLOBAL = "29.02.2028 00:00"
LOCAL = "29.02.2028 23:59"
GLOBAL_DT = datetime(2028, 2, 29)
LOCAL_DT = datetime(2028, 2, 29, 23, 59)
INVALID = ("31.04.2028 12:00", "28.02.2028", "29.02.2027 12:00", "28.02.2028 24:00", "28.02.2028 23:60")
EDIT = "settings_edit:payment_deadline"
CITY_EDIT = "settings_edit_city:payment_deadline"


@pytest.fixture(params=["forum", "conference"])
def deadline_db(tmp_path, monkeypatch, request):
    async def no_external_call(*args, **kwargs):
        raise AssertionError("Unexpected Telegram API call")

    monkeypatch.setattr(Bot, "__call__", no_external_call)
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID])
    monkeypatch.setattr(config, "EVENT_CITIES", "msk|Москва|;spb|Санкт-Петербург|СПб;tyumen|Тюмень|Тюмень")
    path = _use_tmp_db(tmp_path)
    _seed(
        staff=[
            (GLOBAL_MANAGER, "reg_manager", None),
            (CITY_MANAGER, "reg_manager", SPB),
            (GAME_MANAGER_ID, "game_manager", SPB),
        ],
        settings={
            "event_type": request.param,
            "event_city_enabled": "on",
            "miniapp_enabled": "on",
            "payment_enabled": "on",
            "role_caps_reg_manager": "moderate_reg\nsettings",
            "role_caps_game_manager": "moderate_game",
        },
    )
    return path


def _storage(path):
    keys = (KEY, per_city_key(KEY, SPB), per_city_key(KEY, TYUMEN))
    with closing(sqlite3.connect(path)) as conn:
        raw = dict(conn.execute(
            "SELECT key, value FROM bot_settings WHERE key IN (?, ?, ?)", keys,
        ))
        audit = conn.execute(
            "SELECT admin_id, action, setting_key, old_value, new_value FROM staff_audit "
            "WHERE setting_key IN (?, ?, ?) ORDER BY id", keys,
        ).fetchall()
    return raw, audit


async def _typed():
    # Каждый вызов вне settings_snapshot обработчика открывает новое соединение.
    return [await get_setting_typed_for_city(KEY, city) for city in (None, SPB, TYUMEN)]


async def _assert_moscow_boundary(monkeypatch, city, deadline):
    user = {"event_city": city, "payment_status": "not_paid"}
    instant = deadline.replace(tzinfo=timeutil.MOSCOW_TZ).astimezone(timezone.utc)
    for seconds, expired in ((-1, False), (0, True), (1, True)):
        wall_clock = timeutil.msk_from_timestamp((instant + timedelta(seconds=seconds)).timestamp())
        assert wall_clock == deadline + timedelta(seconds=seconds)
        with monkeypatch.context() as clock:
            clock.setattr(timeutil, "msk_now", lambda now=wall_clock: now)
            assert await delegate_payment_expired(user) is expired


@pytest.fixture
def telegram(monkeypatch):
    outbound = []

    async def record_message(self, text, *, reply_markup=None, **kwargs):
        outbound.append((text, reply_markup))

    async def record_callback(self, text=None, **kwargs):
        if text:
            outbound.append((text, None))

    monkeypatch.setattr(Message, "edit_text", record_message)
    monkeypatch.setattr(Message, "answer", record_message)
    monkeypatch.setattr(CallbackQuery, "answer", record_callback)
    return outbound


def _callbacks(outbound):
    markup = next(markup for _, markup in reversed(outbound) if markup is not None)
    return [button.callback_data for row in markup.inline_keyboard for button in row if button.callback_data]


def test_telegram_payment_deadline_calendar_and_city_scope(deadline_db, telegram, monkeypatch):
    path = deadline_db
    spb_key = per_city_key(KEY, SPB)
    tyumen_key = per_city_key(KEY, TYUMEN)

    async def scenario():
        assert await set_admin_city(GLOBAL_MANAGER, ALL_CITIES)
        bot = Bot(token="123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
        dp = _full_dispatcher()
        sequence = iter(range(100, 160))

        async def click(data, actor=GLOBAL_MANAGER):
            telegram.clear()
            await dp.feed_update(bot, _make_callback_update(next(sequence), data, actor))

        async def send(value, actor=GLOBAL_MANAGER):
            telegram.clear()
            await dp.feed_update(bot, _make_message_update(next(sequence), value, actor))

        def fsm(actor):
            return dp.fsm.resolve_context(bot, chat_id=actor, user_id=actor)

        async def reject_bad_values(actor):
            before = _storage(path)
            typed_before = await _typed()
            state = fsm(actor)
            for value in INVALID:
                await send(value, actor)
                assert (_storage(path), await _typed()) == (before, typed_before)
                assert telegram and "ДД.ММ.ГГГГ ЧЧ:ММ" in telegram[0][0], value
                assert not any("✅ Сохранено" in message for message, _ in telegram)
                assert await state.get_state() == EditSetting.waiting_for_value.state

        try:
            await click("settings_group:pay")
            assert EDIT in _callbacks(telegram)
            await click(EDIT)
            assert await fsm(GLOBAL_MANAGER).get_state() == EditSetting.waiting_for_value.state
            await send(GLOBAL)
            assert telegram[0][0].startswith("✅ Сохранено")
            assert _storage(path) == ({KEY: GLOBAL}, [(GLOBAL_MANAGER, "set", KEY, None, GLOBAL)])
            assert await _typed() == [GLOBAL_DT, GLOBAL_DT, GLOBAL_DT]
            await _assert_moscow_boundary(monkeypatch, TYUMEN, GLOBAL_DT)

            await click(EDIT)
            assert "settings_cancel" in _callbacks(telegram)
            await reject_bad_values(GLOBAL_MANAGER)
            await click("settings_cancel")
            assert await fsm(GLOBAL_MANAGER).get_state() is None

            before = _storage(path)
            await click(EDIT, GAME_MANAGER_ID)
            assert any(DENIAL_TEXT in message for message, _ in telegram)
            assert await fsm(GAME_MANAGER_ID).get_state() is None
            await click(f"settings_edit_all:{KEY}", CITY_MANAGER)
            assert await fsm(CITY_MANAGER).get_state() is None
            assert _storage(path) == before

            await click(EDIT, CITY_MANAGER)
            assert CITY_EDIT in _callbacks(telegram)
            await click(CITY_EDIT, CITY_MANAGER)
            assert (await fsm(CITY_MANAGER).get_data())["setting_key"] == spb_key
            await send(LOCAL, CITY_MANAGER)
            assert telegram[0][0].startswith("✅ Сохранено")
            assert _storage(path) == (
                {KEY: GLOBAL, spb_key: LOCAL},
                [(GLOBAL_MANAGER, "set", KEY, None, GLOBAL), (CITY_MANAGER, "set", spb_key, None, LOCAL)],
            )
            assert await _typed() == [GLOBAL_DT, LOCAL_DT, GLOBAL_DT]
            await _assert_moscow_boundary(monkeypatch, SPB, LOCAL_DT)

            await click(CITY_EDIT, CITY_MANAGER)
            reset_callback, cancel = _callbacks(telegram)
            assert reset_callback.startswith("settings_reset_city:")
            await reject_bad_values(CITY_MANAGER)
            await click(cancel, CITY_MANAGER)
            assert await fsm(CITY_MANAGER).get_state() is None
            before = _storage(path)
            await click(f"settings_reset_city_go:{KEY}:{TYUMEN}", CITY_MANAGER)
            assert any("Этот город правит суперадмин" in message for message, _ in telegram)
            assert _storage(path) == before
            assert tyumen_key not in before[0]

            await click(reset_callback, CITY_MANAGER)
            assert GLOBAL in telegram[0][0]
            confirm, back = _callbacks(telegram)
            await click(back, CITY_MANAGER)
            assert _storage(path) == before
            await click(reset_callback, CITY_MANAGER)
            assert confirm in _callbacks(telegram)
            await click(confirm, CITY_MANAGER)
            assert any("как везде" in message for message, _ in telegram)
            assert _storage(path) == ({KEY: GLOBAL}, before[1] + [(CITY_MANAGER, "delete", spb_key, LOCAL, None)])
            assert await _typed() == [GLOBAL_DT, GLOBAL_DT, GLOBAL_DT]
            await _assert_moscow_boundary(monkeypatch, SPB, GLOBAL_DT)
        finally:
            for actor in (GLOBAL_MANAGER, CITY_MANAGER, GAME_MANAGER_ID):
                await fsm(actor).clear()
            await bot.session.close()

    asyncio.run(scenario())


def test_miniapp_payment_deadline_calendar_and_city_scope(deadline_db, monkeypatch):
    path = deadline_db
    spb_key = per_city_key(KEY, SPB)
    tyumen_key = per_city_key(KEY, TYUMEN)

    with _client(_cfg(path)) as client:
        def batch(changes, *, actor=GLOBAL_MANAGER, base=None, confirm=()):
            return client.post("/app/api/admin/settings/batch", headers=_hdr(actor), json={
                "changes": [{"key": key, "value": value} for key, value in changes],
                "base_contract": "local",
                "base": base or {},
                "confirm": list(confirm),
            })

        def body(response):
            assert response.status_code == 200, response.text
            return response.json()

        def reject_bad_values(key, actor):
            before = _storage(path)
            typed_before = asyncio.run(_typed())
            for value in INVALID:
                rejected = body(batch([(key, value)], actor=actor, confirm=(key,)))
                assert (_storage(path), asyncio.run(_typed())) == (before, typed_before)
                assert rejected["saved"] == []
                assert set(rejected["errors"]) == {key}
                assert "ДД.ММ.ГГГГ ЧЧ:ММ" in rejected["errors"][key]
                assert "<code>" not in rejected["errors"][key]
                assert rejected["needs_confirm"] == []

        header = client.post("/app/api/admin/settings/city", headers=_hdr(GLOBAL_MANAGER), json={"code": ALL_CITIES})
        assert header.status_code == 200, header.text
        saved = body(batch([(KEY, GLOBAL)]))
        assert saved["saved"] == [KEY] and saved["errors"] == {}
        assert saved["items"][0]["raw"] == GLOBAL
        assert saved["items"][0]["value"] == GLOBAL_DT.isoformat()
        assert _storage(path) == ({KEY: GLOBAL}, [(GLOBAL_MANAGER, "set", KEY, None, None)])
        assert asyncio.run(_typed()) == [GLOBAL_DT, GLOBAL_DT, GLOBAL_DT]
        asyncio.run(_assert_moscow_boundary(monkeypatch, TYUMEN, GLOBAL_DT))

        reject_bad_values(KEY, GLOBAL_MANAGER)
        rejected = body(batch([(KEY, INVALID[0]), ("event_name", "Синтетическое событие")]))
        assert rejected["saved"] == [] and set(rejected["errors"]) == {KEY}
        with closing(sqlite3.connect(path)) as conn:
            assert conn.execute("SELECT value FROM bot_settings WHERE key = 'event_name'").fetchone() is None
        before = _storage(path)
        forbidden = batch([(KEY, LOCAL)], actor=GAME_MANAGER_ID)
        assert forbidden.status_code == 403 and forbidden.json()["reason"] == "no_cap"
        for key in (KEY, tyumen_key):
            denied = body(batch([(key, LOCAL)], actor=CITY_MANAGER))
            assert denied["saved"] == [] and set(denied["errors"]) == {key}
        assert _storage(path) == before

        saved = body(batch([(spb_key, LOCAL)], actor=CITY_MANAGER, base={spb_key: None}))
        assert saved["saved"] == [spb_key] and saved["errors"] == {}
        assert saved["items"][0]["raw"] == LOCAL
        assert saved["items"][0]["value"] == LOCAL_DT.isoformat()
        assert saved["items"][0]["is_city_override"] is True
        assert _storage(path) == (
            {KEY: GLOBAL, spb_key: LOCAL},
            before[1] + [(CITY_MANAGER, "set", spb_key, None, None)],
        )
        assert asyncio.run(_typed()) == [GLOBAL_DT, LOCAL_DT, GLOBAL_DT]
        asyncio.run(_assert_moscow_boundary(monkeypatch, SPB, LOCAL_DT))

        reject_bad_values(spb_key, CITY_MANAGER)
        before = _storage(path)
        stale = body(batch([(spb_key, None)], actor=CITY_MANAGER, base={spb_key: None}))
        assert stale["saved"] == [] and stale["stale"][0]["key"] == spb_key
        assert _storage(path) == before

        reset = body(batch([(spb_key, None)], actor=CITY_MANAGER, base={spb_key: None}, confirm=(spb_key,)))
        assert reset["saved"] == [spb_key] and reset["errors"] == {} and reset["stale"] == []
        assert reset["items"][0]["raw"] == GLOBAL
        assert reset["items"][0]["local_raw"] is None
        assert reset["items"][0]["is_city_override"] is False
        assert _storage(path) == ({KEY: GLOBAL}, before[1] + [(CITY_MANAGER, "delete", spb_key, None, None)])
        assert asyncio.run(_typed()) == [GLOBAL_DT, GLOBAL_DT, GLOBAL_DT]


@pytest.mark.parametrize(("key", "supplied", "stored", "invalid"), [
    ("session_enroll_deadline", "1.9.2028 9:05", "01.09.2028 09:05", "01.09.2028"),
    ("interview_window_start", GLOBAL, GLOBAL, "29.02.2027 00:00"),
    ("interview_window_end", LOCAL, LOCAL, "29.02.2028 23:60"),
    ("forum_date", "29.2.2028", "29.02.2028", GLOBAL),
    ("city_reg_close_date", "29.2.2028", "29.02.2028", "29.02.2027"),
    ("amb_count_deadline", "2028-02-29 23:59", "2028-02-29 23:59", LOCAL),
    ("amb_count_deadline", "нет", "", "2027-02-29 23:59"),
])
def test_other_date_editors_keep_their_formats(key, supplied, stored, invalid):
    assert validate_setting_value(key, supplied) == (stored, None)
    value, error = validate_setting_value(key, invalid)
    assert value is None and error


def test_payment_keeps_historical_input_and_four_digit_year():
    assert _parse_setting(KEY, " 1.9.2028 9:05 ") == datetime(2028, 9, 1, 9, 5)
    assert validate_setting_value(KEY, " 1.9.2028 9:05 ") == ("01.09.2028 09:05", None)
    value, error = validate_setting_value(KEY, "1.9.0999 9:05")
    assert error is None and value == "01.09.0999 09:05"
    assert _parse_setting(KEY, value) == datetime(999, 9, 1, 9, 5)
