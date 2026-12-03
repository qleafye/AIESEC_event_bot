"""W02: сводка пилота правит только имя и не заводит вторую заявку со старой карточки.

Живой чат не проверяется. Отправка виджета — через поддельную сессию Bot API.
"""
from __future__ import annotations

import asyncio
import json

from aiogram import Bot, Dispatcher
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
from handlers.reg.reg_summary import show_summary
from handlers.states import Registration
from services.widgets.adapter import fsm_context, install_widget_updates
from services.widgets.api import HTML_MAX_BYTES, HTML_ZLIB_MAX_BYTES, html_sizes
from services.widgets.router import summary_name_message
from services.widgets.summary import (
    ACTION_NAME,
    ALREADY_SENT,
    NAME_ASK,
    SUMMARY_HTML,
    apply_name_text,
    apply_submit,
    pack_rows,
    send_summary_card,
)
from tests._dbtpl import fast_init_db
from tests.test_widget_pilot_w01 import TOKEN, RecSession, _methods, _query

ACTOR = 4242


def _run(coro):
    return asyncio.run(coro)


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "widget-summary.db")
    fast_init_db()


class Msg:
    def __init__(self, bot, text="", chat_type="private"):
        self.bot = bot
        self.text = text
        self.chat = type("Chat", (), {"id": ACTOR, "type": chat_type})()
        self.from_user = type("User", (), {"id": ACTOR, "username": None})()
        self.sent = []

    async def answer(self, text=None, **kwargs):
        self.sent.append((text, kwargs))
        return {"text": text}


def _state(bot):
    storage = MemoryStorage()
    return FSMContext(
        storage=storage,
        key=StorageKey(bot_id=bot.id, chat_id=ACTOR, user_id=ACTOR),
    ), storage


async def _draft(answers: dict, surface: str = "bot"):
    await db.upsert_reg_draft(
        ACTOR, kind="new", event_city=answers.get("event_city"),
        patch=answers, source="bot", active_surface=surface,
    )


def test_summary_html_groups_labeled_answers_and_fits():
    raw, packed = html_sizes(SUMMARY_HTML)
    assert raw <= HTML_MAX_BYTES
    assert packed <= HTML_ZLIB_MAX_BYTES
    assert "Исправить имя" in SUMMARY_HTML
    assert "W.request(code)" in SUMMARY_HTML
    payload = pack_rows([
        ("ФИО", "Иван Иванов"),
        ("Email", "ivan@example.com"),
        ("Резюме", "прикреплено файлом"),
        ("Длинное", "я" * 5000),
    ])
    parsed = json.loads(payload)
    labels = [row[0] for row in parsed["rows"]]
    assert "ФИО" in labels and "Email" in labels and "Резюме" in labels
    assert len(payload.encode("utf-8")) <= 1024


def test_pilot_off_keeps_the_text_summary(tmp_path):
    _ready(tmp_path)

    async def go():
        bot = Bot(token=TOKEN, session=RecSession())
        state, _storage = _state(bot)
        message = Msg(bot)
        await show_summary(message, state, {"full_name": "Иван Иванов", "email": "ivan@example.com"})
        return message, state, bot.session

    message, state, session = _run(go())
    assert _methods(session, "sendWidget") == []
    assert message.sent and "Иван Иванов" in message.sent[0][0]
    assert "ivan@example.com" in message.sent[0][0]
    assert _run(state.get_state()) == Registration.confirm.state


