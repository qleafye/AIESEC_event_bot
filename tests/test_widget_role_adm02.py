"""Подтверждение выдачи роли: человек, живые права, город руководителя.

Живой чат не проверяется. Запись роли считает база теста, не боевой Юлид.
"""
from __future__ import annotations

import asyncio
import json

from config import config
from database import db
from handlers.access.admin_roles import roles_assign
from handlers.applications.admin_find import _may_show
from handlers.settings.admin_core import _admin_city_view
from services.widgets.adapter import fsm_context
from services.widgets.role_card import (
    ALREADY_TEXT,
    CITY_OWNER_TEXT,
    CITY_TEXT,
    NO_RIGHT_TEXT,
    SAVED_TEXT,
    STALE_TEXT,
    perform_grant,
    role_action,
)
from tests._dbtpl import fast_init_db
from tests.test_widget_pilot_w01 import RecSession, _dp, _methods, _query

LEAD = 88101
COLLEAGUE = 88210
SPB_APP = 88201
OTHER_APP = 88202
COLLEAGUE_NAME = "Лена Коллега"


def _run(coro):
    return asyncio.run(coro)


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "widget-role.db")
    fast_init_db()


class Msg:
    def __init__(self, bot, chat_id=LEAD):
        self.bot = bot
        self.message_id = 71
        self.chat = type("Chat", (), {"id": chat_id, "type": "private"})()
        self.from_user = type("User", (), {"id": chat_id, "username": None})()
        self.sent = []
        self.edits = []

    async def answer(self, text=None, **kwargs):
        self.sent.append(text)
        return {"text": text}

    async def edit_text(self, text=None, **kwargs):
        self.edits.append(text)


class Cb:
    def __init__(self, bot, data, user_id=LEAD):
        self.data = data
        self.bot = bot
        self.from_user = type("User", (), {"id": user_id, "username": None})()
        self.message = Msg(bot, user_id)
        self.answers = []

    async def answer(self, text=None, show_alert=False, **kwargs):
        self.answers.append((text, show_alert))


class Viewer:
    def __init__(self, user_id):
        self.from_user = type("User", (), {"id": user_id})()


async def _people(*, pilot=True):
    if pilot:
        await db.set_setting("widget_pilot", "on")
    await db.set_setting("event_city_enabled", "on")
    await db.set_setting("role_reg_manager_enabled", "on")
    await db.set_setting("role_caps_reg_manager", "settings;moderate_reg")
    await db.add_staff(LEAD, "reg_manager", 1)
    await db.set_staff_city(LEAD, "spb")
    async with db._connect() as conn:
        for row in (
            (COLLEAGUE, COLLEAGUE_NAME, "approved", "spb"),
            (SPB_APP, "Заявка СПб", "pending", "spb"),
            (OTHER_APP, "Заявка Москва", "pending", "msk"),
        ):
            await conn.execute(
                "INSERT INTO users (telegram_id, full_name, status, event_city) VALUES (?, ?, ?, ?)",
                row,
            )
        await conn.commit()


async def _open(session):
    bot, dp = _dp(session)
    state = fsm_context(bot, LEAD, LEAD)
    cb = Cb(bot, f"roles_addrole:{COLLEAGUE}:reg_manager")
    await roles_assign(cb, bot, state)
    return bot, dp, state, cb


async def _colleague_rows():
    return [row for row in await db.list_staff() if row["telegram_id"] == COLLEAGUE]


def test_role_action_does_not_take_other_cards():
    from services.widgets.broadcast_card import broadcast_action
    from services.widgets.program_card import program_action
    from services.widgets.summary import summary_action

    assert role_action("r:1") == ("grant", 1)
    assert role_action("wr:r:2") == ("grant", 2)
    assert role_action("s") is None
    assert role_action("t") is None
    assert role_action("u:1") is None
    assert role_action("c") is None
    assert broadcast_action("r:1") is None
    assert summary_action("r:1") is None
    assert program_action("r:1") is None


