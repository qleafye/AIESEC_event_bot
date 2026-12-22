"""Reopen the payment menu from a receipt form left by an earlier application."""
import asyncio
import json
import sqlite3
from contextlib import closing

import pytest

from database import db
from database.fsm_storage import FormState
from domain.cities import per_city_key
from handlers import payment
from handlers.states import Registration
from keyboards.builders import get_main_menu_kb
from services.i18n import i18n
from tests.test_payment_completion_yl import BANK, MENU, OTHER_BANK, conference, writes
from tests.test_payment_file_paths_yl import session
from tests.test_payment_reentry_yl import old_caption, reply_keys
from tests.test_upload_guard_yl import OWNER, PAYER, RECEIVED, _update, store


async def old_form(path, monkeypatch):
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("UPDATE users SET event_city='tyumen', approved_at='2026-12-22 07:00:00'")
    async with session(path, monkeypatch) as (world, state):
        caption = await old_caption(world, "ru")
        await state.set_data({"draft": "retain"})
        await world.send(PAYER, caption)
        assert OTHER_BANK in world.bot.texts_to(PAYER)[-1]
        return await payment.payment_form(state)


def reapprove(path, *, move=True):
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("UPDATE users SET status='pending' WHERE telegram_id=?", (PAYER,))
        con.execute("UPDATE users SET status='approved', event_city=? WHERE telegram_id=?",
                    ("spb" if move else "tyumen", PAYER))


@pytest.mark.parametrize("picker", [False, True])
def test_renew_after_restart_and_reject_delayed_file(conference, monkeypatch, picker):
    async def run():
        old = await old_form(conference, monkeypatch)
        previous = await db.get_user(PAYER)
        reapprove(conference)
        renewed = await db.get_user(PAYER)
        assert renewed["approved_at"] == previous["approved_at"]
        assert renewed["payment_approval_id"] != previous["payment_approval_id"]
        if picker:
            await db.set_setting(per_city_key("payment_options", "spb"), "Билет|2500\nГость|1700")
        async with session(conference, monkeypatch) as (world, state):
            assert await payment.payment_form(state) == old
            await world.send(PAYER, MENU)
            [screen] = world.bot.texts_to(PAYER)
            assert BANK in screen and OTHER_BANK not in screen
            if picker:
                assert await payment.payment_form(state) == old
                choose = world.bot.last_markup(PAYER).inline_keyboard[1][0].callback_data
                await world.tap(PAYER, choose)
                assert "1700" in world.bot.texts_to(PAYER)[-1]
                await world.tap(PAYER, choose)
            assert (await payment.payment_form(state)).binding != old.binding
            assert (await db.get_user(PAYER))["payment_option"] == ("Гость" if picker else "Участие")
        async with session(conference, monkeypatch) as (world, state):
            bound = await payment.payment_form(state)
            await world.dp.feed_update(world.bot, _update("pdf", "delayed-old", 128, 999))
            assert await payment.payment_form(state) == bound
            assert "receipt" not in writes(conference) and not world.bot.texts_to(OWNER)
            assert RECEIVED not in world.bot.texts_to(PAYER)
            monkeypatch.setattr(payment, "_last_receipt_upload", {})
            await world.dp.feed_update(world.bot, _update("photo", "current", 128, 10020))
            assert world.bot.texts_to(PAYER)[-1] == RECEIVED and len(world.bot.texts_to(OWNER)) == 1
            assert writes(conference)["receipt"] == 1
            assert (await db.get_user(PAYER))["receipt_file_id"] == "current"
            assert await state.get_state() is None and await state.get_data() == {"draft": "retain"}

    asyncio.run(run())


def test_stale_file_in_flight_at_screen_delivery(conference, monkeypatch):
    async def run():
        old = await old_form(conference, monkeypatch)
        reapprove(conference)
        async with session(conference, monkeypatch) as (world, state):
            send = world.bot.send_message
            checked = []

            async def while_sending(uid, text, **kwargs):
                if BANK in text:
                    assert await payment.payment_form(state) == old
                    await world.dp.feed_update(world.bot, _update("pdf", "before-delivery", 100, 1002))
                    assert await payment.payment_form(state) == old
                    assert "receipt" not in writes(conference) and not world.bot.texts_to(OWNER)
                    checked.append(True)
                return await send(uid, text, **kwargs)

            monkeypatch.setattr(world.bot, "send_message", while_sending)
            await world.send(PAYER, MENU)
            assert checked == [True] and RECEIVED not in world.bot.texts_to(PAYER)
            assert (await payment.payment_form(state)).binding != old.binding
            assert await state.get_data() == {"draft": "retain"}
            assert (await db.get_user(PAYER))["payment_status"] == "not_paid"

    asyncio.run(run())


