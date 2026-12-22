"""Reconcile the menu's approval snapshot with the paid screen and persisted receipt form."""
import asyncio
import json
import sqlite3
from contextlib import closing

import pytest

from config import config
from database import db
from database.receipt_identity import receipt_identity
from handlers import payment, payment_reentry
from handlers.states import Registration
from tests.test_free_selection_yl import CHECKLIST, FILES, PRAISE, buttons, delivered, setup
from tests.test_payment_completion_yl import BANK, MENU, OTHER_BANK, REOPEN, conference, documents
from tests.test_payment_file_paths_yl import session
from tests.test_payment_reentry_yl import old_caption
from tests.test_upload_guard_yl import OWNER, PAYER, RECEIVED, _update, store


def test_one_paid_option_from_menu_accepts_pdf_after_restart(conference, monkeypatch):
    async def run():
        async with session(conference, monkeypatch) as (world, state):
            caption = await old_caption(world, "ru")
            await state.set_data({"draft": "retain"})
            assert (await db.get_user(PAYER))["payment_option"] is None
            await world.send(PAYER, caption)
            [text] = world.bot.texts_to(PAYER)
            assert "1250" in text and BANK in text and OTHER_BANK not in text
            user = await db.get_user(PAYER)
            assert user["payment_option"] == "Участие" and user["payment_status"] == "not_paid"
            form = await state.storage.get_form(state.key)
            assert form.state == Registration.receipt_upload.state
            _, identity = json.loads(form.binding)
            assert tuple(identity) == receipt_identity(user)

        async with session(conference, monkeypatch) as (world, state):
            await world.dp.feed_update(world.bot, _update("pdf", "single-paid", 128, 880))
            assert world.bot.texts_to(PAYER) == [RECEIVED]
            assert len(world.bot.texts_to(OWNER)) == 1
            user = await db.get_user(PAYER)
            assert (user["payment_status"], user["receipt_file_id"]) == ("receipt_sent", "single-paid")
            assert await state.get_state() is None
            assert await state.get_data() == {"draft": "retain"}

    asyncio.run(run())


@pytest.mark.parametrize("change", ["reapproval", "replacement", "city"])
def test_menu_click_cannot_cross_application_change(conference, monkeypatch, change):
    async def run():
        with closing(sqlite3.connect(conference)) as conn, conn:
            conn.execute("UPDATE users SET approved_at='2026-12-22 07:00:00' WHERE telegram_id=?", (PAYER,))
        async with session(conference, monkeypatch) as (world, state):
            caption = await old_caption(world, "ru")
            await state.set_data({"draft": "retain"})
            check = payment_reentry.payment_menu_response

            async def change_after_check(user):
                assert await check(user) is None
                with closing(sqlite3.connect(conference)) as conn, conn:
                    if change == "replacement":
                        conn.execute("""
                            INSERT OR REPLACE INTO users
                                (telegram_id, registration_date, approved_at, season, participant_type,
                                 full_name, event_city, local_committee, status, payment_status)
                            SELECT telegram_id, registration_date, approved_at, season, participant_type,
                                   full_name, event_city, local_committee, status, payment_status
                            FROM users WHERE telegram_id=?
                        """, (PAYER,))
                    elif change == "city":
                        conn.execute("UPDATE users SET event_city='tyumen' WHERE telegram_id=?", (PAYER,))
                    else:
                        conn.execute("UPDATE users SET status='pending' WHERE telegram_id=?", (PAYER,))
                        conn.execute("UPDATE users SET status='approved' WHERE telegram_id=?", (PAYER,))
                return None

            with monkeypatch.context() as patch:
                patch.setattr(payment_reentry, "payment_menu_response", change_after_check)
                await world.send(PAYER, caption)
            assert (await db.get_user(PAYER))["payment_option"] is None
            assert world.bot.texts_to(PAYER) == [REOPEN] and not documents(world.bot)
            assert await state.get_state() is None and await state.get_data() == {"draft": "retain"}
            world.bot.calls.clear()
            await world.send(PAYER, caption)
            [text] = world.bot.texts_to(PAYER)
            assert "1250" in text and (OTHER_BANK if change == "city" else BANK) in text
            assert await state.get_state() == Registration.receipt_upload.state

    asyncio.run(run())


