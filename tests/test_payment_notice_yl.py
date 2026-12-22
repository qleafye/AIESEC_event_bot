"""Receipt decision delivery with a persisted SQLite queue and offline Telegram routers."""
import asyncio
from datetime import datetime

import pytest

from database import db
from domain import cities
from services import scheduler
from services.comms import quiet_hours
from tests.test_receipt_version_yl import (
    FILE, MANAGER, OTHER, OWNER, PAYER, card, conference, session, upload,
)

NIGHT = datetime(2026, 12, 22, 23)
MORNING = datetime(2026, 12, 23, 8)
LATER = datetime(2026, 12, 23, 10)


async def setup_night(monkeypatch):
    monkeypatch.setattr(scheduler, "_now_moscow_naive", lambda: NIGHT)
    await db.set_setting("quiet_hours_enabled", "on")
    await db.set_setting("quiet_hours_start", "22:00")
    await db.set_setting("quiet_hours_end", "08:00")
    await db.set_setting("quiet_hours_end__city__tyumen", "10:00")
    await db.set_setting("quiet_hours_manager_notice_text", "Отложено до {time}.")
    async with db._connect() as conn:
        # A previous approval letter already went out. These tests isolate receipt notices.
        await conn.execute("UPDATE users SET approved_at='2026-10-10', approval_notice_approved_at='2026-10-10'")
        await conn.commit()


async def reject(world, actor, reason):
    buttons = await card(world, actor)
    await world.tap(actor, buttons["rcpt_reject"])
    await world.send(actor, reason)
    return world.bot.texts_to(actor)


async def both_flush(monkeypatch, now):
    # Force both workers to list the same rows before either has a chance to claim.
    barrier = asyncio.Barrier(2)
    list_due = db.list_due_delayed_notifications

    async def list_together(*args):
        rows = await list_due(*args)
        await asyncio.wait_for(barrier.wait(), 10)
        return rows

    with monkeypatch.context() as mp:
        mp.setattr(db, "list_due_delayed_notifications", list_together)
        await asyncio.gather(quiet_hours.flush_due(now), quiet_hours.flush_due(now))


@pytest.mark.parametrize("next_step", ["unchanged", "resubmit", "paid", "reject_again"])
def test_rejection_and_resubmission_in_two_cities(conference, monkeypatch, next_step):
    async def run():
        await setup_night(monkeypatch)
        async with session() as night:
            await upload(night, "pdf", FILE, 101)
            assert "Готово. Отложено до 08:00." in await reject(night, MANAGER, "снимок <A>")
            if next_step != "unchanged":
                await upload(night, "pdf", FILE, 102)
            if next_step == "reject_again":
                assert "Готово. Отложено до 08:00." in await reject(night, MANAGER, "снимок <B>")
            elif next_step == "paid":
                buttons = await card(night, MANAGER)
                await night.tap(MANAGER, buttons["rcpt_confirm"])
                assert "Оплата подтверждена · Отложено до 08:00." in night.bot.alerts()
            await cities.set_admin_city(OWNER, "tyumen")
            assert await db.submit_payment_receipt(OTHER, FILE, 201)
            assert "Готово. Отложено до 10:00." in await reject(night, OWNER, "другой город")
            assert not night.bot.texts_to(OTHER)
            # A legacy, untyped text can contain identical words. Never guess its category.
            legacy = {"text": "❌ Чек отклонён. Причина: снимок &lt;A&gt;"}
            await quiet_hours.enqueue(PAYER, quiet_hours.KIND_TEXT, legacy, LATER, NIGHT)
            decision = {"status": "approved", "reason": None}
            other_id = await quiet_hours.enqueue(
                PAYER, quiet_hours.KIND_APPLICATION_DECISION, decision, datetime(2026, 12, 24), NIGHT,
            )

        async with session() as restarted:
            monkeypatch.setattr(scheduler, "_bot", restarted.bot)
            await both_flush(monkeypatch, MORNING)
            received = restarted.bot.texts_to(PAYER)
            if next_step == "resubmit":
                assert received == []
            else:
                marker = {"unchanged": "снимок &lt;A&gt;", "reject_again": "снимок &lt;B&gt;",
                          "paid": "Оплата подтверждена"}[next_step]
                assert len(received) == 1 and marker in received[0]
                assert restarted.bot.last_markup(PAYER).keyboard
            assert (await db.get_user(PAYER))["payment_status"] == {
                "resubmit": "receipt_sent", "paid": "paid",
                "unchanged": "not_paid", "reject_again": "not_paid",
            }[next_step]
            assert restarted.bot.texts_to(OTHER) == []
            pending = await db.list_due_delayed_notifications("2030-01-01")
            assert [r["user_id"] for r in pending] == [OTHER, PAYER, PAYER]
            assert pending[1]["payload"] == legacy
            await quiet_hours.flush_due(LATER)
            assert len(restarted.bot.texts_to(OTHER)) == 1
            assert "другой город" in restarted.bot.texts_to(OTHER)[0]
            assert restarted.bot.texts_to(PAYER) == [*received, legacy["text"]]
            assert await quiet_hours.flush_due(LATER) == 0
            remaining = await db.list_due_delayed_notifications("2030-01-01")
            assert [(r["id"], r["kind"], r["payload"]) for r in remaining] == [
                (other_id, quiet_hours.KIND_APPLICATION_DECISION, decision),
            ]

    asyncio.run(run())


