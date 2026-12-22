"""Порог аудитории: связанные доли, повторы и живая страница /product."""
from __future__ import annotations

import sqlite3
from datetime import date

import tests.test_dashboard_render as tdr
from dashboard.product import open_product, redact
from dashboard.product_audience import Audience, Ratio, SectionCount, TrendPoint
from tests.test_product_access import FIXED, PERIOD, _clock, _install
from tests.test_product_scope import insert

WINDOWS = (
    (date(2026, 1, 10), date(2026, 1, 10)),
    (date(2026, 1, 4), date(2026, 1, 10)),
    (date(2025, 12, 12), date(2026, 1, 10)),
)


def _audience(**overrides) -> Audience:
    trend = tuple(
        TrendPoint(date(2026, 1, day), active, sliding)
        for day, active, sliding in ((8, 20, 20), (9, 15, 15), (10, 14, 15))
    )
    report = Audience(
        base=20,
        reach=Ratio(15, 20),
        action_of_base=Ratio(14, 20),
        action_of_openers=Ratio(14, 15),
        visits=27,
        visit_people=15,
        chat_only=5,
        app_only=5,
        both=10,
        open_without_action=1,
        returns=Ratio(6, 10),
        return_immature=1,
        repeat_opens=12,
        new_opens=27,
        lost_opens=0,
        active_1=14,
        active_7=15,
        active_30=20,
        window_1=WINDOWS[0],
        window_7=WINDOWS[1],
        window_30=WINDOWS[2],
        trend=trend,
        channels=(),
        sections=(
            SectionCount("program", 14, 14, 14),
            SectionCount("shop", 9, 9, 9),
        ),
        method_version="pa66.1",
        complete=True,
        gaps=(),
        empty=False,
        repeat_open_people=1,
        goal_people=14,
    )
    if not overrides:
        return report
    data = report.__dict__.copy()
    data.update(overrides)
    return Audience(**data)


def test_linked_counts_do_not_publish_a_one_person_residual():
    public = redact(_audience())
    assert public.base == 20
    assert (public.reach.num, public.reach.den) == (15, 20)
    assert public.action_of_base.num is None
    assert public.action_of_openers.num is None
    assert public.open_without_action is None
    assert public.goal_people is None
    assert public.chat_only == 5 and public.both == 10 and public.app_only == 5
    assert public.repeat_opens is None
    assert public.repeat_open_people is None
    assert public.new_opens is None
    assert public.return_immature is None
    assert public.returns.num is None
    assert public.active_30 == 20 and public.active_7 == 15 and public.active_1 is None
    assert public.trend[-1].active is None
    assert public.trend[-1].sliding_7 == 15
    assert [row.screen for row in public.sections] == ["shop"]
    assert public.sections[0].visitors == 9


def test_five_person_replica_stays_visible():
    trend = tuple(
        TrendPoint(date(2026, 1, day), active, active)
        for day, active in ((1, 5), (2, 5), (3, 0), (5, 5), (9, 5), (10, 0))
    )
    public = redact(_audience(
        base=25,
        reach=Ratio(20, 25),
        action_of_base=Ratio(15, 25),
        action_of_openers=Ratio(15, 20),
        visits=25,
        visit_people=20,
        chat_only=5,
        app_only=10,
        both=10,
        open_without_action=5,
        returns=Ratio(5, 10),
        return_immature=5,
        repeat_opens=5,
        new_opens=25,
        active_1=0,
        active_7=10,
        active_30=15,
        trend=trend,
        sections=(
            SectionCount("form", 5, 5, 5),
            SectionCount("program", 5, 5, 5),
            SectionCount("shell", 5, 0, 0),
            SectionCount("shop", 5, 5, 5),
        ),
        repeat_open_people=5,
        goal_people=15,
    ))
    assert (public.reach.num, public.reach.den) == (20, 25)
    assert (public.action_of_base.num, public.action_of_base.den) == (15, 25)
    assert (public.action_of_openers.num, public.action_of_openers.den) == (15, 20)
    assert public.open_without_action == 5
    assert (public.chat_only, public.both, public.app_only) == (5, 10, 10)
    assert (public.returns.num, public.returns.den) == (5, 10)
    assert public.return_immature == 5
    assert public.repeat_opens == 5 and public.repeat_open_people == 5
    assert public.new_opens == 25
    assert public.goal_people == 15
    assert [row.screen for row in public.sections] == ["form", "program", "shell", "shop"]
    assert public.trend[0].active == 5
    assert public.trend[-1].active == 0


