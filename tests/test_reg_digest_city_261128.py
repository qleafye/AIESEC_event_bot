"""Город на режиме уведомлений о новых заявках и окне дайджеста.

Общее «сразу». У города не по умолчанию — «пачкой» и свои минуты. Пустой город
заявки при включённом модуле читает общее и не становится Москвой. Перезапуск
читает минуты каждой очереди отдельно, в том числе очереди без города.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from config import config
from database import db
from domain.cities import default_city_code, per_city_key
from services import reg_digest as rd
from services import scheduler as sched
from tests._dbtpl import fast_init_db

DELEGATE_SPB = 26112801
DELEGATE_EMPTY = 26112802
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=sched.MOSCOW_TZ)


def _ready(tmp_path, name):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()


class _FrozenDatetime:
    def __init__(self, frozen):
        self._frozen = frozen

    def now(self, tz=None):
        return self._frozen

    def strptime(self, *args, **kwargs):
        return datetime.strptime(*args, **kwargs)


class _FakeScheduler:
    def __init__(self):
        self.jobs = {}
        self.add_calls = []

    def add_job(self, func, trigger, **kw):
        self.add_calls.append((func, trigger, kw))
        self.jobs[kw["id"]] = kw

    def get_job(self, jid):
        return self.jobs.get(jid)


def _capture_notify(monkeypatch):
    from handlers.access import admin_caps
    calls = []

    async def fake(bot, cap, text, *, parse_mode=None, city=None):
        calls.append({"cap": cap, "text": text, "city": city})
        return 1

    monkeypatch.setattr(admin_caps, "notify_by_capability", fake)
    return calls


def _arm(monkeypatch):
    fake = _FakeScheduler()
    monkeypatch.setattr(sched, "_scheduler", fake)
    monkeypatch.setattr(rd, "datetime", _FrozenDatetime(NOW))
    return fake


def test_spb_digest_arms_job_with_city_minutes(tmp_path, monkeypatch):
    _ready(tmp_path, "reg_digest_city_spb.db")
    calls = _capture_notify(monkeypatch)
    fake = _arm(monkeypatch)
    assert default_city_code() != "spb"

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("reg_submit_notify_mode", "each")
        await db.set_setting(per_city_key("reg_submit_notify_mode", "spb"), "digest")
        await db.set_setting(per_city_key("reg_submit_digest_minutes", "spb"), "6")
        await rd.notify_application(
            None, telegram_id=DELEGATE_SPB, admin_text="заявка", city_raw="spb",
        )

    asyncio.run(scenario())
    assert calls == []
    assert len(fake.add_calls) == 1
    _func, trigger, kw = fake.add_calls[0]
    assert trigger == "date"
    assert kw["id"] == "reg_digest:spb" and kw["args"] == ["spb"]
    assert kw["run_date"] == NOW + timedelta(minutes=6)


def test_empty_city_reads_common_and_does_not_become_moscow(tmp_path, monkeypatch):
    _ready(tmp_path, "reg_digest_city_empty.db")
    calls = _capture_notify(monkeypatch)
    fake = _arm(monkeypatch)

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("reg_submit_notify_mode", "each")
        await db.set_setting(per_city_key("reg_submit_notify_mode", "msk"), "digest")
        await db.set_setting(per_city_key("reg_submit_digest_minutes", "msk"), "30")
        for city in (None, "", "   ", "*"):
            await rd.notify_application(
                None, telegram_id=DELEGATE_EMPTY, admin_text="без города", city_raw=city,
            )

    asyncio.run(scenario())
    assert len(calls) == 4
    assert all(call["city"] is None and call["cap"] == "moderate_reg" for call in calls)
    assert fake.add_calls == []
    assert asyncio.run(db.list_unsent_reg_digest(all_cities=True)) == []


def test_rearm_reads_minutes_inside_the_city_loop(tmp_path, monkeypatch):
    _ready(tmp_path, "reg_digest_city_rearm.db")
    fake = _arm(monkeypatch)
    created = "2026-11-28 11:58:00"

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("reg_submit_digest_minutes", "20")
        await db.set_setting(per_city_key("reg_submit_digest_minutes", "spb"), "4")
        await db.set_setting(per_city_key("reg_submit_digest_minutes", "tyumen"), "9")
        await db.set_setting(per_city_key("reg_submit_digest_minutes", "msk"), "30")
        await db.enqueue_reg_digest(DELEGATE_SPB, "spb", created)
        await db.enqueue_reg_digest(DELEGATE_EMPTY, "tyumen", created)
        await db.enqueue_reg_digest(DELEGATE_EMPTY, None, created)
        return await rd.rearm_pending_digests()

    armed = asyncio.run(scenario())
    assert set(armed) == {"spb", "tyumen", None}
    by_id = {kw["id"]: kw["run_date"] for _func, _trigger, kw in fake.add_calls}
    assert by_id["reg_digest:spb"] == NOW + timedelta(minutes=2)
    assert by_id["reg_digest:tyumen"] == NOW + timedelta(minutes=7)
    assert by_id["reg_digest:all"] == NOW + timedelta(minutes=18)
    assert "reg_digest:msk" not in by_id


def test_rearm_overdue_city_and_common_queues_run_now(tmp_path, monkeypatch):
    _ready(tmp_path, "reg_digest_city_overdue.db")
    fake = _arm(monkeypatch)
    created = "2026-11-28 11:00:00"
    intervals = {"spb": "4", "tyumen": "9", "msk": "30", None: "20"}

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        for city, minutes in intervals.items():
            key = per_city_key("reg_submit_digest_minutes", city) if city else "reg_submit_digest_minutes"
            await db.set_setting(key, minutes)
            await db.enqueue_reg_digest(DELEGATE_SPB, city, created)
        assert set(await rd.rearm_pending_digests()) == set(intervals)
        assert await rd.rearm_pending_digests() == []

    asyncio.run(scenario())
    assert {kwargs["id"]: kwargs["run_date"] for _, _, kwargs in fake.add_calls} == {
        rd.digest_job_id(city): NOW for city in intervals
    }
