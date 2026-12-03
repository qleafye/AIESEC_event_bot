"""Карточка программы: время, залы города делегата, то же сообщение, учебные часы.

Живой чат не проверяется. Отправка виджета — через поддельную сессию Bot API.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from unittest.mock import patch

from aiogram import Bot

from config import config
from database import db
from handlers.user_actions import show_program
from services.widgets.adapter import install_widget_updates
from services.widgets.api import HTML_MAX_BYTES, HTML_ZLIB_MAX_BYTES, html_sizes
from services.widgets.cards import read_state
from services.widgets.program_card import (
    PROGRAM_HTML,
    focus_from_days,
    load_focus,
    open_full_program,
    parse_demo_clock,
    perform_program,
    program_action,
    send_program_card,
)
from tests._dbtpl import fast_init_db
from tests.test_widget_pilot_w01 import TOKEN, RecSession, _dp, _methods, _query

ACTOR = 4242
DAY = "2026-10-30"


def _run(coro):
    return asyncio.run(coro)


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "widget-program.db")
    fast_init_db()


class Msg:
    def __init__(self, bot, chat_type="private"):
        self.bot = bot
        self.chat = type("Chat", (), {"id": ACTOR, "type": chat_type})()
        self.from_user = type("User", (), {"id": ACTOR, "username": None})()
        self.sent = []
        self.photos = []

    async def answer(self, text=None, **kwargs):
        self.sent.append((text, kwargs))
        return {"text": text}

    async def answer_photo(self, photo=None, **kwargs):
        self.photos.append((photo, kwargs))
        return {"photo": photo}


def _day(sessions):
    return [{"day": DAY, "slots": [{"sessions": sessions}]}]


def _session(start, end, title, hall):
    return {"start_time": start, "end_time": end, "title": title, "hall_name": hall}


def test_card_uses_theme_switch_and_fits():
    raw, packed = html_sizes(PROGRAM_HTML)
    assert raw <= HTML_MAX_BYTES
    assert packed <= HTML_ZLIB_MAX_BYTES
    assert "var(--tg-theme-button-color)" in PROGRAM_HTML
    assert "W.request(code)" in PROGRAM_HTML
    assert program_action("d") == "d"
    assert program_action("wg:p") == "p"
    assert program_action("t") is None
    assert parse_demo_clock("2026-10-30 11:40") == datetime(2026, 10, 30, 11, 40)
    assert parse_demo_clock("30.10.2026 11:40") == datetime(2026, 10, 30, 11, 40)
    assert parse_demo_clock("завтра") is None
    assert parse_demo_clock("") is None


def test_focus_names_break_before_after_and_both_halls():
    halls = [
        _session("10:00", "11:00", "Утро", "Б"),
        _session("11:00", "12:30", "Сейчас Б", "Б"),
        _session("11:15", "12:00", "Сейчас А", "А"),
        _session("14:00", "15:00", "Дальше Б", "Б"),
        _session("14:00", "15:00", "Дальше А", "А"),
    ]
    days = _day(halls)
    before = focus_from_days(days, DAY, "09:00", "c", "")
    assert before["status"] == "before" and before["rows"] == []
    during = focus_from_days(days, DAY, "11:20", "c", "")
    assert during["status"] == "now"
    assert [row[1] for row in during["rows"]] == ["Сейчас Б", "Сейчас А"]
    assert [row[2] for row in during["rows"]] == ["Б", "А"]
    ended = focus_from_days(_day([_session("11:00", "11:20", "Ровно", "Б")]), DAY, "11:20", "c", "")
    assert ended["rows"] == []
    gap = focus_from_days(days, DAY, "13:00", "c", "")
    assert gap["status"] == "break" and gap["rows"] == []
    later = focus_from_days(days, DAY, "13:00", "d", "")
    assert [row[1] for row in later["rows"]] == ["Дальше Б", "Дальше А"]
    assert later["mode"] == "d"
    while_running = focus_from_days(days, DAY, "11:20", "d", "")
    assert [row[1] for row in while_running["rows"]] == ["Дальше Б", "Дальше А"]
    after = focus_from_days(days, DAY, "18:00", "c", "")
    assert after["status"] == "after" and after["rows"] == []
    assert focus_from_days([], DAY, "11:20", "c", "")["status"] == "empty"


async def _person(city="spb"):
    await db.set_setting("event_city_enabled", "on")
    await db.set_setting("widget_pilot", "on")
    async with db._connect() as conn:
        await conn.execute(
            "INSERT INTO users (telegram_id, full_name, status, event_city) VALUES (?, ?, ?, ?)",
            (ACTOR, "Анна", "approved", city),
        )
        await conn.commit()


async def _forum():
    hall_b = await db.create_program_hall("spb", "Б")
    hall_a = await db.create_program_hall("spb", "А")
    other = await db.create_program_hall("tyumen", "Чужой")
    await db.create_program_session("spb", DAY, "10:00", "11:00", "Утро", hall_id=hall_b)
    await db.create_program_session("spb", DAY, "11:00", "12:30", "Сейчас Б", hall_id=hall_b)
    await db.create_program_session("spb", DAY, "11:00", "12:30", "Сейчас А", hall_id=hall_a)
    await db.create_program_session("spb", DAY, "14:00", "15:00", "Дальше Б", hall_id=hall_b)
    await db.create_program_session("spb", DAY, "14:00", "15:00", "Дальше А", hall_id=hall_a)
    await db.create_program_session("tyumen", DAY, "11:00", "12:30", "Чужой город", hall_id=other)


async def _days():
    async with db._connect() as conn:
        async with conn.execute("SELECT DISTINCT day FROM program_sessions ORDER BY day") as cursor:
            return [row[0] for row in await cursor.fetchall()]


def test_delegate_sees_own_halls_and_demo_clock_keeps_forum_dates(tmp_path):
    _ready(tmp_path)

    async def go():
        await _person()
        await _forum()
        await db.set_setting("widget_demo_clock", "2026-12-04 11:40")
        moved = await load_focus(ACTOR, "c")
        await db.set_setting("widget_demo_clock", "2026-10-30 11:40")
        session = RecSession()
        bot = Bot(token=TOKEN, session=session)
        await send_program_card(Msg(bot))
        await perform_program(
            "d", bot=bot, chat_id=ACTOR, actor_id=ACTOR, message_id=71, message=Msg(bot),
        )
        return session, moved, await _days()

    session, moved, days = _run(go())
    assert moved["demo"] == "Учебное время: 04.12.2026 11:40"
    assert moved["status"] == "after"
    assert "Сейчас Б" not in json.dumps(moved["rows"], ensure_ascii=False)
    assert days == [DAY]
    sent = _methods(session, "sendWidget")
    edits = _methods(session, "editMessageWidgetData")
    assert len(sent) == 1 and len(edits) == 1
    assert edits[0].message_id == 71
    now = json.loads(sent[0].chat_data)
    nxt = json.loads(edits[0].chat_data)
    assert now["demo"] == "Учебное время: 30.10.2026 11:40"
    assert [row[1] for row in now["rows"]] == ["Сейчас Б", "Сейчас А"]
    assert "Чужой город" not in sent[0].chat_data
    assert [row[1] for row in nxt["rows"]] == ["Дальше Б", "Дальше А"]
    assert nxt["mode"] == "d"
    buttons = [b.text for row in sent[0].reply_markup.inline_keyboard for b in row]
    assert buttons == ["Сейчас", "Дальше", "Вся программа"]


def test_time_cases_and_switched_off_program(tmp_path):
    _ready(tmp_path)

    async def frozen(_city):
        return datetime(2026, 10, 30, 9, 0)

    async def go():
        await _person()
        await _forum()
        await db.set_setting("widget_demo_clock", "завтра")
        with patch("services.infra.timeutil.city_now", frozen):
            ignored = await load_focus(ACTOR, "c")
        await db.set_setting("widget_demo_clock", "2026-10-30 09:00")
        before = await load_focus(ACTOR, "c")
        await db.set_setting("widget_demo_clock", "2026-10-30 13:00")
        gap = await load_focus(ACTOR, "c")
        await db.set_setting("widget_demo_clock", "2026-10-30 18:00")
        after = await load_focus(ACTOR, "c")
        await db.set_setting("menu_program", "off")
        await db.set_setting("widget_demo_clock", "2026-10-30 11:40")
        hidden = await load_focus(ACTOR, "c")
        return ignored, before, gap, after, hidden, await _days()

    ignored, before, gap, after, hidden, days = _run(go())
    assert ignored["demo"] == "" and ignored["status"] == "before"
    assert before["status"] == "before" and before["rows"] == []
    assert gap["status"] == "break"
    assert after["status"] == "after"
    assert hidden["status"] == "off" and hidden["rows"] == []
    assert "Чужой город" not in json.dumps(hidden, ensure_ascii=False)
    assert days == [DAY]


def test_no_published_sessions_is_not_the_switched_off_phrase(tmp_path):
    _ready(tmp_path)

    async def go():
        await _person()
        await db.set_setting("widget_demo_clock", "2026-10-30 11:40")
        return await load_focus(ACTOR, "c")

    view = _run(go())
    assert view["status"] == "empty"
    assert view["rows"] == []


def test_switch_from_widget_query_edits_the_same_message(tmp_path):
    _ready(tmp_path)

    async def go():
        await _person()
        await _forum()
        await db.set_setting("widget_demo_clock", "2026-10-30 11:40")
        session = RecSession()
        bot, dp = _dp(session)
        install_widget_updates(dp)
        await dp.feed_raw_update(bot, _query(data="d", message_id=71))
        await dp.feed_raw_update(bot, _query(data="c", query_id="q-group", chat_type="group", chat_id=-100))
        return session

    session = _run(go())
    edits = _methods(session, "editMessageWidgetData")
    answers = _methods(session, "answerWidgetQuery")
    assert _methods(session, "sendWidget") == []
    assert len(edits) == 1 and edits[0].message_id == 71
    body = json.loads(edits[0].chat_data)
    assert [row[1] for row in body["rows"]] == ["Дальше Б", "Дальше А"]
    assert [m.data for m in answers] == ["ok", "deny"]
    assert _run(read_state(ACTOR, 71)) is None


def test_full_program_opens_the_existing_schedule(tmp_path):
    _ready(tmp_path)

    async def go():
        await _person()
        seen = {}

        async def schedule(message):
            seen["user"] = message.from_user.id
            await message.answer("полная программа")
            return True

        session = RecSession()
        bot = Bot(token=TOKEN, session=session)
        message = Msg(bot)
        with patch("handlers.forum.program.send_program_schedule_text", schedule):
            assert await open_full_program(message) is None
            code = await perform_program(
                "p", bot=bot, chat_id=ACTOR, actor_id=ACTOR, message_id=71, message=message,
            )
        return seen, message, code, session

    seen, message, code, session = _run(go())
    assert seen["user"] == ACTOR
    assert code == "open"
    assert [text for text, _kw in message.sent] == ["полная программа", "полная программа"]
    assert _methods(session, "sendWidget") == []
    assert _methods(session, "editMessageWidgetData") == []


def test_pilot_off_keeps_the_ordinary_program(tmp_path):
    _ready(tmp_path)

    async def go():
        async with db._connect() as conn:
            await conn.execute(
                "INSERT INTO users (telegram_id, full_name, status) VALUES (?, ?, ?)",
                (ACTOR, "Анна", "approved"),
            )
            await conn.commit()
        hall = await db.create_program_hall("msk", "Большой")
        await db.create_program_session("msk", DAY, "11:00", "12:00", "Обычная программа", hall_id=hall)
        session = RecSession()
        bot = Bot(token=TOKEN, session=session)
        message = Msg(bot)
        await show_program(message)
        return session, message

    session, message = _run(go())
    assert _methods(session, "sendWidget") == []
    texts = " ".join(text or "" for text, _kw in message.sent)
    assert "Обычная программа" in texts or message.photos
