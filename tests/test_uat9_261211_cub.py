"""UAT-9 (261211-cub): правки анкеты, повторная подача, образование, город, интервью.

Вход — хендлеры и маршруты Mini App. pytest-asyncio нет: async через asyncio.run,
БД — временный SQLite.
"""
from __future__ import annotations

import asyncio
import time

import httpx
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
from database import interview_db
from domain.cities import current_consent_version
from domain.regform import engine as reg_engine
from handlers import interviews as iv_handlers
from handlers import registration as reg
from handlers.reg import reg_flow, reg_resume
from handlers.states import Registration
from miniapp import telegram_api
from services.applications import delegate_overrides
from tests._dbtpl import fast_init_db
from tests._enroll38 import run
from tests.test_interviews_29 import _open, _person, _slot
from tests.test_miniapp_form import _draft_row, _fill, _seed_draft
from tests.test_miniapp_routes import (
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

_FINISHED = "Нет, завершил(а) обучение"
_STUDYING = "Да, в ВУЗе или колледже"
_PHONE = "+79991112233"
_PHONE_OTHER = "+79990001122"
_COMPLETE = "Заявка принята без маркера."


def _full_track(**overrides):
    """Активные колонки полного трека. Телефон по умолчанию выключен и сюда не входит."""
    data = {
        "age": 22,
        "vk_username": "ivan",
        "source": "Соцсети",
        "education_status": _STUDYING,
        "university": "СПбГУ",
        "course": "2",
        "study_field": "Экономика",
        "work_status": False,
        "missing_skills": "Английский",
        "expectations": "Практика",
    }
    data.update(overrides)
    return data


def _published_node(node, key):
    if node.get("key") != key and node.get("column") != key:
        return []
    value = node.get("value")
    values = node.get("values") if isinstance(node.get("values"), dict) else {}
    if value in (None, "", "-") and key in values and values[key] not in (None, "", "-"):
        value = values[key]
    return [value]


def _published(body, key):
    found = []
    for step in body.get("steps") or []:
        found.extend(_published_node(step, key))
        for part in ((step.get("composite") or {}).get("parts") or []):
            found.extend(_published_node(part, key))
    return found


def _use(tmp_path, name="uat9.db"):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()


def _state(uid: int) -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


class _User:
    def __init__(self, uid, username="u"):
        self.id = uid
        self.username = username


class _Msg:
    def __init__(self, uid, username="u"):
        self.from_user = _User(uid, username)
        self.chat = _User(uid)
        self.texts = []
        self.edits = []

    async def answer(self, text=None, *args, **kwargs):
        self.texts.append(text)
        return None

    async def edit_text(self, text=None, *args, **kwargs):
        self.edits.append((text, kwargs.get("reply_markup")))
        self.texts.append(text)
        return None

    async def edit_reply_markup(self, reply_markup=None):
        return None

    def model_copy(self, update=None):
        copied = _Msg(self.from_user.id, self.from_user.username)
        copied.texts = self.texts
        if update and "from_user" in update:
            copied.from_user = update["from_user"]
        return copied


class _Cb:
    def __init__(self, data, uid):
        self.data = data
        self.from_user = _User(uid)
        self.message = _Msg(uid)
        self.answered = 0

    async def answer(self, *args, **kwargs):
        self.answered += 1


class _Mem:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.cleared = False

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def clear(self):
        self.data = {}
        self.cleared = True

    async def get_state(self):
        return None

    async def set_state(self, value):
        self.data["_state"] = value


def _noop_finalize(monkeypatch):
    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(reg, "post_finalize", _noop)


def _silence_telegram(monkeypatch):
    def handler(request):
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    monkeypatch.setattr(
        telegram_api, "_make_client",
        lambda cfg, timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


async def _approved(uid, **extra):
    row = {
        "telegram_id": uid,
        "full_name": "Иван Иванов",
        "username": "@ivan",
        "phone": "+79990000000",
        "registration_date": "2026-08-01 10:00:00",
        "participant_type": "full",
        "event_city": None,
        "season": None,
    }
    row.update(extra)
    await db.add_user(row)
    await db.set_user_status(uid, "pending")
    assert await db.approve_user_atomic(uid)
    return await db.get_user(uid)


def _joined(msg) -> str:
    return "\n".join(t or "" for t in msg.texts)


def _callbacks(markup):
    rows = getattr(markup, "inline_keyboard", None) or []
    return [btn.callback_data for row in rows for btn in row]


def test_stale_new_draft_keeps_approved_status(tmp_path, monkeypatch):
    _use(tmp_path)
    _noop_finalize(monkeypatch)

    async def go():
        await db.set_setting("registration_mode", "full")
        await db.set_setting("full_approval", "manual")
        await db.set_setting("toggle_reg_edit_remoderation", "off")
        user = await _approved(910001)
        stamp = user["approved_at"]
        await db.upsert_reg_draft(
            910001, kind="new", patch={"phone": _PHONE, "full_name": "Иван Иванов"}, source="bot",
        )
        msg = _Msg(910001)
        await reg.finalize_registration(msg, _Mem({"full_name": "Иван Иванов", "phone": _PHONE}), bot=None)
        saved = await db.get_user(910001)

        await db.set_setting("toggle_reg_edit_remoderation", "on")
        other = await _approved(910002)
        other_stamp = other["approved_at"]
        await db.upsert_reg_draft(
            910002, kind="new", patch={"phone": _PHONE, "full_name": "Иван Иванов"}, source="bot",
        )
        await reg.finalize_registration(_Msg(910002), _Mem({"phone": _PHONE}), bot=None)
        flipped = await db.get_user(910002)
        return stamp, saved, other_stamp, flipped

    stamp, saved, other_stamp, flipped = asyncio.run(go())
    assert saved["status"] == "approved"
    assert saved["approved_at"] == stamp
    assert saved["phone"] == _PHONE
    assert flipped["status"] == "pending"
    assert flipped["approved_at"] == other_stamp


def test_edit_skips_current_consent_and_cancel_keeps_application(tmp_path):
    _use(tmp_path)

    async def go():
        await db.set_setting("consent_enabled", "on")
        await _approved(910010)
        version = await current_consent_version(None)
        await db.record_user_consent(910010, "personal_data", consent_version=version)
        state = _state(910010)
        msg = _Msg(910010)
        await reg._start_registration_flow(msg, state)
        edit_state = await state.get_state() or ""
        edit_text = _joined(msg)

        fresh = _Msg(910011)
        fresh_state = _state(910011)
        await reg._start_registration_flow(fresh, fresh_state)
        new_state = await fresh_state.get_state() or ""

        edit_fsm = _state(910010)
        await edit_fsm.set_state(Registration.phone)
        await edit_fsm.update_data(_draft_kind="edit")
        edit_msg = _Msg(910010)
        await reg_flow.cancel_registration(edit_msg, edit_fsm)
        edit_cb = _Cb("reg_cancel_yes", 910010)
        await reg_flow.cancel_registration_confirm(edit_cb, edit_fsm)
        kept = await edit_fsm.get_state()

        new_fsm = _state(910012)
        await new_fsm.set_state(Registration.phone)
        new_msg = _Msg(910012)
        await reg_flow.cancel_registration(new_msg, new_fsm)
        new_cb = _Cb("reg_cancel_yes", 910012)
        await reg_flow.cancel_registration_confirm(new_cb, new_fsm)
        return edit_text, edit_state, _joined(fresh), new_state, _joined(edit_msg), _joined(edit_cb.message), kept, _joined(new_msg), _joined(new_cb.message)

    edit_text, edit_state, new_text, new_state, edit_prompt, edit_done, kept, new_prompt, new_done = asyncio.run(go())
    assert "Обновляем анкету" in edit_text
    assert "останется прежней" in edit_text
    assert "Согласие на обработку" not in edit_text
    assert "consent" not in edit_state
    assert "Отлично, начинаем регистрацию." in new_text
    assert "consent" in new_state
    assert "Заявка останется прежней" in edit_prompt
    assert "Изменения отменены — анкета осталась прежней." in edit_done
    assert kept is None
    assert "Точно отменить регистрацию?" in new_prompt
    assert "Регистрация отменена" in new_done


def test_start_leaves_edit_and_edit_link_enters_it(tmp_path):
    _use(tmp_path)

    async def go():
        await _approved(910020)
        state = _state(910020)
        await state.set_state(Registration.university)
        msg = _Msg(910020)
        await reg.cmd_start(msg, state, bot=object(), command=None)
        left = await state.get_state()
        welcome = _joined(msg)

        again = _state(910020)
        await again.set_state(Registration.phone)
        edit_msg = _Msg(910020)
        await reg.cmd_start(edit_msg, again, bot=object(), command=_Cmd("edit"))
        return left, welcome, await again.get_state(), _joined(edit_msg)

    left, welcome, edit_state, edit_text = asyncio.run(go())
    assert left is None
    assert "С возвращением" in welcome
    assert "Обновляем анкету" not in welcome
    assert edit_state
    assert "Обновляем анкету" in edit_text
    assert "останется прежней" in edit_text


class _Cmd:
    def __init__(self, args):
        self.args = args


def test_resubmit_grant_is_single_use_on_new_submit(tmp_path, monkeypatch):
    _use(tmp_path)
    _noop_finalize(monkeypatch)

    async def go():
        await db.set_setting("registration_mode", "full")
        await db.set_setting("full_approval", "manual")
        await db.set_setting("reg_resubmit_after_reject", "deny")
        await db.add_user({
            "telegram_id": 910030, "full_name": "Иван Иванов", "username": "@ivan",
            "phone": "+79990000000", "registration_date": "2026-08-01 10:00:00",
            "participant_type": "full", "event_city": None, "season": None,
        })
        await db.set_user_status(910030, "rejected")
        await delegate_overrides.grant_override(910030, delegate_overrides.KIND_RESUBMIT, 1)
        await db.upsert_reg_draft(
            910030, kind="new",
            patch={"full_name": "Иван Иванов", "phone": _PHONE}, source="bot",
        )
        still = await delegate_overrides.active_override(910030, delegate_overrides.KIND_RESUBMIT)
        msg = _Msg(910030)
        await reg.finalize_registration(msg, _Mem({"full_name": "Иван Иванов", "phone": _PHONE}), bot=None)
        used = await delegate_overrides.active_override(910030, delegate_overrides.KIND_RESUBMIT)
        await db.set_user_status(910030, "rejected")
        await db.upsert_reg_draft(
            910030, kind="new",
            patch={"full_name": "Иван Иванов", "phone": _PHONE_OTHER}, source="bot",
        )
        second = _Msg(910030)
        await reg.finalize_registration(second, _Mem({"phone": _PHONE_OTHER}), bot=None)
        saved = await db.get_user(910030)
        return still, used, saved, _joined(second)

    still, used, saved, second = asyncio.run(go())
    assert still is not None
    assert used is None
    assert saved["phone"] == _PHONE
    assert saved["status"] == "rejected"
    assert "повторно" in second


def test_start_resume_and_restart_reject_closed_reapply(tmp_path, monkeypatch):
    _use(tmp_path)

    async def boom(*args, **kwargs):
        raise RuntimeError("season lookup failed")

    monkeypatch.setattr(reg, "_is_returning_row", boom)

    async def go():
        await db.set_setting("reg_resubmit_after_reject", "deny")
        await db.add_user({
            "telegram_id": 910040, "full_name": "Иван Иванов", "username": "@ivan",
            "registration_date": "2026-08-01 10:00:00", "participant_type": "full",
            "event_city": None, "season": None,
        })
        await db.set_user_status(910040, "rejected")
        bare = _Msg(910040)
        await reg.cmd_start(bare, _state(910040), bot=object(), command=None)

        await db.upsert_reg_draft(
            910040, kind="new", patch={"full_name": "Иван Иванов"}, source="bot",
        )
        resume_msg = _Msg(910040)
        resume_state = _state(910040)
        draft = await db.get_reg_draft(910040)
        await reg_resume.resume_from_draft(resume_msg, resume_state, object(), draft)
        resume_left = await resume_state.get_state()

        restart_cb = _Cb("reg_resume:restart_yes", 910040)
        restart_state = _state(910040)
        await restart_state.set_state(Registration.phone)
        await reg_resume.reg_resume_restart_yes(restart_cb, restart_state, object())
        return _joined(bare), _joined(resume_msg), resume_left, _joined(restart_cb.message), await db.get_reg_draft(910040), await restart_state.get_state()

    bare, resume, resume_left, restart, draft, restart_state = asyncio.run(go())
    assert "повторно" in bare
    assert "Отлично, начинаем регистрацию." not in bare
    assert "повторно" in resume
    assert resume_left is None
    assert "повторно" in restart
    assert "Отлично, начинаем регистрацию." not in restart
    assert draft is None
    assert restart_state is None


def test_pending_form_shows_application_and_withdraw_confirms(tmp_path, monkeypatch):
    _silence_telegram(monkeypatch)
    path = _use_tmp_db(tmp_path, "uat9_form.db")
    _standard_seed()
    _set("edu_conditional", "on")
    _set("reg_form_v2_enabled", "off")
    _set("reg_form_edu_card", "off")
    _set("reg_q_education", "on")
    _set("reg_q_university", "on")
    _set("reg_q_age", "on")
    _fill(PENDING_ID, university="СПбГУ", education_status=_STUDYING, age=22)
    _seed_draft(PENDING_ID, kind="new", patch={})
    client = _client(_cfg(path))
    got = client.get("/app/api/reg/draft", headers=_hdr(PENDING_ID))
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["kind"] == "edit"
    assert body["can_withdraw"] is True
    assert "User 900101" in got.text
    assert "СПбГУ" in _published(body, "university")
    assert any(value in (22, "22") for value in _published(body, "age"))

    taken = client.post("/app/api/reg/draft/takeover", headers=_hdr(PENDING_ID))
    assert taken.status_code == 200, taken.text
    taken_body = taken.json()
    assert taken_body["kind"] == "edit"
    assert "User 900101" in taken.text
    assert "СПбГУ" in _published(taken_body, "university")
    assert any(value in (22, "22") for value in _published(taken_body, "age"))
    user = asyncio.run(db.get_user(PENDING_ID))
    assert user["status"] == "pending"
    assert user["full_name"] == "User 900101"
    assert user["university"] == "СПбГУ"
    assert user["age"] == 22
    assert _draft_row(PENDING_ID)["answers"] == {}

    ask = client.post("/app/api/reg/draft/withdraw", headers=_hdr(PENDING_ID), json={})
    assert ask.status_code == 409
    assert ask.json()["reason"] == "confirm_required"
    assert _draft_row(PENDING_ID) is not None

    done = client.post(
        "/app/api/reg/draft/withdraw", headers=_hdr(PENDING_ID), json={"confirm": True},
    )
    assert done.status_code == 200, done.text
    assert "осталась прежней" in done.json()["text"]
    assert done.json()["status"] == "pending"
    assert _draft_row(PENDING_ID) is None
    kept = asyncio.run(db.get_user(PENDING_ID))
    assert kept["status"] == "pending"
    assert kept["university"] == "СПбГУ"
    assert kept["age"] == 22


def test_miniapp_resubmit_consumes_grant_and_pending_text_reviews(tmp_path, monkeypatch):
    _silence_telegram(monkeypatch)
    path = _use_tmp_db(tmp_path, "uat9_submit.db")
    _standard_seed()
    _set("reg_resubmit_after_reject", "deny")
    _set("full_approval", "manual")
    asyncio.run(delegate_overrides.grant_override(REJECTED_ID, delegate_overrides.KIND_RESUBMIT, 1))
    _seed_draft(
        REJECTED_ID, kind="new",
        patch=_full_track(full_name="Иван Иванов", phone=_PHONE),
    )
    client = _client(_cfg(path))
    first = client.post("/app/api/reg/draft/submit", headers=_hdr(REJECTED_ID))
    assert first.status_code == 200, first.text
    assert asyncio.run(delegate_overrides.active_override(REJECTED_ID, delegate_overrides.KIND_RESUBMIT)) is None

    _seed_draft(UNREGISTERED_ID, kind="new", patch=_full_track(full_name="Пётр Петров"))
    pending = client.post("/app/api/reg/draft/submit", headers=_hdr(UNREGISTERED_ID))
    assert pending.status_code == 200, pending.text
    body = pending.json()
    assert body["status"] == "pending"
    combined = f"{body.get('heading') or ''}\n{body.get('body') or ''}".lower()
    assert "рассмотр" in combined or "провер" in combined

    asyncio.run(db.set_user_status(REJECTED_ID, "rejected"))
    _seed_draft(
        REJECTED_ID, kind="new",
        patch=_full_track(full_name="Иван Иванов", phone=_PHONE_OTHER),
    )
    second = client.post("/app/api/reg/draft/submit", headers=_hdr(REJECTED_ID))
    assert second.status_code == 409
    assert second.json()["reason"] == "edit_closed"
    saved = asyncio.run(db.get_user(REJECTED_ID))
    assert saved["phone"] == _PHONE


def test_pending_completion_mentions_review_only_when_pending(tmp_path, monkeypatch):
    _use(tmp_path, "uat9_text.db")
    _noop_finalize(monkeypatch)

    async def once(mode, approval_key, approval):
        await db.set_setting("registration_mode", mode)
        await db.set_setting(approval_key, approval)
        await db.set_setting("reg_complete_text", _COMPLETE)
        uid = 910050 if mode == "full" else 910051
        msg = _Msg(uid)
        await reg.finalize_registration(
            msg,
            _Mem(_full_track(full_name="Иван Иванов", participant_type="full")),
            bot=None,
        )
        return [t for t in msg.texts if t and _COMPLETE in t]

    async def both():
        manual = await once("full", "full_approval", "manual")
        auto = await once("short", "short_approval", "auto")
        return manual, auto

    pending, approved = asyncio.run(both())
    assert pending and pending[0] != _COMPLETE
    assert "рассмотр" in pending[0].lower() or "провер" in pending[0].lower()
    assert approved == [_COMPLETE]


def test_finished_education_skips_course_and_university(tmp_path):
    _use(tmp_path, "uat9_edu.db")

    async def parts(status, conditional):
        await db.set_setting("edu_conditional", conditional)
        await db.set_setting("reg_form_v2_enabled", "on")
        await db.set_setting("reg_form_edu_card", "on")
        spec = await reg_engine.form_spec(
            {"education_status": status, "participant_type": "full"},
            participant_type="full",
        )
        keys = []
        for step in spec["steps"]:
            composite = step.get("composite") or {}
            keys.extend(part.get("key") for part in composite.get("parts") or [])
        enabled = await reg_engine.enabled_steps(
            {"education_status": status, "participant_type": "full"},
        )
        return keys, enabled

    async def go():
        finished = await parts(_FINISHED, "on")
        studying = await parts(_STUDYING, "on")
        forced = await parts(_FINISHED, "off")
        return finished, studying, forced

    finished, studying, forced = asyncio.run(go())
    assert "university" not in finished[0] and "course" not in finished[0]
    assert "university" not in finished[1] and "course" not in finished[1]
    assert "university" in studying[0] and "course" in studying[0]
    assert "university" in studying[1] and "course" in studying[1]
    assert "university" in forced[0] and "course" in forced[0]
    assert "university" in forced[1] and "course" in forced[1]


def test_city_spb_missing_from_warm_cache_still_starts(tmp_path, monkeypatch):
    import domain.cities as cities

    _use(tmp_path, "uat9_city.db")
    saved = cities.all_cities()
    saved_at = cities._cities_loaded_at
    captured = {}
    orig = reg._start_registration_flow

    async def spy(*args, **kwargs):
        captured["kwargs"] = kwargs
        return await orig(*args, **kwargs)

    monkeypatch.setattr(reg, "_start_registration_flow", spy)

    async def go():
        await db.set_setting("event_city_enabled", "on")
        async with db._connect() as conn:
            await conn.execute(
                "INSERT OR IGNORE INTO cities (code, label, enabled, sort_order, created_at) "
                "VALUES ('spb', 'Санкт-Петербург', 1, 2, '')",
            )
            await conn.execute("UPDATE cities SET enabled = 1 WHERE code = 'spb'")
            await conn.commit()
        cities.set_cities_for_test([{"code": "msk", "label": "Москва", "enabled": True}])
        cities._cities_loaded_at = time.monotonic()
        msg = _Msg(910060)
        await reg.cmd_start(msg, _state(910060), bot=object(), command=_Cmd("city_spb"))
        return _joined(msg)

    try:
        text = asyncio.run(go())
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = saved_at
    assert "недействительна" not in text
    assert captured["kwargs"].get("event_city") == "spb"


def test_delegate_cancels_interview_and_books_again(tmp_path):
    _open(tmp_path)
    first = _slot(starts="2099-01-01 16:00", cap=1)
    second = _slot(starts="2099-01-01 18:00", cap=1)
    third = _slot(starts="2099-01-02 10:00", cap=1)
    run(_person(1))

    async def go():
        await iv_handlers.interview_pick(_Cb(f"iv_pick:{first}", 1))
        move = _Cb(f"iv_moveto:{second}", 1)
        await iv_handlers.interview_move_to(move)
        booking = await interview_db.get_booking(1)
        moved_kb = _callbacks(move.message.edits[-1][1])
        again = _Cb(f"iv_moveto:{third}", 1)
        await iv_handlers.interview_move_to(again)
        refused = again.message.edits[-1][0]
        still = await interview_db.get_booking(1)
        await iv_handlers.interview_cancel_yes(_Cb("iv_cancel_yes", 1))
        gone = await interview_db.get_booking(1)
        await iv_handlers.interview_pick(_Cb(f"iv_pick:{third}", 1))
        rebooked = await interview_db.get_booking(1)
        return booking, moved_kb, refused, still, gone, rebooked

    booking, moved_kb, refused, still, gone, rebooked = run(go())
    assert booking["slot_id"] == second and booking["reschedule_count"] == 1
    assert "iv_cancel" in moved_kb and "iv_move" not in moved_kb
    assert "один раз" in refused.lower()
    assert still["slot_id"] == second
    assert gone is None
    assert rebooked["slot_id"] == third and rebooked["reschedule_count"] == 0


def test_cancel_interview_outside_the_window_frees_the_seat(tmp_path):
    _open(tmp_path)
    slot = _slot()
    run(_person(1))

    async def go():
        await iv_handlers.interview_pick(_Cb(f"iv_pick:{slot}", 1))
        await db.set_setting("interview_window_end", "01.01.2020 00:00")
        yes = _Cb("iv_cancel_yes", 1)
        await iv_handlers.interview_cancel_yes(yes)
        gone = await interview_db.get_booking(1)
        again = _Cb(f"iv_pick:{slot}", 1)
        await iv_handlers.interview_pick(again)
        return gone, yes.message.edits[-1][0], again.message.edits[-1][0]

    gone, cancelled, refused = run(go())
    assert gone is None
    assert "Запись отменена" in cancelled
    assert "Выбери время" not in cancelled
    assert "закрыта" in refused.lower()
