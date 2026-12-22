"""Доступ к /product: stats и team на выбранном городе, порог и чужие параметры."""
from __future__ import annotations

from datetime import date, datetime

import pytest

import tests.test_dashboard_render as tdr
from dashboard.product import THRESHOLD, open_product, redact
from dashboard.product_audience import Audience, Ratio, TrendPoint
from dashboard.timeutil import MOSCOW_TZ
from tests.test_product_scope import analytics_ddl, insert

FIXED = datetime(2026, 1, 10, 15, 0, tzinfo=MOSCOW_TZ)
PERIOD = {"start": "2026-01-01", "end": "2026-01-10"}


def _clock(monkeypatch):
    monkeypatch.setattr("dashboard.product.msk_now", lambda: FIXED)


def _install(path):
    import sqlite3
    conn = sqlite3.connect(path)
    for statement in analytics_ddl():
        conn.execute(statement)
    conn.execute(
        "INSERT INTO analytics_schema (id, version) VALUES (1, 1) "
        "ON CONFLICT(id) DO UPDATE SET version = 1"
    )
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, rows_lost) VALUES "
        "('bot', 'enabled', '2025-12-01T00:00:00Z', 0)"
    )
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, rows_lost) VALUES "
        "('miniapp', 'enabled', '2025-12-01T00:00:00Z', 0)"
    )
    conn.commit()
    return conn


def _people(conn, copies, *, role="participant", city="spb", season="Форум'26"):
    rows = [
        ("telegram", "command", "stepped", None, "2026-01-01T07:00:00Z", None, None),
        ("miniapp", "app_open", "opened", None, "2026-01-01T08:00:00Z", "sb", "shell"),
        ("telegram", "text_menu", "stepped", None, "2026-01-01T06:00:00Z", None, None),
        ("miniapp", "app_open", "opened", None, "2026-01-01T09:00:00Z", "sc1", "program"),
        ("miniapp", "accepted_step", "succeeded", "program_open", "2026-01-01T09:05:00Z", "sc1", "program"),
        ("miniapp", "app_open", "opened", None, "2026-01-05T09:00:00Z", "sc5", "program"),
        ("miniapp", "server_result", "succeeded", "program_open", "2026-01-05T09:10:00Z", "sc5", "program"),
        ("miniapp", "app_open", "opened", None, "2026-01-02T09:00:00Z", "sd", "shop"),
        ("miniapp", "accepted_step", "succeeded", "shop", "2026-01-02T09:05:00Z", "sd", "shop"),
        ("telegram", "button", "stepped", None, "2026-01-09T09:00:00Z", None, None),
        ("miniapp", "app_open", "opened", None, "2026-01-09T10:00:00Z", "se", "form"),
        ("miniapp", "accepted_step", "succeeded", "registration", "2026-01-09T10:05:00Z", "se", "form"),
    ]
    # A, B, C, C, D, E — те же пять людей, что в контрольной выборке.
    who = [0, 1, 2, 2, 2, 2, 2, 3, 3, 4, 4, 4]
    for copy in range(copies):
        for index, (channel, entry, outcome, goal, at, session, screen) in enumerate(rows):
            person = who[index]
            alias = f"{role[0]}{city[0]}{copy:02d}{person:02d}" + "a" * 58
            insert(
                conn,
                event_id=f"{role[0]}{copy:02d}{index:02d}{city[:1]}",
                actor_alias=alias[:64],
                role_code=role,
                channel=channel,
                entry_type=entry,
                outcome=outcome,
                goal=goal,
                occurred_at=at,
                received_at=at,
                session_id=None if session is None else f"{session}{copy}",
                screen=screen,
                flow_id="flow" if outcome == "succeeded" else None,
                city=city,
                season=season,
            )