def test_short_form_shows_the_card_and_does_not_submit(tmp_path):
    """ФИО введено, других вопросов нет, виджеты включены: карточка есть, заявки ещё нет."""
    _ready(tmp_path)

    async def go():
        await db.set_setting("widget_pilot", "on")
        await db.set_setting("registration_mode", "short")
        session = RecSession()
        bot = Bot(token=TOKEN, session=session)
        state, _storage = _state(bot)
        await state.set_state(Registration.full_name)
        await state.update_data(participant_type="short")
        from handlers.reg.reg_steps import process_full_name

        await process_full_name(Msg(bot, text="Иванов Иван"), state, bot)
        return session, await state.get_state(), await db.get_user(ACTOR), await db.get_reg_draft(ACTOR)

    session, fsm, user, draft = _run(go())
    sent = _methods(session, "sendWidget")
    assert len(sent) == 1
    assert "Иванов Иван" in sent[0].chat_data
    buttons = [button.text for row in sent[0].reply_markup.inline_keyboard for button in row]
    assert buttons == ["Исправить имя", "Отправить заявку", "Проверить все ответы"]
    assert user is None
    assert draft is not None
    assert (draft.get("answers") or {}).get("full_name") == "Иванов Иван"
    assert fsm == Registration.confirm.state


def test_pilot_card_shows_name_and_other_answers(tmp_path):
    _ready(tmp_path)

    async def go():
        await db.set_setting("widget_pilot", "on")
        session = RecSession()
        bot = Bot(token=TOKEN, session=session)
        state, _storage = _state(bot)
        data = {
            "full_name": "Иван Иванов",
            "email": "ivan@example.com",
            "resume_file_id": "FILE",
        }
        await send_summary_card(Msg(bot), state, data)
        return session

    session = _run(go())
    sent = _methods(session, "sendWidget")
    assert len(sent) == 1
    body = sent[0].chat_data
    assert "Иван Иванов" in body
    assert "ivan@example.com" in body
    assert "прикреплено файлом" in body
    assert sent[0].allow_queries is True
    buttons = [b.text for row in sent[0].reply_markup.inline_keyboard for b in row]
    assert buttons == ["Исправить имя", "Отправить заявку", "Проверить все ответы"]


def test_name_edit_changes_only_the_name_and_appends_a_new_card(tmp_path):
    _ready(tmp_path)

    async def go():
        await db.set_setting("widget_pilot", "on")
        session = RecSession()
        bot = Bot(token=TOKEN, session=session)
        state, _storage = _state(bot)
        answers = {
            "full_name": "Иван Иванов",
            "email": "ivan@example.com",
            "resume_file_id": "FILE",
            "event_city": "spb",
        }
        await _draft(answers)
        await state.set_data(dict(answers))
        await send_summary_card(Msg(bot), state, answers)
        await state.set_state(Registration.summary_name)
        short = Msg(bot, text="Анна")
        assert await apply_name_text(short, state) is False
        assert await state.get_state() == Registration.summary_name.state
        still = await db.get_reg_draft(ACTOR)
        assert still["answers"]["full_name"] == "Иван Иванов"
        renamed = Msg(bot, text="Мария Петрова")
        assert await apply_name_text(renamed, state) is True
        draft = await db.get_reg_draft(ACTOR)
        return session, draft, short

    session, draft, short = _run(go())
    assert any("фамилию и имя" in text for text, _kw in short.sent)
    assert draft["answers"]["full_name"] == "Мария Петрова"
    assert draft["answers"]["email"] == "ivan@example.com"
    assert draft["answers"]["resume_file_id"] == "FILE"
    assert draft["event_city"] == "spb"
    widgets = _methods(session, "sendWidget")
    assert len(widgets) == 2
    assert "Иван Иванов" in widgets[0].chat_data
    assert "Мария Петрова" in widgets[1].chat_data
    assert "ivan@example.com" in widgets[1].chat_data
    assert _methods(session, "editMessageWidgetData") == []


