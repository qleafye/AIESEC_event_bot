"""Письмо делегату об отклонённом чеке.

Следующий шаг называет кнопку «Оплата» меню этого делегата и прикладывает меню,
если кнопка сейчас есть. Иначе честно говорит, что кнопки нет. Живёт рядом с
`admin_moderation.py`, чтобы тот файл не рос из-за текста письма.
"""
from __future__ import annotations

import html as html_module
import logging

from database.db import get_user
from keyboards.builders import get_main_menu_kb

logger = logging.getLogger(__name__)


async def receipt_reupload_step(uid: int) -> tuple[str, object | None]:
    """Текст шага и клавиатура главного меню (её несёт и отложенное письмо)."""
    from services.bot.menu_labels import caption_for, default_caption

    user = await get_user(uid)
    label = (await caption_for("menu_payment", (user or {}).get("event_city")) or "").strip()
    if not label:
        label = default_caption("menu_payment") or "💳 Оплата"
    try:
        menu = await get_main_menu_kb(uid)
    except Exception as exc:
        logger.error("receipt reject menu failed for %s: %s", uid, type(exc).__name__)
        menu = None
    shown = {
        button.text
        for row in (getattr(menu, "keyboard", None) or [])
        for button in row
    }
    if label in shown:
        step = (
            f"Следующий шаг: нажмите «{html_module.escape(label)}» "
            "и пришлите новый файл или фото."
        )
    else:
        step = (
            "Кнопка оплаты в меню сейчас не показана. "
            "Повторная загрузка откроется, когда эта кнопка появится в меню."
        )
    return step, menu


async def notify_receipt_rejected(bot, uid: int, reason_text: str):
    """Отправляет сейчас или кладёт в тихие часы. Возвращает момент, по которому
    считалось окно — менеджеру нужна та же отметка «доставим утром»."""
    from services.comms import quiet_hours
    from services.scheduler import _now_moscow_naive

    user_msg = "❌ Чек отклонён."
    if reason_text and reason_text != "-":
        user_msg += f" Причина: {html_module.escape(reason_text)}"
    step, pay_kb = await receipt_reupload_step(uid)
    user_msg += f"\n\n{step}"
    quiet_now = _now_moscow_naive()
    try:
        await quiet_hours.send_or_queue_text(
            quiet_now, uid, user_msg,
            sender=lambda: bot.send_message(
                uid, user_msg, parse_mode="HTML", reply_markup=pay_kb,
            ),
            reply_markup=pay_kb,
        )
    except Exception as exc:
        logger.error(f"Failed to notify user {uid} of receipt rejection: {exc}")
    return quiet_now
