"""Reapproval must leave an active edit intact across a change of city."""
import asyncio
import sqlite3

import pytest
from aiogram.fsm.context import FSMContext

from database import db
from database.fsm_storage import SqliteStorage
from domain.cities import per_city_key
from handlers import payment
from handlers.applications import admin_moderation
from handlers.states import Registration
from tests.test_payment_completion_yl import BANK, MENU, OTHER_BANK, conference, documents, writes
from tests.test_payment_file_paths_yl import session
from tests.test_payment_reentry_yl import reply_keys
from tests.test_upload_guard_yl import OWNER, PAYER, RECEIVED, _update, store


@pytest.mark.parametrize("edit", ["before-tariff-write", "unreadable-form"])
def test_external_approval_then_reopen_in_tyumen(conference, monkeypatch, edit):
    async def run():
        await db.set_setting(per_city_key("payment_options", "tyumen"), "Тюменский билет|1750")
        async with session(conference, monkeypatch) as (world, state):
            await world.send(PAYER, MENU)
            assert BANK in world.bot.texts_to(PAYER)[-1]
            old_form = await payment.payment_form(state)
            old_user = await db.get_user(PAYER)
            assert old_user["payment_option"] == "Участие" and not old_user["delegation_answer_id"]

        async with session(conference, monkeypatch) as (world, state):
            assert await payment.payment_form(state) == old_form
            await db.set_user_status(PAYER, "pending")
            await db.update_user_answers(PAYER, {"event_city": "tyumen"}, allowed_columns=["event_city"])
            save_offer = payment._save_offer
            draft = {"email": "new-tyumen@example.invalid"}

            async def begin_edit_before_commit(*args, **kwargs):
                await state.set_state(Registration.email)
                await state.set_data(draft)
                return await save_offer(*args, **kwargs)

            async def fail_read(key):
                raise sqlite3.OperationalError("synthetic FSM read failure")

            with monkeypatch.context() as patch:
                if edit == "before-tariff-write":
                    patch.setattr(payment, "_save_offer", begin_edit_before_commit)
                else:
                    await state.set_state(Registration.email)
                    await state.set_data(draft)
                    patch.setattr(state.storage, "get_form", fail_read)
                tasks = []
                patch.setattr(admin_moderation, "_spawn", lambda coro: tasks.append(asyncio.create_task(coro)))
                await world.tap(OWNER, f"appr_approve:{PAYER}")
                await asyncio.gather(*tasks)
            approved = await db.get_user(PAYER)
            assert approved["status"] == "approved"
            assert approved["payment_approval_id"] != old_user["payment_approval_id"]
            assert await state.get_state() == Registration.email.state
            assert await state.get_data() == draft
            assert approved["payment_option"] == old_user["payment_option"]
            assert not documents(world.bot) and "receipt" not in writes(conference)
            assert all(OTHER_BANK not in text for text in world.bot.texts_to(PAYER))

            for _ in range(2):
                await world.send(PAYER, "/start")
                assert await state.get_state() is None and MENU in reply_keys(world)
            await world.send(PAYER, MENU)
            details = world.bot.texts_to(PAYER)[-1]
            assert OTHER_BANK in details and BANK not in details and "1750" in details
            screen_id = world.bot._mid
            current_form = await payment.payment_form(state)
            assert current_form.binding and current_form.binding != old_form.binding

        async with session(conference, monkeypatch) as (world, state):
            assert await payment.payment_form(state) == current_form
            before_file = await db.get_user(PAYER)
            await world.dp.feed_update(world.bot, _update("pdf", "delayed-spb", 128, screen_id - 1))
            assert await db.get_user(PAYER) == before_file
            assert await payment.payment_form(state) == current_form and not world.bot.texts_to(OWNER)
            assert RECEIVED not in world.bot.texts_to(PAYER)
            await asyncio.sleep(payment._RECEIPT_MIN_INTERVAL_SEC)
            await world.dp.feed_update(world.bot, _update("pdf", "current-tyumen", 128, screen_id + 1))
            user = await db.get_user(PAYER)
            assert (user["payment_status"], user["receipt_file_id"], user["receipt_message_id"]) == (
                "receipt_sent", "current-tyumen", screen_id + 1,
            )
            assert writes(conference)["receipt"] == 1
            assert len(world.bot.texts_to(OWNER)) == 1 and world.bot.texts_to(PAYER)[-1] == RECEIVED
            assert await state.get_state() is None

    asyncio.run(run())


@pytest.mark.parametrize("index", [0, 1], ids=["paid", "free"])
def test_draft_opened_after_tariff_button(conference, monkeypatch, index):
    async def run():
        await db.set_setting("payment_options", "Обычный|1250\nБесплатный|0")
        async with session(conference, monkeypatch) as (world, state):
            await world.send(PAYER, MENU)
            button = world.bot.last_markup(PAYER).inline_keyboard[index][0].callback_data
            assert await state.get_state() is None
            before = await db.get_user(PAYER)
            save_offer = payment._save_offer
            editor = SqliteStorage(conference)
            fresh = FSMContext(storage=editor, key=state.key)
            draft = {"email": "concurrent@example.invalid"}

            async def begin_edit(*args, **kwargs):
                await fresh.set_state(Registration.email)
                await fresh.set_data(draft)
                return await save_offer(*args, **kwargs)

            try:
                monkeypatch.setattr(payment, "_save_offer", begin_edit)
                await world.tap(PAYER, button)
                assert await fresh.get_state() == Registration.email.state and await fresh.get_data() == draft
                assert await db.get_user(PAYER) == before
                assert not documents(world.bot) and not writes(conference)
                assert world.bot.alerts() == [payment.REOPEN]
            finally:
                await editor.close()

    asyncio.run(run())
