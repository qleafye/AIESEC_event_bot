"""Регистрация: намерение, шаг, отмена, успех после записи, повтор очереди."""
import asyncio
import sys
import types

from config import config
from database import db
from services.registration import reg_finalize as rf
from tests._dbtpl import fast_init_db

UID = 910066004


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "reg_flow.db")
    fast_init_db()


def _install_emit(monkeypatch):
    calls = []

    async def emit(actor, goal, outcome, **kwargs):
        calls.append({"actor": actor, "goal": goal, "outcome": outcome, **kwargs})
        return kwargs.get("flow_id") or f"flow-{len(calls)}"

    module = types.ModuleType("services.product_flows")
    module.emit = emit
    monkeypatch.setitem(sys.modules, "services.product_flows", module)
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    return calls


def test_disabled_does_not_call_emit(monkeypatch):
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "0")

    async def explode(*args, **kwargs):
        raise AssertionError("emit called while disabled")

    module = types.ModuleType("services.product_flows")
    module.emit = explode
    monkeypatch.setitem(sys.modules, "services.product_flows", module)
    from handlers.registration import reg_flow_emit

    assert asyncio.run(reg_flow_emit(UID, "started")) is None


def test_trusted_season_is_stored_without_scope_read(tmp_path, monkeypatch):
    """Сезон доверенного вызова пишется в событие. Поколение владельца от сезона не зависит."""
    import sqlite3

    from database.db import ensure_analytics_schema_sync
    from handlers.registration import reg_flow_emit
    from services import product_analytics as pa
    from services import product_chat
    from services.product_flows import reset_for_tests as reset_flows

    path = tmp_path / "reg-season.sqlite"
    ensure_analytics_schema_sync(str(path))
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    pa.reset_for_tests()
    reset_flows()
    pa.configure(
        enabled=True,
        hmac_key=b"synthetic-reg-season-key",
        db_path=str(path),
        queue_max=16,
        source="bot",
    )

    async def scope_read(*args, **kwargs):
        raise AssertionError("scope read")

    monkeypatch.setattr(product_chat, "_scope", scope_read)
    try:
        first = asyncio.run(reg_flow_emit(
            UID, "started", step="start", city="msk", season="YL26",
        ))
        second = asyncio.run(reg_flow_emit(
            UID, "stepped", step="save", city="msk", season="YL27",
        ))
        assert first and first == second
        assert pa.flush(2.0) is True
        conn = sqlite3.connect(path)
        try:
            rows = conn.execute(
                "SELECT season, flow_id FROM interaction_events ORDER BY outcome"
            ).fetchall()
        finally:
            conn.close()
    finally:
        pa.reset_for_tests()
    assert [row[0] for row in rows] == ["YL26", "YL27"]
    assert {row[1] for row in rows} == {first}


