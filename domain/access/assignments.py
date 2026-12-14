"""Async adapter and write policy for staff assignments. Pure rules also ship in dashboard."""
from __future__ import annotations

from datetime import date

import aiosqlite

from config import config
from services.infra.timeutil import msk_now
from shared.staff_access import (
    ALL, ALL_CAPABILITIES, ROLES, STAFF_SQL, Access, Assignment, decide, from_snapshot, role_caps_key, tokens,
)


async def read_access(conn, uid: int) -> Access:
    async with conn.execute(STAFF_SQL, (uid, uid)) as cursor:
        cursor.row_factory = aiosqlite.Row
        return from_snapshot(await cursor.fetchall(), uid, msk_now().date(), config.ADMIN_IDS)


async def load_access(uid: int) -> Access:
    from database.db import _connect

    async with _connect() as conn:
        return await read_access(conn, uid)


async def authorize_change(conn, actor_id, uid, row, actor_version, target_version, remove):
    """Call inside the same BEGIN IMMEDIATE as the write, including for removals."""
    from domain.cities import city_codes

    if actor_id == uid or uid in config.ADMIN_IDS:
        raise PermissionError("protected_account")
    if row.role not in ROLES or row.legacy or row.scope not in [ALL, *city_codes()]:
        raise ValueError("invalid_assignment")
    if row.expires_at is not None and date.fromisoformat(row.expires_at).isoformat() != row.expires_at:
        raise ValueError("invalid_expiry")
    if (row.allow | row.deny) - set(ALL_CAPABILITIES):
        raise ValueError("unknown_capability")
    actor = await read_access(conn, actor_id)
    subject = await read_access(conn, uid)
    if actor.version != actor_version or subject.version != target_version:
        raise PermissionError("assignment_changed")
    if actor.superadmin:
        return
    rights = actor.caps(row.scope)
    if "team" not in rights or row.role == "owner":
        raise PermissionError("not_delegable")
    # Compare both previous and proposed grants, even for a disabled role. Removing an
    # exception or replacing a more powerful assignment is itself a privileged operation.
    async with conn.execute("SELECT value FROM bot_settings WHERE key=?", (role_caps_key(row.role),)) as cur:
        setting = await cur.fetchone()
    base = (tokens(setting[0] if setting else None) or set(ROLES[row.role]["default_caps"])) & set(ALL_CAPABILITIES)
    async with conn.execute(
        "SELECT extra_caps, denied_caps FROM staff WHERE telegram_id=? AND role=? AND city IS ?",
        (uid, row.role, None if row.scope == ALL else row.scope),
    ) as cur:
        prior = await cur.fetchone()
    required = base | set(row.allow) | set(row.deny)
    if prior:
        required |= tokens(prior[0]) | tokens(prior[1])
    if not required <= rights or required & {"settings", "common", "team"}:
        raise PermissionError("not_delegable")
    if not remove:
        for cap in required | {"team"}:
            if not any(r.scope in (ALL, row.scope) and cap in caps and
                       (r.expires_at is None or row.expires_at and row.expires_at <= r.expires_at)
                       for r, caps in actor.entries):
                raise PermissionError("expiry_exceeds_issuer")
