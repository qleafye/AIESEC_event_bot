"""UAT-9 X76: «Передумал участвовать» — запрос организаторам, не отмена правок.

Заявка, явка и чужие строки не меняются. Повторное подтверждение не плодит вопрос
и не шлёт второе письмо. Город делегата отсекает привязанного менеджера другого города.
Пустой устаревший черновик и POST /app/api/reg/draft/takeover показывают сохранённые поля.
"""
from __future__ import annotations

import asyncio
import json
import time

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
import domain.cities as cities
from services.applications.applications import _parse_rule_ids, coerce_rule_ids
from services.applications import delegate_overrides
from services.infra.miniapp_outbox import drain
from services.registration.reg_finalize import _auto_reject_cleared_marker
from handlers import registration as reg
from handlers.reg.reg_participation import part_withdraw
from tests.test_miniapp_form import _draft_row, _fill, _outbox_rows, _seed_draft
from tests.test_miniapp_routes import (
    ADMIN_ID,
    BOUND_MANAGER_ID,
    DELEGATE_ID,
    GAME_MANAGER_ID,
    PENDING_ID,
    REJECTED_ID,
    UNREGISTERED_ID,
    _cfg,
    _client,
    _hdr,
    _set,
    _standard_seed,
    _use_tmp_db,
)
from tests.test_uat9_261211_cub import _STUDYING, _published

MSK_MANAGER = 900701
_BUTTON = "Передумал участвовать"


def _scalar(sql, params=()):
    async def go():
        async with db._connect() as conn:
            async with conn.execute(sql, params) as cur:
                row = await cur.fetchone()
                return row[0]

    return asyncio.run(go())


def _questions(uid):
    return _scalar("SELECT COUNT(*) FROM delegate_questions WHERE user_id = ?", (uid,))


def _checkins(uid):
    return _scalar("SELECT COUNT(*) FROM checkins WHERE telegram_id = ?", (uid,))


def _user(uid):
    return asyncio.run(db.get_user(uid))


def _snap(uid):
    row = _user(uid) or {}
    return (
        row.get("status"),
        row.get("registration_date"),
        row.get("university"),
        row.get("age"),
        row.get("attendance_format"),
        row.get("full_name"),
    )


def _state(uid):
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


class _User:
    def __init__(self, uid, username="u"):
        self.id = uid
        self.username = username
        self.is_bot = False


class _Sent:
    def __init__(self, uid, username="u"):
        self.from_user = _User(uid, username)
        self.chat = _User(uid)
        self.texts = []
        self.markups = []

    def _keep(self, text, kwargs):
        self.texts.append(text)
        markup = kwargs.get("reply_markup")
        if markup is not None:
            self.markups.append(markup)

    async def answer(self, text=None, **kwargs):
        self._keep(text, kwargs)
        return None

    async def answer_photo(self, photo=None, caption=None, **kwargs):
        self._keep(caption, kwargs)
        return None

    async def edit_text(self, text=None, **kwargs):
        self._keep(text, kwargs)
        return None

    async def edit_reply_markup(self, reply_markup=None):
        return None

    def model_copy(self, update=None):
        copied = _Sent(self.from_user.id, getattr(self.from_user, "username", None))
        copied.texts = self.texts
        copied.markups = self.markups
        if update and "from_user" in update:
            copied.from_user = update["from_user"]
        return copied

    def __getattr__(self, name):
        async def _missing(*args, **kwargs):
            return None

        return _missing


class _DummyBot:
    def __getattr__(self, name):
        async def _missing(*args, **kwargs):
            return None

        return _missing


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        self.sent.append((chat_id, text))
        return None


class _Cb:
    def __init__(self, data, uid, username=None, bot=None):
        self.data = data
        self.from_user = _User(uid, username)
        self.message = _Sent(uid, username)
        self.bot = bot or _Bot()
        self.answered = 0

    async def answer(self, *args, **kwargs):
        self.answered += 1


def _buttons(markups):
    found = []
    for markup in markups:
        rows = getattr(markup, "inline_keyboard", None) or []
        for row in rows:
            for btn in row:
                found.append((btn.text, btn.callback_data))
    return found


