"""ASGI: открытие Mini App принимается только с проверенным principal."""
from __future__ import annotations

import sqlite3

import pytest
from starlette.testclient import TestClient

from services import product_analytics as pa
from tests.product_analytics_fixtures import TEST_HMAC_KEY
from tests.test_miniapp_routes import (
    ADMIN_ID,
    DELEGATE_ID,
    _cfg,
    _client,
    _dashboard_cookie,
    _hdr,
    _standard_seed,
    _use_tmp_db,
)


def _rows(path: str) -> list[sqlite3.Row]:
    pa.flush(2)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return list(conn.execute(
            "SELECT entry_type, outcome, role_code, screen, button, goal, session_id, ui_version "
            "FROM interaction_events ORDER BY recorded_at, event_id"
        ))
    finally:
        conn.close()


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    monkeypatch.setenv("PRODUCT_ANALYTICS_HMAC_KEY", TEST_HMAC_KEY.decode())
    monkeypatch.setenv("PRODUCT_UI_VERSION", "build-66")
    monkeypatch.setenv("PRODUCT_ANALYTICS_EVENT", "youlead")
    from miniapp import interaction

    interaction.reset_runtime()
    db_path = _use_tmp_db(tmp_path, "pa66-03.db")
    _standard_seed()
    cfg = _cfg(db_path)
    client = _client(cfg)
    client.__enter__()
    yield client, db_path, cfg
    client.__exit__(None, None, None)
    pa.reset_for_tests()


def _post(client, user_id, body, **headers):
    base = _hdr(user_id)
    base.update(headers)
    return client.post("/app/api/interaction", json=body, headers=base)


def test_open_button_and_repeat_are_different(app):
    client, db_path, _cfg_obj = app
    opened = _post(client, DELEGATE_ID, {
        "kind": "app_open", "screen": "hub", "event_id": "evt-open-0001",
        "ui_version": "build-66",
    })
    shown = _post(client, DELEGATE_ID, {
        "kind": "screen", "screen": "hub", "event_id": "evt-show-0001",
        "ui_version": "build-66",
    })
    pressed = _post(client, DELEGATE_ID, {
        "kind": "button", "screen": "hub", "button": "nav_hub",
        "event_id": "evt-push-0001", "ui_version": "build-66",
    })
    again = _post(client, DELEGATE_ID, {
        "kind": "screen", "screen": "hub", "event_id": "evt-show-0002",
        "ui_version": "build-66",
    })
    assert (opened.status_code, shown.status_code, pressed.status_code, again.status_code) == (204, 204, 204, 204)
    rows = _rows(db_path)
    kinds = [row["entry_type"] for row in rows]
    assert kinds.count("app_open") == 1
    assert kinds.count("button") == 1
    assert kinds.count("render") == 2
    opened_row = next(row for row in rows if row["entry_type"] == "app_open")
    pressed_row = next(row for row in rows if row["entry_type"] == "button")
    assert opened_row["session_id"] == pressed_row["session_id"]
    rows = [opened_row, next(row for row in rows if row["entry_type"] == "render"), pressed_row]
    assert pa.is_confirmed_open({
        "channel": "miniapp", "entry_type": rows[0]["entry_type"], "outcome": rows[0]["outcome"],
    })
    assert pa.is_meaningful_action({
        "entry_type": rows[2]["entry_type"], "outcome": rows[2]["outcome"],
    })
    assert not pa.is_meaningful_action({
        "entry_type": rows[1]["entry_type"], "outcome": rows[1]["outcome"],
    })
    assert rows[0]["ui_version"] == "build-66"


def test_cookie_staff_is_outside_telegram_open(app):
    client, db_path, cfg = app
    client.cookies.set("yl_dash", _dashboard_cookie(cfg, ADMIN_ID))
    resp = client.post("/app/api/interaction", json={
        "kind": "app_open", "screen": "settings", "event_id": "evt-cook-0001",
        "ui_version": "build-66",
    }, headers={"X-Requested-With": "fetch"})
    assert resp.status_code == 204, resp.text
    row = _rows(db_path)[-1]
    assert row["entry_type"] == "cookie"
    assert row["role_code"] == "organizer"
    assert row["screen"] == "settings"
    assert row["goal"] is None
    assert row["button"] is None
    assert row["outcome"] == "opened"
    assert not pa.is_confirmed_open({
        "channel": "miniapp", "entry_type": row["entry_type"], "outcome": row["outcome"],
    })


