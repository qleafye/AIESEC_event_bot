"""Подтверждение записи настройки, в том числе при отказе Telegram принять меню."""
import html
import logging

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from domain.settings.ops import base_setting_key
from domain.settings.schema import SETTINGS_SCHEMA
from handlers.settings.admin_feature_screen import clip_visible_html, visible_utf16_length

logger = logging.getLogger(__name__)


def saved_text(key: str, value: str) -> str:
    if value == "-":
        return "✅ Настройка сброшена."
    base = base_setting_key(key)
    entry = SETTINGS_SCHEMA.get(base, {})
    if entry.get("type") != "int" or entry.get("sensitive"):
        return "✅ Сохранено."
    label = html.escape(entry.get("label") or "Значение")
    shown = html.escape(value)
    if base == "pending_reminder_interval":
        seconds = int(value)
        period = (f"{seconds // 3600} ч" if seconds % 3600 == 0 else
                  f"{seconds // 60} мин" if seconds % 60 == 0 else f"{seconds} с")
        return f"✅ Интервал сводки о заявках сохранён — {period} ({seconds} сек.)."
    if base == "reg_submit_digest_max_minutes" and value == "0":
        return "✅ Ограничение ожидания сводки снято."
    return f"✅ Сохранено. {label} — <b>{shown}</b>."


async def send_saved(message, key: str, value: str, text: str, kb, warning: str = "") -> None:
    note = saved_text(key, value)
    result = f"{note}{warning}\n\n{text}"
    if visible_utf16_length(result) > 4096:
        await message.answer(clip_visible_html(note + warning, 4096), parse_mode="HTML")
        note = ""
        result = text
    try:
        await message.answer(result, parse_mode="HTML", reply_markup=kb)
    except TelegramBadRequest:
        # Значение уже в базе. Повторять запись и побочные действия нельзя.
        logger.warning("Telegram отклонил экран после записи %s", base_setting_key(key))
        back = InlineKeyboardButton(text="К настройкам", callback_data="admin_settings")
        await message.answer(
            (note + "\n" if note else "") + "Не удалось показать меню. Откройте настройки заново.",
            parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[back]]),
        )
