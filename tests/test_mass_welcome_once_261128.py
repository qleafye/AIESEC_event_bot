"""Повтор «Принять всех» после рестарта не шлёт письмо тем, кому оно уже ушло."""
import asyncio

from config import config
from database import db
from services.applications import application_effects
from tests._dbtpl import fast_init_db


def _user(telegram_id):
    asyncio.run(db.add_user({
        "telegram_id": telegram_id,
        "username": f"u{telegram_id}",
        "full_name": f"Делегат {telegram_id}",
        "registration_date": "2026-11-28 04:00:00",
    }))
    asyncio.run(db.set_user_status(telegram_id, "approved"))


def test_mass_approve_skips_delivered_and_queued(tmp_path, monkeypatch):
    config.DB_PATH = str(tmp_path / "mass_once.db")
    fast_init_db()
    delivered, queued, failed, fresh = 28001, 28002, 28003, 28004
    for tid in (delivered, queued, failed, fresh):
        _user(tid)
    asyncio.run(db.record_decision_delivery(delivered, "approved", "delivered"))
    asyncio.run(db.record_decision_delivery(queued, "approved", "queued"))
    asyncio.run(db.record_decision_delivery(failed, "approved", "failed", "ошибка отправки"))

    welcomed = []

    async def fake_approve_user(bot, tid, auto_approved=False):
        welcomed.append(tid)
        return None

    async def fake_bulk(mapping):
        welcomed.append(("bulk", tuple(sorted(int(k) for k in mapping))))

    async def fake_sleep(_seconds):
        return None

    import handlers.reg.reg_schema as reg_schema
    monkeypatch.setattr(reg_schema, "approve_user", fake_approve_user)
    monkeypatch.setattr(application_effects, "bulk_update_status_in_sheet", fake_bulk)
    monkeypatch.setattr(application_effects.asyncio, "sleep", fake_sleep)

    asyncio.run(application_effects.mass_approve_effects(object(), [delivered, queued, failed, fresh]))

    assert delivered not in welcomed
    assert queued not in welcomed
    assert failed in welcomed
    assert fresh in welcomed
    assert ("bulk", (delivered, queued, failed, fresh)) in welcomed
