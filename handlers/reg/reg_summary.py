"""Сводка анкеты в чате «Проверь свои ответы» + «Всё верно / Изменить».

Приёмка 09.10: общая для ответа на последний шаг (`registration._advance`) и «Продолжить»
дочитанной анкеты (`reg_resume.resume_from_draft`, маркер `reg_engine.STEP_DONE`). Вынесена из
`handlers/registration.py` (агрегатор у потолка размера). Хендлеров нет — только функция,
золотой снимок порядка регистрации не меняется.
"""
from aiogram import types
from aiogram.fsm.context import FSMContext

from handlers.i18n import reg_i18n
from handlers.states import Registration
from keyboards.builders import get_confirm_kb


async def show_text_summary(message: types.Message, state: FSMContext, data: dict) -> None:
    """Обычная сводка «Проверь свои ответы» и клавиатура «Всё верно / Изменить».

    Подписи переводятся здесь: составная строка не найдётся в карте переводов целиком.
    Строка «Город форума» приходит из `reg_city_gate.summary_data`.
    `_build_summary`/`_safe_answer` берутся через модуль `registration` в момент вызова."""
    from handlers import registration
    from handlers.reg.reg_city_gate import summary_data

    lang, tr_map = await reg_i18n.ctx_for(message)
    value_maps = await reg_i18n.summary_value_maps(lang, tr_map, data.get("event_city"))
    summary = registration._build_summary(await summary_data(data), lang, tr_map, value_maps)
    await registration._safe_answer(message, summary, reply_markup=get_confirm_kb(), parse_mode="HTML")
    await state.set_state(Registration.confirm)


async def show_summary(message: types.Message, state: FSMContext, data: dict) -> None:
    """Финал анкеты. В пилоте личного чата — карточка, иначе прежняя сводка."""
    from services.widgets.probe import pilot_enabled
    from services.widgets.summary import send_summary_card

    private = getattr(getattr(message, "chat", None), "type", None) == "private"
    if private and await pilot_enabled():
        await send_summary_card(message, state, data)
        return
    await show_text_summary(message, state, data)
