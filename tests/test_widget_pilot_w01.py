"""W01: widget_query доходит до диспетчера на aiogram без этого типа апдейта.

Живой чат здесь не проверяется. Тест кормит сырой апдейт в тот же Dispatcher,
который стоит перед start_polling, и смотрит ответ и обновление состояния.
"""
from __future__ import annotations

import asyncio
import json
import warnings
from pathlib import Path

import aiogram
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message, Update

from config import config
from database import db
from services.widgets.adapter import (
    install_widget_updates,
    polling_allowed_updates,
    widget_query_dict,
)
from services.widgets.api import PROBE_ACTION, PROBE_HTML, html_sizes, utf8_len
from services.widgets.api import HTML_MAX_BYTES, HTML_ZLIB_MAX_BYTES
from services.widgets.cards import create_card, read_state
from services.widgets.probe import draft_answers
from services.widgets.router import widget_command, widget_fallback
from tests._dbtpl import fast_init_db

TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
ACTOR = 4242


def _run(coro):
    return asyncio.run(coro)


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "widget.db")
    fast_init_db()


class RecSession(BaseSession):
    def __init__(self, *, reject_widget=False):
        super().__init__()
        self.calls = []
        self.reject_widget = reject_widget
        self._n = 70

    async def close(self):
        return None

    async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536,
                              raise_for_status=True):
        if False:
            yield b""

    async def make_request(self, bot, method, timeout=None):
        name = method.__api_method__
        if name == "sendWidget" and self.reject_widget:
            raise TelegramBadRequest(method=method, message="WIDGET_UNSUPPORTED")
        self.calls.append(method)
        if name in ("sendWidget", "sendMessage"):
            self._n += 1
            return Message.model_validate({
                "message_id": self._n,
                "date": 1700000000,
                "chat": {"id": method.chat_id, "type": "private", "first_name": "A"},
                "text": "ok",
            })
        return True


def _bot(session=None):
    return Bot(token=TOKEN, session=session or RecSession())


def _widget_router() -> Router:
    fresh = Router(name="widget_pilot_test")
    fresh.message.register(widget_command, Command("widget"))
    fresh.callback_query.register(widget_fallback, F.data == "wp:t")
    return fresh


def _dp(session=None):
    bot = _bot(session)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(_widget_router())
    install_widget_updates(dp)
    return bot, dp


def _query(data="t", query_id="q1", actor=ACTOR, chat_id=ACTOR, message_id=7, chat_type="private"):
    return {
        "update_id": 1,
        "widget_query": {
            "id": query_id,
            "from": {"id": actor, "is_bot": False, "first_name": "A"},
            "chat": {"id": chat_id, "type": chat_type, "first_name": "A"},
            "message_id": message_id,
            "chat_instance": "inst",
            "type": {"type": "data"},
            "data": data,
        },
    }


def _methods(session, name):
    return [m for m in session.calls if m.__api_method__ == name]


async def _seed_draft(telegram_id=ACTOR):
    async with db._connect() as conn:
        await conn.execute(
            "INSERT INTO reg_drafts (telegram_id, kind, answers, meta, version, "
            "updated_by, updated_at, created_at) VALUES (?, 'new', ?, '{}', 1, "
            "'bot', '2026-01-01 00:00:00', '2026-01-01 00:00:00')",
            (telegram_id, json.dumps({"full_name": "Иван"}, ensure_ascii=False)),
        )
        await conn.commit()


def test_html_and_action_fit_telegram_limits():
    raw, packed = html_sizes(PROBE_HTML)
    assert 0 < raw <= HTML_MAX_BYTES
    assert packed <= HTML_ZLIB_MAX_BYTES
    assert 1 <= utf8_len(PROBE_ACTION) <= 64
    assert "W.request('t')" in PROBE_HTML
    assert "widget_query" not in Update.model_fields
    assert aiogram.__version__.split(".")[0] == "3"


def test_setting_defaults_off_and_sits_on_system_screen():
    from domain.settings.schema import SETTINGS_SCHEMA
    from handlers.settings.admin_settings import _SYSTEM_FIELD_ORDER

    entry = SETTINGS_SCHEMA["widget_pilot"]
    assert entry["default"] == "off"
    assert entry["option_labels"]["on"] == "Включены"
    assert "widget_pilot" in _SYSTEM_FIELD_ORDER


