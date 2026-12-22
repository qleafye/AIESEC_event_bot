"""Receipt confirmation copy through the Telegram routers and the real receipt queue."""
import asyncio

import pytest
from aiogram.methods import SendDocument, SendMessage

from database import db
from handlers.states import Registration
from services import scheduler
from services.comms import quiet_hours
from tests.test_payment_notice_yl import MORNING, both_flush, setup_night
from tests.test_receipt_version_yl import (
    FILE, MANAGER, OTHER, OWNER, PAYER, card, conference, session, state, upload,
)

RU = "✅ <b>Оплата подтверждена!</b>\n\nСпасибо за взнос. Ждём вас на конференции!"
EN = "✅ <b>Payment confirmed!</b>\n\nThank you for your payment. See you at the conference!"
PREVIOUS = "✅ <b>Оплата подтверждена!</b>\n\nСпасибо, ваш взнос получен."
LETTER = "Организаторы подготовили для вас материалы к событию."
BONUS_CAPTION = "Памятка от организаторов"


def participant_messages(world, uid=PAYER):
    return [call for call in world.bot.calls if isinstance(call, SendMessage) and call.chat_id == uid]


@pytest.mark.parametrize(("kind", "language", "expected"), [
    pytest.param("conference", "ru", RU, id="conference-ru"),
    pytest.param("conference", "en", EN, id="conference-en"),
    pytest.param("conference", None, RU, id="conference-no-language"),
    pytest.param("forum", "en", PREVIOUS, id="forum"),
    pytest.param("custom", "ru", PREVIOUS, id="custom"),
    pytest.param("skillup", "ru", PREVIOUS, id="skillup"),
])
def test_current_receipt_confirms_once_with_existing_materials(conference, kind, language, expected):
    async def run():
        for key, value in {
            "event_type": "forum",
            "payment_enabled": "on",
            "delegate_lang_enabled": "on",
            "approve_text": LETTER,
            "reg_bonus_enabled": "on",
            "reg_bonus_doc_file_id": "welcome-bonus",
            "reg_bonus_caption": BONUS_CAPTION,
            "checklist_doc_file_id": "welcome-checklist",
            "forum_date__city__spb": "15.10.2027",
        }.items():
            await db.set_setting(key, value)
        await db.set_user_lang(PAYER, language)
        # The moderator's language must not determine the participant's message.
        await db.set_user_lang(MANAGER, "ru")

        async with session() as world:
            await upload(world, "pdf", FILE, 101)
            assert (await db.get_user(PAYER))["payment_status"] == "receipt_sent"
            assert all("Оплата подтверждена" not in msg.text and "Payment confirmed" not in msg.text
                       for msg in participant_messages(world))
            buttons = await card(world, MANAGER)
            await db.set_setting("event_type", kind)
            await world.tap(MANAGER, buttons["rcpt_confirm"])
            assert (await db.get_user(PAYER))["payment_status"] == "paid"
            messages = participant_messages(world)
            assert len(messages) == 2
            assert messages[0].text == expected
            assert messages[0].parse_mode == "HTML" and messages[0].reply_markup.keyboard
            assert messages[1].text.startswith(LETTER)
            files = [call for call in world.bot.calls
                     if isinstance(call, SendDocument) and call.chat_id == PAYER]
            assert [getattr(call.document, "filename", call.document) for call in files] == [
                "welcome-bonus", "welcome-checklist", "forum.ics",
            ]
            assert files[0].caption == BONUS_CAPTION
            assert world.bot.photos_to(PAYER) == []

        async with session() as reopened:
            await reopened.tap(MANAGER, buttons["rcpt_confirm"])
            await reopened.tap(MANAGER, "admin_receipts")
            assert "Чек уже обработан." in reopened.bot.alerts()
            assert sum("Чеков на проверке нет" in text for text in reopened.bot.texts_to(MANAGER)) == 2
            assert reopened.bot.texts_to(PAYER) == []

    asyncio.run(run())


