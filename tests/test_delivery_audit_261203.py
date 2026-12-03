"""Приёмка D017: таймаут после доставки и обрыв утреннего flush не шлют письмо дважды.

Синтетическая БД и подставной транспорт. Текст письма в журнал не пишется.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter

import services.applications.application_effects as application_effects
import services.applications.decision_delivery as decision_delivery
import services.comms.quiet_hours as quiet_hours
import services.infra.miniapp_outbox as miniapp_outbox
from config import config
from database import db
from services.applications.card_journal import journal_html
from services.applications.decision_delivery import UNCERTAIN_OUTCOME
from tests._dbtpl import fast_init_db

ADMIN = 1
SECRET = "секрет письма 261203"


class Cut(BaseException):
    pass


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _inflight():
    decision_delivery._INFLIGHT.clear()
    yield
    decision_delivery._INFLIGHT.clear()


def _ready(tmp_path, name):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()
    config.ADMIN_IDS = [ADMIN]


async def _user(tid, status="approved"):
    await db.add_user({
        "telegram_id": tid,
        "full_name": "Делегат",
        "username": f"u{tid}",
        "registration_date": "2026-12-03 10:00:00",
        "event_city": "msk",
    })
    await db.set_user_status(tid, status)
    await db.set_setting("payment_enabled", "off")


def _silence(monkeypatch):
    async def sleep(_seconds):
        return None

    async def sheet(*_args, **_kwargs):
        return None

    async def bulk(*_args, **_kwargs):
        return None

    monkeypatch.setattr(application_effects.asyncio, "sleep", sleep)
    monkeypatch.setattr(application_effects, "update_status_in_sheet", sheet)
    monkeypatch.setattr(application_effects, "bulk_update_status_in_sheet", bulk)


class _Bot:
    def __init__(self, fail_at=None):
        self.sent: list[int] = []
        self.fail_at = fail_at

    async def send_message(self, chat_id, text, parse_mode=None):
        self.sent.append(int(chat_id))
        if self.fail_at is not None and int(chat_id) == self.fail_at:
            raise TimeoutError("synthetic transport accepted request but response timed out")


def test_timeout_after_send_stays_uncertain_and_is_not_resent(tmp_path, monkeypatch):
    _ready(tmp_path, "timeout.db")
    _silence(monkeypatch)
    decided, mass_a, mass_b, letter = 261203301, 261203302, 261203303, 261203304
    _run(_user(decided, "rejected"))
    _run(_user(mass_a))
    _run(_user(mass_b))
    _run(_user(letter))

    async def no_quiet(_now, _tid):
        return None

    monkeypatch.setattr(quiet_hours, "defer_until", no_quiet)

    async def approve(bot, tid, auto_approved=False):
        await bot.send_message(tid, "решение")
        await bot.send_message(tid, "оплата")
        return TimeoutError("payment step timed out")

    monkeypatch.setattr(
        __import__("handlers.reg.reg_schema", fromlist=["approve_user"]),
        "approve_user",
        approve,
    )

    decided_id = _run(db.enqueue_miniapp_outbox(
        "application_decided",
        {"telegram_id": decided, "status": "rejected", "reason": "synthetic"},
        "2026-12-03 12:00:00",
    ))
    bot = _Bot(fail_at=decided)
    assert _run(miniapp_outbox.drain(bot)) == 1
    assert bot.sent.count(decided) == 1
    assert _run(db.send_ledger_phase(decided_id, decided)) == "uncertain"
    assert _run(db.get_user(decided))["decision_delivery_status"] == "uncertain"
    assert _run(db.get_user(decided))["decision_delivery_error"] == UNCERTAIN_OUTCOME
    assert _run(miniapp_outbox.drain(bot)) == 0
    assert bot.sent.count(decided) == 1

    mass_id = _run(db.enqueue_miniapp_outbox(
        "application_mass_approved", {"ids": [mass_a, mass_b]}, "2026-12-03 12:01:00",
    ))
    mass_bot = _Bot()
    assert _run(miniapp_outbox.drain(mass_bot)) == 1
    assert mass_bot.sent.count(mass_a) == 2
    assert mass_bot.sent.count(mass_b) == 2
    assert _run(db.send_ledger_phase(mass_id, mass_a)) == "uncertain"
    assert _run(db.send_ledger_phase(mass_id, mass_b)) == "uncertain"
    assert _run(db.get_user(mass_b))["decision_delivery_status"] == "uncertain"
    assert _run(miniapp_outbox.drain(mass_bot)) == 0
    assert mass_bot.sent.count(mass_a) == 2
    assert mass_bot.sent.count(mass_b) == 2

    summary = decision_delivery.summarize_deliveries([
        _run(db.get_user(decided)), _run(db.get_user(mass_a)), _run(db.get_user(mass_b)),
    ])
    assert summary["resendable"] == []
    assert {item["tid"] for item in summary["uncertain"]} == {decided, mass_a, mass_b}

    letter_id = _run(db.enqueue_miniapp_outbox(
        "personal_letter",
        {"admin_id": ADMIN, "telegram_id": letter, "text": SECRET},
        "2026-12-03 12:02:00",
    ))

    class LetterBot:
        def __init__(self):
            self.sent: list[int] = []

        async def send_message(self, chat_id, text, parse_mode=None):
            self.sent.append(int(chat_id))
            if int(chat_id) in (letter, ADMIN):
                raise TimeoutError("synthetic")

    letter_bot = LetterBot()
    assert _run(miniapp_outbox.drain(letter_bot)) == 1
    assert letter_bot.sent.count(letter) == 1
    assert _run(db.send_ledger_phase(letter_id, letter)) == "uncertain"
    actions = _run(db.list_admin_actions(letter))
    assert actions[0]["action"] == "letter_outcome_uncertain"
    assert actions[0]["after"] == {"outbox_id": letter_id, "telegram_id": letter}
    blob = json.dumps(actions, ensure_ascii=False)
    assert SECRET not in blob
    html = _run(journal_html(letter))
    assert f"операция {letter_id}" in html
    assert f"адресат {letter}" in html
    assert SECRET not in html
    assert _run(miniapp_outbox.drain(letter_bot)) == 0
    assert letter_bot.sent.count(letter) == 1


def test_bad_request_and_retry_after_stay_retryable(tmp_path, monkeypatch):
    _ready(tmp_path, "refusal.db")
    _silence(monkeypatch)
    blocked, limited = 261203311, 261203312
    _run(_user(blocked))
    _run(_user(limited))

    async def no_quiet(_now, _tid):
        return None

    monkeypatch.setattr(quiet_hours, "defer_until", no_quiet)
    calls = {"n": 0}

    async def approve(_bot, tid, auto_approved=False):
        calls["n"] += 1
        if calls["n"] == 1:
            return TelegramRetryAfter(method=None, message="Too Many Requests", retry_after=1)
        return None

    import handlers.reg.reg_schema as reg_schema
    monkeypatch.setattr(reg_schema, "approve_user", approve)
    outbox_id = _run(db.enqueue_miniapp_outbox(
        "application_mass_approved", {"ids": [limited]}, "2026-12-03 12:00:00",
    ))
    assert _run(miniapp_outbox.drain(_Bot())) == 1
    assert _run(db.send_ledger_phase(outbox_id, limited)) == "failed"
    _run(application_effects.mass_approve_effects(_Bot(), [limited], outbox_id=outbox_id))
    assert calls["n"] == 2
    assert _run(db.send_ledger_phase(outbox_id, limited)) == "acked"

    letter_id = _run(db.enqueue_miniapp_outbox(
        "personal_letter",
        {"admin_id": ADMIN, "telegram_id": blocked, "text": SECRET},
        "2026-12-03 12:03:00",
    ))

    class BadBot:
        def __init__(self):
            self.sent = []

        async def send_message(self, chat_id, text, parse_mode=None):
            self.sent.append(chat_id)
            if chat_id == blocked and self.sent.count(blocked) == 1:
                raise TelegramBadRequest(method=None, message="Bad Request: chat not found")

    bad = BadBot()
    assert _run(miniapp_outbox.drain(bad)) == 1
    assert _run(db.send_ledger_phase(letter_id, blocked)) == "failed"
    stored = json.dumps(_run(db.list_admin_actions(blocked)), ensure_ascii=False)
    assert SECRET not in stored


def test_presend_error_retries_and_keeps_the_tail(tmp_path, monkeypatch):
    _ready(tmp_path, "presend.db")
    _silence(monkeypatch)
    first, second = 261203321, 261203322
    _run(_user(first))
    _run(_user(second))
    sent = []

    async def defer(_now, tid):
        if tid == first:
            raise RuntimeError("lookup before send")
        return None

    async def approve(_bot, tid, auto_approved=False):
        sent.append(tid)
        return None

    import handlers.reg.reg_schema as reg_schema
    monkeypatch.setattr(quiet_hours, "defer_until", defer)
    monkeypatch.setattr(reg_schema, "approve_user", approve)
    outbox_id = _run(db.enqueue_miniapp_outbox(
        "application_mass_approved", {"ids": [first, second]}, "2026-12-03 12:00:00",
    ))
    assert _run(miniapp_outbox.drain(_Bot())) == 1
    assert sent == [second]
    assert _run(db.send_ledger_phase(outbox_id, first)) is None
    assert _run(db.send_ledger_phase(outbox_id, second)) == "acked"
    assert _run(db.get_user(first))["decision_delivery_status"] == "failed"
    assert _run(db.get_user(first))["decision_delivery_error"] != UNCERTAIN_OUTCOME


def test_quiet_crash_after_send_does_not_send_again_and_keeps_the_tail(tmp_path, monkeypatch):
    _ready(tmp_path, "quiet.db")
    _silence(monkeypatch)
    solo, head, tail = 261203331, 261203332, 261203333
    for tid in (solo, head, tail):
        _run(_user(tid))
    quiet = {"on": True}
    sends: list[int] = []

    async def defer(_now, _tid):
        if quiet["on"]:
            return datetime(2026, 12, 4, 8, 0)
        return None

    async def approve(bot, tid, auto_approved=False):
        await bot.send_message(tid, "решение")
        await bot.send_message(tid, "оплата")
        return None

    import handlers.reg.reg_schema as reg_schema
    monkeypatch.setattr(quiet_hours, "defer_until", defer)
    monkeypatch.setattr(reg_schema, "approve_user", approve)
    outbox_id = _run(db.enqueue_miniapp_outbox(
        "application_decided",
        {"telegram_id": solo, "status": "approved", "reason": None},
        "2026-12-03 12:00:00",
    ))
    mass_id = _run(db.enqueue_miniapp_outbox(
        "application_mass_approved", {"ids": [head, tail]}, "2026-12-03 12:01:00",
    ))

    class QuietBot:
        async def send_message(self, chat_id, text, parse_mode=None):
            sends.append(int(chat_id))
            if int(chat_id) in (solo, head) and sends.count(int(chat_id)) == 1:
                raise Cut("after the transport accepted the message")

    import services.scheduler as scheduler
    scheduler._bot = QuietBot()
    assert _run(miniapp_outbox.drain(QuietBot())) == 2
    assert sends == []
    assert _run(db.send_ledger_phase(outbox_id, solo)) == "queued"
    assert _run(db.get_user(solo))["decision_delivery_status"] == "queued"

    async def rows():
        return await db.list_due_delayed_notifications("2026-12-04 09:00:00")

    pending = _run(rows())
    assert {row["user_id"] for row in pending} == {solo, head, tail}
    solo_row = next(row for row in pending if row["user_id"] == solo)
    assert solo_row["payload"]["outbox_id"] == outbox_id

    async def drop_id():
        async with db._connect() as conn:
            await conn.execute(
                "UPDATE delayed_notifications SET payload = ? WHERE id = ?",
                (json.dumps({"status": "approved", "reason": None}), solo_row["id"]),
            )
            await conn.commit()

    _run(drop_id())
    quiet["on"] = False
    with pytest.raises(Cut):
        _run(quiet_hours.flush_due(datetime(2026, 12, 4, 9, 0)))
    assert sends == [solo]
    assert _run(db.send_ledger_phase(outbox_id, solo)) == "queued"
    assert _run(db.send_ledger_phase(-solo_row["id"], solo)) == "uncertain"
    assert _run(db.get_user(solo))["decision_delivery_status"] == "uncertain"

    with pytest.raises(Cut):
        _run(quiet_hours.flush_due(datetime(2026, 12, 4, 9, 0)))
    assert sends == [solo, head]
    assert _run(db.send_ledger_phase(mass_id, head)) == "uncertain"
    assert _run(db.get_user(head))["decision_delivery_status"] == "uncertain"

    _run(quiet_hours.flush_due(datetime(2026, 12, 4, 9, 0)))
    assert sends.count(solo) == 1
    assert sends.count(head) == 1
    assert sends.count(tail) == 2
    assert _run(db.send_ledger_phase(mass_id, tail)) == "acked"
    assert _run(db.get_user(tail))["decision_delivery_status"] == "delivered"
    assert _run(db.get_user(solo))["decision_delivery_status"] == "uncertain"
    _run(quiet_hours.flush_due(datetime(2026, 12, 4, 9, 0)))
    assert sends.count(solo) == 1
    assert sends.count(head) == 1
    assert sends.count(tail) == 2


def test_legacy_delayed_row_still_sends_and_other_kinds_stay(tmp_path, monkeypatch):
    _ready(tmp_path, "legacy.db")
    _silence(monkeypatch)
    tid, other = 261203341, 261203342
    _run(_user(tid, "rejected"))
    sends = []

    class Bot:
        async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
            sends.append((chat_id, text))

    import services.scheduler as scheduler
    scheduler._bot = Bot()

    async def no_quiet(_now, _user):
        return None

    monkeypatch.setattr(quiet_hours, "defer_until", no_quiet)
    due = "2026-12-04 09:00:00"
    _run(db.enqueue_delayed_notification(
        tid, quiet_hours.KIND_APPLICATION_DECISION,
        {"status": "rejected", "reason": "synthetic"},
        due, "2026-12-03 23:00:00", replace=True,
    ))
    _run(db.enqueue_delayed_notification(
        other, quiet_hours.KIND_TEXT, {"text": "обычный текст"},
        due, "2026-12-03 23:00:00", replace=False,
    ))
    assert _run(quiet_hours.flush_due(datetime(2026, 12, 4, 9, 0))) == 2
    assert [chat for chat, _text in sends] == [tid, other]
    assert _run(quiet_hours.flush_due(datetime(2026, 12, 4, 9, 0))) == 0
    assert len(sends) == 2


def test_unlinked_decision_does_not_inherit_personal_ack(tmp_path, monkeypatch):
    """Чужой acked личного письма не закрывает решение. Повтор после обрыва не шлёт."""
    _ready(tmp_path, "identity.db")
    _silence(monkeypatch)
    tid = 261203351
    _run(_user(tid, "rejected"))
    sends: list[int] = []

    class Bot:
        def __init__(self):
            self.die = True

        async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
            sends.append(int(chat_id))
            if self.die:
                raise Cut("after the transport accepted the message")

    bot = Bot()
    import services.scheduler as scheduler
    scheduler._bot = bot

    async def no_quiet(_now, _user):
        return None

    monkeypatch.setattr(quiet_hours, "defer_until", no_quiet)
    letter_id = _run(db.enqueue_miniapp_outbox(
        "personal_letter",
        {"admin_id": ADMIN, "telegram_id": tid, "text": "earlier"},
        "2026-12-03 14:15:00",
    ))
    assert _run(db.claim_send_ledger(letter_id, tid, "already handed"))
    assert _run(db.ack_send_ledger(letter_id, tid))
    due = "2026-12-04 09:00:00"
    row_id = _run(db.enqueue_delayed_notification(
        tid, quiet_hours.KIND_APPLICATION_DECISION,
        {"status": "rejected", "reason": "refused", "outbox_id": 0},
        due, "2026-12-03 22:00:00", replace=True,
    ))
    with pytest.raises(Cut):
        _run(quiet_hours.flush_due(datetime(2026, 12, 4, 9, 0)))
    assert sends == [tid]
    assert _run(db.send_ledger_phase(letter_id, tid)) == "acked"
    assert _run(db.send_ledger_phase(-row_id, tid)) == "uncertain"
    assert _run(db.get_user(tid))["decision_delivery_status"] == "uncertain"
    bot.die = False
    _run(quiet_hours.flush_due(datetime(2026, 12, 4, 9, 0)))
    assert sends == [tid]

    decision_id = _run(db.enqueue_miniapp_outbox(
        "application_decided",
        {"telegram_id": tid, "status": "rejected"},
        "2026-12-03 15:00:00",
    ))
    _run(db.enqueue_delayed_notification(
        tid, quiet_hours.KIND_APPLICATION_DECISION,
        {"status": "rejected", "reason": "refused", "outbox_id": decision_id},
        due, "2026-12-03 23:00:00", replace=True,
    ))
    assert _run(db.send_ledger_phase(decision_id, tid)) is None
    bot.die = True
    with pytest.raises(Cut):
        _run(quiet_hours.flush_due(datetime(2026, 12, 4, 9, 0)))
    assert sends == [tid, tid]
    assert _run(db.send_ledger_phase(decision_id, tid)) == "uncertain"
    assert _run(db.send_ledger_phase(letter_id, tid)) == "acked"
    bot.die = False
    _run(quiet_hours.flush_due(datetime(2026, 12, 4, 9, 0)))
    assert sends == [tid, tid]
    assert _run(db.get_user(tid))["decision_delivery_status"] == "uncertain"
