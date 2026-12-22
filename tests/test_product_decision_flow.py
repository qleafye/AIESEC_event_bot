"""Исходы решения, оплаты и сохранения настройки. События — синтетические."""
from __future__ import annotations

import asyncio
import os
import sys
import types
from datetime import datetime

import pytest

from services.applications import applications as apps
from services.settings import audit


class _Emit:
    def __init__(self):
        self.events = []

    async def __call__(self, actor, goal, outcome, **kwargs):
        self.events.append({"actor": actor, "goal": goal, "outcome": outcome, **kwargs})
        return f"flow-{len(self.events)}"


@pytest.fixture
def flows(monkeypatch):
    sink = _Emit()
    module = types.ModuleType("services.product_flows")
    module.emit = sink
    monkeypatch.setitem(sys.modules, "services.product_flows", module)
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    apps.reset_product_emit_for_tests()
    audit.reset_setting_surface_for_tests()
    yield sink
    apps.reset_product_emit_for_tests()
    audit.reset_setting_surface_for_tests()
    os.environ.pop("PRODUCT_ANALYTICS_ENABLED", None)


def _by_outcome(sink, outcome):
    return [event for event in sink.events if event["outcome"] == outcome]


def test_bot_decision_keeps_each_winner(flows, monkeypatch):
    async def scenario():
        ids = iter((41, 42, 43, 44))

        async def record(*_args, **_kwargs):
            return next(ids)

        monkeypatch.setattr(apps, "record_application_decision", record)
        journal = types.ModuleType("services.amb.amb_journal")

        async def approved(_ids):
            return None

        journal.on_invitees_approved = approved
        monkeypatch.setitem(sys.modules, "services.amb.amb_journal", journal)
        now = datetime(2026, 1, 1, 12, 0, 0)
        first_token = apps.bind_product_flow("trusted-41")
        try:
            first = await apps.record_decision(7, "approved", None, 9, now, effects_already_sent=True)
        finally:
            apps.reset_product_flow(first_token)
        second_token = apps.bind_product_flow("trusted-42")
        try:
            second = await apps.record_decision(7, "approved", None, 3, now, effects_already_sent=True)
        finally:
            apps.reset_product_flow(second_token)
        auto_token = apps.bind_product_flow("auto-staff")
        try:
            auto = await apps.record_decision(7, "approved", None, -1, now, effects_already_sent=True)
        finally:
            apps.reset_product_flow(auto_token)
        bare = await apps.record_decision(7, "approved", None, 9, now, effects_already_sent=True)
        assert first == 41 and second == 42 and auto == 43 and bare == 44

    asyncio.run(scenario())
    succeeded = _by_outcome(flows, "succeeded")
    assert [(event["actor"], event["operation"]) for event in succeeded] == [
        (9, "decision:41"), (3, "decision:42"),
    ]
    assert succeeded[0]["channel"] == "telegram"
    assert "approved" not in str(flows.events)
    assert -1 not in {event["actor"] for event in flows.events}
    assert len(succeeded) == 2


def test_undo_before_flush_is_not_success_and_flush_keeps_origin(flows, monkeypatch):
    async def scenario():
        async def claim_undo(_decision_id):
            return {"telegram_id": 7, "decision": "approved", "decided_by": 9}

        async def revert(_tid, _status):
            return True

        async def unapproved(_ids):
            return None

        status = types.ModuleType("services.amb.amb_status")
        status.on_applications_unapproved = unapproved
        monkeypatch.setitem(sys.modules, "services.amb.amb_status", status)
        monkeypatch.setattr(apps, "claim_application_undo", claim_undo)
        monkeypatch.setattr(apps, "revert_user_to_pending", revert)
        undone = await apps.undo_decision(5, via="cookie")
        assert undone["ok"] is True

        async def claim_due(_now):
            return [{"telegram_id": 7, "decision": "approved", "decided_by": "9", "id": 5}]

        monkeypatch.setattr(apps, "claim_due_application_decisions", claim_due)
        journal = types.ModuleType("services.amb.amb_journal")

        async def approved(_ids):
            return None

        journal.on_invitees_approved = approved
        monkeypatch.setitem(sys.modules, "services.amb.amb_journal", journal)
        sent = []
        count = await apps.flush_due_decisions(datetime(2026, 1, 1, 12, 0, 1), lambda *_args: sent.append(1))
        assert count == 1 and sent

    asyncio.run(scenario())
    assert [event["outcome"] for event in flows.events] == ["cancelled", "succeeded"]
    assert flows.events[0]["actor"] == 9
    assert flows.events[0]["via"] == "cookie"
    assert flows.events[0]["channel"] == "miniapp"
    assert flows.events[0]["operation"] == "decision:5"
    assert flows.events[1]["actor"] == 9
    assert flows.events[1]["channel"] == "miniapp"
    assert flows.events[1]["operation"] == "decision:5"
    assert flows.events[1]["via"] is None


