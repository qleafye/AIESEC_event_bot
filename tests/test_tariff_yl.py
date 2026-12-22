"""Оплата YouLead. Только временная SQLite и записывающий Telegram-транспорт."""
import asyncio
from datetime import datetime, timedelta

import pytest

from config import config
from aiogram.types import InlineKeyboardMarkup
from database import db
from domain.cities import PER_CITY_SEP
from handlers import payment
from handlers.states import Registration
from miniapp.routers.hub import _payment_card
from tests._dbtpl import fast_init_db
from tests._forum_day_world import RecordingBot, World, attached_dispatcher

UID = 672701
CATALOG = "Обычный|3000|full\nРасширенный|5000|full\nНочь|2000|party_overnight\nДень|1000|party_noovernight"
CITY = "spb"
DUE = "01.07.2027 12:00"


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "tariff.db"))
    monkeypatch.setattr(config, "GOOGLE_SHEET_ID", "")
    monkeypatch.setattr(payment, "_storage", None)
    fast_init_db()

    def run(check):
        async def go():
            await settings(event_city_enabled="on", payment_enabled="on", payment_options=CATALOG,
                           payment_deadline=DUE, payment_requisites="BANK-TEST",
                           payment_reminder_first_days="0", payment_reminder_second_days="0")
            await seed()
            bot = RecordingBot()
            try:
                with attached_dispatcher() as dp:
                    world = World(dp, bot, None, None)
                    state = dp.fsm.get_context(bot=bot, chat_id=UID, user_id=UID)
                    await check(world, state)
            finally:
                await bot.session.close()
        asyncio.run(go())
    return run


async def settings(**values):
    for key, value in values.items():
        await db.set_setting(key, value)


async def seed(city=CITY, track="full", date="2026-12-01 10:00:00", status="approved"):
    await db.add_user({"telegram_id": UID, "registration_date": date, "full_name": "Тест Тариф",
                       "event_city": city, "participant_type": track, "season": "YL27"})
    await db.set_user_status(UID, status)


def option(world, title):
    for msg in reversed(world.bot.calls):
        if getattr(msg, "chat_id", None) != UID:
            continue
        markup = getattr(msg, "reply_markup", None)
        if isinstance(markup, InlineKeyboardMarkup):
            for row in markup.inline_keyboard:
                for button in row:
                    if title in button.text:
                        return button.callback_data
    pytest.fail(f"Кнопка '{title}' отсутствует")


async def picker(world):
    await payment.start_payment_step(world.bot, UID, "full")
    return option(world, "Обычный")


@pytest.mark.parametrize("change", ["order", "price", "city", "off", "application", "track", "pending", "legacy"])
def test_stale_button_never_writes_or_opens_receipt(scenario, change):
    async def check(world, state):
        old = await picker(world)
        if change == "order":
            await settings(payment_options=CATALOG.replace("Обычный|3000|full\nРасширенный|5000|full",
                                                          "Расширенный|5000|full\nОбычный|3000|full"))
        elif change == "price":
            await settings(payment_options=CATALOG.replace("3000", "9900"))
        elif change == "city":
            await seed(city="tyumen")
        elif change == "off":
            await db.set_setting("payment_enabled" + PER_CITY_SEP + CITY, "off")
        elif change == "application":
            await seed(date="2026-12-21 12:00:00")
        elif change == "track":
            await seed(track="party_overnight")
        elif change == "pending":
            await db.set_user_status(UID, "pending")
        elif change == "legacy":
            old = "pay_option:0"
        await world.tap(UID, old)
        row = await db.get_user(UID)
        receipt_state = await state.get_state()
        print(change, old, row["event_city"], row["status"], row["payment_option"], receipt_state)
        assert row["payment_option"] is None
        assert receipt_state != Registration.receipt_upload.state
        assert world.bot.alerts()
    scenario(check)



