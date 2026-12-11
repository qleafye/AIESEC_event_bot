"""Отмена запланированной рассылки спрашивает, прежде чем снимать отправку."""
import asyncio

from config import config
from database import db
from handlers.access.admin_caps import required_capability
from handlers.comms import admin_broadcasts as ab
from tests._dbtpl import fast_init_db
from tests.test_roles_phase8 import dispatch_callback

ADMIN = 924401


def _run(coro):
    return asyncio.run(coro)


def test_sched_cancel_confirms_before_cancelling(tmp_path, monkeypatch):
    config.DB_PATH = str(tmp_path / "sched_cancel.db")
    config.ADMIN_IDS = [ADMIN]
    fast_init_db()
    jobs = []
    monkeypatch.setattr(ab, "cancel_broadcast_job", lambda bid: jobs.append(bid))
    bid = _run(db.create_scheduled_broadcast("hi", None, None, "2026-12-01 10:00:00", created_by=ADMIN))

    _result, ev = dispatch_callback(f"sched_cancel_{bid}", ADMIN)
    assert "Отменить запланированную" in ev.message.text
    assert jobs == []
    assert _run(db.get_scheduled_broadcast(bid))["status"] == "pending"

    _result, ev = dispatch_callback(f"sched_cancel_{bid}_no", ADMIN)
    assert "по-прежнему запланирована" in ev.message.text
    buttons = [b.callback_data for row in ev.message.markup.inline_keyboard for b in row]
    assert f"sched_cancel_{bid}" in buttons
    assert _run(db.get_scheduled_broadcast(bid))["status"] == "pending"

    _result, ev = dispatch_callback(f"sched_cancel_{bid}_go", ADMIN)
    assert jobs == [bid]
    assert _run(db.get_scheduled_broadcast(bid))["status"] == "cancelled"
    assert "отменено" in ev.message.text
    assert required_capability(callback_data="sched_cancel_5_go") == "broadcast"
    assert required_capability(callback_data="sched_cancel_5_no") == "broadcast"