def _joined(msg):
    return "\n".join(t or "" for t in msg.texts)


def _edu_on():
    _set("edu_conditional", "on")
    _set("reg_form_v2_enabled", "off")
    _set("reg_form_edu_card", "off")
    _set("reg_q_education", "on")
    _set("reg_q_university", "on")
    _set("reg_q_age", "on")


def _outbox_payloads():
    return [json.loads(row["payload"]) for row in _outbox_rows("participation_withdraw")]


def test_withdraw_request_without_draft_is_idempotent(tmp_path):
    path = _use_tmp_db(tmp_path, "uat9_withdraw_plain.db")
    _standard_seed()
    _fill(PENDING_ID, university="СПбГУ", attendance_format="Offline", age=22)
    before = _snap(PENDING_ID)
    other = _snap(DELEGATE_ID)
    checks = _checkins(PENDING_ID)
    client = _client(_cfg(path))
    got = client.get("/app/api/reg/draft", headers=_hdr(PENDING_ID))
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["can_withdraw"] is False
    assert body["can_cancel_edits"] is False
    assert body["can_withdraw_participation"] is True
    assert body["participation_button"] == _BUTTON
    assert body["withdraw_text"] is None
    assert body["participation_request"] is None

    ask = client.post("/app/api/reg/participation/withdraw", headers=_hdr(PENDING_ID), json={})
    assert ask.status_code == 409
    assert ask.json()["reason"] == "confirm_required"
    assert _questions(PENDING_ID) == 0
    assert _outbox_payloads() == []

    first = client.post(
        "/app/api/reg/participation/withdraw", headers=_hdr(PENDING_ID), json={"confirm": True},
    )
    assert first.status_code == 200, first.text
    opened = first.json()
    assert opened["created"] is True
    assert opened["status"] == "pending"
    assert "статус не менялся" in opened["text"]
    qid = opened["request"]["question_id"]
    assert opened["request"]["status"] == "new"
    assert opened["request"]["question_text"] == _BUTTON
    assert _questions(PENDING_ID) == 1
    assert _outbox_payloads() == [{"telegram_id": PENDING_ID, "question_id": qid}]
    assert _draft_row(PENDING_ID) is None
    assert _snap(PENDING_ID) == before
    assert _snap(DELEGATE_ID) == other
    assert _checkins(PENDING_ID) == checks
    assert _questions(DELEGATE_ID) == 0

    second = client.post(
        "/app/api/reg/participation/withdraw", headers=_hdr(PENDING_ID), json={"confirm": True},
    )
    assert second.status_code == 200, second.text
    again = second.json()
    assert again["created"] is False
    assert again["request"]["question_id"] == qid
    assert "Повторно не отправляем" in again["text"]
    assert _questions(PENDING_ID) == 1
    assert _outbox_payloads() == [{"telegram_id": PENDING_ID, "question_id": qid}]
    assert _snap(PENDING_ID) == before

    view = client.get("/app/api/reg/participation/withdraw", headers=_hdr(PENDING_ID))
    assert view.status_code == 200, view.text
    assert view.json()["request"]["question_id"] == qid
    assert view.json()["status"] == "pending"
    assert _snap(PENDING_ID) == before

    asyncio.run(db.set_question_answer(qid, "Снимем заявку вручную"))
    shown = client.get("/app/api/reg/draft", headers=_hdr(PENDING_ID)).json()
    request = shown["participation_request"]
    assert request["status"] == "answered"
    assert request["answer_text"] == "Снимем заявку вручную"
    assert "отвечен" in request["status_label"]
    assert _snap(PENDING_ID) == before
    assert _questions(PENDING_ID) == 1


