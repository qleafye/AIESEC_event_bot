"""Moscow payment deadlines through the editor, Telegram payment and Mini App."""

import asyncio
from datetime import datetime, timedelta, timezone
from itertools import count

import pytest
from aiogram import Bot
from aiogram.types import CallbackQuery, Message

from config import config
from database import db
from domain.cities import get_setting_typed_for_city, per_city_key
from handlers import payment
from handlers.states import Registration
from services import scheduler
from services.i18n.i18n import src_hash
from services.i18n.i18n_miniapp_manual import seed as seed_manual_en
from services.infra import timeutil
from tests.test_miniapp_routes import ADMIN_ID, _cfg, _client, _hdr, _seed, _set, _use_tmp_db
from tests.test_refac_snapshot_260816 import _full_dispatcher, _make_callback_update, _make_message_update


KEY = "payment_deadline"
PETERSBURG = (901670, 901671, "spb", "21.04.2099 18:05", "МСК")
TYUMEN = (901672, 901673, "tyumen", "22.04.2099 19:25", "MSK")
STALE_DUE = "05.04.2099 11:35"
SHARED_DUE = "29.04.2099 09:45"
DETAILS = "<b>Взнос {option}</b> {amount} ₽ · {literal}\n\n{requisites}{deadline}{penalties}"
DEFER = "<b>Вернусь к оплате</b>"
MENU_HINT = "<i>Ищите оплату в меню</i>"
REVIEW_LABEL = "Чек на проверке"
PAID_LABEL = "Оплатил"


@pytest.fixture
def payment_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID])
    monkeypatch.setattr(config, "EVENT_CITIES", "spb|Санкт-Петербург|СПб;tyumen|Тюмень|Тюмень")
    db_path = _use_tmp_db(tmp_path, "payment-clocks.db")
    _seed(
        users=[(PETERSBURG[0], "approved"), (TYUMEN[0], "approved")],
        staff=[(case[1], "reg_manager", case[2]) for case in (PETERSBURG, TYUMEN)],
        settings={
            "event_city_enabled": "on",
            "event_type": "forum",
            "event_name": "YouLead 27",
            "miniapp_enabled": "on",
            "reg_form_status_screen": "on",
            "registration_mode": "full",
            "delegate_lang_enabled": "on",
            "role_caps_reg_manager": "moderate_reg\nsettings",
            "payment_enabled": "on",
            "payment_options": "Билет|2500\nБилет с ночёвкой|3500",
            "payment_requisites": "Банк <А & Б>",
            KEY: SHARED_DUE,
            per_city_key(KEY, "spb"): PETERSBURG[3],
            per_city_key(KEY, "tyumen"): TYUMEN[3],
            per_city_key("city_tz_offset", "tyumen"): "2",
            "payment_details_template_text": DETAILS,
            "payment_pay_later_text": DEFER,
            "payment_pay_later_menu_hint_text": MENU_HINT,
            per_city_key("reg_status_tile_approved_text", "spb"): "СПб · оплатить {дата}",
        },
    )

    async def configure_users():
        async with db._connect() as conn:
            for uid, _, city, _, zone in (PETERSBURG, TYUMEN):
                await conn.execute(
                    "UPDATE users SET event_city=?, lang=?, payment_status='not_paid', "
                    "payment_option='Билет', payment_due=? WHERE telegram_id=?",
                    (city, "ru" if zone == "МСК" else "en", STALE_DUE, uid),
                )
            await conn.commit()
        await seed_manual_en()
        for source, translated in (
            (DETAILS, "<b>Fee for {option}</b> {amount} ₽ · {literal}\n\n{requisites}{deadline}{penalties}"),
            (DEFER, "<b>I'll return to payment</b>"),
            (MENU_HINT, "<i>Find payment in the menu</i>"),
        ):
            await db.upsert_translation("en", src_hash(source), source, translated, manual=1)

    asyncio.run(configure_users())
    return db_path