def test_add_role_button_is_still_roles_assign():
    from handlers.access import admin_roles

    callbacks = [getattr(handler, "callback", None) for handler in admin_roles.router.callback_query.handlers]
    assert admin_roles.roles_assign in callbacks
    assert admin_roles.commit_role_grant not in callbacks


def test_card_shows_person_powers_city_and_does_not_save(tmp_path):
    _ready(tmp_path)

    async def go():
        await _people()
        session = RecSession()
        _bot, _dp, state, _cb = await _open(session)
        return session, await state.get_data(), await _colleague_rows()

    session, data, rows = _run(go())
    sent = _methods(session, "sendWidget")
    assert len(sent) == 1
    body = json.loads(sent[0].chat_data)
    assert body["who"] == COLLEAGUE_NAME
    assert "Менеджер регистраций" in body["role"]
    assert "Модерация заявок" in body["powers"]
    assert "Настройки" in body["powers"]
    assert "Санкт-Петербург" in body["city"]
    assert body["g"] == data["role_card_gen"]
    buttons = [button.text for row in sent[0].reply_markup.inline_keyboard for button in row]
    assert buttons == ["Подтвердить"]
    assert "W.request('r:'" in sent[0].html
    assert rows == []
    assert data["role_card_tid"] == COLLEAGUE
    assert data["role_card_role"] == "reg_manager"
    assert data["role_card_city"] == "spb"
    assert _methods(session, "sendMessage") == []


def test_confirm_binds_spb_and_opens_only_that_city(tmp_path):
    _ready(tmp_path)

    async def go():
        await _people()
        session = RecSession()
        bot, dp, state, _cb = await _open(session)
        old_gen = (await state.get_data())["role_card_gen"]
        await dp.feed_raw_update(bot, _query(data=f"r:{old_gen}", query_id="grant-1", actor=LEAD, chat_id=LEAD))
        scope, _label = await _admin_city_view(COLLEAGUE)
        page = await db.list_applications_page(status="pending", city_scope=scope)
        visible = {row["telegram_id"] for row in page}
        viewer = Viewer(COLLEAGUE)
        return session, await _colleague_rows(), visible, await _may_show(viewer, "spb"), await _may_show(viewer, "msk")

    session, rows, visible, own, foreign = _run(go())
    assert [row["role"] for row in rows] == ["reg_manager"]
    assert [row["city"] for row in rows] == ["spb"]
    letters = [
        method for method in _methods(session, "sendMessage")
        if method.chat_id == LEAD and SAVED_TEXT in (method.text or "")
    ]
    assert len(letters) == 1
    assert "Модерация заявок" in letters[0].text
    assert "Санкт-Петербург" in letters[0].text
    assert CITY_OWNER_TEXT in letters[0].text
    assert [method.data for method in _methods(session, "answerWidgetQuery")] == ["ok"]
    assert visible == {SPB_APP}
    assert own is True
    assert foreign is False
    assert all(method.chat_id != COLLEAGUE for method in _methods(session, "sendMessage"))


