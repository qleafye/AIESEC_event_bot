"""Меню и версии: порог пяти людей, нули, ссылки и шаблон без встроенного скрипта."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from dashboard.product_menu import build_menu
from dashboard.product_scope import make_scope, read_frame
from tests.test_product_scope import insert, memory

ROOT = Path(__file__).resolve().parents[1]


def scope():
    return make_scope(
        viewer_cities=("spb",),
        requested_city="spb",
        role="participant",
        season="Форум'26",
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 20),
        as_of=date(2026, 1, 21),
    )


def _add(conn, event_id, alias, at, **kwargs):
    insert(conn, event_id=event_id, actor_alias=alias, occurred_at=at, received_at=at, **kwargs)


def _person(index: int) -> str:
    return f"{index:064x}"


def _shop(conn, index: int, version: str, succeed: bool, screen: str = "shop"):
    who = _person(index)
    flow = f"f{index}"
    stamp = f"2026-01-02T08:{index % 60:02d}:00Z"
    later = f"2026-01-02T08:{index % 60:02d}:04Z"
    _add(conn, f"E{index:010d}", who, stamp, channel="telegram", entry_type="button_shown",
         button="shop_open", screen=screen, goal=None, outcome="rendered", ui_version=version)
    _add(conn, f"P{index:010d}", who, stamp, channel="telegram", entry_type="button",
         button="shop_open", step="start", screen=screen, goal="shop", outcome="started",
         flow_id=flow, ui_version=version)
    _add(conn, f"T{index:010d}", who, later, channel="telegram", entry_type="button",
         button="shop_open", step="start", screen=screen, goal="shop", outcome="stepped",
         flow_id=flow, ui_version=version)
    if succeed:
        _add(conn, f"S{index:010d}", who, f"2026-01-02T09:{index % 60:02d}:00Z",
             channel="telegram", entry_type="server_result", step="submit", screen=screen,
             goal="shop", outcome="succeeded", flow_id=flow, ui_version=version)


def _render(report) -> str:
    env = Environment(
        loader=FileSystemLoader(str(ROOT / "dashboard" / "templates")),
        autoescape=select_autoescape(["html"]),
    )
    return env.get_template("_product_menu.html").render(menu_report=report)


def test_heatmap_versions_and_privacy():
    conn = memory()
    # 15 из 20 и 20 из 20 — разница +25 п.п. при группах не меньше пяти.
    for index in range(20):
        _shop(conn, index, "ui1", index < 15)
    for index in range(40, 60):
        _shop(conn, index, "ui2", True)
    for index in range(20, 23):
        who = _person(index)
        _add(conn, f"H{index:010d}", who, "2026-01-02T10:00:00Z",
             channel="telegram", entry_type="button_shown", button="approve", screen="shop",
             goal=None, outcome="rendered", ui_version="ui3")
        _add(conn, f"A{index:010d}", who, "2026-01-02T10:00:01Z",
             channel="telegram", entry_type="button", button="approve", step="start", screen="shop",
             goal="shop", outcome="started", flow_id=f"a{index}", ui_version="ui3")
    for index in range(30, 33):
        who = _person(index)
        _add(conn, f"R{index:010d}", who, "2026-01-03T10:00:00Z",
             channel="telegram", entry_type="button", button="nav_program", step="start",
             screen="program", goal="shop", outcome="started", flow_id=f"p{index}", ui_version="ui4")
    _add(conn, "Zshown0001", _person(0), "2026-01-02T11:00:00Z",
         channel="telegram", entry_type="button_shown", button="payment_skip", screen="shop",
         goal=None, outcome="rendered", ui_version="ui1")
    for index in range(10):
        _add(conn, f"Z{index:010d}", _person(index), "2026-01-02T11:00:00Z",
             channel="telegram", entry_type="button_shown", button="payment_skip", screen="shop",
             goal=None, outcome="rendered", ui_version="ui1")
    for index in range(90, 93):
        _add(conn, f"N{index:010d}", _person(index), "2026-01-02T12:00:00Z",
             channel="telegram", entry_type="button_shown", button="back", screen="shop",
             goal=None, outcome="rendered", ui_version="ui1")
    for index in range(6):
        _add(conn, f"C{index:010d}", _person(index), "2026-01-02T12:30:00Z",
             channel="telegram", entry_type="accepted_step", button="shop_open", step="submit",
             screen="shop", goal=None, outcome="stepped", ui_version="ui1")

    frame = read_frame(conn, scope())
    report = build_menu(frame, scope(), "shop", "telegram", {
        "goal": "shop",
        "channel": "telegram",
        "menu": "shop",
        "left": "ui1",
        "right": "ui2",
        "event": "<script>",
        "season": "Форум'26",
        "view": "menu",
    })
    html = _render(report)
    assert "Открыть магазин" in html
    assert "0 нажатий" in html
    assert "Пропустить оплату" in html
    assert "Недостаточно данных" in html
    assert "Одобрить" not in html
    assert "ui3" not in html
    assert "ui4" not in html
    assert "Программа" not in html
    assert "Повторный тап" in html
    assert "view=paths" in html
    assert "+25,0 п.п." in html
    assert "02.01.2026" in html
    assert "не причину" in html
    assert "<script>" not in html
    assert _person(0) not in html
    assert "f0" not in html
    shop = next(group for group in report.groups if group.code == "shop")
    hidden = next(cell for cell in shop.cells if cell.code == "back")
    assert hidden.state == "hidden"
    assert hidden.people is None
    assert hidden.version == ""
    opened = next(cell for cell in shop.cells if cell.code == "shop_open" and cell.version == "ui1")
    assert opened.state == "value"
    assert opened.presses == 40
    assert opened.people == 20
    assert all(cell.version != "ui3" for group in report.groups for cell in group.cells)
    assert all(choice.value != "ui3" for choice in report.left_choices + report.right_choices)
    zero = next(cell for cell in shop.cells if cell.code == "payment_skip")
    assert zero.state == "zero"
    assert zero.presses == 0
    assert report.comparison.ready
    assert report.comparison.left.eligible == 20
    assert report.comparison.left.converted == 15
    assert report.comparison.right.converted == 20
    assert report.comparison.right.numerator == 20
    assert report.comparison.right.denominator == 20
    assert report.comparison.points == "+25,0"
    assert report.comparison.left.period == "02.01.2026"
    assert report.comparison.right.period == "02.01.2026"


def test_rare_version_and_one_actor_many_successes():
    conn = memory()
    for index in range(12):
        _shop(conn, index, "lot1", True)
    for index in range(20, 32):
        _shop(conn, index, "one6", False)
    who = _person(20)
    for copy in range(6):
        flow = f"s{copy}"
        _add(conn, f"Q{copy:010d}", who, f"2026-01-03T08:0{copy}:00Z",
             channel="telegram", entry_type="button", button="shop_open", step="start",
             screen="shop", goal="shop", outcome="started", flow_id=flow, ui_version="one6")
        _add(conn, f"U{copy:010d}", who, f"2026-01-03T09:0{copy}:00Z",
             channel="telegram", entry_type="server_result", step="submit", screen="shop",
             goal="shop", outcome="succeeded", flow_id=flow, ui_version="one6")
    for index in range(3):
        _add(conn, f"V{index:010d}", _person(50 + index), "2026-01-02T10:00:00Z",
             channel="telegram", entry_type="button", button="approve", step="start",
             screen="shop", goal="shop", outcome="started", flow_id=f"v{index}", ui_version="rare")
    frame = read_frame(conn, scope())
    report = build_menu(frame, scope(), "shop", "telegram", {
        "goal": "shop", "channel": "telegram", "left": "lot1", "right": "one6", "view": "menu",
    })
    html = _render(report)
    assert "rare" not in html
    assert "left=rare" not in html
    assert all(choice.value != "rare" for choice in report.left_choices)
    side = report.comparison.right
    assert side.numerator is None
    assert side.converted is None
    assert side.attempts is None
    assert side.median_steps == "—"
    assert side.percent == "—"
    assert report.comparison.ready is False
    assert report.comparison.points is None


def test_channel_required_and_unknown_press_is_not_zero():
    conn = memory()
    for index in range(6):
        who = _person(index)
        _add(conn, f"B{index:010d}", who, "2026-01-02T08:00:00Z",
             channel="miniapp", entry_type="button", button="back", step="cancel",
             screen="https://secret.example/menu", goal="shop", outcome="cancelled",
             flow_id=f"b{index}", ui_version="ui9")
    frame = read_frame(conn, scope())
    report = build_menu(frame, scope(), "shop", None, {
        "left": "ui9",
        "right": "ui1",
        "channel": "all",
        "menu": "https://secret.example/menu",
    })
    html = _render(report)
    assert report.need_channel
    assert "один канал" in html
    assert "п.п." not in html
    assert "secret.example" not in html
    assert "channel=all" not in html
    other = next(group for group in report.groups if group.label == "Другое")
    cell = other.cells[0]
    assert cell.state == "unknown"
    assert cell.presses == 6
    assert "0 нажатий" not in cell.label
    paths = report.paths_href
    assert "view=paths" in paths
    assert "goal=shop" in paths
    assert "channel=" not in paths
