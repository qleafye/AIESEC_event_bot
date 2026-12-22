"""Контрольная выборка 66-05: права, схема, пробелы, чужой город."""
from __future__ import annotations

import ast
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from dashboard.product_scope import (
    DEFAULT_EVENT_CODE,
    SCHEMA_VERSION,
    ScopeError,
    _covers,
    inspect_store,
    make_scope,
    read_frame,
)

ROOT = Path(__file__).resolve().parents[1]


def analytics_ddl() -> tuple[str, ...]:
    tree = ast.parse((ROOT / "database" / "db.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "_ANALYTICS_DDL":
                    value = ast.literal_eval(node.value)
                    assert isinstance(value, tuple) and value
                    return value
    raise AssertionError("_ANALYTICS_DDL")


def memory(ddl: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    if ddl:
        for statement in analytics_ddl():
            conn.execute(statement)
        conn.execute(
            "INSERT INTO analytics_schema (id, version) VALUES (1, ?)",
            (SCHEMA_VERSION,),
        )
    return conn


def scope(**kwargs):
    base = dict(
        viewer_cities=("spb",),
        requested_city="spb",
        role="participant",
        season="Форум'26",
        event_code=DEFAULT_EVENT_CODE,
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 10),
        as_of=date(2026, 1, 10),
    )
    base.update(kwargs)
    return make_scope(**base)


def insert(conn, **kwargs):
    row = dict(
        event_id=kwargs.pop("event_id"),
        actor_alias=kwargs.pop("actor_alias"),
        role_code=kwargs.pop("role_code", "participant"),
        channel=kwargs.pop("channel", "telegram"),
        entry_type=kwargs.pop("entry_type", "command"),
        screen=kwargs.pop("screen", None),
        button=kwargs.pop("button", None),
        step=kwargs.pop("step", None),
        goal=kwargs.pop("goal", None),
        outcome=kwargs.pop("outcome", "stepped"),
        ui_version=kwargs.pop("ui_version", "ui1"),
        method_version=kwargs.pop("method_version", "pa66.1"),
        event_code=kwargs.pop("event_code", None),
        city=kwargs.pop("city", "spb"),
        season=kwargs.pop("season", "Форум'26"),
        occurred_at=kwargs.pop("occurred_at"),
        received_at=kwargs.pop("received_at"),
        session_id=kwargs.pop("session_id", None),
        flow_id=kwargs.pop("flow_id", None),
        attempt_key=kwargs.pop("attempt_key", None),
        recorded_at="2026-01-01T08:00:01Z",
    )
    assert not kwargs
    columns = list(row)
    conn.execute(
        f"INSERT INTO interaction_events ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)})",
        tuple(row[name] for name in columns),
    )


def test_city_observer_rejects_unknown_and_other_city():
    with pytest.raises(ScopeError):
        scope(requested_city="kzn")
    with pytest.raises(ScopeError):
        scope(requested_city="msk")
    with pytest.raises(ScopeError):
        scope(viewer_cities=("spb",), requested_city=None)
    both = scope(viewer_cities=("msk", "spb"), requested_city=None)
    assert both.cities == ("msk", "spb")


def test_season_keeps_case_and_cyrillic():
    forum = scope(season="Форум'26")
    youth = scope(season="YL'26")
    assert forum.season == "Форум'26"
    assert youth.season == "YL'26"
    assert forum.season != "форум'26"


def test_event_code_is_not_the_registry_source_key():
    chosen = scope(event_code="yl26")
    assert chosen.event_code == "yl26"
    assert chosen.registry_source is None
    assert DEFAULT_EVENT_CODE == "default"


def test_missing_tables_differ_from_empty_and_newer_schema():
    bare = memory(ddl=False)
    health = inspect_store(bare, scope())
    assert health.kind == "missing"
    assert "missing_tables" in health.gaps

    empty = memory()
    health = inspect_store(empty, scope())
    assert health.kind == "empty"
    assert health.gaps == ()

    newer = memory()
    newer.execute("UPDATE analytics_schema SET version = 2 WHERE id = 1")
    health = inspect_store(newer, scope())
    assert health.kind == "schema"
    assert "schema_version" in health.gaps


def test_loss_and_purge_are_gaps_without_reading_other_city():
    conn = memory()
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('bot', 'enabled', '2025-12-01T00:00:00Z', NULL, 0)"
    )
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('miniapp', 'enabled', '2026-01-03T00:00:00Z', NULL, 0)"
    )
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('miniapp', 'overflow', '2026-01-04T00:00:00Z', '2026-01-04T01:00:00Z', 3)"
    )
    conn.execute(
        "UPDATE analytics_observation SET purged_before = '2026-01-02T00:00:00Z' WHERE id = 1"
    )
    health = inspect_store(conn, scope())
    assert health.kind == "gaps"
    assert "sources" in health.gaps
    assert "overflow" in health.gaps
    assert "truncated" in health.gaps
    assert health.loss_rows == 3


