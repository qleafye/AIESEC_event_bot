"""Telegram receipt decisions and their phase 66 events, using synthetic local SQLite."""
import asyncio
import sqlite3
from contextlib import closing

import pytest

from database import db
from domain import cities
from handlers.states import Registration
from services import product_analytics as analytics, product_chat, product_flows
from services.applications import applications
from services.settings import audit
from tests.product_analytics_fixtures import TEST_HMAC_KEY, open_analytics_db
from tests.test_receipt_version_yl import (
    BANK, FILE, MANAGER, OWNER, PAYER, card, conference, receipt, session, state, upload,
)
from tests.test_upload_guard_yl import _update


@pytest.fixture
def journal(conference, monkeypatch):
    path = conference
    open_analytics_db(str(path))
    analytics.reset_for_tests()
    product_flows.reset_for_tests()
    product_chat.reset_for_tests()

    def configure(mode):
        enabled = mode != "off"
        monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1" if enabled else "0")
        analytics.configure(enabled=enabled, hmac_key=TEST_HMAC_KEY, db_path=str(path), write_timeout=0.05)
        if mode == "broken":
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("""
                    CREATE TRIGGER reject_event BEFORE INSERT ON interaction_events
                    BEGIN SELECT RAISE(FAIL, 'synthetic metrics failure'); END
                """)
        return path

    yield configure
    analytics.reset_for_tests()
    product_flows.reset_for_tests()
    product_chat.reset_for_tests()


def events(path):
    assert analytics.flush(2)
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(
            "SELECT * FROM interaction_events WHERE goal IN ('payment','receipt') ORDER BY rowid"
        )]


@pytest.mark.parametrize("mode", ["on", "off", "broken", "exception"])
def test_one_receipt_one_confirmation(conference, journal, monkeypatch, mode):
    path = journal(mode)
    calls = []
    emit = applications.product_emit

    async def observe(actor, goal, outcome, **fields):
        calls.append((actor, goal, outcome, fields))
        if mode == "exception":
            raise RuntimeError("synthetic analytics exception")
        return await emit(actor, goal, outcome, **fields)

    monkeypatch.setattr(applications, "product_emit", observe)
    if mode == "exception":
        async def broken_track(**fields):
            raise RuntimeError("synthetic analytics exception")

        monkeypatch.setattr(product_chat, "track", broken_track)

    async def scenario():
        async with session() as world:
            await upload(world, "photo", FILE, 110)
            saved = receipt(conference)
            assert saved == ("receipt_sent", FILE, 110, None)
            await upload(world, "photo", FILE, 110)
            assert receipt(conference) == saved
            buttons = await card(world, MANAGER)
            await world.tap(MANAGER, buttons["rcpt_skip"])
            assert await db.remove_staff(MANAGER, "reg_manager", OWNER)
            await world.tap(MANAGER, buttons["rcpt_confirm"])
            await cities.set_admin_city(OWNER, "tyumen")
            await world.tap(OWNER, buttons["rcpt_confirm"])
            await cities.set_admin_city(OWNER, "spb")
            await world.tap(OWNER, f"rcpt_confirm:{PAYER}:expired")
            assert receipt(conference) == saved
            assert all(goal != "payment" or outcome != "succeeded" for _, goal, outcome, _ in calls)
            await world.tap(OWNER, buttons["rcpt_confirm"])
            paid = receipt(conference)
            assert paid[:3] == ("paid", FILE, 110) and paid[3]
            await world.tap(OWNER, buttons["rcpt_confirm"])
            assert receipt(conference) == paid
            assert sum("Оплата подтверждена" in t for t in world.bot.texts_to(PAYER)) == 1

    asyncio.run(scenario())
    assert [(actor, goal) for actor, goal, outcome, _ in calls if outcome == "succeeded"] == [
        (PAYER, "receipt"), (OWNER, "payment"),
    ]
    rows = events(path)
    if mode == "on":
        assert [(r["goal"], r["role_code"]) for r in rows if r["outcome"] == "succeeded"] == [
            ("receipt", "participant"), ("payment", "organizer"),
        ]
        outcomes = {r["outcome"] for r in rows}
        assert {"already_processed", "denied", "cancelled"} <= outcomes, sorted(outcomes)
        assert all(r["channel"] == "telegram" for r in rows)
    else:
        assert rows == []
    for private in (FILE, BANK, "expired"):
        assert private not in repr(rows) and private not in repr(calls)