@pytest.mark.parametrize("event", ["conference", "forum"])
@pytest.mark.parametrize("approval", ["auto", "manual"])
@pytest.mark.parametrize("city", ["spb", "tyumen"])
@pytest.mark.parametrize("enabled", ["on", "off"])
def test_confirmation_to_tariffs(scenario, event, approval, city, enabled):
    from services.applications.application_effects import apply_decision_effects
    from services.applications.applications import claim_approve

    async def check(world, _state):
        await settings(event_type=event, registration_mode="full", full_approval=approval,
                       party_enabled="on", event_season="YL27", payment_enabled=enabled)
        tid = UID + 1
        ctx = world.dp.fsm.get_context(bot=world.bot, chat_id=tid, user_id=tid)
        await ctx.set_state(Registration.confirm)
        await ctx.set_data({"full_name": "Тест Делегат", "participant_type": "full", "event_city": city})
        await world.send(tid, "Всё верно")
        row = await db.get_user(tid)
        print(event, approval, city, enabled, "submitted", row["status"])
        assert row["status"] == ("pending" if approval == "manual" else "approved")
        if approval == "manual":
            assert "BANK-TEST" not in str(world.bot.texts_to(tid))
            assert await claim_approve(tid)
            await apply_decision_effects(world.bot, tid, "approved")
        assert (await db.get_user(tid))["status"] == "approved"
        texts = world.bot.texts_to(tid)
        if enabled == "on":
            buttons = next(m.reply_markup.inline_keyboard for m in reversed(world.bot.calls)
                           if getattr(m, "chat_id", None) == tid
                           and isinstance(getattr(m, "reply_markup", None), InlineKeyboardMarkup)
                           and m.reply_markup.inline_keyboard[0][0].callback_data.startswith("pay_option:"))
            assert [b.text for row in buttons for b in row][:2] == ["Обычный — 3000 ₽", "Расширенный — 5000 ₽"]
            await world.tap(tid, buttons[1][0].callback_data)
            assert (await db.get_user(tid))["payment_option"] == "Расширенный"
            assert "5000" in world.bot.texts_to(tid)[-1]
        else:
            assert texts
            assert all("BANK-TEST" not in t for t in texts)
            assert await ctx.get_state() is None
            assert (await db.get_user(tid))["payment_option"] is None
    scenario(check)


@pytest.mark.parametrize("city", ["spb", "tyumen"])
@pytest.mark.parametrize("track,title,price", [
    ("full", "Полный", 4000), ("party_overnight", "Ночь", 2000),
    ("party_noovernight", "День", 1000), ("party_overnight", "Свободный", 0), ("full", "", 0),
])
def test_single_visible_tariff_and_card(scenario, city, track, title, price):
    async def check(world, state):
        await seed(city=city, track=track)
        if title:
            catalog = f"Чужой|7000|unknown\n{title}|{price}|{track}"
        else:
            catalog = "Другой|1300|party_overnight"
        await settings(payment_options=catalog)
        await payment.start_payment_step(world.bot, UID, track)
        row = await db.get_user(UID)
        card = await _payment_card(row, "ru", {})
        print(city, track, title, price, row["payment_option"], await state.get_state(), card)
        if price:
            assert title in world.bot.texts_to(UID)[-1] and str(price) in world.bot.texts_to(UID)[-1]
            assert await state.get_state() == Registration.receipt_upload.state
            assert row["payment_option"] == title and row["payment_due"] == DUE
            assert card["amount"] == price
        else:
            assert await state.get_state() is None
            assert card is None
            assert not await payment.should_offer_receipt_upload(UID)
    scenario(check)


def test_current_requisites_and_deadline_and_resume(scenario, monkeypatch):
    async def check(world, state):
        cb = await picker(world)
        until = datetime(2027, 7, 1, 12, 0)
        await db.set_setting("payment_requisites" + PER_CITY_SEP + CITY, "NEW-BANK")
        for seconds in (-1, 0, 1):
            monkeypatch.setattr("services.infra.timeutil.msk_now", lambda: until + timedelta(seconds=seconds))
            await world.tap(UID, cb)
            row = await db.get_user(UID)
            msg = world.bot.texts_to(UID)[-1]
            card = await _payment_card(row, "ru", {})
            assert row["payment_option"] == "Обычный" and card["amount"] == 3000
            assert "NEW-BANK" in msg and "BANK-TEST" not in msg and DUE in msg
            assert card["expired"] == ("Срок истёк" in msg) == (seconds >= 0)
        await world.tap(UID, option(world, "Оплачу позже"))
        assert await state.get_state() is None
        await world.send(UID, "💳 Оплата")
        await world.tap(UID, option(world, "Расширенный"))
        await world.send(UID, "/cancel")
        await world.tap(UID, "reg_cancel_yes")
        assert await state.get_state() is None
        assert (await db.get_user(UID))["payment_option"] == "Расширенный"
    scenario(check)


