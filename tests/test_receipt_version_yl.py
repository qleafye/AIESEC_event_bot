"""Attempt-bound receipt cards exercised through the Telegram routers and real SQLite."""
import asyncio
import hashlib
import sqlite3
import subprocess
import sys
from contextlib import asynccontextmanager, closing

import pytest
from aiogram.methods import SendDocument

from config import config
from database import db
from domain import cities
from handlers import payment
from handlers.applications import admin_moderation as moderation
from handlers.states import ReceiptReview, Registration
from tests._dbtpl import fast_init_db
from tests._forum_day_world import RecordingBot, World, attached_dispatcher
from tests.test_upload_guard_yl import PAYER, _update


OWNER, MANAGER, OTHER = 77001, 77002, 77003
FILE = "synthetic-telegram-media-" + "x" * 90
BANK = "synthetic-payment-requisites"


@pytest.fixture
def conference(tmp_path, monkeypatch):
    path = str(tmp_path / "receipt.db")
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(config, "ADMIN_IDS", [OWNER])
    monkeypatch.setattr(config, "GOOGLE_SHEET_ID", "")
    monkeypatch.setattr(payment, "_last_receipt_upload", {})
    monkeypatch.setattr(payment, "_storage", None)
    fast_init_db()
    previous = cities.all_cities()
    cities.set_cities_for_test(cities.parse_cities("spb|Петербург;tyumen|Тюмень"))

    async def seed():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("quiet_hours_enabled", "off")
        await db.set_setting("payment_requisites", BANK)
        await cities.set_admin_city(OWNER, "spb")
        await db.add_staff(MANAGER, "reg_manager", OWNER, city="spb")
        for uid, city in ((PAYER, "spb"), (OTHER, "tyumen")):
            await db.add_user({"telegram_id": uid, "full_name": "Участник " + city,
                               "status": "approved", "registration_date": "2026-12-22",
                               "event_city": city, "payment_status": "not_paid"})

    try:
        asyncio.run(seed())
        yield path
    finally:
        cities.set_cities_for_test(previous)


@asynccontextmanager
async def session():
    bot = RecordingBot()
    try:
        with attached_dispatcher() as dispatcher:
            yield World(dispatcher, bot, None, None)
    finally:
        await bot.session.close()


def state(world, uid):
    return world.dp.fsm.get_context(bot=world.bot, chat_id=uid, user_id=uid)


async def upload(world, kind, file_id, number):
    payment._last_receipt_upload.pop(PAYER, None)  # each synthetic upload is outside the rate window
    await state(world, PAYER).set_state(Registration.receipt_upload)
    await world.dp.feed_update(world.bot, _update(kind, file_id, 200, number))


async def card(world, actor):
    world.bot.calls.clear()
    await world.tap(actor, "admin_receipts")
    markup = world.bot.last_markup(actor)
    buttons = {b.callback_data.split(":")[0]: b.callback_data
               for row in markup.inline_keyboard for b in row}
    assert set(buttons) == {"rcpt_confirm", "rcpt_reject", "rcpt_skip", "rcpt_view"}
    assert all(len(value.encode("utf-8")) <= 64 for value in buttons.values())
    assert all(FILE not in value and BANK not in value
               for value in [*buttons.values(), *world.bot.texts_to(actor)])
    return buttons


def receipt(path, uid=PAYER):
    with closing(sqlite3.connect(path)) as read:
        return read.execute(
            "SELECT payment_status, receipt_file_id, receipt_message_id, paid_at FROM users WHERE telegram_id=?",
            (uid,),
        ).fetchone()


