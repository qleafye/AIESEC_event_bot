"""Exercise payment uploads and overlapping forms using Telegram updates and local SQLite."""
import asyncio
import sqlite3
from contextlib import asynccontextmanager, closing
from types import SimpleNamespace

import aiosqlite
import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.methods import GetFile, SendDocument, SendMessage, SendPhoto
from aiogram.types import Update

from database import db
from database.fsm_storage import SqliteStorage, ensure_schema
from handlers import payment
from handlers.states import Question, Registration
from tests import _forum_day_world as kit
from tests.test_upload_guard_yl import OWNER, PAYER, RECEIVED, _seed, _update, store


WAITING = Registration.receipt_upload
FILE = "test-telegram-file"
MANAGER = 880066
LIMIT = 10 * 1024 * 1024


@pytest.fixture
def conference(store):
    _seed()
    with closing(sqlite3.connect(store)) as connection, connection:
        connection.executescript("""
            CREATE TABLE accepted_uploads (id INTEGER);
            CREATE TRIGGER record_upload AFTER UPDATE OF receipt_file_id ON users
            WHEN NEW.receipt_attempt_id IS NOT OLD.receipt_attempt_id
            BEGIN INSERT INTO accepted_uploads VALUES (NEW.receipt_message_id); END;
        """)
    return store


def receipt(path):
    with closing(sqlite3.connect(path)) as read:
        row, = read.execute(
            "SELECT status, payment_status, receipt_file_id, receipt_message_id, receipt_attempt_id "
            "FROM users WHERE telegram_id=?", (PAYER,),
        ).fetchall()
        count, = read.execute("SELECT COUNT(*) FROM accepted_uploads").fetchone()
    return row, count


class ReceiptBot(kit.RecordingBot):
    def __init__(self):
        super().__init__()
        self.fail_to = None
        self.bad_request = None
        self.block_media = False
        self.failed = []
        self.downloads = 0

    async def download(self, *args, **kwargs):
        self.downloads += 1
        raise AssertionError("Receipt uploads use a Telegram file_id")

    async def __call__(self, method, request_timeout=None):
        fail_message = (isinstance(method, SendMessage) and method.chat_id == self.fail_to
                        and (self.bad_request is None or method.parse_mode == "HTML"))
        if fail_message or isinstance(method, (SendDocument, SendPhoto)) and self.block_media:
            self.failed.append(method)
            if fail_message and self.bad_request is not None:
                raise TelegramBadRequest(method=method, message=self.bad_request)
            raise RuntimeError("simulated delivery failure")
        return await super().__call__(method, request_timeout)


@asynccontextmanager
async def session(path, monkeypatch):
    bot = ReceiptBot()
    storage = SqliteStorage(path)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(kit, "MemoryStorage", lambda: storage)
            with kit.attached_dispatcher() as dispatcher:
                world = kit.World(dispatcher, bot, None, None)
                state = dispatcher.fsm.get_context(bot=bot, chat_id=PAYER, user_id=PAYER)
                yield world, state
    finally:
        await storage.close()
        await bot.session.close()


@pytest.mark.parametrize("outcome", ["accepted", "already-paid"])
@pytest.mark.parametrize("edit", ["form", "data-only", "reopened-identical"])
def test_slow_receipt_preserves_new_form(conference, monkeypatch, outcome, edit):
    async def go():
        if outcome == "already-paid":
            assert await db.submit_payment_receipt(PAYER, "prior", 99)
            assert await db.update_payment_status(PAYER, "paid") == 1
        before = receipt(conference)
        async with session(conference, monkeypatch) as (world, state):
            await state.set_state(WAITING)
            await state.set_data({"draft": "original"})
            other = SqliteStorage(conference)
            fresh = FSMContext(storage=other, key=state.key)
            submit = payment.submit_payment_receipt

            async def submit_and_edit(*args):
                result = await submit(*args)
                assert result == (outcome == "accepted")
                if edit == "form":
                    await fresh.set_state(Registration.email)
                    await fresh.set_data({"email": "new@example.invalid"})
                elif edit == "data-only":
                    await fresh.update_data(draft="new")
                else:
                    await fresh.clear()
                    await fresh.set_state(WAITING)
                    await fresh.set_data({"draft": "original"})
                return result

            monkeypatch.setattr(payment, "submit_payment_receipt", submit_and_edit)
            try:
                await world.dp.feed_update(world.bot, _update("pdf", FILE, 22, 107))
                if outcome == "accepted":
                    row, writes = receipt(conference)
                    assert row[1:4] == ("receipt_sent", FILE, 107) and row[4] and writes == 1
                    assert world.bot.texts_to(PAYER) == [RECEIVED]
                    assert len(world.bot.texts_to(OWNER)) == 1
                else:
                    assert receipt(conference) == before
                    assert "подтверждена" in world.bot.texts_to(PAYER)[0]
                    assert world.bot.texts_to(OWNER) == []
            finally:
                await other.close()

        async with session(conference, monkeypatch) as (_, reopened):
            expected = {
                "form": (Registration.email.state, {"email": "new@example.invalid"}),
                "data-only": (WAITING.state, {"draft": "new"}),
                "reopened-identical": (WAITING.state, {"draft": "original"}),
            }[edit]
            assert (await reopened.get_state(), await reopened.get_data()) == expected

    asyncio.run(go())