def test_card_uses_current_track_and_deadline(scenario):
    async def check(world, _state):
        await picker(world)
        await world.tap(UID, option(world, "Обычный"))
        await settings(payment_options="Обычный|9900|party_overnight\nОбычный|3000|full",
                       payment_deadline="03.07.2027 17:00")
        row = await db.get_user(UID)
        card = await _payment_card(row, "ru", {})
        assert (card["amount"], card["due_date"]) == (3000, "03.07.2027")
        await settings(payment_options="Обычный|9900|party_overnight")
        assert await _payment_card(row, "ru", {}) is None
        await settings(payment_options="Обычный|9900|full\nОбычный|3000|full")
        assert await _payment_card(row, "ru", {}) is None
    scenario(check)


@pytest.mark.parametrize("change", ["off", "application", "editing", "paid", "receipt_sent"])
def test_stale_defer_preserves_application_and_state(scenario, change):
    async def check(world, state):
        await picker(world)
        old = option(world, "Оплачу позже")
        if change == "off":
            await settings(payment_enabled="off")
        elif change == "application":
            await seed(date="2026-12-20 11:00:00")
        elif change == "editing":
            await state.set_state(Registration.confirm)
        else:
            await db.update_payment_status(UID, "receipt_sent", receipt_file_id="test-receipt")
            if change == "paid":
                await db.update_payment_status(UID, "paid")
        before = await db.get_user(UID)
        active = await state.get_state()
        sent = list(world.bot.texts_to(UID))
        await world.tap(UID, old)
        assert await db.get_user(UID) == before
        assert await state.get_state() == active
        assert world.bot.texts_to(UID) == sent
        assert world.bot.alerts()
    scenario(check)


@pytest.mark.parametrize("settled", ["paid", "receipt_sent"])
def test_existing_acceptance_wins_over_tariff_tap(scenario, settled):
    async def check(world, state):
        old = await picker(world)
        await db.update_payment_status(UID, "receipt_sent", receipt_file_id="test-receipt")
        if settled == "paid":
            await db.update_payment_status(UID, "paid")
        before = await db.get_user(UID)
        await world.tap(UID, old)
        assert await db.get_user(UID) == before
        assert await state.get_state() is None
        assert world.bot.alerts()
    scenario(check)


@pytest.mark.parametrize("city", ["spb", "tyumen"])
@pytest.mark.parametrize("global_flag,city_flag", [("off", "on"), ("on", "off")])
def test_approval_obeys_city_payment_toggle(scenario, city, global_flag, city_flag):
    from handlers.registration import approve_user

    async def check(world, _state):
        await seed(city=city)
        await settings(payment_enabled=global_flag)
        await db.set_setting("payment_enabled" + PER_CITY_SEP + city, city_flag)
        await approve_user(world.bot, UID)
        texts = world.bot.texts_to(UID)
        assert texts
        is_picker = any("BANK-TEST" in text for text in texts)
        print(city, global_flag, city_flag, "payment picker =", is_picker)
        assert is_picker == (city_flag == "on")
    scenario(check)


