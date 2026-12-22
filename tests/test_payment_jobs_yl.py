"""PAY-07/08. Real city settings, SQLite state transitions and persisted delivery claims."""
import asyncio
from datetime import datetime, timedelta

import pytest

from config import config
from database import db
from domain import cities
from domain.settings.ops import apply_event_type_preset
from services import scheduler
from services.comms import quiet_hours
from tests._dbtpl import fast_init_db


DEADLINE = datetime(2027, 4, 17, 15, 0)
DATE = "%d.%m.%Y %H:%M"


class Transport:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "jobs-test.db"))
    fast_init_db()
    saved_cities = cities.all_cities()
    cities.set_cities_for_test([{"code": "msk"}, {"code": "spb"}])
    clock = [DEADLINE]
    bot = Transport()
    monkeypatch.setattr(scheduler, "_now_moscow_naive", lambda: clock[0])
    monkeypatch.setattr(scheduler, "_bot", bot)
    try:
        yield clock, bot
    finally:
        cities.set_cities_for_test(saved_cities)


async def configure(event="conference"):
    await db.set_setting("event_type", event)
    await apply_event_type_preset(event)
    await db.set_setting("event_city_enabled", "on")
    for code, deadline, options in [
        ("msk", DEADLINE, "Билет|4000\nГость|0"),
        ("spb", DEADLINE + timedelta(days=1), "Вход|1500"),
    ]:
        for key, value in {
            "payment_options": options,
            "payment_deadline": deadline.strftime(DATE),
            "payment_reminder_text": f"До срока {code}",
            "payment_overdue_text": f"Просрочка {code}",
        }.items():
            await db.set_setting(cities.per_city_key(key, code), value)


async def add(tid, city="msk", option="Билет", status="approved", **fields):
    await db.add_user({
        "telegram_id": tid, "registration_date": "2027-04-10",
        "event_city": city, "payment_option": option, **fields,
    })
    await db.set_user_status(tid, status)


async def status(tid):
    return (await db.get_user(tid))["payment_status"]


def test_city_tariff_status_and_exact_moscow_deadline(job):
    clock, bot = job

    async def run():
        await configure()
        await add(1)
        await add(2, "spb", None, payment_due=(DEADLINE + timedelta(days=1)).strftime(DATE))
        await add(3, option="Гость")
        await add(4, option="Прежний тариф")
        await add(5, status="pending")
        await add(6, status="rejected")
        await add(7)
        async with db._connect() as conn:
            await conn.execute("UPDATE users SET delegation_answer_id='university' WHERE telegram_id=7")
            await conn.commit()
        await add(8, "ghost")
        await add(9, option=None)
        await add(10, payment_status="receipt_sent", receipt_file_id="stub")
        await add(11, payment_status="paid")
        clock[0] = DEADLINE - timedelta(seconds=1)
        for tid in range(1, 12):
            await scheduler.send_payment_reminder(tid)
        assert bot.sent == [(1, "До срока msk"), (2, "До срока spb"), (4, "До срока msk")]
        bot.sent.clear()
        await scheduler.sweep_payment_overdue()
        assert bot.sent == []
        clock[0] = DEADLINE
        await scheduler.send_payment_reminder(1)
        await scheduler.sweep_payment_overdue()
        assert sorted(bot.sent) == [(1, "Просрочка msk"), (4, "Просрочка msk")]
        assert [await status(tid) for tid in range(1, 12)] == [
            "overdue", "not_paid", "not_paid", "overdue", "not_paid", "not_paid",
            "not_paid", "not_paid", "not_paid", "receipt_sent", "paid",
        ]
        clock[0] += timedelta(days=1, seconds=1)
        await scheduler.sweep_payment_overdue()
        await scheduler.send_payment_reminder(2)
        assert bot.sent[-1] == (2, "Просрочка spb")
        assert len(bot.sent) == 3 and await status(2) == "overdue"

    asyncio.run(run())


def test_forum_off_and_explicit_city_overrides(job):
    clock, bot = job

    async def run():
        await configure("forum")
        await add(1)
        await add(2, "spb", "Вход")
        await db.set_setting(cities.per_city_key("payment_enabled", "spb"), "on")
        await db.set_setting(cities.per_city_key("payment_reminders_enabled", "spb"), "off")
        clock[0] -= timedelta(hours=1)
        for tid in (1, 2):
            await scheduler.send_payment_reminder(tid)
        clock[0] += timedelta(days=2)
        await scheduler.sweep_payment_overdue()
        assert [await status(tid) for tid in (1, 2)] == ["not_paid", "overdue"]
        assert bot.sent == []

    asyncio.run(run())