def test_late_undo_reports_winner_not_viewer(flows):
    async def scenario():
        row = {"decided_by": "9", "telegram_id": 7, "effects_sent_at": "t", "undone_at": None}
        assert apps.decision_actor(row) == 9
        assert apps.decision_actor({"telegram_id": 7}) is None
        await apps.product_emit(
            4, "application_decision", "started", channel="miniapp", operation="app:7",
        )
        await apps.product_emit(
            apps.decision_actor(row), "application_decision", "already_processed",
            channel="miniapp", operation="decision:5",
        )

    asyncio.run(scenario())
    assert [event["outcome"] for event in flows.events] == ["started", "already_processed"]
    assert flows.events[1]["actor"] == 9
    assert flows.events[1]["operation"] == "decision:5"


def test_duplicate_success_race(flows):
    async def scenario():
        await asyncio.gather(
            apps.product_emit(
                9, "application_decision", "succeeded", operation="decision:8", channel="telegram",
            ),
            apps.product_emit(
                9, "application_decision", "failed", operation="decision:8", channel="telegram",
            ),
            apps.product_emit(
                3, "application_decision", "succeeded", operation="decision:9", channel="telegram",
            ),
        )

    asyncio.run(scenario())
    assert sorted(event["outcome"] for event in flows.events) == ["failed", "succeeded", "succeeded"]
    assert {event["actor"] for event in flows.events if event["outcome"] == "succeeded"} == {3, 9}


def test_disabled_emits_nothing(monkeypatch):
    async def scenario():
        async def record(*_args, **_kwargs):
            return 3

        monkeypatch.setattr(apps, "record_application_decision", record)
        monkeypatch.delenv("PRODUCT_ANALYTICS_ENABLED", raising=False)
        module = types.ModuleType("services.product_flows")

        async def emit(*_args, **_kwargs):
            raise AssertionError("disabled analytics must not emit")

        module.emit = emit
        monkeypatch.setitem(sys.modules, "services.product_flows", module)
        journal = types.ModuleType("services.amb.amb_journal")

        async def approved(_ids):
            return None

        journal.on_invitees_approved = approved
        monkeypatch.setitem(sys.modules, "services.amb.amb_journal", journal)
        result = await apps.record_decision(
            7, "approved", None, 9, datetime(2026, 1, 1), effects_already_sent=True,
        )
        assert result == 3

    asyncio.run(scenario())