def _client(tmp_path, monkeypatch, *, role="city_lead", city="spb", cities=None, settings=None):
    _clock(monkeypatch)
    path = tdr._use_tmp_db(tmp_path, "product.db")
    tdr._seed(
        staff=[(tdr.STATS_MANAGER_ID, role, city)],
        settings={
            "event_city_enabled": "on",
            "event_season": "Форум'26",
            "event_name": "Форум",
            **(settings or {}),
        },
        cities=cities or [("msk", "Москва", 0, 0), ("spb", "Санкт-Петербург", 1, 1)],
    )
    conn = _install(path)
    _people(conn, 5)
    _people(conn, 6, role="organizer")
    insert(
        conn, event_id="Evtvault001", actor_alias="v" * 64, channel="miniapp",
        entry_type="app_open", outcome="opened", occurred_at="2026-01-03T08:00:00Z",
        received_at="2026-01-03T08:00:00Z", screen="vault_x", session_id="vx",
    )
    insert(
        conn, event_id="Evtvault002", actor_alias="w" * 64, channel="miniapp",
        entry_type="app_open", outcome="opened", occurred_at="2026-01-03T08:00:00Z",
        received_at="2026-01-03T08:00:00Z", screen="vault_x", session_id="vy",
    )
    insert(
        conn, event_id="Evtothersea", actor_alias="z" * 64, channel="telegram",
        entry_type="command", outcome="stepped", occurred_at="2026-01-04T08:00:00Z",
        received_at="2026-01-04T08:00:00Z", city="msk", season="Чужой26",
    )
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, rows_lost) "
        "VALUES ('miniapp', 'overflow', '2026-01-04T00:00:00Z', 424242)"
    )
    conn.commit()
    conn.close()
    client = tdr._client(tdr._cfg(path))
    tdr._login_as(client, tdr.STATS_MANAGER_ID)
    return client, path


def test_threshold_hides_complement_difference_and_small_base():
    trend = tuple(
        TrendPoint(date(2026, 1, day), active, active)
        for day, active in ((1, 10), (2, 12), (3, 20))
    )
    report = Audience(
        base=10, reach=Ratio(9, 10), action_of_base=Ratio(8, 10), action_of_openers=Ratio(8, 9),
        visits=8, visit_people=8, chat_only=2, app_only=3, both=5, open_without_action=1,
        returns=Ratio(1, 6), return_immature=1, repeat_opens=1, new_opens=8, lost_opens=1,
        active_1=2, active_7=6, active_30=10,
        window_1=(date(2026, 1, 10),) * 2, window_7=(date(2026, 1, 4), date(2026, 1, 10)),
        window_30=(date(2025, 12, 12), date(2026, 1, 10)),
        trend=trend, channels=(), sections=(), method_version="pa66.1",
        complete=True, gaps=(), empty=False, repeat_open_people=1, goal_people=8,
    )
    public = redact(report)
    assert public.chat_only is None and public.both is None and public.app_only is None
    assert public.reach.num is None
    assert public.action_of_openers.num is None
    assert public.trend[0].active == 10
    assert public.trend[1].active is None
    assert public.trend[2].active == 20
    assert public.active_1 is None and public.active_30 == 10
    tiny = Audience(
        base=4, reach=Ratio(4, 4), action_of_base=Ratio(0, 4), action_of_openers=Ratio(0, 4),
        visits=4, visit_people=4, chat_only=4, app_only=0, both=0, open_without_action=4,
        returns=Ratio(0, None), return_immature=0, repeat_opens=0, new_opens=4, lost_opens=0,
        active_1=0, active_7=0, active_30=0,
        window_1=(date(2026, 1, 10),) * 2, window_7=(date(2026, 1, 4), date(2026, 1, 10)),
        window_30=(date(2025, 12, 12), date(2026, 1, 10)),
        trend=(), channels=(), sections=(), method_version="pa66.1",
        complete=True, gaps=(), empty=False,
    )
    assert redact(tiny).small is True
    assert redact(tiny).base is None
    assert THRESHOLD == 5


