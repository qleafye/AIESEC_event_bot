"""Reopen payment through a previously rendered Telegram reply keyboard."""
import asyncio
import sqlite3
from contextlib import asynccontextmanager, closing

import pytest
from aiogram.types import ReplyKeyboardMarkup

from database import db
from database.fsm_storage import SqliteStorage
from domain.cities import per_city_key
from handlers import user_actions
from handlers.states import Registration
from services.i18n import i18n
from tests import _forum_day_world as kit
from tests.test_upload_guard_yl import OWNER, PAYER, RECEIVED, _update, store


@asynccontextmanager
async def chat(path, monkeypatch):
    bot = kit.RecordingBot()
    storage = SqliteStorage(path)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(kit, "MemoryStorage", lambda: storage)
            with kit.attached_dispatcher() as dispatcher:
                state = dispatcher.fsm.get_context(bot=bot, chat_id=PAYER, user_id=PAYER)
                yield kit.World(dispatcher, bot, None, None), state
    finally:
        await storage.close()
        await bot.session.close()


async def seed(city, lang, *, options="Делегат|100|full"):
    for key, value in {
        "event_type": "conference",
        "event_city_enabled": "on",
        "delegate_lang_enabled": "on",
        "payment_enabled": "off",
        per_city_key("payment_enabled", city): "on",
        per_city_key("payment_options", city): options,
        per_city_key("payment_requisites", city): "Учебные реквизиты YL",
    }.items():
        await db.set_setting(key, value)
    await db.add_user({
        "telegram_id": PAYER, "full_name": "Делегат YL", "event_city": city,
        "registration_date": "2026-12-22", "participant_type": "full", "payment_status": "not_paid",
    })
    await db.set_user_lang(PAYER, lang)


def saved_receipt(path):
    with closing(sqlite3.connect(path)) as read:
        return read.execute(
            "SELECT payment_status, payment_option, receipt_file_id, paid_at, receipt_message_id, "
            "receipt_attempt_id FROM users WHERE telegram_id = ?", (PAYER,),
        ).fetchone()


async def old_caption(world, lang):
    await world.send(PAYER, "/start")
    caption = {"ru": "💳 Оплата", "en": "💳 Payment"}[lang]
    assert caption in reply_keys(world)
    world.bot.calls.clear()
    return caption


def reply_keys(world):
    for call in reversed(world.bot.calls):
        markup = getattr(call, "reply_markup", None)
        if getattr(call, "chat_id", None) == PAYER and isinstance(markup, ReplyKeyboardMarkup):
            return {button.text for row in markup.keyboard for button in row}
    raise AssertionError("The delegate received no Telegram reply keyboard")


@pytest.mark.parametrize("city,lang", [("spb", "ru"), ("msk", "en")])
def test_old_keyboard_after_pdf_and_restart(store, monkeypatch, city, lang):
    async def scenario():
        await seed(city, lang, options="Делегат|100|full\nГость|200|full")
        async with chat(store, monkeypatch) as (world, state):
            caption = await old_caption(world, lang)
            await world.send(PAYER, caption)
            buttons = world.bot.last_markup(PAYER).inline_keyboard
            choose, later = buttons[0][0].callback_data, buttons[-1][0].callback_data
            await world.tap(PAYER, choose)
            assert await state.get_state() == Registration.receipt_upload.state
            world.bot.calls.clear()
            await world.dp.feed_update(world.bot, _update("pdf", "synthetic-pdf", 128, 2001))
            assert world.bot.texts_to(PAYER) == [RECEIVED]
            assert len(world.bot.texts_to(OWNER)) == 1
            assert await state.get_state() is None

        before = saved_receipt(store)
        assert before[:5] == ("receipt_sent", "Делегат", "synthetic-pdf", None, 2001)
        assert before[5]
        async with chat(store, monkeypatch) as (restarted, state):
            await restarted.send(PAYER, "/start")
            assert caption not in reply_keys(restarted)
            restarted.bot.calls.clear()
            await restarted.send(PAYER, caption)
            pending_text = restarted.bot.texts_to(PAYER)
            assert not restarted.bot.texts_to(OWNER)
            assert await state.get_state() is None
            assert saved_receipt(store) == before

            restarted.bot.calls.clear()
            await restarted.tap(PAYER, choose)
            await restarted.tap(PAYER, later)
            assert restarted.bot.alerts() == ["Чек уже на проверке.", "Откройте оплату заново."]
            assert not restarted.bot.texts_to(PAYER)
            assert saved_receipt(store) == before
            assert await state.get_state() is None
        assert pending_text == [{
            "ru": "Чек получен и ждёт проверки.",
            "en": "Your receipt has been received and is awaiting review.",
        }[lang]]

    asyncio.run(scenario())


