"""Live tariff buttons after approval, with SQLite and an offline Telegram dispatcher."""
import asyncio
import multiprocessing
import sqlite3
import sys
from contextlib import closing

import pytest
from aiogram.methods import SendDocument, SendMessage

from database import db
from handlers import payment
from handlers.reg import reg_schema
from handlers.states import Registration
from tests._forum_day_world import RecordingBot
from tests.test_payment_reentry_yl import chat
from tests.test_receipt_version_yl import card, session, state
from tests.test_upload_guard_yl import OWNER, PAYER, _update, store


PRAISE = "Письмо добровольцу"
CHECKLIST = "Блокнот и ручка"
FILES = ["bonus-doc", "checklist-doc", "forum.ics"]


async def setup():
    for key, value in {
        "payment_enabled": "on", "payment_options": "Для волонтёров|0\nДелегат|1250",
        "payment_requisites": "Учебные реквизиты", "approve_text": PRAISE,
        "reg_bonus_enabled": "on", "reg_bonus_doc_file_id": FILES[0],
        "checklist_doc_file_id": FILES[1], "checklist_text": CHECKLIST, "forum_date": "15.10.2027",
        "quiet_hours_enabled": "off",
    }.items():
        await db.set_setting(key, value)
    await db.add_user({"telegram_id": PAYER, "full_name": "Волонтёр", "season": "2027",
                       "registration_date": "2026-12-22", "event_city": "spb"})
    await db.set_user_status(PAYER, "pending")
    assert await db.approve_user_atomic(PAYER)


async def buttons(world):
    assert await reg_schema.approve_user(world.bot, PAYER) is None
    keyboard = world.bot.last_markup(PAYER).inline_keyboard
    assert [row[0].text for row in keyboard[:2]] == ["Для волонтёров — 0 ₽", "Делегат — 1250 ₽"]
    world.bot.calls.clear()
    return tuple(row[0].callback_data for row in keyboard[:2])


def delivered(world):
    messages = [call.text for call in world.bot.calls if isinstance(call, SendMessage) and call.chat_id == PAYER]
    files = [getattr(call.document, "filename", call.document) for call in world.bot.calls
             if isinstance(call, SendDocument) and call.chat_id == PAYER]
    return messages, files


def test_repeated_free_selection_and_paid_rejection(store, monkeypatch):
    async def go():
        await setup()
        async with chat(store, monkeypatch) as (first, _):
            free, paid = await buttons(first)
            await first.tap(PAYER, free)
            assert delivered(first) == ([PRAISE, CHECKLIST], FILES)
        async with chat(store, monkeypatch) as (world, _):
            await world.tap(PAYER, free)
            assert delivered(world) == ([], [])
            user = await db.get_user(PAYER)
            assert user["approval_notice_approved_at"] == user["approved_at"]
            assert (user["payment_status"], user["payment_option"], user["paid_at"],
                    user["receipt_file_id"]) == ("not_paid", "Для волонтёров", None, None)
            # The original paid button still opens the form after choosing the free ticket.
            await world.tap(PAYER, paid)
            assert await state(world, PAYER).get_state() == Registration.receipt_upload.state
            assert "1250" in delivered(world)[0][-1]
            await world.tap(PAYER, free)
            assert await state(world, PAYER).get_state() is None
            assert (await db.get_user(PAYER))["payment_option"] == "Для волонтёров"
            await world.tap(PAYER, paid)
            await world.dp.feed_update(world.bot, _update("pdf", "receipt1", 222, 201))
            await world.tap(PAYER, free)
            assert world.bot.alerts()[-1] == "Чек уже на проверке."
            review = await card(world, OWNER)
            await world.tap(OWNER, review["rcpt_reject"])
            await world.send(OWNER, "Нужна новая копия")
            await world.tap(PAYER, paid)
            payment._last_receipt_upload.pop(PAYER, None)
            await world.dp.feed_update(world.bot, _update("pdf", "receipt2", 222, 202))
            review = await card(world, OWNER)
            await world.tap(OWNER, review["rcpt_confirm"])
            await world.tap(PAYER, free)
            user = await db.get_user(PAYER)
            assert world.bot.alerts()[-1] == "Оплата уже подтверждена."
            assert (user["payment_status"], user["receipt_file_id"]) == ("paid", "receipt2")
            assert PRAISE not in delivered(world)[0] and not delivered(world)[1]
            world.bot.calls.clear()
            assert await reg_schema.resend_approve_text(world.bot, PAYER) is None
            assert delivered(world) == ([PRAISE], ["forum.ics"])
    asyncio.run(go())


