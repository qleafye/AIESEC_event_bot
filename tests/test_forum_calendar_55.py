"""Файл календаря из даты форума. pytest-asyncio нет — корутины через asyncio.run."""
from __future__ import annotations

import asyncio
import inspect
import time
from pathlib import Path

from config import config
from database import db
import domain.cities as cities
from domain.settings.validation import validate_setting_value
from handlers.reg import reg_schema
from services.forum import calendar_file
from services.settings import reschedule
from tests._dbtpl import fast_init_db


def _run(coro):
    return asyncio.run(coro)


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "ics.db")
    config.ADMIN_IDS = [1]
    fast_init_db()


class _Bot:
    def __init__(self, *, fail=False):
        self.docs = []
        self.fail = fail

    async def send_message(self, chat_id, text, **kwargs):
        return None

    async def send_document(self, chat_id, document, **kwargs):
        if self.fail:
            raise RuntimeError("нет сети")
        self.docs.append((chat_id, document))

    async def send_photo(self, chat_id, photo, **kwargs):
        return None


def test_ics_skipped_without_forum_date(tmp_path):
    _ready(tmp_path)
    assert _run(calendar_file.calendar_for_city(None)) is None
    bot = _Bot()
    _run(calendar_file.send_forum_calendar(bot, 550501, None))
    assert bot.docs == []


def test_ics_uses_forum_date_city_without_guessing_end(tmp_path):
    _ready(tmp_path)
    _run(db.set_setting("forum_date", "15.10.2026"))
    _run(db.set_setting("forum_time", "10:00"))
    _run(db.set_setting("event_place_name", "Москва"))
    _run(db.set_setting("event_name", "Юлид"))
    built = _run(calendar_file.calendar_for_city(None))
    assert built is not None
    data, filename = built
    assert filename == "forum.ics"
    text = data.decode("utf-8")
    assert "DTSTART:20261015T070000Z" in text
    assert "DTEND" not in text
    assert "Москва" in text
    assert "Юлид" in text
    assert "\n" not in text.replace("\r\n", "")


def test_ics_end_time_same_day_when_manager_sets_it(tmp_path):
    _ready(tmp_path)
    _run(db.set_setting("forum_date", "15.10.2026"))
    _run(db.set_setting("forum_time", "10:00"))
    _run(db.set_setting("forum_end_time", "18:00"))
    _run(db.set_setting("forum_timezone", "Europe/Moscow"))
    data, _name = _run(calendar_file.calendar_for_city(None))
    assert "DTEND:20261015T150000Z" in data.decode("utf-8")


def test_ics_missing_date_does_not_break_approval(tmp_path):
    _ready(tmp_path)
    _run(db.add_user({
        "telegram_id": 550501,
        "full_name": "Анна",
        "registration_date": "2026-11-01 00:00:00",
    }))
    bot = _Bot(fail=True)
    err = _run(reg_schema.send_completion_and_bonus(bot, 550501, with_menu=False))
    assert err is None
    assert bot.docs == []


def test_ics_goes_out_with_approval_letter(tmp_path):
    _ready(tmp_path)
    _run(db.add_user({
        "telegram_id": 550501,
        "full_name": "Анна",
        "registration_date": "2026-11-01 00:00:00",
    }))
    _run(db.set_setting("forum_date", "15.10.2026"))
    _run(db.set_setting("event_place_name", "Москва"))
    bot = _Bot()
    err = _run(reg_schema.send_completion_and_bonus(bot, 550501, with_menu=False))
    assert err is None
    assert len(bot.docs) == 1
    assert bot.docs[0][0] == 550501
    text = bot.docs[0][1].data.decode("utf-8")
    assert "DTSTART;VALUE=DATE:20261015" in text
    assert "TRANSP:TRANSPARENT" in text and "DTEND" not in text


def test_approval_uses_city_time_and_preview_matches_attachment(tmp_path):
    from handlers.settings.admin_settings import _settings_edit_screen

    _ready(tmp_path)
    _run(db.set_setting("event_city_enabled", "on"))
    _run(db.set_setting("forum_date__city__spb", "12.03.2027"))
    _run(db.set_setting("event_time__city__spb", "13:00, начало регистрации с 12:00"))
    _run(db.set_setting("event_time__city__msk", "10:00–15:00"))
    _run(db.add_user({
        "telegram_id": 550502, "event_city": "spb", "full_name": "Тест",
        "registration_date": "2026-12-14 22:30:00",
    }))
    bot = _Bot()
    assert _run(reg_schema.send_completion_and_bonus(bot, 550502, with_menu=False)) is None
    text = bot.docs[0][1].data.decode()
    assert "DTSTART;VALUE=DATE:20270312" in text and "DTEND" not in text
    preview, _ = _run(_settings_edit_screen("event_time", "spb"))
    assert "только дата" in preview and "Начало в календаре" in preview

    _run(db.set_setting("event_time__city__spb", "12:30–20:00"))
    text = _run(calendar_file.calendar_for_city("spb"))[0].decode()
    assert "DTSTART;VALUE=DATE:20270312" in text and "DTEND" not in text
    _run(db.set_setting("forum_time__city__spb", "14:00"))
    _run(db.set_setting("forum_end_time__city__spb", "19:00"))
    _run(db.set_setting("forum_timezone__city__spb", "Asia/Yekaterinburg"))
    text = _run(calendar_file.calendar_for_city("spb"))[0].decode()
    assert "DTSTART:20270312T090000Z" in text and "DTEND:20270312T140000Z" in text
    preview, _ = _run(_settings_edit_screen("event_time", "spb"))
    assert "с 14:00 до 19:00" in preview
    assert _run(calendar_file.calendar_for_city("msk")) is None


