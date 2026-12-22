"""Журнал Mini App: настоящий ASGI и строки временной базы.

Схема уже в базе (её пишет бот). Сбор включён ключом процесса. Успех — прочитанные
строки, не подмена product_analytics.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import sqlite3

from starlette.testclient import TestClient

from config import config as bot_config
from database import db as bot_db
from miniapp.main import create_app
from services import product_analytics as pa
from tests._dbtpl import fast_init_db
from tests.test_miniapp_auth import make_init_data
from tests.test_miniapp_routes import _cfg, _dashboard_cookie, _use_tmp_db

DELEGATE = 910100
OTHER = 910101
DRAFT_USER = 910102
STAFF = 910200
SEASON = "YouLead27"
HMAC_KEY = b"test-hmac-key"
RAW_ID = "clientEvt1"


def _namespaced(actor: int, raw: str) -> str:
    digest = hmac.new(HMAC_KEY, f"{actor}\n{raw}".encode(), hashlib.sha256).hexdigest()
    return "e" + digest[:63]


def _hdr(user_id: int) -> dict:
    return {"X-Telegram-Init-Data": make_init_data(user_id=user_id)}


def _post(client, user_id: int, payload: dict, **extra):
    headers = _hdr(user_id)
    headers.update(extra)
    return client.post("/app/api/interaction", json=payload, headers=headers)


def _rows(path: str) -> list[dict]:
    assert pa.flush(3)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(
            "SELECT event_id, actor_alias, role_code, entry_type, screen, goal, city, season, "
            "session_id FROM interaction_events ORDER BY recorded_at, event_id"
        )]
    finally:
        conn.close()


async def _fill(path: str) -> None:
    bot_config.DB_PATH = path
    async with bot_db._connect() as conn:
        await conn.execute(
            "INSERT INTO staff (telegram_id, role, added_by, added_at, city) VALUES (?, ?, ?, ?, ?)",
            (STAFF, "reg_manager", STAFF, "2026-01-01 00:00:00", "spb"),
        )
        await conn.execute(
            "INSERT INTO staff (telegram_id, role, added_by, added_at, city) VALUES (?, ?, ?, ?, ?)",
            (910300, "game_manager", STAFF, "2026-01-01 00:00:00", "msk"),
        )
        for uid, city in ((DELEGATE, "msk"), (OTHER, "msk"), (STAFF, "msk"), (DRAFT_USER, None)):
            await conn.execute(
                "INSERT INTO users (telegram_id, full_name, status, registration_date, event_city) "
                "VALUES (?, ?, 'approved', '2026-01-01 00:00:00', ?)",
                (uid, f"User {uid}", city),
            )
        await conn.execute(
            "INSERT INTO reg_drafts (telegram_id, kind, event_city, updated_by, updated_at, created_at) "
            "VALUES (?, 'edit', 'tyumen', 'app', '2026-01-01 00:00:00', '2026-01-01 00:00:00')",
            (DRAFT_USER,),
        )
        for key, value in {
            "miniapp_enabled": "on",
            "event_season": SEASON,
            "miniapp_section_faq": "off",
        }.items():
            await conn.execute(
                "INSERT INTO bot_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        await conn.commit()


def _open(kind: str, screen: str, raw: str, button: str | None = None) -> dict:
    body = {"kind": kind, "screen": screen, "event_id": raw}
    if button is not None:
        body["button"] = button
    return body


def test_interaction_rows_gates_and_visits(tmp_path, monkeypatch):
    from miniapp import interaction

    path = _use_tmp_db(tmp_path, "miniapp_scope.db")
    asyncio.run(_fill(path))
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "on")
    monkeypatch.setenv("PRODUCT_ANALYTICS_HMAC_KEY", HMAC_KEY.decode())
    monkeypatch.setenv("PRODUCT_UI_VERSION", "scope-test")
    monkeypatch.setenv("PRODUCT_ANALYTICS_EVENT", "yl27")
    interaction.reset_runtime()
    pa.reset_for_tests()
    cfg = _cfg(path)
    with TestClient(create_app(cfg=cfg), base_url="https://testserver") as client:
        opened = _post(client, DELEGATE, _open("app_open", "hub", RAW_ID))
        assert opened.status_code == 204, opened.text
        again = _post(client, DELEGATE, _open("app_open", "hub", RAW_ID))
        assert again.status_code == 409
        reloaded = _post(client, DELEGATE, _open("app_open", "hub", "clientEvt2"))
        assert reloaded.status_code == 204
        other = _post(client, OTHER, _open("app_open", "hub", RAW_ID))
        assert other.status_code == 204, other.text

        touched = interaction._sessions[(DELEGATE, "participant", "initdata")][1]
        hub = client.get("/app/api/hub", headers=_hdr(DELEGATE))
        assert hub.status_code != 401
        assert interaction._sessions[(DELEGATE, "participant", "initdata")][1] == touched

        staff_hub = _post(client, STAFF, _open("app_open", "hub", "staffHub01"))
        assert staff_hub.status_code == 204, staff_hub.text
        staff_apps = _post(client, STAFF, _open("app_open", "applications", "staffApp01"))
        assert staff_apps.status_code == 204, staff_apps.text
        assert (
            interaction._sessions[(STAFF, "participant", "initdata")][0]
            != interaction._sessions[(STAFF, "organizer", "initdata")][0]
        )

        draft = _post(client, DRAFT_USER, _open("app_open", "hub", "draftUser1"))
        assert draft.status_code == 204, draft.text

        denied = _post(client, DELEGATE, _open("app_open", "settings", "noCapEvt01"))
        assert denied.status_code == 403
        assert denied.json()["reason"] == "no_cap"

        hidden = _post(client, DELEGATE, _open("screen", "faq", "faqOffEvt1"))
        assert hidden.status_code == 403
        assert hidden.json() == {"reason": "section_off", "section": "faq"}

        nested = _post(client, DELEGATE, {
            "kind": {"kind": "app_open"},
            "screen": "hub",
            "event_id": "nestedEvt1",
        })
        assert nested.status_code == 400

        unknown = _post(client, DELEGATE, _open("screen", "scanner", "scannerEv1"))
        assert unknown.status_code == 400

        huge = client.post(
            "/app/api/interaction",
            content=b"{" + b"x" * 3000,
            headers={**_hdr(DELEGATE), "content-type": "application/json"},
        )
        assert huge.status_code == 413
        class _Chunked:
            headers: dict = {}

            async def stream(self):
                yield b"{" + b"x" * 3000

        from fastapi import HTTPException
        try:
            asyncio.run(interaction._read_body(_Chunked()))
        except HTTPException as exc:
            assert exc.status_code == 413
        else:
            raise AssertionError("chunked body was accepted")

        client.cookies.set("yl_dash", _dashboard_cookie(cfg, 910300))
        cookie_resp = client.post(
            "/app/api/interaction",
            json=_open("app_open", "review", "cookieEvt1"),
            headers={"X-Requested-With": "fetch"},
        )
        assert cookie_resp.status_code == 204, cookie_resp.text

        rows = _rows(path)

    pa.reset_for_tests()
    by_id = {row["event_id"]: row for row in rows}
    assert _namespaced(DELEGATE, RAW_ID) in by_id
    assert _namespaced(OTHER, RAW_ID) in by_id
    assert _namespaced(DELEGATE, RAW_ID) != _namespaced(OTHER, RAW_ID)
    opens = [row for row in rows if row["entry_type"] == "app_open" and row["screen"] == "hub"
             and row["actor_alias"] == by_id[_namespaced(DELEGATE, RAW_ID)]["actor_alias"]]
    assert len(opens) == 1
    assert opens[0]["role_code"] == "participant"
    assert opens[0]["city"] == "msk"
    assert opens[0]["season"] == SEASON
    assert opens[0]["goal"] is None

    staff_alias_rows = [row for row in rows if row["event_id"] == _namespaced(STAFF, "staffHub01")]
    assert staff_alias_rows[0]["role_code"] == "participant"
    assert staff_alias_rows[0]["city"] == "msk"
    apps = by_id[_namespaced(STAFF, "staffApp01")]
    assert apps["role_code"] == "organizer"
    assert apps["city"] == "spb"
    assert apps["season"] == SEASON
    assert apps["session_id"] != staff_alias_rows[0]["session_id"]

    draft_row = by_id[_namespaced(DRAFT_USER, "draftUser1")]
    assert draft_row["city"] == "tyumen"
    cookie_rows = [row for row in rows if row["entry_type"] == "cookie"]
    assert len(cookie_rows) == 1
    assert cookie_rows[0]["role_code"] == "organizer"
    assert cookie_rows[0]["screen"] == "review"
    assert cookie_rows[0]["goal"] is None
    assert all(row["goal"] not in {"registration", "setting_change"} for row in rows
               if row["entry_type"] in {"app_open", "render", "cookie"})
    assert not any(row["event_id"] == "clientEvt2" for row in rows)


def test_lifespan_missing_analytics_tables(tmp_path, monkeypatch):
    path = str(tmp_path / "empty.db")
    sqlite3.connect(path).close()
    monkeypatch.setenv("PRODUCT_ANALYTICS_HMAC_KEY", "k")
    cfg = _cfg(path)
    for flag in ("off", "on"):
        monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", flag)
        pa.reset_for_tests()
        with TestClient(create_app(cfg=cfg), base_url="https://testserver") as client:
            assert pa._state.source == "miniapp"
            assert pa._state.enabled is (flag == "on")
            shell = client.get("/app/")
            assert shell.status_code in {200, 503}
        names = {
            row[0]
            for row in sqlite3.connect(path).execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert "interaction_events" not in names
    pa.reset_for_tests()
