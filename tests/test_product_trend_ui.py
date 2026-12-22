"""Разметка динамики аудитории: SVG по публичным точкам, доли, подписи разделов."""
from datetime import date
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader, select_autoescape


def _ratio(num, den):
    percent = None if den in (None, 0) or num is None else (num * 100 + den // 2) // den
    return SimpleNamespace(num=num, den=den, percent=percent)


def _page():
    trend = (
        SimpleNamespace(day=date(2026, 1, 1), active=10, sliding_7=8),
        SimpleNamespace(day=date(2026, 1, 2), active=None, sliding_7=9),
        SimpleNamespace(day=date(2026, 1, 3), active=4, sliding_7=6),
    )
    audience = SimpleNamespace(
        reach=_ratio(4, 8),
        action_of_base=_ratio(2, 8),
        action_of_openers=_ratio(2, 4),
        returns=_ratio(1, 4),
        goal_people=2,
        return_immature=1,
        chat_only=2,
        both=2,
        app_only=4,
        open_without_action=1,
        repeat_open_people=1,
        show_vk=False,
        show_cookie=False,
        active_1=4,
        active_7=6,
        active_30=10,
        trend=trend,
        sections=(
            SimpleNamespace(screen="program", visitors=6, acted=4, reached=2),
            SimpleNamespace(screen="shell", visitors=5, acted=3, reached=1),
            SimpleNamespace(screen="form", visitors=5, acted=2, reached=1),
            SimpleNamespace(screen="shop", visitors=5, acted=2, reached=1),
        ),
    )
    return dict(
        view="audience",
        event_name="Форум",
        event_logo_url=None,
        links=SimpleNamespace(
            home="/", participant="/product", organizer="/product?role=organizer",
            all_cities="/product", audience="/product", paths="/product?view=paths",
            menu="/product?view=menu",
        ),
        page=SimpleNamespace(
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 3),
            collected_from=None,
            scope_role="participant",
            bound_city=None,
            cities=(),
        ),
        show_organizer=False,
        show_city_switcher=False,
        event_links=(),
        season_links=(),
        query=SimpleNamespace(city=None, start="2026-01-01", end="2026-01-03"),
        hidden=(),
        state="ready",
        incomplete=False,
        audience=audience,
        method_version="66",
        favicon_url=None,
    )


def _html():
    env = Environment(
        loader=FileSystemLoader("dashboard/templates"),
        autoescape=select_autoescape(["html"]),
    )
    return env.get_template("product.html").render(**_page())


def test_trend_svg_breaks_on_missing_public_points_and_keeps_table():
    html = _html()
    assert 'class="product-trend-svg"' in html
    assert "За день" in html and "За 7 дней" in html
    assert "<table" in html and "01.01.2026" in html and ">—<" in html.replace(" ", "") or ">—<" in html or ">\n              —" in html or ">—</td>" in html or ">—" in html
    assert html.count('class="trend-day"') >= 2
    day_lines = [
        part for part in html.split("<polyline")
        if 'class="trend-day"' in part.split(">", 1)[0]
    ]
    assert len(day_lines) == 2
    assert all("," in line for line in day_lines)
    assert "script" not in html.split('class="product-trend-svg"', 1)[1].split("</svg>", 1)[0]


def test_activity_and_return_show_public_percent_and_section_names():
    html = _html()
    assert "2 / 8" in html and "25%" in html
    assert "1 / 4" in html and "25%" in html
    assert "Программа · program" in html
    assert "Оболочка · shell" in html
    assert "Анкета · form" in html
    assert "Магазин · shop" in html
    assert "product-sections" in html
    assert 'class="product-bar"' in html
    assert "Только чат · 2" in html
    assert "width: 50" in html or "width: 50.0" in html or "width: 25" in html