@pytest.mark.parametrize("concurrent", ["city", "price", "receipt_sent"])
def test_change_before_tariff_write_wins(scenario, monkeypatch, concurrent):
    async def check(world, state):
        cb = await picker(world)
        original_save = payment._save_offer

        async def change_then_write(*args):
            if concurrent == "city":
                await seed(city="tyumen")
            elif concurrent == "price":
                await settings(payment_options=CATALOG.replace("3000", "9900"))
            else:
                await db.update_payment_status(UID, "receipt_sent", receipt_file_id="test-receipt")
            return await original_save(*args)

        monkeypatch.setattr(payment, "_save_offer", change_then_write)
        await world.tap(UID, cb)
        row = await db.get_user(UID)
        assert row["payment_option"] is None
        assert await state.get_state() is None
        assert world.bot.alerts()
    scenario(check)


@pytest.mark.parametrize("city", ["spb", "tyumen"])
def test_http_payment_card_after_telegram_selection(scenario, city):
    from tests.test_miniapp_routes import _cfg, _client, _hdr

    async def check(world, _state):
        await seed(city=city)
        await settings(miniapp_enabled="on", event_season="YL27", reg_form_status_screen="on")
        await world.tap(UID, await picker(world))
        with _client(_cfg(config.DB_PATH)) as client:
            response = client.get("/app/api/hub/status", headers=_hdr(UID))
            assert response.status_code == 200
            assert response.json()["payment"]["amount"] == 3000
            await db.set_setting("payment_enabled" + PER_CITY_SEP + city, "off")
            assert client.get("/app/api/hub/status", headers=_hdr(UID)).json()["payment"] is None
    scenario(check)


@pytest.mark.parametrize("city,other", [("spb", "tyumen"), ("tyumen", "spb")])
def test_city_penalties_and_local_committee_requisites(scenario, city, other):
    async def check(world, _state):
        await seed(city=city)
        async with db._connect() as conn:
            await conn.execute("UPDATE users SET local_committee = 'lc' WHERE telegram_id = ?", (UID,))
            await conn.commit()
        await db.set_setting("payment_requisites_by_lc" + PER_CITY_SEP + city, "LC | OWN & TEST")
        await db.set_setting("payment_requisites_by_lc" + PER_CITY_SEP + other, "LC | FOREIGN")
        await db.set_setting("penalty_schedule" + PER_CITY_SEP + city, "01.07.2027|600\n02.07.2027|400")
        await db.set_setting("penalty_schedule" + PER_CITY_SEP + other, "03.07.2027|900")
        await world.tap(UID, await picker(world))
        text = world.bot.texts_to(UID)[-1]
        assert "OWN &amp; TEST" in text and "FOREIGN" not in text
        assert "01.07.2027" in text and "600" in text and "02.07.2027" in text and "400" in text
        assert "03.07.2027" not in text and "900" not in text
    scenario(check)


def test_delegation_payment_and_zero_choice(scenario):
    async def check(world, state):
        await settings(payment_options="Свободно|0|full\nОбычный|3000|full")
        await picker(world)
        old_later = option(world, "Оплачу позже")
        await world.tap(UID, option(world, "Свободно"))
        row = await db.get_user(UID)
        assert row["payment_option"] == "Свободно"
        assert await state.get_state() is None
        assert await _payment_card(row, "ru", {}) is None
        assert not await payment.should_offer_receipt_upload(UID)
        await world.tap(UID, old_later)
        assert await db.get_user(UID) == row
        assert world.bot.alerts()
        await world.tap(UID, await picker(world))
        async with db._connect() as conn:
            await conn.execute("UPDATE users SET delegation_answer_id = 1 WHERE telegram_id = ?", (UID,))
            await conn.commit()
        row = await db.get_user(UID)
        assert row["payment_option"] == "Обычный"
        assert await _payment_card(row, "ru", {}) is None
        assert not await payment.should_offer_receipt_upload(UID)
    scenario(check)


def test_reopen_with_new_dispatcher_and_sqlite_storage(scenario, monkeypatch):
    from database.fsm_storage import SqliteStorage
    monkeypatch.setattr("tests._forum_day_world.MemoryStorage", SqliteStorage)

    async def check(world, _state):
        await world.tap(UID, await picker(world))
        later = option(world, "Оплачу позже")
        with attached_dispatcher() as reopened:
            session = World(reopened, world.bot, None, None)
            ctx = reopened.fsm.get_context(bot=world.bot, chat_id=UID, user_id=UID)
            assert await ctx.get_state() == Registration.receipt_upload.state
            await session.tap(UID, later)
            assert await ctx.get_state() is None
            await session.send(UID, "💳 Оплата")
            await session.tap(UID, option(session, "Расширенный"))
            assert await ctx.get_state() == Registration.receipt_upload.state
            assert (await db.get_user(UID))["payment_option"] == "Расширенный"
    scenario(check)



