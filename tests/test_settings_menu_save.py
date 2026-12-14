"""После ввода числа администратор получает результат даже при отказе Telegram."""
import asyncio
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage

from database import db
from domain.cities import ALL_CITIES, per_city_key, set_admin_city
from domain.settings.schema import get_setting_typed
from handlers.settings import admin_settings as editor
from handlers.settings.admin_feature_screen import visible_utf16_length
from handlers.settings.admin_settings_result import saved_text
from handlers.states import EditSetting
from services.comms import reminders
from tests.test_settings_placeholders_bot_38 import ADMIN, _Cb, _Msg, _ready, _state


def test_summary_interval_invalid_then_save_and_reset(tmp_path):
    _ready(tmp_path)

    async def check():
        await db.set_setting("event_city_enabled", "on")
        await set_admin_city(ADMIN, ALL_CITIES)
        key = "pending_reminder_interval"
        state = _state()
        for value in ("10800", "-"):
            await editor.settings_edit_start(_Cb(f"settings_edit:{key}", _Msg()), state)
            for bad in ("0", "три часа"):
                msg = _Msg(bad)
                await editor.settings_edit_value(msg, state)
                assert msg.sent and await state.get_state() == EditSetting.waiting_for_value.state
            msg = _Msg(value)
            await editor.settings_edit_value(msg, state)
            assert await state.get_state() is None
            assert await get_setting_typed(key) == (1800 if value == "-" else 10800)
            assert ("сброшена" if value == "-" else "3 ч (10800 сек.)") in msg.sent[-1]
            assert visible_utf16_length(msg.sent[-1]) <= 4096
            kb = msg.markups[-1]
            assert len(kb.model_dump_json(exclude_none=True).encode()) <= 6000
            assert any(b.callback_data == "settings_edit:" + key for row in kb.inline_keyboard for b in row)

    asyncio.run(check())


def test_city_timer_survives_telegram_menu_rejection(tmp_path, monkeypatch):
    _ready(tmp_path)

    async def check():
        await db.set_setting("event_city_enabled", "on")
        await set_admin_city(ADMIN, "spb")
        key = "reg_submit_digest_minutes"
        state = _state()
        await editor.settings_edit_city(_Cb(f"settings_edit_city:{key}", _Msg()), state)
        msg = _Msg("27")
        failure = TelegramBadRequest(method=SendMessage(chat_id=ADMIN, text="menu"), message="Bad Request")
        msg.answer = AsyncMock(side_effect=[failure, None])
        save = AsyncMock(wraps=editor.set_setting_by_admin)
        monkeypatch.setattr(editor, "set_setting_by_admin", save)
        await editor.settings_edit_value(msg, state)
        assert await db.get_setting(per_city_key(key, "spb")) == "27"
        assert not await db.get_setting(key)
        assert save.await_count == 1
        assert msg.answer.await_count == 2 and "27" in msg.answer.await_args.args[0]
        assert await state.get_state() is None

    asyncio.run(check())


def test_acknowledgement_does_not_repeat_sensitive_or_free_text():
    assert "private" not in saved_text("vk_community_token", "private")
    assert "private" not in saved_text("start_text", "private")
    assert "снято" in saved_text("reg_submit_digest_max_minutes", "0")


def test_live_interval_change_replaces_sleep_without_sending_twice(tmp_path, monkeypatch):
    _ready(tmp_path)

    async def check():
        changed = asyncio.Event()
        monkeypatch.setattr(reminders, "_interval_changed", changed)
        sleeps = asyncio.Queue()
        releases = asyncio.Event()

        async def hold(seconds):
            sleeps.put_nowait(seconds)
            await releases.wait()

        monkeypatch.setattr(reminders.asyncio, "sleep", hold)
        task = asyncio.create_task(reminders._wait_for_next_summary(1800, changed))
        assert 1790 < await asyncio.wait_for(sleeps.get(), 3) <= 1800
        await editor.set_setting_by_admin(ADMIN, "pending_reminder_interval", "10800")
        assert 10790 < await asyncio.wait_for(sleeps.get(), 3) <= 10800
        assert not task.done()
        releases.set()
        await asyncio.wait_for(task, 3)

    asyncio.run(check())
