"""CR-01 / WR-09: external registration notices stay in the event city, and an
unasked yes/no is not stored as «Нет».

Public `capability_holders` still returns the old other-city list. Delivery of
`moderate_reg` does not.
"""
from __future__ import annotations

import asyncio
import logging

import pytest
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
from database import ext_forms_db as ef
from services.access.capability_holders import capability_holders
from services.delegations import delegations as dlg
from services.ext_forms import ext_forms_registration as reg
from services.registration.reg_finalize import full_application_messages
from services.reg_digest import notify_application
from tests._dbtpl import fast_init_db

MSK = 64001
SPB = 64002
GENERAL = 64003
ADMIN = 64004
DELEGATE = 64010
EXPLICIT = 64011
PHONE = "PHONE-SPB-900111"
SECRET = "NAME-SPB-SECRET"


def _run(coro):
    return asyncio.run(coro)


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))


def _ready(tmp_path, monkeypatch, name):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / name))
    monkeypatch.setattr(config, "ADMIN_IDS", [])
    fast_init_db()
    bot = FakeBot()
    dlg.init(bot, MemoryStorage())
    return bot


async def _staff(pairs, *, schema):
    await db.set_setting("event_city_enabled", "on")
    await db.set_setting("event_season", "YL 26/2")
    await db.set_setting("reg_submit_notify_mode", "each")
    await db.set_setting("reg_submit_notify_format", "full")
    for uid, city in pairs:
        await db.add_staff(uid, "reg_manager", None, city=city)
    if schema == "new":
        await db.migrate_staff_assignments()


async def _external(bot, *, name, phone=PHONE):
    fid = await ef.create_form(
        platform="yandex", external_id=f"ext-{DELEGATE}-{name[:12]}", title="Отбор СПб",
        key_username_q="u", key_phone_q="p", purpose="registration", reg_q_fullname="f",
    )
    await ef.set_form_reg_city(fid, "spb")
    await ef.set_form_reg_approve(fid, "queue")
    await db.mark_reg_started(DELEGATE, "SpbUser")
    items = [
        {"q": "f", "label": "ФИО", "value": name},
        {"q": "p", "label": "Телефон", "value": phone},
        {"q": "u", "label": "Ник", "value": "@SpbUser"},
    ]
    await ef.upsert_columns(fid, [(i["q"], i["label"]) for i in items])
    await ef.insert_answer(
        form_id=fid, answer_id="a1", answered_at="2026-12-20 12:00:00",
        received_at="2026-12-20 12:00:01", payload=items, raw=None,
        matched_telegram_id=None, match_how=None,
    )
    await reg.on_answer_available(fid, "a1")
    return bot


def _card_parts(bot):
    return [
        (cid, text) for cid, text in bot.sent
        if "Новая регистрация" in text or "продолжение" in text
    ]


@pytest.mark.parametrize("schema", ["old", "new"])
@pytest.mark.parametrize("local", [False, True])
def test_external_entry_recipients(tmp_path, monkeypatch, caplog, schema, local):
    bot = _ready(tmp_path, monkeypatch, f"{schema}-{local}.db")
    caplog.set_level(logging.ERROR)
    staff = [(MSK, "msk")]
    if local:
        staff.append((SPB, "spb"))
    _run(_staff(staff, schema=schema))
    legacy = set(_run(capability_holders("moderate_reg", city="spb")))
    receipts = set(_run(capability_holders("moderate_receipts", city="spb")))
    if schema == "old" and not local:
        assert MSK in legacy
        assert MSK in receipts
    if schema == "new" and not local:
        assert MSK not in legacy

    name = SECRET + ("Д" * 4500)
    _run(_external(bot, name=name))
    user = _run(db.get_user(DELEGATE))
    assert user["work_status"] is None
    assert user["is_ambassador_candidate"] is None
    assert user["phone"] == PHONE
    card = "\n".join(full_application_messages(user))
    assert "Амбассадор: Нет" not in card
    assert "Работа: Нет" not in card

    parts = _card_parts(bot)
    allowed = {SPB} if local else set()
    if not local:
        assert parts == []
        assert PHONE not in caplog.text and SECRET not in caplog.text
        assert "delivery skipped" in caplog.text
        return
    by_text = {}
    for cid, text in parts:
        assert cid in allowed
        by_text.setdefault(text, set()).add(cid)
    assert len(by_text) >= 2
    assert all(recipients == allowed for recipients in by_text.values())
    assert any(PHONE in text for text in by_text)
    assert MSK not in {cid for cid, _text in parts}
    assert "delivery skipped" not in caplog.text


