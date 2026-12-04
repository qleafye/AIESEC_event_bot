"""Стойка магазина в сканере: одно правило для бота и Mini App.

Бот не импортирует `miniapp.routers`. И раздел «🎫 Сканер», и право с живым товаром
считаются здесь — `checkin_shop.point_entry` и `/app/api/me` зовут одну функцию.
"""
from __future__ import annotations

from database import shop_db
from domain.settings.schema import get_setting_typed

SHOP_CAP = "moderate_game"


async def shop_point_available(caps) -> bool:
    """Раздел сканера включён, есть `moderate_game` и хотя бы один активный товар."""
    if SHOP_CAP not in set(caps or ()):
        return False
    if await get_setting_typed("miniapp_section_checkin") != "on":
        return False
    return await shop_db.has_active_item()