@pytest.fixture
def telegram(monkeypatch):
    sent = []

    async def capture(self, text, *, reply_markup=None, parse_mode=None, **kwargs):
        sent.append((text, reply_markup, parse_mode))

    async def capture_bot(self, chat_id, text, **kwargs):
        await capture(self, text, **kwargs)

    async def capture_callback(self, text=None, **kwargs):
        if text:
            await capture(self, text)

    async def reject_network(*args, **kwargs):
        raise AssertionError("Unexpected Telegram API call")

    monkeypatch.setattr(Bot, "__call__", reject_network)
    monkeypatch.setattr(Bot, "send_message", capture_bot)
    monkeypatch.setattr(Message, "edit_text", capture)
    monkeypatch.setattr(Message, "answer", capture)
    monkeypatch.setattr(CallbackQuery, "answer", capture_callback)
    return sent


def _button(message, prefix):
    return next(
        button.callback_data
        for row in message[1].inline_keyboard
        for button in row
        if (button.callback_data or "").startswith(prefix)
    )


def _deadline(raw):
    return datetime.strptime(raw, "%d.%m.%Y %H:%M")


def _clock(deadline, seconds):
    moment = deadline.replace(tzinfo=timeutil.MOSCOW_TZ).astimezone(timezone.utc)
    return timeutil.msk_from_timestamp((moment + timedelta(seconds=seconds)).timestamp())


def test_city_editor_labels_the_input_moscow_and_stores_plain_values(payment_db, telegram):
    async def scenario():
        dp = _full_dispatcher()
        sequence = count(100)
        async with Bot("123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA") as bot:
            for _, actor, city, raw, _ in (PETERSBURG, TYUMEN):
                telegram.clear()
                await dp.feed_update(bot, _make_callback_update(next(sequence), f"settings_edit_city:{KEY}", actor))
                assert "ДД.ММ.ГГГГ ЧЧ:ММ" in telegram[0][0]
                assert "МСК" in telegram[0][0]
                await dp.feed_update(bot, _make_message_update(next(sequence), raw, actor))
                assert telegram[-1][0].startswith("✅ Сохранено")
                assert await db.get_setting(per_city_key(KEY, city)) == raw
                assert await get_setting_typed_for_city(KEY, city) == _deadline(raw)
            assert await db.get_setting(KEY) == SHARED_DUE

    asyncio.run(scenario())


def test_miniapp_editor_shows_moscow_help_beside_plain_city_values(payment_db):
    with _client(_cfg(payment_db)) as client:
        for _, actor, city, raw, _ in (PETERSBURG, TYUMEN):
            response = client.get("/app/api/admin/settings/all", headers=_hdr(actor))
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["city_header"]["selected"] == city
            item = next(
                item for section in body["sections"] for group in section["groups"]
                for item in group["items"] if item["key"] == per_city_key(KEY, city)
            )
            assert "ДД.ММ.ГГГГ ЧЧ:ММ" in item["help"]
            assert "МСК" in item["help"]
            assert item["raw"] == raw
            assert item["value"] == _deadline(raw).isoformat()


@pytest.mark.parametrize("case", [PETERSBURG, TYUMEN], ids=["petersburg", "tyumen"])
def test_telegram_requisites_and_deferred_receipt_show_same_city_clock(payment_db, telegram, monkeypatch, case):
    uid, _, city, raw, zone = case
    expected = f"{raw} {zone}"
    now = _clock(_deadline(raw), -1)
    monkeypatch.setattr(timeutil, "msk_now", lambda: now)
    monkeypatch.setattr(scheduler, "_now_moscow_naive", lambda: now)
    monkeypatch.setattr(scheduler, "schedule_payment_reminder", lambda *args: pytest.fail("No reminder is due to be scheduled now"))

    async def scenario():
        dp = _full_dispatcher()
        monkeypatch.setattr(payment, "_storage", dp.storage)
        async with Bot("123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA") as bot:
            sequence = count(150)
            state = dp.fsm.resolve_context(bot, chat_id=uid, user_id=uid)
            assert await payment.start_payment_step(bot, uid) is None
            picker = telegram[-1]
            assert "Банк &lt;А &amp; Б&gt;" in picker[0]
            assert expected in picker[0]
            await dp.feed_update(bot, _make_callback_update(next(sequence), _button(picker, "pay_option:0:"), uid))
            details = telegram[-1]
            assert details[2] == "HTML"
            assert "{literal}" in details[0]
            assert "{deadline}" not in details[0]
            assert ("<b>Fee for" if zone == "MSK" else "<b>Взнос") in details[0]
            assert expected in details[0]
            assert "Банк &lt;А &amp; Б&gt;" in details[0]
            assert await state.get_state() == Registration.receipt_upload.state
            assert (await db.get_user(uid))["payment_due"] == raw

            await dp.feed_update(bot, _make_callback_update(next(sequence), _button(details, "pay_later:"), uid))
            deferred = telegram[-1]
            assert deferred[2] == "HTML"
            assert deferred[0].startswith("<b>I'll return to payment</b>" if zone == "MSK" else DEFER)
            assert deferred[0].endswith("<i>Find payment in the menu</i>" if zone == "MSK" else MENU_HINT)
            assert expected in deferred[0]
            assert "Банк &lt;А &amp; Б&gt;" in deferred[0]
            for text in (picker[0], details[0], deferred[0]):
                assert all(other not in text for other in (STALE_DUE[:10], SHARED_DUE[:10], "21:25"))
            assert await state.get_state() is None
            assert (await db.get_user(uid))["payment_due"] == raw
            assert await db.get_setting(per_city_key(KEY, city)) == raw

            if city == "spb":
                await db.set_setting(KEY, "")
                await db.set_setting(per_city_key(KEY, city), "")
                assert await payment.start_payment_step(bot, uid) is None
                assert expected not in telegram[-1][0]
                later_button = _button(telegram[-1], "pay_later:")
                await dp.feed_update(bot, _make_callback_update(next(sequence), later_button, uid))
                assert "Дедлайн" not in telegram[-1][0]
                assert (await db.get_user(uid))["payment_due"] == raw

    asyncio.run(scenario())