def test_concurrent_sweeps_restart_and_stale_reminder(job, monkeypatch):
    clock, bot = job

    async def run():
        await configure()
        await add(1)
        await add(2, "spb", "Вход")
        original = scheduler.get_setting_typed_for_city
        seen = 0
        both_read = asyncio.Event()

        async def barrier(key, city):
            nonlocal seen
            if key == "payment_deadline" and city == "msk" and seen < 2:
                seen += 1
                if seen == 2:
                    both_read.set()
                await asyncio.wait_for(both_read.wait(), 5)
            return await original(key, city)

        monkeypatch.setattr(scheduler, "get_setting_typed_for_city", barrier)
        await asyncio.gather(scheduler.sweep_payment_overdue(), scheduler.sweep_payment_overdue())
        assert bot.sent == [(1, "Просрочка msk")]
        assert [await status(tid) for tid in (1, 2)] == ["overdue", "not_paid"]

    asyncio.run(run())
    fresh = Transport()
    monkeypatch.setattr(scheduler, "_bot", fresh)
    asyncio.run(scheduler.sweep_payment_overdue())
    asyncio.run(scheduler.send_payment_reminder(1))
    assert fresh.sent == []


@pytest.mark.parametrize("target,field", [
    ("reminder", "payment_reminder_text"), ("sweep", "payment_deadline"),
    ("sweep", "payment_overdue_text"),
])
def test_receipt_committed_during_job_read(job, monkeypatch, target, field):
    clock, bot = job

    async def run():
        await configure()
        await add(1)
        await add(2, "spb", "Вход")
        if target == "reminder":
            clock[0] -= timedelta(hours=1)
        original = scheduler.get_setting_typed_for_city
        changed = False

        async def submit(key, city):
            nonlocal changed
            result = await original(key, city)
            if not changed and key == field and city == "msk":
                changed = True
                await db.update_payment_status(1, "receipt_sent", receipt_file_id="new_check")
            return result

        monkeypatch.setattr(scheduler, "get_setting_typed_for_city", submit)
        if target == "reminder":
            await scheduler.send_payment_reminder(1)
        else:
            await scheduler.sweep_payment_overdue()
        assert changed
        assert bot.sent == []
        assert [await status(tid) for tid in (1, 2)] == ["receipt_sent", "not_paid"]
        assert (await db.get_user(1))["receipt_file_id"] == "new_check"

    asyncio.run(run())


def test_quiet_overdue_queue_checks_current_status_at_delivery(job):
    clock, bot = job

    async def run():
        await configure()
        for tid in (1, 2, 3):
            await add(tid)
        await db.set_setting("quiet_hours_enabled", "on")
        await db.set_setting("quiet_hours_start", "14:00")
        await db.set_setting("quiet_hours_end", "16:00")
        await scheduler.sweep_payment_overdue()
        assert bot.sent == [] and await quiet_hours.queued_count() == 3
        assert [await status(tid) for tid in (1, 2, 3)] == ["overdue"] * 3
        for tid in (1, 2):
            await db.update_payment_status(tid, "receipt_sent", receipt_file_id=f"check-{tid}")
        await db.update_payment_status(2, "paid")
        clock[0] += timedelta(hours=1)
        await asyncio.gather(quiet_hours.flush_due(clock[0]), quiet_hours.flush_due(clock[0]))
        assert await quiet_hours.queued_count() == 0
        assert bot.sent == [(3, "Просрочка msk")]
        assert [await status(tid) for tid in (1, 2, 3)] == ["receipt_sent", "paid", "overdue"]
        assert await quiet_hours.flush_due(clock[0]) == 0

    asyncio.run(run())


def test_same_reminder_window_survives_restart_and_allows_next_window(job, monkeypatch):
    clock, bot = job
    asyncio.run(configure())
    asyncio.run(add(1))
    clock[0] -= timedelta(days=3)
    asyncio.run(scheduler.send_payment_reminder(1))
    assert bot.sent == [(1, "До срока msk")]
    fresh = Transport()
    monkeypatch.setattr(scheduler, "_bot", fresh)
    asyncio.run(scheduler.send_payment_reminder(1))
    assert fresh.sent == []
    clock[0] += timedelta(days=2)
    asyncio.run(scheduler.send_payment_reminder(1))
    assert fresh.sent == [(1, "До срока msk")]