def test_receipt_duplicate_and_failure(flows, monkeypatch, tmp_path):
    from unittest.mock import AsyncMock

    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from config import config
    from database import db
    from handlers import payment

    payer = 15
    file_id = "file-token"
    failed_file_id = "failed-receipt-token"
    full_name = "Synthetic Receipt Participant"
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "receipt-analytics.db"))

    async def scenario():
        await db.init_db()
        await db.add_user({
            "telegram_id": payer, "full_name": full_name,
            "registration_date": "2026-01-01", "payment_status": "not_paid",
        })
        await db.set_user_status(payer, "approved")
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=payer, user_id=payer))
        message = types.SimpleNamespace(
            from_user=types.SimpleNamespace(id=payer), chat=types.SimpleNamespace(id=payer, type="private"),
            bot=types.SimpleNamespace(send_message=AsyncMock()), answer=AsyncMock(), message_id=101,
        )

        async def open_upload():
            _, form = payment.new_receipt_forms(await db.get_user(payer))
            assert await payment.change_payment_form(state, await payment.payment_form(state), form)

        await open_upload()
        await payment._finalize_receipt(message, state, file_id)
        first = await db.get_user(payer)
        assert (first["payment_status"], first["receipt_file_id"], first["receipt_message_id"]) == (
            "receipt_sent", file_id, 101,
        )
        assert first["receipt_attempt_id"]
        assert [event["outcome"] for event in flows.events] == ["succeeded"]

        assert await db.update_payment_status(payer, "not_paid", require_status="receipt_sent") == 1
        rejected = await db.get_user(payer)
        assert rejected["payment_status"] == "not_paid"
        await open_upload()
        await payment._finalize_receipt(message, state, file_id)
        assert await db.get_user(payer) == rejected
        assert [event["outcome"] for event in flows.events] == ["succeeded"]

        message.message_id = 102
        await payment._finalize_receipt(message, state, file_id)
        second = await db.get_user(payer)
        assert (second["payment_status"], second["receipt_file_id"], second["receipt_message_id"]) == (
            "receipt_sent", file_id, 102,
        )
        assert second["receipt_attempt_id"] and second["receipt_attempt_id"] != first["receipt_attempt_id"]
        assert [event["outcome"] for event in flows.events] == ["succeeded", "succeeded"]

        async with db._connect() as conn:
            await conn.execute("""
                CREATE TRIGGER reject_receipt_write BEFORE UPDATE OF receipt_file_id ON users
                BEGIN SELECT RAISE(ABORT, 'fixture receipt write failure'); END
            """)
            await conn.commit()
        await open_upload()
        message.message_id = 103
        await payment._finalize_receipt(message, state, failed_file_id)
        assert await db.get_user(payer) == second

    asyncio.run(scenario())
    assert [event["outcome"] for event in flows.events] == ["succeeded", "succeeded", "failed"]
    for event in flows.events:
        assert event["goal"] == "receipt"
        assert event["role"] == "participant"
        assert event["operation"] == f"pay:{payer}"
    for sensitive_value in (file_id, failed_file_id, full_name):
        assert sensitive_value not in str(flows.events)


def test_settings_entry_unchanged_and_batch(flows, monkeypatch):
    stored = {"payment_enabled": "off"}

    async def get_setting(key):
        return stored.get(key)

    async def set_setting(key, value):
        stored[key] = value

    async def delete_setting(key):
        stored.pop(key, None)

    async def record(*_args, **_kwargs):
        return None

    async def hooks(*_args, **_kwargs):
        return None

    import domain.settings.ops as ops
    async def allow(_admin_id):
        return True
    monkeypatch.setattr(ops, "can_write_common", allow)
    monkeypatch.setattr(audit.db, "get_setting", get_setting)
    monkeypatch.setattr(audit.db, "set_setting", set_setting)
    monkeypatch.setattr(audit.db, "delete_setting", delete_setting)
    monkeypatch.setattr(audit, "_record_staff_setting", record)
    monkeypatch.setattr(audit, "run_setting_hooks", hooks)

    async def scenario():
        await audit.note_setting_intent(
            4, entry_type="button", button="settings_menu", screen="settings", channel="telegram",
        )
        await audit.set_setting_by_admin(4, "payment_enabled", "on")
        await audit.set_setting_by_admin(4, "payment_enabled", "on")
        await audit.note_setting_intent(
            4, entry_type="text_menu", button="settings_search", screen="settings_search",
            outcome="stepped", step="search",
        )
        await audit.set_setting_by_admin(4, "payment_enabled", "off")
        hold = audit.hold_setting_emit(True)
        try:
            await audit.write_setting_logged(4, "payment_enabled", "on")
            await audit.write_setting_logged(4, "consent_enabled", "on")
        finally:
            audit.release_setting_emit(hold)
        audit.stage_setting_surface(
            4, entry_type="accepted_step", button="save_setting", screen="settings",
            channel="miniapp", via="cookie",
        )
        await audit.write_setting_logged(4, "payment_enabled", "off")

    asyncio.run(scenario())
    saves = [event for event in flows.events if event["goal"] == "setting_save"]
    assert [event["outcome"] for event in saves] == [
        "started", "succeeded", "stepped", "succeeded", "succeeded",
    ]
    assert saves[0]["flow_id"] == saves[1]["flow_id"]
    assert saves[2]["flow_id"] == saves[3]["flow_id"]
    assert len({event["flow_id"] for event in saves}) == 3
    assert all(event["operation"] is None for event in saves)
    assert saves[0]["entry_type"] == "button"
    assert saves[1]["entry_type"] == "button"
    assert saves[2]["entry_type"] == "text_menu"
    assert saves[3]["entry_type"] == "text_menu"
    assert saves[4]["entry_type"] == "accepted_step"
    assert saves[4]["via"] == "cookie"
    assert "payment_enabled" not in str(saves)
    assert "consent_enabled" not in str(saves)
    assert "on" not in {event.get("button") for event in saves}