def test_rejects_spoofed_goal_role_missing_csrf_preview_and_cap(app):
    client, db_path, cfg = app
    spoof = _post(client, DELEGATE_ID, {
        "kind": "button", "screen": "hub", "button": "nav_hub",
        "event_id": "evt-bad-00001", "ui_version": "build-66",
        "goal": "export", "role": "organizer", "outcome": "succeeded",
    })
    assert spoof.status_code == 400
    denied = _post(client, DELEGATE_ID, {
        "kind": "button", "screen": "settings", "button": "nav_settings",
        "event_id": "evt-cap-00001", "ui_version": "build-66",
    })
    assert denied.status_code == 403
    preview = _post(client, DELEGATE_ID, {
        "kind": "app_open", "screen": "hub", "event_id": "evt-pre-00001",
        "ui_version": "build-66",
    }, **{"x-staff-preview": "1"})
    assert preview.status_code == 403
    anon = client.post("/app/api/interaction", json={
        "kind": "app_open", "screen": "hub", "event_id": "evt-anon-0001",
    })
    assert anon.status_code == 401
    client.cookies.set("yl_dash", _dashboard_cookie(cfg, ADMIN_ID))
    missing_csrf = client.post("/app/api/interaction", json={
        "kind": "app_open", "screen": "settings", "event_id": "evt-csrf-0001",
        "ui_version": "build-66",
    })
    assert missing_csrf.status_code == 403
    assert _rows(db_path) == []


def test_size_rate_duplicate_and_fail_soft(app, monkeypatch):
    client, db_path, _cfg_obj = app
    huge = client.post(
        "/app/api/interaction",
        content=b'{"kind":"app_open","screen":"hub","event_id":"evt-huge-0001"}' + b" " * 3000,
        headers={**_hdr(DELEGATE_ID), "content-type": "application/json"},
    )
    assert huge.status_code == 413
    first = _post(client, DELEGATE_ID, {
        "kind": "app_open", "screen": "hub", "event_id": "evt-dup-00001",
        "ui_version": "build-66",
    })
    second = _post(client, DELEGATE_ID, {
        "kind": "app_open", "screen": "hub", "event_id": "evt-dup-00001",
        "ui_version": "build-66",
    })
    assert first.status_code == 204
    assert second.status_code == 409
    for index in range(29):
        status = _post(client, DELEGATE_ID, {
            "kind": "screen", "screen": "hub", "event_id": f"evt-rate-{index:04d}",
            "ui_version": "build-66",
        }).status_code
        assert status == 204
    limited = _post(client, DELEGATE_ID, {
        "kind": "screen", "screen": "hub", "event_id": "evt-rate-9999",
        "ui_version": "build-66",
    })
    assert limited.status_code == 429

    def boom(*_args, **_kwargs):
        raise RuntimeError("analytics down")

    monkeypatch.setattr(pa, "record_for_actor", boom)
    from miniapp import interaction
    interaction.reset_runtime()
    saved = _post(client, DELEGATE_ID, {
        "kind": "screen", "screen": "hub", "event_id": "evt-soft-0001",
        "ui_version": "build-66",
    })
    assert saved.status_code == 204
    program = client.get("/app/api/program", headers=_hdr(DELEGATE_ID))
    assert program.status_code != 500


def test_shell_version_is_not_mtime(app):
    client, _db, _cfg_obj = app
    html = client.get("/app").text
    assert 'data-ui-version="build-66"' in html
    assert 'data-analytics-event="youlead"' in html
    assert "data-ui-version" in html
    marker = 'data-ui-version="'
    value = html.split(marker, 1)[1].split('"', 1)[0]
    static_marker = "/app/static/v"
    static_version = html.split(static_marker, 1)[1].split("/", 1)[0]
    assert value != static_version
    assert value != "unknown"
