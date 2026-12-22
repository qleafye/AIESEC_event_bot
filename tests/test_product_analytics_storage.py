"""Журнал аналитики: схема, очередь, идемпотентность, срок и выключатель."""
from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from config import config
from dashboard.db import read_conn
from database.db import record_reg_event
from services import product_analytics as pa
from tests._paths import REPO_ROOT
from tests.product_analytics_fixtures import (
    CITY,
    EVENT_CODE,
    RETENTION_NOW,
    ROLE_PARTICIPANT,
    SEASON,
    TEST_HMAC_KEY,
    UI_VERSION,
    disabled_external_sends,
    open_analytics_db,
    seed_reg_events,
)

RAW_ID = "telegram-user-900001"
VK_ID = "vk-user-42"


def _attributes(event_id: str, **extra) -> dict:
    fields = {
        "role": ROLE_PARTICIPANT,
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
        "occurred_at": "2026-03-20T09:00:00Z",
        "received_at": "2026-03-20T09:00:01Z",
        "event_id": event_id,
        "session_id": "sess-storage",
        "flow_id": "flow-storage",
    }
    fields.update(extra)
    return fields


@pytest.fixture
def analytics_db(tmp_path, monkeypatch):
    path = tmp_path / "analytics.db"
    monkeypatch.setattr(config, "DB_PATH", str(path))
    open_analytics_db(str(path))
    seed_reg_events(str(path))
    pa.reset_for_tests()
    pa.configure(
        enabled=False,
        hmac_key=TEST_HMAC_KEY,
        db_path=str(path),
        queue_max=8,
        write_timeout=0.2,
    )
    yield path
    pa.shutdown_producer(timeout=1)


def _rows(path, table: str) -> list[sqlite3.Row]:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return list(conn.execute(f"SELECT * FROM {table}"))
    finally:
        conn.close()


def test_schema_is_repeatable_scoped_and_has_no_raw_identity_columns(analytics_db):
    pa.ensure_storage(str(analytics_db))
    conn = sqlite3.connect(analytics_db)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"interaction_events", "analytics_identity_links", "analytics_schema"} <= tables
        event_cols = {row[1] for row in conn.execute("PRAGMA table_info(interaction_events)")}
        link_cols = {row[1] for row in conn.execute("PRAGMA table_info(analytics_identity_links)")}
        forbidden = {"telegram_id", "vk_id", "user_id", "message", "url", "payload", "search", "text"}
        assert forbidden.isdisjoint(event_cols)
        assert forbidden.isdisjoint(link_cols)
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(interaction_events)")}
        assert {
            "idx_interaction_scope_time",
            "idx_interaction_alias_time",
            "idx_interaction_attempt",
            "idx_interaction_goal_time",
            "idx_interaction_one_success",
        } <= indexes
        version = conn.execute("SELECT version FROM analytics_schema").fetchone()[0]
        pa.ensure_storage(str(analytics_db))
        assert conn.execute("SELECT version FROM analytics_schema").fetchone()[0] == version
    finally:
        conn.close()