def test_miniapp_batch_one_result(flows, monkeypatch):
    from contextlib import asynccontextmanager

    from miniapp.routers import settings as settings_router

    class Principal:
        telegram_id = 4
        via = "cookie"
        assignment_version = None
        caps = frozenset()

    class Check:
        error = None
        needs_confirm = None
        warning = None

        def __init__(self, value):
            self.value = value

    stored = {"payment_enabled": "off", "consent_enabled": "off"}

    async def get_setting(key):
        return stored.get(key)

    async def commit(key, value, admin_id, written=None):
        await audit.write_setting_logged(admin_id, key, value)
        return None

    async def validate(key, value, **_kwargs):
        return Check(value)

    @asynccontextmanager
    async def snapshot():
        yield

    async def city(_telegram_id):
        return settings_router._CityCtx(False, None, [])

    async def item(_base, _ctx):
        return {"key": _base}

    async def tell(*_args, **_kwargs):
        return True

    monkeypatch.setattr(settings_router, "get_setting", get_setting)
    monkeypatch.setattr(settings_router, "settings_snapshot", snapshot)
    monkeypatch.setattr(settings_router, "_city_ctx", city)
    monkeypatch.setattr(settings_router, "_item_for", item)
    monkeypatch.setattr(settings_router, "_tell_bot", tell)
    monkeypatch.setattr(settings_router.settings_ops, "validate_batch_item", validate)
    monkeypatch.setattr(settings_router.settings_ops, "commit_batch_item", commit)
    monkeypatch.setattr(audit.db, "get_setting", get_setting)

    async def set_setting(key, value):
        stored[key] = value

    async def delete_setting(key):
        stored.pop(key, None)

    async def record(*_args, **_kwargs):
        return None

    monkeypatch.setattr(audit.db, "set_setting", set_setting)
    monkeypatch.setattr(audit.db, "delete_setting", delete_setting)
    monkeypatch.setattr(audit, "_record_staff_setting", record)

    async def scenario():
        body = settings_router.SettingsBatchIn(changes=[
            settings_router.BatchChange(key="payment_enabled", value="on"),
            settings_router.BatchChange(key="consent_enabled", value="on"),
        ])
        result = await settings_router.settings_batch(body, Principal())
        assert result["saved"] == ["payment_enabled", "consent_enabled"]
        same = settings_router.SettingsBatchIn(changes=[
            settings_router.BatchChange(key="payment_enabled", value="on"),
        ])
        await settings_router.settings_batch(same, Principal())

    asyncio.run(scenario())
    saves = [event for event in flows.events if event["goal"] == "setting_save" and event["outcome"] == "succeeded"]
    started = [event for event in flows.events if event["goal"] == "setting_save" and event["outcome"] == "started"]
    assert len(saves) == 1
    assert len(started) == 1
    assert started[0]["flow_id"] == saves[0]["flow_id"]
    assert saves[0]["operation"] is None
    assert saves[0]["entry_type"] == "accepted_step"
    assert saves[0]["channel"] == "miniapp"
    assert saves[0]["via"] == "cookie"
    assert "payment_enabled" not in str(saves)