def _status(client, uid):
    response = client.get("/app/api/hub/status", headers=_hdr(uid))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("case", [PETERSBURG, TYUMEN], ids=["petersburg", "tyumen"])
def test_hub_deadline_at_moscow_boundary_replaces_old_display_not_stored_due(payment_db, monkeypatch, case):
    uid, _, _, raw, zone = case
    expected = f"{raw} {zone}"
    with _client(_cfg(payment_db)) as client:
        for seconds, expired in ((-1, False), (0, True), (1, True)):
            moment = _clock(_deadline(raw), seconds)
            monkeypatch.setattr(timeutil, "msk_now", lambda: moment)
            status = _status(client, uid)
            card = status["payment"]
            tile = status["tile_text"]
            assert card["due_date"] == raw[:10]
            assert card["expired"] is expired
            assert expected in tile
            assert expected in " ".join(card.get(key) or "" for key in ("due_label", "reminder_note", "next_step"))
            for other in (STALE_DUE[:10], SHARED_DUE[:10], "21:25"):
                assert other not in tile
            if expired:
                assert "Срок истёк" in tile or "Deadline passed" in tile
            elif zone == "MSK":
                assert tile.startswith("Approved · pay by ")
                assert card["due_label"].startswith("Payment due ")
            else:
                assert tile.startswith("СПб · оплатить ")
    assert asyncio.run(db.get_user(uid))["payment_due"] == STALE_DUE


def test_hub_missing_deadline_legacy_due_and_settled_states(payment_db, monkeypatch):
    uid = PETERSBURG[0]
    monkeypatch.setattr(timeutil, "msk_now", lambda: _deadline(PETERSBURG[3]) + timedelta(days=1))
    for key in (KEY, per_city_key(KEY, "spb")):
        _set(key, "")
    with _client(_cfg(payment_db)) as client:
        legacy = _status(client, uid)
        assert legacy["payment"]["due_date"] == STALE_DUE[:10]
        assert legacy["payment"]["expired"] is False
        assert legacy["tile_text"] == f"СПб · оплатить {STALE_DUE[:10]}"
        assert asyncio.run(db.get_user(uid))["payment_due"] == STALE_DUE

        asyncio.run(db.set_payment_due(uid, None))
        empty = _status(client, uid)
        assert empty["payment"] is None
        assert empty["tile_text"] == "Одобрена"

        _set(per_city_key(KEY, "spb"), PETERSBURG[3])
        for value, label in (("receipt_sent", REVIEW_LABEL), ("paid", PAID_LABEL)):
            asyncio.run(db.update_payment_status(uid, value, receipt_file_id="synthetic-receipt"))
            status = _status(client, uid)
            assert status["tile_text"] == label
            assert status["payment"]["status_label"] == label
            assert set(status["payment"]) == {"status_label", "next_step"}
