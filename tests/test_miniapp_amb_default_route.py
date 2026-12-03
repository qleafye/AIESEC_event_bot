"""Пустой visibleNav не должен отрезать standalone moderate_amb от #/hub.

form_first по-прежнему раньше хаба. Человек без этой капы и без пунктов меню
остаётся на #/. Раскладки A/B этот обход не получают.
"""
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "miniapp" / "static" / "js" / "app.js"


def _home_hash() -> str:
    text = APP.read_text(encoding="utf-8")
    start = text.index("function homeHash()")
    end = text.index("\nfunction ", start + 1)
    return text[start:end]


def test_empty_nav_standalone_moderate_amb_reaches_hub():
    body = _home_hash()
    hub = body.split('if (NAV_LAYOUT === "hub")', 1)[1]
    other = hub.split("return items.length ? items[0].hash", 1)[0]
    form_at = other.index("me.form_first")
    items_at = other.index("if (items.length) return \"#/hub\"")
    amb_at = other.index('caps.includes("moderate_amb")')
    deny_at = other.rindex('return "#/"')
    assert form_at < items_at < amb_at < deny_at
    assert "moderate_amb" not in body.split('if (NAV_LAYOUT === "hub")', 1)[0]
    tail = body[body.rindex("return items"):].strip()
    assert tail.startswith('return items.length ? items[0].hash : "#/";')
