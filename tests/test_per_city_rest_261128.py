"""Город на уже переведённых тумблере, числе и списке согласий рассылки.

Модуль городов включён. Город по умолчанию — не spb: иначе пустое поле
и чужой город можно спутать с переопределением города по умолчанию.
"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime

from config import config
from dashboard import chat_rating as rating
from database import db
import domain.cities as cities
from domain.regform.engine import broadcast_consent_entries, enabled_steps
from shared.chat_score import BURST_GAP_KEY
from tests._dbtpl import fast_init_db

_NOT_STUDYING = {"education_status": "Нет", "work_status": False}
_NOW = datetime(2026, 6, 15, 12, 0, 0)
_GENERAL_GAP = 90
_CITY_GAP = 30


def _ready(tmp_path, name: str) -> None:
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()
    assert cities.default_city_code() != "spb"
    assert "spb" in cities.city_codes()


def _other_city() -> str:
    return next(code for code in cities.city_codes() if code != "spb")


def _run(coro):
    return asyncio.run(coro)


def test_edu_conditional_follows_passed_city(tmp_path):
    """Пустое поле города равно общему. Чужой город с пустым полем видит общее.
    Выключенный модуль видит общее, даже если городская строка записана."""
    _ready(tmp_path, "edu_conditional.db")
    own, other = "spb", _other_city()

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("edu_conditional", "off")
        await db.set_setting(cities.per_city_key("edu_conditional", own), "")
        await db.set_setting(cities.per_city_key("edu_conditional", other), "")
        general = await enabled_steps(_NOT_STUDYING, None)
        assert "university" in general
        assert await enabled_steps(_NOT_STUDYING, own) == general
        assert await enabled_steps(_NOT_STUDYING, other) == general

        await db.set_setting(cities.per_city_key("edu_conditional", own), "on")
        own_steps = await enabled_steps(_NOT_STUDYING, own)
        assert "university" not in own_steps
        assert "course" not in own_steps
        assert await enabled_steps(_NOT_STUDYING, other) == general

        await db.set_setting("event_city_enabled", "off")
        assert await enabled_steps(_NOT_STUDYING, own) == general

    _run(scenario())


def _gap_the_page_uses(conn, city: str) -> int:
    """Пауза, которую страница рейтинга уже взяла лестницей города. Нового резолвера нет."""
    seen = {}
    real = rating.chat_score.weights_from_settings

    def spy(raw):
        weights, gap = real(raw)
        seen["gap"] = gap
        return weights, gap

    rating.chat_score.weights_from_settings = spy
    try:
        rating.chat_rating(
            conn,
            {"chat_id": -100261128, "city": city},
            period="all",
            admin_ids=(),
            now=_NOW,
            registered_only=False,
        )
    finally:
        rating.chat_score.weights_from_settings = real
    return seen["gap"]


def test_burst_gap_follows_city_ladder(tmp_path):
    """Пустое поле, чужой город и выключенный модуль видят общую паузу.
    Непустое поле видит город, который передали странице."""
    _ready(tmp_path, "burst_gap.db")
    own, other = "spb", _other_city()

    async def seed():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting(BURST_GAP_KEY, str(_GENERAL_GAP))
        await db.set_setting(cities.per_city_key(BURST_GAP_KEY, own), "")
        await db.set_setting(cities.per_city_key(BURST_GAP_KEY, other), "")

    _run(seed())
    conn = sqlite3.connect(config.DB_PATH)
    conn.isolation_level = None
    try:
        assert _gap_the_page_uses(conn, own) == _GENERAL_GAP
        assert _gap_the_page_uses(conn, other) == _GENERAL_GAP
        _run(db.set_setting(cities.per_city_key(BURST_GAP_KEY, own), str(_CITY_GAP)))
        assert _gap_the_page_uses(conn, own) == _CITY_GAP
        assert _gap_the_page_uses(conn, other) == _GENERAL_GAP
        _run(db.set_setting("event_city_enabled", "off"))
        assert _gap_the_page_uses(conn, own) == _GENERAL_GAP
    finally:
        conn.close()


def test_chat_formula_uses_chat_city_for_each_weight(tmp_path):
    _ready(tmp_path, "city_formula.db")
    keys = rating.chat_score.SETTING_KEYS
    own = "spb"
    _run(db.set_setting("event_city_enabled", "on"))
    for key in keys.values():
        _run(db.set_setting(key, "3"))
        _run(db.set_setting(cities.per_city_key(key, own), "7"))
    conn = sqlite3.connect(config.DB_PATH)
    try:
        def weights(city):
            return rating.chat_rating(conn, {"chat_id": -123, "city": city}, period="all",
                                      admin_ids=(), now=_NOW, registered_only=False)["weights"]

        assert weights(own) == dict.fromkeys(keys, 7)
        for city in (_other_city(), "*", None):
            assert all(value == 3 for value in weights(city).values())
        _run(db.set_setting(cities.per_city_key(keys["day_cap"], own), ""))
        assert weights(own)["day_cap"] == 3
        _run(db.set_setting("event_city_enabled", "off"))
        assert all(value == 3 for value in weights(own).values())
    finally:
        conn.close()


def test_broadcast_consent_lists_differ_by_city(tmp_path):
    """У двух городов списки могут различаться и рассылка поэтому не одна на всех."""
    _ready(tmp_path, "consent_broadcast.db")
    own, other = "spb", _other_city()
    general = [("Общее согласие", "shared")]

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("consent_broadcast_list", "Общее согласие|shared")
        await db.set_setting(
            cities.per_city_key("consent_broadcast_list", own),
            "Съёмка Петербурга|photo_spb",
        )
        await db.set_setting(
            cities.per_city_key("consent_broadcast_list", other),
            "Съёмка другого города|photo_other",
        )
        got_own = await broadcast_consent_entries(own)
        got_other = await broadcast_consent_entries(other)
        assert got_own == [("Съёмка Петербурга", "photo_spb")]
        assert got_other == [("Съёмка другого города", "photo_other")]
        assert got_own != got_other, (
            "у двух городов списки могут различаться и рассылка поэтому не одна на всех"
        )
        await db.set_setting(cities.per_city_key("consent_broadcast_list", own), "")
        assert await broadcast_consent_entries(own) == general
        assert await broadcast_consent_entries(None) == general

    _run(scenario())
