"""Действия Telegram: роль поверхности, два пути, повтор и отказ."""
from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace

from config import config
from services import product_analytics as pa
from services import product_chat
from tests.product_analytics_fixtures import (
    CITY,
    SEASON,
    TEST_HMAC_KEY,
    open_analytics_db,
)


def _setup(path, monkeypatch):
    open_analytics_db(str(path))
    monkeypatch.setattr(config, "DB_PATH", str(path))
    pa.reset_for_tests()
    product_chat.reset_for_tests()
    pa.configure(enabled=True, hmac_key=TEST_HMAC_KEY, db_path=str(path), write_timeout=0.2)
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
            "SELECT role_code, channel, entry_type, button, outcome, goal, step, "
            "event_code, ui_version, city, season, session_id, flow_id, actor_alias "
            "FROM interaction_events ORDER BY recorded_at, rowid"
        ))
    finally:
        conn.close()


def _dump(path) -> str:
    pa.flush(2)
    conn = sqlite3.connect(path)
    try:
        parts = []
        for table in ("interaction_events", "analytics_identity_links", "analytics_loss"):
            try:
                rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            except sqlite3.OperationalError:
                continue
            parts.append(repr(rows))
        return "\n".join(parts)
    finally:
        conn.close()


def _callback(data: str, user_id: int = 4242):
    async def answer(*args, **kwargs):
        return None

    async def edit_text(*args, **kwargs):
        return None

    async def delete():
        return None

    message = SimpleNamespace(edit_text=edit_text, delete=delete, answer=answer)
    return SimpleNamespace(data=data, from_user=SimpleNamespace(id=user_id), message=message, answer=answer)


def test_menu_and_search_are_different_flows(tmp_path, monkeypatch):
    path = tmp_path / "chat.db"
    _setup(path, monkeypatch)

    async def screen(*args, **kwargs):
        return "Разделы", None

    monkeypatch.setattr(
        "handlers.settings.admin_sections.settings_return_screen", screen,
    )
    from handlers.settings.admin_settings import show_admin_settings, settings_edit_start
    from handlers.settings.admin_settings_search import settings_search_start

    async def run():
        await show_admin_settings(_callback("admin_settings"))
        state = SimpleNamespace(
            clear=_async_done, set_state=_async_done,
        )
        await settings_search_start(_callback("settings_search"), state)
        await settings_edit_start(_callback("settings_edit:.missing"), SimpleNamespace())

    asyncio.run(run())
    rows = _rows(path)
    buttons = [row["button"] for row in rows]
    assert set(buttons) == {"settings_menu", "settings_search", "settings_direct"}
    assert len(buttons) == 3
    flows = {row["button"]: row["flow_id"] for row in rows}
    assert len(set(flows.values())) == 3
    assert all(row["role_code"] == "organizer" for row in rows)
    assert all(row["goal"] == "setting_change" for row in rows)
    assert all(row["outcome"] == "started" for row in rows)
    alias = pa.actor_alias("telegram", "4242", key=TEST_HMAC_KEY)
    assert product_chat.flow_for_alias(alias, "setting_change", "menu") == flows["settings_menu"]


def test_participant_form_keeps_participant_role(tmp_path, monkeypatch):
    path = tmp_path / "role.db"
    _setup(path, monkeypatch)
    from handlers.registration import cmd_start, settings_snapshot

    class Stop:
        async def __aenter__(self):
            raise RuntimeError("after-track")

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr("handlers.registration.settings_snapshot", lambda: Stop())
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=4242, caps={"settings", "moderate_reg"}),
    )

    async def run():
        try:
            await cmd_start(message, SimpleNamespace(), SimpleNamespace(), None)
        except RuntimeError as exc:
            assert str(exc) == "after-track"

    asyncio.run(run())
    rows = _rows(path)
    assert len(rows) == 1
    assert rows[0]["role_code"] == "participant"
    assert rows[0]["entry_type"] == "command"
    assert rows[0]["button"] == "start"
    assert rows[0]["goal"] is None
    assert rows[0]["outcome"] == "stepped"
    assert rows[0]["step"] == "start"
    assert product_chat.role_for_surface("participant_registration") == "participant"
    assert settings_snapshot is not None