def test_polling_list_adds_widget_query_without_a_second_poller():
    bot, dp = _dp()
    assert "widget_query" not in dp.resolve_used_update_types()
    allowed = polling_allowed_updates(dp)
    assert "widget_query" in allowed
    assert "message" in allowed
    assert "callback_query" in allowed
    main = Path("main.py").read_text(encoding="utf-8")
    assert main.count("start_polling(") == 1
    assert "allowed_updates=polling_allowed_updates(dp)" in main
    del bot


def test_raw_widget_query_is_answered_and_state_comes_from_server(tmp_path):
    _ready(tmp_path)

    async def go():
        await _seed_draft()
        await db.set_setting("widget_pilot", "on")
        await create_card(ACTOR, 7)
        session = RecSession()
        bot, dp = _dp(session)
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            await dp.feed_raw_update(bot, _query())
            await dp.feed_raw_update(bot, _query(query_id="q1", data="t"))
        await dp.feed_raw_update(bot, _query(query_id="q2"))
        return session

    session = _run(go())
    answers = _methods(session, "answerWidgetQuery")
    edits = _methods(session, "editMessageWidgetData")
    assert [m.data for m in answers] == ["1", "1", "2"]
    assert [m.chat_data for m in edits] == ['{"n":1}', '{"n":1}', '{"n":2}']
    assert all(m.chat_id == ACTOR and m.message_id == 7 for m in edits)
    state = _run(read_state(ACTOR, 7))
    assert state["n"] == 2
    assert "4242" not in state["q"]
    assert _run(draft_answers(ACTOR)) == {"full_name": "Иван"}


def test_pilot_off_keeps_draft_and_does_not_edit(tmp_path):
    _ready(tmp_path)

    async def go():
        await _seed_draft()
        await create_card(ACTOR, 7)
        session = RecSession()
        bot, dp = _dp(session)
        await dp.feed_raw_update(bot, _query())
        return session

    session = _run(go())
    assert _methods(session, "answerWidgetQuery")[0].data == "off"
    assert _methods(session, "editMessageWidgetData") == []
    assert _run(read_state(ACTOR, 7))["n"] == 0
    assert _run(draft_answers(ACTOR)) == {"full_name": "Иван"}


def test_foreign_identity_and_unknown_card_do_not_write(tmp_path):
    _ready(tmp_path)

    async def go():
        await db.set_setting("widget_pilot", "on")
        await create_card(ACTOR, 7)
        session = RecSession()
        bot, dp = _dp(session)
        await dp.feed_raw_update(bot, _query(actor=99, chat_id=ACTOR))
        await dp.feed_raw_update(bot, _query(data="t:999", query_id="q9"))
        await dp.feed_raw_update(bot, _query(message_id=8, query_id="q8"))
        await dp.feed_raw_update(bot, _query(chat_type="group", query_id="qg"))
        return session

    session = _run(go())
    assert _methods(session, "editMessageWidgetData") == []
    assert [m.data for m in _methods(session, "answerWidgetQuery")] == [
        "deny", "bad", "miss", "deny",
    ]
    assert _run(read_state(ACTOR, 7))["n"] == 0
    assert _run(read_state(ACTOR, 8)) is None


def test_command_off_keeps_fsm_and_skips_widget(tmp_path):
    _ready(tmp_path)

    async def go():
        await _seed_draft()
        session = RecSession()
        bot, dp = _dp(session)
        other = Router()
        caught = []

        @other.message()
        async def catch_all(message):
            caught.append(message.text)

        dp.include_router(other)
        ctx = FSMContext(
            storage=dp.storage,
            key=StorageKey(bot_id=bot.id, chat_id=ACTOR, user_id=ACTOR),
        )
        await ctx.set_state("reg:name")
        await dp.feed_raw_update(bot, {
            "update_id": 2,
            "message": {
                "message_id": 3,
                "date": 1700000000,
                "chat": {"id": ACTOR, "type": "private", "first_name": "A"},
                "from": {"id": ACTOR, "is_bot": False, "first_name": "A"},
                "text": "/widget",
                "entities": [{"type": "bot_command", "offset": 0, "length": 7}],
            },
        })
        return session, caught, await ctx.get_state()

    session, caught, state = _run(go())
    assert caught == []
    assert state == "reg:name"
    assert _methods(session, "sendWidget") == []
    sent = _methods(session, "sendMessage")
    assert sent and "выключены" in sent[0].text
    assert _run(draft_answers(ACTOR)) == {"full_name": "Иван"}