@pytest.mark.parametrize("kind", ["pdf", "photo"])
def test_same_media_after_rejection(conference, kind):
    async def go():
        async with session() as world:
            await upload(world, kind, FILE, 110)
            old = await card(world, MANAGER)
            await world.tap(MANAGER, old["rcpt_reject"])
            assert await state(world, MANAGER).get_state() == ReceiptReview.reject_reason.state
            await world.tap(OWNER, old["rcpt_reject"])
            await world.send(OWNER, "нечитаемо")
            assert receipt(conference) == ("not_paid", FILE, 110, None)
            await upload(world, kind, FILE, 110)
            assert receipt(conference) == ("not_paid", FILE, 110, None)
            await upload(world, kind, FILE, 111)
            assert receipt(conference) == ("receipt_sent", FILE, 111, None)
            world.bot.calls.clear()
            await world.tap(OWNER, old["rcpt_confirm"])
            assert receipt(conference) == ("receipt_sent", FILE, 111, None)
            await world.tap(OWNER, old["rcpt_reject"])
            assert await state(world, OWNER).get_state() is None
            await world.send(MANAGER, "запоздалая причина")
            assert await state(world, MANAGER).get_state() is None
            assert receipt(conference) == ("receipt_sent", FILE, 111, None)
            assert world.bot.texts_to(PAYER) == []
            assert world.bot.alerts().count(moderation._STALE_RECEIPT_ALERT) == 2
            assert moderation._STALE_RECEIPT_ALERT in world.bot.texts_to(MANAGER)
            fresh = await card(world, MANAGER)
            assert old["rcpt_confirm"] != fresh["rcpt_confirm"]
            assert old["rcpt_reject"] != fresh["rcpt_reject"]

        # Reconstruct the dispatcher, both FSMs, bot and DB connections before using the card.
        async with session() as restarted:
            assert await card(restarted, MANAGER) == fresh
            await restarted.tap(MANAGER, fresh["rcpt_confirm"])
            status, file_id, number, paid_at = receipt(conference)
            assert (status, file_id, number) == ("paid", FILE, 111) and paid_at
            assert sum("Оплата подтверждена" in text for text in restarted.bot.texts_to(PAYER)) == 1
            assert receipt(conference, OTHER) == ("not_paid", None, None, None)

    asyncio.run(go())


@pytest.mark.parametrize("restore", [False, True], ids=["changed-file", "same-file-new-message"])
def test_queue_rechecks_selected_attempt_before_exposing_card(conference, monkeypatch, restore):
    async def go():
        assert await db.submit_payment_receipt(PAYER, FILE, 201)
        read_batch = moderation.get_receipt_pending_users

        async def change_after_snapshot(*args, **kwargs):
            batch = await read_batch(*args, **kwargs)
            assert await db.submit_payment_receipt(PAYER, "different-media", 202)
            if restore:
                assert await db.submit_payment_receipt(PAYER, FILE, 203)
            return batch

        monkeypatch.setattr(moderation, "get_receipt_pending_users", change_after_snapshot)
        async with session() as world:
            await world.tap(MANAGER, "admin_receipts")
            assert world.bot.last_markup(MANAGER) is None
            assert world.bot.texts_to(MANAGER) == [moderation._STALE_RECEIPT_ALERT]
            assert receipt(conference) == ("receipt_sent", FILE if restore else "different-media",
                                           203 if restore else 202, None)

    asyncio.run(go())


