"""UAT-9 (261211-cub): тип подтверждения, причина отказа, решения при заглушке
рассылок, публикация задания, публичное имя в рейтинге, склонение «балл».

pytest-asyncio нет: async через asyncio.run(), БД — временный SQLite.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from database import db
from domain.game.labels import public_participant_name
from handlers import user_actions as ua_mod
from handlers.game import admin_gamification
from handlers.game.task_reject_notice import notify_task_rejected
from handlers.states import GameSubmit
from services.amb.ambassador_waves import referral_ratio_hint
from services.daily_digest import build_digest_text
from services.game.coins_notify import send_game_decision, send_game_text
from services.infra.ru_plural import points_word
from tests._paths import REPO_ROOT
from tests.test_gamification_delegate_phase9 import (
    ADMIN_ID as CHAT_ADMIN,
    DELEGATE_ID as CHAT_DELEGATE,
    FakeBot,
    FakeCallback,
    FakeDocument,
    FakeMessage,
    FakePhotoSize,
    _db_ready,
    _gs_done,
    _seed_delegate,
    _seed_task,
    _start_submission,
)
from tests.test_miniapp_routes import (
    DELEGATE_ID,
    GAME_MANAGER_ID,
    _cfg,
    _client,
    _hdr,
    _standard_seed,
    _use_tmp_db,
)
from tests.test_miniapp_submissions import _exec, _fetchall, _file_part, _run

DAY = datetime(2026, 12, 11, 15, 0, 0)
REASON = "не тот скрин"
PHONE = "+79991112233"
EMAIL = "leak@example.com"


def _incoming(kind: str) -> FakeMessage:
    if kind == "photo":
        return FakeMessage(photo=[FakePhotoSize("pic-1")])
    if kind == "document":
        return FakeMessage(document=FakeDocument("doc-1"))
    if kind == "link":
        return FakeMessage(text="https://example.com/proof")
    return FakeMessage(text="текстовый ответ")


def _app(tmp_path):
    _use_tmp_db(tmp_path, "uat9_cub.db")
    _standard_seed()
    return _client(_cfg(str(tmp_path / "uat9_cub.db")))


def _web_task(proof_type: str, title: str = "Задание") -> int:
    deadline = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S")
    return _run(db.create_task(
        "Описание", "Light", 10, proof_type, deadline, None, title=title,
    ))


def _web_part(kind: str) -> dict:
    if kind == "photo":
        return _file_part(DELEGATE_ID, "photo", "AgACphotoBIG")
    if kind == "document":
        return _file_part(DELEGATE_ID, "document", "BQACdocument")
    if kind == "link":
        return {"kind": "text", "content": "https://example.com/proof"}
    return {"kind": "text", "content": "текстовый ответ"}


def _submission_count() -> int:
    return len(_run(_fetchall("SELECT id FROM game_submissions")))


def _reject(task_id: int, user_id: int, reason: str | None, content: str = "попытка") -> int:
    sid = asyncio.run(db.create_submission(
        task_id, user_id, "photo", content, "2026-08-01 10:00:00",
    ))
    asyncio.run(db.claim_submission(sid, CHAT_ADMIN, "rejected", reject_reason=reason))
    return sid


class _CardMessage(FakeMessage):
    def __init__(self, user_id=CHAT_DELEGATE):
        super().__init__(user_id=user_id)
        self.text_edited = None
        self.edit_markup = None

    async def edit_text(self, text, parse_mode=None, reply_markup=None):
        self.text_edited = text
        self.edit_markup = reply_markup


def _open_card(task_id: int) -> _CardMessage:
    callback = FakeCallback(f"gtask_open:{task_id}", user_id=CHAT_DELEGATE)
    callback.message = _CardMessage()
    asyncio.run(ua_mod.mytask_open(callback))
    return callback.message


def _patch_queue(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    async def _fake(now, user_id, text, *, sender, **kwargs):
        calls.append({"user_id": user_id, "text": text})
        return True

    monkeypatch.setattr("services.comms.quiet_hours.send_or_queue_text", _fake)
    return calls


# ── G12/G22/G42/G52: тип подтверждения ───────────────────────────────────────

@pytest.mark.parametrize(
    ("proof", "kind", "ok"),
    [
        ("photo", "photo", True),
        ("photo", "text", False),
        ("pdf", "document", True),
        ("pdf", "text", False),
        ("link", "link", True),
        ("link", "text", False),
        ("text", "text", True),
        ("text", "photo", False),
        ("", "text", True),
        ("", "document", True),
    ],
)
def test_chat_proof_gate_keeps_state_on_mismatch(tmp_path, proof, kind, ok):
    _db_ready(tmp_path)
    _seed_delegate()
    task_id = _seed_task(proof_type=proof, deadline_at="2026-12-31 23:59:00")
    state, _callback = _start_submission(task_id)
    message = _incoming(kind)
    asyncio.run(ua_mod.receive_proof(message, FakeBot(), state))

    if ok:
        parts = asyncio.run(state.get_data())["gs_parts"]
        assert [p["kind"] for p in parts] == [kind]
        done = _gs_done(state)
        assert asyncio.run(state.get_state()) is None
        rows = asyncio.run(db.list_all_submissions())
        assert len(rows) == 1 and rows[0]["task_id"] == task_id
        stored = asyncio.run(db.list_submission_parts(rows[0]["id"]))
        assert [p["kind"] for p in stored] == [kind]
        assert "Принято!" in done.message.answers[-1][0]
        return

    assert asyncio.run(state.get_state()) == GameSubmit.proof
    assert (asyncio.run(state.get_data()).get("gs_parts") or []) == []
    assert message.answers[-1][0].startswith("Нужно прислать:")
    _gs_done(state)
    assert asyncio.run(db.list_all_submissions()) == []
    assert asyncio.run(state.get_state()) == GameSubmit.proof


def test_chat_rejects_text_after_a_valid_photo_without_dropping_it(tmp_path):
    _db_ready(tmp_path)
    _seed_delegate()
    task_id = _seed_task(proof_type="photo", deadline_at="2026-12-31 23:59:00")
    state, _callback = _start_submission(task_id)
    asyncio.run(ua_mod.receive_proof(_incoming("photo"), FakeBot(), state))
    text = _incoming("text")
    asyncio.run(ua_mod.receive_proof(text, FakeBot(), state))
    parts = asyncio.run(state.get_data())["gs_parts"]
    assert [p["kind"] for p in parts] == ["photo"]
    assert text.answers[-1][0].startswith("Нужно прислать:")
    assert asyncio.run(state.get_state()) == GameSubmit.proof
    assert asyncio.run(db.list_all_submissions()) == []


def test_chat_finalize_rejects_a_mismatched_draft_without_writing(tmp_path):
    _db_ready(tmp_path)
    _seed_delegate()
    task_id = _seed_task(proof_type="photo", deadline_at="2026-12-31 23:59:00")
    state, _callback = _start_submission(task_id)
    asyncio.run(state.update_data(gs_parts=[{
        "kind": "text", "content": "только текст", "caption": None,
    }]))
    done = _gs_done(state)
    assert done.answers[0][1] is True
    assert done.answers[0][0].startswith("Нужно прислать:")
    assert asyncio.run(state.get_state()) == GameSubmit.proof
    assert asyncio.run(state.get_data())["gs_parts"][0]["content"] == "только текст"
    assert asyncio.run(db.get_active_submission(task_id, CHAT_DELEGATE)) is None
    assert asyncio.run(db.list_all_submissions()) == []


@pytest.mark.parametrize(
    ("proof", "kind", "ok"),
    [
        ("photo", "photo", True),
        ("photo", "text", False),
        ("pdf", "document", True),
        ("pdf", "text", False),
        ("link", "link", True),
        ("link", "text", False),
        ("text", "text", True),
        ("text", "photo", False),
        ("", "text", True),
        ("", "document", True),
    ],
)
def test_miniapp_proof_gate(tmp_path, proof, kind, ok):
    client = _app(tmp_path)
    task_id = _web_task(proof)
    resp = client.post(
        "/app/api/submissions",
        json={"task_id": task_id, "parts": [_web_part(kind)]},
        headers=_hdr(DELEGATE_ID),
    )
    if ok:
        assert resp.status_code == 200, resp.text
        assert _submission_count() == 1
        return
    assert resp.status_code == 400, resp.text
    body = resp.json()
    assert body["reason"] == "wrong_proof"
    assert body["hint"].startswith("Нужно прислать:")
    assert _submission_count() == 0
    assert _run(db.list_unprocessed_miniapp_outbox()) == []


def test_miniapp_one_bad_part_rejects_the_whole_submission(tmp_path):
    client = _app(tmp_path)
    task_id = _web_task("photo")
    resp = client.post(
        "/app/api/submissions",
        json={"task_id": task_id, "parts": [_web_part("photo"), _web_part("text")]},
        headers=_hdr(DELEGATE_ID),
    )
    assert resp.status_code == 400 and resp.json()["reason"] == "wrong_proof"
    assert _submission_count() == 0


# ── B34: причина отказа вместо «новое» ───────────────────────────────────────

def test_rejected_task_shows_the_reason_on_the_bot_card_and_list(tmp_path):
    _db_ready(tmp_path)
    _seed_delegate()
    task_id = _seed_task(text="Стенд", deadline_at="2026-12-31 23:59:00")
    _reject(task_id, CHAT_DELEGATE, REASON)
    listing, _kb = asyncio.run(ua_mod._game_task_list_screen(CHAT_DELEGATE))
    assert "отклонено" in listing and REASON in listing and "новое" not in listing
    card = _open_card(task_id)
    assert f"Статус: отклонено: {REASON}" in card.text_edited
    assert "Статус: новое" not in card.text_edited
    texts = [btn.text for row in card.edit_markup.inline_keyboard for btn in row]
    assert "📤 Сдать" in texts


def test_rejected_reason_is_html_escaped_and_latest_wins(tmp_path):
    _db_ready(tmp_path)
    _seed_delegate()
    task_id = _seed_task(deadline_at="2026-12-31 23:59:00")
    _reject(task_id, CHAT_DELEGATE, "первая", content="раз")
    _reject(task_id, CHAT_DELEGATE, "a<b>", content="два")
    card = _open_card(task_id)
    assert "a&lt;b&gt;" in card.text_edited
    assert "a<b>" not in card.text_edited
    assert "первая" not in card.text_edited


def test_rejected_without_reason_is_not_the_word_none(tmp_path):
    _db_ready(tmp_path)
    _seed_delegate()
    task_id = _seed_task(deadline_at="2026-12-31 23:59:00")
    _reject(task_id, CHAT_DELEGATE, None)
    card = _open_card(task_id)
    assert "Статус: отклонено" in card.text_edited
    assert "None" not in card.text_edited
    assert "новое" not in card.text_edited


def test_approved_card_stays_accepted_after_an_earlier_rejection(tmp_path):
    _db_ready(tmp_path)
    _seed_delegate()
    task_id = _seed_task(deadline_at="2026-12-31 23:59:00")
    _reject(task_id, CHAT_DELEGATE, REASON)
    sid = asyncio.run(db.create_submission(
        task_id, CHAT_DELEGATE, "photo", "ещё", "2026-08-02 10:00:00",
    ))
    claimed = asyncio.run(db.claim_submission(sid, CHAT_ADMIN, "approved", coins_awarded=4))
    assert claimed is True
    stored = asyncio.run(db.get_submission(sid))
    assert stored["status"] == "approved" and stored["coins_awarded"] == 4
    assert asyncio.run(db.count_rejected_submissions(task_id, CHAT_DELEGATE)) == 1
    card = _open_card(task_id)
    assert "принято" in card.text_edited and "+4" in card.text_edited
    assert REASON not in card.text_edited
    assert "Статус: новое" not in card.text_edited


def test_exhausted_list_keeps_the_parenthetical_and_the_reason(tmp_path):
    _db_ready(tmp_path)
    _seed_delegate()
    asyncio.run(db.set_setting("game_resubmit_limit", "1"))
    task_id = _seed_task(text="Лимит", deadline_at="2026-12-31 23:59:00")
    _reject(task_id, CHAT_DELEGATE, REASON)
    task = asyncio.run(db.get_task(task_id))
    line, needs = asyncio.run(ua_mod._render_game_task_line(1, task, None, CHAT_DELEGATE))
    assert "отклонено (попытка 1 из 1)" in line
    assert REASON in line
    assert needs is False


def test_miniapp_rejected_card_and_list_carry_the_reason(tmp_path):
    client = _app(tmp_path)
    task_id = _web_task("photo", title="Стенд")
    sid = _run(db.create_submission(
        task_id, DELEGATE_ID, "photo", "файл", "2026-08-01 10:00:00",
    ))
    _run(db.claim_submission(sid, GAME_MANAGER_ID, "rejected", reject_reason=REASON))
    card = client.get(f"/app/api/tasks/{task_id}", headers=_hdr(DELEGATE_ID))
    assert card.status_code == 200, card.text
    body = card.json()
    assert body["status"] == "rejected"
    assert body["reject_reason"] == REASON
    assert body["status_line"] == f"отклонено: {REASON}"
    assert REASON in body["card_text"]
    assert "новое" not in body["status_line"]
    items = client.get("/app/api/tasks", headers=_hdr(DELEGATE_ID)).json()["items"]
    row = next(item for item in items if item["id"] == task_id)
    assert row["reject_reason"] == REASON and row["status"] == "rejected"


def test_tasks_screen_appends_the_reject_reason():
    text = (REPO_ROOT / "miniapp/static/js/screens/tasks.js").read_text(encoding="utf-8")
    assert "item.reject_reason" in text


# ── B35–B36: решение доходит сквозь заглушку рассылок ────────────────────────

def test_decision_reaches_a_broadcast_mute_and_stops_for_hard_blocks(tmp_path, monkeypatch):
    _db_ready(tmp_path)
    muted = 931001
    hard = 931002
    quiet = 931003
    for uid in (muted, hard, quiet):
        _seed_delegate(uid)
    asyncio.run(db.set_broadcast_mute(muted, DAY.strftime("%Y-%m-%d")))
    asyncio.run(db.set_notice_flag(hard, "game", True))
    asyncio.run(db.set_muted_until(quiet, "2099-01-01 00:00:00"))
    calls = _patch_queue(monkeypatch)

    async def go():
        await send_game_text(muted, "обычное", lambda: None, now=DAY)
        ordinary = len(calls)
        await send_game_decision(muted, "одобрено", lambda: None, now=DAY)
        await send_game_decision(hard, "одобрено", lambda: None, now=DAY)
        await send_game_decision(quiet, "одобрено", lambda: None, now=DAY)
        return ordinary

    ordinary = asyncio.run(go())
    assert ordinary == 0
    assert [row["user_id"] for row in calls] == [muted]


def test_reject_notice_is_queued_when_only_broadcasts_are_muted(tmp_path, monkeypatch):
    _db_ready(tmp_path)
    _seed_delegate()
    task_id = _seed_task(deadline_at="2026-12-31 23:59:00")
    task = asyncio.run(db.get_task(task_id))
    asyncio.run(db.set_broadcast_mute(CHAT_DELEGATE, "2099-01-01"))
    calls = _patch_queue(monkeypatch)
    asyncio.run(notify_task_rejected(FakeBot(), CHAT_DELEGATE, task, REASON))
    assert len(calls) == 1
    assert calls[0]["user_id"] == CHAT_DELEGATE
    assert REASON in calls[0]["text"]
    assert "отклонено" in calls[0]["text"]


def test_reject_notice_is_not_queued_when_the_game_is_muted(tmp_path, monkeypatch):
    _db_ready(tmp_path)
    _seed_delegate()
    task_id = _seed_task(deadline_at="2026-12-31 23:59:00")
    task = asyncio.run(db.get_task(task_id))
    asyncio.run(db.set_notice_flag(CHAT_DELEGATE, "game", True))
    calls = _patch_queue(monkeypatch)
    asyncio.run(notify_task_rejected(FakeBot(), CHAT_DELEGATE, task, REASON))
    assert calls == []


def test_miniapp_approve_notifies_through_a_broadcast_mute(tmp_path, monkeypatch):
    client = _app(tmp_path)
    task_id = _web_task("photo")
    sid = _run(db.create_submission(
        task_id, DELEGATE_ID, "photo", "файл", "2026-08-01 10:00:00",
    ))
    assert asyncio.run(db.set_broadcast_mute(DELEGATE_ID, "2099-01-01")) is True
    calls = _patch_queue(monkeypatch)
    resp = client.post(
        f"/app/api/review/{sid}/approve", json={}, headers=_hdr(GAME_MANAGER_ID),
    )
    assert resp.status_code == 200 and resp.json()["ok"] is True
    assert [row["user_id"] for row in calls] == [DELEGATE_ID]
    assert "одобрено" in calls[0]["text"]


def test_miniapp_approve_stores_the_decision_when_the_game_is_muted(tmp_path, monkeypatch):
    client = _app(tmp_path)
    task_id = _web_task("photo")
    sid = _run(db.create_submission(
        task_id, DELEGATE_ID, "photo", "файл", "2026-08-01 10:00:00",
    ))
    assert asyncio.run(db.set_notice_flag(DELEGATE_ID, "game", True)) is True
    calls = _patch_queue(monkeypatch)
    resp = client.post(
        f"/app/api/review/{sid}/approve", json={}, headers=_hdr(GAME_MANAGER_ID),
    )
    assert resp.status_code == 200 and resp.json()["ok"] is True
    stored = _run(db.get_submission(sid))
    assert stored["status"] == "approved"
    assert calls == []


# ── публикация: успешное сохранение не красится в ошибку ────────────────────

def test_publish_success_does_not_take_the_failure_path():
    text = (REPO_ROOT / "miniapp/static/js/screens/task_edit.js").read_text(encoding="utf-8")
    start = text.index("const publish = async")
    chunk = text[start:text.index("const postBody", start)]
    fail = chunk.index("Не удалось опубликовать")
    ret = chunk.index("return;", fail)
    created = chunk.index("Задание создано")
    nav = chunk.index("navigate(`#/task-edit/${res.id}`)")
    assert fail < ret < created < nav
    assert "say(" not in chunk[ret:nav]


# ── X26: публичное имя ───────────────────────────────────────────────────────

def test_public_participant_name_masks_only_a_numeric_fallback():
    assert public_participant_name("Участник 59", None) == "Участник 59"
    assert public_participant_name("User 900100", None) == "User 900100"
    assert public_participant_name("424890", "nick") == "nick"
    assert public_participant_name("@424890", None) == "Участник"
    assert public_participant_name("424890", "@nick") == "@nick"
    assert public_participant_name("424890", None) == "Участник"
    assert public_participant_name(None, None) == "Участник"
    assert public_participant_name("", "59") == "Участник"
    assert public_participant_name("  ", "  100 ") == "Участник"
    assert public_participant_name("79991112233", None) == "Участник"
    assert public_participant_name("Участник 59", PHONE) == "Участник 59"


def test_leaderboard_bot_and_miniapp_share_the_masked_name(tmp_path):
    client = _app(tmp_path)
    named = 900151
    _run(db.add_user({
        "telegram_id": named,
        "full_name": "Участник 59",
        "registration_date": "2026-08-01",
    }))
    _run(_exec(
        "UPDATE users SET full_name = ?, username = ?, phone = ?, email = ? "
        "WHERE telegram_id = ?",
        ("424890", "777001", PHONE, EMAIL, DELEGATE_ID),
    ))
    _run(db.add_coins(named, 9, "баллы"))
    _run(db.add_coins(DELEGATE_ID, 4, "баллы"))

    resp = client.get("/app/api/leaderboard", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 200, resp.text
    names = [item["name"] for item in resp.json()["items"]]
    rows = _run(db.get_leaderboard(10))
    rendered = asyncio.run(ua_mod.render_leaderboard(rows, DELEGATE_ID, 1, 4))
    bot_names = [
        line.split(". ", 1)[1].split(" — ")[0]
        for line in rendered.splitlines()
        if line[:1].isdigit() and " — " in line
    ]
    assert names == bot_names == ["Участник 59", "Участник"]
    blob = resp.text + rendered
    assert "424890" not in blob and "777001" not in blob
    assert PHONE not in blob and EMAIL not in blob


# ── Y04: балл / балла / баллов ───────────────────────────────────────────────

def _stats_text(tmp_path, coins: int) -> str:
    from tests.test_gamification_stats_phase9 import (
        ADMIN_ID, DELEGATE_A, FakeCallback, _db_ready as _stats_db, _make_task,
    )

    _stats_db(tmp_path)

    async def go():
        task_id = await _make_task(coins=coins)
        sid = await db.create_submission(task_id, DELEGATE_A, "text", "a", "2026-08-14 10:00:00")
        await db.claim_submission(sid, ADMIN_ID, "approved", coins_awarded=coins)
        callback = FakeCallback("admin_game_stats")
        await admin_gamification.show_game_stats(callback)
        return callback.message.answers_sent[-1]

    return asyncio.run(go())


def test_game_stats_declines_one_and_two_points(tmp_path):
    one = _stats_text(tmp_path, 1)
    assert "🪙 Начислено баллов за задания: 1 балл" in one
    assert "1 балла" not in one and "1 баллов" not in one
    two = _stats_text(tmp_path, 2)
    assert "🪙 Начислено баллов за задания: 2 балла" in two


def test_digest_and_referral_hint_decline_points(tmp_path):
    base = {
        "apps_new": 0, "apps_approved": 0, "apps_rejected": 0, "apps_pending": 0,
        "app_managers": [], "game_submissions": 1, "game_reviewed": 1, "game_managers": [],
    }
    one = build_digest_text({**base, "coins_awarded": 1}, {}, day_label="11.12")
    many = build_digest_text({**base, "coins_awarded": 22}, {}, day_label="11.12")
    assert one is not None and "начислено 1 балл" in one
    assert many is not None and "начислено 22 балла" in many
    assert points_word(5) == "баллов"

    _db_ready(tmp_path)
    asyncio.run(db.create_task("T", "Light", 2, "text", "2026-12-31 23:59:00", CHAT_ADMIN))
    asyncio.run(db.set_setting("ambassador_referral_coins", "2"))
    hint = asyncio.run(referral_ratio_hint())
    assert hint is not None and "2 балла" in hint


def test_stats_screen_uses_unit_for_points():
    text = (REPO_ROOT / "miniapp/static/js/screens/stats.js").read_text(encoding="utf-8")
    assert 'unitFor(stats.coins_awarded ?? 0, "баллов")' in text