def test_missing_emit_is_fail_soft(monkeypatch):
    async def scenario():
        async def record(*_args, **_kwargs):
            return 8

        monkeypatch.setattr(apps, "record_application_decision", record)
        monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
        monkeypatch.delitem(sys.modules, "services.product_flows", raising=False)
        real_import = __import__

        def guarded(name, *args, **kwargs):
            if name == "services.product_flows":
                raise ImportError(name)
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr("builtins.__import__", guarded)
        journal = types.ModuleType("services.amb.amb_journal")

        async def approved(_ids):
            return None

        journal.on_invitees_approved = approved
        monkeypatch.setitem(sys.modules, "services.amb.amb_journal", journal)
        result = await apps.record_decision(
            7, "approved", None, 9, datetime(2026, 1, 1), effects_already_sent=True,
        )
        assert result == 8

    asyncio.run(scenario())


def test_real_analytics_two_managers_and_two_saves(tmp_path, monkeypatch):
    import sqlite3

    from services import product_analytics as pa
    from tests.product_analytics_fixtures import TEST_HMAC_KEY, open_analytics_db

    key = TEST_HMAC_KEY
    path = tmp_path / "analytics.sqlite"
    open_analytics_db(str(path))
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    pa.reset_for_tests()
    pa.configure(enabled=True, hmac_key=key, db_path=str(path), write_timeout=0.2)
    apps.reset_product_emit_for_tests()
    audit.reset_setting_surface_for_tests()
    stored = {"payment_enabled": "off"}

    async def get_setting(name):
        return stored.get(name)

    async def set_setting(name, value):
        stored[name] = value

    async def delete_setting(name):
        stored.pop(name, None)

    async def quiet(*_args, **_kwargs):
        return None

    import domain.settings.ops as ops

    async def allow(_admin_id):
        return True

    monkeypatch.setattr(ops, "can_write_common", allow)
    monkeypatch.setattr(audit.db, "get_setting", get_setting)
    monkeypatch.setattr(audit.db, "set_setting", set_setting)
    monkeypatch.setattr(audit.db, "delete_setting", delete_setting)
    monkeypatch.setattr(audit, "_record_staff_setting", quiet)
    monkeypatch.setattr(audit, "run_setting_hooks", quiet)

    async def scenario():
        await apps.product_emit(
            9, "application_decision", "started", channel="miniapp", operation="app:7",
        )
        await apps.product_emit(
            3, "application_decision", "succeeded", channel="miniapp", operation="decision:8",
        )
        await apps.product_emit(
            3, "application_decision", "succeeded", channel="miniapp", operation="decision:8",
        )
        await audit.note_setting_intent(
            4, entry_type="button", button="settings_menu", screen="settings",
        )
        assert await audit.set_setting_by_admin(4, "payment_enabled", "on") is True
        await audit.note_setting_intent(
            4, entry_type="text_menu", button="settings_search", screen="settings_search",
            outcome="stepped", step="search",
        )
        assert await audit.set_setting_by_admin(4, "payment_enabled", "off") is True

    try:
        asyncio.run(scenario())
        assert pa.flush(2)
        with sqlite3.connect(path) as conn:
            rows = conn.execute(
                "SELECT goal, outcome, flow_id, event_id, actor_alias FROM interaction_events"
            ).fetchall()
    finally:
        pa.reset_for_tests()

    winner = pa.actor_alias("miniapp", "3", key=key)
    viewer = pa.actor_alias("miniapp", "9", key=key)
    decisions = [row for row in rows if row[0] == "application_decision" and row[1] == "succeeded"]
    assert len(decisions) == 1
    assert decisions[0][4] == winner
    assert decisions[0][4] != viewer
    saves = [row for row in rows if row[0] == "setting_save" and row[1] == "succeeded"]
    assert len(saves) == 2
    assert saves[0][2] != saves[1][2]
    assert saves[0][3] != saves[1][3]
    assert "payment_enabled" not in str(rows)