@pytest.mark.parametrize("mutate", ["index", "signature", "action", "missing", "foreign_track"])
def test_tampered_button_or_missing_application(scenario, mutate):
    async def check(world, state):
        choice = await picker(world)
        actor = UID
        if mutate == "index":
            choice = choice.replace("pay_option:0:", "pay_option:1:")
        elif mutate == "signature":
            choice = choice[:-1] + ("0" if choice[-1] != "0" else "1")
        elif mutate == "action":
            choice = "pay_later:" + choice.rsplit(":", 1)[1]
        elif mutate == "foreign_track":
            choice = choice.replace("pay_option:0:", "pay_option:2:")
        else:
            actor += 1
            state = world.dp.fsm.get_context(bot=world.bot, chat_id=actor, user_id=actor)
        before = await db.get_user(actor)
        sent = list(world.bot.texts_to(actor))
        await world.tap(actor, choice)
        after = await db.get_user(actor)
        print(mutate, "before", (before or {}).get("payment_option"), "after",
              (after or {}).get("payment_option"), (after or {}).get("payment_due"))
        assert after == before
        assert world.bot.texts_to(actor) == sent
        assert await state.get_state() is None
        assert world.bot.alerts()
    scenario(check)


def test_current_recipient_requisites_and_deadline_at_choice(scenario):
    async def check(world, state):
        await settings(payment_requisites="BANK-A · получатель А")
        choice = await picker(world)
        assert "BANK-A" in world.bot.texts_to(UID)[-1]
        await db.set_setting("payment_requisites" + PER_CITY_SEP + CITY, "BANK-B · получатель Б")
        await db.set_setting("payment_deadline" + PER_CITY_SEP + CITY, "03.07.2027 18:00")
        await world.tap(UID, choice)
        text = world.bot.texts_to(UID)[-1]
        assert "BANK-B · получатель Б" in text and "BANK-A" not in text
        assert "03.07.2027 18:00" in text and DUE not in text
        assert (await db.get_user(UID))["payment_due"] == "03.07.2027 18:00"
        assert await state.get_state() == Registration.receipt_upload.state
    scenario(check)


@pytest.mark.parametrize("when", ["render", "final_bank_read"])
def test_city_change_while_details_render_does_not_send_foreign_bank(scenario, monkeypatch, when):
    async def check(world, state):
        await db.set_setting("payment_requisites" + PER_CITY_SEP + CITY, "SPB-PRIVATE")
        await db.set_setting("payment_requisites" + PER_CITY_SEP + "tyumen", "TYUMEN-PRIVATE")
        choice = await picker(world)
        sent = len(world.bot.texts_to(UID))
        render = payment._render_chat_token

        async def change_city_at_render(bot, tid, text):
            await seed(city="tyumen")
            return await render(bot, tid, text)

        if when == "render":
            monkeypatch.setattr(payment, "_render_chat_token", change_city_at_render)
        else:
            resolve = payment._resolve_requisites
            reads = []

            async def change_during_final_check(*args, **kwargs):
                value = await resolve(*args, **kwargs)
                reads.append(value)
                if len(reads) == 2:
                    await seed(city="tyumen")
                return value

            monkeypatch.setattr(payment, "_resolve_requisites", change_during_final_check)
        await world.tap(UID, choice)
        followup = world.bot.texts_to(UID)[sent:]
        print("city while rendering", (await db.get_user(UID))["event_city"], followup)
        assert all("SPB-PRIVATE" not in msg for msg in followup)
        assert await state.get_state() is None
        assert world.bot.alerts() or followup
    scenario(check)


