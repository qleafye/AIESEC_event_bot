"""An accepted PDF belongs to the application whose paid instructions were displayed."""
import asyncio
import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from database import db
from domain.cities import per_city_key
from handlers import payment
from handlers.states import Registration
from tests import _forum_day_world as kit
from tests.test_payment_reentry_yl import chat, seed
from tests.test_upload_guard_yl import OWNER, PAYER, RECEIVED, _update, store


CATALOG = "Для волонтёров|0\nДелегат|1250"
WAITING = Registration.receipt_upload.state


async def open_paid(world, state, *, third=False):
    await seed("spb", "ru", options=CATALOG + ("\nГость|900" if third else ""))
    await world.send(PAYER, "💳 Оплата")
    buttons = world.bot.last_markup(PAYER).inline_keyboard
    await world.tap(PAYER, buttons[1][0].callback_data)
    assert await state.get_state() == WAITING
    world.bot.calls.clear()
    return buttons


def change(path, which):
    with closing(sqlite3.connect(path)) as con, con:
        if which == "reapproval":
            # Keep approved_at unchanged, including NULL on a legacy row.
            con.execute("UPDATE users SET status='pending' WHERE telegram_id=?", (PAYER,))
            con.execute("UPDATE users SET status='approved' WHERE telegram_id=?", (PAYER,))
        else:
            fields = {
                "city": "event_city='tyumen'",
                "season": "season='next', registration_date='2027-01-03'",
                "track": "participant_type='party'",
                "approval-id": "payment_approval_id='another-approval'",
                "tariff": "payment_option='Для волонтёров'",
            }
            con.execute(f"UPDATE users SET {fields[which]} WHERE telegram_id=?", (PAYER,))


def assert_refused(path, world):
    with closing(sqlite3.connect(path)) as con:
        assert con.execute(
            "SELECT payment_status,receipt_message_id,receipt_file_id,receipt_attempt_id "
            "FROM users WHERE telegram_id=?", (PAYER,),
        ).fetchone() == ("not_paid", None, None, None)
    assert not world.bot.texts_to(OWNER)
    assert any("заново" in text for text in world.bot.texts_to(PAYER))


@pytest.mark.parametrize("which", ["city", "season", "reapproval", "track", "tariff"])
def test_identity_changes_before_write(store, monkeypatch, which):
    async def run():
        async with chat(store, monkeypatch) as (world, state):
            await open_paid(world, state)
            reached, release = asyncio.Event(), asyncio.Event()
            submit = payment.submit_payment_receipt

            async def paused(uid, file_id, message_id):
                reached.set()
                await release.wait()
                return await submit(uid, file_id, message_id)

            monkeypatch.setattr(payment, "submit_payment_receipt", paused)
            task = asyncio.create_task(world.dp.feed_update(world.bot, _update("pdf", "old", 32, 800)))
            try:
                await asyncio.wait_for(reached.wait(), timeout=20)
                change(store, which)
                await state.set_state(Registration.email)
                await state.set_data({"draft": "new"})
            finally:
                release.set()
                await task
            assert_refused(store, world)
            assert await state.get_state() == Registration.email.state
            assert await state.get_data() == {"draft": "new"}

    asyncio.run(run())


@pytest.mark.parametrize("which", ["city", "reapproval", "approval-id", "tariff"])
def test_prior_screen_survives_restart(store, monkeypatch, which):
    async def run():
        async with chat(store, monkeypatch) as (world, state):
            await open_paid(world, state)
        change(store, which)
        async with chat(store, monkeypatch) as (world, state):
            assert await state.get_state() == WAITING
            await world.dp.feed_update(world.bot, _update("pdf", "old", 32, 801))
            assert_refused(store, world)

    asyncio.run(run())


def test_new_paid_choice_during_upload(store, monkeypatch):
    async def run():
        async with chat(store, monkeypatch) as (world, state):
            buttons = await open_paid(world, state, third=True)
            submit = payment.submit_payment_receipt
            send = world.bot.send_message
            old = _update("pdf", "old", 32, 801)
            delivered = None

            async def record_delivery(chat_id, text, **kwargs):
                nonlocal delivered
                message = await send(chat_id, text, **kwargs)
                if chat_id == PAYER and "Вариант: Гость\n" in text:
                    delivered = message
                return message

            async def change_choice(*args):
                await world.tap(PAYER, buttons[2][0].callback_data)
                assert (await db.get_user(PAYER))["payment_option"] == "Гость"
                world.bot.calls.clear()
                return await submit(*args)

            with monkeypatch.context() as patch:
                patch.setattr(world.bot, "send_message", record_delivery)
                patch.setattr(payment, "submit_payment_receipt", change_choice)
                await world.dp.feed_update(world.bot, old)
            assert_refused(store, world)
            assert await state.get_state() == WAITING
            assert delivered is not None
            assert "Учебные реквизиты YL" in delivered.text
            assert old.message.message_id < delivered.message_id
            monkeypatch.setattr(payment, "_last_receipt_upload", {})
            world.bot.calls.clear()
            # The refusal can add a message after the new instructions.
            fresh = _update("pdf", "current", 32, world.bot._mid + 1)
            assert delivered.message_id < fresh.message.message_id
            await world.dp.feed_update(world.bot, fresh)
            assert world.bot.texts_to(PAYER) == [RECEIVED]
            assert len(world.bot.texts_to(OWNER)) == 1

    asyncio.run(run())


