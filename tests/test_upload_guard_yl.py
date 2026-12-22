"""Telegram receipt handoff, transactional outcomes and duplicate delivery on SQLite."""
import asyncio
import multiprocessing
import sqlite3
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pytest


PAYER = 870067
OWNER = 880067
RECEIVED = "Чек передан менеджеру YL"


@pytest.fixture
def store(tmp_path, monkeypatch):
    from config import config
    from database import db
    from handlers import payment
    from tests._dbtpl import fast_init_db

    path = str(tmp_path / "receipt.db")
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(config, "ADMIN_IDS", [OWNER])
    monkeypatch.setattr(config, "GOOGLE_SHEET_ID", "")
    monkeypatch.setattr(payment, "_last_receipt_upload", {})
    monkeypatch.setattr(payment, "_storage", None)
    fast_init_db()
    asyncio.run(db.set_setting("payment_receipt_received_text", RECEIVED))
    return path


def _seed(status="not_paid", file_id=None):
    from database import db

    asyncio.run(db.add_user({
        "telegram_id": PAYER, "full_name": "Участник YL", "event_city": "spb",
        "registration_date": "2026-12-22", "payment_status": status,
        "receipt_file_id": file_id,
    }))


def _row(path):
    with sqlite3.connect(path) as con:
        return con.execute(
            "SELECT payment_status, receipt_file_id, paid_at FROM users WHERE telegram_id=?",
            (PAYER,),
        ).fetchone()


def _update(kind, file_id, size, message_id):
    from aiogram.types import Chat, Document, Message, PhotoSize, Update, User

    if kind == "pdf":
        media = {"document": Document(file_id=file_id, file_unique_id="pdf", file_size=size,
                                      file_name="test.pdf", mime_type="application/pdf")}
    else:
        media = {"photo": [
            PhotoSize(file_id="thumb", file_unique_id="thumb", width=1, height=1),
            PhotoSize(file_id=file_id, file_unique_id="large", width=20, height=20, file_size=size),
        ]}
    message = Message(
        message_id=message_id, date=datetime(2026, 12, 22, tzinfo=timezone.utc),
        chat=Chat(id=PAYER, type="private"), from_user=User(id=PAYER, is_bot=False, first_name="YL"),
        **media,
    )
    return Update(update_id=message_id, message=message)


async def _submit(kind="pdf", file_id="new", size=128, barrier=None, confirm_city=None, message_id=67):
    from handlers.states import Registration
    from tests._forum_day_world import RecordingBot, World, attached_dispatcher

    bot = RecordingBot()
    try:
        with attached_dispatcher() as dp:
            state = dp.fsm.get_context(bot=bot, chat_id=PAYER, user_id=PAYER)
            if confirm_city:
                await state.set_state(Registration.confirm)
                await state.set_data({"full_name": "Участник YL", "participant_type": "full",
                                      "event_city": confirm_city})
                await World(dp, bot, None, None).send(PAYER, "Всё верно")
            else:
                await state.set_state(Registration.receipt_upload)
            assert await state.get_state() == Registration.receipt_upload.state
            bot.calls.clear()
            update = _update(kind, file_id, size, message_id)
            if barrier:
                barrier.wait(timeout=45)
            await dp.feed_update(bot, update)
            return bot.texts_to(PAYER), bot.texts_to(OWNER), await state.get_state()
    finally:
        await bot.session.close()


@pytest.mark.parametrize("city,kind,size", [("spb", "pdf", 10485760), ("tyumen", "photo", None)])
def test_full_auto_approval_accepts_first_upload(store, city, kind, size):
    from database import db

    async def scenario():
        for key, value in {
            "event_type": "conference", "event_city_enabled": "on", "registration_mode": "full",
            "full_approval": "auto", "payment_enabled": "on", "payment_options": "Полный|100|full",
            "payment_requisites": "Учебные реквизиты",
        }.items():
            await db.set_setting(key, value)
        effects = await _submit(kind, "first", size, confirm_city=city)
        user = await db.get_user(PAYER)
        assert (user["event_city"], user["participant_type"], user["status"]) == (city, "full", "approved")
        return effects

    replies, notices, state = asyncio.run(scenario())
    assert _row(store) == ("receipt_sent", "first", None)
    assert replies == [RECEIVED]
    assert len(notices) == 1
    assert state is None