def test_two_writers_keep_one_schema_and_one_event(analytics_db):
    barrier = threading.Barrier(2)
    errors = []

    def write(event_id: str):
        try:
            barrier.wait(timeout=2)
            pa.ensure_storage(str(analytics_db))
            pa.persist_event(str(analytics_db), _attributes(event_id) | {
                "actor_alias": pa.actor_alias("telegram", RAW_ID, key=TEST_HMAC_KEY),
            })
        except Exception as exc:  # noqa: BLE001 — тест собирает сбой потока
            errors.append(exc)

    threads = [
        threading.Thread(target=write, args=("evt-shared-0001",)),
        threading.Thread(target=write, args=("evt-shared-0001",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert errors == []
    assert len(_rows(analytics_db, "interaction_events")) == 1


def test_confirmed_result_and_event_id_are_idempotent(analytics_db):
    pa.set_enabled(True)
    alias = pa.actor_alias("telegram", RAW_ID, key=TEST_HMAC_KEY)
    first = _attributes("evt-success-0001", outcome="succeeded", step="confirm")
    second = _attributes("evt-success-0002", outcome="succeeded", step="confirm")
    same = _attributes("evt-success-0001", outcome="succeeded", step="confirm")
    assert pa.persist_event(str(analytics_db), first | {"actor_alias": alias}) == "inserted"
    assert pa.persist_event(str(analytics_db), second | {"actor_alias": alias}) == "duplicate_success"
    assert pa.persist_event(str(analytics_db), same | {"actor_alias": alias}) == "duplicate_event"
    rows = _rows(analytics_db, "interaction_events")
    assert len(rows) == 1
    assert rows[0]["actor_alias"] == alias
    assert RAW_ID not in "".join(str(value) for value in dict(rows[0]).values())


def test_mapping_stores_hmac_aliases_without_raw_ids(analytics_db):
    pa.bind_confirmed_link(
        vk_id=VK_ID,
        telegram_id=RAW_ID,
        at=datetime(2026, 3, 1, tzinfo=timezone.utc),
    )
    links = _rows(analytics_db, "analytics_identity_links")
    assert len(links) == 1
    blob = " ".join(str(value) for value in dict(links[0]).values())
    assert RAW_ID not in blob
    assert VK_ID not in blob
    assert links[0]["subject_alias"] == pa.actor_alias("vk", VK_ID, key=TEST_HMAC_KEY)
    assert links[0]["canonical_alias"] == pa.actor_alias("telegram", RAW_ID, key=TEST_HMAC_KEY)
    unconfirmed = pa.actor_alias(
        "vk", VK_ID, key=TEST_HMAC_KEY, linked_telegram_id=RAW_ID, link_confirmed=False,
    )
    assert unconfirmed != links[0]["canonical_alias"]


def test_disabled_collection_does_not_block_or_write(analytics_db):
    sends = disabled_external_sends()
    assert sends.vk is None

    def product():
        pa.record_for_actor(_attributes("evt-off-000001"), channel="telegram", raw_id=RAW_ID)
        return "saved"

    started = time.perf_counter()
    assert product() == "saved"
    assert time.perf_counter() - started < 0.2
    assert _rows(analytics_db, "interaction_events") == []
    report = pa.completeness_for(
        str(analytics_db),
        window_start=datetime(2026, 3, 1, tzinfo=timezone.utc).date(),
        window_end=datetime(2026, 3, 20, tzinfo=timezone.utc).date(),
    )
    assert report.complete is False
    assert "disabled" in report.reasons
    assert report.window_start < report.window_end or report.window_start == report.window_end
    assert report.method_version == pa.METHOD_VERSION


def test_queue_overflow_is_nonblocking_and_counts_loss(analytics_db):
    pa.configure(
        enabled=True,
        hmac_key=TEST_HMAC_KEY,
        db_path=str(analytics_db),
        queue_max=2,
        write_timeout=0.2,
    )
    pa.hold_writes()
    started = time.perf_counter()

    def product():
        for index in range(4):
            pa.record_for_actor(
                _attributes(f"evt-over-{index:04d}"),
                channel="telegram",
                raw_id=RAW_ID,
            )
        return "saved"

    assert product() == "saved"
    assert time.perf_counter() - started < 0.3
    assert pa.loss_count() == 2
    report = pa.completeness_for(
        str(analytics_db),
        window_start=datetime(2026, 3, 1, tzinfo=timezone.utc).date(),
        window_end=datetime(2026, 3, 20, tzinfo=timezone.utc).date(),
    )
    assert "overflow" in report.reasons
    assert report.complete is False
    pa.resume_writes()
    assert pa.flush(timeout=2)
    assert len(_rows(analytics_db, "interaction_events")) == 2


def test_locked_database_does_not_block_the_product_call(analytics_db):
    pa.configure(
        enabled=True,
        hmac_key=TEST_HMAC_KEY,
        db_path=str(analytics_db),
        queue_max=8,
        write_timeout=2.0,
    )
    locker = sqlite3.connect(analytics_db, timeout=0.1)
    locker.execute("BEGIN EXCLUSIVE")
    try:
        started = time.perf_counter()

        def product():
            pa.record_for_actor(
                _attributes("evt-lock-00001"),
                channel="telegram",
                raw_id=RAW_ID,
            )
            return "saved"

        assert product() == "saved"
        assert time.perf_counter() - started < 0.3
    finally:
        locker.rollback()
        locker.close()
    assert pa.flush(timeout=3)
    assert len(_rows(analytics_db, "interaction_events")) == 1


def test_shutdown_writes_events_the_writer_left_behind(analytics_db, monkeypatch):
    monkeypatch.setattr(pa, "_start_thread", lambda: None)
    pa.set_enabled(True)
    pa.record_for_actor(
        _attributes("evt-shutdown-01"),
        channel="telegram",
        raw_id=RAW_ID,
    )
    pa.shutdown_producer(1)
    rows = _rows(analytics_db, "interaction_events")
    assert [row["event_id"] for row in rows] == ["evt-shutdown-01"]


def test_write_failure_is_contained(analytics_db, monkeypatch):
    pa.set_enabled(True)

    def explode(db_path, rows, timeout):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(pa, "_write_batch", explode)

    def product():
        pa.record_for_actor(
            _attributes("evt-fail-00001"),
            channel="telegram",
            raw_id=RAW_ID,
        )
        return "saved"

    assert product() == "saved"
    pa.flush(timeout=1)
    report = pa.completeness_for(
        str(analytics_db),
        window_start=datetime(2026, 3, 1, tzinfo=timezone.utc).date(),
        window_end=datetime(2026, 3, 20, tzinfo=timezone.utc).date(),
    )
    assert "write_failure" in report.reasons
    assert report.complete is False
    assert _rows(analytics_db, "interaction_events") == []


def test_invalid_event_does_not_escape_into_the_product(analytics_db):
    pa.set_enabled(True)

    def product():
        pa.record_for_actor(
            {"message": "нельзя", "event_id": "evt-bad-000001"},
            channel="telegram",
            raw_id=RAW_ID,
        )
        return "saved"

    assert product() == "saved"
    pa.flush(timeout=1)
    assert _rows(analytics_db, "interaction_events") == []


def test_retention_purges_events_and_links_in_batches(analytics_db):
    alias = pa.actor_alias("telegram", RAW_ID, key=TEST_HMAC_KEY)
    old = "2025-12-31T00:00:00Z"
    fresh = "2026-03-20T00:00:00Z"
    for index in range(5):
        pa.persist_event(str(analytics_db), _attributes(
            f"evt-old-{index:04d}",
            occurred_at=old,
            received_at=old,
            actor_alias=alias,
            flow_id=f"old-{index}",
        ))
    pa.persist_event(str(analytics_db), _attributes(
        "evt-fresh-0001",
        occurred_at=fresh,
        received_at=fresh,
        actor_alias=alias,
        flow_id="fresh",
    ))
    conn = sqlite3.connect(analytics_db)
    try:
        conn.execute(
            "INSERT INTO analytics_identity_links "
            "(subject_alias, canonical_alias, platform, linked_at, retain_until) "
            "VALUES (?, ?, 'vk', ?, ?)",
            ("a" * 64, "b" * 64, old, old),
        )
        conn.execute(
            "INSERT INTO analytics_identity_links "
            "(subject_alias, canonical_alias, platform, linked_at, retain_until) "
            "VALUES (?, ?, 'vk', ?, ?)",
            ("c" * 64, "d" * 64, fresh, "2026-06-01T00:00:00Z"),
        )
        conn.commit()
    finally:
        conn.close()
    now = RETENTION_NOW.astimezone(timezone.utc)
    first = pa.run_retention_batch(str(analytics_db), now=now, batch_size=2)
    assert first.events_deleted == 2
    assert len(_rows(analytics_db, "interaction_events")) == 4
    while True:
        step = pa.run_retention_batch(str(analytics_db), now=now, batch_size=2)
        if step.events_deleted == 0 and step.links_deleted == 0:
            break
    remaining = _rows(analytics_db, "interaction_events")
    assert [row["event_id"] for row in remaining] == ["evt-fresh-0001"]
    links = _rows(analytics_db, "analytics_identity_links")
    assert len(links) == 1
    assert links[0]["subject_alias"] == "c" * 64
    report = pa.completeness_for(
        str(analytics_db),
        window_start=datetime(2025, 12, 1, tzinfo=timezone.utc).date(),
        window_end=datetime(2026, 3, 20, tzinfo=timezone.utc).date(),
    )
    assert "truncated" in report.reasons
    assert report.complete is False
    assert report.purged_before is not None


def test_reg_events_keep_their_semantics_and_dashboard_stays_read_only(analytics_db):
    import asyncio

    asyncio.run(record_reg_event(4242, "start", event_city=CITY, season=SEASON, source_tag=None))
    conn = sqlite3.connect(analytics_db)
    try:
        row = conn.execute("SELECT telegram_id, event, event_city FROM reg_events").fetchone()
        assert row == (4242, "start", CITY)
        assert conn.execute("SELECT COUNT(*) FROM interaction_events").fetchone()[0] == 0
    finally:
        conn.close()
    with read_conn(str(analytics_db)) as dashboard:
        assert dashboard.execute("SELECT event FROM reg_events").fetchone()["event"] == "start"
        with pytest.raises(sqlite3.OperationalError):
            dashboard.execute("INSERT INTO reg_events (telegram_id, event, ts) VALUES (1, 'start', 'x')")
    old = analytics_db.parent / "old.db"
    seed_reg_events(str(old))
    raw = sqlite3.connect(old)
    try:
        raw.execute(
            "INSERT INTO reg_events (telegram_id, event, event_city, season, ts) "
            "VALUES (7, 'start', ?, ?, '2026-01-01 00:00:00')",
            (CITY, SEASON),
        )
        raw.commit()
    finally:
        raw.close()
    with read_conn(str(old)) as dashboard:
        assert dashboard.execute("SELECT telegram_id FROM reg_events").fetchone()["telegram_id"] == 7
    writer = sqlite3.connect(analytics_db)
    try:
        writer.execute(
            "INSERT INTO interaction_events ("
            "event_id, actor_alias, role_code, channel, entry_type, outcome, "
            "method_version, occurred_at, received_at, recorded_at"
            ") VALUES (?, ?, 'participant', 'telegram', 'button', 'stepped', ?, ?, ?, ?)",
            (
                "evt-dash-0001",
                "ab" * 32,
                pa.METHOD_VERSION,
                "2026-03-20T09:00:00Z",
                "2026-03-20T09:00:01Z",
                "2026-03-20T09:00:02Z",
            ),
        )
        writer.commit()
    finally:
        writer.close()
    with read_conn(str(analytics_db)) as dashboard:
        assert dashboard.execute(
            "SELECT event_id FROM interaction_events WHERE event_id = 'evt-dash-0001'"
        ).fetchone()["event_id"] == "evt-dash-0001"
        with pytest.raises(sqlite3.OperationalError):
            dashboard.execute(
                "INSERT INTO interaction_events ("
                "event_id, actor_alias, role_code, channel, entry_type, outcome, "
                "method_version, occurred_at, received_at, recorded_at"
                ") VALUES ('evt-dash-nope', 'cd', 'participant', 'telegram', 'button', "
                "'stepped', 'pa66.1', '2026-03-20T09:00:00Z', '2026-03-20T09:00:01Z', "
                "'2026-03-20T09:00:02Z')"
            )
    for path in REPO_ROOT.joinpath("dashboard").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "analytics_identity_links" not in text


def test_bot_init_schema_contains_the_journal():
    conn = sqlite3.connect(config.DB_PATH)
    try:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "reg_events" in names
        assert "interaction_events" in names
        cols = {row[1] for row in conn.execute("PRAGMA table_info(interaction_events)")}
        assert "telegram_id" not in cols
    finally:
        conn.close()


def test_startup_wires_are_local_and_default_off():
    main = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
    scheduler = (REPO_ROOT / "services" / "scheduler.py").read_text(encoding="utf-8")
    module = (REPO_ROOT / "services" / "product_analytics.py").read_text(encoding="utf-8")
    assert "configure_from_env" in main
    assert "shutdown_producer" in main
    assert "analytics_retention_job" in scheduler
    assert "aiohttp" not in module
    assert "httpx" not in module
    assert "gspread" not in module
    assert "aiogram" not in module
    listed = (REPO_ROOT / "tests" / "test_scheduler_job_entry_paths.py").read_text(encoding="utf-8")
    assert "analytics_retention_job" in listed


def test_enabled_window_without_gaps_is_complete(analytics_db):
    pa.set_enabled(True, at=datetime(2026, 3, 1, tzinfo=timezone.utc))
    report = pa.completeness_for(
        str(analytics_db),
        window_start=datetime(2026, 3, 10, tzinfo=timezone.utc).date(),
        window_end=datetime(2026, 3, 20, tzinfo=timezone.utc).date(),
    )
    assert report.complete is True
    assert report.reasons == ()
    assert report.loss_count == 0