@pytest.mark.parametrize("kind,size,file_id,mime,accepted", [
    ("pdf", LIMIT, FILE, "application/pdf", True),
    ("pdf", LIMIT + 1, FILE, "application/pdf", False),
    ("pdf", 0, FILE, "application/pdf", False),
    ("pdf", None, FILE, "application/pdf", True),
    ("photo", 350, FILE, None, True),
    ("pdf", 350, FILE, "text/plain", False),
    ("pdf", 350, "", "application/pdf", False),
])
def test_file_metadata(conference, monkeypatch, kind, size, file_id, mime, accepted):
    async def go():
        before = receipt(conference)
        async with session(conference, monkeypatch) as (world, state):
            await state.set_state(WAITING)
            raw = _update(kind, file_id, size, 106).model_dump(exclude_none=True)
            if kind == "pdf":
                raw["message"]["document"]["mime_type"] = mime
            await world.dp.feed_update(world.bot, Update.model_validate(raw))
            assert world.bot.downloads == 0
            assert not any(isinstance(c, (GetFile, SendDocument, SendPhoto)) for c in world.bot.calls)
            replies = world.bot.texts_to(PAYER)
            notices = world.bot.texts_to(OWNER)
            if accepted:
                row, writes = receipt(conference)
                assert row[:4] == (before[0][0], "receipt_sent", file_id, 106)
                assert row[4] and writes == 1
                assert replies == [RECEIVED] and len(notices) == 1
                assert (await state.get_state(), await state.get_data()) == (None, {})
            else:
                assert receipt(conference) == before
                assert len(replies) == 1 and RECEIVED not in replies and not notices
                assert await state.get_state() == WAITING.state

    asyncio.run(go())


@pytest.mark.parametrize("failure", ["manager", "payer", "payer-html", "payer-bad-request", "media-view"])
def test_delivery_failure_then_restart_and_replay(conference, monkeypatch, failure):
    async def go():
        malformed_html = "<b>Чек получен."
        if failure == "manager":
            await db.add_staff(MANAGER, "reg_manager", OWNER)
        elif failure == "payer-html":
            await db.set_setting("payment_receipt_received_text", malformed_html)
        async with session(conference, monkeypatch) as (world, state):
            await state.set_state(WAITING)
            bot = world.bot
            bot.fail_to = {"manager": MANAGER, "media-view": None}.get(failure, PAYER)
            bot.bad_request = {
                "payer-html": "Bad Request: can't parse entities: Can't find end tag for b",
                "payer-bad-request": "Bad Request: chat not found",
            }.get(failure)
            update = _update("pdf", FILE, 22, 107)
            await world.dp.feed_update(bot, update)
            saved = receipt(conference)
            row, writes = saved
            assert row[1:4] == ("receipt_sent", FILE, 107) and row[4] and writes == 1
            assert await state.get_state() is None
            if failure == "manager":
                assert len(bot.failed) == 1 and bot.failed[0].chat_id == MANAGER
                assert not bot.texts_to(MANAGER) and len(bot.texts_to(OWNER)) == 1
                assert bot.texts_to(PAYER) == [RECEIVED]
            elif failure.startswith("payer"):
                [attempt] = bot.failed
                expected = malformed_html if failure == "payer-html" else RECEIVED
                assert (attempt.chat_id, attempt.parse_mode, attempt.text) == (PAYER, "HTML", expected)
                assert len(bot.texts_to(OWNER)) == 1
                if failure == "payer-html":
                    [fallback] = [call for call in bot.calls if isinstance(call, SendMessage) and call.chat_id == PAYER]
                    assert fallback.parse_mode is None and bot.texts_to(PAYER) == [malformed_html]
                else:
                    assert bot.texts_to(PAYER) == []
            else:
                assert len(bot.texts_to(OWNER)) == 1 and bot.texts_to(PAYER) == [RECEIVED]
                bot.block_media = True
                await world.tap(OWNER, f"rcpt_view:{PAYER}")
                assert [type(call) for call in bot.failed] == [SendDocument, SendPhoto]
                assert (bot.failed[0].document, bot.failed[1].photo) == (FILE, FILE)
                assert bot.alerts() == ["Не удалось открыть чек."]
            assert bot.downloads == 0 and receipt(conference) == saved

        # A fresh dispatcher also starts with an empty in-memory rate limiter.
        monkeypatch.setattr(payment, "_last_receipt_upload", {})
        async with session(conference, monkeypatch) as (restarted, state):
            assert await state.get_state() is None
            # A second receipt form has now opened. The old message is delivered again.
            await state.set_state(WAITING)
            await state.set_data({"draft": "second"})
            await restarted.dp.feed_update(restarted.bot, update)
            assert receipt(conference) == saved
            assert await state.get_state() == WAITING.state and await state.get_data() == {"draft": "second"}
            assert not restarted.bot.texts_to(PAYER) and not restarted.bot.texts_to(OWNER)
            assert not restarted.bot.texts_to(MANAGER)

    asyncio.run(go())


