import asyncio

import pytest
from aiogram.fsm.storage.memory import MemoryStorage

from database import db
from database.fsm_storage import SqliteStorage
from handlers import payment
from handlers.states import Registration
from tests._forum_day_world import RecordingBot, World, attached_dispatcher
from tests.test_payment_completion_yl import BANK, MENU, OTHER_BANK, REOPEN, conference, documents
from tests.test_payment_file_paths_yl import session
from tests.test_upload_guard_yl import PAYER, RECEIVED, _update, store


def test_missing_storage_refuses_paid_upload_until_menu_reopens(conference):
    async def run():
        async with RecordingBot() as bot:
            with attached_dispatcher() as dp:
                world = World(dp, bot, None, None)
                state = dp.fsm.get_context(bot=bot, chat_id=PAYER, user_id=PAYER)
                before = await db.get_user(PAYER)
                payment.init_payment_module(None)
                error = await payment.start_payment_step(bot, PAYER)
                assert isinstance(error, Exception)
                assert bot.texts_to(PAYER) == ["Сейчас бот не может принять чек. Открой оплату в меню позже."]
                assert not documents(bot)
                keyboard = bot.last_markup(PAYER).keyboard
                assert MENU in [button.text for row in keyboard for button in row]
                bot.calls.clear()
                await world.send(PAYER, MENU)
                await world.send(PAYER, MENU)
                assert bot.texts_to(PAYER) == [REOPEN, REOPEN]
                await dp.feed_update(bot, _update("pdf", "without-binding", 100, 1101))
                assert await db.get_user(PAYER) == before
                assert await state.get_state() is None

                payment.init_payment_module(dp.storage)
                await world.send(PAYER, MENU)
                text = bot.texts_to(PAYER)[-1]
                assert BANK in text and "1250" in text and OTHER_BANK not in text
                await dp.feed_update(bot, _update("pdf", "after-reopen", 100, 1102))
                assert bot.texts_to(PAYER)[-1] == RECEIVED
                assert (await db.get_user(PAYER))["receipt_file_id"] == "after-reopen"

    asyncio.run(run())


def test_free_party_tariff_without_storage_delivers_party_welcome(conference):
    async def run():
        await db.update_user_answers(PAYER, {"participant_type": "party_overnight"}, allowed_columns=["participant_type"])
        await db.set_setting("payment_options", "Без ночёвки|1000|party_noovernight\nС ночёвкой|0|party_overnight")
        await db.set_setting("approve_text__party", "До встречи на вечеринке!")
        async with RecordingBot() as bot:
            payment.init_payment_module(None)
            assert await payment.start_payment_step(bot, PAYER) is None
            assert "До встречи на вечеринке!" in bot.texts_to(PAYER)
            assert not any(BANK in text for text in bot.texts_to(PAYER))
            assert (await db.get_user(PAYER))["payment_due"] is None

    asyncio.run(run())


def test_missing_storage_retry_notice_delivery_failure(conference, monkeypatch):
    async def run():
        async with session(conference, monkeypatch) as (world, state):
            payment.init_payment_module(None)
            world.bot.fail_to = PAYER
            before = await db.get_user(PAYER)
            error = await payment.start_payment_step(world.bot, PAYER)
            assert isinstance(error, RuntimeError) and str(error) == "simulated delivery failure"
            assert len(world.bot.failed) == 1 and not world.bot.texts_to(PAYER)
            assert await state.get_state() is None and await db.get_user(PAYER) == before

    asyncio.run(run())


@pytest.mark.parametrize("storage_type", [SqliteStorage, MemoryStorage])
def test_initial_offer_preserves_other_form_and_stale_cleanup(conference, monkeypatch, storage_type):
    monkeypatch.setattr("tests._forum_day_world.MemoryStorage", storage_type)

    async def run():
        title = "Вечеринка с ночёвкой в гостинице после вечерней программы"
        await db.update_user_answers(PAYER, {"participant_type": "party_overnight"}, allowed_columns=["participant_type"])
        await db.set_setting("payment_options", f"Без ночёвки|1000|party_noovernight\n{title}|1500|party_overnight")
        async with RecordingBot() as bot:
            with attached_dispatcher() as dp:
                state = dp.fsm.get_context(bot=bot, chat_id=PAYER, user_id=PAYER)
                try:
                    await state.set_state(Registration.email)
                    await state.set_data({"draft": "keep"})
                    await payment.start_payment_step(bot, PAYER)
                    assert bot.texts_to(PAYER) == [REOPEN]
                    assert await state.get_state() == Registration.email.state
                    assert (await db.get_user(PAYER))["payment_option"] is None
                    await state.set_state(None)
                    world = World(dp, bot, None, None)
                    await world.send(PAYER, MENU)
                    text = bot.texts_to(PAYER)[-1]
                    assert title in text and "1500" in text and BANK in text and OTHER_BANK not in text
                    original = await payment.payment_form(state)
                    _, clear_original = await payment._receipt_cleanup(state)
                    later = bot.last_markup(PAYER).inline_keyboard[-1][0].callback_data
                    await world.tap(PAYER, later)
                    assert await state.get_state() is None
                    await world.send(PAYER, MENU)
                    current = await payment.payment_form(state)
                    assert current.state == original.state == Registration.receipt_upload.state
                    assert current.binding and original.binding and current.binding != original.binding
                    await clear_original()
                    assert await payment.payment_form(state) == current
                    assert await state.get_data() == {"draft": "keep"}
                finally:
                    await dp.storage.close()

    asyncio.run(run())
