"""Попытки 66-04: общий владелец, перезапуск, один успех, поздний исход."""
from __future__ import annotations

import asyncio
import sqlite3
import time
from datetime import date, datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from config import config
from miniapp import interaction
from miniapp.deps import Principal, principal
from services import product_analytics as pa
from services import product_chat
from services import product_flows
from tests.product_analytics_fixtures import CITY, SEASON, TEST_HMAC_KEY, open_analytics_db

ACTOR = 424242
OTHER = 434343


def _setup(path, monkeypatch, *, enabled=True):
    open_analytics_db(str(path))
    monkeypatch.setattr(config, "DB_PATH", str(path))
    pa.reset_for_tests()
    product_chat.reset_for_tests()
    product_flows.reset_for_tests()
    interaction.reset_runtime()
    pa.configure(
        enabled=enabled, hmac_key=TEST_HMAC_KEY, db_path=str(path), write_timeout=0.05,
    )
    monkeypatch.delenv("PRODUCT_ANALYTICS_EVENT", raising=False)
    monkeypatch.delenv("PRODUCT_UI_VERSION", raising=False)

    async def scope(channel, raw_id, actor_id=None):
        return CITY, SEASON

    monkeypatch.setattr(product_chat, "_scope_from_server", scope)


def _rows(path) -> list[sqlite3.Row]:
    pa.flush(2)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return list(conn.execute(
            "SELECT channel, entry_type, outcome, goal, flow_id, session_id, "
            "city, season, occurred_at, button, step, method_version, actor_alias "
            "FROM interaction_events ORDER BY recorded_at, rowid"
        ))
    finally:
        conn.close()


def _dump(path) -> str:
    pa.flush(2)
    conn = sqlite3.connect(path)
    try:
        chunks = []
        for table in ("interaction_events", "analytics_attempt_map", "analytics_attempt_gen"):
            try:
                chunks.extend(str(tuple(row)) for row in conn.execute(f"SELECT * FROM {table}"))
            except sqlite3.OperationalError:
                pass
        return "\n".join(chunks)
    finally:
        conn.close()


def _emit(**kwargs):
    body = dict(
        channel="telegram",
        role="participant",
        operation="registration",
        city=CITY,
        season=SEASON,
        step="start",
    )
    body.update(kwargs)
    return asyncio.run(product_flows.emit(body.pop("actor", ACTOR), body.pop("goal", "registration"), body.pop("outcome", "started"), **body))


def test_registration_is_shared_across_channels_but_not_vk(tmp_path, monkeypatch):
    path = tmp_path / "share.db"
    _setup(path, monkeypatch)
    telegram = _emit(channel="telegram", session_id="s-chat")
    mini = _emit(channel="miniapp", session_id="s-app", outcome="stepped", step="submit")
    vk = _emit(channel="vk", outcome="started", step="start")
    assert telegram and telegram == mini and vk != telegram
    blob = _dump(path)
    assert str(ACTOR) not in blob
    assert "registration" in {row["goal"] for row in _rows(path)}
    assert {row["channel"] for row in _rows(path)} == {"telegram", "miniapp", "vk"}


def test_restart_splits_generation_and_repeat_success_does_not(tmp_path, monkeypatch):
    path = tmp_path / "restart.db"
    _setup(path, monkeypatch)
    first = _emit(outcome="succeeded", step="confirm")
    again = _emit(outcome="succeeded", step="confirm")
    pa.flush(2)
    restarted = _emit(outcome="started", restart=True, step="start")
    second = _emit(outcome="succeeded", step="confirm")
    third = _emit(outcome="succeeded", step="confirm")
    assert first == again
    assert restarted == second
    assert first != second
    rows = _rows(path)
    successes = [row for row in rows if row["outcome"] == "succeeded"]
    assert len(successes) == 2
    assert len({row["flow_id"] for row in successes}) == 2
    assert third == second


def test_distinct_operations_and_actors_stay_apart(tmp_path, monkeypatch):
    path = tmp_path / "iso.db"
    _setup(path, monkeypatch)
    one = _emit(goal="application_decision", role="organizer", operation="card-1", outcome="succeeded", step="decision")
    two = _emit(goal="application_decision", role="organizer", operation="card-2", outcome="succeeded", step="decision")
    other = _emit(
        actor=OTHER, goal="application_decision", role="organizer",
        operation="card-1", outcome="succeeded", step="decision",
    )
    assert len({one, two, other}) == 3
    assert len(_rows(path)) == 3


def test_disabled_emit_does_not_touch_the_database(tmp_path, monkeypatch):
    path = tmp_path / "off.db"
    _setup(path, monkeypatch, enabled=False)
    called = {"n": 0}

    def boom(*args, **kwargs):
        called["n"] += 1
        raise AssertionError("analytics db opened while disabled")

    monkeypatch.setattr(product_flows.sqlite3, "connect", boom)
    before = path.stat().st_size
    assert _emit() is None
    assert called["n"] == 0
    assert path.stat().st_size == before