def test_shifted_date_jobs_restore_from_sqlite_after_restart(job, tmp_path, monkeypatch):
    from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    clock, bot = job
    store_url = f"sqlite:///{tmp_path / 'date-jobs.sqlite'}"

    def start_paused():
        engine = AsyncIOScheduler(jobstores={"default": SQLAlchemyJobStore(url=store_url)},
                                   timezone=scheduler.MOSCOW_TZ)
        engine.start(paused=True)
        monkeypatch.setattr(scheduler, "_scheduler", engine)
        return engine

    async def run():
        await configure()
        for tid in (1, 2):
            await add(tid)
        clock[0] -= timedelta(days=3)
        await db.set_setting("quiet_hours_enabled", "on")
        await db.set_setting("quiet_hours_start", "14:00")
        await db.set_setting("quiet_hours_end", "16:00")
        first = start_paused()
        try:
            for tid in (1, 2):
                await scheduler.send_payment_reminder(tid)
            assert len(first.get_jobs()) == 2 and bot.sent == []
        finally:
            first.shutdown(wait=False)
            await asyncio.sleep(0)
        await db.update_payment_status(1, "receipt_sent", receipt_file_id="morning-check")
        clock[0] += timedelta(hours=1)
        second = start_paused()
        try:
            restored = second.get_jobs()
            assert sorted([list(item.args) for item in restored]) == [[1], [2]]
            for item in restored:
                assert item.next_run_time.replace(tzinfo=None) == clock[0]
                await item.func(*item.args)
            await scheduler.send_payment_reminder(2)
            assert bot.sent == [(2, "До срока msk")]
            assert [await status(tid) for tid in (1, 2)] == ["receipt_sent", "not_paid"]
        finally:
            second.shutdown(wait=False)
            await asyncio.sleep(0)

    asyncio.run(run())


def test_lost_send_race_releases_only_its_own_claim(job, monkeypatch):
    clock, bot = job

    async def run():
        await configure()
        await add(1)
        await add(2)
        clock[0] -= timedelta(hours=1)
        original = scheduler._render_delegate_text

        async def submit_while_rendering(bot, tid, text):
            await db.update_payment_status(tid, "receipt_sent", receipt_file_id="check")
            return await original(bot, tid, text)

        monkeypatch.setattr(scheduler, "_render_delegate_text", submit_while_rendering)
        await scheduler.send_payment_reminder(1)
        assert bot.sent == [] and await status(1) == "receipt_sent"
        monkeypatch.setattr(scheduler, "_render_delegate_text", original)
        await db.update_payment_status(1, "not_paid", require_status="receipt_sent", receipt_file_id=None)
        await scheduler.send_payment_reminder(1)
        assert bot.sent == [(1, "До срока msk")] and await status(2) == "not_paid"

    asyncio.run(run())


def test_city_move_committed_during_sweep(job, monkeypatch):
    _, bot = job

    async def run():
        await configure()
        await add(1)
        await add(2, "spb", "Вход")
        original = scheduler.get_setting_typed_for_city
        moved = False

        async def move(key, city):
            nonlocal moved
            result = await original(key, city)
            if not moved and key == "payment_deadline" and city == "msk":
                moved = True
                async with db._connect() as conn:
                    await conn.execute(
                        "UPDATE users SET event_city='spb', payment_option='Вход' WHERE telegram_id=1",
                    )
                    await conn.commit()
            return result

        monkeypatch.setattr(scheduler, "get_setting_typed_for_city", move)
        await scheduler.sweep_payment_overdue()
        assert moved and bot.sent == []
        assert [await status(tid) for tid in (1, 2)] == ["not_paid", "not_paid"]
        assert (await db.get_user(1))["event_city"] == "spb"

    asyncio.run(run())


def test_transport_rejection_and_uncertain_outcome_preserve_correct_claims(job, monkeypatch):
    from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
    from database import session_remind_db as journal

    clock, bot = job
    attempts = []

    async def transport(tid, text, **kwargs):
        attempts.append(tid)
        if tid == 1 and attempts.count(tid) <= 2:
            raise TelegramRetryAfter(method=None, message="rate limit", retry_after=0)
        if tid == 2:
            raise TelegramForbiddenError(method=None, message="blocked")
        bot.sent.append((tid, text))
        if tid == 3:
            raise TimeoutError("response lost after acceptance")

    async def run():
        await configure()
        clock[0] -= timedelta(hours=1)
        for tid in (1, 2, 3):
            await add(tid)
        monkeypatch.setattr(bot, "send_message", transport)
        for tid in (1, 2, 3):
            await scheduler.send_payment_reminder(tid)
        assert attempts == [1, 1, 2, 3]
        assert bot.sent == [(3, "До срока msk")]

        # A session reminder with the very same owner and reference must retain its claim.
        async with db._connect() as conn:
            cur = await conn.execute(
                "SELECT ref FROM session_remind_sends WHERE telegram_id=? AND kind=?",
                (3, journal.KIND_PAYMENT_REMINDER),
            )
            ref = (await cur.fetchone())[0]
        assert not await journal.was_sent(1, journal.KIND_PAYMENT_REMINDER, ref)
        assert await journal.reserve(1, journal.KIND_REMIND, ref, clock[0].isoformat())
        assert await journal.reserve(1, journal.KIND_MORNING, ref, clock[0].isoformat())
        for tid in (1, 2, 3):
            await scheduler.send_payment_reminder(tid)
            await scheduler.send_payment_reminder(tid)
        assert attempts == [1, 1, 2, 3, 1]
        assert bot.sent == [(3, "До срока msk"), (1, "До срока msk")]
        assert await journal.was_sent(1, journal.KIND_REMIND, ref)
        assert await journal.was_sent(1, journal.KIND_MORNING, ref)

    asyncio.run(run())


