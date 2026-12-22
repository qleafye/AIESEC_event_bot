"""Поведение клиента: видимый экран, пауза, фон, отказ и нажатие."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from services import product_analytics as pa
from tests.product_analytics_fixtures import TEST_HMAC_KEY
from tests.test_miniapp_routes import DELEGATE_ID, _cfg, _client, _hdr, _standard_seed, _use_tmp_db

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "miniapp" / "static" / "js" / "interaction.js"


def _run_js() -> dict:
    script = """
import { planVisit, planPress } from %r;

const base = {
  visibility: "visible", preview: false, rendered: true, error: false,
  background: false, hash: "#/program", currentHash: "#/program",
  now: 1_000_000, lastActivity: 0, openedVisit: false, uiVersion: "build-66",
  openEventId: "evtopen00000001x", screenEventId: "evtscrn00000001x",
};
const cases = {
  first: planVisit(base),
  repeat: planVisit({ ...base, openedVisit: true, lastActivity: base.now - 1000,
    screenEventId: "evtscrn00000002x" }),
  idle: planVisit({ ...base, openedVisit: true, lastActivity: base.now - 30 * 60 * 1000,
    openEventId: "evtopen00000002x", screenEventId: "evtscrn00000003x" }),
  hidden: planVisit({ ...base, visibility: "hidden" }),
  stale: planVisit({ ...base, currentHash: "#/tasks" }),
  preview: planVisit({ ...base, preview: true }),
  error: planVisit({ ...base, error: true }),
  background: planVisit({ ...base, background: true }),
  invalid: planVisit({ ...base, hash: "#/nope", currentHash: "#/nope" }),
  organizerAfterHub: planVisit({
    ...base, hash: "#/settings", currentHash: "#/settings",
    openedRoles: { participant: true, organizer: false },
    openEventId: "evtopen00000003x", screenEventId: "evtscrn00000004x",
  }),
  sameRoleAgain: planVisit({
    ...base, openedRoles: { participant: true, organizer: true },
    screenEventId: "evtscrn00000005x",
  }),
  press: planPress({ ...base, hash: "#/hub", eventId: "evtbtn000000001x", button: "nav_hub" }),
  hiddenPress: planPress({ ...base, visibility: "hidden", eventId: "evtbtn000000002x" }),
};
const keys = Object.keys(cases.open || {});
console.log(JSON.stringify(cases));
""" % JS.as_uri()
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=str(ROOT), check=False, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_js_distinguishes_open_press_repeat_and_noise():
    cases = _run_js()
    assert cases["first"]["open"]["kind"] == "app_open"
    assert cases["first"]["screen"]["kind"] == "screen"
    assert cases["first"]["open"]["screen"] == "program"
    assert "url" not in cases["first"]["open"]
    assert cases["repeat"]["open"] is None
    assert cases["repeat"]["screen"]["kind"] == "screen"
    assert cases["idle"]["sessionBreak"] is True
    assert cases["idle"]["open"]["kind"] == "app_open"
    for name in ("hidden", "stale", "preview", "error", "background", "invalid"):
        assert cases[name]["skip"] is True
        assert cases[name]["open"] is None
    assert cases["organizerAfterHub"]["open"]["kind"] == "app_open"
    assert cases["organizerAfterHub"]["open"]["screen"] == "settings"
    assert cases["sameRoleAgain"]["open"] is None
    assert cases["press"]["kind"] == "button"
    assert cases["press"]["button"] == "nav_hub"
    assert cases["press"]["screen"] == "hub"
    assert cases["hiddenPress"] is None


def test_js_payload_is_accepted_by_asgi(tmp_path, monkeypatch):
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    monkeypatch.setenv("PRODUCT_ANALYTICS_HMAC_KEY", TEST_HMAC_KEY.decode())
    monkeypatch.setenv("PRODUCT_UI_VERSION", "build-66")
    monkeypatch.setenv("PRODUCT_ANALYTICS_EVENT", "default")
    db_path = _use_tmp_db(tmp_path, "pa66-03-ui.db")
    _standard_seed()
    client = _client(_cfg(db_path))
    client.__enter__()
    try:
        payload = _run_js()["press"]
        resp = client.post("/app/api/interaction", json=payload, headers=_hdr(DELEGATE_ID))
        assert resp.status_code == 204, resp.text
        pa.flush(2)
        import sqlite3
        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT entry_type, button FROM interaction_events"
        ).fetchone()
        conn.close()
        assert row == ("button", "nav_hub")
        assert pa.is_meaningful_action({"entry_type": "button", "outcome": "stepped"})
    finally:
        client.__exit__(None, None, None)
        pa.reset_for_tests()