def test_database_lock_returns_without_waiting(tmp_path, monkeypatch):
    path = tmp_path / "lock.db"
    _setup(path, monkeypatch)
    held = sqlite3.connect(path)
    held.execute("BEGIN EXCLUSIVE")
    started = time.perf_counter()
    try:
        flow = _emit(outcome="started")
    finally:
        held.rollback()
        held.close()
    assert flow
    assert time.perf_counter() - started < 1.0


def test_registration_owner_matches_when_season_is_omitted(tmp_path, monkeypatch):
    path = tmp_path / "season-owner.db"
    _setup(path, monkeypatch)
    named = _emit(channel="telegram", season=SEASON, outcome="started", step="start")
    omitted = _emit(channel="miniapp", season=None, outcome="stepped", step="submit")
    assert named and named == omitted
    rows = _rows(path)
    assert [row["season"] for row in rows] == [SEASON, SEASON]
    assert [row["channel"] for row in rows] == ["telegram", "miniapp"]


def test_track_operation_matches_emit_and_explicit_flow_is_kept(tmp_path, monkeypatch):
    path = tmp_path / "track.db"
    _setup(path, monkeypatch)
    flowed = _emit(outcome="started", operation="receipt-1", goal="receipt", step="start")

    async def run():
        matched = await product_chat.track(
            surface="participant_payment", channel="telegram", raw_id=ACTOR,
            goal="receipt", entry_type="accepted_step", outcome="stepped",
            step="submit", operation="receipt-1", city=CITY, season=SEASON,
        )
        pinned = await product_chat.track(
            surface="participant_payment", channel="telegram", raw_id=ACTOR,
            goal="receipt", entry_type="server_result", outcome="succeeded",
            step="confirm", operation="other", flow_id="flowpin1",
            city=CITY, season=SEASON,
        )
        return matched, pinned

    matched, pinned = asyncio.run(run())
    assert matched == flowed
    assert pinned == "flowpin1"
    rows = _rows(path)
    assert any(row["flow_id"] == flowed and row["outcome"] == "stepped" for row in rows)
    assert any(row["flow_id"] == "flowpin1" and row["outcome"] == "succeeded" for row in rows)


def test_late_success_stays_on_the_attempt(tmp_path, monkeypatch):
    path = tmp_path / "late.db"
    _setup(path, monkeypatch)
    holder = {"t": datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(product_flows, "_now", lambda: holder["t"])
    flow = _emit(outcome="started", step="start")
    holder["t"] = datetime(2026, 1, 20, 8, 0, tzinfo=timezone.utc)
    same = _emit(outcome="succeeded", step="confirm")
    assert flow == same
    rows = _rows(path)
    attempt = {
        "person": "late",
        "goal": "registration",
        "flow_id": flow,
        "session_id": "s",
        "started_at": datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc),
        "steps": [
            {
                "at": datetime.strptime(row["occurred_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc),
                "channel": row["channel"],
                "outcome": row["outcome"],
            }
            for row in rows
        ],
    }
    report = pa.summarize_goals(
        [attempt],
        as_of=datetime(2026, 2, 1, tzinfo=timezone.utc),
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 31),
    )
    assert report.late == 1
    assert report.successes == 0
    assert rows[0]["method_version"] == pa.METHOD_VERSION
    assert rows[0]["city"] == CITY and rows[0]["season"] == SEASON


def test_mapping_expires_after_retention(tmp_path, monkeypatch):
    path = tmp_path / "retain.db"
    _setup(path, monkeypatch)
    _emit(outcome="started")
    pa.flush(2)
    conn = sqlite3.connect(path)
    conn.execute("UPDATE analytics_attempt_map SET retain_until = '2020-01-01T00:00:00Z'")
    conn.execute("UPDATE analytics_attempt_gen SET retain_until = '2020-01-01T00:00:00Z'")
    conn.commit()
    conn.close()
    pa.run_retention_batch(str(path), now=datetime(2026, 6, 1, tzinfo=timezone.utc))
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM analytics_attempt_map").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM analytics_attempt_gen").fetchone()[0] == 0
    finally:
        conn.close()


