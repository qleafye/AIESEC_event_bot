"""Откат продуктовой аналитики на временной SQLite. Боевых сервисов нет.

Числа выборки печатаются в stdout (pytest -s). Тест не пишет файлы вне временного каталога.
Падают только инварианты журнала.
"""
from __future__ import annotations

import asyncio
import math
import os
import platform
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from dashboard.product import open_product
from database.db import ANALYTICS_SCHEMA_VERSION, ensure_analytics_schema_sync
from handlers.registration import reg_flow_emit
from services import product_analytics as pa
from services.applications.applications import product_emit
from services.product_analytics import ContractError

SEED = 100_000
SEASON = "s2026"
CITY = "msk"
ROLE = "participant"
EVENT_CODE = "default"
ACTORS = 2000
OP_SAMPLES = 40
REPORT_SAMPLES = 5
TARGET_OP_MS = 20.0
TARGET_REPORT_S = 2.0
HMAC = b"synthetic-resilience-key"


def _p95(samples: list[float]) -> float:
    ordered = sorted(samples)
    index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return ordered[index]


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _wal(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        assert str(mode).lower() == "wal"
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.commit()
    finally:
        conn.close()


def _base_tables(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE users (telegram_id INTEGER PRIMARY KEY, full_name TEXT, status TEXT)"
        )
        conn.execute(
            "INSERT INTO users (telegram_id, full_name, status) VALUES (4242, 'synthetic', 'pending')"
        )
        conn.execute(
            "CREATE TABLE staff ("
            "telegram_id INTEGER, role TEXT, city TEXT, expires_at TEXT, "
            "extra_caps TEXT, denied_caps TEXT, scoped INTEGER)"
        )
        conn.execute("CREATE TABLE bot_settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute(
            "INSERT INTO bot_settings (key, value) VALUES ('event_season', ?)",
            (SEASON,),
        )
        conn.commit()
    finally:
        conn.close()


def _seed(path: Path, count: int) -> None:
    anchor = datetime.now(timezone.utc) - timedelta(days=20)
    rows = []
    for index in range(count):
        moment = anchor + timedelta(seconds=index % 86400, days=index % 20)
        stamp = _stamp(moment)
        actor = f"{(index % ACTORS):064x}"
        rows.append(
            (
                f"e{index:08x}",
                actor,
                ROLE,
                "telegram",
                "server_result",
                None,
                None,
                "submit",
                "registration",
                "succeeded",
                "unknown",
                pa.METHOD_VERSION,
                EVENT_CODE,
                CITY,
                SEASON,
                stamp,
                stamp,
                f"s{index % 10000:04d}",
                f"f{index:08x}",
                f"f{index:08x}",
                stamp,
            )
        )
    conn = sqlite3.connect(path)
    try:
        conn.executemany(
            "INSERT INTO interaction_events ("
            "event_id, actor_alias, role_code, channel, entry_type, screen, button, step, "
            "goal, outcome, ui_version, method_version, event_code, city, season, "
            "occurred_at, received_at, session_id, flow_id, attempt_key, recorded_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()


def _count(path: Path, table: str) -> int:
    conn = sqlite3.connect(path)
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        conn.close()


def _explain(path: Path) -> str:
    conn = sqlite3.connect(path)
    try:
        start = _stamp(datetime.now(timezone.utc) - timedelta(days=31))
        end = _stamp(datetime.now(timezone.utc) + timedelta(days=2))
        rows = conn.execute(
            "EXPLAIN QUERY PLAN "
            "SELECT rowid FROM interaction_events "
            "WHERE event_code IS ? AND city = ? AND season IS ? AND role_code = ? "
            "AND occurred_at >= ? AND occurred_at < ? "
            "ORDER BY occurred_at, rowid",
            (EVENT_CODE, CITY, SEASON, ROLE, start, end),
        ).fetchall()
    finally:
        conn.close()
    return "\n".join(str(tuple(row)) for row in rows)


def _report_once(path: Path) -> int:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        page = open_product(
            conn,
            telegram_id=7,
            admin_ids={7},
            role="participant",
            city=CITY,
            season=SEASON,
            start=None,
            end=None,
            registry_event=None,
        )
    finally:
        conn.close()
    assert page.scope_cities == (CITY,)
    assert page.scope_season == SEASON
    assert page.frame is not None
    assert page.raw is not None
    blob = repr(page.public)
    assert "4242" not in blob
    assert "full_name" not in blob
    return len(page.frame.rows)


def _time_call(loop, fn) -> float:
    started = time.perf_counter()
    loop.run_until_complete(fn())
    return (time.perf_counter() - started) * 1000.0


def _configure(path: Path, enabled: bool, queue_max: int = 4096) -> None:
    pa.reset_for_tests()
    pa.configure(
        enabled=enabled,
        hmac_key=HMAC,
        db_path=str(path),
        queue_max=queue_max,
        write_timeout=0.5,
        source="bot",
    )


@pytest.fixture
def analytics_off(monkeypatch):
    monkeypatch.delenv("PRODUCT_ANALYTICS_ENABLED", raising=False)
    yield
    pa.reset_for_tests()


def test_lock_overflow_expiry_rollback_and_compat(analytics_off, tmp_path, monkeypatch):
    path = tmp_path / "ops.sqlite"
    _wal(path)
    _base_tables(path)
    ensure_analytics_schema_sync(str(path))
    assert _count(path, "users") == 1

    _configure(path, True, queue_max=2)
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    pa.hold_writes()
    try:
        before = _count(path, "interaction_events")
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(
                reg_flow_emit(501, "succeeded", flow_id="flockhold", city=CITY, season=SEASON)
            )
        finally:
            loop.close()
        time.sleep(0.05)
        assert _count(path, "interaction_events") == before
        assert _count(path, "users") == 1
    finally:
        pa.resume_writes()
    assert pa.flush(3.0) is True
    assert _count(path, "interaction_events") == 1
    assert _count(path, "users") == 1

    pa.reset_for_tests()
    _configure(path, True, queue_max=1)
    stored = _count(path, "interaction_events")
    for index in range(30):
        pa.record_for_actor(
            {
                "role": "participant",
                "channel": "telegram",
                "entry_type": "button",
                "outcome": "stepped",
                "goal": "registration",
                "event_id": f"o{index:07x}",
                "occurred_at": _stamp(datetime.now(timezone.utc)),
                "received_at": _stamp(datetime.now(timezone.utc)),
                "method_version": pa.METHOD_VERSION,
                "city": CITY,
                "season": SEASON,
                "step": "submit",
            },
            channel="telegram",
            raw_id=str(8000 + index),
        )
    assert pa.loss_count() > 0
    assert pa.flush(2.0)
    assert _count(path, "interaction_events") + pa.loss_count() == stored + 30
    assert _count(path, "users") == 1

    # Завершили проверку переполнения. При повторном включении оба события
    # должны поместиться даже до первого пробуждения фонового писателя.
    _configure(path, True, queue_max=2)

    old = _stamp(datetime.now(timezone.utc) - timedelta(days=pa.RETENTION_DAYS + 5))
    fresh = _stamp(datetime.now(timezone.utc) - timedelta(days=1))
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO interaction_events ("
            "event_id, actor_alias, role_code, channel, entry_type, outcome, goal, "
            "method_version, event_code, city, season, occurred_at, received_at, recorded_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "eolddead", "ab" * 32, ROLE, "telegram", "button", "stepped", "registration",
                pa.METHOD_VERSION, EVENT_CODE, CITY, SEASON, old, old, old,
            ),
        )
        conn.execute(
            "INSERT INTO interaction_events ("
            "event_id, actor_alias, role_code, channel, entry_type, outcome, goal, "
            "method_version, event_code, city, season, occurred_at, received_at, recorded_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "efreshok", "cd" * 32, ROLE, "telegram", "button", "stepped", "registration",
                pa.METHOD_VERSION, EVENT_CODE, CITY, SEASON, fresh, fresh, fresh,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    removed = 0
    for _ in range(20):
        batch = pa.run_retention_batch(str(path), now=datetime.now(timezone.utc), batch_size=5000)
        removed += batch.events_deleted
        if batch.events_deleted == 0:
            break
    assert removed >= 1
    conn = sqlite3.connect(path)
    try:
        assert conn.execute(
            "SELECT 1 FROM interaction_events WHERE event_id = 'eolddead'"
        ).fetchone() is None
        assert conn.execute(
            "SELECT 1 FROM interaction_events WHERE event_id = 'efreshok'"
        ).fetchone() is not None
    finally:
        conn.close()
    assert _count(path, "users") == 1

    pa.set_enabled(False)
    monkeypatch.delenv("PRODUCT_ANALYTICS_ENABLED", raising=False)
    after_off = _count(path, "interaction_events")
    loop = asyncio.new_event_loop()
    try:
        assert loop.run_until_complete(
            reg_flow_emit(77, "succeeded", flow_id="fafteroff", city=CITY, season=SEASON)
        ) is None
        assert loop.run_until_complete(
            product_emit(9, "application_decision", "succeeded", operation="decision:1", flow_id="fdecOff1", city=CITY, season=SEASON)
        ) is None
    finally:
        loop.close()
    assert _count(path, "interaction_events") == after_off
    assert _count(path, "users") == 1
    conn = sqlite3.connect(path)
    try:
        kept_ids = {
            row[0] for row in conn.execute("SELECT event_id FROM interaction_events")
        }
    finally:
        conn.close()

    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    pa.set_enabled(True)
    loop = asyncio.new_event_loop()
    try:
        assert loop.run_until_complete(
            reg_flow_emit(78, "succeeded", flow_id="fafteron", city=CITY, season=SEASON)
        )
        assert loop.run_until_complete(
            product_emit(
                10, "application_decision", "succeeded",
                operation="decision:2", flow_id="fdecOn1", city=CITY, season=SEASON,
            )
        )
    finally:
        loop.close()
    assert pa.flush(3.0) is True
    conn = sqlite3.connect(path)
    try:
        on_ids = {
            row[0] for row in conn.execute("SELECT event_id FROM interaction_events")
        }
    finally:
        conn.close()
    assert kept_ids <= on_ids
    assert _count(path, "interaction_events") == after_off + 2
    assert pa.loss_count() == 0
    assert _count(path, "users") == 1

    with pytest.raises(ContractError):
        pa.validate_attributes({
            "role": ROLE,
            "channel": "telegram",
            "entry_type": "button",
            "outcome": "stepped",
            "goal": "registration",
            "event_id": "ebadurl1",
            "occurred_at": fresh,
            "received_at": fresh,
            "method_version": pa.METHOD_VERSION,
            "actor_alias": "aa" * 32,
            "screen": "https://secret.example/export",
        })

    newer = tmp_path / "newer.sqlite"
    _wal(newer)
    _base_tables(newer)
    ensure_analytics_schema_sync(str(newer))
    conn = sqlite3.connect(newer)
    try:
        conn.execute("UPDATE analytics_schema SET version = ? WHERE id = 1", (ANALYTICS_SCHEMA_VERSION + 5,))
        conn.execute("UPDATE users SET status = 'approved' WHERE telegram_id = 4242")
        conn.commit()
    finally:
        conn.close()
    ensure_analytics_schema_sync(str(newer))
    conn = sqlite3.connect(newer)
    try:
        version = conn.execute("SELECT version FROM analytics_schema WHERE id = 1").fetchone()[0]
        status = conn.execute("SELECT status FROM users WHERE telegram_id = 4242").fetchone()[0]
    finally:
        conn.close()
    assert version == ANALYTICS_SCHEMA_VERSION + 5
    assert status == "approved"
    pa.reset_for_tests()
    pa.configure(enabled=True, hmac_key=HMAC, db_path=str(newer), source="bot")
    assert pa._state.enabled is False

    legacy = tmp_path / "legacy.sqlite"
    _wal(legacy)
    _base_tables(legacy)
    ensure_analytics_schema_sync(str(legacy))
    assert _count(legacy, "users") == 1
    assert _count(legacy, "interaction_events") == 0

    exports = [item.name for item in tmp_path.iterdir() if item.suffix.lower() in {".csv", ".json", ".xlsx"}]
    assert exports == []


def test_measure_overhead_on_100k(analytics_off, monkeypatch, capsys):
    handle = tempfile.TemporaryDirectory(prefix="pa66-resilience-")
    path = Path(handle.name) / "events.sqlite"
    try:
        _wal(path)
        _base_tables(path)
        ensure_analytics_schema_sync(str(path))
        _seed(path, SEED)
        assert _count(path, "interaction_events") == SEED
        assert _count(path, "users") == 1
        plan = _explain(path)

        def reports() -> list[float]:
            samples = []
            for _ in range(REPORT_SAMPLES):
                started = time.perf_counter()
                seen = _report_once(path)
                samples.append(time.perf_counter() - started)
                assert seen > 0
            return samples

        _configure(path, False)
        off_report = reports()
        monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
        _configure(path, True)
        on_report = reports()
        monkeypatch.delenv("PRODUCT_ANALYTICS_ENABLED", raising=False)
        _configure(path, False)

        loop = asyncio.new_event_loop()
        try:
            def instrument_registration():
                return reg_flow_emit(
                    9001, "succeeded", flow_id="fmeasreg1", step="submit",
                    city=CITY, season=SEASON,
                )

            def instrument_decision():
                return product_emit(
                    9002, "application_decision", "succeeded",
                    operation="decision:42", flow_id="fmeasdec1", step="decision",
                    city=CITY, season=SEASON,
                )

            for _ in range(3):
                loop.run_until_complete(instrument_registration())
                loop.run_until_complete(instrument_decision())
            off_reg = [_time_call(loop, instrument_registration) for _ in range(OP_SAMPLES)]
            off_dec = [_time_call(loop, instrument_decision) for _ in range(OP_SAMPLES)]

            monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
            _configure(path, True)
            for _ in range(3):
                loop.run_until_complete(instrument_registration())
                loop.run_until_complete(instrument_decision())
            on_reg = [_time_call(loop, instrument_registration) for _ in range(OP_SAMPLES)]
            on_dec = [_time_call(loop, instrument_decision) for _ in range(OP_SAMPLES)]
            flushed = pa.flush(5.0)
        finally:
            loop.close()
            pa.shutdown_producer(2.0)

        losses = pa.loss_count()
        users_left = _count(path, "users")
        events_left = _count(path, "interaction_events")
        reg_off, reg_on = _p95(off_reg), _p95(on_reg)
        dec_off, dec_on = _p95(off_dec), _p95(on_dec)
        rep_off, rep_on = _p95(off_report), _p95(on_report)
        reg_delta = reg_on - reg_off
        dec_delta = dec_on - dec_off

        lines = [
            "product resilience instrumentation",
            f"python={sys.version.split()[0]} platform={platform.platform()} machine={platform.machine()}",
            f"sqlite={sqlite3.sqlite_version} cpu={os.cpu_count()} wal=1",
            f"seed_events={SEED} users={users_left} events_after_samples={events_left}",
            f"op_samples={OP_SAMPLES} report_samples={REPORT_SAMPLES} warmup=3 flush_ok={flushed}",
            f"instrument_registration_p95_off_ms={reg_off:.3f} on_ms={reg_on:.3f} delta_ms={reg_delta:.3f}",
            f"instrument_decision_p95_off_ms={dec_off:.3f} on_ms={dec_on:.3f} delta_ms={dec_delta:.3f}",
            f"instrument_report_p95_off_s={rep_off:.3f} on_s={rep_on:.3f} delta_s={rep_on - rep_off:.3f}",
            f"targets op_delta_ms={TARGET_OP_MS:.0f} report_s={TARGET_REPORT_S:.0f}",
            f"losses={losses}",
            "explain:",
            plan,
            "instrument_registration_off_ms=" + ",".join(f"{item:.3f}" for item in off_reg),
            "instrument_registration_on_ms=" + ",".join(f"{item:.3f}" for item in on_reg),
            "instrument_decision_off_ms=" + ",".join(f"{item:.3f}" for item in off_dec),
            "instrument_decision_on_ms=" + ",".join(f"{item:.3f}" for item in on_dec),
            "instrument_report_off_s=" + ",".join(f"{item:.4f}" for item in off_report),
            "instrument_report_on_s=" + ",".join(f"{item:.4f}" for item in on_report),
        ]
        print("\n".join(lines))
        assert users_left == 1
        assert events_left >= SEED
        assert losses == 0
        assert "USING INDEX" in plan.upper() or "idx_interaction_scope_time" in plan
    finally:
        pa.reset_for_tests()
        handle.cleanup()