def test_stale_denied_and_rejection_do_not_confirm_payment(conference):
    async def run():
        await db.set_setting("event_type", "conference")
        await db.set_setting("payment_enabled", "on")
        async with session() as world:
            await upload(world, "pdf", FILE, 102)
            old = await card(world, OWNER)
            await upload(world, "pdf", "replacement-receipt", 103)
            current = await card(world, MANAGER)
            await world.tap(OWNER, old["rcpt_confirm"])
            assert any("старая карточка" in text for text in world.bot.alerts())
            await world.tap(OTHER, current["rcpt_confirm"])
            assert (await db.get_user(PAYER))["payment_status"] == "receipt_sent"
            await db.set_staff_city(MANAGER, "tyumen")
            await world.tap(MANAGER, current["rcpt_confirm"])
            assert "другого города" in world.bot.alerts()[-1]
            assert participant_messages(world) == []
            assert (await db.get_user(PAYER))["payment_status"] == "receipt_sent"
            await db.set_staff_city(MANAGER, "spb")
            await world.tap(MANAGER, current["rcpt_reject"])
            await world.send(MANAGER, "Пожалуйста, пришлите читаемый снимок.")
            await world.tap(OWNER, current["rcpt_confirm"])
            messages = participant_messages(world)
            assert len(messages) == 1 and "Чек отклонён" in messages[0].text
            assert (await db.get_user(PAYER))["payment_status"] == "not_paid"

    asyncio.run(run())


def test_queued_conference_message_keeps_copy_and_delivers_once(conference, monkeypatch):
    async def run():
        await setup_night(monkeypatch)
        await db.set_setting("event_type", "conference")
        await db.set_setting("payment_enabled", "on")
        await db.set_setting("delegate_lang_enabled", "on")
        await db.set_user_lang(PAYER, "en")
        async with session() as world:
            await upload(world, "pdf", FILE, 104)
            buttons = await card(world, MANAGER)
            await world.tap(MANAGER, buttons["rcpt_confirm"])
            await world.tap(MANAGER, buttons["rcpt_confirm"])
            assert world.bot.texts_to(PAYER) == []
            assert await quiet_hours.queued_count() == 1
            assert "Оплата подтверждена · Отложено до 08:00." in world.bot.alerts()

        await db.set_setting("event_type", "forum")
        await db.set_user_lang(PAYER, "ru")
        async with session() as reopened:
            monkeypatch.setattr(scheduler, "_bot", reopened.bot)
            await both_flush(monkeypatch, MORNING)
            messages = participant_messages(reopened)
            assert len(messages) == 1 and messages[0].text == EN
            assert messages[0].reply_markup.keyboard
            assert await quiet_hours.flush_due(MORNING) == 0

    asyncio.run(run())


def test_free_conference_registration_has_no_receipt_confirmation(conference):
    async def run():
        uid = 702233
        for key, value in {
            "event_type": "conference",
            "registration_mode": "full",
            "full_approval": "auto",
            "payment_enabled": "off",
            "approve_text__auto": "Регистрация на выборы МСП завершена.",
        }.items():
            await db.set_setting(key, value)
        async with session() as world:
            form = state(world, uid)
            await form.set_state(Registration.confirm)
            await form.set_data({"full_name": "Тест Участник", "participant_type": "full", "event_city": "spb"})
            await world.send(uid, "Всё верно")
            user = await db.get_user(uid)
            assert user["status"] == "approved"
            assert not user["receipt_file_id"] and not user["paid_at"]
            assert await form.get_state() is None
            assert await db.get_receipt_pending_count() == 0
            messages = participant_messages(world, uid)
            assert any(msg.text.startswith("Регистрация на выборы МСП завершена.") for msg in messages)
            assert all("Оплата подтверждена" not in msg.text and "Payment confirmed" not in msg.text
                       for msg in messages)

    asyncio.run(run())
