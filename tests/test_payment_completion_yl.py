"""Reopening payment while a receipt, decision, or settings edit commits in SQLite."""
import asyncio
import sqlite3
from contextlib import closing

import pytest
from aiogram.methods import SendDocument

from database import db
from domain import cities
from handlers import payment, registration
from handlers.applications import admin_moderation
from handlers.states import Registration
from keyboards.builders import get_main_menu_kb
from tests.test_payment_file_paths_yl import session
from tests.test_upload_guard_yl import OWNER, PAYER, RECEIVED, _seed, _update, store


MENU = "💳 Оплата"
PDF = "synthetic-pdf-receipt"
BONUS = "training-registration-document"
CHECKLIST = "training-checklist"
REOPEN = "Откройте оплату заново."
BANK = "TEST-SPB"
OTHER_BANK = "TEST-TYUMEN"


@pytest.fixture
def conference(store):
    previous = cities.all_cities()
    cities.set_cities_for_test(cities.parse_cities("spb|Петербург;tyumen|Тюмень"))
    _seed()

    async def configure():
        await db.set_user_status(PAYER, "approved")
        for key, value in {
            "event_type": "conference", "event_city_enabled": "on", "payment_enabled": "on",
            "payment_options": "Участие|1250|full", "payment_requisites": "",
            cities.per_city_key("payment_requisites", "spb"): BANK,
            cities.per_city_key("payment_requisites", "tyumen"): OTHER_BANK,
            "reg_bonus_enabled": "on", "reg_bonus_doc_file_id": BONUS,
            "checklist_doc_file_id": CHECKLIST, "quiet_hours_enabled": "off",
        }.items():
            await db.set_setting(key, value)
        await cities.set_admin_city(OWNER, "*")

    try:
        asyncio.run(configure())
        with closing(sqlite3.connect(store)) as connection, connection:
            connection.executescript("""
                CREATE TABLE observed_writes(kind TEXT);
                CREATE TRIGGER accepted AFTER UPDATE OF receipt_file_id ON users
                WHEN NEW.receipt_attempt_id IS NOT OLD.receipt_attempt_id
                BEGIN INSERT INTO observed_writes VALUES ('receipt'); END;
                CREATE TRIGGER approved AFTER UPDATE OF approval_notice_approved_at ON users
                BEGIN INSERT INTO observed_writes VALUES ('approval'); END;
                CREATE TRIGGER checklist AFTER UPDATE OF checklist_sent ON users
                BEGIN INSERT INTO observed_writes VALUES ('checklist'); END;
            """)
        yield store
    finally:
        cities.set_cities_for_test(previous)


def writes(path):
    with closing(sqlite3.connect(path)) as read:
        return dict(read.execute("SELECT kind, COUNT(*) FROM observed_writes GROUP BY kind"))


def documents(bot):
    return [c.document for c in bot.calls if isinstance(c, SendDocument)]


