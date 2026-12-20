"""Кто сейчас держит право: список telegram_id, с необязательным сужением по городу.

Тело перенесено из handlers.access.admin_caps без изменения веток.
Хендлер реэкспортирует ту же функцию.
"""
from __future__ import annotations

from config import config
from domain.cities import cities_module_on, normalize_city


async def capability_holders(cap: str, *, city: str | None = None) -> list[int]:
    """Select recipients by action and event city, independently of their open panel."""
    holders, fallback, converted = await _split_holders(cap, city)
    # Only an unconverted database retains the old fallback when ADMIN_IDS is empty.
    # Direct callers keep that list. Registration delivery does not: see notify_by_capability.
    return holders if holders or converted else fallback


async def _split_holders(cap: str, city: str | None):
    """`(city holders + general admins, other-city staff, schema converted)`."""
    from database import db
    from domain.access.assignments import read_access
    from database.staff_assignments import scoped_schema

    holders = list(dict.fromkeys(config.ADMIN_IDS))
    cities_on = await cities_module_on()
    async with db._connect() as conn:
        converted = await scoped_schema(conn)
        people = await conn.execute_fetchall("SELECT DISTINCT telegram_id FROM staff ORDER BY telegram_id")
        fallback = []
        for (uid,) in people:
            if uid in holders:
                continue
            access = await read_access(conn, uid)
            if access.scoped:
                target = city if city else access.current()
                if access.allows(cap, target):
                    holders.append(uid)
                continue
            scope = access.current()
            if not access.allows(cap, scope):
                continue
            if city and cities_on and scope != "*" and normalize_city(scope) != normalize_city(city):
                fallback.append(uid)
            else:
                holders.append(uid)
    return holders, fallback, converted