def test_setting_edits_after_details_and_before_receipt_current_behavior(scenario):
    from aiogram.types import Document

    async def check(world, state):
        await world.tap(UID, await picker(world))
        details = world.bot.texts_to(UID)[-1]
        sent = len(world.bot.texts_to(UID))
        assert "BANK-TEST" in details and DUE in details
        await settings(payment_requisites="NEW-BANK · новый получатель", payment_deadline="03.07.2027 18:00",
                       payment_options=CATALOG.replace("3000", "9900"))
        assert await state.get_state() == Registration.receipt_upload.state
        await world.send(UID, document=Document(file_id="synthetic-edited", file_unique_id="edited",
                                                mime_type="application/pdf", file_size=128))
        row = await db.get_user(UID)
        print("existing receipt flow after edits", row["payment_status"], row["receipt_file_id"], row["payment_due"])
        assert (row["payment_status"], row["receipt_file_id"], row["payment_due"]) == (
            "receipt_sent", "synthetic-edited", DUE)
        assert all("NEW-BANK" not in text for text in world.bot.texts_to(UID)[sent:])
        assert await state.get_state() is None
    scenario(check)



def test_legacy_empty_track_keeps_full_and_rejects_party(scenario):
    async def check(world, state):
        async with db._connect() as conn:
            await conn.execute("UPDATE users SET participant_type = NULL WHERE telegram_id = ?", (UID,))
            await conn.commit()
        choice = await picker(world)
        kb = world.bot.last_markup(UID).inline_keyboard
        assert [row[0].text for row in kb[:-1]] == ["Обычный — 3000 ₽", "Расширенный — 5000 ₽"]
        await world.tap(UID, choice.replace("pay_option:0:", "pay_option:2:"))
        assert (await db.get_user(UID))["payment_option"] is None
        assert await state.get_state() is None
        assert world.bot.alerts()
        await world.tap(UID, choice)
        assert (await db.get_user(UID))["payment_option"] == "Обычный"
        assert await state.get_state() == Registration.receipt_upload.state
    scenario(check)



@pytest.mark.parametrize("entry", ["picker", "defer"])
@pytest.mark.parametrize("change", ["city", "status", "off", "lc", "amount", "bank", "text", "deadline"])
def test_payment_screen_change_during_bank_read(scenario, monkeypatch, entry, change):
    async def check(world, state):
        await settings(payment_options=CATALOG, payment_requisites_by_lc="A | SPB-OLD\nB | SPB-NEW",
                       payment_option_picker_header_text="SPB-HEADER",
                       payment_pay_later_text="SPB-DEFER")
        async with db._connect() as conn:
            await conn.execute("UPDATE users SET local_committee='A' WHERE telegram_id=?", (UID,))
            await conn.commit()
        later = None
        if entry == "defer":
            await picker(world)
            later = option(world, "Оплачу позже")
            await state.set_state(Registration.receipt_upload)
        sent = len(world.bot.texts_to(UID))
        resolved = payment._resolve_requisites
        fired = []

        async def edit_after_bank_read(*args, **kwargs):
            old = await resolved(*args, **kwargs)
            if fired:
                return old
            fired.append(True)
            if change == "city":
                await db.update_user_answers(UID, {"event_city": "tyumen"}, allowed_columns=["event_city"])
            elif change == "status":
                await db.set_user_status(UID, "pending")
            elif change == "off":
                await settings(payment_enabled="off")
            elif change == "lc":
                await db.update_user_answers(UID, {"local_committee": "B"}, allowed_columns=["local_committee"])
            elif change == "amount":
                await settings(payment_options=CATALOG.replace("3000", "9900"))
            elif change == "bank":
                await settings(payment_requisites_by_lc="A | OTHER-BANK")
            elif change == "deadline":
                await settings(payment_deadline="03.07.2027 18:00")
            else:
                await settings(payment_option_picker_header_text="NEW-HEADER", payment_pay_later_text="NEW-DEFER")
            return old

        monkeypatch.setattr(payment, "_resolve_requisites", edit_after_bank_read)
        if entry == "picker":
            await payment.start_payment_step(world.bot, UID)
        else:
            await world.tap(UID, later)
        messages = world.bot.texts_to(UID)[sent:]
        row = await db.get_user(UID)
        print(entry, change, row["event_city"], row["payment_due"], messages, world.bot.alerts())
        assert fired
        assert messages or world.bot.alerts()
        assert all("SPB-OLD" not in msg and "SPB-HEADER" not in msg and "SPB-DEFER" not in msg
                   for msg in messages)
        assert row["payment_option"] is None and row["payment_due"] is None
        if entry == "defer":
            assert await state.get_state() == Registration.receipt_upload.state
    scenario(check)


