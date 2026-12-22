"""Telegram receipt moderation against two synthetic cities and independent FSMs."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config import config
from database import db
from domain import cities
from handlers.access.admin_caps import CapabilityMiddleware
from handlers.applications import admin_moderation as moderation
from handlers.states import ReceiptReview
from tests._dbtpl import fast_init_db
from tests.test_receipt_token_261128 import _Bot, _Callback, _Message, _State


OWNER, MANAGER, VOLUNTEER = 19101, 19102, 19103
SPB, TYUMEN = 19201, 19202


@pytest.fixture
def conference(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "synthetic.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [OWNER])
    fast_init_db()
    previous = cities.all_cities()
    cities.set_cities_for_test(cities.parse_cities("spb|Петербург;tyumen|Тюмень"))

    async def seed():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("quiet_hours_enabled", "off")
        await db.add_staff(MANAGER, "reg_manager", OWNER, city="spb")
        await db.add_staff(VOLUNTEER, "volunteer", OWNER, city="spb")
        for uid, city in ((SPB, "spb"), (TYUMEN, "tyumen")):
            await db.add_user({"telegram_id": uid, "full_name": city, "registration_date": "2026-12-22",
                               "event_city": city, "payment_status": "receipt_sent", "receipt_file_id": city})
        await cities.set_admin_city(OWNER, "*")

    try:
        asyncio.run(seed())
        yield
    finally:
        cities.set_cities_for_test(previous)


def callback(actor, action, uid=SPB):
    data = action if action == "admin_receipts" else f"{action}:{uid}"
    if action in ("rcpt_confirm", "rcpt_reject"):
        data += ":" + moderation._receipt_token("spb" if uid == SPB else "tyumen")
    cb = _Callback(data)
    cb.from_user = SimpleNamespace(id=actor)
    cb.message.answer_document = AsyncMock()
    cb.message.answer_photo = AsyncMock()
    cb.message.delete = AsyncMock()
    return cb


async def dispatch(cb, state, handler, *, reason=False):
    data = {"event_from_user": cb.from_user, "state": state,
            "raw_state": ReceiptReview.reject_reason.state if reason else None}

    async def call(event, data):
        if handler == moderation.rcpt_view:
            return await handler(event)
        return await handler(event, data["state"])

    return await CapabilityMiddleware()(call, cb, data)


@pytest.mark.parametrize("photo", [False, True])
def test_uid_view_uses_current_file_in_authorized_city(conference, photo):
    async def go():
        await db.update_payment_status(SPB, "receipt_sent", receipt_file_id="replacement")
        for actor, uid, allowed in ((OWNER, TYUMEN, True), (MANAGER, SPB, True),
                                    (VOLUNTEER, SPB, False), (MANAGER, TYUMEN, False)):
            cb = callback(actor, "rcpt_view", uid)
            if photo:
                cb.message.answer_document.side_effect = ValueError("synthetic photo")
            await dispatch(cb, _State(actor), moderation.rcpt_view)
            assert cb.message.answer_document.await_count == int(allowed)
            assert cb.message.answer_photo.await_count == int(allowed and photo)
            if allowed:
                assert cb.message.answer_document.await_args.args[0] == ("replacement" if uid == SPB else "tyumen")

    asyncio.run(go())


def test_queue_and_skip_use_selected_city(conference):
    async def go():
        state = _State(MANAGER)
        card = callback(MANAGER, "admin_receipts")
        await dispatch(card, state, moderation.show_receipts)
        assert "spb" in card.message.answers[-1] and "tyumen" not in card.message.answers[-1]
        foreign = callback(MANAGER, "rcpt_skip", TYUMEN)
        await dispatch(foreign, state, moderation.rcpt_skip)
        assert state.data["rcpt_skipped"] == []
        foreign.message.delete.assert_not_awaited()
        local = callback(MANAGER, "rcpt_skip")
        await dispatch(local, state, moderation.rcpt_skip)
        assert state.data["rcpt_skipped"] == [SPB]
        assert local.message.answers and "Пропущено" in local.message.answers[-1]

    asyncio.run(go())


@pytest.mark.parametrize("change", ["staff_city", "panel_city", "role", "delegate_city", "file"])
def test_reason_revalidates_current_access_and_file(conference, change):
    async def go():
        actor = OWNER if change == "panel_city" else MANAGER
        state = _State(actor)
        cb = callback(actor, "rcpt_reject")
        await dispatch(cb, state, moderation.rcpt_reject_start)
        assert state.state == ReceiptReview.reject_reason
        if change == "staff_city":
            await db.set_staff_city(actor, "tyumen")
        elif change == "panel_city":
            await cities.set_admin_city(actor, "tyumen")
        elif change == "role":
            await db.remove_staff(actor, "reg_manager", OWNER)
        elif change == "file":
            await db.update_payment_status(SPB, "receipt_sent", receipt_file_id="replacement")
        else:
            async with db._connect() as conn:
                await conn.execute("UPDATE users SET event_city='tyumen' WHERE telegram_id=?", (SPB,))
                await conn.commit()
        message = _Message(text="Причина", bot=_Bot())
        message.from_user = SimpleNamespace(id=actor)
        await moderation.rcpt_reject_reason(message, state)
        assert message.bot.sent == []
        assert state.state is None
        row = await db.get_user(SPB)
        assert row["payment_status"] == "receipt_sent"
        assert row["receipt_file_id"] == ("replacement" if change == "file" else "spb")
        assert (await db.get_user(TYUMEN))["payment_status"] == "receipt_sent"

    asyncio.run(go())


def test_roles_checked_again_before_photo_fallback(conference):
    async def go():
        cb = callback(MANAGER, "rcpt_view")

        async def change_assignment(*args, **kwargs):
            await db.remove_staff(MANAGER, "reg_manager", OWNER)
            raise ValueError("not a document")

        cb.message.answer_document.side_effect = change_assignment
        await dispatch(cb, _State(MANAGER), moderation.rcpt_view)
        cb.message.answer_photo.assert_not_awaited()

    asyncio.run(go())



@pytest.mark.parametrize("first", [None, OWNER, MANAGER], ids=["simultaneous", "confirm-first", "reject-first"])
def test_independent_reviewers_claim_one_decision(conference, monkeypatch, first):
    async def go():
        approver = callback(OWNER, "rcpt_confirm")
        approver_state = _State(OWNER)
        rejector_state = _State(MANAGER)
        rejection = callback(MANAGER, "rcpt_reject")
        await dispatch(rejection, rejector_state, moderation.rcpt_reject_start)
        reason = _Message(text="Нечитаемый чек", bot=rejection.bot)
        reason.from_user = rejection.from_user
        ready = asyncio.Event()
        completed = asyncio.Event()
        observed = {}

        async def submit(actor, operation):
            observed[actor] = (await db.get_user(SPB))["payment_status"]
            if len(observed) == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), timeout=5)
            if first is not None and actor != first:
                await asyncio.wait_for(completed.wait(), timeout=30)
            await operation()
            completed.set()

        await asyncio.gather(
            submit(OWNER, lambda: dispatch(approver, approver_state, moderation.rcpt_confirm)),
            submit(MANAGER, lambda: dispatch(reason, rejector_state, moderation.rcpt_reject_reason, reason=True)),
        )
        assert observed == {OWNER: "receipt_sent", MANAGER: "receipt_sent"}
        row = await db.get_user(SPB)
        assert row["receipt_file_id"] == "spb"
        assert (await db.get_user(TYUMEN))["payment_status"] == "receipt_sent"
        assert rejector_state.state is None
        paid = row["payment_status"] == "paid"
        if first is not None:
            assert paid == (first == OWNER)
        assert (paid and row["paid_at"]) or (row["payment_status"] == "not_paid" and not row["paid_at"])
        assert len(approver.bot.sent) == int(paid)
        assert len(rejection.bot.sent) == int(not paid)
        if paid:
            assert "подтверждена" in approver.answers[-1][0]
            assert "обработан" in reason.answers[0]
        else:
            assert "обработан" in approver.answers[0][0]
            assert "Готово" in reason.answers[0]

    monkeypatch.setattr("services.scheduler.cancel_payment_reminders", lambda uid: None)
    monkeypatch.setattr(moderation, "approval_notice_pending", AsyncMock(return_value=False))
    asyncio.run(go())



def test_confirm_waiting_for_staff_reassignment_uses_committed_city(conference, monkeypatch):
    async def go():
        state = _State(MANAGER)
        card = callback(MANAGER, "admin_receipts")
        await dispatch(card, state, moderation.show_receipts)
        decision = callback(MANAGER, "rcpt_confirm")
        started = asyncio.Event()
        review = moderation.review_receipt

        async def entering_review(*args, **kwargs):
            started.set()
            return await review(*args, **kwargs)

        monkeypatch.setattr(moderation, "review_receipt", entering_review)
        async with db._connect() as writer:
            await writer.execute("BEGIN IMMEDIATE")
            await writer.execute("UPDATE staff SET city='tyumen' WHERE telegram_id=?", (MANAGER,))
            action = asyncio.create_task(dispatch(decision, state, moderation.rcpt_confirm))
            await asyncio.wait_for(started.wait(), 10)
            await writer.commit()
        await asyncio.wait_for(action, 10)
        assert not decision.bot.sent and decision.answers[-1][1]
        assert (await db.get_user(SPB))["payment_status"] == "receipt_sent"
        assert (await db.get_user(TYUMEN))["payment_status"] == "receipt_sent"
        assert await db.get_staff_city(MANAGER) == "tyumen"

    asyncio.run(go())


def test_notification_failure_does_not_hold_writer_or_repeat_decision(conference, monkeypatch):
    async def go():
        cb = callback(MANAGER, "rcpt_confirm")
        seen = []

        async def fail_delivery(*args, **kwargs):
            # A second writer can commit before the failed Telegram send returns.
            await db.set_setting("synthetic_receipt_observed", "yes")
            seen.append((await db.get_user(SPB))["payment_status"])
            raise RuntimeError("synthetic delivery failure")

        cb.bot.send_message = fail_delivery
        await dispatch(cb, _State(MANAGER), moderation.rcpt_confirm)
        await dispatch(cb, _State(MANAGER), moderation.rcpt_confirm)
        assert seen == ["paid"] and await db.get_setting("synthetic_receipt_observed") == "yes"
        assert await db.update_payment_status(TYUMEN, "not_paid", require_status="receipt_sent") == 1
        assert (await db.get_user(TYUMEN))["payment_status"] == "not_paid"
        assert (await db.get_user(SPB))["payment_status"] == "paid"

    monkeypatch.setattr("services.scheduler.cancel_payment_reminders", lambda uid: None)
    asyncio.run(go())


def test_reason_without_identifiable_actor_is_denied(conference):
    async def go():
        state = _State(MANAGER)
        cb = callback(MANAGER, "rcpt_reject")
        await dispatch(cb, state, moderation.rcpt_reject_start)
        del state.key
        message = _Message(text="Причина", bot=_Bot())
        await moderation.rcpt_reject_reason(message, state)
        assert state.state is None
        assert not message.bot.sent
        assert (await db.get_user(SPB))["payment_status"] == "receipt_sent"

    asyncio.run(go())



def test_card_rechecks_access_before_rendering_participant(conference, monkeypatch):
    async def go():
        fetch = moderation.get_receipt_pending_users

        async def change_assignment_after_read(*args, **kwargs):
            rows = await fetch(*args, **kwargs)
            await db.set_staff_city(MANAGER, "tyumen")
            return rows

        monkeypatch.setattr(moderation, "get_receipt_pending_users", change_assignment_after_read)
        cb = callback(MANAGER, "admin_receipts")
        await dispatch(cb, _State(MANAGER), moderation.show_receipts)
        assert not cb.message.markup
        assert cb.message.answers and "spb" not in cb.message.answers[-1]

    asyncio.run(go())