def test_product_page_hides_residual_and_keeps_replicated_sample(tmp_path, monkeypatch):
    _clock(monkeypatch)
    path = tdr._use_tmp_db(tmp_path, "privacy.db")
    tdr._seed(
        staff=[(tdr.STATS_MANAGER_ID, "city_lead", "spb")],
        settings={"event_city_enabled": "on", "event_season": "Форум'26", "event_name": "Форум"},
        cities=[("spb", "Санкт-Петербург", 1, 1)],
    )
    conn = _install(path)
    for index in range(5):
        alias = f"{index:02d}" + "c" * 62
        insert(
            conn, event_id=f"chat{index:02d}", actor_alias=alias, channel="telegram",
            entry_type="command", outcome="stepped", occurred_at="2026-01-01T07:00:00Z",
            received_at="2026-01-01T07:00:00Z",
        )
    for index in range(5):
        alias = f"{index:02d}" + "a" * 62
        insert(
            conn, event_id=f"app{index:02d}", actor_alias=alias, channel="miniapp",
            entry_type="app_open", outcome="opened", occurred_at="2026-01-01T08:00:00Z",
            received_at="2026-01-01T08:00:00Z", session_id=f"sa{index}", screen="shop",
        )
        insert(
            conn, event_id=f"act{index:02d}", actor_alias=alias, channel="miniapp",
            entry_type="accepted_step", outcome="succeeded", goal="shop",
            occurred_at="2026-01-01T08:05:00Z", received_at="2026-01-01T08:05:00Z",
            session_id=f"sa{index}", screen="shop", flow_id="flow",
        )
    for index in range(9):
        alias = f"{index:02d}" + "b" * 62
        insert(
            conn, event_id=f"bothc{index:02d}", actor_alias=alias, channel="telegram",
            entry_type="command", outcome="stepped", occurred_at="2026-01-01T06:00:00Z",
            received_at="2026-01-01T06:00:00Z",
        )
        insert(
            conn, event_id=f"botho{index:02d}", actor_alias=alias, channel="miniapp",
            entry_type="app_open", outcome="opened", occurred_at="2026-01-01T09:00:00Z",
            received_at="2026-01-01T09:00:00Z", session_id=f"sb{index}", screen="program",
        )
        insert(
            conn, event_id=f"botha{index:02d}", actor_alias=alias, channel="miniapp",
            entry_type="accepted_step", outcome="succeeded", goal="program_open",
            occurred_at="2026-01-01T09:05:00Z", received_at="2026-01-01T09:05:00Z",
            session_id=f"sb{index}", screen="program", flow_id="flow",
        )
    repeater = "r" * 64
    insert(
        conn, event_id="repc", actor_alias=repeater, channel="telegram",
        entry_type="command", outcome="stepped", occurred_at="2026-01-01T06:30:00Z",
        received_at="2026-01-01T06:30:00Z",
    )
    for index in range(13):
        insert(
            conn, event_id=f"repo{index:02d}", actor_alias=repeater, channel="miniapp",
            entry_type="app_open", outcome="opened",
            occurred_at=f"2026-01-01T10:{index:02d}:00Z",
            received_at=f"2026-01-01T10:{index:02d}:00Z",
            session_id=f"sr{index}", screen="shell",
        )
    conn.commit()
    page_db = sqlite3.connect(path)
    page_db.row_factory = sqlite3.Row
    opened = open_product(
        page_db, telegram_id=tdr.STATS_MANAGER_ID, admin_ids=(),
        role=None, city=None, season=None, start="2026-01-01", end="2026-01-10",
    )
    assert opened.raw.base == 20
    assert opened.raw.reach.num == 15 and opened.raw.action_of_base.num == 14
    assert opened.raw.repeat_opens == 12 and opened.raw.repeat_open_people == 1
    assert opened.raw.new_opens == 27
    assert opened.public.action_of_base.num is None
    assert opened.public.repeat_opens is None and opened.public.new_opens is None
    page_db.close()
    client = tdr._client(tdr._cfg(path))
    tdr._login_as(client, tdr.STATS_MANAGER_ID)
    html = client.get("/product", params=PERIOD).text
    assert "15 / 20" in html
    assert "14 / 20" not in html
    assert "14 / 15" not in html
    assert "Открыли без полезного действия: —" in html
    assert "Повторно открывали: —" in html
    assert ">12<" not in html

    safe = tdr._use_tmp_db(tmp_path, "replica.db")
    tdr._seed(
        staff=[(tdr.STATS_MANAGER_ID, "city_lead", "spb")],
        settings={"event_city_enabled": "on", "event_season": "Форум'26", "event_name": "Форум"},
        cities=[("msk", "Москва", 0, 0), ("spb", "Санкт-Петербург", 1, 1)],
    )
    replica = _install(safe)
    from tests.test_product_access import _people
    _people(replica, 5)
    replica.commit()
    replica.close()
    safe_client = tdr._client(tdr._cfg(safe))
    tdr._login_as(safe_client, tdr.STATS_MANAGER_ID)
    safe_html = safe_client.get("/product", params=PERIOD).text
    assert "20 / 25" in safe_html
    assert "15 / 25" in safe_html
    assert "15 / 20" in safe_html
    assert "5 / 10" in safe_html
    assert 'data-count="5"' in safe_html
