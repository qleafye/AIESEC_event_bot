"""Городской текст одобрения вечеринки и автоприёма.

Пустое поле города — общий текст трека. Автоприём не подменяется текстом
«прошёл отбор». Системные ключи остаются общими.
"""
import asyncio

from config import config
from database import db
import domain.cities as cities
from handlers.reg.reg_schema import (
    DEFAULT_APPROVE_AUTO_TEXT,
    DEFAULT_APPROVE_TEXT,
    _approve_text_for,
)
from tests._dbtpl import fast_init_db

PARTY = "party_overnight"


def _db_ready(tmp_path, name):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()


def _put(key, value):
    asyncio.run(db.set_setting(key, value))


def _city(key, code, value):
    composed = cities.per_city_key(key, code)
    assert composed
    _put(composed, value)


def _text(participant_type, city, *, auto=False):
    return asyncio.run(
        _approve_text_for(participant_type, city, auto_approved=auto)
    )


def test_empty_city_party_field_equals_shared(tmp_path):
    _db_ready(tmp_path, "party_empty.db")
    _put("event_city_enabled", "on")
    own, other = cities.city_codes()[:2]
    _put("approve_text__party", "Общая вечеринка")
    _city("approve_text__party", own, "")
    assert _text(PARTY, own) == "Общая вечеринка"
    assert _text(PARTY, other) == "Общая вечеринка"


def test_city_party_text_is_seen_only_by_that_city(tmp_path):
    _db_ready(tmp_path, "party_own.db")
    _put("event_city_enabled", "on")
    own, other = cities.city_codes()[:2]
    _put("approve_text__party", "Общая вечеринка")
    _city("approve_text__party", own, "Вечеринка города")
    assert _text(PARTY, own) == "Вечеринка города"
    assert _text("party_noovernight", own) == "Вечеринка города"
    assert _text(PARTY, other) == "Общая вечеринка"
    assert _text("full", own) == DEFAULT_APPROVE_TEXT


def test_empty_party_falls_through_to_city_approve_then_standard(tmp_path):
    _db_ready(tmp_path, "party_fall.db")
    _put("event_city_enabled", "on")
    own, other = cities.city_codes()[:2]
    _put("approve_text", "Общее одобрение")
    _city("approve_text", own, "Одобрение города")
    assert _text(PARTY, own) == "Одобрение города"
    assert _text(PARTY, other) == "Общее одобрение"

    _put("approve_text", "")
    _city("approve_text", own, "")
    assert _text(PARTY, own) == DEFAULT_APPROVE_TEXT


def test_auto_city_text_and_empty_both_is_auto_standard(tmp_path):
    _db_ready(tmp_path, "auto.db")
    _put("event_city_enabled", "on")
    own, other = cities.city_codes()[:2]
    _put("approve_text", "Прошёл отбор")
    _put("approve_text__auto", "Общий автоприём")
    _city("approve_text__auto", own, "Автоприём города")
    assert _text("full", own, auto=True) == "Автоприём города"
    assert _text("full", other, auto=True) == "Общий автоприём"

    _put("approve_text__auto", "")
    _city("approve_text__auto", own, "")
    got = _text("full", own, auto=True)
    assert got == DEFAULT_APPROVE_AUTO_TEXT
    assert got != DEFAULT_APPROVE_TEXT
    assert got != "Прошёл отбор"


def test_none_star_and_module_off_return_shared(tmp_path):
    _db_ready(tmp_path, "shared.db")
    own = cities.city_codes()[0]
    _put("approve_text__party", "Общая вечеринка")
    _put("approve_text__auto", "Общий автоприём")
    _city("approve_text__party", own, "Вечеринка города")
    _city("approve_text__auto", own, "Автоприём города")

    assert _text(PARTY, own) == "Общая вечеринка"
    assert _text("full", own, auto=True) == "Общий автоприём"

    _put("event_city_enabled", "on")
    assert cities.ALL_CITIES == "*"
    assert _text(PARTY, None) == "Общая вечеринка"
    assert _text(PARTY, cities.ALL_CITIES) == "Общая вечеринка"
    assert _text("full", None, auto=True) == "Общий автоприём"
    assert _text("full", cities.ALL_CITIES, auto=True) == "Общий автоприём"


def test_system_keys_stay_global():
    for key in (
        "event_city_enabled",
        "shop_sheet_tab",
        "quiet_hours_enabled",
        "reject_rules_enabled",
        "event_name",
    ):
        assert cities.is_per_city(key) is False, key
    assert cities.is_per_city("approve_text__party") is True
    assert cities.is_per_city("approve_text__auto") is True
    assert cities.is_per_city("waitlist_delegate_text") is False
