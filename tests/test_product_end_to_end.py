"""Сквозной путь: обработчики, ASGI и сервисные операции пишут журнал, страница читает его.

Числа 66-METRICS не вставляются готовыми строками. Время и внешние отправки подменены.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import sqlite3

from config import config
from database import db
from services import product_analytics as pa
from services import product_flows
from tests.product_analytics_fixtures import TEST_HMAC_KEY
from tests.test_dashboard_render import STATS_MANAGER_ID, _seed, _use_tmp_db
from tests.test_miniapp_routes import _cfg, _client, _hdr

MOSCOW = ZoneInfo("Europe/Moscow")
SEASON = "Форум'26"
OTHER_SEASON = "YL25"
UI = "test-ui"
VIEWER = STATS_MANAGER_ID
P = {"A": 661001, "B": 661002, "C": 661003, "D": 661004, "E": 661005}
O = {"A": 662001, "B": 662002, "C": 662003, "D": 662004, "E": 662005}
R = {"A": 663001, "B": 663002, "C": 663003, "D": 663004, "E": 663005, "REV": 663006}
MSK_ID = 663007
LEGACY_ID = 663008
VK_ID = 880066

_CLOCK = {"at": datetime(2026, 1, 1, 7, 0, tzinfo=timezone.utc)}
_MONO = {"t": 10_000.0}


class _FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        moment = _CLOCK["at"]
        if tz is not None:
            return moment.astimezone(tz)
        return moment.replace(tzinfo=None)


def _at(day: int, hour: int, minute: int = 0) -> None:
    _CLOCK["at"] = datetime(2026, 1, day, hour, minute, tzinfo=MOSCOW).astimezone(timezone.utc)
    _MONO["t"] += 10_000.0


def _stamp() -> str:
    return _CLOCK["at"].astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _prepare(tmp_path, monkeypatch) -> str:
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    monkeypatch.setenv("PRODUCT_ANALYTICS_HMAC_KEY", TEST_HMAC_KEY.decode())
    monkeypatch.setenv("PRODUCT_UI_VERSION", UI)
    monkeypatch.setenv("PRODUCT_ANALYTICS_EVENT", "youlead")
    path = _use_tmp_db(tmp_path, "e2e.db")
    _seed(
        cities=[("spb", "Санкт-Петербург", 1, 1), ("msk", "Москва", 1, 2)],
        settings={
            "event_city_enabled": "on",
            "event_season": SEASON,
            "event_name": "Форум",
            "miniapp_enabled": "on",
            "miniapp_section_program": "on",
            "miniapp_section_settings": "on",
        },
    )
    pa.reset_for_tests()
    product_flows.reset_for_tests()
    pa.configure(
        enabled=True,
        hmac_key=TEST_HMAC_KEY,
        db_path=path,
        source="bot",
    )
    conn = sqlite3.connect(path)
    conn.execute("DELETE FROM analytics_loss")
    conn.commit()
    conn.close()
    opened = datetime(2025, 12, 1, tzinfo=timezone.utc)
    pa._state.source = "bot"
    pa._log_switch(True, opened)
    pa._state.source = "miniapp"
    pa._log_switch(True, opened)
    from miniapp import interaction
    from services import product_chat

    interaction.reset_runtime()
    product_chat._SEEN.clear()
    product_chat._FLOWS.clear()
    product_chat._SESSIONS.clear()
    monkeypatch.setattr(product_chat, "_now", _stamp)
    monkeypatch.setattr(product_flows, "_now", lambda: _CLOCK["at"])
    monkeypatch.setattr(interaction, "datetime", _FrozenDateTime)
    monkeypatch.setattr(interaction, "_monotonic", lambda: _MONO["t"])
    monkeypatch.setattr("dashboard.product.msk_now", lambda: datetime(2026, 1, 10, 18, 0, tzinfo=MOSCOW))
    return path


def _users() -> None:
    async def go():
        rows = []
        for uid in list(P.values()) + list(O.values()) + list(R.values()) + [MSK_ID]:
            city = "msk" if uid == MSK_ID else "spb"
            rows.append(uid)
            await db.add_user({
                "telegram_id": uid,
                "full_name": "Синтетика",
                "username": f"u{uid}",
                "phone": "+70000000000",
                "registration_date": "2026-01-01 10:00:00",
                "season": SEASON,
            })
            await db.set_user_status(uid, "approved")
            async with db._connect() as conn:
                await conn.execute(
                    "UPDATE users SET event_city = ? WHERE telegram_id = ?",
                    (city, uid),
                )
                await conn.commit()
        await db.record_reg_event(LEGACY_ID, "start", event_city="spb", season=SEASON)
        await db.record_reg_event(LEGACY_ID, "form_started", event_city="spb", season=SEASON)
        await db.mark_reg_started(LEGACY_ID, "legacy", event_city="spb")
        await db.set_reg_step(LEGACY_ID, "university")

    asyncio.run(go())


def _chat(uid: int) -> None:
    from handlers.user_actions import open_miniapp_button

    class Msg:
        from_user = SimpleNamespace(id=uid)
        message_id = uid

        async def answer(self, *args, **kwargs):
            return None

    asyncio.run(open_miniapp_button(Msg()))


def _program(client, uid: int, token: str) -> None:
    from miniapp.deps import Principal
    from miniapp import interaction

    opened = client.post(
        "/app/api/interaction",
        json={"kind": "app_open", "screen": "shell", "event_id": f"evt-open-{token}", "ui_version": UI},
        headers=_hdr(uid),
    )
    assert opened.status_code == 204, opened.text
    pressed = client.post(
        "/app/api/interaction",
        json={
            "kind": "button", "screen": "program", "button": "open_program",
            "event_id": f"evt-prb-{token}", "ui_version": UI,
        },
        headers=_hdr(uid),
    )
    assert pressed.status_code == 204, pressed.text
    interaction.note_screen(
        Principal(telegram_id=uid, via="initdata", caps=frozenset(), city="spb"),
        "program",
    )
    shown = client.post(
        "/app/api/interaction",
        json={"kind": "screen", "screen": "program", "event_id": f"evt-prs-{token}", "ui_version": UI},
        headers=_hdr(uid),
    )
    assert shown.status_code == 204, shown.text


def _settings_open(client, uid: int, token: str) -> None:
    opened = client.post(
        "/app/api/interaction",
        json={"kind": "app_open", "screen": "settings", "event_id": f"evt-set-{token}", "ui_version": UI},
        headers=_hdr(uid),
    )
    assert opened.status_code == 204, opened.text


_SETTING_CHANGES = {
    "save-c1": ("miniapp_section_faq", "off"),
    "save-c5": ("miniapp_section_faq", "on"),
    "save-d1": ("miniapp_section_tasks", "off"),
    "save-d2": ("miniapp_section_tasks", "on"),
    "save-e1": ("miniapp_section_profile", "off"),
}


def _organizer_useful(client, uid: int, operation: str) -> None:
    key, value = _SETTING_CHANGES[operation]
    saved = client.post(
        "/app/api/admin/settings",
        json={"key": key, "value": value},
        headers=_hdr(uid),
    )
    assert saved.status_code == 200, saved.text
    row = next(item for item in saved.json() if item["key"] == key)
    assert row["value"] == value


def _menu_and_search(uid: int) -> None:
    from handlers.settings.admin_settings import show_admin_settings
    from handlers.settings.admin_settings_search import find

    class Msg:
        async def edit_text(self, *args, **kwargs):
            return None

    class Cb:
        data = "admin_settings"
        id = f"cb-{uid}"
        from_user = SimpleNamespace(id=uid)
        message = Msg()

        async def answer(self, *args, **kwargs):
            return None

    asyncio.run(show_admin_settings(Cb()))
    asyncio.run(find(uid, "город", delivery_key=f"search-{uid}"))


def _deny_then_two_cards(monkeypatch, uid: int) -> None:
    from handlers.applications import admin_moderation as mod
    from services.applications import applications as apps

    class Cb:
        data = "appr_approve:661001"
        id = "cb-deny-once"
        from_user = SimpleNamespace(id=uid)
        message = SimpleNamespace()

        async def answer(self, *args, **kwargs):
            return None

    class State:
        async def clear(self):
            return None

    async def out(*args, **kwargs):
        return True

    monkeypatch.setattr(mod, "_card_out_of_scope", out)

    async def go_deny():
        await mod.appr_approve(Cb(), State())

    asyncio.run(go_deny())

    apps.reset_product_emit_for_tests()

    async def go_cards():
        from services.product_chat import track

        for index, card in enumerate((71, 72), start=1):
            flow = await track(
                surface="organizer_application", channel="telegram", raw_id=uid,
                goal="application_decision", entry_type="button", outcome="stepped",
                button="approve", screen="applications", step="decision",
                delivery_key=f"card-{card}", operation=f"decision:{card}",
            )
            token = apps.bind_product_flow(flow)
            try:
                await apps.record_decision(
                    661001, "approved", None, uid,
                    datetime(2026, 1, 10, 12, 0, index, tzinfo=MOSCOW),
                    effects_already_sent=True,
                )
            finally:
                apps.reset_product_flow(token)

    asyncio.run(go_cards())


def _registration(monkeypatch) -> dict:
    from handlers.registration import reg_flow_emit
    from services.infra import miniapp_outbox as box

    async def post(*args, **kwargs):
        return None

    monkeypatch.setattr(box, "post_finalize", post)

    async def go():
        await db.set_setting("event_season", OTHER_SEASON)
        flows = {}
        _at(1, 10)
        flows["A"] = await reg_flow_emit(
            R["A"], "started", channel="telegram", step="start",
            screen="registration", entry_type="command", button="register",
        )
        _at(2, 10)
        await reg_flow_emit(
            R["A"], "succeeded", channel="telegram", flow_id=flows["A"],
            step="submit", screen="registration", entry_type="server_result",
        )
        _at(1, 11)
        flows["B"] = await reg_flow_emit(
            R["B"], "started", channel="telegram", step="start",
            screen="registration", entry_type="command", button="register",
        )
        _at(4, 11)
        await reg_flow_emit(
            R["B"], "succeeded", channel="miniapp", flow_id=flows["B"],
            step="submit", screen="registration", entry_type="server_result",
        )
        await reg_flow_emit(
            R["B"], "succeeded", channel="miniapp", flow_id=flows["B"],
            step="submit", screen="registration", entry_type="server_result",
        )
        _at(1, 12)
        flows["C"] = await reg_flow_emit(
            R["C"], "started", channel="telegram", step="start",
            screen="registration", entry_type="command", button="register",
        )
        _at(2, 12)
        await reg_flow_emit(
            R["C"], "cancelled", channel="telegram", flow_id=flows["C"],
            step="cancel", screen="registration", entry_type="button", button="reg_cancel_yes",
        )
        _at(1, 13)
        flows["D"] = await reg_flow_emit(
            R["D"], "started", channel="telegram", step="start",
            screen="registration", entry_type="accepted_step",
        )
        _at(10, 9)
        flows["E"] = await reg_flow_emit(
            R["E"], "started", channel="telegram", step="start",
            screen="registration", entry_type="command", button="register",
        )
        _at(1, 15)
        flows["REV"] = await reg_flow_emit(
            R["REV"], "started", channel="miniapp", step="start",
            screen="registration", entry_type="button", button="register",
        )
        _at(3, 15)
        await reg_flow_emit(
            R["REV"], "succeeded", channel="telegram", flow_id=flows["REV"],
            step="submit", screen="registration", entry_type="server_result",
        )
        _at(1, 16)
        first = await reg_flow_emit(
            MSK_ID, "started", channel="telegram", step="start",
            screen="registration", entry_type="command", button="register", city="msk",
        )
        restarted = await reg_flow_emit(
            MSK_ID, "started", channel="telegram", restart=True, step="start",
            screen="registration", entry_type="command", button="register", city="msk",
        )
        payload = {
            "telegram_id": R["B"],
            "analytics": {"flow_id": flows["B"], "role": "participant", "channel": "miniapp"},
        }
        await box._handle_row(None, "reg_finalized", payload)
        await box._handle_row(None, "reg_finalized", payload)
        flows["msk_first"] = first
        flows["msk_restart"] = restarted
        return flows

    return asyncio.run(go())


def _vk_denied(monkeypatch) -> None:
    from handlers.vk import vk_bot

    async def send(*args, **kwargs):
        return None

    monkeypatch.setattr(vk_bot, "send_vk_message", send)

    async def go():
        await vk_bot._handle_link_secret(VK_ID, "not-a-live-secret")

    asyncio.run(go())


def _page(path: str, *, role: str, season: str, city: str | None):
    from dashboard.product import open_product

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return open_product(
            conn, telegram_id=VIEWER, admin_ids=(VIEWER,),
            role=role, city=city, season=season,
            start="2026-01-01", end="2026-01-10",
        )
    finally:
        conn.close()


def _expect_sample(report) -> None:
    assert report.base == 5
    assert (report.reach.num, report.reach.den) == (4, 5)
    assert (report.action_of_base.num, report.action_of_base.den) == (3, 5)
    assert (report.action_of_openers.num, report.action_of_openers.den) == (3, 4)
    assert report.chat_only == 1
    assert report.app_only == 2
    assert report.both == 2
    assert report.open_without_action == 1
    assert (report.returns.num, report.returns.den) == (1, 2)
    assert report.return_immature == 1
    assert (report.active_1, report.active_7, report.active_30) == (0, 2, 3)
    assert report.repeat_opens == 1
    assert report.method_version


def test_isolated_actions_match_dashboard_counts(tmp_path, monkeypatch, caplog):
    path = _prepare(tmp_path, monkeypatch)
    _users()

    async def visible(_p):
        return True

    monkeypatch.setattr("miniapp.routers.program.program_section_visible", visible)
    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "")
    client = _client(_cfg(path, admin_ids=(VIEWER, *O.values())))
    client.__enter__()
    try:
        _at(1, 10)
        _chat(P["A"])
        _at(1, 11)
        _program_open = client.post(
            "/app/api/interaction",
            json={"kind": "app_open", "screen": "shell", "event_id": "evt-open-b0001", "ui_version": UI},
            headers=_hdr(P["B"]),
        )
        assert _program_open.status_code == 204, _program_open.text
        again = client.post(
            "/app/api/interaction",
            json={"kind": "app_open", "screen": "shell", "event_id": "evt-open-b0001", "ui_version": UI},
            headers=_hdr(P["B"]),
        )
        assert again.status_code == 409

        _at(1, 12)
        _chat(P["C"])
        _MONO["t"] += 5
        _program(client, P["C"], "c1")
        _at(5, 12)
        _program(client, P["C"], "c5")

        _at(2, 12)
        opened = client.post(
            "/app/api/interaction",
            json={"kind": "app_open", "screen": "shell", "event_id": "evt-open-d0001", "ui_version": UI},
            headers=_hdr(P["D"]),
        )
        assert opened.status_code == 204, opened.text
        _MONO["t"] += 5
        _program(client, P["D"], "d1")
        _MONO["t"] += 5
        _program(client, P["D"], "d2")

        _at(9, 12)
        _chat(P["E"])
        _MONO["t"] += 5
        _program(client, P["E"], "e1")

        _at(1, 8)
        _vk_denied(monkeypatch)
        cookie = client.post(
            "/app/api/interaction",
            json={"kind": "app_open", "screen": "settings", "event_id": "evt-cook-0001", "ui_version": UI},
            headers={"X-Requested-With": "fetch"},
        )
        # Cookie без сессии дашборда не становится открытием Telegram.
        assert cookie.status_code == 401, cookie.text
        assert cookie.json()["reason"] == "no_auth"

        _at(1, 9)
        _menu_and_search(O["A"])
        _at(1, 10)
        _settings_open(client, O["B"], "ob")
        _at(1, 11)
        _menu_and_search(O["C"])
        _settings_open(client, O["C"], "oc1")
        _organizer_useful(client, O["C"], "save-c1")
        _at(5, 11)
        _settings_open(client, O["C"], "oc5")
        _organizer_useful(client, O["C"], "save-c5")
        _at(2, 11)
        _settings_open(client, O["D"], "od")
        _MONO["t"] += 5
        _organizer_useful(client, O["D"], "save-d1")
        _organizer_useful(client, O["D"], "save-d2")
        _at(9, 11)
        _menu_and_search(O["E"])
        _settings_open(client, O["E"], "oe")
        _organizer_useful(client, O["E"], "save-e1")
        _deny_then_two_cards(monkeypatch, O["A"])

        _at(1, 18)
        _chat(MSK_ID)
        flows = _registration(monkeypatch)
        pa.flush(3)
    finally:
        client.__exit__(None, None, None)
        pa.reset_for_tests()

    assert flows["A"] and flows["B"] and flows["REV"]
    assert flows["msk_restart"] and flows["msk_restart"] != flows["msk_first"]

    participant = _page(path, role="participant", season=SEASON, city="spb")
    _expect_sample(participant.raw)
    assert participant.scope_cities == ("spb",)
    assert any(row.ui_version == UI for row in participant.frame.rows)
    probe = sqlite3.connect(path)
    try:
        vk_rows = probe.execute(
            "SELECT city, role_code FROM interaction_events WHERE channel = 'vk'"
        ).fetchall()
    finally:
        probe.close()
    assert vk_rows
    assert all(row[0] != "spb" or row[1] != "participant" for row in vk_rows)
    assert not any(row.outside == "vk" and (row.chat or row.opened) for row in participant.frame.rows)

    organizer = _page(path, role="organizer", season=SEASON, city="spb")
    _expect_sample(organizer.raw)

    from dashboard.product_paths import funnel_frame
    from dashboard.product_scope import ReadScope

    def scope_of(page):
        return ReadScope(
            role=page.scope_role,
            cities=page.scope_cities,
            season=page.scope_season,
            event_code=page.scope_event,
            period_start=page.period_start,
            period_end=page.period_end,
            as_of=page.period_end,
        )

    cohort = funnel_frame(participant.frame, scope_of(participant), "registration", "telegram")
    # Кадр участника сезона аудитории не содержит попыток YL25.
    assert cohort.attempts == 0
    reg_page = _page(path, role="participant", season=OTHER_SEASON, city="spb")
    reg = funnel_frame(reg_page.frame, scope_of(reg_page), "registration", "telegram")
    assert reg.attempts == 5
    assert reg.succeeded == 2
    assert (reg.conversion_num, reg.conversion_den) == (2, 4)
    assert reg.open == 1
    assert reg.cancelled == 1
    assert reg.expired == 1
    reverse = funnel_frame(reg_page.frame, scope_of(reg_page), "registration", "miniapp")
    assert reverse.attempts == 1
    assert reverse.succeeded == 1
    kept = next(item for item in reverse.routes or ())
    assert "telegram" in kept.channels

    cards = funnel_frame(organizer.frame, scope_of(organizer), "application_decision", "telegram")
    assert cards.attempts == 2
    assert cards.succeeded == 2
    decisions = sqlite3.connect(path)
    try:
        written = decisions.execute(
            "SELECT telegram_id, decision, decided_by FROM application_decisions ORDER BY id"
        ).fetchall()
        repeats = decisions.execute(
            "SELECT role_code, channel, entry_type, screen, button, step, goal, outcome "
            "FROM interaction_events WHERE entry_type = 'request_repeat'"
        ).fetchall()
    finally:
        decisions.close()
    assert written == [(P["A"], "approved", O["A"]), (P["A"], "approved", O["A"])]
    assert repeats
    assert all(
        row == ("participant", "miniapp", "request_repeat", "program", None, "render", None, "already_processed")
        for row in repeats
    )
    assert all(not pa.is_meaningful_action({
        "role": row[0], "channel": row[1], "entry_type": row[2], "screen": row[3],
        "button": row[4], "step": row[5], "goal": row[6], "outcome": row[7],
    }) for row in repeats)
    assert all(not pa.is_confirmed_open({
        "role": row[0], "channel": row[1], "entry_type": row[2], "outcome": row[7],
    }) for row in repeats)
    assert not any(
        record.levelno >= logging.WARNING and "product analytics event dropped" in record.message
        for record in caplog.records
    )

    menu = funnel_frame(organizer.frame, scope_of(organizer), "setting_change", None)
    assert menu.attempts >= 1

    other_city = _page(path, role="participant", season=SEASON, city="msk")
    assert other_city.raw.base == 1

    conn = sqlite3.connect(path)
    try:
        legacy = conn.execute(
            "SELECT event FROM reg_events WHERE telegram_id = ? ORDER BY id",
            (LEGACY_ID,),
        ).fetchall()
        step = conn.execute(
            "SELECT last_step FROM reg_started WHERE telegram_id = ?",
            (LEGACY_ID,),
        ).fetchone()
        secrets = " ".join(
            str(cell) for row in conn.execute(
                "SELECT entry_type, outcome, step, button, goal, channel FROM interaction_events"
            ) for cell in row
        )
    finally:
        conn.close()
    assert [row[0] for row in legacy] == ["start", "form_started"]
    assert step[0] == "university"
    assert "+70000000000" not in secrets
    assert "not-a-live-secret" not in secrets

    from dashboard.queries import Scope, dropout_steps, funnel
    dash = sqlite3.connect(path)
    dash.row_factory = sqlite3.Row
    try:
        stages = dict(funnel(dash, Scope(city="spb", season=SEASON)))
        drops = dropout_steps(dash, Scope(city="spb", season=None))
    finally:
        dash.close()
    assert stages["Зашли"] >= 1
    assert stages["Начали анкету"] >= 1
    assert ("ВУЗ", 1) in drops