@pytest.mark.parametrize("file_id", ["", " \t "])
def test_direct_receipt_calls_reject_empty_id_before_valid_retry(store, file_id):
    from database import db
    from handlers import payment
    from handlers.states import Registration
    from tests._forum_day_world import RecordingBot, attached_dispatcher

    _seed()

    async def scenario():
        assert not await db.submit_payment_receipt(PAYER, file_id, 67)
        assert _row(store) == ("not_paid", None, None)
        bot = RecordingBot()
        try:
            with attached_dispatcher() as dp:
                state = dp.fsm.get_context(bot=bot, chat_id=PAYER, user_id=PAYER)
                await state.set_state(Registration.receipt_upload)
                msg = _update("pdf", file_id, 12, 67).message.as_(bot)
                await payment._finalize_receipt(msg, state, file_id)
                assert await state.get_state() == Registration.receipt_upload.state
                assert _row(store) == ("not_paid", None, None)
                assert len(bot.texts_to(PAYER)) == 1 and RECEIVED not in bot.texts_to(PAYER)
                assert bot.texts_to(OWNER) == []
                await dp.feed_update(bot, _update("pdf", "valid", 12, 68))
                assert _row(store) == ("receipt_sent", "valid", None)
                assert await state.get_state() is None
                assert bot.texts_to(PAYER)[-1] == RECEIVED and len(bot.texts_to(OWNER)) == 1
        finally:
            await bot.session.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["pdf", "photo"])
@pytest.mark.parametrize("file_id,size", [("", 12), ("   ", 12), ("bad", 0), ("bad", 10485761)])
def test_invalid_receipt_leaves_upload_open(store, kind, file_id, size):
    from handlers.states import Registration

    _seed()
    replies, notices, state = asyncio.run(_submit(kind, file_id, size))
    assert _row(store) == ("not_paid", None, None)
    assert replies and RECEIVED not in replies
    assert notices == []
    assert state == Registration.receipt_upload.state


@pytest.mark.parametrize("paid", [True, False], ids=["already-confirmed", "missing-participant"])
def test_stale_upload_cannot_succeed(store, paid):
    from database import db

    if paid:
        _seed("receipt_sent", "confirmed")
        assert asyncio.run(db.update_payment_status(PAYER, "paid")) == 1
    before = _row(store)
    replies, notices, state = asyncio.run(_submit())
    assert _row(store) == before
    assert len(replies) == 1 and RECEIVED not in replies
    assert ("подтверждена" if paid else "/start") in replies[0]
    assert state is None
    assert notices == []


@pytest.mark.parametrize("approval,delegation", [("pending", None), ("rejected", None), ("approved", "team")])
def test_stale_waiting_state_cannot_submit_for_ineligible_registration(store, approval, delegation):
    _seed()
    with sqlite3.connect(store) as con:
        con.execute("UPDATE users SET status=?, delegation_answer_id=? WHERE telegram_id=?",
                    (approval, delegation, PAYER))
    replies, notices, state = asyncio.run(_submit())
    assert _row(store) == ("not_paid", None, None)
    assert len(replies) == 1 and "/start" in replies[0] and RECEIVED not in replies
    assert notices == [] and state is None


@pytest.mark.parametrize("legacy_status", ["", None])
def test_legacy_empty_status_defaults_to_approved_and_unpaid(store, legacy_status):
    _seed()
    with sqlite3.connect(store) as con:
        con.execute("UPDATE users SET status=?, payment_status=? WHERE telegram_id=?",
                    (legacy_status, legacy_status, PAYER))
    replies, notices, state = asyncio.run(_submit())
    assert _row(store) == ("receipt_sent", "new", None)
    assert replies == [RECEIVED] and len(notices) == 1 and state is None


def test_db_write_failure_leaves_retry_open(store):
    from handlers.states import Registration

    _seed()
    with sqlite3.connect(store) as con:
        con.execute("""CREATE TRIGGER reject_update BEFORE UPDATE OF receipt_file_id ON users
                       BEGIN SELECT RAISE(ABORT, 'fixture write failure'); END""")
    replies, notices, state = asyncio.run(_submit())
    assert _row(store) == ("not_paid", None, None)
    assert replies and RECEIVED not in replies
    assert notices == []
    assert state == Registration.receipt_upload.state


def test_replacement_ignores_older_update_and_same_file_in_new_message(store, monkeypatch):
    from handlers import payment

    _seed()

    def submit(file_id, message_id):
        monkeypatch.setattr(payment, "_last_receipt_upload", {})
        return asyncio.run(_submit(file_id=file_id, message_id=message_id))

    for file_id, message_id in [("first", 67), ("replacement", 68)]:
        replies, notices, _ = submit(file_id, message_id)
        assert replies == [RECEIVED] and len(notices) == 1
    for file_id, message_id in [("first", 67), ("replacement", 69)]:
        replies, notices, _ = submit(file_id, message_id)
        assert RECEIVED not in replies and notices == []
        assert _row(store) == ("receipt_sent", "replacement", None)


