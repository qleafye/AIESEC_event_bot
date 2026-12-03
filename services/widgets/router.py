"""Личный чат: /widget и запасная кнопка. Выключенный пилот не сбрасывает анкету."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from domain.i18n.ui_en import CANCEL_WORDS
from handlers.states import Registration
from services.widgets.api import FALLBACK_DATA, EditMessageWidgetData
from services.widgets.probe import (
    GROUP_TEXT,
    OFF_TEXT,
    apply_probe,
    pilot_enabled,
    send_probe,
)
from services.widgets.program_card import perform_program, program_action
from services.widgets.summary import apply_name_text, perform, summary_action

router = Router(name="widget_pilot")


@router.message(Command("widget"))
async def widget_command(message: Message, bot) -> None:
    if message.chat.type != "private":
        await message.answer(GROUP_TEXT)
        return
    if not await pilot_enabled():
        await message.answer(OFF_TEXT)
        return
    await send_probe(bot, message.chat.id)


@router.callback_query(F.data == FALLBACK_DATA)
async def widget_fallback(callback: CallbackQuery, bot) -> None:
    message = callback.message
    chat = getattr(message, "chat", None)
    actor = callback.from_user.id if callback.from_user else None
    outcome = await apply_probe(
        chat_id=getattr(chat, "id", None),
        message_id=getattr(message, "message_id", None),
        actor_id=actor,
        chat_type=getattr(chat, "type", None),
        action="t",
        event_token=f"c:{callback.id}",
    )
    await callback.answer(outcome.alert)
    if outcome.chat_data is None or outcome.chat_id is None or outcome.message_id is None:
        return
    try:
        await bot(EditMessageWidgetData(
            chat_id=outcome.chat_id,
            message_id=outcome.message_id,
            chat_data=outcome.chat_data,
        ))
    except TelegramAPIError:
        await bot.send_message(outcome.chat_id, outcome.alert)


@router.callback_query(F.data.startswith("ws:"))
async def summary_callback(callback: CallbackQuery, bot, state: FSMContext) -> None:
    action = summary_action(callback.data)
    message = callback.message
    user = callback.from_user
    if action is None or message is None or user is None:
        await callback.answer("Не понял действие. Нажмите кнопку на карточке.")
        return
    if getattr(getattr(message, "from_user", None), "id", None) != user.id:
        copy = getattr(message, "model_copy", None)
        if copy is not None:
            message = copy(update={"from_user": user})
        else:
            message.from_user = user
    code = await perform(action, message, state, bot)
    toast = {
        "ask": "Напишите имя следующим сообщением.",
        "sent": "Готово. Смотрите сообщение внизу чата.",
        "open": "Полные ответы — следующим сообщением.",
        "hold": "Анкета открыта в приложении.",
        "deny": "Только личный чат.",
    }.get(code, "Не понял действие. Нажмите кнопку на карточке.")
    await callback.answer(toast)


@router.callback_query(F.data.startswith("wg:"))
async def program_callback(callback: CallbackQuery, bot, state: FSMContext) -> None:
    del state
    action = program_action(callback.data)
    message = callback.message
    user = callback.from_user
    if action is None or message is None or user is None:
        await callback.answer("Не понял действие. Нажмите кнопку на карточке.")
        return
    if getattr(getattr(message, "from_user", None), "id", None) != user.id:
        copy = getattr(message, "model_copy", None)
        if copy is not None:
            message = copy(update={"from_user": user})
        else:
            message.from_user = user
    code = await perform_program(
        action, bot=bot, chat_id=message.chat.id, actor_id=user.id,
        message_id=getattr(message, "message_id", None), message=message,
    )
    toast = {
        "ok": "Смотрите это же сообщение.",
        "open": "Полная программа — следующим сообщением.",
        "deny": "Только личный чат.",
    }.get(code, "Не понял действие. Нажмите кнопку на карточке.")
    await callback.answer(toast)


@router.message(StateFilter(Registration.summary_name))
async def summary_name_message(message: Message, state: FSMContext) -> None:
    text = message.text or ""
    if text.startswith("/") or text in CANCEL_WORDS:
        raise SkipHandler()
    if not text.strip():
        await message.answer("Не понял. Напишите фамилию и имя обычным сообщением.")
        return
    await apply_name_text(message, state)