def test_old_card_in_parallel_with_current_reason_after_file_returns(conference):
    async def go():
        async with session() as world:
            await upload(world, "photo", FILE, 210)
            old = await card(world, OWNER)
            await upload(world, "pdf", "different-media", 211)
            await world.tap(MANAGER, old["rcpt_view"])
            viewed = [call.document for call in world.bot.calls if isinstance(call, SendDocument)]
            assert viewed == ["different-media"]
            await upload(world, "photo", FILE, 212)
            current = await card(world, MANAGER)
            await db.set_staff_city(MANAGER, "tyumen")
            await world.tap(MANAGER, current["rcpt_view"])
            await world.tap(MANAGER, current["rcpt_confirm"])
            assert not any(isinstance(call, SendDocument) for call in world.bot.calls)
            assert receipt(conference) == ("receipt_sent", FILE, 212, None)
            await db.set_staff_city(MANAGER, "spb")
            await world.tap(MANAGER, current["rcpt_reject"])
            assert await state(world, MANAGER).get_state() == ReceiptReview.reject_reason.state
            world.bot.calls.clear()
            barrier = asyncio.Barrier(2)

            async def submit(action, *args):
                await asyncio.wait_for(barrier.wait(), 10)
                await action(*args)

            await asyncio.gather(submit(world.tap, OWNER, old["rcpt_confirm"]),
                                 submit(world.send, MANAGER, "нужна новая копия"))
            assert receipt(conference) == ("not_paid", FILE, 212, None)
            assert receipt(conference, OTHER) == ("not_paid", None, None, None)
            assert moderation._STALE_RECEIPT_ALERT in world.bot.alerts()
            messages = world.bot.texts_to(PAYER)
            assert len(messages) == 1 and "нужна новая копия" in messages[0]

    asyncio.run(go())


def test_historical_card_and_new_uploads_without_message_number(conference):
    async def go():
        assert await db.update_payment_status(PAYER, "receipt_sent", receipt_file_id=FILE)
        legacy = hashlib.sha256(FILE.encode()).hexdigest()[:12]
        async with session() as world:
            original = await card(world, OWNER)
            assert original["rcpt_reject"] == f"rcpt_reject:{PAYER}:{legacy}"
            await world.tap(OWNER, original["rcpt_reject"])
            await world.send(OWNER, "переснять")
            assert receipt(conference) == ("not_paid", FILE, None, None)
            assert await db.submit_payment_receipt(PAYER, FILE, None)
            first = await card(world, MANAGER)
            await world.tap(OWNER, original["rcpt_confirm"])
            assert receipt(conference) == ("receipt_sent", FILE, None, None)
            await world.tap(MANAGER, first["rcpt_reject"])
            await world.send(MANAGER, "переснять")
            assert await db.submit_payment_receipt(PAYER, FILE, None)
            second = await card(world, OWNER)
            assert second["rcpt_confirm"] != first["rcpt_confirm"]
            await world.tap(MANAGER, first["rcpt_confirm"])
            assert receipt(conference) == ("receipt_sent", FILE, None, None)
            await world.tap(OWNER, second["rcpt_confirm"])
            assert receipt(conference)[0] == "paid"

    asyncio.run(go())


def test_fresh_process_checks_persisted_card_after_repeated_unnumbered_upload(conference):
    async def buttons():
        assert await db.submit_payment_receipt(PAYER, FILE, None)
        async with session() as world:
            old = await card(world, OWNER)
            await world.tap(OWNER, old["rcpt_reject"])
            await world.send(OWNER, "переснять")
            assert await db.submit_payment_receipt(PAYER, FILE, None)
            fresh = await card(world, OWNER)
            return old["rcpt_confirm"], fresh["rcpt_confirm"]

    old, fresh = asyncio.run(buttons())
    # A clean interpreter shares only the committed SQLite file and the two callbacks.
    script = """
import asyncio, sys
from config import config
from services.applications.receipt_moderation import review_receipt
path, actor, old, fresh, isolated = sys.argv[1:]
assert isolated != 'True' or getattr(sys, 'yl_isolated', False)
config.DB_PATH = path
config.ADMIN_IDS = [int(actor)]
async def decide(callback):
    _, uid, token = callback.split(':')
    return (await review_receipt(int(actor), int(uid), token, decision='paid'))[0]
assert asyncio.run(decide(old)) == 'stale'
assert asyncio.run(decide(fresh)) == 'ok'
"""
    subprocess.run([sys.executable, "-B", "-c", script, conference, str(OWNER), old, fresh,
                    str(getattr(sys, "yl_isolated", False))], check=True, timeout=90)
    status, file_id, number, paid_at = receipt(conference)
    assert (status, file_id, number) == ("paid", FILE, None) and paid_at