def test_disabled_interval_and_query_plan_uses_scope_index():
    conn = memory()
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('bot', 'disabled', '2026-01-02T00:00:00Z', '2026-01-03T00:00:00Z', 0)"
    )
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('miniapp', 'disabled', '2026-01-02T00:00:00Z', '2026-01-03T00:00:00Z', 1)"
    )
    health = inspect_store(conn, scope())
    assert "disabled" in health.gaps
    assert "write_failure" not in health.gaps
    insert(
        conn,
        event_id="Evtspb0001",
        actor_alias="a" * 64,
        occurred_at="2026-01-01T08:00:00Z",
        received_at="2026-01-01T08:00:00Z",
        city="spb",
    )
    insert(
        conn,
        event_id="Evtmsk0001",
        actor_alias="b" * 64,
        occurred_at="2026-01-01T08:00:00Z",
        received_at="2026-01-01T08:00:00Z",
        city="msk",
    )
    conn.execute("PRAGMA query_only=ON")
    frame = read_frame(conn, scope())
    assert frame.health.kind == "gaps"
    assert [row.person for row in frame.rows] == [1]
    assert "b" * 64 not in repr(frame)
    plan = conn.execute(
        "EXPLAIN QUERY PLAN SELECT rowid AS seq FROM interaction_events "
        "WHERE event_code IS ? AND city = ? AND season IS ? AND role_code = ? "
        "AND occurred_at >= ? AND occurred_at < ?",
        (None, "spb", "Форум'26", "participant", "2025-12-31T21:00:00Z", "2026-01-11T21:00:00Z"),
    ).fetchall()
    assert any("idx_interaction_scope_time" in " ".join(str(cell) for cell in row) for row in plan)


def test_null_event_code_counts_as_default_and_role_season_split():
    conn = memory()
    insert(
        conn,
        event_id="Evtdefault1",
        actor_alias="c" * 64,
        occurred_at="2026-01-01T08:00:00Z",
        received_at="2026-01-01T08:00:00Z",
        event_code=None,
    )
    insert(
        conn,
        event_id="Evtyl260001",
        actor_alias="d" * 64,
        occurred_at="2026-01-01T08:00:00Z",
        received_at="2026-01-01T08:00:00Z",
        event_code="yl26",
    )
    insert(
        conn,
        event_id="Evtrole0001",
        actor_alias="c" * 64,
        occurred_at="2026-01-01T09:00:00Z",
        received_at="2026-01-01T09:00:00Z",
        role_code="organizer",
        channel="telegram",
        entry_type="button",
    )
    insert(
        conn,
        event_id="Evtses00001",
        actor_alias="e" * 64,
        occurred_at="2026-01-01T09:00:00Z",
        received_at="2026-01-01T09:00:00Z",
        season="YL'26",
    )
    frame = read_frame(conn, scope())
    assert len(frame.rows) == 1
    assert frame.rows[0].channel == "telegram"
    other = read_frame(conn, scope(season="YL'26"))
    assert len(other.rows) == 1
    coded = read_frame(conn, scope(event_code="yl26"))
    assert len(coded.rows) == 1


def test_frame_orders_ties_by_rowid_and_hides_identifiers():
    conn = memory()
    insert(
        conn,
        event_id="Evtsecond01",
        actor_alias="f" * 64,
        occurred_at="2026-01-01T08:00:00Z",
        received_at="2026-01-01T08:00:00Z",
        session_id="sess-secret",
    )
    insert(
        conn,
        event_id="Evtfirst001",
        actor_alias="f" * 64,
        occurred_at="2026-01-01T08:00:00Z",
        received_at="2026-01-01T08:00:00Z",
        entry_type="button",
        session_id="sess-secret",
    )
    conn.execute("PRAGMA query_only=ON")
    frame = read_frame(conn, scope())
    assert [row.seq for row in frame.rows] == sorted(row.seq for row in frame.rows)
    text = repr(frame)
    assert "sess-secret" not in text
    assert "f" * 64 not in text
    assert frame.rows[0].seq < frame.rows[1].seq