@pytest.mark.parametrize("reason", ["price", "selected-tariff", "off", "pending", "delegation"])
def test_menu_does_not_grant_an_upload(conference, monkeypatch, reason):
    async def run():
        old = await old_form(conference, monkeypatch)
        if reason in ("off", "pending", "delegation"):
            reapprove(conference)
        if reason == "price":
            await db.set_setting("payment_options", "Участие|7777|full")
        elif reason == "off":
            await db.set_setting(per_city_key("payment_enabled", "spb"), "off")
        else:
            with closing(sqlite3.connect(conference)) as con, con:
                change = {"selected-tariff": "payment_option='Другой'", "pending": "status='pending'",
                          "delegation": "delegation_answer_id='team'"}[reason]
                con.execute(f"UPDATE users SET {change} WHERE telegram_id=?", (PAYER,))
        before = await db.get_user(PAYER)
        async with session(conference, monkeypatch) as (world, state):
            await world.send(PAYER, MENU)
            [notice] = world.bot.texts_to(PAYER)
            if reason == "off":
                assert "отключена" in notice
            elif reason == "delegation":
                assert "недоступна" in notice
            elif reason in ("selected-tariff", "price"):
                assert "Отправь чек" in notice
            assert BANK not in notice and OTHER_BANK not in notice
            assert "receipt" not in writes(conference) and not world.bot.texts_to(OWNER)
            assert await payment.payment_form(state) == old and await db.get_user(PAYER) == before

    asyncio.run(run())


