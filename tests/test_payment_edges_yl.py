"""Receipt rejection and the display of a cleared city payment deadline."""

import asyncio
import html
from datetime import datetime

import pytest
from aiogram import Bot

from database import db
from domain.cities import per_city_key, set_admin_city
from handlers import payment
from handlers.applications import admin_moderation, receipt_reject_notice
from handlers.states import Registration
from services import scheduler
from services.applications.receipt_moderation import receipt_token
from services.i18n.i18n import src_hash
from services.infra import timeutil
from tests.test_miniapp_routes import ADMIN_ID, _cfg, _client, _hdr, _set
from tests.test_payment_clock_yl import PETERSBURG, SHARED_DUE, TYUMEN, payment_db, telegram
from tests.test_receipt_token_261128 import _Bot, _Message, _State, _noop_card
from tests.test_refac_snapshot_260816 import _full_dispatcher, _make_message_update


@pytest.mark.parametrize("lang,mode,label", [
    ("en", "default", "💳 Payment"),
    ("ru", "custom", "💳 Чек <СПб & область>"),
    ("en", "custom", "💳 Receipt <city & region>"),
    ("en", "off", None),
    ("en", "menu-error", None),
])
def test_rejected_receipt_names_a_real_menu_action(payment_db, telegram, monkeypatch, lang, mode, label):
    uid = PETERSBURG[0]
    file_id = "new-local-pdf-receipt"
    reason = 'PDF <copy> & "page 2"'
    _noop_card(monkeypatch)

    async def scenario():
        await db.set_setting("event_type", "conference")
        await db.set_setting("quiet_hours_enabled", "off")
        assert await set_admin_city(ADMIN_ID, "spb")
        await db.set_user_lang(uid, lang)
        await db.set_setting(per_city_key("menu_payment_label", "tyumen"), "Квитанция Тюмени")
        assert await db.submit_payment_receipt(uid, file_id, 6700)
        receipt = await db.get_user(uid)
        assert receipt["payment_status"] == "receipt_sent"
        if mode == "custom":
            custom = "💳 Чек <СПб & область>"
            await db.set_setting(per_city_key("menu_payment_label", "spb"), custom)
            await db.upsert_translation("en", src_hash(custom), custom, "💳 Receipt <city & region>", manual=1)
        if mode == "off":
            await db.set_setting(per_city_key("payment_enabled", "spb"), "off")
        if mode == "menu-error":
            async def fail_menu(_uid):
                raise RuntimeError("synthetic menu failure")

            monkeypatch.setattr(receipt_reject_notice, "get_main_menu_kb", fail_menu)

        state = _State(user_id=ADMIN_ID)
        await state.update_data(
            rcpt_reject_uid=uid, rcpt_reject_token=receipt_token(file_id, receipt["receipt_attempt_id"]),
        )
        message = _Message(text=reason, bot=_Bot())
        await admin_moderation.rcpt_reject_reason(message, state)

        rejected = await db.get_user(uid)
        assert rejected["status"] == "approved"
        assert rejected["payment_status"] == "not_paid", message.answers
        assert rejected["receipt_file_id"] == file_id
        [(args, kwargs)] = message.bot.sent
        assert args[0] == uid and kwargs["parse_mode"] == "HTML"
        notice = args[1]
        assert html.escape(reason) in notice and reason not in notice
        assert "Квитанция Тюмени" not in notice
        menu = kwargs["reply_markup"]
        if mode == "menu-error":
            assert menu is None
        else:
            labels = {button.text for row in menu.keyboard for button in row}
            assert "Квитанция Тюмени" not in labels
            if label:
                assert label in labels
            else:
                assert "💳 Payment" not in labels and "💳 Оплата" not in labels

        if label:
            dp = _full_dispatcher()
            monkeypatch.setattr(payment, "_storage", dp.storage)
            async with Bot("123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA") as bot:
                await dp.feed_update(bot, _make_message_update(6701, label, uid))
                assert any(
                    (button.callback_data or "").startswith("pay_option:")
                    for _, markup, _ in telegram if hasattr(markup, "inline_keyboard")
                    for row in markup.inline_keyboard for button in row
                )
                fsm = dp.fsm.resolve_context(bot, chat_id=uid, user_id=uid)
                assert await fsm.get_state() is None
            after = await db.get_user(uid)
            assert after["payment_status"] == "not_paid" and after["receipt_file_id"] == file_id
            if lang == "en":
                assert "Next step" in notice
            else:
                assert "Следующий шаг" in notice
            assert html.escape(label) in notice
        else:
            assert "unavailable" in notice
            assert "Next step" not in notice

    asyncio.run(scenario())