@pytest.mark.parametrize("change", ["receipt", "confirmed", "bank", "free", "no_tariff", "off", "track", "city", "unknown_city", "read"])
def test_menu_after_eligibility_check(conference, monkeypatch, change):
    async def run():
        async with session(conference, monkeypatch) as (world, state):
            bot = world.bot
            keyboard = await get_main_menu_kb(PAYER)
            assert MENU in [button.text for row in keyboard.keyboard for button in row]
            await bot.send_message(PAYER, "Меню", reply_markup=keyboard)
            bot.calls.clear()
            if change == "unknown_city":
                await db.update_user_answers(PAYER, {"event_city": "missing"}, allowed_columns=["event_city"])
            reached, release = asyncio.Event(), asyncio.Event()
            source = payment.payment_screen_source

            async def paused(uid, screen, *, render=False):
                if screen == "picker" and render and not reached.is_set():
                    reached.set()
                    await release.wait()
                    if change == "read":
                        raise sqlite3.OperationalError("synthetic read failure")
                return await source(uid, screen, render=render)

            monkeypatch.setattr(payment, "payment_screen_source", paused)
            menu = asyncio.create_task(world.send(PAYER, MENU))
            try:
                await asyncio.wait_for(reached.wait(), timeout=30)
                expected = REOPEN
                if change in ("receipt", "confirmed"):
                    await state.set_state(Registration.receipt_upload)
                    await world.dp.feed_update(bot, _update("pdf", PDF, 128, 501))
                    assert bot.texts_to(PAYER) == [RECEIVED]
                    assert len(bot.texts_to(OWNER)) == 1
                    assert writes(conference) == {"receipt": 1}
                    expected = "Чек уже на проверке."
                    if change == "confirmed":
                        row = await db.get_user(PAYER)
                        token = admin_moderation._receipt_token(PDF, row["receipt_attempt_id"])
                        await world.tap(OWNER, f"rcpt_confirm:{PAYER}:{token}")
                        assert (await db.get_user(PAYER))["payment_status"] == "paid"
                        assert documents(bot) == [BONUS, CHECKLIST]
                        assert writes(conference) == {"receipt": 1, "approval": 1, "checklist": 1}
                        expected = "Оплата уже подтверждена."
                elif change in ("off", "free", "no_tariff", "bank"):
                    key, value = {
                        "off": ("payment_enabled", "off"), "free": ("payment_options", "Участие|0"),
                        "no_tariff": ("payment_options", "Ночь|900|party_overnight"),
                        "bank": ("payment_requisites", " "),
                    }[change]
                    await db.set_setting(cities.per_city_key(key, "spb"), value)
                elif change in ("track", "city"):
                    async with db._connect() as conn:
                        if change == "city":
                            await conn.execute("UPDATE users SET event_city='tyumen' WHERE telegram_id=?", (PAYER,))
                        else:
                            await conn.execute("UPDATE users SET participant_type='party_overnight' WHERE telegram_id=?", (PAYER,))
                        await conn.commit()
                before = await db.get_user(PAYER)
                counters = writes(conference)
                expected_state = None
                if change in ("receipt", "confirmed", "read"):
                    await state.set_state(Registration.email)
                    expected_state = Registration.email.state
                await state.set_data({"draft": "retained"})
                bot.calls.clear()
            finally:
                release.set()
                await menu
            assert bot.texts_to(PAYER) == [expected]
            assert not bot.texts_to(OWNER) and documents(bot) == []
            assert (await state.get_state(), await state.get_data()) == (expected_state, {"draft": "retained"})
            if change in ("receipt", "confirmed"):
                await state.clear()  # End the unrelated form, then tap the old reply keyboard again.
                await world.send(PAYER, MENU)
                assert len(bot.texts_to(PAYER)) == 2 and documents(bot) == []
                assert not bot.texts_to(OWNER)
                assert await state.get_state() is None
            assert writes(conference) == counters and await db.get_user(PAYER) == before
    asyncio.run(run())


def test_delivery_failure_then_menu_and_rejected_receipt(conference, monkeypatch):
    async def run():
        async with session(conference, monkeypatch) as (world, state):
            bot = world.bot
            send = bot.send_message
            failed = []

            async def fail_once(uid, text, **kwargs):
                if BANK in text and not failed:
                    failed.append(text)
                    raise RuntimeError("synthetic Telegram delivery error")
                return await send(uid, text, **kwargs)

            monkeypatch.setattr(bot, "send_message", fail_once)
            await world.send(PAYER, MENU)
            assert len(failed) == 1 and bot.texts_to(PAYER) == [REOPEN]
            assert documents(bot) == [] and writes(conference) == {} and await state.get_state() is None
            for attempt, file_id in enumerate((PDF, "new-pdf"), 1):
                await world.send(PAYER, MENU)
                text = bot.texts_to(PAYER)[-1]
                assert BANK in text and OTHER_BANK not in text and "1250" in text
                assert await state.get_state() == Registration.receipt_upload.state
                await world.dp.feed_update(bot, _update("pdf", file_id, 128, 600 + attempt))
                assert (await db.get_user(PAYER))["receipt_file_id"] == file_id
                assert bot.texts_to(PAYER)[-1] == RECEIVED and len(bot.texts_to(OWNER)) == attempt
                assert documents(bot) == [] and writes(conference) == {"receipt": attempt}
                if attempt == 1:
                    assert await db.update_payment_status(PAYER, "not_paid", require_status="receipt_sent",
                                                          require_receipt_file_id=PDF) == 1
                    monkeypatch.setattr(payment, "_last_receipt_upload", {})
    asyncio.run(run())


@pytest.mark.parametrize("choice", [False, True], ids=["first-approval", "explicit-free-offer"])
def test_genuine_completion(conference, monkeypatch, choice):
    async def run():
        async with session(conference, monkeypatch) as (world, _):
            await db.set_setting("payment_options", "Бесплатно|0\nБилет|1250" if choice else "Бесплатно|0")
            await registration.approve_user(world.bot, PAYER)
            if choice:
                assert documents(world.bot) == [] and writes(conference) == {}
                await world.send(PAYER, MENU)
                assert BANK in world.bot.texts_to(PAYER)[-1] and writes(conference) == {}
                markup = world.bot.last_markup(PAYER)
                await world.tap(PAYER, markup.inline_keyboard[0][0].callback_data)
            assert documents(world.bot) == [BONUS, CHECKLIST]
            assert writes(conference) == {"approval": 1, "checklist": 1}
    asyncio.run(run())
