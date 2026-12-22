"""Порядок главного меню и первый чек через Telegram-роутеры без сети."""
import asyncio
import sqlite3

import pytest
from aiogram.types import Document, ReplyKeyboardMarkup

from config import config
from database import db
from domain import cities
from handlers import payment
from handlers.states import Registration
from keyboards.builders import get_main_menu_kb
from services.bot import menu_labels
from services.i18n.i18n import src_hash
from services.infra.timeutil import msk_now
from tests._dbtpl import fast_init_db
from tests._forum_day_world import RecordingBot, World, attached_dispatcher

OWNER, DELEGATE = 721001, 721002
SPB, MSK = "spb", "msk"
CATALOG = "Ночь|2400|party_overnight\nДень|1800|party_noovernight\nГость|1000|party_noovernight"
BANK = "Тестовые реквизиты Петербурга"
SOS = "🆘 SOS"


@pytest.fixture
def local_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "payment-priority.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [OWNER])
    monkeypatch.setattr(config, "GOOGLE_SHEET_ID", "")
    monkeypatch.setattr(payment, "_last_receipt_upload", {})
    monkeypatch.setattr(payment, "_storage", None)
    fast_init_db()
    previous = cities.all_cities()
    cities.set_cities_for_test(cities.parse_cities("spb|Петербург;msk|Москва"))
    try:
        yield
    finally:
        cities.set_cities_for_test(previous)


async def city_setting(key, value):
    await db.set_setting(cities.per_city_key(key, SPB), value)


async def rename_payment(value):
    key = cities.per_city_key("menu_payment_label", SPB)
    await db.set_setting(key, value)
    await menu_labels.on_setting_written(key)


async def seed(city=SPB, *, lang="ru", track="party_noovernight", payment_status="not_paid"):
    await db.set_setting("event_city_enabled", "on")
    await db.set_setting("delegate_lang_enabled", "on")
    await db.set_setting("payment_enabled", "off")
    await city_setting("payment_enabled", "on")
    await city_setting("payment_options", CATALOG)
    await city_setting("payment_requisites", BANK)
    await db.add_user({
        "telegram_id": DELEGATE, "full_name": "Тестовый делегат",
        "event_city": city, "registration_date": "2026-12-22",
        "participant_type": track, "payment_status": payment_status,
    })
    await db.set_user_lang(DELEGATE, lang)


def rows(markup):
    return [[button.text for button in row] for row in markup.keyboard]


def flatten(keyboard):
    return [text for row in keyboard for text in row]


async def open_menu(world):
    world.bot.calls.clear()
    await world.send(DELEGATE, "/start")
    for call in reversed(world.bot.calls):
        markup = getattr(call, "reply_markup", None)
        if getattr(call, "chat_id", None) == DELEGATE and isinstance(markup, ReplyKeyboardMarkup):
            return rows(markup)
    pytest.fail("The delegate received no Telegram reply keyboard")


def callbacks(world, user_id):
    return [button for row in world.bot.last_markup(user_id).inline_keyboard for button in row]


