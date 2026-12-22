"""Identify the approved registration and selected tariff independently of current prices."""
from contextlib import contextmanager
from contextvars import ContextVar

FIELDS = (
    "telegram_id", "season", "registration_date", "event_city", "participant_type",
    "status", "approved_at", "payment_approval_id", "payment_option", "delegation_answer_id",
)


def receipt_identity(user):
    return tuple(user.get(field) for field in FIELDS) if user is not None else ()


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
