"""A free tariff selection reserves one delivery before making any Telegram calls."""
from uuid import uuid4

from database.db import _connect, _ensure_column

SENT = "sent"
UNCONFIRMED = "unconfirmed"


async def ensure_schema(conn):
    await _ensure_column(conn, "users", "payment_approval_id", "TEXT")
    await _ensure_column(conn, "users", "free_notice_attempt", "TEXT")
    # approved_at has second precision. Two real decisions in that second are distinct.
    # Existing rows keep their original signed buttons until the next approval or season.
    await conn.execute("""
        CREATE TRIGGER IF NOT EXISTS payment_new_approval
        AFTER UPDATE OF status, approved_at, season ON users
        WHEN (NEW.status = 'approved' AND OLD.status IS NOT NEW.status)
          OR NEW.approved_at IS NOT OLD.approved_at OR NEW.season IS NOT OLD.season
        BEGIN
            UPDATE users SET payment_approval_id = lower(hex(randomblob(16))),
                free_notice_attempt = NULL,
                approval_notice_approved_at = CASE
                    WHEN OLD.approval_notice_approved_at IS NOT NEW.approval_notice_approved_at
                    THEN NEW.approval_notice_approved_at END,
                checklist_sent = CASE WHEN OLD.free_notice_attempt IS NULL
                    THEN NEW.checklist_sent ELSE 0 END
            WHERE telegram_id = NEW.telegram_id;
        END
    """)


async def reserve(conn, user):
    """Caller owns BEGIN IMMEDIATE and commits the selected tariff and ticket together."""
    attempt = user["free_notice_attempt"]
    # A coordinator may resend just the decision before the delegate chooses a tariff.
    if attempt != "text_only":
        if attempt:
            return SENT if attempt == SENT else UNCONFIRMED
        if user["approval_notice_approved_at"] == (user["approved_at"] or ""):
            return SENT
    ticket = uuid4().hex
    await conn.execute("UPDATE users SET free_notice_attempt = ? WHERE telegram_id = ?",
                       (ticket, user["telegram_id"]))
    return ticket


async def require_current(telegram_id, ticket, city):
    if ticket is None:
        return
    async with _connect() as conn:
        async with conn.execute(
            "SELECT 1 FROM users WHERE telegram_id = ? AND free_notice_attempt = ? AND event_city IS ? "
            "AND status = 'approved' AND COALESCE(delegation_answer_id, '') = ''", (telegram_id, ticket, city),
        ) as cursor:
            if not await cursor.fetchone():
                raise ValueError("Registration changed during approval delivery")


async def confirm(telegram_id, ticket):
    async with _connect() as conn:
        updated = await conn.execute(
            "UPDATE users SET free_notice_attempt = ?, approval_notice_approved_at = COALESCE(approved_at, '') "
            "WHERE telegram_id = ? AND free_notice_attempt = ?", (SENT, telegram_id, ticket),
        )
        await conn.commit()
        if not updated.rowcount:
            raise ValueError("Approval changed before delivery confirmation")
