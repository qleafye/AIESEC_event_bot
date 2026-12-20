"""Кнопка канала после новой заявки в чате.

Меню остаётся на сообщении «заявка принята». Ссылка — отдельным сообщением
с inline-кнопкой из services.registration.channel.channel_cta, без второй
reply-клавиатуры. Сбой не роняет уже сохранённую заявку и не мешает реф-ссылке.
"""
import logging

from aiogram.types import InlineKeyboardMarkup

logger = logging.getLogger(__name__)


async def offer_channel_cta(message, event_city: str | None) -> None:
    """Отдельное сообщение с кнопкой канала. channel_cta вернул None — тишина."""
    try:
        from handlers.registration import _safe_answer
        from services.registration.channel import channel_cta

        cta = await channel_cta(event_city)
        if not cta:
            return
        await _safe_answer(
            message,
            cta["visible"],
            parse_mode=None,
            reply_markup=InlineKeyboardMarkup.model_validate(cta["reply_markup"]),
        )
    except Exception as e:
        uid = getattr(getattr(message, "from_user", None), "id", "?")
        logger.error(f"reg channel cta failed for {uid}: {e}")