def test_general_admin_receives_each_part_other_city_does_not(tmp_path, monkeypatch, caplog):
    bot = _ready(tmp_path, monkeypatch, "general.db")
    caplog.set_level(logging.ERROR)
    _run(_staff([(MSK, "msk"), (GENERAL, None)], schema="old"))
    _run(_external(bot, name=SECRET + ("Д" * 4500)))
    parts = _card_parts(bot)
    by_text = {}
    for cid, text in parts:
        by_text.setdefault(text, set()).add(cid)
    assert len(by_text) >= 2
    assert all(recipients == {GENERAL} for recipients in by_text.values())
    assert any(PHONE in text for text in by_text)
    assert PHONE not in caplog.text


def test_bootstrap_admin_receives_when_no_local_moderator(tmp_path, monkeypatch):
    bot = _ready(tmp_path, monkeypatch, "admin.db")
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])
    _run(_staff([(MSK, "msk")], schema="old"))
    _run(_external(bot, name=SECRET + ("Д" * 4500)))
    parts = _card_parts(bot)
    assert parts
    assert {cid for cid, _text in parts} == {ADMIN}
    assert PHONE in "".join(text for _cid, text in parts)
    assert MSK not in {cid for cid, _text in parts}


def test_full_notice_skipped_when_city_unresolved(tmp_path, monkeypatch, caplog):
    bot = _ready(tmp_path, monkeypatch, "nocity.db")
    caplog.set_level(logging.ERROR)
    _run(_staff([(MSK, "msk")], schema="old"))
    secret = "CARD-SECRET-UNRESOLVED"

    async def go():
        await db.add_user({
            "telegram_id": DELEGATE,
            "username": "@nobody",
            "full_name": secret,
            "phone": secret,
            "registration_date": "2026-12-20 12:00:00",
            "event_city": None,
        })
        await notify_application(bot, telegram_id=DELEGATE, admin_text=secret, city_raw=None)

    _run(go())
    assert bot.sent == []
    assert secret not in caplog.text
    assert "full notice skipped" in caplog.text


def test_missing_answer_is_not_explicit_no(tmp_path, monkeypatch):
    bot = _ready(tmp_path, monkeypatch, "yesno.db")
    _run(_staff([(SPB, "spb")], schema="old"))
    _run(_external(bot, name="Без ответа", phone=PHONE))

    async def explicit():
        await db.add_user({
            "telegram_id": EXPLICIT,
            "username": "@no",
            "full_name": "Явное Нет",
            "phone": "+70000000002",
            "registration_date": "2026-12-20 12:00:00",
            "event_city": "spb",
            "participant_type": "full",
            "work_status": False,
            "is_ambassador_candidate": False,
        })

    _run(explicit())
    absent = _run(db.get_user(DELEGATE))
    answered = _run(db.get_user(EXPLICIT))
    assert absent["work_status"] is None and absent["is_ambassador_candidate"] is None
    assert answered["work_status"] in (0, False)
    assert answered["is_ambassador_candidate"] in (0, False)
    absent_text = "\n".join(full_application_messages(absent))
    answered_text = "\n".join(full_application_messages(answered))
    assert "Амбассадор: Нет" not in absent_text
    assert "Работа: Нет" not in absent_text
    assert "Амбассадор: Нет" in answered_text
    assert "Работа: Нет" in answered_text
    delivered = "\n".join(text for _cid, text in _card_parts(bot))
    assert PHONE in delivered
    assert "Амбассадор: Нет" not in delivered
    assert "Работа: Нет" not in delivered
