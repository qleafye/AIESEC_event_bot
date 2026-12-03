"""D017/U28/Y25: поштучная передача письма из очереди Mini App.

Окно между вызовом Telegram и отметкой исхода / processed_at закрывается журналом
`miniapp_send_ledger`. Занятие пишется ДО вызова. Обрыв до подтверждения оставляет
«исход неизвестен, требуется сверка» и сам письмо не повторяет. Доказанный отказ
забирается снова. Ровно одну внешнюю доставку Telegram обещать нельзя.

Синтетическая БД и подставной транспорт. Чужие kind журнал не трогают.
"""
from __future__ import annotations

import asyncio
import sqlite3

import pytest
from aiogram.exceptions import TelegramForbiddenError

import domain.cities as cities
import handlers.reg.reg_schema as reg_schema
import services.applications.application_effects as application_effects
import services.applications.decision_delivery as decision_delivery
import services.applications.personal_letter as personal_letter
import services.comms.quiet_hours as quiet_hours
import services.infra.miniapp_outbox as miniapp_outbox
from config import config
from database import db
from services.applications.decision_delivery import UNCERTAIN_OUTCOME
from services.sheets.sheet_reconcile import render_report_lines, report_to_csv_bytes
from tests._dbtpl import fast_init_db

PHRASE = "исход неизвестен, требуется сверка"
SECRET = "Секретная строка 2 < 3"
ADMIN_ID = 1
_CITIES = [
    {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
]


class Cut(BaseException):
    """Обрыв процесса. `except Exception` его не глотает и не превращает в отказ."""


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _cities_and_inflight():
    saved = cities.all_cities()
    cities.set_cities_for_test([dict(row) for row in _CITIES])
    decision_delivery._INFLIGHT.clear()
    yield
    decision_delivery._INFLIGHT.clear()
    cities.set_cities_for_test(saved)


def _ready(tmp_path, name="handoff.db"):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()
    config.ADMIN_IDS = [ADMIN_ID]


async def _user(tid, *, status="approved", city="msk", name="Делегат"):
    await db.add_user({
        "telegram_id": tid,
        "full_name": name,
        "username": f"u{tid}",
        "registration_date": "2026-12-03 10:00:00",
        "event_city": city,
    })
    await db.set_user_status(tid, status)


def _enqueue(kind, payload):
    return _run(db.enqueue_miniapp_outbox(kind, payload, "2026-12-03 12:00:00"))


def _quiet_sheet_sleep(monkeypatch, sheets: list, bulks: list):
    async def no_quiet(_now, _tid):
        return None

    async def sheet(tid, label):
        sheets.append((tid, label))

    async def bulk(mapping):
        bulks.append(dict(mapping))

    async def sleep(_seconds):
        return None

    monkeypatch.setattr(quiet_hours, "defer_until", no_quiet)
    monkeypatch.setattr(application_effects, "update_status_in_sheet", sheet)
    monkeypatch.setattr(application_effects, "bulk_update_status_in_sheet", bulk)
    monkeypatch.setattr(application_effects.asyncio, "sleep", sleep)


def _patch_approve(monkeypatch, sent: list, behavior=None):
    async def approve(bot, tid, auto_approved=False):
        sent.append(tid)
        if behavior is not None:
            return await behavior(bot, tid)
        return None

    monkeypatch.setattr(reg_schema, "approve_user", approve)


class _Bot:
    def __init__(self):
        self.messages: list[tuple] = []

    async def send_message(self, chat_id, text, parse_mode=None):
        self.messages.append((chat_id, text, parse_mode))


def _letter_payload(tid, text=SECRET):
    return {"admin_id": ADMIN_ID, "telegram_id": tid, "text": text}


def _decided_payload(tid, status="approved"):
    return {"telegram_id": tid, "status": status, "reason": None}


async def _phase(outbox_id, tid):
    return await db.send_ledger_phase(outbox_id, tid)


async def _writes(tid):
    actions = await db.list_admin_actions(tid)
    return [row for row in actions if row["action"] == "write_message"]


def _report(delivery: dict) -> dict:
    return {
        "user_count": 1,
        "ok": True,
        "error": None,
        "missing_tabs": [],
        "unknown_tabs": [],
        "headerless_tabs": [],
        "missing_rows": [],
        "other_tab_rows": [],
        "duplicate_rows": [],
        "status_mismatch": [],
        "unknown_sheet_ids": [],
        "decision_delivery": delivery,
    }


# ── занятие адресата ────────────────────────────────────────────────────────────────────


def test_claim_is_exclusive_and_only_failed_is_reclaimed(tmp_path):
    _ready(tmp_path, "claim.db")

    async def scenario():
        first, second = await asyncio.gather(
            db.claim_send_ledger(7, 42, PHRASE),
            db.claim_send_ledger(7, 42, PHRASE),
        )
        phase = await _phase(7, 42)
        third = await db.claim_send_ledger(7, 42, PHRASE)
        async with db._connect() as conn:
            async with conn.execute(
                "SELECT detail FROM miniapp_send_ledger WHERE outbox_id = 7 AND telegram_id = 42"
            ) as cur:
                row = await cur.fetchone()
                detail = row[0] if row else None
        await db.ack_send_ledger(7, 42)
        after_ack = await db.claim_send_ledger(7, 42, PHRASE)
        await db.queue_send_ledger(8, 42)
        queued = await db.claim_send_ledger(8, 42, PHRASE)
        await db.fail_send_ledger(9, 42, "бот заблокирован делегатом")
        reclaimed = await db.claim_send_ledger(9, 42, PHRASE)
        return first, second, phase, third, after_ack, queued, reclaimed, detail

    first, second, phase, third, after_ack, queued, reclaimed, detail = _run(scenario())
    assert sorted((first, second)) == [False, True]
    assert phase == "uncertain"
    assert third is False
    assert after_ack is False
    assert queued is False
    assert reclaimed is True
    assert detail == PHRASE
    assert SECRET not in (detail or "")


# ── обрыв до подтверждения адресата ──────────────────────────────────────────────────────


def test_decision_cut_before_ack_is_not_resent(tmp_path, monkeypatch):
    _ready(tmp_path, "before_ack_decision_retry.db")
    tid = 261203102
    _run(_user(tid))
    outbox_id = _enqueue("application_decided", _decided_payload(tid))
    sent: list = []
    sheets: list = []
    _quiet_sheet_sleep(monkeypatch, sheets, [])
    _patch_approve(monkeypatch, sent)
    real_ack = db.ack_send_ledger

    async def cut_ack(*_args, **_kwargs):
        raise Cut("before ack")

    monkeypatch.setattr(db, "ack_send_ledger", cut_ack)
    with pytest.raises(Cut):
        _run(miniapp_outbox.drain(_Bot()))
    monkeypatch.setattr(db, "ack_send_ledger", real_ack)

    done = _run(miniapp_outbox.drain(_Bot()))
    user = _run(db.get_user(tid))
    row = _run(db.get_miniapp_outbox_row(outbox_id))
    assert done == 1
    assert sent == [tid]
    assert _run(_phase(outbox_id, tid)) == "uncertain"
    assert user["decision_delivery_status"] == "uncertain"
    assert user["decision_delivery_error"] == PHRASE
    assert row["processed_at"]
    assert sheets == [(tid, "Одобрена")]


def test_letter_cut_before_ack_tells_operator_and_does_not_resend(tmp_path, monkeypatch):
    _ready(tmp_path, "before_ack_letter.db")
    tid = 261203111
    _run(_user(tid, name="Иван Письмо"))
    outbox_id = _enqueue("personal_letter", _letter_payload(tid))
    bot = _Bot()
    real_ack = db.ack_send_ledger

    async def cut_ack(*_args, **_kwargs):
        raise Cut("before ack")

    monkeypatch.setattr(db, "ack_send_ledger", cut_ack)
    with pytest.raises(Cut):
        _run(miniapp_outbox.drain(bot))
    monkeypatch.setattr(db, "ack_send_ledger", real_ack)

    assert [chat for chat, _text, _mode in bot.messages] == [tid]
    assert _run(_writes(tid)) == []
    assert _run(_phase(outbox_id, tid)) == "uncertain"
    user = _run(db.get_user(tid))
    assert user["decision_delivery_status"] is None

    done = _run(miniapp_outbox.drain(bot))
    delegate = [item for item in bot.messages if item[0] == tid]
    admin = [item for item in bot.messages if item[0] == ADMIN_ID]
    assert done == 1
    assert len(delegate) == 1
    assert any(PHRASE in text for _chat, text, _mode in admin)
    assert _run(_writes(tid)) == []
    assert _run(db.get_miniapp_outbox_row(outbox_id))["processed_at"]
    stored = _run(_ledger_text())
    assert SECRET not in stored
    assert "Секретная строка" not in stored


async def _ledger_text() -> str:
    async with db._connect() as conn:
        async with conn.execute(
            "SELECT COALESCE(detail, '') FROM miniapp_send_ledger"
        ) as cur:
            details = [row[0] for row in await cur.fetchall()]
        async with conn.execute(
            "SELECT COALESCE(last_error, '') FROM miniapp_outbox"
        ) as cur:
            errors = [row[0] for row in await cur.fetchall()]
    return "\n".join(details + errors)


# ── обрыв после подтверждения адресата ───────────────────────────────────────────────────


def test_letter_cut_after_ack_does_not_journal_twice(tmp_path, monkeypatch):
    _ready(tmp_path, "after_ack_letter.db")
    tid = 261203121
    _run(_user(tid))
    outbox_id = _enqueue("personal_letter", _letter_payload(tid))
    bot = _Bot()
    real_mark = personal_letter.mark_sent

    async def mark_then_cut(admin_id, subject_id):
        await real_mark(admin_id, subject_id)
        raise Cut("after ack")

    monkeypatch.setattr(personal_letter, "mark_sent", mark_then_cut)
    with pytest.raises(Cut):
        _run(miniapp_outbox.drain(bot))

    assert _run(_phase(outbox_id, tid)) == "acked"
    assert len(_run(_writes(tid))) == 1
    assert [chat for chat, _text, _mode in bot.messages] == [tid]

    monkeypatch.setattr(personal_letter, "mark_sent", real_mark)
    done = _run(miniapp_outbox.drain(bot))
    assert done == 1
    assert [chat for chat, _text, _mode in bot.messages] == [tid]
    assert len(_run(_writes(tid))) == 1
    assert _run(_phase(outbox_id, tid)) == "acked"


def test_decision_cut_after_ack_stays_delivered(tmp_path, monkeypatch):
    _ready(tmp_path, "after_ack_decision.db")
    tid = 261203122
    _run(_user(tid))
    outbox_id = _enqueue("application_decided", _decided_payload(tid))
    sent: list = []
    sheets: list = []
    _quiet_sheet_sleep(monkeypatch, sheets, [])
    _patch_approve(monkeypatch, sent)
    calls = {"n": 0}

    async def sheet_once(tid_arg, label):
        calls["n"] += 1
        sheets.append((tid_arg, label))
        if calls["n"] == 1:
            raise Cut("after ack")

    monkeypatch.setattr(application_effects, "update_status_in_sheet", sheet_once)
    with pytest.raises(Cut):
        _run(miniapp_outbox.drain(_Bot()))

    user = _run(db.get_user(tid))
    assert sent == [tid]
    assert _run(_phase(outbox_id, tid)) == "acked"
    assert user["decision_delivery_status"] == "delivered"
    assert user["decision_delivery_error"] is None

    done = _run(miniapp_outbox.drain(_Bot()))
    assert done == 1
    assert sent == [tid]
    assert _run(db.get_user(tid))["decision_delivery_status"] == "delivered"
    assert len(sheets) == 2


# ── обрыв до и после отметки outbox ──────────────────────────────────────────────────────


def test_cut_before_outbox_mark_second_drain_does_not_send(tmp_path, monkeypatch):
    _ready(tmp_path, "before_mark.db")
    tid = 261203131
    _run(_user(tid))
    outbox_id = _enqueue("personal_letter", _letter_payload(tid))
    bot = _Bot()
    real_mark = miniapp_outbox.mark_miniapp_outbox_processed
    marks = {"n": 0}

    async def mark_once(ids, stamp):
        marks["n"] += 1
        if marks["n"] == 1:
            raise Cut("before mark")
        await real_mark(ids, stamp)

    monkeypatch.setattr(miniapp_outbox, "mark_miniapp_outbox_processed", mark_once)
    with pytest.raises(Cut):
        _run(miniapp_outbox.drain(bot))

    assert _run(_phase(outbox_id, tid)) == "acked"
    assert _run(db.get_miniapp_outbox_row(outbox_id))["processed_at"] is None
    assert len(_run(_writes(tid))) == 1
    before = len(bot.messages)

    done = _run(miniapp_outbox.drain(bot))
    assert done == 1
    assert len(bot.messages) == before
    assert len(_run(_writes(tid))) == 1
    assert _run(db.get_miniapp_outbox_row(outbox_id))["processed_at"]


def test_cut_after_outbox_mark_second_drain_skips(tmp_path, monkeypatch):
    _ready(tmp_path, "after_mark.db")
    tid = 261203132
    _run(_user(tid))
    outbox_id = _enqueue("application_decided", _decided_payload(tid))
    sent: list = []
    sheets: list = []
    _quiet_sheet_sleep(monkeypatch, sheets, [])
    _patch_approve(monkeypatch, sent)
    real_mark = miniapp_outbox.mark_miniapp_outbox_processed

    async def mark_then_cut(ids, stamp):
        await real_mark(ids, stamp)
        raise Cut("after mark")

    monkeypatch.setattr(miniapp_outbox, "mark_miniapp_outbox_processed", mark_then_cut)
    with pytest.raises(Cut):
        _run(miniapp_outbox.drain(_Bot()))

    assert sent == [tid]
    assert _run(_phase(outbox_id, tid)) == "acked"
    assert _run(db.get_miniapp_outbox_row(outbox_id))["processed_at"]
    assert _run(db.get_user(tid))["decision_delivery_status"] == "delivered"

    monkeypatch.setattr(miniapp_outbox, "mark_miniapp_outbox_processed", real_mark)
    done = _run(miniapp_outbox.drain(_Bot()))
    assert done == 0
    assert sent == [tid]


# ── пачка: уже закрытые не повторяются, хвост продолжается ──────────────────────────────


def test_acked_ledger_catches_the_card_up_without_another_send(tmp_path, monkeypatch):
    _ready(tmp_path, "catchup.db")
    tid = 261203133
    _run(_user(tid))
    outbox_id = _enqueue("application_decided", _decided_payload(tid))
    sent: list = []
    sheets: list = []
    _quiet_sheet_sleep(monkeypatch, sheets, [])
    _patch_approve(monkeypatch, sent)
    real_record = db.record_decision_delivery

    async def flaky(subject, decision, status, error=None):
        if status == "delivered":
            raise RuntimeError("card write failed")
        await real_record(subject, decision, status, error)

    real_mark = miniapp_outbox.mark_miniapp_outbox_processed

    async def cut_mark(_ids, _stamp):
        raise Cut("before mark")

    monkeypatch.setattr(db, "record_decision_delivery", flaky)
    monkeypatch.setattr(miniapp_outbox, "mark_miniapp_outbox_processed", cut_mark)
    with pytest.raises(Cut):
        _run(miniapp_outbox.drain(_Bot()))
    assert sent == [tid]
    assert _run(_phase(outbox_id, tid)) == "acked"
    assert _run(db.get_user(tid))["decision_delivery_status"] == "uncertain"
    assert _run(db.get_miniapp_outbox_row(outbox_id))["processed_at"] is None

    monkeypatch.setattr(db, "record_decision_delivery", real_record)
    monkeypatch.setattr(miniapp_outbox, "mark_miniapp_outbox_processed", real_mark)
    assert _run(miniapp_outbox.drain(_Bot())) == 1
    assert sent == [tid]
    assert _run(db.get_user(tid))["decision_delivery_status"] == "delivered"
    assert _run(db.get_user(tid))["decision_delivery_error"] is None


def test_mass_cut_mid_batch_continues_the_rest(tmp_path, monkeypatch):
    _ready(tmp_path, "mass_continue.db")
    first, second, third = 261203141, 261203142, 261203143
    for tid in (first, second, third):
        _run(_user(tid))
    outbox_id = _enqueue("application_mass_approved", {"ids": [first, second, third]})
    sent: list = []
    bulks: list = []
    _quiet_sheet_sleep(monkeypatch, [], bulks)

    async def approve(_bot, tid, auto_approved=False):
        sent.append(tid)
        if tid == second and sent.count(second) == 1:
            raise Cut("mid batch")
        return None

    monkeypatch.setattr(reg_schema, "approve_user", approve)
    with pytest.raises(Cut):
        _run(miniapp_outbox.drain(_Bot()))

    assert sent == [first, second]
    assert _run(_phase(outbox_id, first)) == "acked"
    assert _run(_phase(outbox_id, second)) == "uncertain"
    assert _run(_phase(outbox_id, third)) is None
    assert _run(db.get_user(second))["decision_delivery_error"] == PHRASE
    assert _run(db.get_miniapp_outbox_row(outbox_id))["processed_at"] is None
    assert bulks == []

    done = _run(miniapp_outbox.drain(_Bot()))
    assert done == 1
    assert sent == [first, second, third]
    assert sent.count(second) == 1
    assert _run(_phase(outbox_id, second)) == "uncertain"
    assert _run(_phase(outbox_id, third)) == "acked"
    assert _run(db.get_user(first))["decision_delivery_status"] == "delivered"
    assert _run(db.get_user(second))["decision_delivery_status"] == "uncertain"
    assert _run(db.get_user(third))["decision_delivery_status"] == "delivered"
    assert len(bulks) == 1
    assert set(bulks[0]) == {str(first), str(second), str(third)}


# ── два исполнителя ──────────────────────────────────────────────────────────────────────


def test_concurrent_drain_sends_each_recipient_once(tmp_path, monkeypatch):
    _ready(tmp_path, "concurrent.db")
    first, second = 261203151, 261203152
    for tid in (first, second):
        _run(_user(tid))
    outbox_id = _enqueue("application_mass_approved", {"ids": [first, second]})
    sent: list = []
    bulks: list = []
    _quiet_sheet_sleep(monkeypatch, [], bulks)
    started = asyncio.Event()
    release = asyncio.Event()

    async def approve(_bot, tid, auto_approved=False):
        sent.append(tid)
        if tid == first and sent.count(first) == 1:
            started.set()
            await release.wait()
        return None

    monkeypatch.setattr(reg_schema, "approve_user", approve)

    async def both():
        left = asyncio.create_task(miniapp_outbox.drain(_Bot()))
        right = asyncio.create_task(miniapp_outbox.drain(_Bot()))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
        except TimeoutError as exc:
            release.set()
            await asyncio.gather(left, right, return_exceptions=True)
            raise AssertionError(f"передача не началась, sent={sent}") from exc
        release.set()
        return await asyncio.gather(left, right)

    done = _run(both())
    assert sum(done) >= 1
    assert sent.count(first) == 1
    assert sent.count(second) == 1
    assert _run(_phase(outbox_id, first)) == "acked"
    assert _run(_phase(outbox_id, second)) == "acked"
    assert _run(db.get_miniapp_outbox_row(outbox_id))["processed_at"]


def test_concurrent_drain_letters_once(tmp_path, monkeypatch):
    _ready(tmp_path, "concurrent_letter.db")
    tid = 261203153
    _run(_user(tid))
    outbox_id = _enqueue("personal_letter", _letter_payload(tid, text="Короткое письмо"))
    started = asyncio.Event()
    release = asyncio.Event()
    delegate_sends = []

    class Bot:
        def __init__(self):
            self.messages = []

        async def send_message(self, chat_id, text, parse_mode=None):
            self.messages.append((chat_id, text))
            if chat_id != tid:
                return
            delegate_sends.append(chat_id)
            if len(delegate_sends) == 1:
                started.set()
                await release.wait()

    async def both():
        bots = [Bot(), Bot()]
        left = asyncio.create_task(miniapp_outbox.drain(bots[0]))
        right = asyncio.create_task(miniapp_outbox.drain(bots[1]))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
        except TimeoutError as exc:
            release.set()
            await asyncio.gather(left, right)
            raise AssertionError(f"письмо не началось, sends={delegate_sends}") from exc
        release.set()
        await asyncio.gather(left, right)
        return bots

    bots = _run(both())
    assert len(delegate_sends) == 1
    assert _run(_phase(outbox_id, tid)) == "acked"
    admin_texts = [
        text for bot in bots for chat, text in bot.messages if chat == ADMIN_ID
    ]
    # Проигравший может увидеть ещё открытую фазу и сказать фразу, пока победитель в вызове.
    assert all(SECRET not in text for text in admin_texts)


# ── отрицательный контроль ───────────────────────────────────────────────────────────────


def test_letter_forbidden_is_retryable_not_uncertain(tmp_path):
    _ready(tmp_path, "forbidden_letter.db")
    tid = 261203161
    _run(_user(tid))
    outbox_id = _enqueue("personal_letter", _letter_payload(tid, text="Обычный текст"))
    attempts = {"n": 0}

    class Bot:
        def __init__(self):
            self.messages = []

        async def send_message(self, chat_id, text, parse_mode=None):
            self.messages.append((chat_id, text))
            if chat_id != tid:
                return
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise TelegramForbiddenError(
                    method=None, message="Forbidden: bot was blocked by the user",
                )

    bot = Bot()
    assert _run(miniapp_outbox.drain(bot)) == 1
    assert attempts["n"] == 1
    assert _run(_phase(outbox_id, tid)) == "failed"
    user = _run(db.get_user(tid))
    assert user["decision_delivery_status"] is None

    # Тот же ряд очереди уже помечен разобранным. Повтор — прямой вызов той же передачи.
    _run(personal_letter.deliver_text(bot, _letter_payload(tid, text="Обычный текст"), outbox_id=outbox_id))
    assert attempts["n"] == 2
    assert _run(_phase(outbox_id, tid)) == "acked"
    assert len(_run(_writes(tid))) == 1


def test_mass_proven_refusal_is_retried(tmp_path, monkeypatch):
    _ready(tmp_path, "refusal.db")
    tid = 261203162
    _run(_user(tid))
    outbox_id = _enqueue("application_mass_approved", {"ids": [tid]})
    sent: list = []
    bulks: list = []
    _quiet_sheet_sleep(monkeypatch, [], bulks)
    forbidden = TelegramForbiddenError(
        method=None, message="Forbidden: bot was blocked by the user",
    )

    async def approve(_bot, subject, auto_approved=False):
        sent.append(subject)
        if len(sent) == 1:
            return forbidden
        return None

    monkeypatch.setattr(reg_schema, "approve_user", approve)
    _run(application_effects.mass_approve_effects(_Bot(), [tid], outbox_id=outbox_id))
    assert _run(_phase(outbox_id, tid)) == "failed"
    assert _run(db.get_user(tid))["decision_delivery_status"] == "failed"

    _run(application_effects.mass_approve_effects(_Bot(), [tid], outbox_id=outbox_id))
    assert sent == [tid, tid]
    assert _run(_phase(outbox_id, tid)) == "acked"
    assert _run(db.get_user(tid))["decision_delivery_status"] == "delivered"
    assert len(bulks) == 2


def test_uncertain_crash_is_not_retried_by_same_outbox(tmp_path, monkeypatch):
    _ready(tmp_path, "uncertain_direct.db")
    tid = 261203163
    _run(_user(tid))
    outbox_id = 77
    sent: list = []
    _quiet_sheet_sleep(monkeypatch, [], [])
    real_ack = db.ack_send_ledger

    async def approve(_bot, subject, auto_approved=False):
        sent.append(subject)
        return None

    async def cut_ack(*_args, **_kwargs):
        raise Cut("ambiguous")

    monkeypatch.setattr(reg_schema, "approve_user", approve)
    monkeypatch.setattr(db, "ack_send_ledger", cut_ack)
    with pytest.raises(Cut):
        _run(application_effects.mass_approve_effects(_Bot(), [tid], outbox_id=outbox_id))
    monkeypatch.setattr(db, "ack_send_ledger", real_ack)

    _run(application_effects.mass_approve_effects(_Bot(), [tid], outbox_id=outbox_id))
    assert sent == [tid]
    assert _run(_phase(outbox_id, tid)) == "uncertain"
    assert _run(db.get_user(tid))["decision_delivery_error"] == PHRASE


def test_presend_quiet_hours_error_is_kept_and_not_frozen(tmp_path, monkeypatch):
    _ready(tmp_path, "presend.db")
    tid = 261203171
    _run(_user(tid))
    outbox_id = _enqueue("application_decided", _decided_payload(tid))
    sent: list = []
    sheets: list = []
    _quiet_sheet_sleep(monkeypatch, sheets, [])
    _patch_approve(monkeypatch, sent)
    state = {"raise": True}
    real_defer = quiet_hours.defer_until

    async def maybe(now, user_id):
        if state["raise"]:
            raise RuntimeError("quiet-lookup-broke")
        return await real_defer(now, user_id)

    monkeypatch.setattr(quiet_hours, "defer_until", maybe)
    assert _run(miniapp_outbox.drain(_Bot())) == 0
    row = _run(db.get_miniapp_outbox_row(outbox_id))
    assert "quiet-lookup-broke" in (row["last_error"] or "")
    assert SECRET not in (row["last_error"] or "")
    assert _run(_phase(outbox_id, tid)) is None
    assert _run(db.get_user(tid))["decision_delivery_status"] is None
    assert sent == []

    state["raise"] = False
    assert _run(miniapp_outbox.drain(_Bot())) == 1
    assert sent == [tid]
    assert _run(_phase(outbox_id, tid)) == "acked"
    assert _run(db.get_user(tid))["decision_delivery_status"] == "delivered"


def test_letter_gate_error_does_not_claim(tmp_path, monkeypatch):
    _ready(tmp_path, "gate.db")
    tid = 261203172
    _run(_user(tid))
    outbox_id = _enqueue("personal_letter", _letter_payload(tid))

    async def broken(_admin_id, _tid):
        raise RuntimeError("gate-broke-before-send")

    monkeypatch.setattr(personal_letter, "gate", broken)
    assert _run(miniapp_outbox.drain(_Bot())) == 0
    row = _run(db.get_miniapp_outbox_row(outbox_id))
    assert "gate-broke-before-send" in (row["last_error"] or "")
    assert SECRET not in (row["last_error"] or "")
    assert _run(_phase(outbox_id, tid)) is None
    assert _run(_ledger_text()).count("uncertain") == 0


def test_historical_null_sends_once_and_delivered_without_ledger_does_not(tmp_path, monkeypatch):
    _ready(tmp_path, "historical.db")
    fresh, handed = 261203181, 261203182
    _run(_user(fresh))
    _run(_user(handed))
    _run(db.record_decision_delivery(handed, "approved", "delivered"))
    outbox_id = _enqueue("application_mass_approved", {"ids": [handed, fresh]})
    sent: list = []
    bulks: list = []
    _quiet_sheet_sleep(monkeypatch, [], bulks)
    _patch_approve(monkeypatch, sent)

    assert _run(miniapp_outbox.drain(_Bot())) == 1
    assert sent == [fresh]
    assert _run(_phase(outbox_id, handed)) is None
    assert _run(_phase(outbox_id, fresh)) == "acked"
    assert _run(db.get_user(handed))["decision_delivery_status"] == "delivered"
    assert _run(db.get_user(fresh))["decision_delivery_status"] == "delivered"
    assert len(bulks) == 1
    assert set(bulks[0]) == {str(handed), str(fresh)}

    sent.clear()
    assert _run(miniapp_outbox.drain(_Bot())) == 0
    assert sent == []


def test_resend_does_not_touch_uncertain(tmp_path, monkeypatch):
    _ready(tmp_path, "resend.db")
    tid = 261203183
    _run(_user(tid, name="Сверка"))
    _run(db.record_decision_delivery(tid, "approved", "uncertain", PHRASE))
    calls = []

    async def resend_text(_bot, subject):
        calls.append(subject)
        return None

    async def sleep(_seconds):
        return None

    monkeypatch.setattr(reg_schema, "resend_approve_text", resend_text)
    monkeypatch.setattr(decision_delivery.asyncio, "sleep", sleep)
    result = _run(decision_delivery.resend_undelivered_decisions(_Bot(), by_admin=ADMIN_ID))
    assert result["ok"] is True
    assert result["total"] == 0
    assert calls == []


def test_uncertain_bucket_report_and_failure_line():
    user = {
        "telegram_id": 5,
        "status": "approved",
        "decision_delivery_status": "uncertain",
        "decision_delivery_error": PHRASE,
        "full_name": "Имя",
        "username": "name",
        "event_city": "msk",
    }
    unknown = {
        "telegram_id": 6,
        "status": "approved",
        "decision_delivery_status": None,
        "full_name": "Пусто",
        "username": "old",
        "event_city": "msk",
    }
    summary = decision_delivery.summarize_deliveries([user, unknown])
    assert [it["tid"] for it in summary["uncertain"]] == [5]
    assert [it["tid"] for it in summary["unknown"]] == [6]
    assert summary["resendable"] == []
    assert summary["failed"] == []
    all_tids = {it["tid"] for cat in summary.values() for it in cat}
    assert all_tids == {5, 6}
    line = decision_delivery.failure_line(user)
    assert PHRASE in line
    assert "не дошло" not in line
    lines = render_report_lines(_report(summary))
    assert any(PHRASE in row for row in lines)
    assert any("неизвестно (до учёта доставки): 1" in row for row in lines)
    csv_text = report_to_csv_bytes(_report(summary)).decode("utf-8-sig")
    assert PHRASE in csv_text
    assert UNCERTAIN_OUTCOME == PHRASE


def test_task_changed_does_not_write_ledger(tmp_path, monkeypatch):
    _ready(tmp_path, "other_kind.db")
    monkeypatch.setattr(miniapp_outbox, "request_resync", lambda *args, **kwargs: None)
    outbox_id = _enqueue("task_changed", {})
    assert _run(miniapp_outbox.drain(_Bot())) == 1
    assert _run(db.get_miniapp_outbox_row(outbox_id))["processed_at"]
    text = _run(_ledger_text())
    assert text.strip() == "" or "uncertain" not in text
    async def count():
        async with db._connect() as conn:
            async with conn.execute("SELECT COUNT(*) FROM miniapp_send_ledger") as cur:
                return (await cur.fetchone())[0]
    assert _run(count()) == 0


def test_legacy_sqlite_gains_ledger_without_rewriting_history(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE miniapp_outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            processed_at TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO miniapp_outbox (kind, payload, created_at) VALUES (?, ?, ?)",
        ("task_changed", "{}", "2020-01-01 00:00:00"),
    )
    conn.commit()
    conn.close()

    config.DB_PATH = str(path)
    config.ADMIN_IDS = [ADMIN_ID]
    _run(db.init_db())

    async def snapshot():
        async with db._connect() as raw:
            async with raw.execute("PRAGMA table_info(miniapp_outbox)") as cur:
                cols = {row[1] for row in await cur.fetchall()}
            async with raw.execute(
                "SELECT kind, payload FROM miniapp_outbox WHERE id = 1"
            ) as cur:
                historical = tuple(await cur.fetchone())
            async with raw.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'miniapp_send_ledger'"
            ) as cur:
                ledger = await cur.fetchone()
            async with raw.execute("SELECT COUNT(*) FROM miniapp_send_ledger") as cur:
                ledger_rows = (await cur.fetchone())[0]
        return cols, historical, ledger, ledger_rows

    cols, historical, ledger, ledger_rows = _run(snapshot())
    assert cols == {
        "id", "kind", "payload", "created_at", "processed_at", "attempts", "last_error",
    }
    assert historical == ("task_changed", "{}")
    assert ledger is not None
    assert ledger_rows == 0

    _run(_user(261203191))
    assert _run(db.get_user(261203191))["decision_delivery_status"] is None
    _run(db.init_db())
    assert _run(db.get_user(261203191))["decision_delivery_status"] is None
    _cols, historical_again, _ledger, ledger_rows_again = _run(snapshot())
    assert historical_again == ("task_changed", "{}")
    assert ledger_rows_again == 0


