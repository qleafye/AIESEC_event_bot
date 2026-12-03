"""Приём widget_query на диспетчере, который ещё не знает этот тип апдейта.

aiogram 3.24 кладёт незнакомое поле в модель и затем считает апдейт пустым:
`Update.event_type` бросает UpdateTypeLookupError и предупреждение печатает тело
апдейта. Обработчик стоит первым на `dp.update` и забирает запрос до этой развилки.
Второй процесс поллинга не запускается: тип добавляется в allowed_updates того же
`start_polling`, который уже держит аренду `claim_polling`.
"""
from __future__ import annotations

from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.types import Update

from services.widgets.probe import handle_widget_query

WIDGET_UPDATE_TYPE = "widget_query"
_INSTALLED = "_widget_query_installed"


def widget_query_dict(update: Update) -> dict | None:
    raw = getattr(update, "widget_query", None)
    if raw is None:
        extra = getattr(update, "model_extra", None) or {}
        raw = extra.get("widget_query")
    if isinstance(raw, dict):
        return raw
    dump = getattr(raw, "model_dump", None)
    if callable(dump):
        dumped = dump()
        return dumped if isinstance(dumped, dict) else None
    return None


async def _on_update(update: Update, bot) -> None:
    raw = widget_query_dict(update)
    if raw is None:
        raise SkipHandler()
    await handle_widget_query(bot, raw)


def install_widget_updates(dp) -> None:
    if getattr(dp, _INSTALLED, False):
        return
    dp.update.register(_on_update)
    dp.update.handlers.insert(0, dp.update.handlers.pop())
    setattr(dp, _INSTALLED, True)


def polling_allowed_updates(dp) -> list[str]:
    """Типы, которые бот уже слушает, плюс widget_query.

    Пустой список у Telegram означает «все, кроме реакций и chat_member». aiogram
    передаёт явный список зарегистрированных наблюдателей, и без этой строки
    widget_query до процесса не доходит.
    """
    used = list(dp.resolve_used_update_types())
    if WIDGET_UPDATE_TYPE not in used:
        used.append(WIDGET_UPDATE_TYPE)
    return sorted(used)
