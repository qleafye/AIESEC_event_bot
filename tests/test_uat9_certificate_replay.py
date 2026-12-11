"""X66/Y16: старая «Исправить имя» не пишет имя при закрытой выдаче, повтор после
выдачи сразу присылает уже подтверждённое имя и оставляет правку с новым подтверждением."""
from __future__ import annotations

import asyncio
import io
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pypdf import PdfWriter

from config import config
from database import certificates_db as cdb
from database import db
from handlers.forum import certificates as h
from handlers.states import CertificateName

UID = 909240001


def _template() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=842, height=595)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _use_db(tmp_path):
    config.DB_PATH = str(tmp_path / "cert_replay.db")
    asyncio.run(db.init_db())
    asyncio.run(db.add_user({
        "telegram_id": UID, "full_name": "Иванова Анна", "registration_date": "2026-01-01", "event_city": "msk",
    }))


def _checkin(uid: int, day: str):
    conn = sqlite3.connect(config.DB_PATH)
    conn.execute(
        "INSERT INTO checkins (telegram_id, point, scanned_at, source, created_at, day) "
        "VALUES (?, 'entry', ?, 'scan', ?, ?)",
        (uid, f"{day} 10:00:00", f"{day} 10:00:00", day),
    )
    conn.commit()
    conn.close()


def _clear_checkins(uid: int):
    conn = sqlite3.connect(config.DB_PATH)
    conn.execute("DELETE FROM checkins WHERE telegram_id = ?", (uid,))
    conn.commit()
    conn.close()


class _Bot:
    def __init__(self, data: bytes):
        self.data = data

    async def download(self, file_id, destination):
        destination.write(self.data)


class _MemState:
    def __init__(self):
        self.state = None
        self.data: dict = {}

    async def clear(self):
        self.state = None
        self.data = {}

    async def set_state(self, state):
        self.state = state

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **kwargs):
        self.data.update(kwargs)


def _user():
    return SimpleNamespace(id=UID, username="anna", full_name="Anna")


def _message(text: str | None = None, bot=None):
    return SimpleNamespace(
        text=text,
        from_user=_user(),
        answer=AsyncMock(),
        answer_document=AsyncMock(),
        edit_reply_markup=AsyncMock(),
        bot=bot,
    )


def _callback(data: str, bot=None):
    return SimpleNamespace(
        data=data, from_user=_user(), message=_message(bot=bot), answer=AsyncMock(),
    )


def _open():
    asyncio.run(cdb.set_open_at("2020-01-01 00:00"))
    asyncio.run(cdb.set_template("participant", "all", "FILE", 1))


def _text(message) -> str:
    return message.answer.call_args.args[0]


def _datas(message) -> list[str]:
    markup = message.answer.call_args.kwargs.get("reply_markup")
    if markup is None:
        return []
    return [button.callback_data for row in markup.inline_keyboard for button in row]


def test_stale_edit_does_not_ask_or_persist_when_closed(tmp_path):
    _use_db(tmp_path)
    asyncio.run(cdb.set_name(UID, "Старое Имя"))
    state = _MemState()
    cb = _callback("cert_edit")
    asyncio.run(h.certificate_edit(cb, state))
    assert "Напиши имя" not in _text(cb.message)
    assert "пока нет" in _text(cb.message)
    assert state.state is None
    assert asyncio.run(cdb.get_name(UID)) == "Старое Имя"

    _open()
    _checkin(UID, "2026-10-30")
    asyncio.run(h.certificate_edit(_callback("cert_edit"), state))
    assert state.state is CertificateName.waiting
    asyncio.run(cdb.set_open_at(None))
    msg = _message("Новое Имя")
    asyncio.run(h.certificate_name_input(msg, state))
    assert asyncio.run(cdb.get_name(UID)) == "Старое Имя"
    assert state.state is None and state.data == {}
    assert "пока нет" in _text(msg)
    assert msg.answer_document.call_count == 0


def test_edit_and_submission_refused_when_not_entitled(tmp_path):
    _use_db(tmp_path)
    _open()
    asyncio.run(cdb.set_name(UID, "Старое Имя"))
    state = _MemState()
    cb = _callback("cert_edit")
    asyncio.run(h.certificate_edit(cb, state))
    assert "Напиши имя" not in _text(cb.message)
    assert "отмеченных на входе" in _text(cb.message)
    assert state.state is None
    assert asyncio.run(cdb.get_name(UID)) == "Старое Имя"

    state.state = CertificateName.waiting
    msg = _message("Новое Имя")
    asyncio.run(h.certificate_name_input(msg, state))
    assert "отмеченных на входе" in _text(msg)
    assert asyncio.run(cdb.get_name(UID)) == "Старое Имя"
    assert state.data == {}


