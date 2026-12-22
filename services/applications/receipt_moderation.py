"""Read a receipt and its moderator's current scope in the same SQLite snapshot."""
import hashlib
from typing import Literal

from database import db
from domain.access.assignments import read_access
from domain.cities import ALL_CITIES, normalize_city


def receipt_token(file_id, attempt=None) -> str:
    if not file_id:
        return ""
    if attempt is None:
        # Historical rows with neither submission id nor message number retain their cards.
        return hashlib.sha256(str(file_id).encode("utf-8")).hexdigest()[:12]
    identity = f"{attempt}\0{file_id}".encode("utf-8")
    return "v" + hashlib.sha256(identity).hexdigest()[:24]


async def _scope(conn, reviewer_id, access):
    # Mirror admin_selected_city, including the legacy per-person city binding. All
    # reads use the decision's connection so a concurrent reassignment cannot slip in.
    enabled = await conn.execute_fetchall("SELECT value FROM bot_settings WHERE key='event_city_enabled'")
    if not enabled or enabled[0][0] != "on":
        return ALL_CITIES
    if not access.superadmin:
        if access.scoped:
            return access.current()
        bound = await db._staff_city_on(conn, reviewer_id)
        if bound:
            return normalize_city(bound)
    return ALL_CITIES if access.selected == ALL_CITIES else normalize_city(access.selected)


async def review_receipt(reviewer_id: int | None, uid: int | None, token: str | None = None, *,
                         decision: Literal["paid", "not_paid"] | None = None, pending: bool = False,
                         expected_scope: str | None = None) -> tuple[str, str | None]:
    """A uid-only view follows the current file. Decisions require its token and pending status."""
    if reviewer_id is None:
        return "denied", None
    async with db._connect() as conn:
        await conn.execute("BEGIN IMMEDIATE" if decision is not None else "BEGIN")
        access = await read_access(conn, reviewer_id)
        scope = await _scope(conn, reviewer_id, access)
        if not access.allows("moderate_receipts", scope):
            return "denied", None
        if expected_scope is not None and scope != expected_scope:
            return "outside", None
        rows = await conn.execute_fetchall(
            "SELECT event_city, receipt_file_id, payment_status, COALESCE(receipt_attempt_id, receipt_message_id) "
            "FROM users WHERE telegram_id=?", (uid,)
        )
        if not rows:
            return ("stale" if token is not None else "missing"), None
        city, file_id, status, attempt = rows[0]
        if scope != ALL_CITIES and normalize_city(city) != scope:
            return "outside", None
        needs_token = token is not None or decision is not None
        if needs_token:
            if not token or not file_id or token != receipt_token(file_id, attempt):
                return "stale", None
        if (pending or needs_token) and status != "receipt_sent":
            return "done", None
        if decision is not None:
            changed = await db.update_payment_status(
                uid, decision, connection=conn, require_status="receipt_sent", require_receipt_file_id=file_id,
            )
            if not changed:
                return "stale", None
            await conn.commit()
        return "ok", file_id
