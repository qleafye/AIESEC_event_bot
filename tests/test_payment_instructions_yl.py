"""Telegram submissions, receipt uploads and the staff menu in two cities."""
import asyncio
import sqlite3

import pytest
from aiogram.methods import SendMessage
from aiogram.types import Document, ReplyKeyboardRemove

from config import config
from database import db
from domain import cities
from handlers import payment
from handlers.applications import admin_moderation
from handlers.states import Registration
from services.i18n import i18n_form_manual
from tests._dbtpl import fast_init_db
from tests._forum_day_world import RecordingBot, World, attached_dispatcher

OWNER, MANAGER, OTHER_MANAGER, DELEGATE = 703001, 703002, 703003, 703004
NAME = "Тестовый Делегат"
GLOBAL_SUBMITTED = "<b>Спасибо за заявку!</b>"
LOCAL_SUBMITTED = "<b>Петербург: получили твою анкету.</b>"
GLOBAL_RECEIPT = "<b>Спасибо за чек!</b>"
LOCAL_RECEIPT = "<b>Петербург: чек у нас.</b>"
DEFAULT_RECEIPT = "✅ Чек получен! Менеджер проверит его в ближайшее время."


def _buttons(bot, uid):
    return [button for row in bot.last_markup(uid).inline_keyboard for button in row]


def _menu_has(bot, uid, text):
    return any(button.text == text for row in bot.last_markup(uid).keyboard for button in row)


@pytest.mark.parametrize("approval,custom,panel,english", [
    ("auto", None, "desk", True),
    ("auto", "local", "sections", False),
    ("manual", None, "compact", False),
    ("manual", "global", "desk", False),
])
def test_submission_and_receipt_handoff(tmp_path, monkeypatch, approval, custom, panel, english):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "payment-instructions.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [OWNER])
    monkeypatch.setattr(config, "GOOGLE_SHEET_ID", "")
    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "https://example.test" if panel == "compact" else "")
    monkeypatch.setattr(payment, "_last_receipt_upload", {})
    monkeypatch.setattr(payment, "_storage", None)
    tasks = []
    monkeypatch.setattr(admin_moderation, "_spawn", lambda coro: tasks.append(asyncio.create_task(coro)))
    fast_init_db()
    previous_cities = cities.all_cities()
    cities.set_cities_for_test(cities.parse_cities("spb|Петербург;tyumen|Тюмень"))

    async def run():
        for key, value in {
            "event_city_enabled": "on", "event_type": "conference", "registration_mode": "full",
            "full_approval": approval, "payment_enabled": "off",
            "quiet_hours_enabled": "off", "staff_workspace": "on" if panel == "desk" else "off",
            "role_caps_reg_manager": "moderate_reg;settings;moderate_receipts;checkin;stats",
            "menu_info_label": "О событии",
            cities.per_city_key("menu_info_label", "spb"): "О конференции в Петербурге",
            cities.per_city_key("payment_enabled", "spb"): "on",
            cities.per_city_key("payment_options", "spb"): "Билет|100|full",
            cities.per_city_key("payment_requisites", "spb"): "Банк, счёт 1234",
        }.items():
            await db.set_setting(key, value)
        await db.add_staff(MANAGER, "reg_manager", OWNER, city="spb")
        await db.add_staff(OTHER_MANAGER, "reg_manager", OWNER, city="tyumen")
        if custom:
            await db.set_setting("reg_complete_text", GLOBAL_SUBMITTED)
            await db.set_setting("payment_receipt_received_text", GLOBAL_RECEIPT)
        if custom == "local":
            await db.set_setting(cities.per_city_key("reg_complete_text", "spb"), LOCAL_SUBMITTED)
            await db.set_setting(cities.per_city_key("payment_receipt_received_text", "spb"), LOCAL_RECEIPT)
        if english:
            await db.set_setting("delegate_lang_enabled", "on")
            await db.set_user_lang(DELEGATE, "en")
            await i18n_form_manual.seed()

        bot = RecordingBot()
        try:
            with attached_dispatcher() as dp:
                world = World(dp, bot, None, None)
                state = dp.fsm.get_context(bot=bot, chat_id=DELEGATE, user_id=DELEGATE)
                await state.set_state(Registration.confirm)
                await state.set_data({"full_name": NAME, "participant_type": "full", "event_city": "spb"})
                confirmation = "Looks good" if english else "Всё верно"
                payment_button = "💳 Payment" if english else "💳 Оплата"
                await world.send(DELEGATE, confirmation)
                texts = bot.texts_to(DELEGATE)
                user = await db.get_user(DELEGATE)
                assert user["event_city"] == "spb"
                assert await state.get_data() == {}

                if approval == "manual":
                    assert user["status"] == "pending"
                    assert await state.get_state() is None
                    assert not _menu_has(bot, DELEGATE, payment_button)
                    assert any("рассмотрим её" in text or "Заявка на проверке:" in text for text in texts)
                    if custom == "global":
                        assert any(text.startswith(GLOBAL_SUBMITTED) for text in texts)
                    await world.tap(MANAGER, f"appr_approve:{DELEGATE}")
                    await asyncio.gather(*tasks)
                else:
                    assert user["status"] == "approved"
                    expected = LOCAL_SUBMITTED if custom else "✅ Your application has been approved!"
                    assert texts.count(expected) == 1
                    assert not any("рассмотрим её" in text or "review it within" in text for text in texts)
                    assert _menu_has(bot, DELEGATE, payment_button)

                instruction = "Upload your payment receipt" if english else "Загрузи чек оплаты"
                assert await state.get_state() == Registration.receipt_upload.state
                assert (await db.get_user(DELEGATE))["status"] == "approved"
                await world.send(DELEGATE, confirmation)
                assert sum(instruction in text for text in bot.texts_to(DELEGATE)) == 1
                assert await state.get_state() == Registration.receipt_upload.state

                await world.send(DELEGATE, document=Document(
                    file_id="receipt-pdf", file_unique_id="receipt-pdf", mime_type="application/pdf",
                    file_name="test.pdf", file_size=100,
                ))
                assert (await db.get_user(DELEGATE))["payment_status"] == "receipt_sent"
                assert await state.get_state() is None and await state.get_data() == {}
                expected_receipt = {"local": LOCAL_RECEIPT, "global": GLOBAL_RECEIPT}.get(custom, DEFAULT_RECEIPT)
                if english:
                    expected_receipt = "✅ Receipt received! A manager will check it shortly."
                assert bot.texts_to(DELEGATE)[-1] == expected_receipt
                assert not _menu_has(bot, DELEGATE, payment_button)
                assert _menu_has(bot, DELEGATE, "О конференции в Петербурге")
                assert not _menu_has(bot, DELEGATE, "О событии")

                [notice] = [text for text in bot.texts_to(MANAGER) if "Новый чек оплаты" in text]
                assert NAME in notice and "/admin" in notice
                assert notice.splitlines()[1].startswith("/admin → «Оплата» → «Чеки»")
                assert not any("Новый чек оплаты" in text for text in bot.texts_to(OTHER_MANAGER))

                await world.send(MANAGER, "/admin")
                if panel == "sections":
                    [section] = [button for button in _buttons(bot, MANAGER) if button.callback_data == "admin_sec:pay"]
                    assert "Оплата" in section.text and "«Оплата»" in notice
                    await world.tap(MANAGER, section.callback_data)
                [queue] = [button for button in _buttons(bot, MANAGER) if button.callback_data == "admin_receipts"]
                label = "Проверить чеки" if panel == "desk" else "Чеки"
                assert label in queue.text and f"«{label}»" in notice
                await world.tap(MANAGER, queue.callback_data)
                assert "Чек 1/1" in bot.texts_to(MANAGER)[-1]
                assert NAME in bot.texts_to(MANAGER)[-1]

                await world.tap(OTHER_MANAGER, queue.callback_data)
                assert "Чеков на проверке нет" in bot.texts_to(OTHER_MANAGER)[-1]
        finally:
            await bot.session.close()

    try:
        asyncio.run(run())
    finally:
        cities.set_cities_for_test(previous_cities)


