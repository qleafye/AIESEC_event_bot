"""Receipt hooks remain injectable through the payment router."""
import asyncio

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from database import db
from handlers import payment
from handlers.states import Registration
from tests.test_payment_file_paths_yl import session
from tests.test_upload_guard_yl import OWNER, PAYER, _seed, _update, store


def test_receipt_hooks_observe_commit_then_form_cleanup(store, monkeypatch):
    _seed()
    file_id = "seam-test-receipt"
    confirmation = "Чек принят, ждём проверку"
    menu = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="Меню после чека")]])

    async def run():
        async with session(store, monkeypatch) as (world, state):
            await state.set_state(Registration.receipt_upload)
            await state.set_data({"draft": "upload"})
            calls = []
            original_notify = payment._notify_receipt
            original_setting = payment.get_setting_typed_for_city

            async def notify(bot, user, telegram_id):
                stored = await db.get_user(telegram_id)
                calls.append(("notify", telegram_id, user["event_city"], stored["receipt_file_id"],
                              await state.get_state(), await state.get_data()))
                await original_notify(bot, user, telegram_id)

            async def setting(key, city):
                if key != "payment_receipt_received_text":
                    return await original_setting(key, city)
                calls.append(("setting", city, await state.get_state(), await state.get_data()))
                return confirmation

            async def main_menu(telegram_id):
                calls.append(("menu", telegram_id, await state.get_state(), await state.get_data()))
                return menu

            monkeypatch.setattr(payment, "_notify_receipt", notify)
            monkeypatch.setattr(payment, "get_setting_typed_for_city", setting)
            monkeypatch.setattr(payment, "get_main_menu_kb", main_menu)

            await world.dp.feed_update(world.bot, _update("pdf", file_id, 200, 307))

            assert calls == [
                ("notify", PAYER, "spb", file_id, Registration.receipt_upload.state, {"draft": "upload"}),
                ("setting", "spb", None, {}),
                ("menu", PAYER, None, {}),
            ]
            assert world.bot.texts_to(PAYER) == [confirmation]
            assert world.bot.last_markup(PAYER) == menu
            assert len(world.bot.texts_to(OWNER)) == 1
            stored = await db.get_user(PAYER)
            assert stored["payment_status"] == "receipt_sent"
            assert stored["receipt_message_id"] == 307

    asyncio.run(run())
