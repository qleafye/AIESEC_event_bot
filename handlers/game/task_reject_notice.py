"""Письмо делегату об отклонённой сдаче из чата менеджера.

Текст и кнопка — `services.game.reject_step`. Здесь только HTML и клавиатура
aiogram, чтобы `admin_gamification.py` не рос из-за этого письма.
"""
from __future__ import annotations

import html as html_module

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database.db import task_title
from services.game.coins_notify import send_game_decision
from services.game.reject_step import resubmit_sentence, submission_reject_step


async def notify_task_rejected(bot, user_id: int, task: dict, reason: str | None) -> None:
    """`reason is None` — менеджер прислал «-», строки причины нет.

    Ошибка отправки пробрасывается: вызывающий пишет её в лог и не откатывает отказ.
    Кнопка уходит и в очередь тихих часов (`reply_markup` у `send_game_text`)."""
    user_msg = f"❌ Задание «{html_module.escape(task_title(task))}» отклонено."
    if reason:
        user_msg += f"\n\nПричина: {html_module.escape(reason)}"
    step, button = await submission_reject_step(task, user_id)
    markup = None
    if button is not None:
        step = resubmit_sentence(html_module.escape(button["text"]))
        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=button["text"], callback_data=button["callback_data"]),
        ]])
    user_msg += f"\n\n{step}"
    extra = {"reply_markup": markup} if markup is not None else {}
    await send_game_decision(
        user_id, user_msg,
        lambda: bot.send_message(user_id, user_msg, parse_mode="HTML", reply_markup=markup),
        **extra,
    )
