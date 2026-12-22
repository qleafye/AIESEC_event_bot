"""Письмо делегату об отклонённом чеке."""
from __future__ import annotations

import html as html_module
import logging
from types import SimpleNamespace

from database.db import settings_snapshot
from keyboards.builders import get_main_menu_kb
from keyboards.menu_dynamic import menu_key_for_text
from services.i18n import i18n

logger = logging.getLogger(__name__)


@settings_snapshot()
async def receipt_reupload_step(uid: int, *, lang: str | None = None) -> tuple[str, object | None]:
    """Текст шага и клавиатура главного меню (её несёт и отложенное письмо)."""
    if lang is None:
        lang = await i18n.delegate_lang(uid)
    menu = None
    try:
        menu = await get_main_menu_kb(uid)
        # A reply-keyboard tap arrives as a text message. Use the same resolver as its router.
        sender = SimpleNamespace(id=uid)
        for row in reversed(menu.keyboard):
            for button in row:
                message = SimpleNamespace(from_user=sender)
                if await menu_key_for_text(button.text, message) == "menu_payment":
                    step = i18n.tr(
                        "Следующий шаг: нажмите «{menu}» и пришлите новый файл или фото.", lang, {},
                    )
                    return step.replace("{menu}", html_module.escape(button.text)), menu
    except Exception as exc:
        logger.error("receipt reject menu failed (%s)", type(exc).__name__)
    step = i18n.tr(
        "Загрузка чека через меню сейчас недоступна. Уточните дальнейшие шаги у организаторов.",
        lang, {},
    )
    return step, menu


async def notify_receipt_rejected(bot, uid: int, reason_text: str, *, token: str, reviewer: int):
    """Возвращает менеджеру результат отправки по конкретному решению."""
    from services.applications.receipt_delivery import send_receipt_notice
    from services.scheduler import _now_moscow_naive

    lang = await i18n.delegate_lang(uid)
    user_msg = i18n.tr("❌ Чек отклонён.", lang, {})
    if reason_text and reason_text != "-":
        reason_label = i18n.tr("Причина:", lang, {})
        user_msg += f" {reason_label} {html_module.escape(reason_text)}"
    step, pay_kb = await receipt_reupload_step(uid, lang=lang)
    user_msg += f"\n\n{step}"
    return await send_receipt_notice(
        bot, _now_moscow_naive(), uid, status="not_paid", token=token,
        reviewer=reviewer, text=user_msg, menu=pay_kb,
    )
