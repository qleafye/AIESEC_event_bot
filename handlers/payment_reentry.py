"""Replies to the «Оплата» menu button once the ordinary entry is closed."""

from database.db import settings_snapshot
from domain.cities import get_setting_typed_for_city
from domain.settings.schema import SETTINGS_SCHEMA
from domain.settings.ui_text_fields import ui_text
from handlers.payment import _current_choices, _eligible_payer, _has_paid_choice, _resolve_requisites


STATUS_UNAVAILABLE = "Не удалось проверить статус оплаты. Попробуй чуть позже."
ENTRY_UNAVAILABLE = "Оплата для этой заявки сейчас недоступна."


async def payment_menu_response(user: dict | None) -> str | None:
    """Return a status message, or None to reopen the normal payment screen."""
    if not user:
        return ENTRY_UNAVAILABLE
    status = user.get("payment_status")
    if status == "receipt_sent":
        return "Чек получен и ждёт проверки."
    if status == "paid":
        return "Оплата подтверждена."
    if not _eligible_payer(user):
        return ENTRY_UNAVAILABLE

    async with settings_snapshot():
        if await get_setting_typed_for_city("payment_enabled", user.get("event_city")) != "on":
            return "Оплата для этого города сейчас отключена."
        visible = await _current_choices(user)
        if not visible:
            return ENTRY_UNAVAILABLE
        if not _has_paid_choice(user, visible):
            text = await ui_text("payment_not_owed_text")
            if text == SETTINGS_SCHEMA["payment_not_owed_text"]["default"]:
                return "Для твоего тарифа участие бесплатно."
            return text
        requisites = await _resolve_requisites(user["telegram_id"], user=user)
        if not requisites or not requisites.strip():
            return "Реквизиты оплаты пока недоступны. Уточни статус у организаторов."
    return None
