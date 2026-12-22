"""Один _walk на показ пары версий. Общего кэша попыток нет."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import dashboard.product_paths as paths
from dashboard.product import template_context
from dashboard.product_menu import build_menu
from dashboard.product_sankey import build_paths
from dashboard.product_scope import read_frame
from tests.test_product_versions import _person, _shop, scope
from tests.test_product_scope import insert, memory


def _spy(monkeypatch):
    seen = {"n": 0}
    real = paths._walk

    def wrapped(group, cutoff, goal, gaps):
        seen["n"] += 1
        return real(group, cutoff, goal, gaps)

    monkeypatch.setattr(paths, "_walk", wrapped)
    return seen


def _frame():
    conn = memory()
    for index in range(6):
        _shop(conn, index, "ui1", True)
    for index in range(10, 16):
        _shop(conn, index, "ui2", True)
    for index in range(2):
        who = _person(40 + index)
        _add = insert
        _add(
            conn, event_id=f"L{index:010d}", actor_alias=who, occurred_at="2026-01-02T10:00:00Z",
            received_at="2026-01-02T10:00:00Z", channel="telegram", entry_type="button",
            button="shop_open", step="start", screen="shop", goal="shop", outcome="started",
            flow_id=f"leak{index}", ui_version="leakv",
        )
    return read_frame(conn, scope())


def _page(frame, view: str):
    from dashboard.product import ProductPage

    return ProductPage(
        scope_role="participant",
        scope_cities=("spb",),
        scope_season="Форум'26",
        scope_event="",
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 20),
        frame=frame,
        health=frame.health,
        raw=SimpleNamespace(empty=False, method_version="pa66.1"),
        public=SimpleNamespace(base=12, small=False),
        query={"role": "participant", "view": view, "goal": "shop", "channel": "telegram"},
        cities=(),
        seasons=("Форум'26",),
        current_season="Форум'26",
        collected_from=None,
        registry_event=None,
        bound_city=None,
        scope=scope(),
    )


def test_menu_pair_walks_once_and_drops_small_version(monkeypatch):
    assert not hasattr(paths, "_ATTEMPT_CACHE")
    frame = _frame()
    seen = _spy(monkeypatch)
    report = build_menu(frame, scope(), "shop", "telegram", {
        "view": "menu", "goal": "shop", "channel": "telegram",
        "left": "ui1", "right": "leakv",
    })
    groups = seen["n"]
    assert groups > 0
    blob = " ".join(row.href for row in report.signals) + report.paths_href
    blob += " ".join(choice.href for choice in report.left_choices + report.right_choices)
    blob += " ".join(choice.href for choice in report.channel_choices)
    assert "leakv" not in blob
    assert "left=ui1" in blob
    assert "right=leakv" not in blob
    assert all(choice.value != "leakv" for choice in report.left_choices + report.right_choices)
    seen["n"] = 0
    ctx = template_context(_page(frame, "menu"), {}, params={
        "view": "menu", "goal": "shop", "channel": "telegram",
        "left": "ui1", "right": "ui2",
    })
    assert seen["n"] == groups
    assert ctx["links"]["menu"].count("left=ui1") == 1
    assert "right=ui2" in ctx["links"]["menu"]
    assert "leakv" not in ctx["links"]["menu"]
    seen["n"] = 0
    paths_view = build_paths(frame, scope(), "shop", "telegram", {"view": "paths", "goal": "shop"})
    assert seen["n"] == groups
    assert paths_view.state == "ready"