def test_ics_does_not_guess_at_registration_times_or_reversed_intervals(tmp_path):
    _ready(tmp_path)
    _run(db.set_setting("forum_date", "12.03.2027"))
    for raw in ("Регистрация с 12:00", "12:00 или 13:00", "25:00–27:00", "уточняется"):
        _run(db.set_setting("event_time", raw))
        assert _run(calendar_file.calendar_hours(None)) == (None, None)
    for raw in ("с 9:30 до 19:00", "09:30 - 19:00", "9:30—19:00"):
        _run(db.set_setting("event_time", raw))
        text = _run(calendar_file.calendar_for_city(None))[0].decode()
        assert "DTSTART;VALUE=DATE:20270312" in text and "DTEND" not in text
    _run(db.set_setting("forum_time", "12:30"))
    _run(db.set_setting("forum_end_time", "08:00"))
    assert "DTEND" not in _run(calendar_file.calendar_for_city(None))[0].decode()
    _run(db.set_setting("event_time", "12:30"))
    _run(db.set_setting("forum_end_time", "20:00"))
    text = _run(calendar_file.calendar_for_city(None))[0].decode()
    assert "DTSTART:20270312T093000Z" in text and "DTEND:20270312T170000Z" in text


def test_forum_date_screen_mentions_ics_and_time_is_not_a_job_trigger():
    src = Path("handlers/forum/admin_forum_date.py").read_text(encoding="utf-8")
    assert "ics" in src
    assert "forum_time" in src and "forum_timezone" in src
    triggers = set().union(*(spec[1] for spec in reschedule._SPECS))
    assert "forum_time" not in triggers
    assert "forum_end_time" not in triggers
    assert "forum_timezone" not in triggers
    assert "city_tz_offset" in triggers


def test_forum_timezone_example_and_refusal():
    saved, err = validate_setting_value("forum_timezone", "Europe/Moscow")
    assert err is None and saved == "Europe/Moscow"
    saved, err = validate_setting_value("forum_timezone", "Нет такого")
    assert saved is None and "Europe/Moscow" in err and "Пришлите" in err
    saved, err = validate_setting_value("forum_time", "10:00")
    assert err is None and saved == "10:00"


PLACE = "event_place_name"
COMMON = "ОБЩПЛОЩ"
SPB_PLACE = "СПБПЛОЩ"
KZN_PLACE = "КАЗПЛОЩ"


def test_location_place_name_follows_city(tmp_path):
    """Название площадки в `_location`: свой город, чужой, пустое поле, отсутствие города,
    «все города», выключенный город и выключенный модуль. Подпись, если она непустая,
    по-прежнему возвращается раньше названия."""
    assert cities.is_per_city(PLACE) is True
    src = inspect.getsource(calendar_file._location)
    assert 'get_setting_typed_for_city("event_place_name", city_code)' in src
    assert 'get_setting_typed("event_place_name")' not in src
    assert 'get_setting_typed("event_name")' in src
    assert 'return name or "Форум"' in src
    assert "city_label" in src

    _ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        _run(db.set_setting("event_city_enabled", "on"))
        _run(_set_places())

        assert _run(calendar_file._location("spb")) == "СПб"
        assert _run(calendar_file._location("kzn")) == "Казань"
        assert SPB_PLACE not in _run(calendar_file._location("spb"))
        assert _run(calendar_file._location("*")) == cities.ALL_CITIES_LABEL

        for row in cities.CITIES:
            row["label"] = ""
        assert _run(calendar_file._location("spb")) == SPB_PLACE
        assert _run(calendar_file._location("msk")) == COMMON
        assert SPB_PLACE not in _run(calendar_file._location("msk"))
        _run(db.set_setting(cities.per_city_key(PLACE, "spb"), ""))
        assert _run(calendar_file._location("spb")) == COMMON
        assert SPB_PLACE not in _run(calendar_file._location("spb"))
        _run(db.set_setting(cities.per_city_key(PLACE, "spb"), SPB_PLACE))
        assert _run(calendar_file._location(None)) == COMMON
        assert _run(calendar_file._location("*")) == cities.ALL_CITIES_LABEL
        assert _run(cities.is_city_enabled("kzn")) is False
        assert _run(calendar_file._location("kzn")) == KZN_PLACE

        _run(db.set_setting("city_label__spb", "Питер"))
        _run(db.set_setting("event_city_enabled", "off"))
        assert _run(calendar_file._location("spb")) == COMMON
        assert "Питер" not in _run(calendar_file._location("spb"))
        assert SPB_PLACE not in _run(calendar_file._location("spb"))
        assert _run(calendar_file._location("kzn")) == COMMON
        assert _run(calendar_file._location(None)) == COMMON
        assert _run(calendar_file._location("*")) == COMMON

        _run(db.set_setting("event_city_enabled", "on"))
        assert _run(calendar_file._location("spb")) == "Питер"
        _run(db.set_setting("city_label__spb", ""))
        _run(db.set_setting(PLACE, ""))
        _run(db.set_setting(cities.per_city_key(PLACE, "spb"), ""))
        _run(db.set_setting("event_name", "Юлид"))
        assert _run(calendar_file._location("spb")) == "Юлид"
        _run(db.set_setting("event_name", ""))
        assert _run(calendar_file._location("spb")) == "Форум"
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


async def _set_places():
    await db.set_setting(PLACE, COMMON)
    await db.set_setting(cities.per_city_key(PLACE, "spb"), SPB_PLACE)
    await db.set_setting(cities.per_city_key(PLACE, "kzn"), KZN_PLACE)