def test_withdraw_request_keeps_active_draft(tmp_path):
    path = _use_tmp_db(tmp_path, "uat9_withdraw_draft.db")
    _standard_seed()
    _fill(PENDING_ID, university="СПбГУ", attendance_format="Offline")
    _seed_draft(PENDING_ID, kind="edit", patch={"university": "МГУ"})
    before = _snap(PENDING_ID)
    client = _client(_cfg(path))
    got = client.get("/app/api/reg/draft", headers=_hdr(PENDING_ID)).json()
    assert got["can_withdraw"] is True
    assert got["can_withdraw_participation"] is True
    assert got["withdraw_text"] == "Отменить изменения"
    assert got["participation_button"] == _BUTTON
    assert got["withdraw_text"] != got["participation_button"]

    done = client.post(
        "/app/api/reg/participation/withdraw", headers=_hdr(PENDING_ID), json={"confirm": True},
    )
    assert done.status_code == 200, done.text
    assert _draft_row(PENDING_ID)["answers"]["university"] == "МГУ"
    assert _snap(PENDING_ID) == before
    assert _user(PENDING_ID)["university"] == "СПбГУ"
    assert _user(PENDING_ID)["status"] == "pending"
    assert _questions(PENDING_ID) == 1


def test_notify_has_no_username_and_skips_foreign_city(tmp_path):
    path = _use_tmp_db(tmp_path, "uat9_withdraw_city.db")
    _standard_seed()
    _set("event_city_enabled", "on")
    _set("role_reg_manager_enabled", "on")
    _fill(PENDING_ID, event_city="msk", username=None, university="СПбГУ")
    saved_admins = config.ADMIN_IDS
    saved_cities = cities.all_cities()
    saved_at = cities._cities_loaded_at
    try:
        config.ADMIN_IDS = [ADMIN_ID]
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
        ])
        cities._cities_loaded_at = time.monotonic()
        asyncio.run(db.add_staff(MSK_MANAGER, "reg_manager", ADMIN_ID, city="msk"))
        before = _snap(PENDING_ID)
        client = _client(_cfg(path))
        first = client.post(
            "/app/api/reg/participation/withdraw",
            headers=_hdr(PENDING_ID),
            json={"confirm": True},
        )
        assert first.status_code == 200, first.text
        second = client.post(
            "/app/api/reg/participation/withdraw",
            headers=_hdr(PENDING_ID),
            json={"confirm": True},
        )
        assert second.status_code == 200, second.text
        assert second.json()["created"] is False
        payloads = _outbox_payloads()
        assert len(payloads) == 1
        assert payloads[0]["telegram_id"] == PENDING_ID
        bot = _Bot()
        assert asyncio.run(drain(bot)) == 1
        chats = {chat_id for chat_id, _text in bot.sent}
        assert chats == {ADMIN_ID, MSK_MANAGER}
        assert BOUND_MANAGER_ID not in chats
        assert GAME_MANAGER_ID not in chats
        text = "\n".join(item for _chat, item in bot.sent)
        assert f"ID: {PENDING_ID}" in text
        assert "@" not in text
        assert _BUTTON in text
        assert asyncio.run(drain(bot)) == 0
        assert _snap(PENDING_ID) == before
        assert _questions(PENDING_ID) == 1
    finally:
        config.ADMIN_IDS = saved_admins
        cities.set_cities_for_test(saved_cities)
        cities._cities_loaded_at = saved_at


def test_start_offers_button_for_pending_only(tmp_path):
    _use_tmp_db(tmp_path, "uat9_withdraw_start.db")
    _standard_seed()
    _set("event_season", "")

    async def start(uid, username="u"):
        msg = _Sent(uid, username)
        await reg.cmd_start(msg, _state(uid), bot=_DummyBot(), command=None)
        return _joined(msg), _buttons(msg.markups)

    async def go():
        plain = await start(PENDING_ID)
        rejected = await start(REJECTED_ID)
        fresh = await start(UNREGISTERED_ID)
        await db.upsert_reg_draft(
            PENDING_ID, kind="edit", participant_type="full",
            patch={"university": "МГУ"}, source="bot",
        )
        editing = await start(PENDING_ID)
        return plain, rejected, fresh, editing

    plain, rejected, fresh, editing = asyncio.run(go())
    ask = (_BUTTON, "part_withdraw:ask")
    assert ask in plain[1]
    assert "С возвращением" in plain[0]
    assert "Обновляем анкету" not in plain[0]
    assert "больше не хочешь участвовать" in plain[0]
    assert ask not in rejected[1]
    assert ask not in fresh[1]
    assert ask in editing[1]
    assert "незаконченная анкета" in editing[0]
    assert ("reg_resume:continue" in [data for _text, data in editing[1]])
    assert "Обновляем анкету" not in editing[0]