def test_scoped_viewer_checks_selected_city_and_hides_foreign_markup(tmp_path, monkeypatch):
    client, path = _client(tmp_path, monkeypatch)
    seen = []
    import dashboard.product as product

    real = product.resolve_capabilities

    def _wrap(conn, telegram_id, admin_ids, *, city=None):
        seen.append(city)
        return real(conn, telegram_id, admin_ids, city=city)

    monkeypatch.setattr(product, "resolve_capabilities", _wrap)
    calls = {"n": 0}
    real_read = product.read_frame

    def _once(conn, scope):
        calls["n"] += 1
        assert scope.cities == ("spb",)
        assert scope.event_code == "default"
        assert scope.season == "Форум'26"
        return real_read(conn, scope)

    monkeypatch.setattr(product, "read_frame", _once)
    page = client.get("/product", params=PERIOD)
    assert page.status_code == 200
    assert calls["n"] == 1
    assert "spb" in seen
    assert "msk" not in seen
    assert "city=msk" not in page.text
    assert "Москва" not in page.text
    assert "Чужой26" not in page.text
    assert "vault_x" not in page.text
    assert "424242" not in page.text
    blank = client.get("/product", params={**PERIOD, "city": ""})
    assert blank.status_code == 200
    assert "22 / 27" in blank.text
    assert "Москва" not in blank.text
    assert "city=msk" not in blank.text
    denied = client.get("/product", params={**PERIOD, "city": "msk"})
    assert denied.status_code == 403
    assert "msk" not in denied.text
    assert "Чужой" not in denied.text
    weird = client.get("/product", params={**PERIOD, "season": "<script>", "city": "<b>"})
    assert weird.status_code == 403
    assert "<script>" not in weird.text
    assert "<b>" not in weird.text
    assert client.get("/").status_code == 200
    assert 'href="/product' in client.get("/").text


def test_all_city_checks_star_and_organizer_needs_team(tmp_path, monkeypatch):
    _clock(monkeypatch)
    path = tdr._use_tmp_db(tmp_path, "all.db")
    tdr._seed(
        staff=[
            (tdr.STATS_MANAGER_ID, "stats_manager", None),
            (tdr.ADMIN_ID, "city_lead", None),
        ],
        settings={"event_city_enabled": "on", "event_season": "Форум'26"},
        cities=[("msk", "Москва", 1, 1), ("spb", "Санкт-Петербург", 1, 2)],
    )
    conn = _install(path)
    _people(conn, 5, city="spb")
    _people(conn, 6, role="organizer", city="spb")
    conn.commit()
    conn.close()
    import dashboard.product as product
    seen = []
    real = product.resolve_capabilities

    def _wrap(conn, telegram_id, admin_ids, *, city=None):
        seen.append(city)
        return real(conn, telegram_id, admin_ids, city=city)

    monkeypatch.setattr(product, "resolve_capabilities", _wrap)
    client = tdr._client(tdr._cfg(path))
    tdr._login_as(client, tdr.STATS_MANAGER_ID)
    page = client.get("/product", params=PERIOD)
    assert page.status_code == 200
    assert "*" in seen
    assert "20 / 25" in page.text
    assert "Администраторы" not in page.text
    forced = client.get("/product", params={**PERIOD, "role": "organizer"})
    assert forced.status_code == 200
    assert "20 / 25" in forced.text
    assert "24 / 30" not in forced.text
    lead = tdr._client(tdr._cfg(path))
    tdr._login_as(lead, tdr.ADMIN_ID)
    admin_page = lead.get("/product", params={**PERIOD, "role": "organizer"})
    assert admin_page.status_code == 200
    assert "24 / 30" in admin_page.text
    assert "Администраторы" in admin_page.text


def test_revoked_stats_and_old_database(tmp_path, monkeypatch):
    client, path = _client(tmp_path, monkeypatch)
    assert client.get("/product", params=PERIOD).status_code == 200
    long = client.get("/product", params={"start": "2024-01-01", "end": "2026-01-10"})
    assert long.status_code == 400
    assert "2024-01-01" not in long.text
    import sqlite3
    db = sqlite3.connect(path)
    db.execute("DELETE FROM staff")
    db.commit()
    db.close()
    assert client.get("/product", params=PERIOD).status_code == 403
    bare = tdr._use_tmp_db(tmp_path, "old.db")
    tdr._seed(staff=[(tdr.STATS_MANAGER_ID, "city_lead", None)], settings={"event_season": "Форум'26"})
    old_db = sqlite3.connect(bare)
    for name in ("interaction_events", "analytics_loss", "analytics_observation", "analytics_schema"):
        old_db.execute(f"DROP TABLE IF EXISTS {name}")
    old_db.commit()
    old_db.close()
    old = tdr._client(tdr._cfg(bare))
    tdr._login_as(old, tdr.STATS_MANAGER_ID)
    opened = old.get("/product")
    assert opened.status_code == 200
    assert "Сбор ещё не начался" in opened.text
    assert "Форум&#39;26" in opened.text or "Форум'26" in opened.text


