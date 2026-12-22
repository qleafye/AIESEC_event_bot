"""Выдача личной QR-карточки и доставка после ручного перевыпуска."""
import logging

from aiogram import Bot
from aiogram.types import BufferedInputFile, Message

from database.db import get_checkin_status, get_user
from domain.settings.schema import get_setting_typed
from handlers.i18n import reg_i18n
from services.forum import conference_entry
from services.forum.checkin import (
    DENIAL_REASON_TEXT,
    build_checkin_qr,
    cached_checkin_photo,
    checkin_denial,
    deliver_checkin_card,
)

logger = logging.getLogger(__name__)


async def qr_disabled_text(lang: str, tr_map: dict) -> str:
    return reg_i18n.tr_text(await get_setting_typed("checkin_qr_disabled_text"), lang, tr_map)


async def send_menu_qr(message: Message, lang: str, tr_map: dict) -> None:
    """Выдать карточку после гейтов анкеты и допуска, учитывая старую клавиатуру."""
    telegram_id = message.from_user.id
    try:
        enabled = await get_setting_typed("checkin_qr_enabled") == "on"
    except Exception as e:
        logger.error(f"show_my_checkin_qr: checkin_qr_enabled resolve failed for {telegram_id}: {e}")
        enabled = False
    if not enabled:
        await message.answer(await qr_disabled_text(lang, tr_map))
        return

    try:
        user = await get_user(telegram_id)
        media, caption, fingerprint = await cached_checkin_photo(user)
    except Exception as e:
        logger.error(f"show_my_checkin_qr: build_checkin_qr failed for {telegram_id}: {e}")
        await message.answer(await qr_disabled_text(lang, tr_map))
        return

    caption = reg_i18n.tr_text(caption, lang, tr_map)
    # Сбой чтения отметки входа не должен рвать показ самого QR.
    try:
        status = await get_checkin_status(telegram_id)
    except Exception as e:
        logger.error(f"show_my_checkin_qr: get_checkin_status failed for {telegram_id}: {e}")
        status = None
    if status is not None:
        template = await get_setting_typed("checked_in_status_text")
        if template:
            status_line = reg_i18n.tr_fmt(
                template, lang, tr_map,
                time=status["time_label"],
                sessions=status["sessions_count"],
            )
            caption = f"{status_line}\n\n{caption}"
    await deliver_checkin_card(message, user, media, fingerprint, caption)


async def deliver_reissued_qr(bot: Bot, telegram_id: int) -> str:
    """Доставить новый QR после смены токена и вернуть итог для менеджера."""
    user = await get_user(telegram_id)
    denial = await checkin_denial(user)
    if denial is not None:
        return (
            "Новый QR готов, но у делегата сейчас нет пропуска "
            f"({DENIAL_REASON_TEXT.get(denial, denial)}) — не отправлен."
        )

    try:
        png, caption = await build_checkin_qr(user)
        reason = await conference_entry.preview(user, issue_qr=True)
        if reason == "qr_disabled":
            return "Выдача QR выключена."
        if reason:
            return DENIAL_REASON_TEXT.get(reason, "Уточните допуск у организатора.")
        await bot.send_photo(
            telegram_id, BufferedInputFile(png, filename="checkin_qr.png"), caption=caption,
        )
    except Exception:
        logger.warning(
            "checkin_reissue_go: не удалось отправить новый QR делегату tid=%s",
            telegram_id,
            exc_info=True,
        )
        return (
            "Новый QR готов, но отправить делегату не получилось (заблокировал бота?) — "
            "попросите открыть «🎟 Мой QR» самому."
        )
    return "Новый QR отправлен делегату."
