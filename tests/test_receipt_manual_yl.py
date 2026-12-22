"""PAY-07: review the submitted file against the terms at payment time."""
import asyncio
import sqlite3
from datetime import datetime

import pytest
from aiogram.methods import SendDocument

from database import db
from domain.cities import per_city_key, set_admin_city
from handlers.applications import admin_moderation
from services import scheduler
from tests.test_payment_identity_yl import open_paid
from tests.test_payment_reentry_yl import chat, saved_receipt
from tests.test_upload_guard_yl import OWNER, PAYER, RECEIVED, _update, store


LOCAL = 880071
REMOTE = 880072
FILE = "manual-review-pdf"
OFF = "Приём оплаты по этой заявке сейчас отключён."


async def receipt_card(world, reviewer):
    await world.tap(reviewer, "admin_receipts")
    text = world.bot.texts_to(reviewer)[-1]
    assert "сумму и получателя" in text and "момент оплаты" in text
    assert "Следующий" in text and "ответственного" in text
    rows = world.bot.last_markup(reviewer).inline_keyboard
    actions = {b.callback_data.split(":")[0]: b.callback_data for row in rows for b in row}
    assert set(actions) == {"rcpt_view", "rcpt_skip", "rcpt_confirm", "rcpt_reject"}
    return text, actions


@pytest.mark.parametrize("change", ["none", "price", "recipient", "off"])
def test_open_payment_goes_to_manual_review_after_restart(store, monkeypatch, change):
    async def run():
        async with chat(store, monkeypatch) as (world, state):
            await open_paid(world, state)
            await db.add_staff(LOCAL, "reg_manager", OWNER, city="spb")
            await db.add_staff(REMOTE, "reg_manager", OWNER, city="tyumen")
            assert await set_admin_city(OWNER, "*")
            await db.set_setting(per_city_key("payment_deadline", "spb"), "17.04.2027 12:00")
            if change != "none":
                key, value = {
                    "price": ("payment_options", "Делегат|9876"),
                    "recipient": ("payment_requisites", "Новый учебный получатель"),
                    "off": ("payment_enabled", "off"),
                }[change]
                await db.set_setting(per_city_key(key, "spb"), value)

        async with chat(store, monkeypatch) as (world, state):
            await world.dp.feed_update(world.bot, _update("pdf", FILE, 32, 906))
            assert await state.get_state() is None
            assert world.bot.texts_to(PAYER) == [RECEIVED]
            assert world.bot.texts_to(LOCAL) and not world.bot.texts_to(REMOTE)
            for actor in (PAYER, LOCAL, OWNER):
                notice = " ".join(world.bot.texts_to(actor))
                for detail in ("1250", "9876", "Учебные реквизиты", "Новый учебный получатель"):
                    assert detail not in notice
            pending = saved_receipt(store)
            assert pending[:5] == ("receipt_sent", "Делегат", FILE, None, 906) and pending[5]

        async with chat(store, monkeypatch) as (world, _):
            # Run the real jobs on either side of the configured deadline.
            monkeypatch.setattr(scheduler, "_bot", world.bot)
            monkeypatch.setattr(scheduler, "_now_moscow_naive", lambda: datetime(2027, 4, 17, 11))
            await scheduler.send_payment_reminder(PAYER)
            monkeypatch.setattr(scheduler, "_now_moscow_naive", lambda: datetime(2027, 4, 18))
            await scheduler.sweep_payment_overdue()
            assert not world.bot.texts_to(PAYER)
            assert saved_receipt(store) == pending

            for reviewer in (OWNER, LOCAL):
                if reviewer == LOCAL and change == "off":
                    await world.send(LOCAL, "/admin tools")
                    root = world.bot.last_markup(LOCAL).inline_keyboard
                    section = next(b for row in root for b in row if b.callback_data == "admin_sec:pay")
                    await world.tap(LOCAL, section.callback_data)
                    menu = world.bot.last_markup(LOCAL).inline_keyboard
                    assert any(b.callback_data == "admin_receipts" for row in menu for b in row)
                text, actions = await receipt_card(world, reviewer)
                assert (OFF in text) == (change == "off")
            await world.tap(REMOTE, "admin_receipts")
            assert "Чеков на проверке нет" in world.bot.texts_to(REMOTE)[-1]
            await world.tap(REMOTE, actions["rcpt_view"])
            await world.tap(REMOTE, actions["rcpt_confirm"])
            assert not any(isinstance(c, SendDocument) for c in world.bot.calls)
            assert saved_receipt(store) == pending
            await world.tap(LOCAL, actions["rcpt_view"])
            assert [(c.chat_id, c.document) for c in world.bot.calls
                    if isinstance(c, SendDocument)] == [(LOCAL, FILE)]
            await world.tap(LOCAL, actions["rcpt_skip"])
            assert "Пропущено: 1" in world.bot.texts_to(LOCAL)[-1]
            assert saved_receipt(store) == pending
            _, reopened = await receipt_card(world, LOCAL)
            assert reopened == actions
            if change == "off":
                await world.tap(LOCAL, reopened["rcpt_reject"])
                await world.send(LOCAL, "Отмена")
                assert saved_receipt(store) == pending
                await world.tap(LOCAL, reopened["rcpt_reject"])
                await world.send(LOCAL, "Нужна читаемая копия")
                assert saved_receipt(store)[:4] == ("not_paid", "Делегат", FILE, None)

    asyncio.run(run())


def test_optional_payment_flag_read_failure_preserves_card(store, monkeypatch):
    async def run():
        async with chat(store, monkeypatch) as (world, state):
            await open_paid(world, state)
            await world.dp.feed_update(world.bot, _update("pdf", FILE, 32, 907))
            await set_admin_city(OWNER, "*")

            async def fail(key, city):
                assert (key, city) == ("payment_enabled", "spb")
                raise sqlite3.OperationalError("synthetic read failure")

            monkeypatch.setattr(admin_moderation, "get_setting_typed_for_city", fail)
            text, _ = await receipt_card(world, OWNER)
            assert OFF not in text
            assert saved_receipt(store)[:4] == ("receipt_sent", "Делегат", FILE, None)

    asyncio.run(run())


@pytest.mark.parametrize("city_mode,city,show_off", [
    ("on", "removed-city", False), ("on", None, False), ("off", "spb", True),
])
def test_legacy_card_uses_only_applicable_settings(store, monkeypatch, city_mode, city, show_off):
    async def run():
        await db.set_setting("event_city_enabled", city_mode)
        await db.set_setting("payment_enabled", "off")
        await db.set_setting(per_city_key("payment_enabled", "spb"), "on")
        if city_mode == "on":
            await set_admin_city(OWNER, "*")
        option = "Участие с проектом «Добровольцы & партнёры» " * 7
        await db.add_user({
            "telegram_id": PAYER, "event_city": city, "registration_date": "2026-12-22",
            "full_name": "Команда <Тест>", "payment_option": option,
            "payment_status": "receipt_sent", "receipt_file_id": FILE,
        })
        async with chat(store, monkeypatch) as (world, _):
            text, _ = await receipt_card(world, OWNER)
            assert (OFF in text) == show_off
            assert "Команда &lt;Тест&gt;" in text and option.replace("&", "&amp;") in text
            assert len(text) < 4096

    asyncio.run(run())
