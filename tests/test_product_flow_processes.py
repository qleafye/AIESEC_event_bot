"""Два загрузчика product_flows делят одну базу: номер попытки не живёт в процессе."""
from __future__ import annotations

import asyncio
import importlib.util
import sqlite3
import threading
import time
from pathlib import Path

from services import product_analytics as pa
from tests.product_analytics_fixtures import TEST_HMAC_KEY, open_analytics_db

_SOURCE = Path(__file__).resolve().parents[1] / "services" / "product_flows.py"
_SEQ = 0


def _load():
    global _SEQ
    _SEQ += 1
    spec = importlib.util.spec_from_file_location(f"product_flows_proc_{_SEQ}", _SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _enable(path):
    open_analytics_db(str(path))
    pa.reset_for_tests()
    pa.configure(enabled=True, hmac_key=TEST_HMAC_KEY, db_path=str(path), write_timeout=0)


def _generation(path) -> int | None:
    conn = sqlite3.connect(path)
    try:
        row = conn.execute("SELECT generation FROM analytics_attempt_gen").fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return int(row[0])


def test_channels_share_registration_and_keep_vk_apart(tmp_path):
    path = tmp_path / "share.db"
    _enable(path)
    bot = _load()
    app = _load()
    telegram = bot.resolve_flow(
        actor=7, channel="telegram", goal="registration", operation=None, season="s1",
    )
    mini = app.resolve_flow(
        actor=7, channel="miniapp", goal="registration", operation="registration", season="s1",
    )
    vk = bot.resolve_flow(
        actor=7, channel="vk", goal="registration", operation=None, season="s1",
    )
    assert telegram and telegram == mini and vk != telegram


def test_cold_module_reads_durable_generation(tmp_path):
    path = tmp_path / "cold.db"
    _enable(path)
    first = _load()
    started = first.resolve_flow(
        actor=7, channel="telegram", goal="registration", operation=None, season="s1",
    )
    second = _load()
    again = second.resolve_flow(
        actor=7, channel="miniapp", goal="registration", operation="registration", season="s1",
    )
    assert started == again
    assert _generation(path) == 0


def test_restart_in_one_process_is_visible_to_the_other(tmp_path):
    path = tmp_path / "restart.db"
    _enable(path)
    bot = _load()
    app = _load()
    original = bot.resolve_flow(
        actor=7, channel="telegram", goal="registration", operation=None, season="s1",
    )
    restarted = app.resolve_flow(
        actor=7, channel="miniapp", goal="registration", operation="registration",
        season="s1", restart=True,
    )
    followed = bot.resolve_flow(
        actor=7, channel="telegram", goal="registration", operation=None, season="s1",
    )
    assert original != restarted == followed
    assert _generation(path) == 1


def test_registration_owner_ignores_missing_season(tmp_path):
    path = tmp_path / "season.db"
    _enable(path)
    flows = _load()
    named = flows.resolve_flow(
        actor=7, channel="telegram", goal="registration", operation=None, season="spring",
    )
    omitted = flows.resolve_flow(
        actor=7, channel="miniapp", goal="registration", operation="registration", season=None,
    )
    other_season = flows.resolve_flow(
        actor=7, channel="telegram", goal="registration", operation=None, season="autumn",
    )
    assert named and named == omitted == other_season


def test_named_operations_stay_independent(tmp_path):
    path = tmp_path / "ops.db"
    _enable(path)
    flows = _load()
    one = flows.resolve_flow(
        actor=7, channel="telegram", goal="application_decision", operation="card-1",
    )
    two = flows.resolve_flow(
        actor=7, channel="telegram", goal="application_decision", operation="card-2",
    )
    restarted = flows.resolve_flow(
        actor=7, channel="telegram", goal="application_decision", operation="card-1", restart=True,
    )
    still = flows.resolve_flow(
        actor=7, channel="telegram", goal="application_decision", operation="card-2",
    )
    assert len({one, two, restarted}) == 3
    assert still == two


def test_missing_database_file_still_resolves(tmp_path):
    pa.reset_for_tests()
    pa.configure(enabled=True, hmac_key=TEST_HMAC_KEY, db_path=None, write_timeout=0)
    flows = _load()
    flows.reset_for_tests()
    started = flows.resolve_flow(
        actor=7, channel="telegram", goal="registration", operation=None,
    )
    again = flows.resolve_flow(
        actor=7, channel="miniapp", goal="registration", operation="registration",
    )
    restarted = flows.resolve_flow(
        actor=7, channel="telegram", goal="registration", operation=None, restart=True,
    )
    assert started and started == again and restarted != started


def test_locked_database_does_not_block_or_clobber(tmp_path):
    path = tmp_path / "lock.db"
    _enable(path)
    flows = _load()
    original = flows.resolve_flow(
        actor=7, channel="telegram", goal="registration", operation=None, season="s1",
    )
    held = sqlite3.connect(path)
    held.execute("BEGIN EXCLUSIVE")
    started = time.perf_counter()
    try:
        blocked = flows.resolve_flow(
            actor=7, channel="miniapp", goal="registration", operation="registration", season="s1",
        )
        denied = flows.resolve_flow(
            actor=7, channel="telegram", goal="registration", operation=None,
            season="s1", restart=True,
        )
    finally:
        elapsed = time.perf_counter() - started
        held.rollback()
        held.close()
    assert blocked == original
    assert denied is None
    assert elapsed < 0.15
    assert _generation(path) == 0
    restarted = flows.resolve_flow(
        actor=7, channel="telegram", goal="registration", operation=None,
        season="s1", restart=True,
    )
    assert restarted and restarted != original
    assert _generation(path) == 1


def test_concurrent_restarts_commit_each_success_once(tmp_path):
    path = tmp_path / "race.db"
    _enable(path)
    flows = _load()
    flows.resolve_flow(
        actor=7, channel="telegram", goal="registration", operation=None, season="s1",
    )
    found: list[str | None] = []
    gate = threading.Barrier(6)

    def hit():
        gate.wait()
        found.append(flows.resolve_flow(
            actor=7, channel="telegram", goal="registration", operation=None,
            season="s1", restart=True,
        ))

    threads = [threading.Thread(target=hit) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    committed = [item for item in found if item]
    assert committed
    assert len(committed) == len(set(committed))
    assert _generation(path) == len(committed)


def test_locked_read_after_restart_is_not_generation_zero(tmp_path):
    path = tmp_path / "lock-restart.db"
    _enable(path)
    flows = _load()
    original = flows.resolve_flow(
        actor=7, channel="telegram", goal="registration", operation=None, season="s1",
    )
    restarted = flows.resolve_flow(
        actor=7, channel="telegram", goal="registration", operation=None,
        season=None, restart=True,
    )

    def locked(_gen_key, _path):
        raise sqlite3.OperationalError("database is locked")

    flows._read_generation = locked
    blocked = flows.resolve_flow(
        actor=7, channel="miniapp", goal="registration", operation="registration", season="s1",
    )
    assert restarted and restarted != original
    assert blocked is None
    assert _generation(path) == 1


def test_stable_operation_skips_generation_until_restart(tmp_path):
    path = tmp_path / "stable.db"
    _enable(path)
    flows = _load()
    first = flows.resolve_flow(
        actor=7, channel="telegram", goal="application_decision", operation="card-1",
    )
    again = flows.resolve_flow(
        actor=7, channel="telegram", goal="application_decision", operation="card-1",
    )
    assert first and first == again
    assert _generation(path) is None
    restarted = flows.resolve_flow(
        actor=7, channel="telegram", goal="application_decision", operation="card-1",
        restart=True,
    )
    assert restarted and restarted != first
    assert _generation(path) == 1


def test_event_id_includes_analytics_event(tmp_path, monkeypatch):
    path = tmp_path / "event-code.db"
    _enable(path)
    flows = _load()
    monkeypatch.setattr(flows.secrets, "token_hex", lambda _n: "ab" * 8)

    async def once(code: str) -> None:
        monkeypatch.setenv("PRODUCT_ANALYTICS_EVENT", code)
        await flows.emit(
            7, "registration", "stepped", city="msk", season="s1", operation=None,
        )

    asyncio.run(once("alpha"))
    asyncio.run(once("beta"))
    assert pa.flush(3)
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute("SELECT event_id, event_code FROM interaction_events").fetchall()
    finally:
        conn.close()
    assert len(rows) == 2
    assert len({row[0] for row in rows}) == 2
    assert {row[1] for row in rows} == {"alpha", "beta"}


def test_rapid_registration_keeps_every_flow_against_writer(tmp_path):
    """Живой писатель и WAL. Между вызовами базу не сбрасываем вручную."""
    path = tmp_path / "rapid.db"
    pa.shutdown_producer()
    pa.reset_for_tests()
    pa.ensure_storage(str(path))
    pa.configure(enabled=True, hmac_key=TEST_HMAC_KEY, db_path=str(path))
    flows = _load()

    async def run() -> int:
        bad = 0
        for actor in range(25):
            started = await flows.emit(
                actor, "registration", "started", city="msk", season="test",
            )
            stepped = await flows.emit(
                actor, "registration", "stepped", channel="miniapp", city="msk", season="test",
            )
            restarted = await flows.emit(
                actor, "registration", "started", city="msk", season="test", restart=True,
            )
            succeeded = await flows.emit(
                actor, "registration", "succeeded", channel="miniapp", city="msk", season="test",
            )
            if not (
                started and restarted and started == stepped
                and restarted != started and restarted == succeeded
            ):
                bad += 1
        return bad

    try:
        bad = asyncio.run(run())
        assert pa.flush(3)
        conn = sqlite3.connect(path)
        try:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            count, successes = conn.execute(
                "SELECT COUNT(*), SUM(outcome = 'succeeded') FROM interaction_events",
            ).fetchone()
        finally:
            conn.close()
    finally:
        pa.shutdown_producer()
    assert mode == "wal"
    assert bad == 0
    assert count == 100
    assert successes == 25


def test_retry_yields_to_loop_and_commits_restart_once(tmp_path, monkeypatch):
    path = tmp_path / "yield.db"
    _enable(path)
    flows = _load()
    opened = flows._connect
    loop_thread = threading.get_ident()
    released = threading.Event()
    calls = []

    async def run():
        db = sqlite3.connect(path)
        db.execute("BEGIN IMMEDIATE")
        loop = asyncio.get_running_loop()

        def unlock():
            db.rollback()
            released.set()

        def observed(filename, wait_ms=0):
            calls.append((threading.get_ident(), wait_ms))
            if wait_ms:
                loop.call_soon_threadsafe(unlock)
                assert released.wait(2)
            return opened(filename, wait_ms)

        monkeypatch.setattr(flows, "_connect", observed)
        try:
            return await flows.emit(
                7, "registration", "started", city="msk", season="s", restart=True,
            )
        finally:
            db.close()

    try:
        assert asyncio.run(run())
        assert pa.flush(3)
        assert [wait for _, wait in calls] == [0, flows._WORKER_RETRY_MS]
        assert all(thread != loop_thread for thread, _ in calls)
        assert _generation(path) == 1
        assert pa._state.write_failures == 0
    finally:
        pa.shutdown_producer()


def test_unresolved_restart_is_counted_without_reusing_old_flow(tmp_path):
    path = tmp_path / "loss.db"
    _enable(path)
    flows = _load()
    held = sqlite3.connect(path)
    try:
        held.execute("BEGIN IMMEDIATE")
        result = asyncio.run(flows.emit(
            7, "registration", "started", city="msk", season="s", restart=True,
        ))
        assert result is None
        assert pa._state.write_failures == 1
    finally:
        held.close()
        pa.shutdown_producer()
    db = sqlite3.connect(path)
    try:
        assert db.execute("SELECT COUNT(*) FROM interaction_events").fetchone()[0] == 0
        assert db.execute(
            "SELECT SUM(rows_lost) FROM analytics_loss WHERE reason='write_failure'"
        ).fetchone()[0] == 1
        assert _generation(path) is None
    finally:
        db.close()


def test_retired_job_cannot_restart_a_flow_in_new_database(tmp_path):
    old, new = tmp_path / "first.db", tmp_path / "second.db"
    _enable(old)
    job = pa._state.job
    flows = _load()
    _enable(new)
    try:
        assert flows.resolve_flow(
            actor=7, channel="telegram", goal="registration", operation=None,
            season="s", restart=True, _worker_job=job,
        ) is None
        assert _generation(old) is None
        assert _generation(new) is None
    finally:
        pa.shutdown_producer()


def test_scope_lookup_cannot_move_event_into_reconfigured_job(tmp_path, monkeypatch):
    from services import product_chat

    old, new = tmp_path / "before.db", tmp_path / "after.db"
    _enable(old)
    flows = _load()
    looked_up = []

    async def lookup(*args, **kwargs):
        looked_up.append(True)
        _enable(new)
        return "msk", "s"

    monkeypatch.setattr(product_chat, "_scope", lookup)
    try:
        result = asyncio.run(flows.emit(7, "registration", "started"))
        assert looked_up == [True]
        assert result is None
        assert pa.flush(3)
        for path in (old, new):
            db = sqlite3.connect(path)
            try:
                assert db.execute("SELECT COUNT(*) FROM interaction_events").fetchone()[0] == 0
            finally:
                db.close()
    finally:
        pa.shutdown_producer()


def test_restart_connect_error_returns_none(tmp_path):
    path = tmp_path / "connect.db"
    _enable(path)
    flows = _load()
    opened = sqlite3.connect

    def boom(*_args, **_kwargs):
        raise sqlite3.OperationalError("unable to open database file")

    sqlite3.connect = boom
    try:
        restarted = flows.resolve_flow(
            actor=7, channel="telegram", goal="registration", operation=None,
            season="s1", restart=True,
        )
    finally:
        sqlite3.connect = opened
    assert restarted is None
    assert _generation(path) is None
