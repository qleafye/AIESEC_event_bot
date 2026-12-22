"""Opt-in latency of the 30-day audience read and of live registration and decision writes.

Set PRODUCT_PERF_TESTS=1. The test prints timings on stdout and does not write a report.
Analytics is the real queue and SQLite writer. Remote sends are not called.
"""
from __future__ import annotations

import asyncio
import math
import os
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone

import pytest

from dashboard.product_audience import summarize
from dashboard.product_scope import METHOD_VERSION, make_scope, read_frame
from dashboard.timeutil import MOSCOW_TZ

pytestmark = pytest.mark.skipif(
    os.environ.get("PRODUCT_PERF_TESTS") != "1",
    reason="heavy latency benchmark; set PRODUCT_PERF_TESTS=1",
)

ROWS = 100_000
PEOPLE = 2_000
WARMUP = 2
MEASURED = 20
REPORT_LIMIT_S = 2.0
OVERHEAD_TARGET_S = 0.020
SEASON = "forum26"
CITY = "msk"
ROLE = "participant"


def _p95(samples: list[float]) -> float:
    ordered = sorted(samples)
    index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return ordered[index]


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _alias(n: int) -> str:
    return f"{n:064x}"


def _fill_mixed(path: str, today: date) -> None:
    """100k rows: mini app opens, accepted steps, successes, and telegram steps."""
    from database.db import ensure_analytics_schema_sync

    ensure_analytics_schema_sync(path)
    start = datetime.combine(today - timedelta(days=29), datetime.min.time(), tzinfo=MOSCOW_TZ)
    span = 30 * 24 * 3600
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        rows = []
        for i in range(ROWS):
            person = (i // 4) % PEOPLE
            kind = i % 4
            when = start + timedelta(seconds=(i * span) / ROWS)
            stamp = _stamp(when)
            session = f"s{person}"
            if kind == 0:
                channel, entry, outcome, goal, step = "miniapp", "app_open", "opened", None, "open"
            elif kind == 1:
                channel, entry, outcome, goal, step = "miniapp", "accepted_step", "stepped", "registration", "confirm"
            elif kind == 2:
                channel, entry, outcome, goal, step = "miniapp", "server_result", "succeeded", "registration", "submit"
            else:
                channel, entry, outcome, goal, step = "telegram", "accepted_step", "started", "registration", "start"
                session = None
            rows.append((
                f"e{i:016d}",
                _alias(person),
                ROLE,
                channel,
                entry,
                "registration" if entry != "app_open" else None,
                step,
                goal,
                outcome,
                METHOD_VERSION,
                "default",
                CITY,
                SEASON,
                stamp,
                stamp,
                session,
                f"f{person}",
                stamp,
            ))
        conn.executemany(
            "INSERT INTO interaction_events ("
            "event_id, actor_alias, role_code, channel, entry_type, screen, step, goal, outcome, "
            "method_version, event_code, city, season, occurred_at, received_at, session_id, "
            "flow_id, recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        window_start = _stamp(start - timedelta(days=1))
        conn.execute(
            "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
            "VALUES ('bot', 'enabled', ?, NULL, 0), ('miniapp', 'enabled', ?, NULL, 0)",
            (window_start, window_start),
        )
        conn.commit()
    finally:
        conn.close()


def _counts(path: str) -> dict:
    conn = sqlite3.connect(path)
    try:
        total = conn.execute("SELECT COUNT(*) FROM interaction_events").fetchone()[0]
        kinds = dict(conn.execute(
            "SELECT entry_type || ':' || channel, COUNT(*) FROM interaction_events GROUP BY 1"
        ))
        goals = {
            (goal, outcome): count
            for goal, outcome, count in conn.execute(
                "SELECT COALESCE(goal, ''), outcome, COUNT(*) FROM interaction_events "
                "GROUP BY goal, outcome"
            )
        }
        return {"total": total, "kinds": kinds, "goals": goals}
    finally:
        conn.close()


def _journal_mode(path: str) -> str:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        conn.close()


def _ledger(path: str) -> dict:
    """Business tables plus analytics rows. Callers compare later snapshots as deltas."""
    conn = sqlite3.connect(path)
    try:
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        decisions = conn.execute("SELECT COUNT(*) FROM application_decisions").fetchone()[0]
        events = conn.execute("SELECT COUNT(*) FROM interaction_events").fetchone()[0]
        people = conn.execute(
            "SELECT COUNT(DISTINCT actor_alias) FROM interaction_events"
        ).fetchone()[0]
        loss_rows = conn.execute("SELECT COUNT(*) FROM analytics_loss").fetchone()[0]
        rows_lost = conn.execute(
            "SELECT COALESCE(SUM(rows_lost), 0) FROM analytics_loss"
        ).fetchone()[0]
        loss_reasons = {
            row[0]
            for row in conn.execute("SELECT DISTINCT reason FROM analytics_loss")
        }
        goals = {
            (goal, outcome): count
            for goal, outcome, count in conn.execute(
                "SELECT goal, outcome, COUNT(*) FROM interaction_events GROUP BY goal, outcome"
            )
        }
    finally:
        conn.close()
    return {
        "users": users,
        "decisions": decisions,
        "events": events,
        "people": people,
        "loss_rows": loss_rows,
        "rows_lost": rows_lost,
        "loss_reasons": loss_reasons,
        "goals": goals,
    }


def _goal_delta(before: dict, after: dict, key: tuple) -> int:
    return after["goals"].get(key, 0) - before["goals"].get(key, 0)


def _print_arm(label: str, samples: list[float]) -> None:
    ordered = sorted(samples)
    print(
        f"LATENCY {label} n={len(samples)} "
        f"min={ordered[0]*1000:.1f}ms p50={ordered[len(ordered)//2]*1000:.1f}ms "
        f"p95={_p95(samples)*1000:.1f}ms max={ordered[-1]*1000:.1f}ms",
        flush=True,
    )


async def _registration(rf, telegram_id: int) -> dict:
    draft = {
        "telegram_id": telegram_id,
        "kind": "new",
        "event_city": CITY,
        "answers": {"full_name": f"Делегат {telegram_id}", "event_city": CITY},
        "meta": {"analytics_flow_id": f"reg-{telegram_id}", "analytics_channel": "telegram"},
    }
    return await rf.finalize_data(telegram_id, f"d{telegram_id}", draft)


async def _decision(apps, telegram_id: int, manager: int) -> int:
    claimed = await apps.claim_approve(telegram_id)
    if not claimed:
        raise RuntimeError(f"claim missed {telegram_id}")
    token = apps.bind_product_flow(f"dec-{telegram_id}")
    try:
        return await apps.record_decision(
            telegram_id, "approved", None, manager,
            datetime(2026, 12, 22, 12, 0, 0), effects_already_sent=True,
        )
    finally:
        apps.reset_product_flow(token)


def _seed_pending(path: str, ids: list[int]) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executemany(
            "INSERT INTO users (telegram_id, full_name, status, event_city, season) "
            "VALUES (?, ?, 'pending', ?, ?)",
            [(tid, f"Карточка {tid}", CITY, SEASON) for tid in ids],
        )
        conn.commit()
    finally:
        conn.close()


def test_mixed_audience_and_live_operation_overhead(tmp_path, monkeypatch):
    from config import config
    from services import product_analytics as pa
    from services.applications import applications as apps
    from services.registration import reg_finalize as rf
    from tests._dbtpl import fast_init_db
    from tests.product_analytics_fixtures import TEST_HMAC_KEY

    db_path = tmp_path / "bench.sqlite"
    monkeypatch.setattr(config, "DB_PATH", str(db_path))
    fast_init_db()
    today = date(2026, 12, 22)
    _fill_mixed(str(db_path), today)
    assert _journal_mode(str(db_path)) == "wal"
    observed = _counts(str(db_path))
    assert observed["total"] == ROWS
    assert observed["kinds"]["app_open:miniapp"] == ROWS // 4
    assert observed["kinds"]["accepted_step:miniapp"] == ROWS // 4
    assert observed["kinds"]["server_result:miniapp"] == ROWS // 4
    assert observed["kinds"]["accepted_step:telegram"] == ROWS // 4
    assert observed["goals"][("registration", "succeeded")] == ROWS // 4
    assert observed["goals"][("registration", "stepped")] == ROWS // 4
    assert observed["goals"][("registration", "started")] == ROWS // 4

    scope = make_scope(
        viewer_cities=(CITY,),
        requested_city=CITY,
        role=ROLE,
        season=SEASON,
        event_code="default",
        period_start=today - timedelta(days=29),
        period_end=today,
        as_of=today,
    )
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        report_samples = []
        audience = None
        for i in range(WARMUP + MEASURED):
            began = time.perf_counter()
            frame = read_frame(conn, scope)
            audience = summarize(frame, scope)
            elapsed = time.perf_counter() - began
            if i >= WARMUP:
                report_samples.append(elapsed)
    finally:
        conn.close()
    assert audience is not None
    assert audience.base == PEOPLE
    assert audience.action_of_base.num > 0
    assert audience.chat_only + audience.both > 0
    assert audience.app_only + audience.both > 0
    _print_arm("read_frame+summarize 30d", report_samples)
    print(
        f"AUDIENCE base={audience.base} useful={audience.action_of_base.num} "
        f"chat_only={audience.chat_only} app_only={audience.app_only} both={audience.both} "
        f"goal_people={audience.goal_people} rows_in_frame_health={audience.complete}",
        flush=True,
    )
    report_p95 = _p95(report_samples)

    ops = WARMUP + MEASURED
    reg_ids = list(range(8_600_000, 8_600_000 + ops * 2))
    dec_ids = list(range(8_700_000, 8_700_000 + ops * 2))
    _seed_pending(str(db_path), dec_ids)
    seeded = _ledger(str(db_path))
    assert seeded["events"] == ROWS
    assert seeded["people"] == PEOPLE
    assert seeded["users"] == len(dec_ids)
    assert seeded["decisions"] == 0
    assert seeded["loss_rows"] == 2
    assert seeded["rows_lost"] == 0
    assert seeded["loss_reasons"] == {"enabled"}
    assert seeded["goals"][("registration", "succeeded")] == ROWS // 4
    pa.reset_for_tests()
    apps.reset_product_emit_for_tests()

    async def run_arm(enabled: bool, reg_slice: list[int], dec_slice: list[int]):
        monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1" if enabled else "0")
        monkeypatch.setenv("PRODUCT_ANALYTICS_HMAC_KEY", TEST_HMAC_KEY.decode())
        monkeypatch.delenv("PRODUCT_ANALYTICS_EVENT", raising=False)
        pa.configure(
            enabled=enabled,
            hmac_key=TEST_HMAC_KEY,
            db_path=str(db_path),
            write_timeout=0.5,
            source="bot",
        )
        reg_times = []
        dec_times = []
        reg_status = []
        for i, tid in enumerate(reg_slice):
            began = time.perf_counter()
            result = await _registration(rf, tid)
            elapsed = time.perf_counter() - began
            reg_status.append(result.get("status"))
            if i >= WARMUP:
                reg_times.append(elapsed)
        for i, tid in enumerate(dec_slice):
            began = time.perf_counter()
            decision_id = await _decision(apps, tid, 4242)
            elapsed = time.perf_counter() - began
            assert isinstance(decision_id, int) and decision_id > 0
            if i >= WARMUP:
                dec_times.append(elapsed)
        assert pa.flush(5.0)
        return reg_times, dec_times, reg_status

    try:
        off_reg, off_dec, off_status = asyncio.run(run_arm(
            False, reg_ids[:ops], dec_ids[:ops],
        ))
        after_off = _ledger(str(db_path))
        on_reg, on_dec, on_status = asyncio.run(run_arm(
            True, reg_ids[ops:], dec_ids[ops:],
        ))
        after_on = _ledger(str(db_path))
    finally:
        pa.reset_for_tests()
        apps.reset_product_emit_for_tests()

    assert _journal_mode(str(db_path)) == "wal"
    assert off_status == on_status
    assert set(off_status) <= {"pending", "approved"}
    assert len(off_status) == ops
    assert _goal_delta(seeded, after_off, ("registration", "succeeded")) == 0
    assert _goal_delta(seeded, after_off, ("application_decision", "succeeded")) == 0
    assert after_off["events"] == seeded["events"]
    assert after_off["users"] == seeded["users"] + ops
    assert after_off["decisions"] == seeded["decisions"] + ops
    assert after_off["rows_lost"] == 0
    assert after_off["loss_rows"] >= seeded["loss_rows"]
    assert after_off["loss_reasons"] <= {"enabled", "disabled"}
    assert _goal_delta(after_off, after_on, ("registration", "succeeded")) == ops
    assert _goal_delta(after_off, after_on, ("application_decision", "succeeded")) == ops
    assert after_on["events"] == after_off["events"] + ops * 2
    assert after_on["users"] == after_off["users"] + ops
    assert after_on["decisions"] == after_off["decisions"] + ops
    assert after_on["events"] >= seeded["events"]
    assert after_on["users"] >= seeded["users"]
    assert after_on["decisions"] >= seeded["decisions"]
    assert after_on["rows_lost"] == 0
    assert after_on["loss_rows"] >= after_off["loss_rows"]
    assert after_on["loss_reasons"] <= {"enabled", "disabled"}
    assert after_on["people"] >= PEOPLE
    assert len(off_reg) == MEASURED and len(on_reg) == MEASURED
    assert len(off_dec) == MEASURED and len(on_dec) == MEASURED
    assert len(report_samples) == MEASURED

    _print_arm("registration finalize_data disabled", off_reg)
    _print_arm("registration finalize_data enabled", on_reg)
    _print_arm("decision claim+record disabled", off_dec)
    _print_arm("decision claim+record enabled", on_dec)
    reg_overhead = _p95(on_reg) - _p95(off_reg)
    dec_overhead = _p95(on_dec) - _p95(off_dec)
    print(
        f"OVERHEAD registration_p95={reg_overhead*1000:.1f}ms "
        f"decision_p95={dec_overhead*1000:.1f}ms target={OVERHEAD_TARGET_S*1000:.0f}ms "
        f"registration_met={reg_overhead <= OVERHEAD_TARGET_S} "
        f"decision_met={dec_overhead <= OVERHEAD_TARGET_S}",
        flush=True,
    )
    print(
        f"OBSERVED frame={observed['kinds']} "
        f"delta_off_users={after_off['users'] - seeded['users']} "
        f"delta_off_decisions={after_off['decisions'] - seeded['decisions']} "
        f"delta_off_events={after_off['events'] - seeded['events']} "
        f"delta_on_users={after_on['users'] - after_off['users']} "
        f"delta_on_decisions={after_on['decisions'] - after_off['decisions']} "
        f"delta_on_events={after_on['events'] - after_off['events']} "
        f"rows_lost={after_on['rows_lost']} people_seed={seeded['people']}",
        flush=True,
    )
    print(
        f"REPORT_P95 {report_p95*1000:.1f}ms limit={REPORT_LIMIT_S*1000:.0f}ms "
        f"met={report_p95 <= REPORT_LIMIT_S}",
        flush=True,
    )
    assert reg_overhead <= OVERHEAD_TARGET_S, reg_overhead
    assert dec_overhead <= OVERHEAD_TARGET_S, dec_overhead
    assert report_p95 <= REPORT_LIMIT_S, report_p95
