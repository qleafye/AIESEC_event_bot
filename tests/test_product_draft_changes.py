"""Черновик и тумблер: журнал только после реальной правки, фон экран не открывает."""
from __future__ import annotations

import json
import sqlite3

import pytest

from miniapp import interaction
from miniapp.routers import settings as settings_router
from services import product_analytics as pa
from tests.product_analytics_fixtures import TEST_HMAC_KEY
from tests.test_miniapp_routes import (
    ADMIN_ID,
    DELEGATE_ID,
    _cfg,
    _client,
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
            "SELECT entry_type, outcome, screen, button, step, goal FROM interaction_events "
            "ORDER BY recorded_at, event_id"
        ))
    finally:
        conn.close()


def _buttons(path: str) -> list[sqlite3.Row]:
    """Принятая правка черновика — один accepted_step, не пара button + registration."""
    return [row for row in _rows(path) if row["entry_type"] == "accepted_step"]


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    monkeypatch.setenv("PRODUCT_ANALYTICS_HMAC_KEY", TEST_HMAC_KEY.decode())
    monkeypatch.setenv("PRODUCT_UI_VERSION", "build-66")
    monkeypatch.setenv("PRODUCT_ANALYTICS_EVENT", "youlead")
    interaction.reset_runtime()
    db_path = _use_tmp_db(tmp_path, "pa66-03-draft.db")
    _standard_seed()
    client = _client(_cfg(db_path))
    client.__enter__()
    yield client, db_path
    client.__exit__(None, None, None)
    pa.reset_for_tests()


def _patch(client, body):
    return client.patch("/app/api/reg/draft", json=body, headers=_hdr(DELEGATE_ID))


def test_hidden_and_preview_gets_do_not_open_a_session(app):
    client, db_path = app
    draft = client.get("/app/api/reg/draft", headers=_hdr(DELEGATE_ID))
    hub = client.get("/app/api/hub", headers={**_hdr(DELEGATE_ID), "x-staff-preview": "1"})
    preview = client.get(
        "/app/api/admin/settings/preview",
        params={"key": "miniapp_section_faq", "value": "off"},
        headers={**_hdr(ADMIN_ID), "x-staff-preview": "1"},
    )
    assert draft.status_code == 200, draft.text
    assert hub.status_code == 200, hub.text
    assert preview.status_code == 200, preview.text
    assert interaction._sessions == {}
    assert _rows(db_path) == []


def test_draft_edit_repeat_invalid_and_stale_conflict(app):
    client, db_path = app
    invalid = _patch(client, {"version": 0, "answers": {"age": "abc"}})
    assert invalid.status_code == 400
    assert _buttons(db_path) == []

    first = _patch(client, {"version": 0, "answers": {"age": "25"}})
    assert first.status_code == 200, first.text
    saved = _buttons(db_path)
    assert len(saved) == 1
    assert len(_rows(db_path)) == 1
    assert saved[0]["screen"] == "form"
    assert saved[0]["button"] == "nav_form"
    assert saved[0]["outcome"] == "stepped"
    assert saved[0]["goal"] == "registration"
    assert saved[0]["step"] in {"start", "save", "submit", "cancel", "fail", "confirm"}

    again = _patch(client, {"version": first.json()["version"], "answers": {"age": "25"}})
    assert again.status_code == 200, again.text
    assert len(_buttons(db_path)) == 1

    conn = sqlite3.connect(db_path)
    try:
        raw = conn.execute(
            "SELECT meta FROM reg_drafts WHERE telegram_id = ?", (DELEGATE_ID,)
        ).fetchone()[0]
        meta = json.loads(raw)
        meta["field_versions"]["age"] = 99
        conn.execute(
            "UPDATE reg_drafts SET meta = ? WHERE telegram_id = ?",
            (json.dumps(meta), DELEGATE_ID),
        )
        conn.commit()
    finally:
        conn.close()
    stale = _patch(client, {"version": 0, "answers": {"age": "26"}})
    assert stale.status_code == 200, stale.text
    assert stale.json()["conflicts"]
    assert len(_buttons(db_path)) == 1


def test_analytics_failure_does_not_block_draft_or_setting(app, monkeypatch):
    client, db_path = app

    def boom(*_args, **_kwargs):
        raise RuntimeError("analytics down")

    monkeypatch.setattr(pa, "record_for_actor", boom)
    saved = _patch(client, {"version": 0, "answers": {"age": "21"}})
    assert saved.status_code == 200, saved.text

    real = settings_router.get_setting
    calls = {"n": 0}

    async def broken(key):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("setting read for analytics")
        return await real(key)

    monkeypatch.setattr(settings_router, "get_setting", broken)
    toggled = client.post(
        "/app/api/admin/settings",
        json={"key": "miniapp_section_faq", "value": "off"},
        headers=_hdr(ADMIN_ID),
    )
    assert toggled.status_code in (200, 503), toggled.text
    conn = sqlite3.connect(db_path)
    try:
        stored = conn.execute(
            "SELECT value FROM bot_settings WHERE key = ?", ("miniapp_section_faq",)
        ).fetchone()
    finally:
        conn.close()
    assert stored is not None and stored[0] == "off"


def test_off_mode_does_not_read_setting_for_analytics(app, monkeypatch):
    client, db_path = app
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "0")
    calls = {"n": 0}
    real = settings_router.get_setting

    async def counting(key):
        calls["n"] += 1
        return await real(key)

    monkeypatch.setattr(settings_router, "get_setting", counting)
    toggled = client.post(
        "/app/api/admin/settings",
        json={"key": "miniapp_section_faq", "value": "off"},
        headers=_hdr(ADMIN_ID),
    )
    assert toggled.status_code in (200, 503), toggled.text
    assert calls["n"] == 0
    conn = sqlite3.connect(db_path)
    try:
        age = conn.execute(
            "SELECT answers FROM reg_drafts WHERE telegram_id = ?", (DELEGATE_ID,)
        ).fetchone()
    finally:
        conn.close()
    assert age is None
    patched = _patch(client, {"version": 0, "answers": {"age": "22"}})
    assert patched.status_code == 200, patched.text
    assert _rows(db_path) == []