def test_mass_known_error_does_not_stop_the_batch(tmp_path, monkeypatch):
    """Неизвестный исход внешнего вызова — не отказ. Соседи идут дальше, повтор сам не шлёт."""
    _ready(tmp_path, "known_error.db")
    first, second, third = 261203201, 261203202, 261203203
    for tid in (first, second, third):
        _run(_user(tid))
    outbox_id = _enqueue("application_mass_approved", {"ids": [first, second, third]})
    sent: list = []
    bulks: list = []
    _quiet_sheet_sleep(monkeypatch, [], bulks)

    async def approve(_bot, tid, auto_approved=False):
        sent.append(tid)
        if tid == second:
            raise RuntimeError("telegram-said-no")
        return None

    monkeypatch.setattr(reg_schema, "approve_user", approve)
    assert _run(miniapp_outbox.drain(_Bot())) == 1
    assert sent == [first, second, third]
    assert _run(_phase(outbox_id, first)) == "acked"
    assert _run(_phase(outbox_id, second)) == "uncertain"
    assert _run(_phase(outbox_id, third)) == "acked"
    assert _run(db.get_user(second))["decision_delivery_status"] == "uncertain"
    assert _run(db.get_user(second))["decision_delivery_error"] == PHRASE
    assert len(bulks) == 1
    sent.clear()
    assert _run(miniapp_outbox.drain(_Bot())) == 0
    assert sent == []
