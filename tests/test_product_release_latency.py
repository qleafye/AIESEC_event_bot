"""Production regressions for the scoped frame and the SQLite writer lifetime."""
from __future__ import annotations

import sqlite3
import threading
from datetime import date

import pytest

from dashboard.product_audience import _remember, _returns, summarize
from dashboard.product_scope import make_scope, read_frame
from services import product_analytics as pa
from tests.test_product_scope import insert, memory
from tests.test_product_writer import _attributes, _event_ids, _loss_rows, _setup


def test_product_writer_reuses_one_connection_until_shutdown(tmp_path, monkeypatch):
    path = tmp_path / "writer.sqlite"
    _setup(path)
    original = sqlite3.connect
    created = []
    closed = []

    class Tracked(sqlite3.Connection):
        def close(self):
            closed.append((id(self), threading.get_ident()))
            super().close()

    def connect(*args, **kwargs):
        if threading.current_thread() is not pa._state.thread:
            return original(*args, **kwargs)
        conn = original(*args, factory=Tracked, **kwargs)
        created.append((id(conn), threading.get_ident()))
        return conn

    monkeypatch.setattr(pa.sqlite3, "connect", connect)
    try:
        for index in range(3):
            pa.record_for_actor(
                _attributes(f"evt-life-{index:04d}"), channel="telegram", raw_id="tg-1",
            )
            assert pa.flush(3)
            assert len(_event_ids(path)) == index + 1
        assert len(created) == 1
        assert created[0][1] != threading.get_ident()
        assert closed == []
    finally:
        pa.shutdown_producer(timeout=3)
    assert closed == created


def test_product_writer_failed_batch_is_atomic_and_next_batch_commits(tmp_path, monkeypatch):
    path = tmp_path / "writer-failed.sqlite"
    _setup(path)
    original = pa._insert

    def reject_second(conn, row):
        if row["event_id"] == "evt-failure-0002":
            raise sqlite3.OperationalError("forced write failure")
        return original(conn, row)

    monkeypatch.setattr(pa, "_insert", reject_second)
    try:
        pa.hold_writes()
        try:
            for i in (1, 2):
                pa.record_for_actor(
                    _attributes(f"evt-failure-{i:04d}"), channel="telegram", raw_id="tg-1",
                )
        finally:
            pa.resume_writes()
        assert pa.flush(3)
        assert _event_ids(path) == []
        assert sum(row[4] for row in _loss_rows(path) if row[1] == "write_failure") == 2
        pa.record_for_actor(_attributes("evt-after-0003"), channel="telegram", raw_id="tg-1")
        assert pa.flush(3)
        assert _event_ids(path) == ["evt-after-0003"]
    finally:
        pa.shutdown_producer(timeout=3)


def test_product_same_day_min_seq_controls_first_visit_and_returns():
    days = {}
    first, following, end = date(2026, 12, 1), date(2026, 12, 3), date(2026, 12, 10)
    for visit, seq in [(3, 5), (9, 7), (9, 3), (9, 4)]:
        _remember(days, 1, first, visit, seq)
    _remember(days, 1, following, 9, 8)
    assert days == {1: [(first, 3, 5), (first, 9, 3), (following, 9, 8)]}
    assert _returns(days, first, end, end, ()) == (0, 1, 0)
    _remember(days, 1, following, 3, 9)
    assert _returns(days, first, end, end, ()) == (1, 1, 0)


def test_product_mixed_channels_same_session_before_and_after_open():
    conn = memory()
    stamp = "2026-12-01T10:00:00Z"
    data = [
        ("a", "miniapp", "accepted_step", "stepped", "s1"),
        ("a", "miniapp", "app_open", "opened", "s1"),
        ("a", "telegram", "command", "started", None),
        ("a", "miniapp", "accepted_step", "stepped", "s1"),
        ("a", "miniapp", "server_result", "succeeded", "s1"),
        ("b", "miniapp", "app_open", "opened", "s1"),
    ]
    try:
        for index, (alias, channel, entry, outcome, session) in enumerate(data):
            insert(
                conn, event_id=f"id-{index}", actor_alias=alias, channel=channel,
                entry_type=entry, outcome=outcome, session_id=session,
                event_code="default" if index % 2 else None,
                occurred_at=stamp, received_at=stamp, goal="registration",
            )
        scope = make_scope(
            viewer_cities=("spb",), requested_city="spb", role="participant",
            season="Форум'26", period_start=date(2026, 12, 1),
            period_end=date(2026, 12, 22), as_of=date(2026, 12, 22),
        )
        frame = read_frame(conn, scope)
    finally:
        conn.close()
    assert [r.visit for r in frame.rows] == [1, 2, 3, 2, 2, 4]
    assert [r.useful for r in frame.rows] == [False, False, False, True, True, False]
    assert frame.rows[:2] == tuple(frame.rows)[:2]
    assert frame.rows[-1].person != frame.rows[0].person
    assert tuple(frame.records()) == tuple(frame.rows)
    with pytest.raises(IndexError):
        _ = frame.rows[len(data)]
    result = summarize(frame, scope)
    assert (result.base, result.visits, result.visit_people, result.goal_people) == (2, 2, 2, 1)
    assert (result.lost_opens, result.both, result.app_only) == (1, 1, 1)