def test_first_consent_then_instant_resend_and_closed_replay_keeps_name(tmp_path):
    _use_db(tmp_path)
    _open()
    _checkin(UID, "2026-10-30")
    bot = _Bot(_template())
    state = _MemState()

    first = _callback("cert_get", bot)
    asyncio.run(h.certificate_get(first, state))
    assert "Иванова Анна" in _text(first.message)
    assert "Всё верно?" in _text(first.message)
    assert _datas(first.message) == ["cert_ok", "cert_edit"]
    assert first.message.answer_document.call_count == 0

    ok = _callback("cert_ok", bot)
    asyncio.run(h.certificate_send(ok, bot, state))
    doc = ok.message.answer_document.call_args.args[0]
    assert doc.filename == "Сертификат участника — Иванова Анна.pdf"
    assert asyncio.run(cdb.get_name(UID)) == "Иванова Анна"
    assert asyncio.run(cdb.send_counts()) == {"participant": 1}

    again = _callback("cert_get", bot)
    asyncio.run(h.certificate_get(again, state))
    assert "Всё верно?" not in _text(again.message)
    assert "Иванова Анна" in _text(again.message)
    assert _datas(again.message) == ["cert_edit"]
    resent = again.message.answer_document.call_args.args[0]
    assert resent.filename == "Сертификат участника — Иванова Анна.pdf"
    assert asyncio.run(cdb.send_counts()) == {"participant": 1}

    command = _message(bot=bot)
    asyncio.run(h.certificate_command(command, _MemState()))
    assert "Всё верно?" not in _text(command)
    assert command.answer_document.call_count == 1

    asyncio.run(cdb.set_open_at(None))
    closed = _callback("cert_get", bot)
    asyncio.run(h.certificate_get(closed, state))
    assert "пока нет" in _text(closed.message)
    assert closed.message.answer_document.call_count == 0
    assert asyncio.run(cdb.get_name(UID)) == "Иванова Анна"


def test_repeat_rechecks_entitlement(tmp_path):
    _use_db(tmp_path)
    _open()
    _checkin(UID, "2026-10-30")
    bot = _Bot(_template())
    state = _MemState()
    asyncio.run(h.certificate_get(_callback("cert_get", bot), state))
    asyncio.run(h.certificate_send(_callback("cert_ok", bot), bot, state))
    _clear_checkins(UID)

    again = _callback("cert_get", bot)
    asyncio.run(h.certificate_get(again, state))
    assert "отмеченных на входе" in _text(again.message)
    assert again.message.answer_document.call_count == 0
    assert asyncio.run(cdb.get_name(UID)) == "Иванова Анна"


def test_edit_after_issue_confirms_again_and_abandoned_name_is_not_saved(tmp_path):
    _use_db(tmp_path)
    _open()
    _checkin(UID, "2026-10-30")
    bot = _Bot(_template())
    state = _MemState()
    asyncio.run(h.certificate_get(_callback("cert_get", bot), state))
    asyncio.run(h.certificate_send(_callback("cert_ok", bot), bot, state))

    asyncio.run(h.certificate_edit(_callback("cert_edit", bot), state))
    edited = _message("Пётр Петров", bot)
    asyncio.run(h.certificate_name_input(edited, state))
    assert "Пётр Петров" in _text(edited)
    assert "Всё верно?" in _text(edited)
    assert "cert_ok" in _datas(edited)
    assert edited.answer_document.call_count == 0
    assert asyncio.run(cdb.get_name(UID)) == "Иванова Анна"
    assert state.data.get("cert_name") == "Пётр Петров"

    replay = _callback("cert_get", bot)
    asyncio.run(h.certificate_get(replay, state))
    assert "Всё верно?" not in _text(replay.message)
    resent = replay.message.answer_document.call_args.args[0]
    assert resent.filename == "Сертификат участника — Иванова Анна.pdf"
    assert asyncio.run(cdb.get_name(UID)) == "Иванова Анна"
    assert state.data == {}

    asyncio.run(h.certificate_edit(_callback("cert_edit", bot), state))
    typed = _message("Пётр Петров", bot)
    asyncio.run(h.certificate_name_input(typed, state))
    confirmed = _callback("cert_ok", bot)
    asyncio.run(h.certificate_send(confirmed, bot, state))
    assert asyncio.run(cdb.get_name(UID)) == "Пётр Петров"
    saved = confirmed.message.answer_document.call_args.args[0]
    assert saved.filename == "Сертификат участника — Пётр Петров.pdf"
    assert state.data == {}
