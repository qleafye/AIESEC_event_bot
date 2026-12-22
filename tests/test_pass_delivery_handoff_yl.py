"""Выдача и перевыпуск QR через цепочку роутеров бота."""
import asyncio
import time
from itertools import count

import pytest
from aiogram import Bot
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, SendPhoto

from config import config
from database import db
from domain import cities
from services.applications.personal_letter import OTHER_CITY
from services.forum import checkin, conference_entry
from tests._dbtpl import fast_init_db
from tests.test_refac_snapshot_260816 import _full_dispatcher, _make_callback_update, _make_message_update


OWNER = 716701
MANAGER = 716702
DELEGATE = 716703
DISABLED = "Выдача пропусков приостановлена менеджером."
PENDING = "Заявка на проверке в Петербурге."
MENU = "🎟 Мой QR"


@pytest.fixture
def telegram(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "pass-delivery.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [OWNER])
    fast_init_db()
    dp = _full_dispatcher()
    numbers = count(1)
    outgoing = []

    async def capture(self, method, **kwargs):
        assert isinstance(method, (SendMessage, SendPhoto, EditMessageText, AnswerCallbackQuery))
        outgoing.append(method)
        return True

    monkeypatch.setattr(Bot, "__call__", capture)

    async def dispatch(*, text=None, callback=None, actor=DELEGATE):
        outgoing.clear()
        number = next(numbers)
        if callback is None:
            update = _make_message_update(number, text, actor)
        else:
            update = _make_callback_update(number, callback, actor)
        async with Bot("123456:synthetic-token") as bot:
            await dp.feed_update(bot, update)
        return list(outgoing)

    saved_cities = cities.all_cities()
    monkeypatch.setattr(cities, "_cities_loaded_at", time.monotonic())
    cities.set_cities_for_test([
        {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
        {"code": "spb", "label": "Петербург", "tab_base": "", "enabled": 1, "sort_order": 1},
    ])
    try:
        yield dispatch
    finally:
        cities.set_cities_for_test(saved_cities)


async def seed(event_type, payment_status, *, qr="on", status="approved", city="spb"):
    settings = {
        "event_type": event_type,
        "event_city_enabled": "on",
        "payment_enabled": "off",
        cities.per_city_key("payment_enabled", "spb"): "on",
        cities.per_city_key("payment_options", "spb"): "Билет|2500|full",
        cities.per_city_key("pending_gate_text", "spb"): PENDING,
        "checkin_event_tag": "youlead-pass-test",
        "checkin_qr_enabled": qr,
        "checkin_qr_disabled_text": DISABLED,
        "role_caps_reg_manager": "moderate_reg\nsettings",
    }
    for key, value in settings.items():
        await db.set_setting(key, value)
    await db.add_staff(MANAGER, "reg_manager", OWNER, city="spb")
    await db.add_user({
        "telegram_id": DELEGATE,
        "full_name": "Тестовый делегат",
        "registration_date": "2026-12-01",
        "event_city": city,
    })
    async with db._connect() as conn:
        await conn.execute(
            "UPDATE users SET status=?, payment_status=?, payment_option='Билет' WHERE telegram_id=?",
            (status, payment_status, DELEGATE),
        )
        await conn.commit()


@pytest.mark.parametrize(("event_type", "payment_status", "status", "qr", "text"), [
    ("forum", "not_paid", "approved", "on", None),
    ("conference", "paid", "approved", "on", None),
    ("conference", "not_paid", "approved", "on", conference_entry.REASONS["payment_required"]),
    ("conference", "receipt_sent", "approved", "on", conference_entry.REASONS["receipt_pending"]),
    ("conference", "not_paid", "approved", "off", DISABLED),
    ("forum", "paid", "approved", "off", DISABLED),
    ("forum", "not_paid", "pending", "on", PENDING),
])
def test_menu_issues_pass_or_explains_denial(telegram, monkeypatch, event_type, payment_status, status, qr, text):
    build_payload = checkin.build_checkin_payload
    payloads = []

    async def capture_payload(user):
        payload = await build_payload(user)
        payloads.append(checkin.parse_qr_payload(payload))
        return payload

    monkeypatch.setattr(checkin, "build_checkin_payload", capture_payload)

    async def scenario():
        await seed(event_type, payment_status, status=status, qr=qr)
        [answer] = await telegram(text=MENU)
        user = await db.get_user(DELEGATE)
        if text is not None:
            assert isinstance(answer, SendMessage)
            assert answer.text == text
            assert not user["checkin_token"] and not payloads
        else:
            assert isinstance(answer, SendPhoto)
            assert answer.chat_id == DELEGATE and answer.photo.filename == "checkin_qr.png"
            assert payloads
            for payload in payloads:
                assert payload["tag"] == "youlead-pass-test"
                assert payload["city"] == "spb"
                assert payload["token"] == user["checkin_token"]

    asyncio.run(scenario())


def test_reminder_button_checks_conference_payment_before_sending(telegram):
    async def scenario():
        await seed("conference", "not_paid")
        denial, ack = await telegram(callback="cna_qr")
        assert isinstance(denial, SendMessage)
        assert denial.text == conference_entry.REASONS["payment_required"]
        assert isinstance(ack, AnswerCallbackQuery)

        async with db._connect() as conn:
            await conn.execute("UPDATE users SET payment_status='paid' WHERE telegram_id=?", (DELEGATE,))
            await conn.commit()
        photo, ack = await telegram(callback="cna_qr")
        assert isinstance(photo, SendPhoto) and photo.chat_id == DELEGATE
        assert isinstance(ack, AnswerCallbackQuery)

    asyncio.run(scenario())


def test_reissue_checks_capability_and_city_at_confirmation_and_execution(telegram):
    async def scenario():
        await seed("forum", "not_paid")
        original = await db.get_or_create_checkin_token(DELEGATE)
        confirm = f"checkin_reissue:{DELEGATE}"
        execute = f"checkin_reissue_yes:{DELEGATE}"
        assert await telegram(callback=execute, actor=DELEGATE) == []

        prompt, _ = await telegram(callback=confirm, actor=MANAGER)
        assert isinstance(prompt, SendMessage)
        button = prompt.reply_markup.inline_keyboard[0][0]
        assert button.callback_data == execute

        await db.set_staff_city(MANAGER, "msk")
        [denial] = await telegram(callback=confirm, actor=MANAGER)
        assert isinstance(denial, AnswerCallbackQuery) and denial.show_alert
        assert denial.text == OTHER_CITY
        edit, ack = await telegram(callback=button.callback_data, actor=MANAGER)
        assert isinstance(edit, EditMessageText) and edit.text == OTHER_CITY
        assert isinstance(ack, AnswerCallbackQuery)
        assert (await db.get_user(DELEGATE))["checkin_token"] == original

        await db.set_staff_city(MANAGER, "spb")
        photo, edit, ack = await telegram(callback=button.callback_data, actor=MANAGER)
        assert isinstance(photo, SendPhoto) and photo.chat_id == DELEGATE
        assert isinstance(edit, EditMessageText)
        assert edit.text == "✅ QR перевыпущен.\nНовый QR отправлен делегату."
        assert isinstance(ack, AnswerCallbackQuery)
        assert (await db.get_user(DELEGATE))["checkin_token"] != original
        assert await db.get_checkin_token_replacement(original) is not None

    asyncio.run(scenario())


@pytest.mark.parametrize(("qr", "payment_status", "reason"), [
    ("off", "paid", "Выдача QR выключена."),
    ("on", "receipt_sent", conference_entry.REASONS["receipt_pending"]),
])
def test_reissue_rotates_token_even_when_conference_delivery_is_denied(telegram, qr, payment_status, reason):
    async def scenario():
        await seed("conference", payment_status, qr=qr)
        original = await db.get_or_create_checkin_token(DELEGATE)
        edit, ack = await telegram(callback=f"checkin_reissue_yes:{DELEGATE}", actor=OWNER)
        assert isinstance(edit, EditMessageText)
        assert edit.text == f"✅ QR перевыпущен.\n{reason}"
        assert isinstance(ack, AnswerCallbackQuery)
        assert (await db.get_user(DELEGATE))["checkin_token"] != original

    asyncio.run(scenario())