def test_menu_does_not_replace_a_form_started_during_selection(conference, monkeypatch):
    async def run():
        async with session(conference, monkeypatch) as (world, state):
            save = payment._save_offer

            async def begin_draft(*args):
                result = await save(*args)
                await state.set_state(Registration.email)
                await state.set_data({"draft": "new address"})
                return result

            monkeypatch.setattr(payment, "_save_offer", begin_draft)
            await world.send(PAYER, MENU)
            assert world.bot.texts_to(PAYER) == [REOPEN] and not documents(world.bot)
            assert await state.get_state() == Registration.email.state
            assert await state.get_data() == {"draft": "new address"}

    asyncio.run(run())


def test_paid_selection_after_free_materials_defer_and_reopen(store, monkeypatch):
    async def run():
        await setup()
        async with session(store, monkeypatch) as (world, state):
            free, paid = await buttons(world)
            await world.tap(PAYER, free)
            assert delivered(world) == ([PRAISE, CHECKLIST], FILES)
            world.bot.calls.clear()
            await world.tap(PAYER, paid)
            assert await state.get_state() == Registration.receipt_upload.state
            later = world.bot.last_markup(PAYER).inline_keyboard[-1][0].callback_data
            await world.tap(PAYER, later)
            assert await state.get_state() is None
            await world.send(PAYER, MENU)
            keyboard = world.bot.last_markup(PAYER).inline_keyboard
            await world.tap(PAYER, keyboard[0][0].callback_data)
            assert not documents(world.bot) and PRAISE not in delivered(world)[0]
            assert (await db.get_user(PAYER))["free_notice_attempt"] == "sent"

    asyncio.run(run())


def test_primary_key_upgrade_installs_approval_triggers_and_freezes_open_form(tmp_path, monkeypatch):
    path = str(tmp_path / "old.db")
    monkeypatch.setattr(config, "DB_PATH", path)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript("""
            CREATE TABLE users(telegram_id INTEGER PRIMARY KEY, full_name TEXT,
                approved_at TEXT, status TEXT, payment_option TEXT);
            CREATE TABLE fsm_storage(bot_id INTEGER, chat_id INTEGER, user_id INTEGER, thread_id INTEGER,
                business_connection_id TEXT, destiny TEXT, state TEXT, data TEXT);
        """)
        conn.execute("INSERT INTO users VALUES (?, 'Делегат', '2026', 'approved', 'Участие')", (PAYER,))
        for uid in (PAYER, PAYER + 1):
            conn.execute("INSERT INTO fsm_storage VALUES (1, ?, ?, NULL, NULL, 'default', ?, '{}')",
                         (uid, uid, Registration.receipt_upload.state))

    async def run():
        await db.init_db()
        with closing(sqlite3.connect(path)) as conn, conn:
            forms = dict(conn.execute("SELECT user_id, form_binding FROM fsm_storage"))
            _, identity = json.loads(forms[PAYER])
            assert tuple(identity) == receipt_identity(await db.get_user(PAYER))
            assert json.loads(forms[PAYER + 1])[1] == []
            conn.execute("UPDATE users SET free_notice_attempt='sent', status='pending' WHERE telegram_id=?", (PAYER,))
            conn.execute("UPDATE users SET status='approved' WHERE telegram_id=?", (PAYER,))
            conn.execute("INSERT INTO users(telegram_id,status) VALUES (?, 'approved')", (PAYER + 1,))
        user = await db.get_user(PAYER)
        assert user["payment_approval_id"] and user["free_notice_attempt"] is None
        assert (await db.get_user(PAYER + 1))["payment_approval_id"]
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("UPDATE users SET free_notice_attempt='in-flight' WHERE telegram_id=?", (PAYER,))
        await db.init_db()
        assert await db.get_user(PAYER) == dict(user, free_notice_attempt="in-flight")
        with closing(sqlite3.connect(path)) as conn:
            assert dict(conn.execute("SELECT user_id, form_binding FROM fsm_storage")) == forms

    asyncio.run(run())
