"""Ссылка «Показать пути» фильтрует маршруты выбранным сигналом."""
from __future__ import annotations

import re

from dashboard.product_diagnostics import diagnose
from dashboard.product_menu import build_menu
from dashboard.product_paths import funnel
from dashboard.product_sankey import build_paths
from dashboard.product_scope import read_frame
from tests.test_product_access import PERIOD, _client
from tests.test_product_scope import insert, memory, scope


def _add(conn, event_id, alias, at, **kwargs):
    insert(conn, event_id=event_id, actor_alias=alias, occurred_at=at, received_at=at, **kwargs)


def _person(index: int, mark: str) -> str:
    return f"{index:02d}{mark}" + "s" * (62 - len(mark))


def _start(conn, index, mark, flow, at="2026-01-01T08:00:00Z", channel="telegram"):
    _add(
        conn, f"st{mark}{index:02d}", _person(index, mark), at,
        channel=channel, entry_type="button", button="start", step="start",
        goal="registration", outcome="started", flow_id=flow, screen="registration",
    )


def _success(conn, index, mark, flow, channel="telegram", at="2026-01-02T09:00:00Z"):
    _add(
        conn, f"ok{mark}{index:02d}", _person(index, mark), at,
        channel=channel, entry_type="server_result", step="submit",
        goal="registration", outcome="succeeded", flow_id=flow, screen="registration",
    )


def _cohort(conn):
    for index in range(5):
        _start(conn, index, "e", f"ex{index:02d}")
    for index in range(5):
        _start(conn, index, "k", f"ok{index:02d}", at="2026-01-02T08:00:00Z")
        _success(conn, index, "k", f"ok{index:02d}", at="2026-01-02T09:00:00Z")
    for index in range(5):
        flow = f"bad{index:02d}"
        _start(conn, index, "b", flow, at="2026-01-02T10:00:00Z")
        _add(
            conn, f"er{index:02d}", _person(index, "b"), "2026-01-02T10:05:00Z",
            channel="miniapp", entry_type="server_result", step="submit",
            goal="registration", outcome="failed", flow_id=flow, screen="form",
        )
        _success(conn, index, "b", flow, channel="miniapp", at="2026-01-02T10:20:00Z")
    _start(conn, 0, "w", "wrong-start", channel="miniapp")
    _add(
        conn, "wrongerr", _person(0, "w"), "2026-01-02T11:00:00Z",
        channel="telegram", entry_type="server_result", step="submit",
        goal="registration", outcome="failed", flow_id="wrong-start",
    )
    _add(
        conn, "orphan1", _person(0, "o"), "2026-01-03T08:00:00Z",
        channel="telegram", entry_type="server_result", step="submit",
        goal="registration", outcome="succeeded", flow_id="orphan-flow",
    )
    _add(
        conn, "other1", _person(0, "z"), "2026-01-03T09:00:00Z",
        channel="telegram", entry_type="button", button="shop_open", step="start",
        goal="shop", outcome="failed", flow_id="shop-flow",
    )


def _view(conn, signal=None, channel="telegram"):
    frame = read_frame(conn, scope())
    query = {
        "role": "participant", "city": "spb", "start": "2026-01-01", "end": "2026-01-10",
        "goal": "registration", "view": "paths", "channel": channel or "",
    }
    if signal is not None:
        query["signal"] = signal
    return build_paths(frame, scope(), "registration", channel, query)


def test_expiry_link_shows_only_expired_paths_and_keeps_successes_out():
    conn = memory()
    _cohort(conn)
    expired = _view(conn, "expiry")
    assert expired.people == 5
    assert expired.attempts == 5
    assert "Истечение окна" in expired.goal_label
    assert "Регистрация" in expired.goal_label
    shown = [route for route in expired.routes if route.people is not None]
    assert shown
    assert all(route.status_label == "Истекла" for route in shown)
    assert all("Отправка" not in route.sequence for route in shown)
    blob = " ".join(route.sequence + route.channels for route in shown)
    assert "ex00" not in blob and "orphan-flow" not in blob and "wrong-start" not in blob
    whole = _view(conn, None)
    assert whole.attempts == 15
    assert "Истечение" not in whole.goal_label


def test_cross_channel_failure_stays_on_telegram_start_and_drops_the_rest():
    conn = memory()
    _cohort(conn)
    counted = funnel(conn, scope(), "registration", start_channel="telegram")
    assert counted.orphan_successes == 1
    report = diagnose(conn, scope(), "registration", channel="telegram")
    error = next(item for item in report.signals if item.code == "error")
    assert error.attempts == 5
    assert error.people == 5
    expired = next(item for item in report.signals if item.code == "expiry")
    assert expired.attempts == 5
    view = _view(conn, "error")
    assert view.attempts == 5
    assert view.people == 5
    shown = [route for route in view.routes if route.people is not None]
    assert shown
    assert all("Mini App" in route.channels for route in shown)
    assert all(route.status_label != "Истекла" for route in shown)
    assert "wrong-start" not in repr(shown)
    assert "shop-flow" not in repr(shown)


def test_four_expired_people_stay_hidden():
    conn = memory()
    for index in range(4):
        _start(conn, index, "e", f"tiny{index}")
    view = _view(conn, "expiry")
    assert view.state == "small"
    assert view.people is None
    assert view.attempts is None
    assert view.routes == ()


def test_menu_links_differ_by_signal_and_keep_city_and_dates():
    conn = memory()
    _cohort(conn)
    frame = read_frame(conn, scope())
    menu = build_menu(frame, scope(), "registration", "telegram", {
        "goal": "registration", "channel": "telegram", "city": "spb",
        "start": "2026-01-01", "end": "2026-01-10", "view": "menu",
        "signal": "flow-secret",
    })
    hrefs = {row.code: row.href for row in menu.signals}
    assert "signal=expiry" in hrefs["expiry"]
    assert "signal=error" in hrefs["error"]
    assert hrefs["expiry"] != hrefs["error"]
    assert "city=spb" in hrefs["expiry"]
    assert "start=2026-01-01" in hrefs["expiry"] and "end=2026-01-10" in hrefs["expiry"]
    assert "flow-secret" not in hrefs["expiry"]
    assert "signal=" not in menu.paths_href
    assert "city=spb" in menu.paths_href


def test_disallowed_signal_is_dropped_and_paths_tab_clears_it(tmp_path, monkeypatch):
    client, _path = _client(tmp_path, monkeypatch)
    junk = client.get("/product", params={
        **PERIOD, "view": "paths", "city": "spb", "goal": "registration",
        "signal": "<script>flow-secret</script>",
    })
    assert junk.status_code == 200
    assert "flow-secret" not in junk.text
    assert "signal=" not in junk.text
    assert "city=spb" in junk.text and "start=2026-01-01" in junk.text
    kept = client.get("/product", params={
        **PERIOD, "view": "paths", "city": "spb", "goal": "registration", "signal": "expiry",
    })
    assert kept.status_code == 200
    assert "Истечение окна" in kept.text
    tab = re.search(r'href="([^"]*)"[^>]*>Пути к цели', kept.text)
    assert tab is not None
    assert "signal=" not in tab.group(1)
    assert "city=spb" in tab.group(1)
    assert "start=2026-01-01" in tab.group(1) and "end=2026-01-10" in tab.group(1)
