"""Identify the approved registration and selected tariff independently of current prices."""
import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar

FIELDS = (
    "telegram_id", "season", "registration_date", "event_city", "participant_type",
    "status", "approved_at", "payment_approval_id", "payment_option", "delegation_answer_id",
)


def receipt_identity(user):
    return tuple(user.get(field) for field in FIELDS) if user is not None else ()


async def receipt_order_required(payer, price, requisites):
    """Reserve before sending. After a second distinct offer even a return to the first needs ordering."""
    from database.db import _connect
    screen = [receipt_identity(payer), price, requisites]
    key = hashlib.sha256(json.dumps(screen, separators=(",", ":")).encode()).digest()
    async with _connect() as db:
        async with db.execute("""
            INSERT INTO receipt_screen_origins(user_id, first_offer) VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET first_offer =
                CASE WHEN first_offer = excluded.first_offer THEN first_offer END
            RETURNING first_offer IS NULL
        """, (payer["telegram_id"], key)) as cur:
            ordered, = await cur.fetchone()
        await db.commit()
        return bool(ordered)


async def bind_legacy_receipt_forms(db):
    # Freeze the best available identity for forms already open when upgrading.
    # Once set, a restart never updates the binding to match a later registration.
    columns = ", ".join(f"users.{name}" for name in FIELDS)
    await db.execute(f"""
        UPDATE fsm_storage SET form_binding = COALESCE((
            SELECT json_array(hex(randomblob(16)), json_array({columns})) FROM users
            WHERE users.telegram_id = fsm_storage.user_id
        ), json_array(hex(randomblob(16)), json_array()))
        WHERE state = 'Registration:receipt_upload' AND form_binding IS NULL
    """)
    # /start clears the FSM and a new registration may replace the users row. Legacy
    # accounts may already have seen another offer even when no active form survives.
    async with db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_screen_origins'") as cur:
        first_install = await cur.fetchone() is None
    await db.execute("""
        CREATE TABLE IF NOT EXISTS receipt_screen_origins(
            user_id INTEGER PRIMARY KEY, first_offer BLOB
        )
    """)
    if first_install:
        await db.execute("""
            INSERT INTO receipt_screen_origins(user_id)
            SELECT telegram_id FROM users WHERE typeof(telegram_id)='integer'
        """)
    await db.execute("""
        INSERT OR IGNORE INTO receipt_screen_origins(user_id)
        SELECT user_id FROM fsm_storage WHERE state='Registration:receipt_upload' AND user_id=chat_id
    """)


class ReceiptApplicationChanged(Exception):
    pass


# Callers outside a receipt form retain the existing three-argument database API.
_expected = ContextVar("receipt_application", default=None)


@contextmanager
def for_receipt_application(identity):
    token = _expected.set(identity)
    try:
        yield
    finally:
        _expected.reset(token)


async def check_receipt_application(db, telegram_id):
    expected = _expected.get()
    if expected is None:
        return
    await db.execute("BEGIN IMMEDIATE")
    async with db.execute(
        f"SELECT {', '.join(FIELDS)} FROM users WHERE telegram_id = ?", (telegram_id,),
    ) as cursor:
        row = await cursor.fetchone()
    if tuple(row or ()) != expected:
        raise ReceiptApplicationChanged
