"""Тот же админ на сводке анкеты меняет дату закрытия города и черновик остаётся.

`settings_edit:city_reg_close_date` открывает обычный ввод. Плохая дата держит
`EditSetting` и снимок сводки. Сохранение и «-» пишут настройку и возвращают
`Registration.confirm` с теми же данными. «Отмена» и /admin возвращают черновик,
дату не трогая. Чужой мастер зарезервированный ключ не забирает. Без сводки
правка настройки как раньше. Прогон сохранения — через общий Dispatcher.
"""
import asyncio
from contextlib import ExitStack

from aiogram import Bot
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message

import domain.cities as cities
from database.db import get_setting
from handlers.reg import reg_flow
from handlers.settings import admin_settings
from handlers.settings.reg_confirm_guard import SNAPSHOT_KEY, RegConfirmSettingsBridge
from handlers.states import EditSetting, LookupAdmin, Registration
from tests.test_admin_sections_ia20 import _enable_cities
from tests.test_refac_snapshot_260816 import (
    _full_dispatcher, _make_callback_update, _make_message_update, _spied,
)
from tests.test_roles_phase8 import ADMIN_ID, STRANGER_ID, _roles_ready

TOKEN = "123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
DRAFT = {"full_name": "Аня Тестова", "phone": "+79990001122"}
CLOSE_DATE = "01.10.2026"


def _quiet_telegram(monkeypatch):
    async def edit_text(self, *args, **kwargs):
        return self

    async def answer_message(self, *args, **kwargs):
        return self

    async def answer_callback(self, text=None, show_alert=False, **kwargs):
        return None

    monkeypatch.setattr(Message, "edit_text", edit_text)
    monkeypatch.setattr(Message, "answer", answer_message)
    monkeypatch.setattr(CallbackQuery, "answer", answer_callback)


class _Drive:
    def __init__(self, user_id=ADMIN_ID):
        self.user_id = user_id
        self.dp = _full_dispatcher()
        self.bot = Bot(token=TOKEN)
        self.fsm = self.dp.fsm.resolve_context(self.bot, chat_id=user_id, user_id=user_id)
        self._n = 100

    async def close(self):
        await self.fsm.set_state(None)
        await self.fsm.set_data({})
        await self.bot.session.close()

    async def arm(self):
        await self.fsm.set_state(Registration.confirm)
        await self.fsm.set_data(dict(DRAFT))

    async def cb(self, data):
        self._n += 1
        await self.dp.feed_update(
            self.bot, _make_callback_update(self._n, data, self.user_id),
        )

    async def msg(self, text):
        self._n += 1
        await self.dp.feed_update(
            self.bot, _make_message_update(self._n, text, self.user_id),
        )

    async def snap(self):
        return await self.fsm.get_state(), await self.fsm.get_data()


def _memory_state():
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def test_city_reg_close_date_saves_opens_and_restores_draft(tmp_path, monkeypatch):
    _roles_ready(tmp_path)
    _enable_cities()
    _quiet_telegram(monkeypatch)
    code = cities.city_codes()[0]

    async def go():
        assert await cities.set_admin_city(ADMIN_ID, code)
        drive = _Drive()
        try:
            await drive.arm()
            await drive.cb("settings_edit:city_reg_close_date")
            assert await drive.snap() == (Registration.confirm.state, DRAFT)
            await drive.cb("settings_edit_city:city_reg_close_date")
            editing_state, editing = await drive.snap()
            composed = cities.per_city_key("city_reg_close_date", code)
            assert editing_state == EditSetting.waiting_for_value.state
            assert editing["setting_key"] == composed
            assert "full_name" not in editing

            await drive.msg("завтра")
            assert await drive.snap() == (editing_state, editing)
            assert await get_setting(composed) is None

            await drive.msg(CLOSE_DATE)
            assert await drive.snap() == (Registration.confirm.state, DRAFT)
            assert await get_setting(composed) == CLOSE_DATE

            await drive.cb("settings_edit:city_reg_close_date")
            await drive.cb("settings_edit_city:city_reg_close_date")
            await drive.msg("-")
            assert await drive.snap() == (Registration.confirm.state, DRAFT)
            assert await get_setting(composed) is None

            with ExitStack() as stack:
                ok = stack.enter_context(_spied(reg_flow, "message", "process_confirm_ok"))
                other = stack.enter_context(_spied(admin_settings, "message", "settings_edit_value"))
                await drive.msg("Всё верно")
                assert len(ok) == 1
                assert not other
        finally:
            await drive.close()

    asyncio.run(go())