def test_repeat_is_not_a_second_success(tmp_path, monkeypatch):
    path = tmp_path / "repeat.db"
    _setup(path, monkeypatch)

    async def out_of_scope(*args, **kwargs):
        return False

    async def claim(tid):
        return False

    async def show(*args, **kwargs):
        return None

    import handlers.applications.admin_moderation as moderation

    monkeypatch.setattr(moderation, "_card_out_of_scope", out_of_scope)
    monkeypatch.setattr(moderation, "claim_approve", claim)
    monkeypatch.setattr(moderation, "_show_current_card", show)
    appr_approve = moderation.appr_approve

    async def run():
        callback = _callback("appr_approve:55")
        callback.id = "real-repeated-delivery"
        state = SimpleNamespace()
        await appr_approve(callback, state)
        await appr_approve(callback, state)
        await product_chat.track(
            surface="organizer_application", channel="telegram", raw_id=4242,
            goal="application_decision", entry_type="button", outcome="stepped",
            button="approve", step="decision", delivery_key="press-a",
        )
        await product_chat.track(
            surface="organizer_application", channel="telegram", raw_id=4242,
            goal="application_decision", entry_type="button", outcome="stepped",
            button="approve", step="decision", delivery_key="press-b",
        )

    asyncio.run(run())
    rows = _rows(path)
    outcomes = [row["outcome"] for row in rows]
    assert outcomes.count("already_processed") == 1
    assert "succeeded" not in outcomes
    stepped = [row for row in rows if row["outcome"] == "stepped"]
    assert len(stepped) == 2
    assert len({row["flow_id"] for row in stepped}) == 2


def test_delivery_repeat_does_not_add_success(tmp_path, monkeypatch):
    path = tmp_path / "delivery.db"
    _setup(path, monkeypatch)

    async def run():
        fields = dict(
            surface="participant_payment", channel="telegram", raw_id="user-MARKER-66-02",
            goal="receipt", entry_type="button", button="receipt_file",
            step="submit", delivery_key="receipt-file-1",
        )
        await product_chat.track(**fields, outcome="succeeded")
        await product_chat.track(**fields, outcome="succeeded")

    asyncio.run(run())
    rows = _rows(path)
    assert [row["outcome"] for row in rows] == ["succeeded", "already_processed"]
    blob = _dump(path)
    assert "user-MARKER-66-02" not in blob
    assert rows[0]["session_id"] != "user-MARKER-66-02"
    assert rows[0]["session_id"] != rows[0]["actor_alias"]
    assert rows[0]["event_code"] == "default"
    assert rows[0]["ui_version"] == "unknown"
    assert rows[0]["city"] == CITY
    assert rows[0]["season"] == SEASON


def test_denied_and_cancel_stay_distinct(tmp_path, monkeypatch):
    path = tmp_path / "deny.db"
    _setup(path, monkeypatch)

    async def run():
        await product_chat.track(
            surface="organizer_application", channel="telegram", raw_id=7,
            goal="application_decision", entry_type="button", outcome="denied",
            button="approve", step="decision",
        )
        await product_chat.track(
            surface="organizer_settings_search", channel="telegram", raw_id=7,
            goal="setting_change", entry_type="button", outcome="cancelled",
            button="back", step="cancel", path="search",
        )
        await product_chat.track(
            surface="organizer_payment", channel="telegram", raw_id=7,
            goal="payment", entry_type="button", outcome="failed",
            button="payment_confirm", step="fail",
        )

    asyncio.run(run())
    assert {row["outcome"] for row in _rows(path)} == {"denied", "cancelled", "failed"}


async def _async_done(*args, **kwargs):
    return None