def test_old_card_submit_does_not_duplicate_or_restore_the_name(tmp_path, monkeypatch):
    _ready(tmp_path)
    monkeypatch.setattr(config, "GOOGLE_SHEET_ID", "")
    monkeypatch.setattr(config, "GOOGLE_CREDENTIALS_FILE", "")

    async def _noop(*_a, **_k):
        return None

    from handlers import registration as reg_mod
    monkeypatch.setattr(reg_mod, "post_finalize", _noop)
    monkeypatch.setattr(reg_mod, "get_main_menu_kb", _noop)

    async def go():
        await db.set_setting("widget_pilot", "on")
        await db.set_setting("registration_mode", "full")
        await db.set_setting("full_approval", "manual")
        session = RecSession()
        bot = Bot(token=TOKEN, session=session)
        state, _storage = _state(bot)
        answers = {
            "full_name": "Иван Иванов",
            "email": "ivan@example.com",
            "resume_file_id": "FILE",
        }
        await _draft(answers)
        await state.set_data(dict(answers))
        message = Msg(bot, text="Мария Петрова")
        await apply_name_text(message, state)
        first = await apply_submit(message, state, bot)
        user = await db.get_user(ACTOR)
        second_message = Msg(bot)
        second = await apply_submit(second_message, state, bot)
        again = await db.get_user(ACTOR)
        stale = Msg(bot, text="Иван Иванов")
        await state.set_state(Registration.summary_name)
        renamed = await apply_name_text(stale, state)
        after = await db.get_user(ACTOR)
        leftover = await db.get_reg_draft(ACTOR)
        return first, second, user, again, second_message, renamed, after, leftover, stale

    first, second, user, again, second_message, renamed, after, leftover, stale = _run(go())
    assert first == "sent" and second == "sent"
    assert user["full_name"] == "Мария Петрова"
    assert user["email"] == "ivan@example.com"
    assert again["full_name"] == "Мария Петрова"
    assert again["email"] == "ivan@example.com"
    assert any(text == ALREADY_SENT for text, _kw in second_message.sent)
    assert renamed is False
    assert leftover is None
    assert after["full_name"] == "Мария Петрова"
    assert any(text == ALREADY_SENT for text, _kw in stale.sent)


def test_open_mini_app_blocks_the_name_edit(tmp_path):
    _ready(tmp_path)

    async def go():
        await db.set_setting("widget_pilot", "on")
        bot = Bot(token=TOKEN, session=RecSession())
        state, _storage = _state(bot)
        answers = {"full_name": "Иван Иванов", "email": "ivan@example.com"}
        await _draft(answers, surface="app")
        await state.set_data(dict(answers))
        message = Msg(bot, text="Мария Петрова")
        changed = await apply_name_text(message, state)
        draft = await db.get_reg_draft(ACTOR)
        return changed, draft, message

    changed, draft, message = _run(go())
    assert changed is False
    assert draft["answers"]["full_name"] == "Иван Иванов"
    assert draft["answers"]["email"] == "ivan@example.com"
    assert message.sent


def test_cancel_word_is_not_eaten_by_the_name_step():
    async def go():
        bot = Bot(token=TOKEN, session=RecSession())
        state, _storage = _state(bot)
        await state.set_state(Registration.summary_name)
        await summary_name_message(Msg(bot, text="Отмена"), state)

    try:
        _run(go())
    except SkipHandler:
        return
    raise AssertionError("«Отмена» должна дойти до обычной отмены анкеты")


def test_widget_query_asks_for_the_name_instead_of_the_probe(tmp_path):
    _ready(tmp_path)

    async def go():
        session = RecSession()
        bot = Bot(token=TOKEN, session=session)
        dp = Dispatcher(storage=MemoryStorage())
        install_widget_updates(dp)
        state = fsm_context(bot, ACTOR, ACTOR)
        await state.update_data(full_name="Иван Иванов", email="ivan@example.com")
        await dp.feed_raw_update(bot, _query(data=ACTION_NAME, query_id="name-1"))
        left = await state.get_state()
        return session, left

    session, left = _run(go())
    answers = _methods(session, "answerWidgetQuery")
    assert [m.data for m in answers] == ["ask"]
    sent = _methods(session, "sendMessage")
    assert sent and NAME_ASK in (sent[0].text or "")
    assert left == Registration.summary_name.state
