"""X58: исправленный чек не повторяет поздравление и forum.ics.

Письмо об одобрении отдаёт `send_completion_and_bonus`. Подтверждение чека
(`rcpt_confirm`) — единственный транспорт, который шлёт его после оплаты.
Первое подтверждение, если письмо ещё не уходило, отдаёт его. Следующий чек
того же одобрения шлёт только «Оплата подтверждена». Явная переотправка
координатора письмо не глушит. Сбой первой отдачи штамп не ставит.
"""
from __future__ import annotations

import asyncio
import hashlib

from config import config
from database import db
from handlers.applications import admin_moderation
from handlers.reg import reg_schema
from tests._dbtpl import fast_init_db

ADMIN = 900158
UID = 800158
FILE_A = "file-receipt-A"
FILE_B = "file-receipt-B"
PRAISE = "Поздравляем, ты прошёл(-ла) отбор"
APPROVED_AT = "2026-12-01 10:00:00"


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "receipt-once.db")
    fast_init_db()
    config.ADMIN_IDS = [ADMIN]


def _token(file_id: str) -> str:
    return hashlib.sha256(file_id.encode("utf-8")).hexdigest()[:12]


class _State:
    def __init__(self):
        self.data = {}

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **kw):
        self.data.update(kw)

    async def set_state(self, state):
        self.state = state


class _Bot:
    def __init__(self):
        self.messages = []
        self.documents = []
        self.fail_praise = False

    async def send_message(self, chat_id, text=None, **kwargs):
        body = text or ""
        if self.fail_praise and PRAISE in body:
            raise RuntimeError("network")
        self.messages.append((chat_id, body))

    async def send_document(self, chat_id, document, **kwargs):
        self.documents.append((chat_id, getattr(document, "filename", None)))

    async def send_photo(self, chat_id, photo, **kwargs):
        return None


class _Callback:
    def __init__(self, data, bot):
        self.data = data
        self.bot = bot
        self.from_user = type("U", (), {"id": ADMIN})()
        self.message = type("M", (), {"bot": bot, "edit_reply_markup": _noop_edit})()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append(text)


async def _noop_edit(reply_markup=None):
    return None


def _noop_card(monkeypatch):
    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(admin_moderation, "_show_current_receipt_card", _noop)

    import services.scheduler as scheduler_mod
    monkeypatch.setattr(scheduler_mod, "cancel_payment_reminders", lambda user_id: None)
    scheduler_mod._bot = None


async def _settings():
    await db.set_setting("quiet_hours_enabled", "off")
    await db.set_setting("approve_text", PRAISE)
    await db.set_setting("forum_date", "15.10.2026")
    await db.set_setting("reg_bonus_enabled", "off")


async def _seed(file_id, approved_at=APPROVED_AT):
    await db.add_user({
        "telegram_id": UID,
        "full_name": "Делегат",
        "registration_date": "2026-12-01",
        "participant_type": "full",
        "payment_status": "receipt_sent",
        "receipt_file_id": file_id,
    })
    async with db._connect() as conn:
        await conn.execute(
            "UPDATE users SET status = 'approved', approved_at = ? WHERE telegram_id = ?",
            (approved_at, UID),
        )
        await conn.commit()


async def _replace_receipt(file_id):
    """Как загрузка исправленного чека: статус снова receipt_sent, paid_at остаётся."""
    await db.update_payment_status(UID, "receipt_sent", receipt_file_id=file_id)


async def _confirm(bot, file_id):
    callback = _Callback(f"rcpt_confirm:{UID}:{_token(file_id)}", bot)
    await admin_moderation.rcpt_confirm(callback, _State())
    return callback


def _count(bot, needle):
    return sum(1 for _chat, text in bot.messages if needle in (text or ""))


def _ics(bot):
    return [name for _chat, name in bot.documents if name == "forum.ics"]


def test_first_receipt_confirm_sends_praise_and_calendar_once(tmp_path, monkeypatch):
    _ready(tmp_path)
    _noop_card(monkeypatch)
    bot = _Bot()

    async def go():
        await _settings()
        await _seed(FILE_A)
        callback = await _confirm(bot, FILE_A)
        user = await db.get_user(UID)
        return callback.answers, user

    answers, user = asyncio.run(go())
    assert answers[-1] == "Оплата подтверждена"
    assert user["payment_status"] == "paid"
    assert _count(bot, "Оплата подтверждена") == 1
    assert _count(bot, PRAISE) == 1
    assert _ics(bot) == ["forum.ics"]
    assert user["approval_notice_approved_at"] == APPROVED_AT