def test_bot_confirm_notifies_once(tmp_path):
    _use_tmp_db(tmp_path, "uat9_withdraw_bot.db")
    _standard_seed()
    _fill(PENDING_ID, username=None, university="СПбГУ", attendance_format="Offline")
    other = _snap(REJECTED_ID)
    before = _snap(PENDING_ID)
    saved_admins = config.ADMIN_IDS
    try:
        config.ADMIN_IDS = [ADMIN_ID]
        bot = _Bot()
        first = _Cb("part_withdraw:yes", PENDING_ID, username=None, bot=bot)
        asyncio.run(part_withdraw(first))
        sent_once = len(bot.sent)
        assert sent_once >= 1
        assert _questions(PENDING_ID) == 1
        assert any(f"ID: {PENDING_ID}" in text and "@" not in text for _chat, text in bot.sent)
        second = _Cb("part_withdraw:yes", PENDING_ID, username=None, bot=bot)
        asyncio.run(part_withdraw(second))
        assert len(bot.sent) == sent_once
        assert _questions(PENDING_ID) == 1
        assert "Повторно не отправляем" in _joined(second.message)
        assert _snap(PENDING_ID) == before
        assert _snap(REJECTED_ID) == other
        assert _checkins(PENDING_ID) == 0

        denied = _Cb("part_withdraw:yes", REJECTED_ID, bot=_Bot())
        asyncio.run(part_withdraw(denied))
        assert denied.bot.sent == []
        assert _questions(REJECTED_ID) == 0
        assert _snap(REJECTED_ID) == other
    finally:
        config.ADMIN_IDS = saved_admins


def test_placeholder_draft_keeps_saved_field_and_null_clears(tmp_path):
    path = _use_tmp_db(tmp_path, "uat9_withdraw_fields.db")
    _standard_seed()
    _edu_on()
    _fill(PENDING_ID, university="СПбГУ", education_status=_STUDYING, age=22)
    _seed_draft(PENDING_ID, kind="new", patch={})
    before = _snap(PENDING_ID)
    client = _client(_cfg(path))
    got = client.get("/app/api/reg/draft", headers=_hdr(PENDING_ID))
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["kind"] == "edit"
    assert "СПбГУ" in _published(body, "university")
    assert any(value in (22, "22") for value in _published(body, "age"))
    assert "User 900101" in got.text

    taken = client.post("/app/api/reg/draft/takeover", headers=_hdr(PENDING_ID))
    assert taken.status_code == 200, taken.text
    taken_body = taken.json()
    assert "СПбГУ" in _published(taken_body, "university")
    assert any(value in (22, "22") for value in _published(taken_body, "age"))
    assert _draft_row(PENDING_ID)["answers"] == {}
    assert _snap(PENDING_ID) == before

    _seed_draft(PENDING_ID, kind="new", patch={"university": None, "age": ""})
    cleared = client.get("/app/api/reg/draft", headers=_hdr(PENDING_ID)).json()
    universities = _published(cleared, "university")
    assert universities
    assert all(value in (None, "", "-") for value in universities)
    assert any(value in (22, "22") for value in _published(cleared, "age"))
    again = client.post("/app/api/reg/draft/takeover", headers=_hdr(PENDING_ID)).json()
    again_universities = _published(again, "university")
    assert again_universities
    assert all(value in (None, "", "-") for value in again_universities)
    assert any(value in (22, "22") for value in _published(again, "age"))
    assert _snap(PENDING_ID) == before
    assert _user(PENDING_ID)["status"] == "pending"
    assert _user(PENDING_ID)["university"] == "СПбГУ"


