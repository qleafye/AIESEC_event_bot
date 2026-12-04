"""На время правки настройки сохраняем данные последнего шага анкеты в FSM редактора."""
from __future__ import annotations

from copy import deepcopy

from aiogram import BaseMiddleware
from aiogram.fsm.context import FSMContext
from aiogram.types import TelegramObject

from handlers.states import Registration

# Не ключ настройки и не поле анкеты. Хендлеры читают свои поля по имени.
SNAPSHOT_KEY = "_reg_confirm_snapshot"

# Поиск настройки — тот же ввод с экрана настроек, не отдельный мастер.
_HOLD_GROUPS = frozenset({"EditSetting", "SettingsSearch"})


def _group(raw: str | None) -> str | None:
    if not raw:
        return None
    return raw.split(":", 1)[0]


def _settings_callback(event: TelegramObject) -> bool:
    data = getattr(event, "data", None)
    return isinstance(data, str) and (
        data.startswith("settings_") or data.startswith("consent_pdf_set:")
    )


async def _reconcile(state: FSMContext, snapshot: dict) -> None:
    new_state = await state.get_state()
    group = _group(new_state)
    if group in _HOLD_GROUPS:
        fresh = await state.get_data()
        if fresh.get(SNAPSHOT_KEY) != snapshot:
            await state.update_data({SNAPSHOT_KEY: snapshot})
        return
    if new_state is None:
        await state.set_data(snapshot)
        await state.set_state(Registration.confirm)
        return
    if new_state == Registration.confirm.state:
        return
    fresh = await state.get_data()
    if SNAPSHOT_KEY in fresh:
        await state.set_data({key: value for key, value in fresh.items() if key != SNAPSHOT_KEY})


class RegConfirmSettingsBridge(BaseMiddleware):
    """Внутренний middleware: снимок сводки вокруг обычных хендлеров настроек."""

    async def __call__(self, handler, event: TelegramObject, data: dict):
        state = data.get("state")
        if not isinstance(state, FSMContext):
            return await handler(event, data)
        before = data.get("raw_state")
        if "raw_state" not in data or (before is None and _settings_callback(event)):
            before = await state.get_state()
        if before == Registration.confirm.state and _settings_callback(event):
            snapshot = await state.get_data()
        elif _group(before) in _HOLD_GROUPS:
            snapshot = (await state.get_data()).get(SNAPSHOT_KEY)
        else:
            return await handler(event, data)
        if not isinstance(snapshot, dict):
            return await handler(event, data)
        snapshot = deepcopy(snapshot)
        try:
            return await handler(event, data)
        finally:
            await _reconcile(state, snapshot)