def test_superseded_paid_confirmation(conference, monkeypatch):
    async def run():
        await setup_night(monkeypatch)
        async with session() as night:
            for number in (10, 11):
                await upload(night, "pdf", FILE, number)
                buttons = await card(night, MANAGER)
                await night.tap(MANAGER, buttons["rcpt_confirm"])
                if number == 10:
                    # Payment reset allows a second review in the same quiet window.
                    await db.update_payment_status(PAYER, "not_paid")
        async with session() as morning:
            monkeypatch.setattr(scheduler, "_bot", morning.bot)
            await both_flush(monkeypatch, MORNING)
            texts = morning.bot.texts_to(PAYER)
            assert len(texts) == 1 and "Оплата подтверждена" in texts[0]
            async with db._connect() as conn:
                errors = await conn.execute_fetchall("SELECT error FROM delayed_notifications ORDER BY id")
            assert errors == [("receipt decision superseded",), (None,)]

    asyncio.run(run())


def test_new_rejection_before_previous_notice_enqueues(conference, monkeypatch):
    async def run():
        await setup_night(monkeypatch)
        async with session() as world:
            await upload(world, "photo", FILE, 30)
            window = quiet_hours.defer_until

            async def submit_again(now, uid):
                assert (await db.get_user(uid))["payment_status"] == "not_paid"
                assert await db.submit_payment_receipt(uid, FILE, 31)
                assert await db.update_payment_status(uid, "not_paid", require_status="receipt_sent")
                return await window(now, uid)

            monkeypatch.setattr(quiet_hours, "defer_until", submit_again)
            feedback = await reject(world, MANAGER, "старая причина")
            assert any("Чек уже изменился" in text for text in feedback)
            assert not any("Отложено" in text for text in feedback)
            assert await quiet_hours.queued_count() == 0
            assert world.bot.texts_to(PAYER) == []

    asyncio.run(run())


@pytest.mark.parametrize("status", ["paid", "not_paid"])
@pytest.mark.parametrize("failure", ["immediate", "queue", "morning"])
def test_manager_sees_committed_result_and_transport_outcome(conference, monkeypatch, caplog, status, failure):
    async def run():
        await setup_night(monkeypatch)
        if failure == "immediate":
            await db.set_setting("quiet_hours_enabled", "off")
        if failure == "queue":
            async with db._connect() as conn:
                await conn.execute("CREATE TRIGGER broken_queue BEFORE INSERT ON delayed_notifications "
                                   "BEGIN SELECT RAISE(FAIL, 'test-private-error'); END")
                await conn.commit()
        async with session() as world:
            await upload(world, "pdf", FILE, 40)
            send = world.bot.send_message
            calls = []
            free_writers = []

            async def fail_participant(uid, *args, **kwargs):
                if uid == PAYER:
                    calls.append(uid)
                    # A second writer can acquire the database while Telegram is awaited.
                    async with db._connect() as conn:
                        await conn.execute("PRAGMA busy_timeout=100")
                        await conn.execute("BEGIN IMMEDIATE")
                        free_writers.append(uid)
                    raise OSError("test-private-error")
                return await send(uid, *args, **kwargs)

            monkeypatch.setattr(world.bot, "send_message", fail_participant)
            if status == "not_paid":
                feedback = await reject(world, MANAGER, "причина")
            else:
                buttons = await card(world, MANAGER)
                await world.tap(MANAGER, buttons["rcpt_confirm"])
                feedback = world.bot.alerts()
            assert (await db.get_user(PAYER))["payment_status"] == status
            if failure == "morning":
                assert any("Отложено до 08:00" in t for t in feedback)
                world.bot.calls.clear()
                monkeypatch.setattr(scheduler, "_bot", world.bot)
                await both_flush(monkeypatch, MORNING)
                assert await quiet_hours.flush_due(MORNING) == 0
                assert len(world.bot.texts_to(MANAGER)) == 1
                assert "подтвердить не удалось" in world.bot.texts_to(MANAGER)[0]
            else:
                assert any("Решение сохранено" in t and "подтвердить не удалось" in t for t in feedback)
                assert not any("Отложено" in t for t in feedback)
            assert len(calls) == (0 if failure == "queue" else 1)
            assert free_writers == calls
            assert "test-private-error" not in caplog.text
            assert FILE not in caplog.text
            assert await quiet_hours.queued_count() == 0

    asyncio.run(run())
