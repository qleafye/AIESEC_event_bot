"""Город делегата на подписях даты, времени и места в строках экрана информации.

Город уже аргумент `info_lines`. Подпись времени читается через `ui_text` с этим
городом. Матрица зовёт `info_lines(code)` напрямую, без `_delegate_city`.
"""
import asyncio
import time
from pathlib import Path

from config import config
from database import db
import domain.cities as cities
from services.forum.event_info import info_lines
from tests._dbtpl import fast_init_db


DATE_KEY = "info_date_label_text"
PLACE_KEY = "info_place_label_text"
TIME_KEY = "info_time_label_text"
DATE = "12 марта"
PLACE = "Технопарк"
WHEN = "10:00"


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_info_lines_city_texts.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


def _tr(text):
    return text


def test_info_lines_labels_follow_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на подписях даты, времени и места."""
    assert cities.is_per_city(DATE_KEY) is True
    assert cities.is_per_city(PLACE_KEY) is True
    assert cities.is_per_city(TIME_KEY) is True

    src = Path("services/forum/event_info.py").read_text(encoding="utf-8")
    assert 'ui_text("info_date_label_text", code)' in src
    assert 'ui_text("info_place_label_text", code)' in src
    assert 'html.escape(tr(await ui_text("info_time_label_text", code)))' in src
    assert "html.escape(tr(await ui_text(" in src
    assert "ui_tr('info_time_label_text'" not in src
    assert "ui_tr('info_date_label_text'" not in src
    assert "ui_tr('info_place_label_text'" not in src
    assert "ui_text('info_time_label_text'" not in src
    menu = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    assert "info_date_label_text" not in menu
    assert "info_place_label_text" not in menu
    date_body = menu[menu.index("async def info_date"):menu.index("async def info_place")]
    assert 'html.escape(tr(await ui_text("info_time_label_text", code)))' in date_body
    assert "ui_tr('info_time_label_text'" not in date_body

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    dates = ("ОБЩДАТА", "СПБ<ДАТА>", "КАЗДАТА")
    places = ("ОБЩПЛОЩ", "СПБ<ПЛОЩ>", "КАЗПЛОЩ")
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(_set_fact("event_date", DATE))
        asyncio.run(_set_fact("event_place_name", PLACE))
        asyncio.run(_set_fact("event_time", ""))
        asyncio.run(_set_fact("forum_date", ""))
        asyncio.run(_set_phrase(DATE_KEY, *dates))
        asyncio.run(_set_phrase(PLACE_KEY, *places))
        asyncio.run(_set_phrase(TIME_KEY, "ОБЩВРЕМЯ", "СПБВРЕМЯ", "КАЗВРЕМЯ"))

        _check_both(dates, places)
        asyncio.run(db.set_setting(cities.per_city_key(DATE_KEY, "spb"), ""))
        _expect("spb", dates[0], _shown(places, "own"))
        asyncio.run(db.set_setting(cities.per_city_key(DATE_KEY, "spb"), dates[1]))
        asyncio.run(db.set_setting(cities.per_city_key(PLACE_KEY, "spb"), ""))
        _expect("spb", _shown(dates, "own"), places[0])
        asyncio.run(db.set_setting(cities.per_city_key(PLACE_KEY, "spb"), places[1]))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        _expect("spb", dates[0], places[0])
        asyncio.run(db.set_setting("event_city_enabled", "on"))

        asyncio.run(_set_fact("event_date", ""))
        lines = _call("spb")
        assert not any(line.startswith("🗓") for line in lines)
        assert f"📍 <b>{_shown(places, 'own')}:</b> {PLACE}" in lines
        assert _shown(dates, "own") not in "\n".join(lines)
        asyncio.run(_set_fact("event_date", DATE))

        asyncio.run(_set_fact("event_place_name", ""))
        lines = _call("spb")
        assert f"🗓 <b>{_shown(dates, 'own')}:</b> {DATE}" in lines
        assert not any(line.startswith("📍") for line in lines)
        assert _shown(places, "own") not in "\n".join(lines)
        asyncio.run(_set_fact("event_place_name", PLACE))

        asyncio.run(_set_fact("event_time", WHEN))
        times = ("ОБЩВРЕМЯ", "СПБВРЕМЯ", "КАЗВРЕМЯ")
        _check_time(times)
        asyncio.run(db.set_setting(cities.per_city_key(TIME_KEY, "spb"), ""))
        text = "\n".join(_expect_time("spb", times[0]))
        assert "СПБВРЕМЯ" not in text
        asyncio.run(db.set_setting(cities.per_city_key(TIME_KEY, "spb"), times[1]))
        asyncio.run(db.set_setting("event_city_enabled", "off"))
        text = "\n".join(_expect_time("spb", times[0]))
        assert "СПБВРЕМЯ" not in text
        asyncio.run(db.set_setting("event_city_enabled", "on"))
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _call(code):
    return asyncio.run(info_lines(code, _tr))


def _shown(triple, kind):
    raw = {"own": triple[1], "common": triple[0], "kzn": triple[2]}[kind]
    return raw.replace("<", "&lt;").replace(">", "&gt;")


def _cases():
    return (
        ("own", "spb"),
        ("common", "msk"),
        ("common", None),
        ("common", "*"),
        ("kzn", "kzn"),
    )


def _expect(code, date_label, place_label):
    lines = _call(code)
    assert f"🗓 <b>{date_label}:</b> {DATE}" in lines
    assert f"📍 <b>{place_label}:</b> {PLACE}" in lines


def _expect_time(code, label):
    lines = _call(code)
    assert f"⌚ <b>{label}:</b> {WHEN}" in lines
    return lines


def _check_time(triple):
    shown = {"own": _shown(triple, "own"), "common": triple[0], "kzn": triple[2]}
    for kind, code in _cases():
        text = "\n".join(_expect_time(code, shown[kind]))
        for other_kind, other in shown.items():
            if other_kind != kind:
                assert other not in text


def _check_both(dates, places):
    shown_date = {"own": _shown(dates, "own"), "common": dates[0], "kzn": dates[2]}
    shown_place = {"own": _shown(places, "own"), "common": places[0], "kzn": places[2]}
    for kind, code in _cases():
        _expect(code, shown_date[kind], shown_place[kind])
        text = "\n".join(_call(code))
        for other_kind, other in shown_date.items():
            if other_kind != kind:
                assert other not in text
        for other_kind, other in shown_place.items():
            if other_kind != kind:
                assert other not in text


async def _set_fact(key: str, value: str):
    await db.set_setting(key, value)
    for code in ("msk", "spb", "kzn"):
        await db.set_setting(cities.per_city_key(key, code), value)


async def _set_phrase(key: str, common: str, spb: str, kzn: str):
    await db.set_setting(key, common)
    await db.set_setting(cities.per_city_key(key, "spb"), spb)
    await db.set_setting(cities.per_city_key(key, "kzn"), kzn)