def test_registry_uses_same_capability_check(tmp_path, monkeypatch):
    _clock(monkeypatch)
    from tests.test_dashboard_event_pages import _cfg, _make_event_db
    from dashboard.registry import EventSource

    path = _make_event_db(
        tmp_path, "a.db",
        settings={"event_city_enabled": "on", "event_season": "Форум'26", "event_name": "Альфа"},
    )
    tdr._seed(
        staff=[(tdr.STATS_MANAGER_ID, "city_lead", "spb")],
        cities=[("spb", "Санкт-Петербург", 1, 1), ("msk", "Москва", 0, 2)],
    )
    conn = _install(path)
    _people(conn, 5)
    conn.commit()
    conn.close()
    other = _make_event_db(tmp_path, "b.db")
    cfg = _cfg(
        events=(EventSource(code="a", db_path=path), EventSource(code="b", db_path=other)),
        bot_token=tdr.BOT_TOKEN,
        admin_ids=(tdr.ADMIN_ID,),
        access_dev_bypass=True,
    )
    client = tdr._client(cfg)
    tdr._login_as(client, tdr.STATS_MANAGER_ID)
    missing = client.get("/product", params={"event": "a", **PERIOD})
    assert missing.status_code == 200, missing.text[missing.text.find("wrap"):missing.text.find("wrap") + 700]
    assert "20 / 25" in missing.text
    assert "city=msk" not in missing.text
    assert "event=a" in missing.text
    assert 'href="/product?event=b"' in missing.text
    assert "start=" not in missing.text[missing.text.find('href="/product?event=b"'):missing.text.find('href="/product?event=b"') + 40]
    fresh = tdr._client(cfg)

    def _no_read(*_args, **_kwargs):
        raise AssertionError("registry opened without a telegram session")

    monkeypatch.setattr("dashboard.main.open_product", _no_read)
    signed_out = fresh.get("/product", params={"event": "a"}, follow_redirects=False)
    assert signed_out.status_code == 302
    assert signed_out.headers["location"] == "/login?next=/compare"
    locked = _cfg(
        events=cfg.events,
        bot_token=tdr.BOT_TOKEN,
        admin_ids=(tdr.ADMIN_ID,),
        access_dev_bypass=False,
    )
    assert tdr._client(locked).get("/product", params={"event": "a"}).status_code == 403


def test_event_code_setting_is_not_the_registry_code(tmp_path, monkeypatch):
    _clock(monkeypatch)
    monkeypatch.delenv("PRODUCT_ANALYTICS_EVENT", raising=False)
    path = tdr._use_tmp_db(tmp_path, "code.db")
    tdr._seed(
        staff=[(tdr.STATS_MANAGER_ID, "city_lead", "spb")],
        settings={"event_city_enabled": "on", "event_season": "Форум'26", "PRODUCT_ANALYTICS_EVENT": "forum"},
        cities=[("spb", "Санкт-Петербург", 1, 1)],
    )
    conn = _install(path)
    _people(conn, 5)
    conn.commit()
    conn.close()
    client = tdr._client(tdr._cfg(path))
    tdr._login_as(client, tdr.STATS_MANAGER_ID)
    page = client.get("/product", params=PERIOD)
    assert page.status_code == 200
    assert "22 / 27" not in page.text
    assert "За период нет действий" in page.text or "Недостаточно данных" in page.text
    import sqlite3
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    page_obj = open_product(
        db, telegram_id=tdr.STATS_MANAGER_ID, admin_ids=(),
        role="participant", city="spb", season="Форум'26",
        start="2026-01-01", end="2026-01-10",
    )
    assert page_obj.scope_event == "forum"
    assert page_obj.raw.base == 0
    db.close()
    monkeypatch.setenv("PRODUCT_ANALYTICS_EVENT", "NOT-A-CODE")
    fallback = client.get("/product", params=PERIOD)
    assert fallback.status_code == 200
    assert "За период нет действий" in fallback.text
    monkeypatch.setenv("PRODUCT_ANALYTICS_EVENT", "forum")
    from_env = client.get("/product", params=PERIOD)
    assert from_env.status_code == 200
    assert "20 / 25" not in from_env.text
    assert "За период нет действий" in from_env.text