def test_cancel_edits_is_not_a_withdrawal(tmp_path):
    path = _use_tmp_db(tmp_path, "uat9_withdraw_cancel.db")
    _standard_seed()
    _fill(PENDING_ID, university="СПбГУ", attendance_format="Offline")
    _seed_draft(PENDING_ID, kind="edit", patch={"university": "МГУ"})
    before = _snap(PENDING_ID)
    client = _client(_cfg(path))
    done = client.post(
        "/app/api/reg/draft/withdraw", headers=_hdr(PENDING_ID), json={"confirm": True},
    )
    assert done.status_code == 200, done.text
    assert "осталась прежней" in done.json()["text"]
    assert done.json()["status"] == "pending"
    assert _draft_row(PENDING_ID) is None
    assert _questions(PENDING_ID) == 0
    assert _outbox_payloads() == []
    assert _snap(PENDING_ID) == before
    assert _user(PENDING_ID)["university"] == "СПбГУ"


def test_rejected_and_unregistered_cannot_request(tmp_path):
    path = _use_tmp_db(tmp_path, "uat9_withdraw_closed.db")
    _standard_seed()
    rejected_before = _snap(REJECTED_ID)
    client = _client(_cfg(path))
    rejected = client.post(
        "/app/api/reg/participation/withdraw",
        headers=_hdr(REJECTED_ID),
        json={"confirm": True},
    )
    assert rejected.status_code == 409
    assert rejected.json()["reason"] == "nothing_to_withdraw"
    missing = client.post(
        "/app/api/reg/participation/withdraw",
        headers=_hdr(UNREGISTERED_ID),
        json={"confirm": True},
    )
    assert missing.status_code == 409
    assert missing.json()["reason"] == "nothing_to_withdraw"
    assert _questions(REJECTED_ID) == 0
    assert _questions(UNREGISTERED_ID) == 0
    assert _snap(REJECTED_ID) == rejected_before
    assert _user(UNREGISTERED_ID) is None
    peeked = client.get("/app/api/reg/participation/withdraw", headers=_hdr(REJECTED_ID))
    assert peeked.status_code == 200
    assert peeked.json()["can_withdraw_participation"] is False
    assert peeked.json()["request"] is None
    assert _questions(REJECTED_ID) == 0


def test_scalar_auto_reject_id_does_not_raise_or_change_status(tmp_path):
    _use_tmp_db(tmp_path, "uat9_withdraw_rules.db")
    assert coerce_rule_ids("9") == [9]
    assert coerce_rule_ids(9) == [9]
    assert _parse_rule_ids("9") == [9]
    assert _parse_rule_ids(9) == [9]
    assert _parse_rule_ids("0") == [0]
    assert _parse_rule_ids(0) == [0]
    assert _parse_rule_ids(True) == []
    assert _parse_rule_ids(False) == []
    assert _parse_rule_ids("true") == []
    assert _parse_rule_ids(None) == []
    assert _parse_rule_ids("") == []
    assert _parse_rule_ids([1, True, "2", 0]) == [1, 2, 0]
    assert _parse_rule_ids("[9, 8]") == [9, 8]

    async def go():
        await db.add_user({
            "telegram_id": 910901,
            "full_name": "Иван Иванов",
            "username": "@ivan",
            "registration_date": "2026-08-01 10:00:00",
            "participant_type": "full",
            "attendance_format": "Offline",
        })
        await db.set_user_status(910901, "rejected")
        marker = await _auto_reject_cleared_marker("9", [])
        listed = await _auto_reject_cleared_marker("[9]", [])
        already = await _auto_reject_cleared_marker(9, [])
        row = await db.get_user(910901)
        grant = await delegate_overrides.active_override(910901, delegate_overrides.KIND_RESUBMIT)
        return marker, listed, already, row, grant

    marker, listed, already, row, grant = asyncio.run(go())
    for item in (marker, listed, already):
        assert item["column"] == "status"
        assert item["old"] == "rejected"
        assert item["new"] == "pending"
        assert item["auto_reject_cleared"] is True
        assert "rule_field" not in item
    assert row["status"] == "rejected"
    assert row["attendance_format"] == "Offline"
    assert grant is None
