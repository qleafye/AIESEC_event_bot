"""Parity and CPU budget for read_frame + summarize on a mixed 30-day frame.

Wall time is printed beside process CPU so a busy pytest run can be told apart
from work done in this process. No cross-request cache.
"""
from __future__ import annotations

import gc
import math
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone

from dashboard.product_audience import summarize
from dashboard.product_scope import METHOD_VERSION, make_scope, msk_day, read_frame
from dashboard.timeutil import MOSCOW_TZ
from tests.test_product_scope import analytics_ddl, insert, memory

ROWS = 100_000
CPU_BUDGET_S = 2.0


def _oracle_day(stamp: str) -> date | None:
    if len(stamp) != 20 or stamp[10] != "T" or not stamp.endswith("Z"):
        return None
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(MOSCOW_TZ).date()


def _p95(samples: list[float]) -> float:
    ordered = sorted(samples)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def test_msk_day_matches_zoneinfo_and_rejects_malformed():
    stamps = [
        "2010-03-27T22:30:00Z",
        "2010-03-28T01:30:00Z",
        "2011-03-26T22:30:00Z",
        "2014-10-25T20:30:00Z",
        "2014-10-25T21:59:59Z",
        "2014-10-25T22:00:00Z",
        "2014-10-25T23:30:00Z",
        "2026-02-28T20:59:59Z",
        "2026-02-28T21:00:00Z",
        "2026-12-22T00:00:00Z",
        "2016-02-29T12:00:00Z",
    ]
    day = date(2010, 1, 1)
    while day < date(2016, 1, 2):
        stamps.append(f"{day.isoformat()}T00:30:00Z")
        stamps.append(f"{day.isoformat()}T20:30:00Z")
        stamps.append(f"{day.isoformat()}T21:30:00Z")
        day += timedelta(days=17)
    for stamp in stamps:
        assert msk_day(stamp) == _oracle_day(stamp), stamp
    for bad in (
        "2026-02-29T00:00:00Z",
        "2026-13-01T00:00:00Z",
        "2026-12-22T24:00:00Z",
        "2026-12-22T00:60:00Z",
        "2026-12-22T00:00:60Z",
        "2026-12-22T00:00:00z",
        "2026-12-22 00:00:00Z",
        "not-a-stamp",
        "2026-12-22T00:00:00+00:00",
        "2026-1-01T00:00:00Z",
        "2014-10-25T22:00:00",
    ):
        assert msk_day(bad) is None
        assert _oracle_day(bad) is None


def test_frame_order_cities_null_code_dupes_malformed_and_older_window():
    conn = memory()
    conn.row_factory = sqlite3.Row
    period_start = date(2026, 12, 1)
    period_end = date(2026, 12, 22)
    # До scan_start (МСК 2026-11-22): не входит. В lookback: входит, но не в базу периода.
    rows = [
        ("old", "spb", None, "2026-11-21T20:59:59Z", "a"),
        ("look", "msk", None, "2026-11-21T21:00:00Z", "a"),
        ("null-spb", "spb", None, "2026-12-01T18:00:00Z", "n"),
        ("def-msk", "msk", "default", "2026-12-01T18:00:00Z", "m"),
        ("dup-1", "msk", "default", "2026-12-02T10:00:00Z", "m"),
        ("bad", "msk", "default", "2026-13-01T00:00:00Z", "m"),
        ("bad-sec", "msk", "default", "2026-12-02T10:00:60Z", "m"),
        ("dup-2", "spb", None, "2026-12-02T10:00:00Z", "n"),
        ("other", "msk", "yl26", "2026-12-03T10:00:00Z", "m"),
        ("late", "spb", "default", "2026-12-22T20:59:59Z", "z"),
        ("past", "spb", "default", "2026-12-22T21:00:00Z", "z"),
    ]
    for event_id, city, code, stamp, alias in rows:
        insert(
            conn,
            event_id=event_id,
            actor_alias=alias,
            city=city,
            event_code=code,
            occurred_at=stamp,
            received_at=stamp,
            channel="telegram",
            entry_type="command",
            outcome="stepped",
        )
    scope = make_scope(
        viewer_cities=("msk", "spb"),
        requested_city=None,
        role="participant",
        season="Форум'26",
        event_code="default",
        period_start=period_start,
        period_end=period_end,
        as_of=period_end,
    )
    frame = read_frame(conn, scope)
    assert conn.row_factory is sqlite3.Row
    got = [(row.occurred_at, row.seq, row.person, row.on) for row in frame.rows]
    # rowid order follows insert order. NULL and default at the same stamp merge by seq.
    assert [item[0] for item in got] == [
        "2026-11-21T21:00:00Z",
        "2026-12-01T18:00:00Z",
        "2026-12-01T18:00:00Z",
        "2026-12-02T10:00:00Z",
        "2026-12-02T10:00:00Z",
        "2026-12-22T20:59:59Z",
    ]
    assert got[1][0] == got[2][0] and got[1][1] < got[2][1]
    assert got[3][1] < got[4][1]
    for row in frame.rows:
        assert row.on == _oracle_day(row.occurred_at)
    assert frame.rows[0].on == date(2026, 11, 22)
    assert frame.rows[1].person != frame.rows[2].person
    assert frame.rows[3].person == frame.rows[1].person or frame.rows[3].person == frame.rows[2].person
    # Повтор того же запроса не зависит от кэша предыдущего.
    again = read_frame(conn, scope)
    assert [(row.seq, row.on, row.person) for row in again.rows] == [
        (row.seq, row.on, row.person) for row in frame.rows
    ]
    audience = summarize(frame, scope)
    audience_again = summarize(again, scope)
    assert audience == audience_again
    assert "old" not in {row.occurred_at for row in frame.rows}
    assert "2026-12-22T21:00:00Z" not in {row.occurred_at for row in frame.rows}

    only = make_scope(
        viewer_cities=("msk", "spb"),
        requested_city=None,
        role="participant",
        season="Форум'26",
        event_code="yl26",
        period_start=period_start,
        period_end=period_end,
        as_of=period_end,
    )
    coded = read_frame(conn, only)
    assert [row.occurred_at for row in coded.rows] == ["2026-12-03T10:00:00Z"]
    assert coded.rows[0].on == _oracle_day("2026-12-03T10:00:00Z")
    conn.close()


