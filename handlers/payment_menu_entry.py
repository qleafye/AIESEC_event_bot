"""Контекст повторного открытия оплаты из меню действует только на время вызова."""
from contextlib import contextmanager
from contextvars import ContextVar

from domain.cities import ALL_CITIES, cities_module_on, get_city


menu_payer: ContextVar[dict | None] = ContextVar("payment_menu_payer", default=None)
REOPEN = "Откройте оплату заново."
LOCKED = {"receipt_sent": "Чек уже на проверке.", "paid": "Оплата уже подтверждена."}


@contextmanager
def payment_menu_entry(payer):
    token = menu_payer.set(payer)
    try:
        yield
    finally:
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