def test_settings_edit_after_real_form_keeps_receipt_open(store, monkeypatch):
    async def run():
        async with chat(store, monkeypatch) as (world, state):
            await open_paid(world, state)
        for key, value in (("payment_enabled", "off"), ("payment_options", "Делегат|3000"),
                           ("payment_requisites", "Новые учебные реквизиты")):
            await db.set_setting(per_city_key(key, "spb"), value)
        async with chat(store, monkeypatch) as (world, _):
            await world.dp.feed_update(world.bot, _update("pdf", "offered", 32, 803))
            assert world.bot.texts_to(PAYER) == [RECEIVED]
            assert len(world.bot.texts_to(OWNER)) == 1

    asyncio.run(run())


def test_memory_form_survives_reselection_after_commit(store, monkeypatch):
    async def run():
        bot = kit.RecordingBot()
        try:
            with kit.attached_dispatcher() as dp:
                world = kit.World(dp, bot, None, None)
                state = dp.fsm.get_context(bot=bot, chat_id=PAYER, user_id=PAYER)
                await state.set_data({"draft": "keep"})
                buttons = await open_paid(world, state)
                old = _update("pdf", "original", 32, 900)
                submit = payment.submit_payment_receipt

                async def reopen_after_commit(*args):
                    accepted = await submit(*args)
                    assert accepted
                    assert await db.update_payment_status(PAYER, "not_paid", require_status="receipt_sent")
                    await world.tap(PAYER, buttons[1][0].callback_data)
                    return accepted

                with monkeypatch.context() as patch:
                    patch.setattr(payment, "submit_payment_receipt", reopen_after_commit)
                    await dp.feed_update(bot, old)
                assert await state.get_state() == WAITING
                assert (await state.get_data())["draft"] == "keep"

                bot.calls.clear()
                monkeypatch.setattr(payment, "_last_receipt_upload", {})
                await dp.feed_update(bot, old)
                assert not bot.texts_to(PAYER) and not bot.texts_to(OWNER)
                assert await state.get_state() == WAITING

                monkeypatch.setattr(payment, "_last_receipt_upload", {})
                await dp.feed_update(bot, _update("pdf", "replacement", 64, 901))
                assert bot.texts_to(PAYER) == [RECEIVED] and len(bot.texts_to(OWNER)) == 1
                assert (await state.get_state(), await state.get_data()) == (None, {"draft": "keep"})
        finally:
            await bot.session.close()

    asyncio.run(run())


def test_unbound_legacy_form_is_bound_on_upgrade_and_not_rebound(store, monkeypatch):
    async def run():
        await seed("spb", "ru", options=CATALOG)
        with closing(sqlite3.connect(store)) as con, con:
            con.execute("UPDATE users SET payment_option='Делегат', payment_approval_id=NULL")
        async with chat(store, monkeypatch) as (_, state):
            await state.set_state(Registration.receipt_upload)
            await state.set_data({"draft": "from-old-bot"})
        await db.init_db()
        change(store, "city")
        await db.init_db()
        async with chat(store, monkeypatch) as (world, state):
            await world.dp.feed_update(world.bot, _update("pdf", "old", 32, 801))
            assert_refused(store, world)
            assert await state.get_data() == {"draft": "from-old-bot"}

    asyncio.run(run())


def test_failed_form_snapshot_keeps_file_and_notifications_out_of_db(store, monkeypatch):
    async def run():
        async with chat(store, monkeypatch) as (world, state):
            await open_paid(world, state)

            async def fail(key):
                raise sqlite3.OperationalError("synthetic busy")

            with monkeypatch.context() as patch:
                patch.setattr(state.storage, "get_form", fail)
                await world.dp.feed_update(world.bot, _update("pdf", "pending", 32, 807))
            assert (await db.get_user(PAYER))["receipt_message_id"] is None
            assert not world.bot.texts_to(OWNER)
            assert any("Не удалось сохранить" in text for text in world.bot.texts_to(PAYER))
            assert await state.get_state() == WAITING

    asyncio.run(run())


