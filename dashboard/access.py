"""Read a fresh policy snapshot for each dashboard or Mini App request."""
from __future__ import annotations

from dashboard.queries import Scope
from dashboard.timeutil import msk_now
from shared.staff_access import ALL, ALL_CAPABILITIES, ROLES, STAFF_SQL, from_snapshot

_ROLE_DEFAULT_CAPS = {role: meta["default_caps"] for role, meta in ROLES.items()}


def staff_access(conn, telegram_id, admin_ids):
    records = conn.execute(STAFF_SQL, (telegram_id, telegram_id))
    return from_snapshot(records, telegram_id, msk_now().date(), admin_ids)


def app_access(conn, uid, admin_ids):
    access = staff_access(conn, uid, admin_ids)
    scope = access.current()
    caps = access.caps(scope)
    if not access.workspace:
        caps.discard("source_links")
    return access, frozenset(caps), None if scope == ALL else scope


def resolve_capabilities(conn, telegram_id: int, admin_ids, *, city=None) -> set[str]:
    if telegram_id in admin_ids:
        return set(ALL_CAPABILITIES)
    access = staff_access(conn, telegram_id, admin_ids)
    return access.caps(access.current() if city is None else city)


def has_stats(conn, telegram_id: int, admin_ids) -> bool:
    return "stats" in resolve_capabilities(conn, telegram_id, admin_ids)


def staff_city(conn, telegram_id: int) -> str | None:
    access = staff_access(conn, telegram_id, ())
    if access.scoped:
        scope = access.current()
        return None if scope == ALL else scope
    row = conn.execute(
        "SELECT city FROM staff WHERE telegram_id = ? AND city IS NOT NULL LIMIT 1", (telegram_id,),
    ).fetchone()
    return row["city"] if row is not None else None


def viewer_scope(conn, telegram_id: int, admin_ids, requested_city: str | None) -> Scope:
    access = staff_access(conn, telegram_id, admin_ids)
    if access.scoped and not access.superadmin:
        if access.allows("stats", requested_city or ALL):
            return Scope(city=requested_city or None)
        scope = access.current()
        if not access.allows("stats", scope):
            raise PermissionError("stats_unavailable")
        return Scope(city=None if scope == ALL else scope)
    return Scope(city=staff_city(conn, telegram_id) or requested_city or None)