def test_frame_keeps_step_button_flow_and_utc_seconds():
    conn = memory()
    insert(
        conn,
        event_id="Evtpath0001",
        actor_alias="p" * 64,
        channel="miniapp",
        entry_type="accepted_step",
        outcome="started",
        step="name",
        button="submit",
        flow_id="flow-1",
        occurred_at="2026-01-04T08:00:01Z",
        received_at="2026-01-04T08:00:01Z",
        session_id="path",
        screen="form",
    )
    frame = read_frame(conn, scope())
    row = frame.rows[0]
    assert row.step == "name"
    assert row.button == "submit"
    assert row.flow_id == "flow-1"
    assert row.occurred_at == "2026-01-04T08:00:01Z"
    assert row.method_version == "pa66.1"
    assert "p" * 64 not in repr(frame)


def test_private_identity_links_do_not_merge_actors():
    conn = memory()
    left = "l" * 64
    right = "r" * 64
    conn.execute(
        "INSERT INTO analytics_identity_links "
        "(subject_alias, canonical_alias, platform, linked_at, retain_until) "
        "VALUES (?, ?, 'telegram', '2026-01-01T00:00:00Z', '2026-04-01T00:00:00Z')",
        (left, right),
    )
    insert(
        conn,
        event_id="Evtlink0001",
        actor_alias=left,
        occurred_at="2026-01-01T08:00:00Z",
        received_at="2026-01-01T08:00:00Z",
    )
    insert(
        conn,
        event_id="Evtlink0002",
        actor_alias=right,
        occurred_at="2026-01-01T09:00:00Z",
        received_at="2026-01-01T09:00:00Z",
    )
    frame = read_frame(conn, scope())
    assert [row.person for row in frame.rows] == [1, 2]
    text = repr(frame)
    assert left not in text
    assert right not in text


def test_health_uses_overlapping_switch_intervals():
    covered = memory()
    covered.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('bot', 'enabled', '2025-12-01T00:00:00Z', '2026-06-01T00:00:00Z', 0)"
    )
    covered.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('bot', 'enabled', '2026-06-01T00:00:00Z', NULL, 0)"
    )
    covered.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('miniapp', 'enabled', '2025-12-01T00:00:00Z', NULL, 0)"
    )
    covered.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('miniapp', 'overflow', '2026-02-01T00:00:00Z', '2026-02-01T01:00:00Z', 40)"
    )
    health = inspect_store(covered, scope())
    assert "sources" not in health.gaps
    assert health.loss_rows == 0

    late = memory()
    late.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('bot', 'enabled', '2026-01-05T00:00:00Z', NULL, 0)"
    )
    late.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('miniapp', 'enabled', '2026-01-05T00:00:00Z', NULL, 0)"
    )
    assert "sources" in inspect_store(late, scope()).gaps

    same_day = memory()
    same_day.execute(
        "UPDATE analytics_observation SET purged_before = '2026-01-01T10:00:00Z' WHERE id = 1"
    )
    assert "truncated" in inspect_store(same_day, scope()).gaps


def test_same_second_restart_does_not_compare_open_end_with_string():
    restart = (
        ("2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        ("2026-01-01T00:00:00Z", None),
    )
    assert _covers(list(restart), "2026-01-01T00:00:00Z", "2026-01-10T00:00:00Z")

    conn = memory()
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('bot', 'enabled', '2025-12-01T00:00:00Z', NULL, 0)"
    )
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('miniapp', 'enabled', '2025-12-01T00:00:00Z', '2026-01-01T00:00:00Z', 0)"
    )
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('miniapp', 'enabled', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', 0)"
    )
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('miniapp', 'enabled', '2026-01-01T00:00:00Z', NULL, 0)"
    )
    health = inspect_store(conn, scope())
    assert "sources" not in health.gaps
    assert health.bounds == ()
