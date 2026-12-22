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
        logger.error("receipt reject menu failed (%s)", type(exc).__name__)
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


async def notify_receipt_rejected(bot, uid: int, reason_text: str, *, token: str, reviewer: int):
    """Возвращает менеджеру результат отправки по конкретному решению."""
    from services.applications.receipt_delivery import send_receipt_notice
    from services.scheduler import _now_moscow_naive

    user_msg = "❌ Чек отклонён."
    if reason_text and reason_text != "-":
        user_msg += f" Причина: {html_module.escape(reason_text)}"
    step, pay_kb = await receipt_reupload_step(uid)
    user_msg += f"\n\n{step}"
    return await send_receipt_notice(
        bot, _now_moscow_naive(), uid, status="not_paid", token=token,
        reviewer=reviewer, text=user_msg, menu=pay_kb,
    )