def test_preupgrade_picker_on_existing_approval(store, monkeypatch):
    async def run():
        await seed("spb", "ru", options=CATALOG)
        with closing(sqlite3.connect(store)) as con, con:
            con.execute("UPDATE users SET payment_approval_id=NULL")
        user = await db.get_user(PAYER)
        legacy = [PAYER, user["registration_date"], user["season"], "spb", "full",
                  [(0, "Для волонтёров", 0), (1, "Делегат", 1250)]]
        context = hashlib.sha256(json.dumps(legacy, ensure_ascii=False).encode()).hexdigest()[:24]
        button = f"pay_option:1:{payment._button_proof(context, '1')}"
        async with chat(store, monkeypatch) as (world, state):
            await world.tap(PAYER, button)
            assert await state.get_state() == WAITING
            change(store, "reapproval")
            world.bot.calls.clear()
            await world.tap(PAYER, button)
            assert world.bot.alerts() == ["Откройте оплату заново."]
            assert not world.bot.texts_to(PAYER)

    asyncio.run(run())


def test_new_form_opens_while_paid_choice_is_being_saved(store, monkeypatch):
    async def run():
        async with chat(store, monkeypatch) as (world, state):
            buttons = await open_paid(world, state, third=True)
            save = payment._save_offer

            async def save_then_open_edit(*args):
                result = await save(*args)
                await state.set_state(Registration.email)
                await state.set_data({"draft": "new"})
                return result

            monkeypatch.setattr(payment, "_save_offer", save_then_open_edit)
            await world.tap(PAYER, buttons[2][0].callback_data)
            assert await state.get_state() == Registration.email.state
            assert await state.get_data() == {"draft": "new"}
            assert any("заново" in text for text in world.bot.texts_to(PAYER))

    asyncio.run(run())


def test_previous_upload_during_delivery_of_new_paid_instructions(store, monkeypatch):
    async def run():
        async with chat(store, monkeypatch) as (world, state):
            buttons = await open_paid(world, state, third=True)
            send = world.bot.send_message
            old = _update("pdf", "old", 32, 805)
            delivered = None

            async def delay_delivery(chat_id, text, **kwargs):
                nonlocal delivered
                if chat_id != PAYER or "Вариант: Гость\n" not in text:
                    return await send(chat_id, text, **kwargs)
                await world.dp.feed_update(world.bot, old)
                assert_refused(store, world)
                delivered = await send(chat_id, text, **kwargs)
                return delivered

            with monkeypatch.context() as patch:
                patch.setattr(world.bot, "send_message", delay_delivery)
                await world.tap(PAYER, buttons[2][0].callback_data)
            assert any("заново" in text for text in world.bot.texts_to(PAYER))
            assert await state.get_state() == WAITING
            assert delivered is not None
            assert "Учебные реквизиты YL" in delivered.text
            assert old.message.message_id < delivered.message_id
            monkeypatch.setattr(payment, "_last_receipt_upload", {})
            world.bot.calls.clear()
            fresh = _update("pdf", "correct", 32, world.bot._mid + 1)
            assert delivered.message_id < fresh.message.message_id
            await world.dp.feed_update(world.bot, fresh)
            assert world.bot.texts_to(PAYER) == [RECEIVED] and len(world.bot.texts_to(OWNER)) == 1

    asyncio.run(run())


def test_memory_form_keeps_identity_when_other_draft_data_is_replaced(store):
    async def run():
        bot = kit.RecordingBot()
        try:
            with kit.attached_dispatcher() as dp:
                world = kit.World(dp, bot, None, None)
                state = dp.fsm.get_context(bot=bot, chat_id=PAYER, user_id=PAYER)
                await open_paid(world, state)
                await state.set_data({"only": "later-draft"})
                change(store, "city")
                await dp.feed_update(bot, _update("pdf", "old", 32, 808))
                assert_refused(store, world)
                assert await state.get_data() == {"only": "later-draft"}
        finally:
            await bot.session.close()

    asyncio.run(run())


def test_sender_does_not_own_captured_form(store, monkeypatch):
    async def run():
        async with chat(store, monkeypatch) as (world, _):
            await seed("spb", "ru", options=CATALOG)
            other = world.dp.fsm.get_context(bot=world.bot, chat_id=PAYER + 1, user_id=PAYER + 1)
            await other.set_state(Registration.receipt_upload)
            await other.set_data({"draft": "belongs to someone else"})
            msg = _update("pdf", "old", 32, 809).message.as_(world.bot)
            await payment._finalize_receipt(msg, other, msg.document.file_id)
            assert_refused(store, world)
            assert await other.get_data() == {"draft": "belongs to someone else"}

    asyncio.run(run())


def test_orphaned_legacy_form_does_not_claim_later_registration(store, monkeypatch):
    async def run():
        async with chat(store, monkeypatch) as (_, state):
            await state.set_state(Registration.receipt_upload)
        await db.init_db()
        await seed("spb", "ru", options=CATALOG)
        async with chat(store, monkeypatch) as (world, _):
            await world.dp.feed_update(world.bot, _update("pdf", "old", 32, 810))
            assert_refused(store, world)

    asyncio.run(run())