def test_appr_approve_intent_row_precedes_server_success(tmp_path, monkeypatch):
    """Кнопка одобрения пишется в журнал раньше серверного успеха того же flow_id."""
    import sqlite3

    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from config import config
    from database import db
    from handlers.applications import admin_moderation
    from services import product_analytics as pa
    from services import product_chat as pc
    from tests._dbtpl import fast_init_db
    from tests.product_analytics_fixtures import TEST_HMAC_KEY

    actor_id = 6603101
    card_id = 6603102
    other_id = 6603103
    config.DB_PATH = str(tmp_path / "approve_order.db")
    fast_init_db()
    pa.reset_for_tests()
    pc.reset_for_tests()
    apps.reset_product_emit_for_tests()
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    pa.configure(
        enabled=True, hmac_key=TEST_HMAC_KEY, db_path=config.DB_PATH, write_timeout=0.2,
    )

    class _User:
        def __init__(self, uid):
            self.id = uid
            self.username = "actor"
            self.is_bot = False
            self.first_name = "A"

    class _Message:
        def __init__(self, uid):
            self.from_user = _User(uid)
            self.chat = types.SimpleNamespace(id=uid)
            self.message_id = 1

        async def answer(self, *_args, **_kwargs):
            return None

        async def delete(self):
            return None

        async def edit_text(self, *_args, **_kwargs):
            return None

        async def edit_reply_markup(self, **_kwargs):
            return None

    class _Callback:
        def __init__(self, data, uid, callback_id):
            self.data = data
            self.id = callback_id
            self.from_user = _User(uid)
            self.message = _Message(uid)
            self.bot = None

        async def answer(self, *_args, **_kwargs):
            return None

    async def seed():
        for tid, name in ((card_id, "Card"), (other_id, "Other")):
            await db.add_user({
                "telegram_id": tid,
                "full_name": name,
                "registration_date": "2026-01-01 10:00:00",
            })
            await db.set_user_status(tid, "pending")

    async def go():
        await seed()
        state = FSMContext(
            storage=MemoryStorage(),
            key=StorageKey(bot_id=1, chat_id=actor_id, user_id=actor_id),
        )
        try:
            await admin_moderation.appr_approve(
                _Callback(f"appr_approve:{card_id}", actor_id, "cb-order"), state,
            )
        except Exception:
            pass
        try:
            await admin_moderation.appr_approve(
                _Callback(f"appr_approve:{card_id}", actor_id, "cb-order"), state,
            )
        except Exception:
            pass

        original = apps.record_application_decision

        async def broken(*_args, **_kwargs):
            raise RuntimeError("journal down")

        monkeypatch.setattr(apps, "record_application_decision", broken)
        try:
            await admin_moderation.appr_approve(
                _Callback(f"appr_approve:{other_id}", actor_id, "cb-fail"), state,
            )
        except Exception:
            pass
        monkeypatch.setattr(apps, "record_application_decision", original)
        await apps.record_decision(
            other_id, "approved", None, actor_id, datetime(2026, 1, 2),
            effects_already_sent=True,
        )

    try:
        asyncio.run(go())
        assert pa.flush(2)
        with sqlite3.connect(config.DB_PATH) as conn:
            rows = conn.execute(
                "SELECT rowid, outcome, entry_type, button, flow_id, actor_alias "
                "FROM interaction_events WHERE goal = 'application_decision' "
                "ORDER BY rowid"
            ).fetchall()
    finally:
        pa.reset_for_tests()
        pc.reset_for_tests()

    alias = pa.actor_alias("telegram", str(actor_id), key=TEST_HMAC_KEY)
    stepped = [row for row in rows if row[1] == "stepped" and row[3] == "approve"]
    succeeded = [row for row in rows if row[1] == "succeeded"]
    failed = [row for row in rows if row[1] == "failed"]
    assert len(succeeded) == 1
    assert len(failed) == 1
    win = succeeded[0]
    intent = next(row for row in stepped if row[4] == win[4])
    assert intent[0] < win[0]
    assert intent[2] == "button"
    assert win[2] == "server_result"
    assert intent[4]
    assert intent[5] == alias and win[5] == alias
    assert failed[0][4] != win[4]
    assert not any(row[1] == "succeeded" and row[4] == failed[0][4] for row in rows)
    assert any(row[0] < failed[0][0] and row[1] == "stepped" and row[4] == failed[0][4] for row in rows)
    assert any(row[1] == "already_processed" and row[3] == "approve" for row in rows)
    assert all(row[1] != "succeeded" for row in rows if row[1] in {"failed", "already_processed"})
