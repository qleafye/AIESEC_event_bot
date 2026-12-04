"""Машинная дата города важнее чужого свободного текста. Имя города без устаревшей даты."""
import asyncio
import time

from config import config
from database import db
import domain.cities as cities
from services.forum.event_info import _display_date, city_name_without_stale_date, info_lines
from tests._dbtpl import fast_init_db


def _tr(text):
    return text


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_event_info_dates.db")
    fast_init_db()


def test_configured_date_is_visible_with_its_year():
    machine = "12.09.2026"
    assert _display_date("уточняется", machine) == machine
    assert _display_date("12–13 сентября", machine) == "12–13 сентября 2026"
    assert _display_date("12.09", machine) == machine
    assert _display_date("12 сентября 2025", machine) == machine


def test_city_name_keeps_real_names_and_drops_only_stale_date():
    assert city_name_without_stale_date("Ростов-на-Дону", "15.11.2026") == "Ростов-на-Дону"
    assert city_name_without_stale_date("Санкт-Петербург", None) == "Санкт-Петербург"
    assert city_name_without_stale_date("Москва, 30-31 октября", None) == "Москва, 30-31 октября"
    assert city_name_without_stale_date("Москва, 30-31 октября", "30.10.2026") == "Москва, 30-31 октября"
    assert city_name_without_stale_date("Москва, 30-31 октября", "15.11.2026") == "Москва"


def test_machine_date_wins_conflict_text_stays_when_it_agrees(tmp_path):
    _ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва, 30-31 октября", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "Санкт-Петербург", "tab_base": "", "enabled": 1, "sort_order": 1},
        ])
        cities._cities_loaded_at = time.monotonic()

        async def seed():
            await db.set_setting("event_city_enabled", "on")
            await db.set_setting("event_place_name", "Технопарк")
            await db.set_setting(cities.per_city_key("event_date", "msk"), "3 октября")
            await db.set_setting(cities.per_city_key("forum_date", "msk"), "15.11.2026")
            await db.set_setting(cities.per_city_key("event_date", "spb"), "12–13 сентября 2026")
            await db.set_setting(cities.per_city_key("forum_date", "spb"), "12.09.2026")

        asyncio.run(seed())
        msk = asyncio.run(info_lines("msk", _tr))
        text = "\n".join(msk)
        assert "15.11.2026" in text
        assert "3 октября" not in text
        assert "🏙 <b>Город:</b> Москва" in text
        assert "30-31 октября" not in text

        spb = "\n".join(asyncio.run(info_lines("spb", _tr)))
        assert "12–13 сентября 2026" in spb
        assert "12.09.2026" not in spb
        assert "🏙 <b>Город:</b> Санкт-Петербург" in spb
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def test_text_date_used_when_city_has_no_machine_date(tmp_path):
    _ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва, 30-31 октября", "tab_base": "", "enabled": 1, "sort_order": 0},
        ])
        cities._cities_loaded_at = time.monotonic()

        async def seed():
            await db.set_setting("event_city_enabled", "on")
            await db.set_setting("event_place_name", "Технопарк")
            await db.set_setting(cities.per_city_key("event_date", "msk"), "3 октября")
            await db.set_setting(cities.per_city_key("forum_date", "msk"), "")

        asyncio.run(seed())
        text = "\n".join(asyncio.run(info_lines("msk", _tr)))
        assert "3 октября" in text
        assert "🏙 <b>Город:</b> Москва, 30-31 октября" in text
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded
