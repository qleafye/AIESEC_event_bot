"""Проверка подстановок `{…}` при сохранении текста настройки в боте и превью после сохранения.

Шов к общему `admin.router` (техника 13-02/13-03): импортируется последней строкой
`handlers/settings/admin_settings.py` и зависит от него односторонне (settings_edit_value импортируется
лениво внутри хендлера, чтобы не было цикла).

Поток. `gate` зовётся из `settings_edit_value` после валидации и до записи. Нашлась пропавшая
или неизвестная подстановка -> ничего не пишем, спрашиваем (состояние
`EditSetting.waiting_for_placeholder_confirm`). «Сохранить всё равно» / «Исправить на …» кладут
итоговый текст в FSM-поле `ph_ack` и повторно прогоняют ТОТ ЖЕ `settings_edit_value` с копией
сообщения: аудит, развилка вкладок, per-city права и возврат на экран идут общим путём.
"""
import logging

from aiogram import F, types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database.db import get_setting
from handlers.admin import router
from handlers.states import EditSetting
from domain.cities import admin_selected_city, split_per_city_key
from domain.settings.ops import needs_delegate_preview, preview_samples, preview_text
from domain.settings.placeholders import TOKEN_RE, check, hint, problem_text
from domain.settings.schema import SETTINGS_SCHEMA

logger = logging.getLogger(__name__)

_QUESTION = "\n\nСохранить всё равно?"


def hint_line(key: str, prompt: str | None = None) -> str:
    """Строка-подсказка для экрана правки (с переводом строки) или пустая."""
    h = hint(key, prompt)
    return f"\n\n{h}" if h else ""


async def _previous_text(key: str):
    """Прежний текст: своё сохранённое значение ключа, иначе общее/default базового ключа."""
    from domain.cities import split_per_city_key
    current = await get_setting(key)
    if current:
        return current
    split = split_per_city_key(key)
    base = split[0] if split else key
    if split:
        current = await get_setting(base)
        if current:
            return current
    default = SETTINGS_SCHEMA.get(base, {}).get("default")
    return default if isinstance(default, str) else None


async def gate(message: types.Message, state: FSMContext, key: str, value: str,
               ack: str | None = None) -> bool:
    """True — вопрос задан, запись отложена. False — можно сохранять."""
    if value == "-" or not isinstance(value, str):
        return False
    if ack is not None and ack == value:
        return False
    result = check(key, value, await _previous_text(key))
    if result.ok:
        return False
    fixes = [[n, s] for n, s in result.unknown if s]
    await state.update_data(ph_key=key, ph_value=value, ph_fixes=fixes)
    await state.set_state(EditSetting.waiting_for_placeholder_confirm)
    rows = []
    if fixes:
        label = "Исправить на {" + fixes[0][1] + "}" if len(fixes) == 1 else "Исправить подсказанным"
        rows.append([InlineKeyboardButton(text=label, callback_data="phchk_fix")])
    rows.append([InlineKeyboardButton(
        text="Оставить как есть" if result.unknown else "Сохранить всё равно", callback_data="phchk_save")])
    if result.missing or not fixes:
        rows.append([InlineKeyboardButton(text="✏️ Исправить", callback_data="phchk_retry")])
    await message.answer(problem_text(key, result) + _QUESTION, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    return True


async def _resave(callback: types.CallbackQuery, state: FSMContext, value: str):
    data = await state.get_data()
    key = data.get("ph_key")
    await state.update_data(ph_ack=value)
    await state.set_state(EditSetting.waiting_for_value)
    await callback.answer()
    from handlers.settings.admin_settings import settings_edit_value
    copy = callback.message.model_copy(update={"text": value, "from_user": callback.from_user, "entities": None})
    logger.info(f"admin {callback.from_user.id}: подтверждено сохранение {key} с подстановками")
    await settings_edit_value(copy, state)


@router.callback_query(F.data == "phchk_save", EditSetting.waiting_for_placeholder_confirm)
async def phchk_save(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    await _resave(callback, state, data["ph_value"])


@router.callback_query(F.data == "phchk_fix", EditSetting.waiting_for_placeholder_confirm)
async def phchk_fix(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    fixes = {n: s for n, s in data.get("ph_fixes") or []}
    fixed = TOKEN_RE.sub(lambda m: "{" + fixes.get(m.group(1), m.group(1)) + "}", data["ph_value"])
    await _resave(callback, state, fixed)


@router.callback_query(F.data == "phchk_retry", EditSetting.waiting_for_placeholder_confirm)
async def phchk_retry(callback: types.CallbackQuery, state: FSMContext):
    await state.update_data(ph_ack=None)
    await state.set_state(EditSetting.waiting_for_value)
    await callback.answer()
    await callback.message.answer("Хорошо, пришлите исправленный текст одним сообщением.")


_PREVIEW_HALF = 1500


def _clip(text: str) -> str:
    if len(text) <= _PREVIEW_HALF:
        return text
    return text[: _PREVIEW_HALF - 1].rstrip() + "…"


async def _factory_text(base: str, city: str | None) -> str:
    """Строки ключа нет. Выключенная оплата отдаёт бесплатный текст, иначе дефолт реестра."""
    from domain.settings.schema import _payment_enabled_for_free_text

    entry = SETTINGS_SCHEMA.get(base) or {}
    free = entry.get("default_free")
    if isinstance(free, str) and await _payment_enabled_for_free_text(city) != "on":
        return free
    default = entry.get("default")
    return default if isinstance(default, str) else ""


async def _text_after_reset(key: str, header: str | None) -> str:
    """Что прочитает делегат после «-».

    Свой ключ города удаляется: дальше читается общий текст, а пустая строка общего
    текста так и остаётся пустой. Нет строки — заводской текст. Общий ключ удаляется,
    но свой текст города шапки остаётся.
    """
    split = split_per_city_key(key)
    base = split[0] if split else key
    if split:
        shared = await get_setting(base)
        if shared is not None:
            return shared
        return await _factory_text(base, split[1])
    from domain.cities import ALL_CITIES, cities_module_on, is_per_city, per_city_key

    if header and header != ALL_CITIES and is_per_city(base) and await cities_module_on():
        override_key = per_city_key(base, header)
        if override_key:
            own = await get_setting(override_key)
            if own:
                return own
    return await _factory_text(base, header)


async def offer_text_preview(message: types.Message, state: FSMContext, key: str, value: str) -> bool:
    """True — экран показан, запись отложена. False — этот текст уже подтверждён или он не письмо."""
    if not needs_delegate_preview(key):
        return False
    data = await state.get_data()
    ack = data.get("text_preview_ack")
    if ack is not None and ack == value:
        await state.update_data(text_preview_ack=None)
        return False
    header = await admin_selected_city(message.from_user.id)
    split = split_per_city_key(key)
    samples = await preview_samples(split[1] if split else header)
    previous = await _previous_text(key)
    was = preview_text(key, previous, samples=samples) if isinstance(previous, str) else ""
    incoming = await _text_after_reset(key, header) if value == "-" else value
    will = preview_text(key, incoming, samples=samples)
    await state.update_data(text_preview_key=key, text_preview_value=value)
    await state.set_state(EditSetting.waiting_for_text_confirm)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Сохранить", callback_data="txtprev_save")],
        [InlineKeyboardButton(text="Не сохранять", callback_data="txtprev_drop")],
    ])
    await message.answer(
        f"Было:\n{_clip(was)}\n\nКак прочитает делегат:\n{_clip(will)}",
        parse_mode=None,
        reply_markup=keyboard,
    )
    return True


async def _commit_preview(callback: types.CallbackQuery, state: FSMContext, value: str):
    await state.update_data(text_preview_ack=value, ph_ack=value)
    await state.set_state(EditSetting.waiting_for_value)
    await callback.answer()
    from handlers.settings.admin_settings import settings_edit_value
    copy = callback.message.model_copy(update={"text": value, "from_user": callback.from_user, "entities": None})
    await settings_edit_value(copy, state)


@router.callback_query(F.data == "txtprev_save", EditSetting.waiting_for_text_confirm)
async def txtprev_save(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    value = data.get("text_preview_value")
    if not isinstance(value, str):
        await state.set_state(EditSetting.waiting_for_value)
        await callback.answer()
        await callback.message.answer("Не вижу текст, который подтверждаем. Пришлите его ещё раз.")
        return
    await _commit_preview(callback, state, value)


@router.callback_query(F.data == "txtprev_drop", EditSetting.waiting_for_text_confirm)
async def txtprev_drop(callback: types.CallbackQuery, state: FSMContext):
    await state.update_data(text_preview_ack=None, text_preview_key=None, text_preview_value=None)
    await state.set_state(EditSetting.waiting_for_value)
    await callback.answer()
    await callback.message.answer("Не сохраняю. Прежний текст на месте.")


@router.message(EditSetting.waiting_for_text_confirm)
async def txtprev_wait(message: types.Message, state: FSMContext):
    await message.answer(
        "Сначала нажмите «Сохранить» или «Не сохранять». Пока кнопку не нажали, текст не меняется."
    )


async def send_preview(message: types.Message, key: str, value: str) -> None:
    """«Так увидит делегат:» после записи — только если экран до записи этот текст не показывал."""
    if needs_delegate_preview(key):
        return
    if not isinstance(value, str) or not TOKEN_RE.search(value):
        return
    # Шапка админа: None (модуль выключен) и «*» (все города) preview_samples оставляет общими.
    city = await admin_selected_city(message.from_user.id)
    shown = preview_text(key, value, samples=await preview_samples(city))
    await message.answer("Так увидит делегат:\n\n" + shown, parse_mode=None)