def test_existing_db_migrates_and_season_reset_clears_message_number(tmp_path, monkeypatch):
    from config import config
    from database import db

    path = str(tmp_path / "legacy.db")
    monkeypatch.setattr(config, "DB_PATH", path)
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE users (telegram_id INTEGER PRIMARY KEY, full_name TEXT, "
                    "payment_status TEXT, receipt_file_id TEXT, paid_at TEXT)")
        con.execute("INSERT INTO users VALUES (?, 'Делегат', 'paid', 'existing', 'legacy-date')", (PAYER,))
    asyncio.run(db.init_db())
    asyncio.run(db.init_db())
    assert _row(path) == ("paid", "existing", "legacy-date")
    assert not asyncio.run(db.submit_payment_receipt(PAYER, "other", 100))
    asyncio.run(db.reset_payment_for_new_season(PAYER))
    assert asyncio.run(db.submit_payment_receipt(PAYER, "other", 100))
    asyncio.run(db.reset_payment_for_new_season(PAYER))
    assert _row(path) == ("not_paid", None, None)
    with sqlite3.connect(path) as con:
        assert con.execute("SELECT receipt_message_id FROM users WHERE telegram_id=?", (PAYER,)).fetchone() == (None,)


def _worker(path, barrier, isolated, results):
    if isolated and not getattr(sys, "yl_isolated", False):
        raise RuntimeError("The offline runner must also isolate child processes")
    from config import config

    config.DB_PATH = path
    config.ADMIN_IDS = [OWNER]
    results.put(asyncio.run(_submit(barrier=barrier)))


def test_same_update_in_two_processes(store):
    _seed()
    ctx = multiprocessing.get_context("spawn")
    pipe = ctx.SimpleQueue()
    barrier = ctx.Barrier(2)
    jobs = [ctx.Process(target=_worker, args=(store, barrier, getattr(sys, "yl_isolated", False), pipe))
            for _ in range(2)]
    for job in jobs:
        job.start()
    try:
        for job in jobs:
            job.join(timeout=90)
            assert job.exitcode == 0
        results = [pipe.get() for _ in jobs]
    finally:
        for job in jobs:
            if job.is_alive():
                job.terminate()
                job.join()
        pipe.close()
    assert _row(store) == ("receipt_sent", "new", None)
    assert sum(len(replies) for replies, _, _ in results) == 1
    assert sum(replies.count(RECEIVED) for replies, _, _ in results) == 1
    assert sum(len(notices) for _, notices, _ in results) == 1


@pytest.mark.parametrize("decision", ["paid", "not_paid"])
def test_replayed_upload_during_manager_decision(store, decision, monkeypatch):
    from database import db
    from handlers import payment

    _seed()
    asyncio.run(_submit(file_id="original"))
    monkeypatch.setattr(payment, "_last_receipt_upload", {})

    async def scenario():
        start = asyncio.Barrier(2)

        async def submit():
            await start.wait()
            return await _submit(file_id="original")

        async def decide():
            await start.wait()
            return await db.update_payment_status(
                PAYER, decision, require_status="receipt_sent", require_receipt_file_id="original",
            )
        return await asyncio.gather(submit(), decide())

    (replies, notices, _), changed = asyncio.run(scenario())
    assert changed == 1
    status, file_id, paid_at = _row(store)
    assert (status, file_id) == (decision, "original")
    assert bool(paid_at) == (decision == "paid")
    assert notices == [] and RECEIVED not in replies
    if decision == "not_paid":
        monkeypatch.setattr(payment, "_last_receipt_upload", {})
        replies, notices, _ = asyncio.run(_submit(file_id="original", message_id=68))
        assert _row(store) == ("receipt_sent", "original", None)
        assert replies == [RECEIVED] and len(notices) == 1


@pytest.mark.parametrize("decision", ["paid", "not_paid"])
def test_replacement_races_with_decision_for_prior_file(store, decision, monkeypatch):
    from database import db

    _seed("receipt_sent", "first")
    connect = db._connect

    async def scenario():
        barrier = asyncio.Barrier(2)

        @asynccontextmanager
        async def open_together():
            async with connect() as connection:
                await asyncio.wait_for(barrier.wait(), timeout=10)
                yield connection

        monkeypatch.setattr(db, "_connect", open_together)
        return await asyncio.gather(
            db.submit_payment_receipt(PAYER, "replacement", 68),
            db.update_payment_status(PAYER, decision, require_status="receipt_sent",
                                     require_receipt_file_id="first"),
        )

    accepted, decided = asyncio.run(scenario())
    status, file_id, paid_at = _row(store)
    if decided and decision == "paid":
        assert not accepted and (status, file_id) == ("paid", "first") and paid_at
    else:
        assert accepted and (status, file_id, paid_at) == ("receipt_sent", "replacement", None)