def test_cookie_and_note_change_and_program_screen(tmp_path, monkeypatch):
    path = tmp_path / "mini.db"
    _setup(path, monkeypatch)
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    person = Principal(telegram_id=ACTOR, via="initdata", caps=frozenset({"settings"}), city=CITY)
    interaction.note_change(person, "settings", "save_setting", changed=False)
    assert _rows(path) == []
    interaction.note_change(person, "settings", "save_setting", changed=True)
    changed = _rows(path)
    assert changed[-1]["entry_type"] == "accepted_step"
    assert changed[-1]["outcome"] == "stepped"
    assert changed[-1]["goal"] == "setting_save"
    cookie = Principal(telegram_id=ACTOR, via="cookie", caps=frozenset({"settings"}), city=CITY)
    interaction.note_change(cookie, "settings", "save_setting", changed=True)
    assert _rows(path)[-1]["entry_type"] == "cookie"
    assert _rows(path)[-1]["button"] is None

    interaction._session(person, "participant", time.monotonic(), touch=True)
    expected = interaction.session_id_for(ACTOR, "participant", "initdata")
    _emit(channel="miniapp", session_id=None, outcome="stepped", step="submit")
    assert _rows(path)[-1]["session_id"] == expected

    app = FastAPI()
    app.include_router(interaction.router)
    app.dependency_overrides[principal] = lambda: person
    monkeypatch.setattr(interaction, "_gate", lambda *a, **k: None)

    async def visible(_p):
        return True

    monkeypatch.setattr("miniapp.routers.program.program_section_visible", visible)
    client = TestClient(app)
    click = client.post("/app/api/interaction", json={
        "kind": "button", "screen": "program", "button": "open_program",
        "event_id": "evt-prog-0001",
    })
    assert click.status_code == 204
    interaction.note_screen(person, "program")
    shown = client.post("/app/api/interaction", json={
        "kind": "screen", "screen": "program", "event_id": "evt-prog-0002",
    })
    assert shown.status_code == 204
    visit = client.post("/app/api/interaction", json={
        "kind": "app_open", "screen": "program", "event_id": "evt-prog-0003",
    })
    assert visit.status_code == 204
    spoof = client.post("/app/api/interaction", json={
        "kind": "button", "screen": "program", "button": "open_program",
        "event_id": "evt-prog-0004", "outcome": "succeeded", "flow_id": "clientflow",
    })
    assert spoof.status_code == 400
    rows = _rows(path)
    program = [row for row in rows if row["goal"] == "program_open"]
    assert [row["outcome"] for row in program] == ["stepped", "succeeded"]
    assert [row["entry_type"] for row in program] == ["button", "accepted_step"]
    assert program[0]["flow_id"] == program[1]["flow_id"]
    assert not any(row["outcome"] == "succeeded" and row["entry_type"] == "render" for row in rows)
    assert not any(row["entry_type"] == "app_open" and row["outcome"] == "succeeded" for row in rows)
    assert "clientflow" not in _dump(path)


def _program_client(monkeypatch, person):
    app = FastAPI()
    app.include_router(interaction.router)
    app.dependency_overrides[principal] = lambda: person
    monkeypatch.setattr(interaction, "_gate", lambda *a, **k: None)

    async def visible(_p):
        return True

    monkeypatch.setattr("miniapp.routers.program.program_section_visible", visible)
    return TestClient(app)


def test_program_success_is_one_click_in_the_active_session(tmp_path, monkeypatch):
    path = tmp_path / "program-session.db"
    _setup(path, monkeypatch)
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    clock = {"t": 10_000.0}
    monkeypatch.setattr(interaction.time, "monotonic", lambda: clock["t"])
    person = Principal(telegram_id=ACTOR, via="initdata", caps=frozenset(), city=CITY)
    other = Principal(telegram_id=OTHER, via="initdata", caps=frozenset(), city=CITY)
    client = _program_client(monkeypatch, person)

    def post(kind, event_id, button=None):
        body = {"kind": kind, "screen": "program", "event_id": event_id}
        if button:
            body["button"] = button
        return client.post("/app/api/interaction", json=body)

    assert post("button", "evt-prog-1001", "open_program").status_code == 204
    interaction.note_screen(person, "program")
    assert post("screen", "evt-prog-1002").status_code == 204
    assert post("screen", "evt-prog-1003").status_code == 204
    organizer_session = interaction._session(person, "organizer", clock["t"], touch=True)
    interaction._program_pending[(ACTOR, "organizer", "initdata", organizer_session)] = (
        clock["t"] + 30, "other-role",
    )
    assert post("screen", "evt-prog-1004").status_code == 204
    client.app.dependency_overrides[principal] = lambda: other
    assert post("screen", "evt-prog-1005").status_code == 204
    client.app.dependency_overrides[principal] = lambda: person
    assert post("button", "evt-prog-1006", "nav_program").status_code == 204
    current = interaction._sessions[(ACTOR, "participant", "initdata")]
    interaction._sessions[(ACTOR, "participant", "initdata")] = ("s-other-session", current[1], current[2])
    assert post("screen", "evt-prog-1007").status_code == 204
    interaction._sessions[(ACTOR, "participant", "initdata")] = current
    pa.flush(2)
    assert post("screen", "evt-prog-1008").status_code == 204
    assert post("button", "evt-prog-1009", "open_program").status_code == 204
    clock["t"] += interaction._PROGRAM_PENDING_S
    assert post("screen", "evt-prog-1010").status_code == 204
    rows = _rows(path)
    program = [row for row in rows if row["goal"] == "program_open"]
    assert [row["outcome"] for row in program] == ["stepped", "succeeded", "stepped", "succeeded", "stepped"]
    assert [row["entry_type"] for row in program] == [
        "button", "accepted_step", "button", "accepted_step", "button",
    ]
    assert program[0]["flow_id"] == program[1]["flow_id"]
    assert program[3]["flow_id"] == program[2]["flow_id"]
    assert program[0]["flow_id"] != program[3]["flow_id"]
    assert sum(1 for row in rows if row["outcome"] == "succeeded") == 2
