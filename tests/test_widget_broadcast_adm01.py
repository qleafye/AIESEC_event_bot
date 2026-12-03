"""Подтверждение рассылки по фильтру: текст, город, статус, живое число.

Живой чат не проверяется. Письма считает поддельная сессия Bot API.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram import Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
from domain.cities import city_scope
from handlers.comms.admin_broadcasts import filter_send_now, process_broadcast
from handlers.states import Broadcast
from services.widgets.adapter import fsm_context
from services.widgets.broadcast_card import apply_card_text, perform_send, start_text_edit
from tests._dbtpl import fast_init_db
from tests.test_widget_pilot_w01 import TOKEN, RecSession, _dp, _methods, _query

MANAGER = 88001
SPB_A = 88011
SPB_B = 88012
SPB_PENDING = 88013
OTHER = 88014
LETTER = "Встреча в зале Б"
REVISED = "Встреча в зале Б, вход с 10"


def _run(coro):
    return asyncio.run(coro)


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "widget-broadcast.db")
    fast_init_db()


def _filters():
    scope = city_scope("spb")
    return [
        {"field": "status", "value": "approved"},
        {"field": "event_city", "value": scope[0], "exclude": list(scope[1])},
    ]


class Msg:
    def __init__(self, bot, text="", chat_id=MANAGER):
        self.bot = bot
        self.text = text
        self.html_text = text
        self.caption = None
        self.media_group_id = None
        self.message_id = 71
        self.chat = type("Chat", (), {"id": chat_id, "type": "private"})()
        self.from_user = type("User", (), {"id": chat_id, "username": None})()
        self.sent = []
        self.copied = None

    async def answer(self, text=None, **kwargs):
        self.sent.append(text)
        return {"text": text}

    async def send_copy(self, chat_id):
        self.copied = chat_id
        return {"ok": True}


async def _people():
    await db.set_setting("widget_pilot", "on")
    await db.set_setting("event_city_enabled", "on")
    await db.set_setting("role_reg_manager_enabled", "on")
    await db.set_setting("role_caps_reg_manager", "broadcast")
    await db.add_staff(MANAGER, "reg_manager", 1)
    async with db._connect() as conn:
        for row in (
            (SPB_A, "Аня", "approved", "spb"),
            (SPB_B, "Боря", "approved", "spb"),
            (SPB_PENDING, "Варя", "pending", "spb"),
            (OTHER, "Гена", "approved", "msk"),
        ):
            await conn.execute(
                "INSERT INTO users (telegram_id, full_name, status, event_city) VALUES (?, ?, ?, ?)",
                row,
            )
        await conn.commit()


def _letters(session):
    return [
        method for method in _methods(session, "sendMessage")
        if method.chat_id in (SPB_A, SPB_B, SPB_PENDING, OTHER)
    ]


async def _open(session):
    bot, dp = _dp(session)
    state = fsm_context(bot, MANAGER, MANAGER)
    await state.set_state(Broadcast.message)
    await state.update_data(
        target_type="list", target_users=[SPB_A, SPB_B], filters=_filters(),
    )
    await process_broadcast(Msg(bot, LETTER), state, bot)
    return bot, dp, state


def test_card_shows_text_city_status_and_waits(tmp_path):
    _ready(tmp_path)

    async def go():
        await _people()
        session = RecSession()
        _bot, _dp, state = await _open(session)
        data = await state.get_data()
        return session, data

    session, data = _run(go())
    sent = _methods(session, "sendWidget")
    assert len(sent) == 1
    body = json.loads(sent[0].chat_data)
    assert body["text"] == LETTER
    assert "Санкт-Петербург" in body["city"]
    assert body["status"] == "Одобрены"
    assert body["n"] == 2
    buttons = [b.text for row in sent[0].reply_markup.inline_keyboard for b in row]
    assert buttons == ["Отправить сейчас", "Исправить текст"]
    assert _letters(session) == []
    assert data["bc_card_ids"] == [SPB_A, SPB_B]
    assert data["bc_card_filters"][0]["value"] == "approved"


def test_revised_text_appends_a_card_and_the_old_one_does_not_send(tmp_path):
    _ready(tmp_path)

    async def go():
        await _people()
        session = RecSession()
        bot, _dp, state = await _open(session)
        edited = Msg(bot, REVISED)
        old_gen = (await state.get_data())["bc_card_gen"]
        assert await start_text_edit(Msg(bot), state, old_gen) == "ask"
        assert await state.get_state() == Broadcast.card_text.state
        assert await apply_card_text(edited, state) is True
        stale = await perform_send(Msg(bot), state, bot, old_gen)
        assert await perform_send(Msg(bot), state, bot, None) == "stale"
        return session, stale, await state.get_data()

    session, stale, data = _run(go())
    widgets = _methods(session, "sendWidget")
    assert len(widgets) == 2
    fresh = json.loads(widgets[1].chat_data)
    assert fresh["text"] == REVISED
    assert fresh["g"] != json.loads(widgets[0].chat_data)["g"]
    old_gen = json.loads(widgets[0].chat_data)["g"]
    assert widgets[0].reply_markup.inline_keyboard[0][0].callback_data == f"wb:u:{old_gen}"
    assert fresh["status"] == "Одобрены"
    assert "Санкт-Петербург" in fresh["city"]
    assert data["bc_card_filters"] == _filters()
    assert stale == "stale"
    assert data["bc_card_text"] == REVISED
    assert _letters(session) == []


def test_double_tap_sends_one_letter_to_two_approved_spb(tmp_path):
    _ready(tmp_path)

    async def go():
        await _people()
        session = RecSession()
        bot, dp, state = await _open(session)
        action = f"u:{(await state.get_data())['bc_card_gen']}"
        await dp.feed_raw_update(bot, _query(data=action, query_id="send-1", actor=MANAGER, chat_id=MANAGER))
        await dp.feed_raw_update(bot, _query(data=action, query_id="send-2", actor=MANAGER, chat_id=MANAGER))
        return session

    session = _run(go())
    letters = _letters(session)
    assert sorted(method.chat_id for method in letters) == [SPB_A, SPB_B]
    assert {method.text for method in letters} == {LETTER}
    assert [method.data for method in _methods(session, "answerWidgetQuery")] == ["ok", "sent"]


def test_changed_list_asks_again_and_empty_or_revoked_sends_nothing(tmp_path):
    _ready(tmp_path)

    async def go():
        await _people()
        session = RecSession()
        bot, _dp, state = await _open(session)
        gen = (await state.get_data())["bc_card_gen"]
        await db.set_user_status(SPB_B, "pending")
        first = await perform_send(Msg(bot), state, bot, gen)
        narrowed = list((await state.get_data())["bc_card_ids"])
        second = await perform_send(Msg(bot), state, bot, gen)
        await db.set_user_status(SPB_A, "pending")
        await state.update_data(bc_card_sent_gen=None, bc_card_ids=[SPB_A])
        await perform_send(Msg(bot), state, bot, gen)
        empty = await perform_send(Msg(bot), state, bot, gen)
        await state.update_data(bc_card_sent_gen=None, bc_card_ids=[SPB_A, SPB_B])
        await db.set_user_status(SPB_A, "approved")
        await db.set_user_status(SPB_B, "approved")
        await db.remove_staff(MANAGER, "reg_manager")
        denied = await perform_send(Msg(bot), state, bot, gen)
        return session, first, narrowed, second, empty, denied

    session, first, narrowed, second, empty, denied = _run(go())
    assert first == "refresh"
    assert narrowed == [SPB_A]
    assert second == "ok"
    assert empty == "empty"
    assert denied == "deny"
    letters = _letters(session)
    assert [method.chat_id for method in letters] == [SPB_A]
    assert letters[0].text == LETTER
    assert SPB_PENDING not in [method.chat_id for method in letters]
    assert OTHER not in [method.chat_id for method in letters]


def test_pilot_off_keeps_the_ordinary_confirmation(tmp_path):
    _ready(tmp_path)

    async def go():
        session = RecSession()
        bot = Bot(token=TOKEN, session=session)
        storage = MemoryStorage()
        state = FSMContext(
            storage=storage,
            key=StorageKey(bot_id=bot.id, chat_id=MANAGER, user_id=MANAGER),
        )
        await state.set_state(Broadcast.message)
        await state.update_data(
            target_type="list", target_users=[SPB_A], filters=_filters(),
        )
        message = Msg(bot, LETTER)
        await process_broadcast(message, state, bot)
        return session, message

    session, message = _run(go())
    assert _methods(session, "sendWidget") == []
    notices = _methods(session, "sendMessage")
    assert any("Отправить это" in (method.text or "") for method in notices)
    assert message.copied == MANAGER

def test_empty_filter_reaches_card_and_send_is_inert(tmp_path):
    _ready(tmp_path)

    async def go():
        await _people()
        await db.set_user_status(SPB_A, "pending")
        await db.set_user_status(SPB_B, "pending")
        session = RecSession()
        bot, _dispatcher = _dp(session)
        state = fsm_context(bot, MANAGER, MANAGER)
        await state.update_data(filters=_filters())
        message = Msg(bot, LETTER)
        cb = SimpleNamespace(message=message, from_user=message.from_user, answer=AsyncMock())
        await filter_send_now(cb, state)
        assert await state.get_state() == Broadcast.message.state
        await process_broadcast(message, state, bot)
        card, = _methods(session, "sendWidget")
        gen = json.loads(card.chat_data)["g"]
        assert json.loads(card.chat_data)["n"] == 0
        assert await perform_send(message, state, bot, gen) == "empty"
        assert not _letters(session)

    _run(go())


def test_complete_long_broadcast_is_visible_before_send(tmp_path):
    _ready(tmp_path)

    async def go():
        await _people()
        session = RecSession()
        bot, _dp, state = await _open(session)
        gen = (await state.get_data())["bc_card_gen"]
        await start_text_edit(Msg(bot), state, gen)
        message = Msg(bot, "Буква < " * 300 + "КОНЕЦ")
        await apply_card_text(message, state)
        card = _methods(session, "sendWidget")[-1]
        assert "Буква &lt; " * 300 + "КОНЕЦ" in card.html
        assert len(card.chat_data.encode()) <= 1024
        assert not _letters(session)

    _run(go())