def test_registry_access_and_legacy_city_keep_both_gates(tmp_path, monkeypatch):
    _clock(monkeypatch)
    from tests.test_dashboard_event_pages import _cfg, _make_event_db
    from dashboard.registry import EventSource
    import dashboard.main as main

    path = _make_event_db(
        tmp_path, "legacy.db",
        settings={"event_city_enabled": "on", "event_season": "Форум'26", "event_name": "Альфа"},
    )
    tdr._seed(
        staff=[(tdr.STATS_MANAGER_ID, "city_lead", "spb")],
        cities=[("spb", "Санкт-Петербург", 1, 1), ("msk", "Москва", 1, 2)],
    )
    conn = _install(path)
    _people(conn, 5)
    conn.commit()
    conn.close()
    other = _make_event_db(tmp_path, "legacy-b.db")
    cfg = _cfg(
        events=(EventSource(code="a", db_path=path), EventSource(code="b", db_path=other)),
        bot_token=tdr.BOT_TOKEN,
        admin_ids=(tdr.ADMIN_ID,),
        access_dev_bypass=True,
    )
    calls = {"stats": 0, "scope": 0}
    real_stats = main.has_stats
    real_scope = main.viewer_scope

    def _stats(*args, **kwargs):
        calls["stats"] += 1
        return real_stats(*args, **kwargs)

    def _scope(*args, **kwargs):
        calls["scope"] += 1
        return real_scope(*args, **kwargs)

    monkeypatch.setattr(main, "has_stats", _stats)
    monkeypatch.setattr(main, "viewer_scope", _scope)
    client = tdr._client(cfg)
    tdr._login_as(client, tdr.STATS_MANAGER_ID)
    page = client.get("/product", params={"event": "a", **PERIOD, "city": ""})
    assert page.status_code == 200
    assert calls["stats"] >= 1 and calls["scope"] >= 1
    assert "20 / 25" in page.text
    assert "Москва" not in page.text
    assert "city=msk" not in page.text
    assert client.get("/product", params={"event": "a", **PERIOD, "city": "msk"}).status_code == 403
    alone = _cfg(
        events=cfg.events, bot_token=tdr.BOT_TOKEN, admin_ids=(tdr.ADMIN_ID,), access_dev_bypass=False,
    )
    telegram_only = tdr._client(alone)
    tdr._login_as(telegram_only, tdr.STATS_MANAGER_ID)
    blocked = telegram_only.get("/product", params={"event": "a", **PERIOD})
    assert blocked.status_code == 403
    assert "20 / 25" not in blocked.text


def test_migrated_empty_is_not_started_and_rows_without_switch_stay(tmp_path, monkeypatch):
    _clock(monkeypatch)
    monkeypatch.delenv("PRODUCT_ANALYTICS_EVENT", raising=False)
    path = tdr._use_tmp_db(tmp_path, "migrated.db")
    tdr._seed(
        staff=[(tdr.STATS_MANAGER_ID, "city_lead", "spb")],
        settings={"event_city_enabled": "on", "event_season": "Форум'26"},
        cities=[("spb", "Санкт-Петербург", 1, 1)],
    )
    conn = _install(path)
    conn.execute("DELETE FROM analytics_loss")
    conn.commit()
    conn.close()
    client = tdr._client(tdr._cfg(path))
    tdr._login_as(client, tdr.STATS_MANAGER_ID)
    quiet = client.get("/product", params=PERIOD)
    assert quiet.status_code == 200
    assert "Сбор ещё не начался" in quiet.text
    conn = _install(path)
    conn.execute("DELETE FROM analytics_loss")
    _people(conn, 5)
    conn.commit()
    conn.close()
    lived = client.get("/product", params=PERIOD)
    assert lived.status_code == 200
    assert "Сбор ещё не начался" not in lived.text
    assert "20 / 25" in lived.text
    early = client.get("/product", params={"start": "0001-01-01", "end": "0001-06-01"})
    assert early.status_code == 400
    assert "0001-01-01" not in early.text
