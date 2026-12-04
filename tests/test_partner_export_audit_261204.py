from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from config import config
from database import db
from tests._dbtpl import fast_init_db


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "partner_export_audit.db")
    fast_init_db()


def _rows():
    async def read():
        async with db._connect() as conn:
            async with conn.execute(
                "SELECT admin_id, city, setting_key, outcome FROM staff_audit "
                "WHERE action='export' ORDER BY id"
            ) as cursor:
                return await cursor.fetchall()

    return asyncio.run(read())


def test_partner_export_audit_stores_only_metadata(tmp_path):
    _ready(tmp_path)

    from services.settings.audit import begin_export_audit, finish_export_audit
    audit_id = asyncio.run(begin_export_audit(701, "spb", "partner_csv"))
    asyncio.run(finish_export_audit(audit_id, "success"))

    assert _rows() == [(701, "spb", "partner_csv", "success")]


def test_partner_export_handler_audits_success_and_failure(tmp_path, monkeypatch, caplog):
    _ready(tmp_path)
    from handlers.settings import admin_partner_export as handler

    class Message:
        async def answer_document(self, document, caption):
            assert document.filename == "partners_spb.csv"
            assert "SYNTHETIC-OWN-CITY-ROW" in document.data.decode("utf-8-sig")

    class User:
        id = 701

    class Callback:
        from_user = User()
        message = Message()

        async def answer(self, *args, **kwargs):
            return None

    async def scope(_admin_id):
        return (("spb", ()), "Санкт-Петербург")

    async def export(*, city_scope):
        assert city_scope == ("spb", ())
        return (["ФИО"], [("SYNTHETIC-OWN-CITY-ROW",)])

    monkeypatch.setattr(handler, "_admin_city_view", scope)
    monkeypatch.setattr(handler, "export_partner_csv", export)
    asyncio.run(handler.show_partner_export(Callback()))
    assert _rows() == [(701, "spb", "partner_csv", "success")]

    class FailingMessage(Message):
        async def answer_document(self, document, caption):
            raise RuntimeError("SYNTHETIC-PRIVATE-MARKER")

    class FailingCallback(Callback):
        message = FailingMessage()

    with pytest.raises(RuntimeError) as error:
        asyncio.run(handler.show_partner_export(FailingCallback()))
    assert "SYNTHETIC-PRIVATE-MARKER" not in str(error.value)
    assert _rows()[-1] == (701, "spb", "partner_csv", "unknown")

    import logging
    import main
    try:
        raise RuntimeError(
            "phone +7 999 123-45-67 email synthetic.private@example.test "
            "receipt_file_id=SYNTHETIC-RECEIPT-FILE-ID"
        )
    except RuntimeError as sensitive_error:
        captured_error = sensitive_error
    update = SimpleNamespace(
        update_id=9,
        message=SimpleNamespace(
            from_user=SimpleNamespace(id=701), chat=SimpleNamespace(id=702),
            text="phone +7 999 123-45-67 synthetic.private@example.test SYNTHETIC-RECEIPT-FILE-ID",
        ),
    )
    with caplog.at_level(logging.ERROR):
        asyncio.run(main.on_update_error(SimpleNamespace(
            exception=captured_error, update=update, handler=None,
        )))
    assert "+7 999 123-45-67" not in caplog.text
    assert "synthetic.private@example.test" not in caplog.text
    assert "SYNTHETIC-RECEIPT-FILE-ID" not in caplog.text
    assert "RuntimeError" in caplog.text
    assert "update_id=9" in caplog.text
    assert "telegram_user_id=701" in caplog.text
    assert "chat_id=702" in caplog.text


def test_partner_export_audit_rejects_unrecognized_outcome(tmp_path):
    _ready(tmp_path)
    from services.settings.audit import begin_export_audit, finish_export_audit
    audit_id = asyncio.run(begin_export_audit(701, "spb", "partner_csv"))
    with pytest.raises(ValueError):
        asyncio.run(finish_export_audit(audit_id, "rows included"))
    assert _rows() == [(701, "spb", "partner_csv", "started")]


def test_export_is_not_delivered_when_audit_insert_fails(tmp_path):
    _ready(tmp_path)
    async def arm_failure():
        async with db._connect() as conn:
            await conn.execute(
                "CREATE TRIGGER export_audit_fail BEFORE INSERT ON staff_audit "
                "WHEN NEW.action='export' BEGIN SELECT RAISE(FAIL, 'audit down'); END"
            )
            await conn.commit()
    asyncio.run(arm_failure())
    sent = []

    async def send(*args, **kwargs):
        sent.append(True)

    from services.settings.audit import send_audited_export
    result = asyncio.run(send_audited_export(
        send, b"synthetic csv", "caption", admin_id=701, city="spb", export_kind="users_csv",
    ))
    assert result is False
    assert sent == []


def test_export_terminal_outcomes_distinguish_rejection_from_uncertainty(tmp_path):
    _ready(tmp_path)
    from aiogram.exceptions import TelegramBadRequest
    from services.settings.audit import begin_export_audit, finish_export_audit, send_audited_export

    async def api_reject(*args, **kwargs):
        raise TelegramBadRequest(method=object(), message="Bad Request: chat not found")

    with pytest.raises(RuntimeError):
        asyncio.run(send_audited_export(
            api_reject, b"synthetic csv", "caption", admin_id=701,
            city="spb", export_kind="users_csv",
        ))
    assert _rows() == [(701, "spb", "users_csv", "failure")]

    audit_id = asyncio.run(begin_export_audit(702, "msk", "users_csv"))
    asyncio.run(finish_export_audit(audit_id, "success"))
    asyncio.run(finish_export_audit(audit_id, "unknown"))
    assert _rows()[-1] == (702, "msk", "users_csv", "success")


def test_export_permissions_remain_stats_gated():
    from handlers.access.admin_caps import required_capability
    assert required_capability(callback_data="admin_export_csv") == "stats"
    assert required_capability(callback_data="admin_export_partner") == "stats"
    assert required_capability(callback_data="admin_export_participants") == ("moderate_reg", "stats")
    assert required_capability(command="export") == "stats"


def test_partner_export_audit_table_is_created_for_existing_database(tmp_path):
    _ready(tmp_path)

    async def simulate_old_schema_and_migrate():
        async with db._connect() as conn:
            await conn.execute(
                "INSERT INTO staff_audit (created_at, admin_id, action, setting_key, old_value, new_value) "
                "VALUES ('2026-01-01 00:00:00', 42, 'set', 'kept_setting', NULL, 'on')"
            )
            await conn.execute("ALTER TABLE staff_audit DROP COLUMN city")
            await conn.execute("ALTER TABLE staff_audit DROP COLUMN outcome")
            await conn.commit()
        await db.init_db()
        async with db._connect() as conn:
            async with conn.execute("PRAGMA table_info(staff_audit)") as cur:
                columns = {row[1] for row in await cur.fetchall()}
            async with conn.execute(
                "SELECT admin_id, setting_key, new_value, city, outcome FROM staff_audit "
                "WHERE setting_key='kept_setting'"
            ) as cur:
                preserved = await cur.fetchone()
            return columns, preserved

    columns, preserved = asyncio.run(simulate_old_schema_and_migrate())
    assert {"city", "outcome"} <= columns
    assert tuple(preserved) == (42, "kept_setting", "on", None, None)