def test_cleared_deadline_keeps_application_date_without_publishing_a_deadline(
    payment_db, telegram, monkeypatch,
):
    spb_uid, _, _, prior_spb, _ = PETERSBURG
    tyumen_uid, _, _, active_tyumen, _ = TYUMEN
    now = datetime.strptime(active_tyumen, "%d.%m.%Y %H:%M").replace(day=20)
    monkeypatch.setattr(timeutil, "msk_now", lambda: now)
    monkeypatch.setattr(scheduler, "_now_moscow_naive", lambda: now)
    _set("quiet_hours_enabled", "off")
    _set("payment_reminders_enabled", "on")
    _set("payment_deadline", "")
    _set(per_city_key("payment_deadline", "spb"), "")
    _set(per_city_key("reg_status_tile_approved_text", "spb"), "")
    reminder = "Напомним о взносе за день."
    _set("reg_status_payment_reminder_note_text", reminder)
    asyncio.run(db.set_payment_due(spb_uid, prior_spb))

    async def telegram_scenario():
        async with Bot("123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA") as bot:
            monkeypatch.setattr(scheduler, "_bot", bot)
            assert await payment.start_payment_step(bot, spb_uid) is None
            assert prior_spb[:10] not in telegram[-1][0]
            assert "Дедлайн" not in telegram[-1][0]
            before = len(telegram)
            await scheduler.send_payment_reminder(spb_uid)
            assert len(telegram) == before
            assert await payment.start_payment_step(bot, tyumen_uid) is None
            assert f"{active_tyumen} MSK" in telegram[-1][0]
            await scheduler.send_payment_reminder(tyumen_uid)
            assert len(telegram) == before + 2

    asyncio.run(telegram_scenario())

    def status(client, uid):
        response = client.get("/app/api/hub/status", headers=_hdr(uid))
        assert response.status_code == 200, response.text
        return response.json()

    with _client(_cfg(payment_db)) as client:
        missing = status(client, spb_uid)
        card = missing["payment"]
        assert card["due_date"] == prior_spb[:10]
        assert card["due_label"] == f"Дата в заявке: {prior_spb[:10]}"
        assert "Уточните актуальный срок оплаты у организаторов." in card["next_step"]
        assert card["reminder_note"] is None and card["expired"] is False
        assert "due_display" not in card
        assert missing["tile_text"] == f"Одобрена · дата в заявке: {prior_spb[:10]}"

        asyncio.run(db.set_user_lang(spb_uid, "en"))
        missing_en = status(client, spb_uid)
        assert missing_en["payment"]["due_label"] == f"Date in your application: {prior_spb[:10]}"
        assert "Confirm the current payment deadline with the organizers." in missing_en["payment"]["next_step"]
        assert missing_en["tile_text"] == f"Approved · date in your application: {prior_spb[:10]}"

        current = status(client, tyumen_uid)
        assert current["payment"]["due_display"] == f"{active_tyumen} MSK"
        assert current["payment"]["reminder_note"] == reminder
        assert current["tile_text"] == f"Approved · pay by {active_tyumen} MSK"

        custom = "СПб · оплатить {дата}"
        _set(per_city_key("reg_status_tile_approved_text", "spb"), custom)
        assert status(client, spb_uid)["tile_text"] == custom.replace("{дата}", prior_spb[:10])

        _set("payment_deadline", SHARED_DUE)
        inherited = status(client, spb_uid)
        assert inherited["payment"]["due_display"] == f"{SHARED_DUE} MSK"
        assert inherited["payment"]["reminder_note"] == reminder
        assert inherited["tile_text"] == custom.replace("{дата}", f"{SHARED_DUE} MSK")
        assert status(client, tyumen_uid)["payment"]["due_display"] == f"{active_tyumen} MSK"
        assert asyncio.run(db.get_user(spb_uid))["payment_due"] == prior_spb

        _set("payment_deadline", "")
        asyncio.run(db.set_payment_due(spb_uid, None))
        assert status(client, spb_uid)["payment"] is None
        for value in ("receipt_sent", "paid"):
            asyncio.run(db.update_payment_status(spb_uid, value, receipt_file_id="synthetic-file"))
            settled = status(client, spb_uid)
            assert set(settled["payment"]) == {"status_label", "next_step"}
            assert settled["tile_text"] == settled["payment"]["status_label"]