def test_coordinator_resend_before_first_selection_keeps_the_bonus(store):
    async def go():
        await setup()
        async with session() as world:
            free, _ = await buttons(world)
            assert await reg_schema.resend_approve_text(world.bot, PAYER) is None
            assert delivered(world) == ([PRAISE], ["forum.ics"])
            world.bot.calls.clear()
            await world.tap(PAYER, free)
            await world.tap(PAYER, free)
            assert delivered(world) == ([PRAISE, CHECKLIST], FILES)
    asyncio.run(go())


@pytest.mark.parametrize("move_city", [False, True])
def test_slow_telegram_send_allows_choice_and_preserves_a_new_form(store, monkeypatch, move_city):
    async def go():
        await setup()
        async with chat(store, monkeypatch) as (world, form):
            free, paid = await buttons(world)
            sending, release = asyncio.Event(), asyncio.Event()
            send = RecordingBot.__call__

            async def delay(bot, method, request_timeout=None):
                if isinstance(method, SendMessage) and method.text == PRAISE:
                    sending.set()
                    await asyncio.wait_for(release.wait(), 30)
                return await send(bot, method)

            monkeypatch.setattr(RecordingBot, "__call__", delay)
            await world.tap(PAYER, paid)
            first = asyncio.create_task(world.tap(PAYER, free))
            try:
                await asyncio.wait_for(sending.wait(), 30)
                await asyncio.wait_for(world.tap(PAYER, paid), 15)
                assert await form.get_state() == Registration.receipt_upload.state
                assert (await db.get_user(PAYER))["payment_option"] == "Делегат"
                await form.set_state(Registration.confirm)
                await form.set_data({"draft": "новая анкета"})
                if move_city:
                    await db.update_user_answers(PAYER, {"event_city": "msk"}, allowed_columns=["event_city"])
            finally:
                release.set()
                await first
            assert await form.get_state() == Registration.confirm.state
            assert await form.get_data() == {"draft": "новая анкета"}
            assert delivered(world)[1] == ([] if move_city else FILES)
    asyncio.run(go())


@pytest.mark.parametrize("event", ["new approval", "new season", "different city"])
def test_old_picker_is_bound_to_registration(store, event):
    async def go():
        await setup()
        async with session() as world:
            old, _ = await buttons(world)
            await world.tap(PAYER, old)
            assert delivered(world) == ([PRAISE, CHECKLIST], FILES)
            if event == "new approval":
                await db.set_user_status(PAYER, "pending")
                assert await db.approve_user_atomic(PAYER)
            else:
                field, value = ("season", "2028") if event == "new season" else ("event_city", "msk")
                await db.update_user_answers(PAYER, {field: value}, allowed_columns=[field])
            current, _ = await buttons(world)
            assert current != old
            await world.tap(PAYER, old)
            assert delivered(world) == ([], [])
            assert world.bot.alerts() == ["Откройте оплату заново."]
            await state(world, PAYER).set_state(Registration.confirm)
            await state(world, PAYER).set_data({"draft": "новая анкета"})
            await world.tap(PAYER, current)
            assert await state(world, PAYER).get_state() == Registration.confirm.state
            assert await state(world, PAYER).get_data() == {"draft": "новая анкета"}
            await state(world, PAYER).clear()
            await world.tap(PAYER, current)
            expected = ([], []) if event == "different city" else ([PRAISE, CHECKLIST], FILES)
            assert delivered(world) == expected
    asyncio.run(go())