def test_new_save_emits_once_edit_and_denial_do_not(tmp_path, monkeypatch):
    _ready(tmp_path)
    calls = _install_emit(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_IDS", [])

    async def go():
        await db.set_setting("registration_mode", "full")
        await db.set_setting("full_approval", "manual")
        draft = {
            "telegram_id": UID, "kind": "new",
            "answers": {"full_name": "Пётр Петров", "phone": "+79990001122"},
            "meta": {"analytics_flow_id": "flow-keep", "analytics_channel": "miniapp"},
        }
        saved = await rf.finalize_data(UID, "@petr", draft)
        user = await db.get_user(UID)
        edit = await rf.finalize_data(UID, "@petr", {
            "telegram_id": UID, "kind": "edit",
            "answers": {"phone": "+79990001123"},
            "meta": {"analytics_flow_id": "flow-keep"},
        })
        return saved, edit, user

    saved, edit, user = asyncio.run(go())
    assert saved["mode"] == "new" and saved["status"] == "pending"
    assert edit["mode"] == "edit"
    assert user["full_name"] == "Пётр Петров"
    successes = [row for row in calls if row["outcome"] == "succeeded"]
    assert len(successes) == 1
    assert successes[0]["goal"] == "registration"
    assert successes[0]["operation"] is None
    assert successes[0]["flow_id"] == "flow-keep"
    assert successes[0]["channel"] == "miniapp"
    assert "phone" not in successes[0]
    assert all(row["outcome"] != "succeeded" or row is successes[0] for row in calls)
    blob = str(calls)
    assert "+79990001122" not in blob
    assert "Пётр" not in blob


def test_resubmit_denial_is_not_success(tmp_path, monkeypatch):
    _ready(tmp_path)
    calls = _install_emit(monkeypatch)

    async def deny(row):
        return "deny"

    monkeypatch.setattr(rf, "_take_resubmit_grant", deny)

    async def go():
        await db.add_user({
            "telegram_id": UID, "full_name": "Иван Иванов", "username": "@ivan",
            "phone": "+70000000000",
            "registration_date": "2026-08-01 10:00:00", "season": "YL26",
        })
        await db.set_user_status(UID, "rejected")
        await db.set_setting("event_season", "YL26")
        return await rf.finalize_data(UID, "@ivan", {
            "telegram_id": UID, "kind": "edit", "answers": {"phone": "+71111111111"},
        })

    result = asyncio.run(go())
    assert result.get("resubmit_denied") or result["mode"] == "edit"
    assert [row for row in calls if row["outcome"] == "succeeded"] == []


def test_outbox_replay_does_not_emit(monkeypatch):
    calls = _install_emit(monkeypatch)
    from services.infra import miniapp_outbox as box

    async def post(*args, **kwargs):
        return None

    async def go():
        monkeypatch.setattr(box, "post_finalize", post)
        monkeypatch.setattr(box, "derive_edit_facts", lambda *a, **k: None)
        payload = {
            "telegram_id": UID,
            "analytics": {"flow_id": "flow-keep", "role": "participant", "channel": "miniapp"},
        }
        await box._handle_row(None, "reg_finalized", payload)
        await box._handle_row(None, "reg_finalized", payload)

    asyncio.run(go())
    assert calls == []


def test_cancel_emits_cancelled_without_answers(monkeypatch):
    calls = _install_emit(monkeypatch)
    from handlers.reg import reg_flow

    class Msg:
        async def edit_reply_markup(self, **kwargs):
            return None

    class Cb:
        data = "reg_cancel_yes"
        from_user = types.SimpleNamespace(id=UID)
        message = Msg()

        async def answer(self, *args, **kwargs):
            return None

    class State:
        async def get_data(self):
            return {"_draft_kind": "new"}

        async def clear(self):
            return None

    async def no_draft(*args, **kwargs):
        return None

    async def menu(*args, **kwargs):
        return None

    async def say(*args, **kwargs):
        return None

    async def keeps(*args, **kwargs):
        return False

    monkeypatch.setattr(reg_flow, "_cancel_keeps_application", keeps)
    monkeypatch.setattr(reg_flow, "delete_reg_draft", no_draft)
    monkeypatch.setattr(reg_flow, "get_main_menu_kb", menu)
    monkeypatch.setattr(reg_flow.reg_i18n, "say", say)
    asyncio.run(reg_flow.cancel_registration_confirm(Cb(), State()))
    assert calls and calls[0]["outcome"] == "cancelled"
    assert calls[0]["goal"] == "registration"
    assert calls[0]["operation"] is None
    assert calls[0]["button"] == "reg_cancel_yes"


def test_vk_success_uses_emit_once_and_keeps_step(monkeypatch):
    calls = _install_emit(monkeypatch)
    tracked = []
    from handlers.vk import vk_registration as vk

    async def remember(*args, **kwargs):
        return None

    async def get_user(vk_id):
        return {"vk_id": vk_id}

    async def update(vk_id, answers):
        return None

    async def track(*args, **kwargs):
        tracked.append(kwargs)

    monkeypatch.setattr(vk, "_remember", remember)
    monkeypatch.setattr(vk, "get_vk_user", get_user)
    monkeypatch.setattr(vk, "update_vk_user", update)
    monkeypatch.setattr(vk, "_track_vk", track)
    asyncio.run(vk._save(77, {"event_city": "spb"}, outcome="succeeded", step="submit"))
    assert len(calls) == 1
    assert calls[0]["outcome"] == "succeeded"
    assert calls[0]["channel"] == "vk"
    assert calls[0]["entry_type"] == "accepted_step"
    assert calls[0]["operation"] is None
    assert calls[0].get("season") is None
    assert "season" not in calls[0]
    assert tracked == []

    async def existing(vk_id):
        return {"registration_date": "2026-01-01", "status": "pending"}

    monkeypatch.setattr(vk, "get_vk_user", existing)
    asyncio.run(vk._save(77, {}, outcome="succeeded", step="submit"))
    assert len(calls) == 1
    assert tracked and tracked[0]["outcome"] == "already_processed"
    assert tracked[0]["entry_type"] == "accepted_step"


def test_patch_submit_joins_telegram_restart_without_answers(tmp_path, monkeypatch):
    """Живой PATCH/submit и чат делят flow_id владельца. Повтор очереди не пишет второй успех."""
    import json
    import sqlite3

    import httpx

    from miniapp import telegram_api
    from services import product_analytics as pa
    from services.product_flows import reset_for_tests as reset_flows
    from tests.product_analytics_fixtures import TEST_HMAC_KEY
    from tests.test_miniapp_routes import UNREGISTERED_ID, _cfg, _client, _hdr, _standard_seed, _use_tmp_db

    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    monkeypatch.setenv("PRODUCT_ANALYTICS_HMAC_KEY", TEST_HMAC_KEY.decode())
    monkeypatch.setenv("PRODUCT_UI_VERSION", "build-66")
    monkeypatch.setenv("PRODUCT_ANALYTICS_EVENT", "youlead")
    pa.reset_for_tests()
    reset_flows()
    db_path = _use_tmp_db(tmp_path, "pa66-04-join.db")
    _standard_seed()
    secret = "Квинтова Мария"

    class Api:
        def handler(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    fake = Api()
    monkeypatch.setattr(
        telegram_api, "_make_client",
        lambda cfg, timeout: httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)),
    )
    client = _client(_cfg(db_path))
    client.__enter__()
    try:
        first = client.patch(
            "/app/api/reg/draft",
            json={"version": 0, "answers": {"full_name": secret}},
            headers=_hdr(UNREGISTERED_ID),
        )
        assert first.status_code == 200, first.text
        pa.flush(2)
        started = _journal(db_path)
        assert [row for row in started if row["outcome"] == "started"]
        assert sum(1 for row in started if row["entry_type"] == "accepted_step") == 1
        assert started[0]["step"] == "start"
        assert started[0]["channel"] == "miniapp"
        flow_a = started[0]["flow_id"]

        from handlers.registration import reg_flow_emit
        joined = asyncio.run(reg_flow_emit(
            UNREGISTERED_ID, "stepped", channel="telegram",
            step="save", screen="registration", entry_type="accepted_step",
        ))
        assert joined == flow_a

        second = client.patch(
            "/app/api/reg/draft",
            json={"version": first.json()["version"], "answers": {"age": "21"}},
            headers=_hdr(UNREGISTERED_ID),
        )
        assert second.status_code == 200, second.text
        pa.flush(2)
        mid = _journal(db_path)
        saves = [row for row in mid if row["outcome"] == "stepped" and row["channel"] == "miniapp"]
        assert len(saves) == 1
        assert saves[0]["flow_id"] == flow_a
        assert saves[0]["step"] == "save"
        assert sum(1 for row in mid if row["outcome"] == "started") == 1

        restarted = asyncio.run(reg_flow_emit(
            UNREGISTERED_ID, "started", channel="telegram", restart=True,
            step="start", screen="registration", entry_type="command",
        ))
        assert restarted and restarted != flow_a

        submitted = client.post("/app/api/reg/draft/submit", headers=_hdr(UNREGISTERED_ID))
        assert submitted.status_code == 200, submitted.text
        pa.flush(2)
        done = _journal(db_path)
        successes = [row for row in done if row["outcome"] == "succeeded"]
        assert len(successes) == 1
        assert successes[0]["flow_id"] == restarted
        assert successes[0]["channel"] == "miniapp"
        assert successes[0]["entry_type"] == "server_result"
        mini_steps = [
            row for row in done
            if row["channel"] == "miniapp" and row["entry_type"] == "accepted_step"
        ]
        assert len(mini_steps) == 3
        assert {row["step"] for row in mini_steps} <= {"start", "save", "submit"}

        conn = sqlite3.connect(db_path)
        try:
            blob = " ".join(
                str(cell) for row in conn.execute(
                    "SELECT entry_type, outcome, step, screen, button, goal, flow_id, channel FROM interaction_events"
                ) for cell in row
            )
            outbox = [
                row[0] for row in conn.execute(
                    "SELECT payload FROM miniapp_outbox WHERE kind = 'reg_finalized'"
                )
            ]
            events = list(conn.execute(
                "SELECT event, event_city, season, source_tag FROM reg_events WHERE telegram_id = ?",
                (UNREGISTERED_ID,),
            ))
        finally:
            conn.close()
        assert secret not in blob
        assert len(outbox) == 1
        payload = json.loads(outbox[0])
        assert payload["analytics"] == {
            "flow_id": restarted, "role": "participant", "channel": "miniapp",
        }
        assert secret not in outbox[0]
        assert any(row[0] == "form_completed" for row in events)
        assert secret not in str(events)

        from services.infra import miniapp_outbox as box

        async def post(*args, **kwargs):
            return None

        monkeypatch.setattr(box, "post_finalize", post)
        asyncio.run(box._handle_row(None, "reg_finalized", payload))
        asyncio.run(box._handle_row(None, "reg_finalized", payload))
        pa.flush(2)
        assert len([row for row in _journal(db_path) if row["outcome"] == "succeeded"]) == 1
    finally:
        client.__exit__(None, None, None)
        pa.reset_for_tests()


def _journal(path: str) -> list[dict]:
    import sqlite3

    from services import product_analytics as pa

    pa.flush(2)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(
            "SELECT channel, entry_type, outcome, step, flow_id, goal FROM interaction_events "
            "ORDER BY recorded_at, event_id"
        )]
    finally:
        conn.close()
