"""Хаб менеджера: отдельный экран organizer, делегатский hub не ослаблен."""
from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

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

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "miniapp" / "static" / "js" / "interaction.js"
HUB = ROOT / "miniapp" / "static" / "js" / "screens" / "hub.js"


def _rows(path: str) -> list[sqlite3.Row]:
    pa.flush(2)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return list(conn.execute(
            "SELECT entry_type, outcome, role_code, screen FROM interaction_events "
            "ORDER BY recorded_at, rowid"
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
    db_path = _use_tmp_db(tmp_path, "pa66-manager-hub.db")
    _standard_seed()
    cfg = _cfg(db_path)
    client = _client(cfg)
    client.__enter__()
    yield client, db_path, cfg
    client.__exit__(None, None, None)
    pa.reset_for_tests()


def _post(client, user_id, body):
    return client.post("/app/api/interaction", json=body, headers=_hdr(user_id))


def _event(kind, screen, event_id):
    return {
        "kind": kind, "screen": screen, "event_id": event_id, "ui_version": "build-66",
    }


def test_cookie_manager_hub_is_outside_telegram_and_delegate_hub_stays_closed(app):
    client, db_path, cfg = app
    client.cookies.set("yl_dash", _dashboard_cookie(cfg, ADMIN_ID))
    denied = client.post("/app/api/interaction", json=_event("app_open", "hub", "evt-hubc-0001"), headers={
        "X-Requested-With": "fetch",
    })
    assert denied.status_code == 403
    assert denied.json()["reason"] == "delegate_gate"
    opened = client.post(
        "/app/api/interaction",
        json=_event("app_open", "manager_hub", "evt-mgc-00001"),
        headers={"X-Requested-With": "fetch"},
    )
    assert opened.status_code == 204, opened.text
    row = _rows(db_path)[-1]
    assert row["entry_type"] == "cookie"
    assert row["role_code"] == "organizer"
    assert row["screen"] == "manager_hub"
    assert row["outcome"] == "opened"
    assert not pa.is_confirmed_open({
        "channel": "miniapp", "entry_type": row["entry_type"], "outcome": row["outcome"],
    })
    assert [item["screen"] for item in _rows(db_path)] == ["manager_hub"]


def test_telegram_staff_open_is_organizer_and_delegate_cannot_spoof(app):
    client, db_path, _cfg_obj = app
    spoof = _post(client, DELEGATE_ID, _event("app_open", "manager_hub", "evt-spoof-0001"))
    assert spoof.status_code == 403
    assert spoof.json()["reason"] == "staff_only"
    kept = _post(client, DELEGATE_ID, _event("app_open", "hub", "evt-del-000001"))
    shown = _post(client, DELEGATE_ID, _event("screen", "hub", "evt-del-000002"))
    assert kept.status_code == 204 and shown.status_code == 204
    opened = _post(client, ADMIN_ID, _event("app_open", "manager_hub", "evt-mgt-000001"))
    painted = _post(client, ADMIN_ID, _event("screen", "manager_hub", "evt-mgt-000002"))
    assert opened.status_code == 204, opened.text
    assert painted.status_code == 204, painted.text
    rows = _rows(db_path)
    assert sorted(
        (row["role_code"], row["screen"], row["entry_type"], row["outcome"]) for row in rows
    ) == [
        ("organizer", "manager_hub", "app_open", "opened"),
        ("organizer", "manager_hub", "render", "rendered"),
        ("participant", "hub", "app_open", "opened"),
        ("participant", "hub", "render", "rendered"),
    ]
    opens = [row for row in rows if pa.is_confirmed_open({
        "channel": "miniapp", "entry_type": row["entry_type"], "outcome": row["outcome"],
    })]
    assert [(row["role_code"], row["screen"]) for row in opens] == [
        ("participant", "hub"),
        ("organizer", "manager_hub"),
    ]


def test_js_publishes_current_hub_role_once_and_skips_preview():
    script = r"""
import { createVisit, planVisit, roleOf } from %r;

const visit = createVisit({ prefix: "evtrole0001", uiVersion: "build-66" });
const common = {
  visibility: "visible", preview: false, rendered: true, error: false,
  background: false, hash: "#/hub", currentHash: "#/hub", uiVersion: "build-66",
};
const delegate = visit.render({ ...common, now: 1000, screen: "hub" });
const manager = visit.render({ ...common, now: 2000, screen: "manager_hub" });
const again = visit.render({ ...common, now: 3000, screen: "manager_hub" });
const back = visit.render({ ...common, now: 4000, screen: "hub" });
const preview = planVisit({
  ...common, now: 5000, screen: "manager_hub", preview: true,
  openEventId: "evtopenpreview01", screenEventId: "evtscrnpreview01",
});
console.log(JSON.stringify({
  role: roleOf("manager_hub"),
  delegateRole: roleOf("hub"),
  delegate: delegate.post.map((row) => [row.kind, row.screen]),
  manager: manager.post.map((row) => [row.kind, row.screen]),
  again: again.post.map((row) => [row.kind, row.screen]),
  back: back.post.map((row) => [row.kind, row.screen]),
  preview: preview.skip,
}));
""" % JS.as_uri()
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=str(ROOT), check=False, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
    body = json.loads(proc.stdout)
    assert body["role"] == "organizer"
    assert body["delegateRole"] == "participant"
    assert body["delegate"] == [["app_open", "hub"], ["screen", "hub"]]
    assert body["manager"] == [["app_open", "manager_hub"], ["screen", "manager_hub"]]
    assert body["again"] == [["screen", "manager_hub"]]
    assert body["back"] == [["screen", "hub"]]
    assert body["preview"] is True
    source = HUB.read_text(encoding="utf-8")
    assert 'root.dataset.hubRole = role' in source
    assert 'markHubRole(root, "manager")' in source
    assert 'markHubRole(root, "delegate")' in source
    assert "publishCurrentVisit" in source