def _fill(path: str, today: date) -> None:
    conn = sqlite3.connect(path)
    try:
        for statement in analytics_ddl():
            conn.execute(statement)
        conn.execute(
            "INSERT INTO analytics_schema (id, version) VALUES (1, 1)"
        )
        start = datetime.combine(today - timedelta(days=29), datetime.min.time(), tzinfo=MOSCOW_TZ)
        span = 30 * 24 * 3600
        batch = []
        for i in range(ROWS):
            person = (i // 4) % 2000
            kind = i % 4
            when = start + timedelta(seconds=(i * span) / ROWS)
            stamp = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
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
            batch.append((
                f"e{i:016d}", f"{person:064x}", "participant", channel, entry,
                "registration" if entry != "app_open" else None,
                step, goal, outcome, METHOD_VERSION, "default", "msk", "forum26",
                stamp, stamp, session, f"f{person}", stamp,
            ))
        conn.executemany(
            "INSERT INTO interaction_events ("
            "event_id, actor_alias, role_code, channel, entry_type, screen, step, goal, outcome, "
            "method_version, event_code, city, season, occurred_at, received_at, session_id, "
            "flow_id, recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            batch,
        )
        window = (start - timedelta(days=1)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
            "VALUES ('bot', 'enabled', ?, NULL, 0), ('miniapp', 'enabled', ?, NULL, 0)",
            (window, window),
        )
        conn.commit()
    finally:
        conn.close()


def test_mixed_100k_cpu_budget_and_repeat_parity(tmp_path):
    today = date(2026, 12, 22)
    path = tmp_path / "frame.sqlite"
    _fill(str(path), today)
    scope = make_scope(
        viewer_cities=("msk",),
        requested_city="msk",
        role="participant",
        season="forum26",
        event_code="default",
        period_start=today - timedelta(days=29),
        period_end=today,
        as_of=today,
    )
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    walls: list[float] = []
    cpus: list[float] = []
    signature = None
    try:
        frame = None
        audience = None
        for i in range(4):
            frame = None
            audience = None
            gc.collect()
            cpu0 = time.process_time()
            wall0 = time.perf_counter()
            frame = read_frame(conn, scope)
            audience = summarize(frame, scope)
            wall = time.perf_counter() - wall0
            cpu = time.process_time() - cpu0
            if i == 0:
                continue
            walls.append(wall)
            cpus.append(cpu)
            sign = (
                len(frame.rows), audience.base, audience.action_of_base.num,
                audience.active_30, audience.visits, audience.chat_only, audience.goal_people,
            )
            assert signature is None or sign == signature
            signature = sign
            print(
                f"FRAME wall={wall*1000:.1f}ms cpu={cpu*1000:.1f}ms rows={len(frame.rows)}",
                flush=True,
            )
    finally:
        conn.close()
    assert signature is not None and signature[0] == ROWS
    assert signature[1] > 0 and signature[2] > 0
    wall_p95 = _p95(walls)
    cpu_p95 = _p95(cpus)
    print(
        f"FRAME p95 wall={wall_p95*1000:.1f}ms cpu={cpu_p95*1000:.1f}ms "
        f"(wall includes other pytest processes; budget is process CPU)",
        flush=True,
    )
    assert cpu_p95 < CPU_BUDGET_S