def test_defer_does_not_clear_new_state_during_send(scenario, monkeypatch):
    async def check(world, state):
        await picker(world)
        later = option(world, "Оплачу позже")
        await state.set_state(Registration.receipt_upload)
        resolve = payment._resolve_requisites

        async def start_edit(*args, **kwargs):
            value = await resolve(*args, **kwargs)
            await state.set_state(Registration.confirm)
            await state.update_data(unrelated="KEEP")
            return value

        monkeypatch.setattr(payment, "_resolve_requisites", start_edit)
        await world.tap(UID, later)
        assert await state.get_state() == Registration.confirm.state
        assert (await state.get_data())["unrelated"] == "KEEP"
        assert (await db.get_user(UID))["payment_due"] is None
        assert world.bot.alerts()
    scenario(check)



def test_defer_from_current_picker_preserves_unrelated_data_and_uses_own_settings(scenario):
    async def check(world, state):
        await db.set_setting("payment_requisites" + PER_CITY_SEP + CITY, "SPB-ACCOUNT")
        await db.set_setting("payment_requisites" + PER_CITY_SEP + "tyumen", "OTHER-ACCOUNT")
        await state.update_data(unrelated="KEEP")
        await picker(world)
        assert "SPB-ACCOUNT" in world.bot.texts_to(UID)[-1]
        assert "OTHER-ACCOUNT" not in world.bot.texts_to(UID)[-1]
        later = option(world, "Оплачу позже")
        await db.set_setting("payment_requisites" + PER_CITY_SEP + "tyumen", "DIFFERENT")
        await world.tap(UID, later)
        saved = await db.get_user(UID)
        assert saved["payment_due"] == DUE and saved["payment_option"] is None
        assert "SPB-ACCOUNT" in world.bot.texts_to(UID)[-1]
        assert "DIFFERENT" not in world.bot.texts_to(UID)[-1]
        assert await state.get_state() is None
        assert (await state.get_data())["unrelated"] == "KEEP"
        await world.tap(UID, later)
        assert await db.get_user(UID) == saved
    scenario(check)


def test_old_defer_after_switch_from_paid_choice_to_free(scenario):
    async def check(world, state):
        await settings(payment_options="Обычный|3000|full\nСвободно|0|full")
        paid = await picker(world)
        free = option(world, "Свободно")
        await world.tap(UID, paid)
        assert (await db.get_user(UID))["payment_option"] == "Обычный"
        assert await state.get_state() == Registration.receipt_upload.state
        old_later = option(world, "Оплачу позже")
        await world.tap(UID, free)
        before = await db.get_user(UID)
        assert before["payment_option"] == "Свободно"
        assert await state.get_state() is None
        sent = list(world.bot.texts_to(UID))
        await world.tap(UID, old_later)
        assert world.bot.alerts()
        assert await db.get_user(UID) == before
        assert world.bot.texts_to(UID) == sent
        assert not await payment.should_offer_receipt_upload(UID)
    scenario(check)


@pytest.mark.parametrize("entry", ["defer", "details"])
@pytest.mark.parametrize("change", ["city", "deadline", "receipt"])
def test_stale_defer_cannot_write_due_after_delivery(scenario, monkeypatch, change, entry):
    async def check(world, state):
        choice = await picker(world)
        action = option(world, "Оплачу позже") if entry == "defer" else choice
        persist = payment.set_screen_due_if_current
        async def edit_before_save(*args, **kwargs):
            if change == "city":
                await db.update_user_answers(UID, {"event_city": "tyumen"}, allowed_columns=["event_city"])
            elif change == "deadline":
                await settings(payment_deadline="03.07.2027 18:00")
            else:
                await db.update_payment_status(UID, "receipt_sent", receipt_file_id="synthetic-current")
            return await persist(*args, **kwargs)
        monkeypatch.setattr(payment, "set_screen_due_if_current", edit_before_save)
        await world.tap(UID, action)
        assert "BANK-TEST" in world.bot.texts_to(UID)[-1]
        assert (await db.get_user(UID))["payment_due"] is None
    scenario(check)