def test_deadline_moved_during_delivery_and_before_quiet_flush(job, monkeypatch):
    clock, bot = job
    changed = DEADLINE + timedelta(days=7)

    async def run():
        await configure()
        await add(1)
        await add(2, "spb", "Вход")
        key = cities.per_city_key("payment_deadline", "msk")
        clock[0] -= timedelta(days=1)
        original = scheduler._render_delegate_text

        async def move_deadline(sender, tid, text):
            await db.set_setting(key, changed.strftime(DATE))
            return await original(sender, tid, text)

        monkeypatch.setattr(scheduler, "_render_delegate_text", move_deadline)
        await scheduler.send_payment_reminder(1)
        monkeypatch.setattr(scheduler, "_render_delegate_text", original)
        await scheduler.send_payment_reminder(1)
        await scheduler.send_payment_reminder(2)
        assert bot.sent == [(2, "До срока spb")]
        assert await status(1) == await status(2) == "not_paid"

        # Restoring the original deadline reopens the original, unspent reminder slot.
        await db.set_setting(key, DEADLINE.strftime(DATE))
        await scheduler.send_payment_reminder(1)
        await scheduler.send_payment_reminder(1)
        assert bot.sent == [(2, "До срока spb"), (1, "До срока msk")]
        clock[0] = DEADLINE
        await db.set_setting("quiet_hours_enabled", "on")
        await db.set_setting("quiet_hours_start", "14:00")
        await db.set_setting("quiet_hours_end", "16:00")
        await scheduler.sweep_payment_overdue()
        assert await quiet_hours.queued_count() == 1 and await status(1) == "overdue"
        await db.set_setting(key, changed.strftime(DATE))
        clock[0] += timedelta(hours=1)
        await quiet_hours.flush_due(clock[0])
        assert await quiet_hours.queued_count() == 0
        assert bot.sent == [(2, "До срока spb"), (1, "До срока msk")]
        assert [await status(tid) for tid in (1, 2)] == ["overdue", "not_paid"]

    asyncio.run(run())


@pytest.mark.parametrize("change,should_flip", [
    ("extend_city_deadline", False), ("disable_global_payment", False),
    ("add_free_city_override", False), ("remove_city_deadline", False),
    ("disable_city_scopes", False), ("edit_masked_global_deadline", True),
])
def test_sweep_checks_committed_settings_at_transition(job, monkeypatch, change, should_flip):
    _, bot = job

    async def run():
        await configure()
        await add(1)
        await add(2, "spb", "Вход")  # Still before its own deadline.
        future = (DEADLINE + timedelta(days=2)).strftime(DATE)
        city_deadline = cities.per_city_key("payment_deadline", "msk")
        city_options = cities.per_city_key("payment_options", "msk")
        await db.set_setting("payment_deadline", future)
        if change == "add_free_city_override":
            await db.set_setting("payment_options", "Билет|4000")
            await db.set_setting(city_options, "")  # Empty override inherits global tariff.
        original = scheduler.get_setting_typed_for_city
        edited = False

        async def edit_after_read(key, city):
            nonlocal edited
            value = await original(key, city)
            if city == "msk" and key == "payment_deadline" and not edited:
                assert value == DEADLINE and await status(1) == "not_paid"
                edited = True
                if change == "remove_city_deadline":
                    await db.delete_setting(city_deadline)
                else:
                    setting, updated = {
                        "extend_city_deadline": (city_deadline, future),
                        "disable_global_payment": ("payment_enabled", "off"),
                        "add_free_city_override": (city_options, "Билет|0"),
                        "disable_city_scopes": ("event_city_enabled", "off"),
                        "edit_masked_global_deadline": ("payment_deadline", "01.01.2030 00:00"),
                    }[change]
                    await db.set_setting(setting, updated)
            return value

        monkeypatch.setattr(scheduler, "get_setting_typed_for_city", edit_after_read)
        await scheduler.sweep_payment_overdue()
        assert edited
        assert [await status(tid) for tid in (1, 2)] == [
            "overdue" if should_flip else "not_paid", "not_paid",
        ]
        assert bot.sent == ([(1, "Просрочка msk")] if should_flip else [])
        assert await quiet_hours.queued_count() == 0

    asyncio.run(run())