def test_corrected_receipt_does_not_resend_praise_or_calendar(tmp_path, monkeypatch):
    _ready(tmp_path)
    _noop_card(monkeypatch)
    bot = _Bot()

    async def go():
        await _settings()
        await _seed(FILE_A)
        await _confirm(bot, FILE_A)
        paid_at = (await db.get_user(UID))["paid_at"]
        await _replace_receipt(FILE_B)
        assert (await db.get_user(UID))["paid_at"] == paid_at
        callback = await _confirm(bot, FILE_B)
        user = await db.get_user(UID)
        return callback.answers, user

    answers, user = asyncio.run(go())
    assert answers[-1] == "Оплата подтверждена"
    assert user["payment_status"] == "paid"
    assert user["receipt_file_id"] == FILE_B
    assert _count(bot, "Оплата подтверждена") == 2
    assert _count(bot, PRAISE) == 1
    assert _ics(bot) == ["forum.ics"]
    assert user["approval_notice_approved_at"] == APPROVED_AT


def test_receipt_after_approval_letter_does_not_send_it_again(tmp_path, monkeypatch):
    _ready(tmp_path)
    _noop_card(monkeypatch)
    bot = _Bot()

    async def go():
        await _settings()
        await _seed(FILE_A)
        err = await reg_schema.send_completion_and_bonus(bot, UID, with_menu=False)
        assert err is None
        callback = await _confirm(bot, FILE_A)
        return callback.answers

    answers = asyncio.run(go())
    assert answers[-1] == "Оплата подтверждена"
    assert _count(bot, PRAISE) == 1
    assert _count(bot, "Оплата подтверждена") == 1
    assert _ics(bot) == ["forum.ics"]


def test_new_approval_still_gets_one_letter(tmp_path, monkeypatch):
    _ready(tmp_path)
    _noop_card(monkeypatch)
    bot = _Bot()
    later = "2026-12-11 09:00:00"

    async def go():
        await _settings()
        await _seed(FILE_A)
        await _confirm(bot, FILE_A)
        async with db._connect() as conn:
            await conn.execute(
                "UPDATE users SET approved_at = ? WHERE telegram_id = ?",
                (later, UID),
            )
            await conn.commit()
        await _replace_receipt(FILE_B)
        await _confirm(bot, FILE_B)
        return await db.get_user(UID)

    user = asyncio.run(go())
    assert _count(bot, PRAISE) == 2
    assert _ics(bot) == ["forum.ics", "forum.ics"]
    assert user["approval_notice_approved_at"] == later


def test_failed_letter_stays_pending_for_the_next_confirm(tmp_path, monkeypatch):
    _ready(tmp_path)
    _noop_card(monkeypatch)
    bot = _Bot()
    bot.fail_praise = True

    async def go():
        await _settings()
        await _seed(FILE_A)
        await _confirm(bot, FILE_A)
        user = await db.get_user(UID)
        assert user["payment_status"] == "paid"
        assert user["approval_notice_approved_at"] is None
        bot.fail_praise = False
        await _replace_receipt(FILE_B)
        await _confirm(bot, FILE_B)
        return await db.get_user(UID)

    user = asyncio.run(go())
    assert _count(bot, PRAISE) == 1
    assert _ics(bot) == ["forum.ics"]
    assert _count(bot, "Оплата подтверждена") == 2
    assert user["approval_notice_approved_at"] == APPROVED_AT


def test_coordinator_resend_still_sends_the_letter(tmp_path, monkeypatch):
    _ready(tmp_path)
    _noop_card(monkeypatch)
    bot = _Bot()

    async def go():
        await _settings()
        await _seed(FILE_A)
        await _confirm(bot, FILE_A)
        err = await reg_schema.resend_approve_text(bot, UID)
        return err

    assert asyncio.run(go()) is None
    assert _count(bot, PRAISE) == 2
    assert _ics(bot) == ["forum.ics", "forum.ics"]


def test_quiet_hours_corrected_receipt_does_not_queue_a_second_letter(tmp_path, monkeypatch):
    _ready(tmp_path)
    _noop_card(monkeypatch)
    bot = _Bot()

    async def go():
        await _settings()
        await db.set_setting("quiet_hours_enabled", "on")
        await db.set_setting("quiet_hours_start", "00:00")
        await db.set_setting("quiet_hours_end", "23:59")
        await _seed(FILE_A)
        await _confirm(bot, FILE_A)
        await _replace_receipt(FILE_B)
        await _confirm(bot, FILE_B)
        rows = await db.list_due_delayed_notifications("2030-01-01 00:00:00")
        return [row["payload"].get("text") or "" for row in rows]

    texts = asyncio.run(go())
    assert bot.messages == []
    assert _ics(bot) == ["forum.ics"]
    assert sum(PRAISE in text for text in texts) == 1
    assert sum("Оплата подтверждена" in text for text in texts) == 2