def test_translated_button_and_delivery_failure(conference, monkeypatch):
    async def run():
        old = await old_form(conference, monkeypatch)
        reapprove(conference, move=False)
        label = "Оплатить участие в декабрьской конференции"
        translated = "Pay the December conference participation fee"
        await db.set_setting("delegate_lang_enabled", "on")
        await db.set_user_lang(PAYER, "en")
        await db.set_setting(per_city_key("menu_payment_label", "tyumen"), label)
        await db.upsert_translation("en", i18n.src_hash(label), label, translated, manual=1)
        async with session(conference, monkeypatch) as (world, state):
            keys = await get_main_menu_kb(PAYER)
            assert translated in {button.text for row in keys.keyboard for button in row}
            await world.send(PAYER, "💳 Wrong payment label")
            assert await payment.payment_form(state) == old
            send = world.bot.send_message

            async def fail_details(uid, text, **kwargs):
                if OTHER_BANK in text:
                    assert await payment.payment_form(state) == old
                    raise OSError("synthetic delivery error")
                return await send(uid, text, **kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(world.bot, "send_message", fail_details)
                await world.send(PAYER, translated)
            assert world.bot.texts_to(PAYER)[-1] != world.bot.texts_to(PAYER)[0]
            assert await payment.payment_form(state) == old
            await world.send(PAYER, translated)
            assert OTHER_BANK in world.bot.texts_to(PAYER)[-1]
            assert await state.get_data() == {"draft": "retain"}
            assert (await payment.payment_form(state)).binding != old.binding and "receipt" not in writes(conference)

    asyncio.run(run())


def test_commands_and_invalid_inputs(conference, monkeypatch):
    async def run():
        from aiogram.types import Document

        old = await old_form(conference, monkeypatch)
        reapprove(conference)
        async with session(conference, monkeypatch) as (world, state):
            await world.send(PAYER, "Текст, а не файл")
            assert "Отправь чек" in world.bot.texts_to(PAYER)[-1]
            await world.send(PAYER, document=Document(file_id="bad", file_unique_id="bad",
                                                      mime_type="text/plain"))
            assert "PDF" in world.bot.texts_to(PAYER)[-1]
            await world.send(PAYER, "/cancel")
            assert world.bot.last_markup(PAYER).inline_keyboard[0][0].callback_data.startswith("reg_cancel_")
            await world.tap(PAYER, "reg_cancel_no")
            assert await payment.payment_form(state) == old
            await world.send(PAYER, "/start")
            assert MENU in reply_keys(world)
            assert "receipt" not in writes(conference) and not world.bot.texts_to(OWNER)

    asyncio.run(run())


@pytest.mark.parametrize("binding_kind", ["foreign", "legacy", "pending"])
def test_menu_requires_own_delivered_binding(conference, monkeypatch, binding_kind):
    async def run():
        old = await old_form(conference, monkeypatch)
        reapprove(conference)
        async with session(conference, monkeypatch) as (world, state):
            token, identity = json.loads(old.binding)
            identity[0] = PAYER + 1
            binding = {"foreign": json.dumps([token, identity]), "legacy": None,
                       "pending": "pending:" + old.binding}[binding_kind]
            assert await payment.change_payment_form(state, old, FormState(old.state, binding))
            before = await payment.payment_form(state)
            user = await db.get_user(PAYER)
            await world.send(PAYER, MENU)
            [notice] = world.bot.texts_to(PAYER)
            assert "Отправь чек" in notice and await payment.payment_form(state) == before
            assert await db.get_user(PAYER) == user and not world.bot.texts_to(OWNER)

    asyncio.run(run())


@pytest.mark.parametrize("picker", [False, True])
def test_new_draft_wins_while_menu_is_opening(conference, monkeypatch, picker):
    async def run():
        from handlers import payment_reentry

        await old_form(conference, monkeypatch)
        reapprove(conference)
        if picker:
            await db.set_setting("payment_options", "Один|100\nДва|200")
        async with session(conference, monkeypatch) as (world, state):
            before = await db.get_user(PAYER)
            check = payment_reentry.payment_menu_response

            async def new_form(user):
                response = await check(user)
                await state.set_state(Registration.email)
                await state.set_data({"email": "new-draft"})
                return response

            monkeypatch.setattr(payment_reentry, "payment_menu_response", new_form)
            await world.send(PAYER, MENU)
            assert world.bot.texts_to(PAYER) == [payment.REOPEN]
            assert await state.get_state() == Registration.email.state
            assert await state.get_data() == {"email": "new-draft"}
            assert await db.get_user(PAYER) == before and "receipt" not in writes(conference)

    asyncio.run(run())


@pytest.mark.parametrize("picker", [False, True])
def test_draft_before_tariff_write_keeps_previous_selection(conference, monkeypatch, picker):
    async def run():
        await old_form(conference, monkeypatch)
        reapprove(conference)
        options = "Новый билет|1900" + ("\nГость|900" if picker else "")
        await db.set_setting(per_city_key("payment_options", "spb"), options)
        async with session(conference, monkeypatch) as (world, state):
            user = await db.get_user(PAYER)
            save = payment._save_offer

            async def begin_draft(*args):
                await state.set_state(Registration.email)
                await state.set_data({"draft": "new-application"})
                return await save(*args)

            monkeypatch.setattr(payment, "_save_offer", begin_draft)
            await world.send(PAYER, MENU)
            if picker:
                choice = world.bot.last_markup(PAYER).inline_keyboard[0][0].callback_data
                await world.tap(PAYER, choice)
                assert world.bot.alerts() == [payment.REOPEN]
            else:
                assert world.bot.texts_to(PAYER) == [payment.REOPEN]
            assert await db.get_user(PAYER) == user
            assert await state.get_state() == Registration.email.state
            assert await state.get_data() == {"draft": "new-application"}

    asyncio.run(run())


@pytest.mark.parametrize("picker", [False, True])
@pytest.mark.parametrize("old_file_refused", [False, True])
def test_delayed_upload_after_start_clears_old_form(conference, monkeypatch, picker, old_file_refused):
    async def run():
        old = await old_form(conference, monkeypatch)
        reapprove(conference)
        if picker:
            await db.set_setting(per_city_key("payment_options", "spb"), "Билет|2500\nГость|1700")
        async with session(conference, monkeypatch) as (world, state):
            assert await payment.payment_form(state) == old
            if old_file_refused:
                await world.dp.feed_update(world.bot, _update("pdf", "old-attempt", 128, 10490))
                assert "заново" in world.bot.texts_to(PAYER)[-1]
                assert (await db.get_user(PAYER))["receipt_file_id"] is None
                monkeypatch.setattr(payment, "_last_receipt_upload", {})
            await world.send(PAYER, "/start")
            assert await state.get_state() is None and MENU in reply_keys(world)
            for screen_id in (10502, 10602):
                world.bot._mid = screen_id - (2 if picker else 1)
                await world.send(PAYER, MENU)
                if picker:
                    choice = world.bot.last_markup(PAYER).inline_keyboard[1][0].callback_data
                    await world.tap(PAYER, choice)
                assert BANK in world.bot.texts_to(PAYER)[-1] and world.bot._mid == screen_id
                bound = await payment.payment_form(state)
                await world.dp.feed_update(world.bot, _update("pdf", "delayed", 128, screen_id - 3))
                assert (await db.get_user(PAYER))["receipt_file_id"] is None
                assert await payment.payment_form(state) == bound and not world.bot.texts_to(OWNER)
                assert RECEIVED not in world.bot.texts_to(PAYER)
                monkeypatch.setattr(payment, "_last_receipt_upload", {})
                if screen_id == 10502:
                    await world.send(PAYER, "/start")
                    assert await state.get_state() is None
            await world.dp.feed_update(world.bot, _update("pdf", "approved-new-city", 128, 10605))
            assert (await db.get_user(PAYER))["receipt_file_id"] == "approved-new-city"
            assert world.bot.texts_to(PAYER)[-1] == RECEIVED and len(world.bot.texts_to(OWNER)) == 1

    asyncio.run(run())


def test_file_before_tariff_change_cannot_use_new_tariff(conference, monkeypatch):
    async def run():
        await db.set_setting(per_city_key("payment_options", "spb"), "Билет|2500\nГость|1700")
        async with session(conference, monkeypatch) as (world, state):
            await world.send(PAYER, MENU)
            first, second, _ = world.bot.last_markup(PAYER).inline_keyboard
            world.bot._mid = 10489
            await world.tap(PAYER, first[0].callback_data)
            assert "2500" in world.bot.texts_to(PAYER)[-1] and world.bot._mid == 10490
            world.bot._mid = 10501
            await world.tap(PAYER, second[0].callback_data)
            assert "1700" in world.bot.texts_to(PAYER)[-1] and world.bot._mid == 10502
            bound = await payment.payment_form(state)
            await world.dp.feed_update(world.bot, _update("photo", "old-tariff", 128, 10499))
            assert (await db.get_user(PAYER))["receipt_file_id"] is None
            assert await payment.payment_form(state) == bound and not world.bot.texts_to(OWNER)
            monkeypatch.setattr(payment, "_last_receipt_upload", {})
            await world.dp.feed_update(world.bot, _update("pdf", "new-tariff", 128, 10505))
            assert (await db.get_user(PAYER))["receipt_file_id"] == "new-tariff"

    asyncio.run(run())


def test_upgrade_preserves_old_screen_provenance_after_start(conference, monkeypatch):
    async def run():
        with closing(sqlite3.connect(conference)) as con, con:
            con.execute("UPDATE users SET event_city='tyumen', payment_option='Участие'")
        async with session(conference, monkeypatch) as (_, state):
            user = await db.get_user(PAYER)
            _, legacy = payment.new_receipt_forms(user)
            assert await payment.change_payment_form(state, await payment.payment_form(state), legacy)
        reapprove(conference)
        await db.init_db()
        await db.init_db()
        async with session(conference, monkeypatch) as (world, state):
            await world.send(PAYER, "/start")
            assert await state.get_state() is None
            world.bot._mid = 10501
            await world.send(PAYER, MENU)
            assert BANK in world.bot.texts_to(PAYER)[-1] and world.bot._mid == 10502
        async with session(conference, monkeypatch) as (restarted, state):
            await restarted.dp.feed_update(restarted.bot, _update("pdf", "delayed-after-upgrade", 128, 10499))
            assert (await db.get_user(PAYER))["receipt_file_id"] is None
            assert not restarted.bot.texts_to(OWNER) and await state.get_state() == Registration.receipt_upload.state
            monkeypatch.setattr(payment, "_last_receipt_upload", {})
            await restarted.dp.feed_update(restarted.bot, _update("pdf", "new-after-upgrade", 128, 10505))
            assert (await db.get_user(PAYER))["receipt_file_id"] == "new-after-upgrade"

    asyncio.run(run())


def test_delayed_second_file_after_manager_rejection_and_move(conference, monkeypatch):
    async def run():
        await old_form(conference, monkeypatch)
        async with session(conference, monkeypatch) as (world, state):
            await world.dp.feed_update(world.bot, _update("pdf", "old-city-first", 128, 10480))
            assert await state.get_state() is None
            await world.tap(OWNER, "admin_receipts")
            buttons = world.bot.last_markup(OWNER).inline_keyboard
            reject = next(b.callback_data for row in buttons for b in row if b.callback_data.startswith("rcpt_reject:"))
            await world.tap(OWNER, reject)
            await world.send(OWNER, "-")
            assert (await db.get_user(PAYER))["payment_status"] == "not_paid"
        reapprove(conference)
        async with session(conference, monkeypatch) as (world, state):
            await world.send(PAYER, "/start")
            world.bot._mid = 10501
            await world.send(PAYER, MENU)
            assert BANK in world.bot.texts_to(PAYER)[-1] and world.bot._mid == 10502
            before = await db.get_user(PAYER)
            monkeypatch.setattr(payment, "_last_receipt_upload", {})
            await world.dp.feed_update(world.bot, _update("pdf", "old-city-second", 128, 10499))
            assert await db.get_user(PAYER) == before and not world.bot.texts_to(OWNER)
            assert RECEIVED not in world.bot.texts_to(PAYER) and await state.get_state() == Registration.receipt_upload.state
            monkeypatch.setattr(payment, "_last_receipt_upload", {})
            await world.dp.feed_update(world.bot, _update("pdf", "new-city-first", 128, 10505))
            assert (await db.get_user(PAYER))["receipt_file_id"] == "new-city-first"

    asyncio.run(run())


def test_upgrade_with_already_cleared_legacy_form(tmp_path, monkeypatch):
    from config import config

    path = str(tmp_path / "pre-screen-history.db")
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(config, "ADMIN_IDS", [OWNER])
    monkeypatch.setattr(payment, "_last_receipt_upload", {})
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("CREATE TABLE users(telegram_id INTEGER PRIMARY KEY, full_name TEXT, status TEXT)")
        con.execute("INSERT INTO users VALUES (?, 'Участник', 'approved')", (PAYER,))

    async def run():
        await db.init_db()
        for key, value in (("payment_enabled", "on"), ("payment_options", "Билет|1900"),
                           ("payment_requisites", BANK)):
            await db.set_setting(key, value)
        async with session(path, monkeypatch) as (world, state):
            assert await state.get_state() is None
            world.bot._mid = 10501
            await world.send(PAYER, MENU)
            assert BANK in world.bot.texts_to(PAYER)[-1] and world.bot._mid == 10502
            await world.dp.feed_update(world.bot, _update("pdf", "delayed-after-migration", 128, 10499))
            assert (await db.get_user(PAYER))["receipt_file_id"] is None
            assert not world.bot.texts_to(OWNER) and await state.get_state() == Registration.receipt_upload.state
            monkeypatch.setattr(payment, "_last_receipt_upload", {})
            await world.dp.feed_update(world.bot, _update("pdf", "fresh-after-migration", 128, 10505))
            assert (await db.get_user(PAYER))["receipt_file_id"] == "fresh-after-migration"

    asyncio.run(run())


@pytest.mark.parametrize("key,new_value", [
    ("payment_options", "Участие|2350|full"),
    ("payment_requisites", "Новые реквизиты YL"),
])
def test_changed_terms_take_effect_on_next_delivered_screen(conference, monkeypatch, key, new_value):
    async def run():
        async with session(conference, monkeypatch) as (world, state):
            await world.send(PAYER, MENU)
            original = await payment.payment_form(state)
            await db.set_setting(per_city_key(key, "spb"), new_value)
            await world.send(PAYER, MENU)
            assert "Отправь чек" in world.bot.texts_to(PAYER)[-1]
            assert await payment.payment_form(state) == original
            await world.send(PAYER, "/start")
            world.bot._mid = 10501
            await world.send(PAYER, MENU)
            changed = "2350" if key == "payment_options" else new_value
            assert changed in world.bot.texts_to(PAYER)[-1] and world.bot._mid == 10502
            await world.dp.feed_update(world.bot, _update("pdf", "before-new-details", 128, 10499))
            assert (await db.get_user(PAYER))["receipt_file_id"] is None and not world.bot.texts_to(OWNER)
            monkeypatch.setattr(payment, "_last_receipt_upload", {})
            await world.dp.feed_update(world.bot, _update("pdf", "after-new-details", 128, 10505))
            assert (await db.get_user(PAYER))["receipt_file_id"] == "after-new-details"

    asyncio.run(run())


def test_city_disabled_while_reserving_receipt_screen(conference, monkeypatch):
    async def run():
        old = await old_form(conference, monkeypatch)
        reapprove(conference)
        async with session(conference, monkeypatch) as (world, state):
            reserve = payment.receipt_order_required

            async def close_city(*args):
                result = await reserve(*args)
                await db.set_setting(per_city_key("payment_enabled", "spb"), "off")
                return result

            monkeypatch.setattr(payment, "receipt_order_required", close_city)
            await world.send(PAYER, MENU)
            assert world.bot.texts_to(PAYER) == [payment.REOPEN]
            assert await payment.payment_form(state) == old and not world.bot.texts_to(OWNER)

    asyncio.run(run())
