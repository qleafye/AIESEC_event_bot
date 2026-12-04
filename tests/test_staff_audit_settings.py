"""Журнал персонала: правка и сброс настройки оставляют строки, сбой журнала не роняет запись."""
from __future__ import annotations

import asyncio

import pytest

from config import config
from database import db
from tests._dbtpl import fast_init_db


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "staff_audit_settings.db")
    fast_init_db()


def _rows():
    async def look():
        async with db._connect() as conn:
            async with conn.execute(
                "SELECT admin_id, action, setting_key, old_value, new_value "
                "FROM staff_audit ORDER BY id"
            ) as cur:
                return await cur.fetchall()

    return asyncio.run(look())


def test_set_setting_leaves_one_staff_audit_row(tmp_path):
    _ready(tmp_path)
    from services.settings.audit import set_setting_by_admin

    asyncio.run(set_setting_by_admin(777, "test_key", "on"))

    rows = _rows()
    assert len(rows) == 1
    assert rows[0][0] == 777
    assert rows[0][1] == "set"
    assert rows[0][2] == "test_key"
    assert rows[0][3] is None
    assert rows[0][4] == "on"
    assert asyncio.run(db.get_setting("test_key")) == "on"


def test_delete_setting_adds_second_staff_audit_row(tmp_path):
    _ready(tmp_path)
    from services.settings.audit import delete_setting_by_admin, set_setting_by_admin

    asyncio.run(set_setting_by_admin(777, "test_key", "on"))
    asyncio.run(delete_setting_by_admin(777, "test_key"))

    rows = _rows()
    assert len(rows) == 2
    assert rows[1][0] == 777
    assert rows[1][1] == "delete"
    assert rows[1][2] == "test_key"
    assert rows[1][3] == "on"
    assert rows[1][4] is None
    assert asyncio.run(db.get_setting("test_key")) is None


def test_journal_insert_failure_still_saves_setting(tmp_path):
    _ready(tmp_path)

    async def arm():
        async with db._connect() as conn:
            await conn.execute(
                "CREATE TRIGGER staff_audit_fail BEFORE INSERT ON staff_audit "
                "BEGIN SELECT RAISE(FAIL, 'journal down'); END"
            )
            await conn.commit()

    asyncio.run(arm())
    from services.settings.audit import set_setting_by_admin

    asyncio.run(set_setting_by_admin(777, "test_key", "on"))

    assert asyncio.run(db.get_setting("test_key")) == "on"
    assert _rows() == []


def test_long_setting_value_is_clipped_in_journal(tmp_path):
    _ready(tmp_path)
    from services.settings.audit import _AUDIT_VALUE_LIMIT, set_setting_by_admin

    long_value = "я" * (_AUDIT_VALUE_LIMIT + 1)
    asyncio.run(set_setting_by_admin(777, "test_key", long_value))

    rows = _rows()
    assert rows[0][4] == "я" * _AUDIT_VALUE_LIMIT
    assert asyncio.run(db.get_setting("test_key")) == long_value


@pytest.mark.parametrize(
    "key",
    ["api_token", "db_password", "client_secret", "oauth_credential", "Sheet_Token"],
)
def test_secret_key_name_does_not_store_values(tmp_path, key):
    _ready(tmp_path)
    from services.settings.audit import _VALUE_CHANGED, set_setting_by_admin

    secret = "super-secret-value-xyz"
    asyncio.run(set_setting_by_admin(777, key, secret))

    rows = _rows()
    assert len(rows) == 1
    assert rows[0][0] == 777
    assert rows[0][2] == key
    assert rows[0][3] is None
    assert rows[0][4] == _VALUE_CHANGED
    assert secret not in rows[0]
    assert asyncio.run(db.get_setting(key)) == secret
