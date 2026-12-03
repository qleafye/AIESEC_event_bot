"""D008: после городского дедлайна делегат видит «Срок истёк» и всё ещё может прислать чек.

Сравнение времени — то же, что у sweep (`now < deadline` значит срок ещё не вышел).
Источник срока — городское переопределение или общее значение, как их читает
`get_setting_typed_for_city`. Дата без времени остаётся тем, что вернул парсер реестра.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from database import db as bot_db
from domain.cities import PER_CITY_SEP
from domain.payment import payment_deadline_expired
from domain.settings.schema import get_setting_typed

from tests.test_miniapp_routes import (
    DELEGATE_ID,
    _cfg,
    _client,
    _hdr,
    _seed,
    _set,
    _standard_seed,
    _use_tmp_db,
)

SPB_ID = 900210
MSK_ID = 900211
NEXT_STEP = "Чек всё ещё можно отправить через «Оплата» в меню бота."


def _run(coro):
    return asyncio.run(coro)


async def _sql(query: str, params=()):
    async with bot_db._connect() as conn:
        await conn.execute(query, params)
        await conn.commit()


def _pay(tid: int, city: str | None, status: str = "not_paid", *, option="Стандарт", due="01.06.2026 12:00"):
    _run(_sql(
        "UPDATE users SET event_city = ?, payment_status = ?, payment_option = ?, payment_due = ? "
        "WHERE telegram_id = ?",
        (city, status, option, due, tid),
    ))


@pytest.fixture
def client(tmp_path):
    db_path = _use_tmp_db(tmp_path, "d008.db")
    _standard_seed()
    _seed(users=[(SPB_ID, "approved"), (MSK_ID, "approved")])
    return _client(_cfg(db_path))


def _profile(client, tid):
    resp = client.get("/app/api/profile", headers=_hdr(tid))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _status(client, tid):
    resp = client.get("/app/api/hub/status", headers=_hdr(tid))
    assert resp.status_code == 200, resp.text
    return resp.json()


# ── граница сравнения, без базы ────────────────────────────────────────────────────────────

def test_deadline_boundary_matches_sweep_and_skips_settled_states():
    deadline = datetime(2026, 9, 21, 23, 59)
    assert payment_deadline_expired(
        deadline, deadline, payment_on=True, payment_status="not_paid",
    ) is True
    assert payment_deadline_expired(
        deadline, deadline - timedelta(seconds=1), payment_on=True, payment_status="not_paid",
    ) is False
    assert payment_deadline_expired(
        deadline, deadline, payment_on=True, payment_status="overdue",
    ) is True
    for status in ("paid", "receipt_sent"):
        assert payment_deadline_expired(
            deadline, deadline, payment_on=True, payment_status=status,
        ) is False
    assert payment_deadline_expired(
        deadline, deadline, payment_on=False, payment_status="not_paid",
    ) is False
    assert payment_deadline_expired(
        None, deadline, payment_on=True, payment_status="not_paid",
    ) is False


# ── профиль и карточка оплаты ──────────────────────────────────────────────────────────────

def test_two_cities_use_city_deadline_or_shared_deadline(client):
    """СПб без своего срока берёт общий прошедший. Москва — своё будущее."""
    _set("event_city_enabled", "on")
    _set("payment_enabled", "on")
    _set("payment_options", "Стандарт|3000")
    _set("payment_deadline", "01.01.2020 00:00")
    _set(f"payment_deadline{PER_CITY_SEP}msk", "01.01.2099 10:00")
    _set("reg_form_status_screen", "on")
    _pay(SPB_ID, "spb", due="01.01.2020 00:00")
    _pay(MSK_ID, "msk", due="01.01.2099 10:00")

    spb = _profile(client, SPB_ID)
    msk = _profile(client, MSK_ID)
    assert spb["payment_status"] == "not_paid"
    assert spb["payment_status_label"] == "Срок истёк"
    assert spb["payment_next_step"] == NEXT_STEP
    assert msk["payment_status_label"] == "Не оплатил"
    assert msk["payment_next_step"] == ""
    assert "Срок истёк" not in msk["payment_status_label"]

    spb_card = _status(client, SPB_ID)["payment"]
    msk_card = _status(client, MSK_ID)["payment"]
    assert spb_card["due_label"] == "Срок истёк"
    assert spb_card["reminder_note"] == NEXT_STEP
    assert spb_card["amount"] == 3000
    spb_tile = _status(client, SPB_ID)["tile_text"]
    assert "Срок истёк" in spb_tile and NEXT_STEP in spb_tile
    assert "оплати до" not in spb_tile
    assert "2099" in msk_card["due_label"]
    assert msk_card["expired"] is False
    assert "Срок истёк" not in (msk_card["due_label"] or "")


def test_profile_boundary_uses_moscow_clock(client, monkeypatch):
    _set("payment_enabled", "on")
    _set("payment_deadline", "21.09.2026 23:59")
    moment = datetime(2026, 9, 21, 23, 59)
    monkeypatch.setattr("services.infra.timeutil.msk_now", lambda: moment)
    assert _profile(client, DELEGATE_ID)["payment_status_label"] == "Срок истёк"
    monkeypatch.setattr(
        "services.infra.timeutil.msk_now", lambda: moment - timedelta(seconds=1),
    )
    opened = _profile(client, DELEGATE_ID)
    assert opened["payment_status_label"] == "Не оплатил"
    assert opened["payment_next_step"] == ""


def test_date_without_time_follows_registry_parser(client):
    _set("payment_enabled", "on")
    _set("payment_deadline", "21.09.2020")
    parsed = _run(get_setting_typed("payment_deadline"))
    assert parsed is None
    assert payment_deadline_expired(
        parsed, datetime(2026, 12, 3, 12, 0), payment_on=True, payment_status="not_paid",
    ) is False
    body = _profile(client, DELEGATE_ID)
    assert body["payment_status_label"] == "Не оплатил"
    assert body["payment_next_step"] == ""


def test_missing_deadline_and_disabled_module_are_not_expired(client):
    _set("payment_enabled", "on")
    body = _profile(client, DELEGATE_ID)
    assert body["payment_status_label"] == "Не оплатил"
    assert body["payment_next_step"] == ""

    _set("payment_enabled", "off")
    _set("payment_deadline", "01.01.2020 00:00")
    hidden = _profile(client, DELEGATE_ID)
    assert hidden["payment_status"] == ""
    assert hidden["payment_status_label"] == ""
    assert hidden["payment_next_step"] == ""


def test_paid_and_receipt_keep_their_labels_after_deadline(client):
    _set("payment_enabled", "on")
    _set("payment_deadline", "01.01.2020 00:00")
    _pay(SPB_ID, "spb", "paid")
    _pay(MSK_ID, "msk", "receipt_sent")
    paid = _profile(client, SPB_ID)
    review = _profile(client, MSK_ID)
    assert paid["payment_status_label"] == "Оплатил"
    assert paid["payment_next_step"] == ""
    assert review["payment_status_label"] == "Чек на проверке"
    assert review["payment_next_step"] == ""


def test_city_module_off_ignores_city_deadline(client):
    _set("payment_enabled", "on")
    _set("payment_deadline", "01.01.2099 10:00")
    _set(f"payment_deadline{PER_CITY_SEP}spb", "01.01.2020 00:00")
    _pay(SPB_ID, "spb")
    body = _profile(client, SPB_ID)
    assert body["payment_status_label"] == "Не оплатил"


def test_city_payment_module_off_hides_expired_label(client):
    _set("event_city_enabled", "on")
    _set("payment_enabled", "on")
    _set("payment_deadline", "01.01.2020 00:00")
    _set(f"payment_enabled{PER_CITY_SEP}msk", "off")
    _pay(SPB_ID, "spb")
    _pay(MSK_ID, "msk")
    assert _profile(client, SPB_ID)["payment_status_label"] == "Срок истёк"
    hidden = _profile(client, MSK_ID)
    assert hidden["payment_status_label"] == ""
    assert hidden["payment_next_step"] == ""


# ── чат «Оплата»: статус на экране, чек после срока принимается ───────────────────────────

class _Bot:
    id = 1

    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None, **kwargs):
        self.sent.append(text)


class _User:
    def __init__(self, uid):
        self.id = uid


class _Photo:
    file_id = "receipt-after-deadline"
    file_size = 120


class _Message:
    def __init__(self, uid):
        self.from_user = _User(uid)
        self.chat = _User(uid)
        self.photo = [_Photo()]
        self.bot = None
        self.answers = []

    async def answer(self, text, **kwargs):
        self.answers.append(text)


def test_telegram_payment_shows_expired_and_accepts_receipt(tmp_path):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from config import config
    from database import db
    from handlers import payment as pay
    from handlers.states import Registration
    from tests._dbtpl import fast_init_db

    config.DB_PATH = str(tmp_path / "d008-chat.db")
    fast_init_db()

    async def prepare(uid, city):
        await db.add_user({
            "telegram_id": uid,
            "full_name": f"Delegate {uid}",
            "registration_date": "2026-08-01",
            "event_city": city,
            "payment_status": "not_paid",
            "participant_type": "full",
        })

    async def settings():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("payment_enabled", "on")
        await db.set_setting("payment_options", "Стандарт|3000")
        await db.set_setting("payment_requisites", "Карта 0000")
        await db.set_setting("payment_deadline", "01.01.2020 00:00")
        await db.set_setting(f"payment_deadline{PER_CITY_SEP}msk", "01.01.2099 10:00")

    _run(prepare(SPB_ID, "spb"))
    _run(prepare(MSK_ID, "msk"))
    _run(settings())

    storage = MemoryStorage()
    pay.init_payment_module(storage)
    bot = _Bot()
    assert _run(pay.should_offer_receipt_upload(SPB_ID)) is True
    _run(pay.start_payment_step(bot, SPB_ID, "full"))
    _run(pay.start_payment_step(bot, MSK_ID, "full"))
    assert len(bot.sent) == 2
    assert "Срок истёк" in bot.sent[0]
    assert NEXT_STEP in bot.sent[0]
    assert "Загрузи чек" in bot.sent[0]
    assert "Срок истёк" not in bot.sent[1]

    ctx = FSMContext(storage=storage, key=StorageKey(bot_id=bot.id, chat_id=SPB_ID, user_id=SPB_ID))
    assert _run(ctx.get_state()) == Registration.receipt_upload.state
    message = _Message(SPB_ID)
    _run(pay.process_receipt_photo(message, ctx))
    saved = _run(db.get_user(SPB_ID))
    assert saved["payment_status"] == "receipt_sent"
    assert saved["receipt_file_id"] == "receipt-after-deadline"
    assert message.answers
