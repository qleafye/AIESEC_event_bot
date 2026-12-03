"""Личный чат: /widget и запасная кнопка. Выключенный пилот не сбрасывает анкету."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from services.widgets.api import FALLBACK_DATA, EditMessageWidgetData
from services.widgets.probe import (
    GROUP_TEXT,
    OFF_TEXT,
    apply_probe,
    pilot_enabled,
    send_probe,
)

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