def test_empty_rejected_and_unwritable_receipts(conference, journal):
    path = journal("on")

    async def scenario():
        async with session() as world:
            for kind, file_id, size in (("pdf", "", 100), ("photo", FILE, 0), ("pdf", FILE, 20_000_000)):
                await state(world, PAYER).set_state(Registration.receipt_upload)
                await world.dp.feed_update(world.bot, _update(kind, file_id, size, 50))
            await db.set_user_status(PAYER, "rejected")
            await upload(world, "pdf", FILE, 51)
            assert receipt(conference) == ("not_paid", None, None, None)
            await db.set_user_status(PAYER, "approved")
            with closing(sqlite3.connect(conference)) as conn, conn:
                conn.execute("""
                    CREATE TRIGGER block_receipt BEFORE UPDATE OF receipt_file_id ON users
                    BEGIN SELECT RAISE(FAIL, 'synthetic business write failure'); END
                """)
            await upload(world, "pdf", FILE, 52)
            assert receipt(conference) == ("not_paid", None, None, None)
            assert any("Не удалось сохранить чек" in t for t in world.bot.texts_to(PAYER))

    asyncio.run(scenario())
    rows = events(path)
    assert any(r["goal"] == "receipt" and r["outcome"] == "failed" for r in rows)
    assert all(r["outcome"] != "succeeded" for r in rows)


def test_rejected_receipt_and_failed_confirmation(conference, journal):
    path = journal("on")

    async def scenario():
        async with session() as world:
            await upload(world, "pdf", FILE, 70)
            buttons = await card(world, OWNER)
            with closing(sqlite3.connect(conference)) as conn, conn:
                conn.execute("""
                    CREATE TRIGGER reject_paid BEFORE UPDATE OF payment_status ON users
                    WHEN NEW.payment_status = 'paid'
                    BEGIN SELECT RAISE(FAIL, 'synthetic review write failure'); END
                """)
            with pytest.raises(sqlite3.IntegrityError, match="synthetic review write failure"):
                await world.tap(OWNER, buttons["rcpt_confirm"])
            assert receipt(conference) == ("receipt_sent", FILE, 70, None)
            await world.tap(MANAGER, buttons["rcpt_reject"])
            await world.send(MANAGER, "synthetic-private-explanation")
            assert receipt(conference) == ("not_paid", FILE, 70, None)
            await world.tap(OWNER, buttons["rcpt_confirm"])
            assert receipt(conference) == ("not_paid", FILE, 70, None)

    asyncio.run(scenario())
    rows = events(path)
    assert [r["goal"] for r in rows if r["outcome"] == "succeeded"] == ["receipt"]
    assert "synthetic-private-explanation" not in repr(rows)


def test_settings_changed_flag_and_confirmed_write(conference, journal, monkeypatch):
    journal("on")
    key = cities.per_city_key("payment_enabled", "spb")
    emitted = []

    async def broken_metric(actor, goal, outcome, **fields):
        emitted.append((actor, goal, outcome))
        raise RuntimeError("synthetic analytics exception")

    monkeypatch.setattr(applications, "product_emit", broken_metric)

    async def scenario():
        assert await audit.write_setting_logged(OWNER, key, "off") is True
        assert await audit.write_setting_logged(OWNER, key, "off") is False

        async def stale():
            return "stale"

        async def fresh():
            return None

        assert await audit.write_confirmed_setting_by_admin(OWNER, key, "on", stale) == "stale"
        assert await db.get_setting(key) == "off"
        assert await audit.write_confirmed_setting_by_admin(OWNER, key, "on", fresh) is None
        assert await db.get_setting(key) == "on"

    asyncio.run(scenario())
    assert emitted == [(OWNER, "setting_save", "succeeded")] * 2