def test_old_card_and_second_tap_do_not_grant_twice(tmp_path):
    _ready(tmp_path)

    async def go():
        await _people()
        session = RecSession()
        bot, dp, state, _cb = await _open(session)
        old_gen = (await state.get_data())["role_card_gen"]
        await dp.feed_raw_update(bot, _query(data=f"r:{old_gen}", query_id="grant-1", actor=LEAD, chat_id=LEAD))
        await dp.feed_raw_update(bot, _query(data=f"r:{old_gen}", query_id="grant-2", actor=LEAD, chat_id=LEAD))
        after_twice = await _colleague_rows()
        cb = Cb(bot, f"roles_addrole:{COLLEAGUE}:reg_manager")
        await roles_assign(cb, bot, state)
        old = Msg(bot)
        stale = await perform_grant(old, state, bot, old_gen)
        granted = await perform_grant(Msg(bot), state, bot, (await state.get_data())["role_card_gen"])
        return session, after_twice, stale, granted, old.sent, await _colleague_rows(), await state.get_data()

    session, after_twice, stale, granted, old_sent, rows, data = _run(go())
    assert len(after_twice) == 1
    assert [method.data for method in _methods(session, "answerWidgetQuery")] == ["ok", "done"]
    texts = [method.text or "" for method in _methods(session, "sendMessage") if method.chat_id == LEAD]
    assert any(text.startswith(ALREADY_TEXT) for text in texts)
    assert stale == "stale"
    assert old_sent == [STALE_TEXT]
    assert granted == "done"
    assert len(rows) == 1
    assert data["role_card_gen"] == data["role_card_done_gen"]
    assert data["role_card_role"] == "reg_manager"


def test_revoked_right_or_changed_city_leaves_roles(tmp_path):
    _ready(tmp_path)

    async def go():
        await _people()
        session = RecSession()
        bot, _dp, state, _cb = await _open(session)
        await db.set_setting("role_caps_reg_manager", "moderate_reg")
        first = Msg(bot)
        revoked = await perform_grant(first, state, bot, (await state.get_data())["role_card_gen"])
        after_revoke = await _colleague_rows()
        await db.set_setting("role_caps_reg_manager", "settings;moderate_reg")
        await roles_assign(Cb(bot, f"roles_addrole:{COLLEAGUE}:reg_manager"), bot, state)
        await db.set_staff_city(LEAD, "msk")
        second = Msg(bot)
        moved = await perform_grant(second, state, bot, (await state.get_data())["role_card_gen"])
        after_city = await _colleague_rows()
        await db.set_staff_city(LEAD, "spb")
        await roles_assign(Cb(bot, f"roles_addrole:{COLLEAGUE}:reg_manager"), bot, state)
        await db.add_staff(COLLEAGUE, "game_manager", 1, city="msk")
        third = Msg(bot)
        foreign = await perform_grant(third, state, bot, (await state.get_data())["role_card_gen"])
        return (
            revoked, moved, foreign, after_revoke, after_city,
            await db.get_staff_roles(COLLEAGUE), await db.get_staff_city(COLLEAGUE),
            first.sent, second.sent, third.sent,
        )

    revoked, moved, foreign, after_revoke, after_city, roles, city, denied, changed, blocked = _run(go())
    assert revoked == "deny"
    assert denied == [NO_RIGHT_TEXT]
    assert after_revoke == []
    assert moved == "city"
    assert changed == [CITY_TEXT]
    assert after_city == []
    assert foreign == "foreign"
    assert blocked and "работает в городе" in blocked[0]
    assert roles == ["game_manager"]
    assert city == "msk"


def test_pilot_off_still_grants_immediately(tmp_path):
    _ready(tmp_path)

    async def go():
        await _people(pilot=False)
        session = RecSession()
        bot, _dispatcher = _dp(session)
        state = fsm_context(bot, LEAD, LEAD)
        cb = Cb(bot, f"roles_addrole:{COLLEAGUE}:reg_manager")
        await roles_assign(cb, bot, state)
        return session, cb, await _colleague_rows()

    session, cb, rows = _run(go())
    assert _methods(session, "sendWidget") == []
    assert [row["city"] for row in rows] == ["spb"]
    assert cb.answers and "как у вас" in (cb.answers[0][0] or "")

def test_missing_confirmation_does_not_grant_role(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from services.widgets import role_card

    _ready(tmp_path)
    monkeypatch.setattr(role_card, "_send_card", AsyncMock(return_value=False))

    async def go():
        await _people()
        _bot, _dp, _state, cb = await _open(RecSession())
        assert not await _colleague_rows()
        assert cb.answers[-1][1] is True

    _run(go())
