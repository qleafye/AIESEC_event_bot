"""Подпись города события в полной регистрации через чат и обзоре Mini App."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from config import config
from database import db
from domain.regform import engine
from handlers import registration
from handlers.applications import admin_moderation
from handlers.reg import reg_flow, reg_steps
from handlers.states import Registration
from services.i18n import i18n, i18n_form_manual
from services.registration import reg_finalize
from tests.test_city_flow_phase71 import _FakeCallback, _FakeMessage, _callback_datas, _new_state
from tests.test_miniapp_form import client, db_path  # noqa: F401 — фикстуры
from tests.test_miniapp_routes import ADMIN_ID, BOUND_MANAGER_ID, UNREGISTERED_ID, _hdr, _seed, _set

SELECTED_CITY = "spb"
OTHER_CITY = "msk"
SELECTED_LABEL = "Петербург & <площадка>"
SELECTED_LABEL_HTML = "Петербург &amp; &lt;площадка&gt;"
RESIDENCE = "Кострома"
FORK_TEXT = "Выбери площадку из списка"
OTHER_MANAGER = 900772


class RecordingBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, *, parse_mode=None):
        self.sent.append((chat_id, text, parse_mode))


@pytest.fixture
def conference_setup(db_path, monkeypatch):
    settings = {setting: "off" for _, setting, _ in engine.REG_FLOW}
    settings.update(
        event_city_enabled="on",
        city_enabled__msk="on",
        city_enabled__spb="on",
        city_enabled__tyumen="off",
        city_label__spb=SELECTED_LABEL,
        city_fork_text=FORK_TEXT,
        event_season="Синтетический сезон",
        registration_mode="full",
        reg_q_city="on",
        full_approval="manual",
        consent_enabled="off",
        pending_notify_mode="instant",
        reg_submit_notify_mode="each",
        reg_submit_notify_format="full",
        role_caps_reg_manager="moderate_reg",
    )
    _seed(settings=settings)
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID])
    sheet_write = AsyncMock()
    monkeypatch.setattr(reg_finalize, "write_sheet_row", sheet_write)
    return sheet_write


@pytest.mark.parametrize(
    "event_type, event_name, heading",
    [
        ("conference", "NatCo 26", "Город конференции"),
        ("forum", "NatCo 26", "Город форума"),
        (None, "NatCo 26", "Город форума"),
    ],
)
def test_city_tap_review_and_new_application_card(
    client, conference_setup, event_type, event_name, heading,
):
    _set("event_name", event_name)
    if event_type is not None:
        _set("event_type", event_type)

    async def reach_summary():
        await db.add_staff(OTHER_MANAGER, "reg_manager", ADMIN_ID, city=OTHER_CITY)
        bot = RecordingBot()
        state = _new_state(UNREGISTERED_ID)
        message = _FakeMessage(UNREGISTERED_ID, "delegate")
        await registration.cmd_start(message, state, bot=bot, command=None)
        assert message.texts[-1] == FORK_TEXT
        assert _callback_datas(message.markups[-1]) == [
            f"city_pick:{OTHER_CITY}", f"city_pick:{SELECTED_CITY}",
        ]
        tap = _FakeCallback(f"city_pick:{SELECTED_CITY}", UNREGISTERED_ID, "delegate")
        tap.message = message
        await reg_flow.city_pick(tap, state)
        assert f"✅ {heading}: {SELECTED_LABEL_HTML}" in message.texts
        assert await state.get_state() == Registration.full_name.state
        message.text = "Иван Иванов"
        await reg_steps.process_full_name(message, state, bot)
        assert await state.get_state() == Registration.city.state
        message.text = RESIDENCE
        await reg_steps.process_city(message, state, bot)
        assert await state.get_state() == Registration.confirm.state
        assert f"<b>{heading}:</b> {SELECTED_LABEL_HTML}" in message.texts[-1].splitlines()
        assert f"<b>Город:</b> {RESIDENCE}" in message.texts[-1].splitlines()
        return message, state, bot

    message, state, bot = asyncio.run(reach_summary())

    response = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["forum_city"] == {"label": heading, "value": SELECTED_LABEL}
    residence_step = next(step for step in body["steps"] if step["key"] == "city")
    assert residence_step["value"] == RESIDENCE

    async def submit():
        message.text = "Всё верно"
        await reg_flow.process_confirm_ok(message, state, bot)
        return await db.get_user(UNREGISTERED_ID)

    user = asyncio.run(submit())
    assert user["status"] == "pending"
    assert (user["event_city"], user["city"]) == (SELECTED_CITY, RESIDENCE)
    cards = [(cid, text, mode) for cid, text, mode in bot.sent if text.startswith("Новая регистрация")]
    assert {cid for cid, _, _ in cards} == {ADMIN_ID, BOUND_MANAGER_ID}
    for _, card, parse_mode in cards:
        assert parse_mode == "HTML"
        assert f"{heading}: {SELECTED_LABEL_HTML}" in card.splitlines()
        assert f"🏙 Город: {RESIDENCE}" in card.splitlines()
    conference_setup.assert_awaited_once()

    callback = _FakeCallback(f"appr_full:{UNREGISTERED_ID}", BOUND_MANAGER_ID, "moderator")
    asyncio.run(admin_moderation.appr_full(callback))
    assert any(f"{heading}: {SELECTED_LABEL_HTML}" in text for text in callback.message.texts)


@pytest.mark.parametrize("event_type, heading", [
    ("conference", "Conference city"),
    ("forum", "Forum city"),
    (None, "Forum city"),
])
def test_english_city_heading_and_manual_value(client, conference_setup, event_type, heading):
    _set("delegate_lang_enabled", "on")
    if event_type is not None:
        _set("event_type", event_type)

    async def scenario():
        await db.set_user_lang(UNREGISTERED_ID, "en")
        await db.upsert_translation(
            "en", i18n.src_hash(SELECTED_LABEL), SELECTED_LABEL, "Petersburg venue",
            manual=1, origin_key="admin_edit",
        )
        await i18n_form_manual.seed()
        tap = _FakeCallback(f"city_pick:{SELECTED_CITY}", UNREGISTERED_ID, "delegate")
        tap.message = _FakeMessage(UNREGISTERED_ID)
        state = _new_state(UNREGISTERED_ID)
        bot = RecordingBot()
        await reg_flow.city_pick(tap, state)
        assert f"✅ {heading}: Petersburg venue" in tap.message.texts
        tap.message.text = "Иван Иванов"
        await reg_steps.process_full_name(tap.message, state, bot)
        tap.message.text = RESIDENCE
        await reg_steps.process_city(tap.message, state, bot)
        assert f"<b>{heading}:</b> Petersburg venue" in tap.message.texts[-1].splitlines()
        assert f"<b>City:</b> {RESIDENCE}" in tap.message.texts[-1].splitlines()

    asyncio.run(scenario())
    response = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID))
    assert response.status_code == 200, response.text
    assert response.json()["forum_city"] == {"label": heading, "value": "Petersburg venue"}


def test_single_open_conference_city_starts_without_fork(client, conference_setup):
    _set("event_type", "conference")
    _set("city_enabled__msk", "off")

    async def scenario():
        message = _FakeMessage(UNREGISTERED_ID)
        state = _new_state(UNREGISTERED_ID)
        await registration.cmd_start(message, state, bot=RecordingBot(), command=None)
        assert await state.get_state() == Registration.full_name.state
        assert (await state.get_data())["event_city"] == SELECTED_CITY
        assert all(not code.startswith("city_pick:") for kb in message.markups
                   for code in _callback_datas(kb))
        assert FORK_TEXT not in message.texts

    asyncio.run(scenario())
    response = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID))
    assert response.status_code == 200, response.text
    assert response.json()["forum_city"] == {"label": "Город конференции", "value": SELECTED_LABEL}


def test_full_card_unknown_city_never_uses_default(conference_setup):
    _set("event_type", "conference")
    user = {"telegram_id": UNREGISTERED_ID, "event_city": "legacy", "city": RESIDENCE}
    cards = asyncio.run(reg_finalize.full_application_messages_for_event(user))
    assert "Город конференции: legacy" in cards[0].splitlines()
    assert user["event_city"] == "legacy"