@pytest.mark.parametrize("event", ["forum", "conference"])
@pytest.mark.parametrize("lang", ["ru", "en"])
def test_payment_priority_through_first_receipt(local_db, event, lang):
    async def scenario():
        await seed(lang=lang)
        await db.set_setting("event_type", event)
        await db.set_setting("checkin_qr_enabled", "on")
        await db.set_setting("quiet_hours_enabled", "off")
        await cities.set_admin_city(OWNER, SPB)
        await city_setting("forum_date", msk_now().strftime("%d.%m.%Y"))
        await city_setting("program_photo_file_id", "synthetic-program")
        broadcast = await db.create_broadcast(OWNER, "Важная новость", 1, important=True)
        await db.record_broadcast_delivery(broadcast, DELEGATE, 1)

        english = lang == "en"
        default = "💳 Payment" if english else "💳 Оплата"
        qr = "🎟 My QR" if english else "🎟 Мой QR"
        important = "❗ Important" if english else "❗ Важное"
        if event == "forum":
            program = "📅 Forum schedule" if english else "📅 Программа форума"
        else:
            program = "📅 Conference schedule" if english else "📅 Программа конференции"
        old_ru, old_en = "💳 Взнос участника на форуме", "💳 Participant fee for the forum"
        new_ru, new_en = "💳 Чек участия в Петербурге", "💳 Saint Petersburg receipt"
        old_label = old_en if english else old_ru
        new_label = new_en if english else new_ru
        await db.upsert_translation("en", src_hash(old_ru), old_ru, old_en, manual=1)
        await db.upsert_translation("en", src_hash(new_ru), new_ru, new_en, manual=1)

        bot = RecordingBot()
        try:
            with attached_dispatcher() as dp:
                world = World(dp, bot, None, None)
                state = dp.fsm.get_context(bot=bot, chat_id=DELEGATE, user_id=DELEGATE)
                await city_setting("payment_enabled", "off")
                regular = await open_menu(world)
                assert len(regular) >= 5
                assert default not in flatten(regular)
                await city_setting("payment_enabled", "on")
                payable = await open_menu(world)
                assert payable[0] == [default, regular[0][0]]
                assert flatten(payable)[1:] == flatten(regular)
                assert len(payable) == (len(flatten(regular)) + 2) // 2

                await city_setting("forum_day_menu_enabled", "on")
                await rename_payment(old_ru)
                await city_setting("payment_enabled", "off")
                forum = await open_menu(world)
                assert flatten(forum)[:4] == [qr, program, important, SOS]
                await city_setting("payment_enabled", "on")
                payable = await open_menu(world)
                assert payable[0] == [SOS, old_label]
                flattened_forum = flatten(forum)
                assert flatten(payable)[2:] == [text for text in flattened_forum if text != SOS]
                assert len(payable) == (len(flattened_forum) + 2) // 2
                assert all(len(row) == 2 for row in payable[:-1])

                await rename_payment(new_ru)
                assert (await open_menu(world))[0] == [SOS, new_label]
                await world.send(DELEGATE, old_label)
                [day] = [button for button in callbacks(world, DELEGATE) if button.text == "День — 1800 ₽"]
                await world.tap(DELEGATE, day.callback_data)
                assert await state.get_state() == Registration.receipt_upload.state
                assert BANK in bot.texts_to(DELEGATE)[-1]
                assert (await db.get_user(DELEGATE))["payment_option"] == "День"
                await world.send(DELEGATE, document=Document(
                    file_id="priority-pdf", file_unique_id="priority-pdf",
                    mime_type="application/pdf", file_name="test.pdf", file_size=100,
                ))
                assert (await db.get_user(DELEGATE))["payment_status"] == "receipt_sent"
                assert await state.get_state() is None
                assert rows(bot.last_markup(DELEGATE)) == forum
                assert await open_menu(world) == forum

                await world.tap(OWNER, "admin_receipts")
                [reject] = [button for button in callbacks(world, OWNER)
                            if button.callback_data.startswith("rcpt_reject:")]
                await world.tap(OWNER, reject.callback_data)
                await world.send(OWNER, "Учебный отказ")
                assert (await db.get_user(DELEGATE))["payment_status"] == "not_paid"
                assert (await open_menu(world))[0] == [SOS, new_label]
                await world.send(DELEGATE, new_label)
                assert any(button.text == "День — 1800 ₽" for button in callbacks(world, DELEGATE))
        finally:
            await bot.session.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("case", [
    "anonymous", "missing", "no-options", "no-requisites", "read-failure",
    "paid", "receipt_sent", "application-rejected", "free", "other-track", "off", "other-city",
])
def test_payment_hidden_when_no_receipt_is_due(local_db, monkeypatch, case):
    async def scenario():
        if case not in ("anonymous", "missing"):
            await seed(
                city=MSK if case == "other-city" else SPB,
                track="full" if case == "other-track" else "party_noovernight",
                payment_status=case if case in ("paid", "receipt_sent") else "not_paid",
            )
        if case == "application-rejected":
            await db.set_user_status(DELEGATE, "rejected")
        overrides = {
            "no-options": ("payment_options", ""),
            "no-requisites": ("payment_requisites", ""),
            "free": ("payment_options", "День|0|party_noovernight"),
            "off": ("payment_enabled", "off"),
        }
        if case in overrides:
            await city_setting(*overrides[case])
        if case == "read-failure":
            async def fail_user_read(uid):
                raise sqlite3.OperationalError("synthetic read failure")

            monkeypatch.setattr(payment, "get_user", fail_user_read)

        keyboard = rows(await get_main_menu_kb(None if case == "anonymous" else DELEGATE))
        assert "❓ Задать вопрос" in flatten(keyboard)
        assert "💳 Оплата" not in flatten(keyboard)

    asyncio.run(scenario())
