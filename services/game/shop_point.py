"""Стойка магазина в сканере: одно правило для бота и Mini App.

Бот не импортирует `miniapp.routers`. Раздел «🎫 Сканер», право и живой товар
считаются здесь — флаг `/app/api/me` и список точек зовут одну функцию.
"""
from __future__ import annotations

from database import shop_db
from domain.settings.schema import get_setting_typed

SHOP_CAP = "moderate_game"
CHECKIN_CAP = "checkin"
ENTRY_HASH = "#/scanner"

NO_SHOP_RIGHT = "Нет права магазина: нужна роль «🎮 Менеджер геймификации»."
NO_GOODS = "На витрине нет товара, который можно выдать."
SECTION_OFF = "Раздел «🎫 Сканер» выключен."
NEXT_ENTRY = "Откройте сканер входа — это другая стойка."
NEXT_CHAT = "Выдачу ищите в чате с ботом: /shop."
NEXT_GOODS = "Добавьте товар в чате с ботом: /shop — и откройте стойку снова."
NEXT_SECTION = "Включите раздел «🎫 Сканер» или откройте чат с ботом: /shop."


def _closed(reason: str, next_step: str, *, entry: bool) -> dict:
    return {
        "available": False,
        "reason": reason,
        "next": next_step,
        "next_hash": ENTRY_HASH if entry else None,
    }


async def shop_stand(caps) -> dict:
    """Право `moderate_game`, включённый раздел сканера и активный товар.

    Нулевой остаток активного товара стойку не прячет: карточка в чате сама
    говорит, что позиция закончилась. Снятый товар (`active = 0`) стойку
    закрывает, даже если бронь по нему ещё жива.
    Ссылка на сканер входа — только когда право отметок есть, а права магазина нет.
    """
    held = set(caps or ())
    entry = CHECKIN_CAP in held
    if SHOP_CAP not in held:
        return _closed(NO_SHOP_RIGHT, NEXT_ENTRY if entry else NEXT_CHAT, entry=entry)
    if await get_setting_typed("miniapp_section_checkin") != "on":
        return _closed(SECTION_OFF, NEXT_SECTION, entry=False)
    if not await shop_db.has_active_item():
        return _closed(NO_GOODS, NEXT_GOODS, entry=False)
    return {"available": True, "reason": None, "next": None, "next_hash": None}


async def shop_point_available(caps) -> bool:
    """Раздел сканера включён, есть `moderate_game` и хотя бы один активный товар."""
    return (await shop_stand(caps))["available"]
