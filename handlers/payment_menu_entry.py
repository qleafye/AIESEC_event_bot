"""Контекст повторного открытия оплаты из меню действует только на время вызова."""
from contextlib import contextmanager
from contextvars import ContextVar

from domain.cities import ALL_CITIES, cities_module_on, get_city
from handlers.i18n import reg_i18n
from keyboards.builders import get_main_menu_kb


menu_payer: ContextVar[dict | None] = ContextVar("payment_menu_payer", default=None)
menu_receipt = ContextVar("payment_menu_receipt", default=None)
REOPEN = "Откройте оплату заново."
LOCKED = {"receipt_sent": "Чек уже на проверке.", "paid": "Оплата уже подтверждена."}


async def receipt_storage_unavailable(bot, telegram_id, lang, tr_map):
    """The menu caller already shows its retry prompt on an error result."""
    if menu_payer.get() is None:
        text = "Сейчас бот не может принять чек. Открой оплату в меню позже."
        try:
            menu = await get_main_menu_kb(telegram_id)
            await bot.send_message(telegram_id, reg_i18n.tr_text(text, lang, tr_map), reply_markup=menu)
        except Exception as exc:
            return exc
    return RuntimeError("Receipt storage is unavailable")


@contextmanager
def payment_menu_entry(payer, receipt=None):
    token = menu_payer.set(payer)
    receipt_token = menu_receipt.set(receipt)
    try:
        yield
    finally:
        menu_receipt.reset(receipt_token)
        menu_payer.reset(token)


async def blocked_menu_notice(previous, payer, opened):
    """Повторная кнопка относится к прежней заявке, городу и треку."""
    identity = ("registration_date", "season", "event_city", "local_committee", "participant_type",
                "approved_at", "payment_approval_id")
    if not payer or any(previous.get(k) != payer.get(k) for k in identity):
        return REOPEN
    if not opened:
        if payer["status"] == "approved" and not payer["delegation_answer_id"]:
            return LOCKED.get(payer["payment_status"], REOPEN)
        return REOPEN
    city = payer["event_city"]
    if city and city != ALL_CITIES and not get_city(city) and await cities_module_on():
        return REOPEN
    return None