def test_cancel_city_edit_restores_draft_without_writing(tmp_path, monkeypatch):
    _roles_ready(tmp_path)
    _enable_cities()
    _quiet_telegram(monkeypatch)
    code = cities.city_codes()[0]

    async def go():
        assert await cities.set_admin_city(ADMIN_ID, code)
        drive = _Drive()
        try:
            await drive.arm()
            await drive.cb("settings_edit:city_reg_close_date")
            await drive.cb("settings_edit_city:city_reg_close_date")
            _state, editing = await drive.snap()
            composed = editing["setting_key"]
            await drive.cb("settings_edit:city_reg_close_date")
            state, data = await drive.snap()
            return state, data, await get_setting(composed)
        finally:
            await drive.close()

    state, data, stored = asyncio.run(go())
    assert state == Registration.confirm.state
    assert data == DRAFT
    assert stored is None


def test_admin_exit_during_edit_restores_draft(tmp_path, monkeypatch):
    _roles_ready(tmp_path)
    _enable_cities()
    _quiet_telegram(monkeypatch)
    code = cities.city_codes()[0]

    async def go():
        assert await cities.set_admin_city(ADMIN_ID, code)
        drive = _Drive()
        try:
            await drive.arm()
            await drive.cb("settings_edit:city_reg_close_date")
            await drive.cb("settings_edit_city:city_reg_close_date")
            _state, editing = await drive.snap()
            composed = editing["setting_key"]
            await drive.msg("/admin")
            state, data = await drive.snap()
            return state, data, await get_setting(composed)
        finally:
            await drive.close()

    state, data, stored = asyncio.run(go())
    assert state == Registration.confirm.state
    assert data == DRAFT
    assert stored is None


def test_stranger_settings_click_keeps_confirm(tmp_path, monkeypatch):
    _roles_ready(tmp_path)
    _quiet_telegram(monkeypatch)

    async def go():
        drive = _Drive(STRANGER_ID)
        try:
            await drive.arm()
            await drive.cb("settings_edit:city_reg_close_date")
            await drive.cb("settings_edit_city:city_reg_close_date")
            return await drive.snap()
        finally:
            await drive.close()

    assert asyncio.run(go()) == (Registration.confirm.state, DRAFT)


def test_admin_without_confirm_still_edits(tmp_path, monkeypatch):
    _roles_ready(tmp_path)
    _quiet_telegram(monkeypatch)

    async def go():
        drive = _Drive()
        try:
            await drive.fsm.set_state(None)
            await drive.fsm.set_data({})
            await drive.cb("settings_edit:miniapp_open_button")
            editing = await drive.snap()
            await drive.fsm.set_state(EditSetting.waiting_for_value)
            await drive.fsm.update_data(setting_key="miniapp_open_button")
            await drive.cb("settings_cancel")
            return editing, await drive.snap()
        finally:
            await drive.close()

    editing, (state, data) = asyncio.run(go())
    assert editing == (EditSetting.waiting_for_value.state, {"setting_key": "miniapp_open_button"})
    assert state is None
    assert data == {}


def test_snapshot_is_not_put_into_another_wizard():
    async def go():
        bridge = RegConfirmSettingsBridge()
        state = _memory_state()
        await state.set_state(EditSetting.waiting_for_value)
        await state.set_data({
            "setting_key": "city_reg_close_date",
            SNAPSHOT_KEY: dict(DRAFT),
        })

        async def leave(event, data):
            await state.set_state(LookupAdmin.search)
            await state.set_data({
                "lookup_mode": "pin",
                "lookup_kind": "uni",
                SNAPSHOT_KEY: dict(DRAFT),
            })

        class _Event:
            data = "settings_edit:city_reg_close_date"

        await bridge(leave, _Event(), {"state": state})
        left = await state.get_state(), await state.get_data()

        state2 = _memory_state()
        await state2.set_state(EditSetting.waiting_for_value)
        await state2.set_data({"setting_key": "x", SNAPSHOT_KEY: dict(DRAFT)})

        async def leave_clean(event, data):
            await state2.set_state(LookupAdmin.search)
            await state2.set_data({"lookup_mode": "pin"})

        await bridge(leave_clean, _Event(), {"state": state2})
        clean = await state2.get_state(), await state2.get_data()
        return left, clean

    left, clean = asyncio.run(go())
    assert left[0] == LookupAdmin.search.state
    assert left[1] == {"lookup_mode": "pin", "lookup_kind": "uni"}
    assert clean == (LookupAdmin.search.state, {"lookup_mode": "pin"})


def test_skip_after_clear_restores_draft_and_propagates():
    async def go():
        bridge = RegConfirmSettingsBridge()
        state = _memory_state()
        await state.set_state(EditSetting.waiting_for_value)
        await state.set_data({"setting_key": "city_reg_close_date", SNAPSHOT_KEY: dict(DRAFT)})

        async def bail(event, data):
            await state.clear()
            raise SkipHandler()

        class _Event:
            data = "ignored"

        try:
            await bridge(bail, _Event(), {"state": state})
        except SkipHandler:
            return await state.get_state(), await state.get_data()
        return None

    assert asyncio.run(go()) == (Registration.confirm.state, DRAFT)