def test_database_unwritable_then_retry(conference, monkeypatch):
    async def go():
        before = receipt(conference)
        now = 15
        monkeypatch.setattr(payment, "time", SimpleNamespace(monotonic=lambda: now))
        async with session(conference, monkeypatch) as (world, state):
            await state.set_state(WAITING)
            await state.set_data({"draft": "retained"})
            update = _update("pdf", FILE, 128, 120)
            connect = db._connect

            @asynccontextmanager
            async def read_only():
                async with connect() as connection:
                    await connection.execute("PRAGMA query_only=ON")
                    yield connection

            with monkeypatch.context() as patch:
                patch.setattr(db, "_connect", read_only)
                await world.dp.feed_update(world.bot, update)
            assert receipt(conference) == before
            replies = world.bot.texts_to(PAYER)
            assert len(replies) == 1 and "Не удалось сохранить" in replies[0]
            assert not world.bot.texts_to(OWNER)
            assert await state.get_state() == WAITING.state and await state.get_data() == {"draft": "retained"}
            now += 4
            await world.dp.feed_update(world.bot, update)
            row, writes = receipt(conference)
            assert row[1:4] == ("receipt_sent", FILE, 120) and row[4] and writes == 1
            assert world.bot.texts_to(PAYER) == replies + [RECEIVED] and len(world.bot.texts_to(OWNER)) == 1
            assert (await state.get_state(), await state.get_data()) == (None, {})

    asyncio.run(go())


def test_cancel_after_restart(conference, monkeypatch):
    async def go():
        before = receipt(conference)
        async with session(conference, monkeypatch) as (_, state):
            await state.set_state(WAITING)
            await state.set_data({"draft": "in-progress"})
        async with session(conference, monkeypatch) as (world, state):
            assert await state.get_state() == WAITING.state
            await world.send(PAYER, "/cancel")
            buttons = {b.callback_data for row in world.bot.last_markup(PAYER).inline_keyboard for b in row}
            assert buttons == {"reg_cancel_yes", "reg_cancel_no"}
            await world.tap(PAYER, "reg_cancel_no")
            assert await state.get_state() == WAITING.state and await state.get_data() == {"draft": "in-progress"}
            await world.send(PAYER, "/cancel")
            await world.tap(PAYER, "reg_cancel_yes")
            assert (await state.get_state(), await state.get_data()) == (None, {})
            assert receipt(conference) == before and not world.bot.texts_to(OWNER)

    asyncio.run(go())


def test_faq_opened_while_manager_notification_is_pending(conference, monkeypatch):
    async def go():
        reached, release = asyncio.Event(), asyncio.Event()
        notify = payment._notify_receipt

        async def delayed(*args):
            reached.set()
            await release.wait()
            await notify(*args)

        monkeypatch.setattr(payment, "_notify_receipt", delayed)
        async with session(conference, monkeypatch) as (world, state):
            await state.set_state(WAITING)
            sending = asyncio.create_task(world.dp.feed_update(world.bot, _update("pdf", FILE, 22, 107)))
            try:
                await asyncio.wait_for(reached.wait(), timeout=30)
                saved = receipt(conference)
                assert saved[0][1:4] == ("receipt_sent", FILE, 107) and saved[1] == 1
                await world.tap(PAYER, "faq_ask")
                assert await state.get_state() == Question.waiting_for_question.state
            finally:
                release.set()
                await sending
            assert await state.get_state() == Question.waiting_for_question.state
            assert world.bot.texts_to(PAYER).count(RECEIVED) == 1
            assert len(world.bot.texts_to(OWNER)) == 1
            await world.send(PAYER, "/cancel")
            assert await state.get_state() is None and receipt(conference) == saved

    asyncio.run(go())


def test_existing_waiting_form_migrates_without_losing_its_draft(tmp_path):
    path = str(tmp_path / "existing-fsm.db")
    key = StorageKey(bot_id=1, chat_id=PAYER, user_id=PAYER)

    async def go():
        async with aiosqlite.connect(path) as old:
            await old.execute("CREATE TABLE fsm_storage(bot_id,chat_id,user_id,thread_id,"
                              "business_connection_id,destiny,state,data)")
            await old.execute("INSERT INTO fsm_storage VALUES (1,?,?,NULL,NULL,'default',?,?)",
                              (PAYER, PAYER, WAITING.state, '{"draft":"retained"}'))
            await ensure_schema(old)
            await ensure_schema(old)
            await old.commit()
        storage = SqliteStorage(path)
        try:
            assert await storage.get_data(key) == {"draft": "retained"}
            assert await storage.get_state(key) == WAITING.state
            revision = await storage.get_state_revision(key, WAITING)
            await storage.clear_if_revision(key, WAITING, revision)
            assert await storage.get_data(key) == {} and await storage.get_state(key) is None
        finally:
            await storage.close()

    asyncio.run(go())
