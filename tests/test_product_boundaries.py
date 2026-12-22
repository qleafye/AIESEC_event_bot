"""Границы контракта 66-01: цель, срок ссылок и отметка очистки."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from services import product_analytics as pa
from tests.product_analytics_fixtures import (
    CITY,
    EVENT_CODE,
    SEASON,
    TEST_HMAC_KEY,
    UI_VERSION,
    open_analytics_db,
)


def _event(**extra) -> dict:
    fields = {
        "role": "participant",
        "channel": "telegram",
        "entry_type": "command",
        "step": "start",
        "goal": "registration",
        "outcome": "started",
        "ui_version": UI_VERSION,
        "method_version": pa.METHOD_VERSION,
        "event_code": EVENT_CODE,
        "city": CITY,
        "season": SEASON,
        "occurred_at": "2026-01-10T06:00:00Z",
        "received_at": "2026-01-10T06:00:01Z",
        "event_id": "evt-bound-0001",
        "session_id": "sess-1",
        "flow_id": "flow-1",
        "actor_alias": pa.actor_alias("telegram", "telegram-user-900001", key=TEST_HMAC_KEY),
    }
    fields.update(extra)
    return fields


def test_navigation_may_omit_goal_and_results_may_not():
    opened = pa.validate_attributes(_event(
        entry_type="app_open",
        outcome="opened",
        goal=None,
        step="open",
        event_id="evt-bound-open1",
    ))
    clicked = pa.validate_attributes(_event(
        entry_type="button",
        outcome="stepped",
        goal=None,
        step="program_menu",
        event_id="evt-bound-menu1",
    ))
    rendered = pa.validate_attributes(_event(
        entry_type="render",
        outcome="rendered",
        goal=None,
        step="render",
        event_id="evt-bound-rend1",
    ))
    assert opened["goal"] is None
    assert clicked["goal"] is None
    assert rendered["goal"] is None
    assert pa.validate_attributes(_event(
        entry_type="button_shown",
        outcome="rendered",
        goal="program_open",
        step="render",
        event_id="evt-bound-show1",
    ))["entry_type"] == "button_shown"
    assert pa.validate_attributes(_event(
        outcome="already_processed",
        event_id="evt-bound-done1",
    ))["outcome"] == "already_processed"
    assert pa.validate_attributes(_event(
        outcome="denied",
        event_id="evt-bound-deny1",
    ))["outcome"] == "denied"
    for extra in (
        {"entry_type": "command", "outcome": "started", "goal": None},
        {"entry_type": "server_result", "outcome": "succeeded", "goal": None, "flow_id": "flow-1"},
        {"entry_type": "button", "outcome": "succeeded", "goal": None},
    ):
        with pytest.raises(pa.ContractError):
            pa.validate_attributes(_event(event_id="evt-bound-bad01", **extra))


def test_meaningful_action_skips_errors_refusals_and_external_results():
    press = _event(entry_type="button", outcome="stepped", goal="program_open")
    assert pa.is_meaningful_action(press)
    assert not pa.is_meaningful_action(_event(entry_type="button", outcome="failed"))
    assert not pa.is_meaningful_action(_event(entry_type="button", outcome="denied"))
    assert not pa.is_meaningful_action(_event(entry_type="message_delivery", outcome="succeeded", flow_id="flow-1"))
    assert not pa.is_meaningful_action(_event(entry_type="server_result", outcome="succeeded"))
    assert not pa.is_meaningful_action(_event(entry_type="button_shown", outcome="rendered", goal="program_open"))


def test_stamps_codes_and_tokens_keep_safe_product_values():
    kept = pa.validate_attributes(_event(season="YL26", city="spb", session_id="sess-storage", flow_id="flow-storage"))
    assert kept["season"] == "YL26"
    assert kept["city"] == "spb"
    assert kept["session_id"] == "sess-storage"
    for extra in (
        {"occurred_at": "2026-02-31T00:00:00Z"},
        {"received_at": "2026-01-10T24:00:00Z"},
        {"session_id": "900001"},
        {"flow_id": "42"},
        {"city": "not-a-city"},
        {"screen": "www.example.test/program"},
        {"season": "https://yl.example/s"},
    ):
        with pytest.raises(pa.ContractError):
            pa.validate_attributes(_event(event_id="evt-bound-bad02", **extra))


def test_links_expire_at_retain_until_and_purge_mark_moves_only_with_events(tmp_path):
    path = tmp_path / "bounds.db"
    open_analytics_db(str(path))
    now = datetime(2026, 4, 1, tzinfo=timezone.utc)
    cutoff = (now - timedelta(days=pa.RETENTION_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    now_stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    due = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    later = (now + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO interaction_events ("
            "event_id, actor_alias, role_code, channel, entry_type, outcome, "
            "method_version, occurred_at, received_at, recorded_at"
            ") VALUES ('evt-old-bound', ?, 'participant', 'telegram', 'button', "
            "'stepped', ?, ?, ?, ?)",
            ("ab" * 32, pa.METHOD_VERSION, "2025-12-01T00:00:00Z", "2025-12-01T00:00:00Z", now_stamp),
        )
        conn.execute(
            "INSERT INTO analytics_identity_links "
            "(subject_alias, canonical_alias, platform, linked_at, retain_until) "
            "VALUES (?, ?, 'vk', ?, ?)",
            ("a" * 64, "b" * 64, "2025-12-01T00:00:00Z", due),
        )
        conn.execute(
            "INSERT INTO analytics_identity_links "
            "(subject_alias, canonical_alias, platform, linked_at, retain_until) "
            "VALUES (?, ?, 'vk', ?, ?)",
            ("c" * 64, "d" * 64, "2025-12-01T00:00:00Z", later),
        )
        conn.commit()
    finally:
        conn.close()
    purged = pa.run_retention_batch(str(path), now=now, batch_size=10)
    assert purged.events_deleted == 1
    assert purged.links_deleted == 1
    assert purged.purged_before == cutoff
    conn = sqlite3.connect(path)
    try:
        left = conn.execute("SELECT subject_alias FROM analytics_identity_links").fetchall()
        assert [row[0] for row in left] == ["c" * 64]
        mark = conn.execute("SELECT purged_before FROM analytics_observation WHERE id = 1").fetchone()[0]
        assert mark == cutoff
        conn.execute(
            "INSERT INTO analytics_identity_links "
            "(subject_alias, canonical_alias, platform, linked_at, retain_until) "
            "VALUES (?, ?, 'vk', ?, ?)",
            ("e" * 64, "f" * 64, "2025-12-01T00:00:00Z", now_stamp),
        )
        conn.commit()
    finally:
        conn.close()
    links_only = pa.run_retention_batch(str(path), now=now, batch_size=10)
    assert links_only.events_deleted == 0
    assert links_only.links_deleted == 1
    assert links_only.purged_before is None
    conn = sqlite3.connect(path)
    try:
        mark = conn.execute("SELECT purged_before FROM analytics_observation WHERE id = 1").fetchone()[0]
        assert mark == cutoff
    finally:
        conn.close()
    later_now = now + timedelta(days=10)
    fresh_old = (later_now - timedelta(days=pa.RETENTION_DAYS + 1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO interaction_events ("
            "event_id, actor_alias, role_code, channel, entry_type, outcome, "
            "method_version, occurred_at, received_at, recorded_at"
            ") VALUES ('evt-next-bound', ?, 'participant', 'telegram', 'button', "
            "'stepped', ?, ?, ?, ?)",
            ("ab" * 32, pa.METHOD_VERSION, fresh_old, fresh_old, now_stamp),
        )
        conn.commit()
    finally:
        conn.close()
    moved = pa.run_retention_batch(str(path), now=later_now, batch_size=10)
    assert moved.events_deleted == 1
    assert moved.purged_before > cutoff
