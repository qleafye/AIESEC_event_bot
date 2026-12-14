"""Opt-in conversion. init_db never changes the legacy staff primary key."""
from datetime import datetime, timezone

from domain.access.assignments import ALL, Assignment, authorize_change
from services.infra.timeutil import msk_now


async def convert_staff(conn):
    """Caller owns the write transaction. Refuse ambiguous bindings instead of widening them."""
    columns = {r[1] for r in await conn.execute_fetchall("PRAGMA table_info(staff)")}
    if "assignment_id" in columns:
        return 0
    if columns != {"telegram_id", "role", "city", "expires_at", "added_at", "added_by"}:
        raise ValueError("unexpected_staff_schema")
    if await conn.execute_fetchall(
        "SELECT telegram_id FROM staff GROUP BY telegram_id "
        "HAVING COUNT(DISTINCT COALESCE(city,'*')) > 1 OR MAX(city IN ('','*')) = 1"
    ):
        raise ValueError("ambiguous_legacy_scope")
    await conn.execute("""
        CREATE TABLE staff_next (
            assignment_id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL, role TEXT NOT NULL, added_by INTEGER, added_at TEXT NOT NULL,
            city TEXT CHECK(city IS NULL OR city NOT IN ('','*')), expires_at TEXT,
            extra_caps TEXT NOT NULL DEFAULT '', denied_caps TEXT NOT NULL DEFAULT '',
            scoped INTEGER NOT NULL DEFAULT 0 CHECK(scoped IN (0,1))
        )
    """)
    fields = "telegram_id, role, added_by, added_at, city, expires_at"
    await conn.execute(f"INSERT INTO staff_next ({fields}) SELECT {fields} FROM staff")
    count = (await conn.execute_fetchall("SELECT COUNT(*) FROM staff_next"))[0][0]
    await conn.execute("DROP TABLE staff")
    await conn.execute("ALTER TABLE staff_next RENAME TO staff")
    await conn.execute("CREATE UNIQUE INDEX staff_grant ON staff(telegram_id, role, COALESCE(city,'*'))")
    return count


async def migrate_staff_assignments():
    from database.db import _connect

    async with _connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        count = await convert_staff(conn)
        await conn.commit()
        return count


async def change_assignment(actor_id: int, uid: int, row: Assignment, *,
                            actor_version: str, target_version: str, remove=False):
    from database.db import _connect

    city = None if row.scope == ALL else row.scope
    async with _connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        if not await scoped_schema(conn):
            raise RuntimeError("assignment_migration_required")
        await authorize_change(conn, actor_id, uid, row, actor_version, target_version, remove)
        today = msk_now().date()
        if row.role == "owner" and (remove or not row.active(today) or row.expires_at or row.deny):
            owners = await conn.execute_fetchall(
                "SELECT telegram_id, city FROM staff WHERE role='owner' AND (expires_at IS NULL OR expires_at>=?)",
                (today.isoformat(),),
            )
            if owners and all(pair == (uid, city) for pair in owners):
                raise PermissionError("last_owner")
        # Replace just this scope. A fresh id also invalidates a stale form after revoke/re-grant.
        import json
        before = await conn.execute_fetchall(
            "SELECT expires_at,extra_caps,denied_caps FROM staff WHERE telegram_id=? AND role=? AND city IS ?",
            (uid, row.role, city),
        )
        deleted = await conn.execute(
            "DELETE FROM staff WHERE telegram_id=? AND role=? AND city IS ?", (uid, row.role, city),
        )
        if remove and not deleted.rowcount:
            raise PermissionError("assignment_missing")
        if not remove:
            await conn.execute(
                "INSERT INTO staff(telegram_id,role,added_by,added_at,city,expires_at,extra_caps,denied_caps,scoped) "
                "VALUES(?,?,?,?,?,?,?,?,1)",
                (uid, row.role, actor_id, datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
                 city, row.expires_at, ";".join(sorted(row.allow)), ";".join(sorted(row.deny))),
            )
        await conn.execute(
            "INSERT INTO staff_audit(created_at,action,admin_id,subject_id,setting_key,city,old_value,new_value) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (msk_now().isoformat(), "role_revoke" if remove else "role_grant", actor_id, uid, row.role, city,
             json.dumps(before[0]) if before else None,
             None if remove else json.dumps([row.expires_at, ";".join(sorted(row.allow)), ";".join(sorted(row.deny))])),
        )
        await conn.commit()


async def scoped_schema(conn):
    return any(r[1] == "assignment_id" for r in await conn.execute_fetchall("PRAGMA table_info(staff)"))


async def has_scoped_rows(conn, uid):
    return await scoped_schema(conn) and bool(await conn.execute_fetchall(
        "SELECT 1 FROM staff WHERE telegram_id=? AND scoped=1 LIMIT 1", (uid,),
    ))


async def restore_legacy_staff():
    """Only reverse a lossless conversion. Keep the audit log and other data unchanged."""
    from database.db import _connect

    async with _connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        if not await scoped_schema(conn):
            return False
        if await conn.execute_fetchall(
            "SELECT telegram_id FROM staff GROUP BY telegram_id HAVING "
            "MAX(scoped)=1 OR MAX(extra_caps!='' OR denied_caps!='')=1 OR "
            "COUNT(DISTINCT COALESCE(city,'*'))>1 OR COUNT(DISTINCT role)!=COUNT(*)"
        ):
            raise ValueError("scoped_assignments_present")
        await conn.execute("""
            CREATE TABLE staff_legacy (
                telegram_id INTEGER NOT NULL, role TEXT NOT NULL, added_by INTEGER,
                added_at TEXT NOT NULL, city TEXT, expires_at TEXT, PRIMARY KEY(telegram_id, role)
            )
        """)
        fields = "telegram_id,role,added_by,added_at,city,expires_at"
        await conn.execute(f"INSERT INTO staff_legacy ({fields}) SELECT {fields} FROM staff")
        await conn.execute("DROP TABLE staff")
        await conn.execute("ALTER TABLE staff_legacy RENAME TO staff")
        await conn.commit()
        return True