@pytest.mark.parametrize("fault", ["confirmation", "menu", "translation", "transport"])
def test_receipt_confirmation_after_commit(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "receipt-commit.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [OWNER])
    monkeypatch.setattr(payment, "_last_receipt_upload", {})
    monkeypatch.setattr(payment, "_storage", None)
    fast_init_db()

    class ReceiptBot(RecordingBot):
        async def __call__(self, method, request_timeout=None):
            result = await super().__call__(method, request_timeout)
            if fault == "transport" and isinstance(method, SendMessage) and method.chat_id == DELEGATE:
                raise TimeoutError("synthetic loss of send result")
            return result

    async def run():
        await db.add_user({"telegram_id": DELEGATE, "full_name": NAME, "registration_date": "2026-12-22"})
        await db.set_setting("payment_receipt_received_text", GLOBAL_RECEIPT)
        if fault == "translation":
            await db.set_setting("delegate_lang_enabled", "on")
            await db.set_user_lang(DELEGATE, "en")

        bot = ReceiptBot()
        try:
            with attached_dispatcher() as dp:
                state = dp.fsm.get_context(bot=bot, chat_id=DELEGATE, user_id=DELEGATE)
                await state.set_state(Registration.receipt_upload)
                await state.set_data({"previous": True})
                read_faults = []

                async def fail_read(*args):
                    read_faults.append(args)
                    # A different update can start another dialog while a read is pending.
                    await state.set_state(Registration.email)
                    await state.set_data({"new": True})
                    raise sqlite3.OperationalError("synthetic read failure")

                if fault == "confirmation":
                    original = payment.get_setting_typed_for_city

                    async def fail_confirmation(key, city):
                        if key == "payment_receipt_received_text":
                            return await fail_read(key, city)
                        return await original(key, city)

                    monkeypatch.setattr(payment, "get_setting_typed_for_city", fail_confirmation)
                elif fault == "menu":
                    monkeypatch.setattr(payment, "get_main_menu_kb", fail_read)
                elif fault == "translation":
                    monkeypatch.setattr(db, "fetch_translations", fail_read)

                await World(dp, bot, None, None).send(DELEGATE, document=Document(
                    file_id="committed-pdf", file_unique_id="committed-pdf", mime_type="application/pdf",
                    file_name="test.pdf", file_size=100,
                ))
                stored = await db.get_user(DELEGATE)
                assert stored["payment_status"] == "receipt_sent"
                assert stored["receipt_file_id"] == "committed-pdf"
                assert await db.get_receipt_pending_count() == 1
                expected = DEFAULT_RECEIPT if fault == "confirmation" else GLOBAL_RECEIPT
                assert bot.texts_to(DELEGATE) == [expected]
                if fault == "transport":
                    assert await state.get_state() is None and await state.get_data() == {}
                else:
                    assert len(read_faults) == 1
                    assert await state.get_state() == Registration.email.state
                    assert await state.get_data() == {"new": True}
                if fault == "menu":
                    assert isinstance(bot.last_markup(DELEGATE), ReplyKeyboardRemove)
        finally:
            await bot.session.close()

    asyncio.run(run())