@pytest.mark.parametrize("entry", ["picker", "defer"])
def test_payment_screen_with_outdated_outer_settings_snapshot(scenario, entry):
    async def check(world, state):
        later = None
        if entry == "defer":
            await picker(world)
            later = option(world, "Оплачу позже")
        sent = len(world.bot.texts_to(UID))
        async with db.settings_snapshot():
            async with db._connect() as conn:
                await conn.execute("UPDATE bot_settings SET value='NEW-ACCOUNT' WHERE key='payment_requisites'")
                await conn.commit()
            if entry == "picker":
                await payment.start_payment_step(world.bot, UID)
            else:
                await world.tap(UID, later)
        messages = world.bot.texts_to(UID)[sent:]
        assert messages or world.bot.alerts()
        assert all("BANK-TEST" not in msg for msg in messages)
        assert (await db.get_user(UID))["payment_due"] is None
    scenario(check)



@pytest.mark.parametrize("entry", ["defer", "details"])
def test_real_sqlite_other_fsm_wins_at_payment_state_write(scenario, monkeypatch, entry):
    from database.fsm_storage import SqliteStorage

    monkeypatch.setattr("tests._forum_day_world.MemoryStorage", SqliteStorage)

    async def check(world, state):
        choice = await picker(world)
        action = choice
        if entry == "defer":
            action = option(world, "Оплачу позже")
            await state.set_state(Registration.receipt_upload)
        await state.set_data({"initial": "keep"})
        other = SqliteStorage()
        lock_state = SqliteStorage.compare_and_set_state
        calls = []

        async def edit_immediately_before_compare(storage, key, expected, target):
            await other.set_state(key, Registration.confirm)
            await other.update_data(key, {"new": "kept"})
            calls.append(True)
            return await lock_state(storage, key, expected, target)

        monkeypatch.setattr(SqliteStorage, "compare_and_set_state", edit_immediately_before_compare)
        try:
            await world.tap(UID, action)
            assert calls == [True]
            assert await state.get_state() == Registration.confirm.state
            assert await state.get_data() == {"initial": "keep", "new": "kept"}
            assert (await db.get_user(UID))["payment_due"] is None
        finally:
            await other.close()
            await state.storage.close()
    scenario(check)



@pytest.mark.parametrize("entry", ["picker", "details"])
def test_failed_initial_payment_delivery_preserves_concurrent_form(scenario, monkeypatch, entry):
    from database.fsm_storage import SqliteStorage

    monkeypatch.setattr("tests._forum_day_world.MemoryStorage", SqliteStorage)

    async def check(world, state):
        if entry == "details":
            await settings(payment_options="Обычный|3000|full")
        send = RecordingBot.send_message
        failures = []

        async def open_form_and_fail_once(bot, chat_id, text, **kwargs):
            if not failures:
                assert "BANK-TEST" in text
                await state.set_state(Registration.confirm)
                await state.update_data(unrelated="KEEP")
                failures.append(True)
                raise OSError("синтетический отказ транспорта")
            return await send(bot, chat_id, text, **kwargs)

        monkeypatch.setattr(RecordingBot, "send_message", open_form_and_fail_once)
        try:
            assert await payment.start_payment_step(world.bot, UID) is None
            assert failures == [True]
            assert await state.get_state() == Registration.confirm.state
            assert await state.get_data() == {"unrelated": "KEEP"}
            assert (await db.get_user(UID))["payment_due"] is None
            assert world.bot.texts_to(UID)
        finally:
            await state.storage.close()
    scenario(check)