@pytest.mark.parametrize("outcome,expected", [
    ("paid", "Оплата подтверждена."),
    ("off", "Оплата для этого города сейчас отключена."),
    ("free", "Для твоего тарифа участие бесплатно."),
    ("no-requisites", "Реквизиты оплаты пока недоступны. Уточни статус у организаторов."),
    ("delegation", "Оплата для этой заявки сейчас недоступна."),
    ("read-failure", "Не удалось проверить статус оплаты. Попробуй чуть позже."),
], ids=["paid", "off", "free", "no-requisites", "delegation", "read-failure"])
def test_old_keyboard_when_payment_entry_closes(store, monkeypatch, outcome, expected):
    async def scenario():
        city = "spb"
        await seed(city, "ru")
        async with chat(store, monkeypatch) as (world, _):
            caption = await old_caption(world, "ru")
        if outcome == "paid":
            assert await db.submit_payment_receipt(PAYER, "confirmed-pdf", 100)
            assert await db.update_payment_status(PAYER, "paid") == 1
        elif outcome == "off":
            await db.set_setting(per_city_key("payment_enabled", city), "off")
        elif outcome == "free":
            await db.set_setting(per_city_key("payment_options", city), "Делегат|0|full")
        elif outcome == "no-requisites":
            await db.set_setting(per_city_key("payment_requisites", city), "")
        elif outcome == "delegation":
            with closing(sqlite3.connect(store)) as connection, connection:
                connection.execute("UPDATE users SET delegation_answer_id=? WHERE telegram_id=?", ("team", PAYER))
        else:
            async def fail_user_read(uid):
                raise sqlite3.OperationalError("synthetic read failure")

            monkeypatch.setattr(user_actions, "get_user", fail_user_read)

        before = saved_receipt(store)
        async with chat(store, monkeypatch) as (restarted, state):
            await restarted.send(PAYER, caption)
            assert restarted.bot.texts_to(PAYER) == [expected]
            assert await state.get_state() is None
        assert saved_receipt(store) == before

    asyncio.run(scenario())


def test_retry_after_rejection_keeps_new_receipt_and_free_text_override(store, monkeypatch):
    async def scenario():
        city = "msk"
        await seed(city, "en")
        async with chat(store, monkeypatch) as (world, _):
            caption = await old_caption(world, "en")
        assert await db.submit_payment_receipt(PAYER, "rejected-pdf", 100)
        assert await db.update_payment_status(PAYER, "not_paid", require_status="receipt_sent") == 1

        async with chat(store, monkeypatch) as (restarted, state):
            await restarted.send(PAYER, caption)
            assert await state.get_state() == Registration.receipt_upload.state
            assert "Учебные реквизиты YL" in restarted.bot.texts_to(PAYER)[0]
            restarted.bot.calls.clear()
            await restarted.dp.feed_update(restarted.bot, _update("pdf", "replacement-pdf", 128, 101))
            assert restarted.bot.texts_to(PAYER) == [RECEIVED]
        assert saved_receipt(store)[0:5] == ("receipt_sent", "Делегат", "replacement-pdf", None, 101)

        assert await db.update_payment_status(PAYER, "not_paid", require_status="receipt_sent") == 1
        await db.set_setting(per_city_key("payment_options", city), "Делегат|0|full")
        custom = "Для вашего билета отдельной оплаты нет."
        await db.set_setting("payment_not_owed_text", custom)
        await db.upsert_translation("en", i18n.src_hash(custom), custom, "No separate fee for your ticket.", manual=1)
        async with chat(store, monkeypatch) as (restarted, state):
            await restarted.send(PAYER, caption)
            assert restarted.bot.texts_to(PAYER) == ["No separate fee for your ticket."]
            assert await state.get_state() is None

    asyncio.run(scenario())