@pytest.mark.parametrize("failure", ["decision", "bonus", "calendar", "checklist"])
def test_failed_or_uncertain_delivery_is_not_reported_as_success(store, monkeypatch, failure):
    async def go():
        await setup()
        async with session() as world:
            free, _ = await buttons(world)
            send = RecordingBot.__call__

            async def fail_at(bot, method, request_timeout=None):
                if isinstance(method, SendMessage) and method.text == PRAISE and failure == "decision":
                    raise OSError("offline: decision delivery failed")
                if isinstance(method, SendDocument):
                    name = getattr(method.document, "filename", method.document)
                    if name == {"bonus": FILES[0], "checklist": FILES[1], "calendar": FILES[2]}.get(failure):
                        # The remote side accepted the file but the acknowledgement never arrived.
                        await send(bot, method)
                        raise TimeoutError("offline: lost acknowledgement")
                return await send(bot, method)

            with monkeypatch.context() as patch:
                patch.setattr(RecordingBot, "__call__", fail_at)
                await world.tap(PAYER, free)
            assert "Не удалось подтвердить" in world.bot.alerts()[-1]
            assert (await db.get_user(PAYER))["approval_notice_approved_at"] is None
        async with session() as restarted:
            await restarted.tap(PAYER, free)
            assert "Не удалось подтвердить" in restarted.bot.alerts()[-1]
            assert delivered(restarted) == ([], [])
    asyncio.run(go())


def _worker(path, callback, barrier, isolated, results, index):
    if isolated and not getattr(sys, "yl_isolated", False):
        raise RuntimeError("The offline runner must isolate spawned processes")
    from config import config
    config.DB_PATH = path

    async def tap():
        with pytest.MonkeyPatch.context() as patch:
            async with chat(path, patch) as (world, form):
                world._uid += index
                barrier.wait(timeout=45)
                await world.tap(PAYER, callback)
                assert await form.get_state() is None
                return delivered(world)
    results.put(asyncio.run(tap()))


def test_two_processes_tap_live_free_button(store):
    async def picker():
        await setup()
        async with session() as world:
            return (await buttons(world))[0]
    callback = asyncio.run(picker())
    ctx = multiprocessing.get_context("spawn")
    barrier, queue = ctx.Barrier(2), ctx.SimpleQueue()
    jobs = [ctx.Process(target=_worker,
                        args=(store, callback, barrier, getattr(sys, "yl_isolated", False), queue, index))
            for index in range(2)]
    try:
        for job in jobs:
            job.start()
        for job in jobs:
            job.join(timeout=90)
            assert job.exitcode == 0
        results = [queue.get() for _ in jobs]
    finally:
        for job in jobs:
            if job.is_alive():
                job.terminate()
                job.join()
        queue.close()
    assert sorted(results) == [([], []), ([PRAISE, CHECKLIST], FILES)]
    user = asyncio.run(db.get_user(PAYER))
    assert user["approval_notice_approved_at"] == user["approved_at"]
    assert user["payment_status"] == "not_paid" and user["receipt_file_id"] is None


def test_migration_preserves_existing_success_and_paid_option(tmp_path, monkeypatch):
    from config import config
    path = str(tmp_path / "legacy.db")
    monkeypatch.setattr(config, "DB_PATH", path)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE users (telegram_id INTEGER PRIMARY KEY, full_name TEXT, "
                     "registration_date TEXT, status TEXT, approved_at TEXT, approval_notice_approved_at TEXT, "
                     "payment_option TEXT, payment_status TEXT, receipt_file_id TEXT, paid_at TEXT)")
        conn.execute("INSERT INTO users VALUES (?, 'Участник', '2026', 'approved', 'approved', 'approved', "
                     "'Для волонтёров', 'not_paid', NULL, NULL)", (PAYER,))

    async def go():
        await db.init_db()
        await db.set_setting("payment_enabled", "on")
        await db.set_setting("payment_options", "Для волонтёров|0\nДелегат|1250")
        async with session() as world:
            free, paid = await buttons(world)
            assert (await db.get_user(PAYER))["payment_approval_id"] is None
            await db.init_db()
            await world.tap(PAYER, free)
            assert delivered(world) == ([], [])
            await world.tap(PAYER, paid)
            assert (await db.get_user(PAYER))["payment_option"] == "Делегат"
            assert await state(world, PAYER).get_state() == Registration.receipt_upload.state
    asyncio.run(go())