def test_command_on_sends_widget_and_fallback_button(tmp_path):
    _ready(tmp_path)

    async def go():
        await db.set_setting("widget_pilot", "on")
        session = RecSession()
        bot, dp = _dp(session)
        await dp.feed_raw_update(bot, {
            "update_id": 4,
            "message": {
                "message_id": 4,
                "date": 1700000000,
                "chat": {"id": ACTOR, "type": "private", "first_name": "A"},
                "from": {"id": ACTOR, "is_bot": False, "first_name": "A"},
                "text": "/widget",
                "entities": [{"type": "bot_command", "offset": 0, "length": 7}],
            },
        })
        return session

    session = _run(go())
    sent = _methods(session, "sendWidget")
    assert len(sent) == 1
    assert sent[0].allow_queries is True
    assert sent[0].chat_data == '{"n":0}'
    assert sent[0].caption and "кнопку" in sent[0].caption
    button = sent[0].reply_markup.inline_keyboard[0][0]
    assert button.callback_data == "wp:t"
    assert _run(read_state(ACTOR, session._n))["n"] == 0


def test_widget_api_rejection_keeps_the_plain_button(tmp_path):
    _ready(tmp_path)

    async def go():
        await db.set_setting("widget_pilot", "on")
        session = RecSession(reject_widget=True)
        bot, dp = _dp(session)
        await dp.feed_raw_update(bot, {
            "update_id": 5,
            "message": {
                "message_id": 5,
                "date": 1700000000,
                "chat": {"id": ACTOR, "type": "private", "first_name": "A"},
                "from": {"id": ACTOR, "is_bot": False, "first_name": "A"},
                "text": "/widget",
                "entities": [{"type": "bot_command", "offset": 0, "length": 7}],
            },
        })
        return session

    session = _run(go())
    assert _methods(session, "sendWidget") == []
    sent = _methods(session, "sendMessage")
    assert sent and sent[0].reply_markup.inline_keyboard[0][0].callback_data == "wp:t"
    assert _run(read_state(ACTOR, session._n))["n"] == 0


def test_fallback_button_uses_the_same_counter(tmp_path):
    _ready(tmp_path)

    async def go():
        await db.set_setting("widget_pilot", "on")
        await create_card(ACTOR, 7)
        session = RecSession()
        bot, dp = _dp(session)
        payload = {
            "update_id": 6,
            "callback_query": {
                "id": "cb1",
                "from": {"id": ACTOR, "is_bot": False, "first_name": "A"},
                "chat_instance": "inst",
                "data": "wp:t",
                "message": {
                    "message_id": 7,
                    "date": 1700000000,
                    "chat": {"id": ACTOR, "type": "private", "first_name": "A"},
                    "text": "cap",
                },
            },
        }
        await dp.feed_raw_update(bot, payload)
        payload["update_id"] = 7
        await dp.feed_raw_update(bot, payload)
        payload["update_id"] = 8
        payload["callback_query"]["id"] = "cb2"
        await dp.feed_raw_update(bot, payload)
        return session

    session = _run(go())
    answers = _methods(session, "answerCallbackQuery")
    edits = _methods(session, "editMessageWidgetData")
    assert [m.text for m in answers] == ["Нажатий: 1", "Нажатий: 1", "Нажатий: 2"]
    assert [m.chat_data for m in edits] == ['{"n":1}', '{"n":1}', '{"n":2}']


def test_group_command_does_not_send_a_widget(tmp_path):
    _ready(tmp_path)

    async def go():
        await db.set_setting("widget_pilot", "on")
        session = RecSession()
        bot, dp = _dp(session)
        await dp.feed_raw_update(bot, {
            "update_id": 9,
            "message": {
                "message_id": 9,
                "date": 1700000000,
                "chat": {"id": -100, "type": "supergroup", "title": "Org"},
                "from": {"id": ACTOR, "is_bot": False, "first_name": "A"},
                "text": "/widget",
                "entities": [{"type": "bot_command", "offset": 0, "length": 7}],
            },
        })
        return session

    session = _run(go())
    assert _methods(session, "sendWidget") == []
    assert "личном чате" in _methods(session, "sendMessage")[0].text


def test_ordinary_message_still_reaches_its_handler():
    seen = []
    bot, dp = _dp()
    tail = Router()

    @tail.message()
    async def remember(message):
        seen.append(message.text)

    dp.include_router(tail)

    async def go():
        await dp.feed_raw_update(bot, {
            "update_id": 10,
            "message": {
                "message_id": 10,
                "date": 1700000000,
                "chat": {"id": ACTOR, "type": "private", "first_name": "A"},
                "from": {"id": ACTOR, "is_bot": False, "first_name": "A"},
                "text": "привет",
            },
        })

    _run(go())
    assert seen == ["привет"]
    parsed = Update.model_validate(_query())
    assert widget_query_dict(parsed)["data"] == "t"
