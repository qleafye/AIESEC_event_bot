"""Город анкеты на трёх текстах `_v2_texts_for`.

Подсказка единого написания, ссылка «Изменить» и сноска про чат. У этих ключей
нет другого чтения без города. Остальные тексты справочника в той же функции
остаются общими: их ещё читает чат.
"""
import asyncio
import time

from config import config
from database import db
import domain.cities as cities
from domain.regform.engine import _v2_texts_for
from tests._dbtpl import fast_init_db


FLAGGED = (
    "reg_lookup_normalized_note_text",
    "reg_repeatable_edit_action_text",
    "reg_repeatable_chat_parity_note_text",
)
STILL_GLOBAL = (
    "reg_form_pick_option_text",
    "reg_form_own_option_text",
    "reg_form_own_chip_text",
    "reg_lookup_hint_default_text",
    "reg_lookup_empty_title_text",
)


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_regform_v2_texts_city.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


def test_v2_lookup_and_repeatable_texts_follow_form_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль. Подстановка `{entity}` у общей подсказки остаётся после шаблона."""
    for key in FLAGGED:
        assert cities.is_per_city(key) is True, key
    for key in STILL_GLOBAL:
        assert cities.is_per_city(key) is False, key

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()

        shared = {
            "reg_lookup_normalized_note_text": "ОБЩАЯ НОРМА",
            "reg_repeatable_edit_action_text": "ОБЩЕЕ ИЗМЕНИТЬ",
            "reg_repeatable_chat_parity_note_text": "ОБЩАЯ СНОСКА",
            "reg_form_own_option_text": "ОБЩИЙ {entity}",
        }
        own = {
            "reg_lookup_normalized_note_text": "ГОРОД НОРМА",
            "reg_repeatable_edit_action_text": "ГОРОД ИЗМЕНИТЬ",
            "reg_repeatable_chat_parity_note_text": "ГОРОД СНОСКА",
        }
        disabled = {
            "reg_lookup_normalized_note_text": "ВЫКЛ НОРМА",
            "reg_repeatable_edit_action_text": "ВЫКЛ ИЗМЕНИТЬ",
            "reg_repeatable_chat_parity_note_text": "ВЫКЛ СНОСКА",
        }
        common = ("ОБЩАЯ НОРМА", "ОБЩЕЕ ИЗМЕНИТЬ", "ОБЩАЯ СНОСКА", "ОБЩИЙ ВУЗ")
        city_row = ("ГОРОД НОРМА", "ГОРОД ИЗМЕНИТЬ", "ГОРОД СНОСКА", "ОБЩИЙ ВУЗ")
        off_row = ("ВЫКЛ НОРМА", "ВЫКЛ ИЗМЕНИТЬ", "ВЫКЛ СНОСКА", "ОБЩИЙ ВУЗ")

        async def seed():
            await db.set_setting("event_city_enabled", "on")
            for key, value in shared.items():
                await db.set_setting(key, value)
            for key, value in own.items():
                await db.set_setting(cities.per_city_key(key, "msk"), value)
            for key, value in disabled.items():
                await db.set_setting(cities.per_city_key(key, "kzn"), value)
            await db.set_setting(
                cities.per_city_key("reg_form_own_option_text", "msk"), "ГОРОД {entity}",
            )

        asyncio.run(seed())
        assert _shown("msk") == city_row
        assert _shown("spb") == common
        assert _shown(None) == common
        assert _shown("*") == common
        assert _shown("kzn") == off_row

        async def clear_own():
            for key in FLAGGED:
                await db.set_setting(cities.per_city_key(key, "msk"), "")

        asyncio.run(clear_own())
        assert _shown("msk") == common

        async def restore_and_off():
            for key, value in own.items():
                await db.set_setting(cities.per_city_key(key, "msk"), value)
            await db.set_setting("event_city_enabled", "off")

        asyncio.run(restore_and_off())
        assert _shown("msk") == common
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _shown(city):
    async def load():
        lookup = await _v2_texts_for("lookup", "university", city)
        repeatable = await _v2_texts_for("repeatable", "mini_portfolio", city)
        return (
            lookup["normalized_note"],
            repeatable["edit_action"],
            repeatable["chat_parity_note"],
            lookup["own_option"],
        )

    return asyncio.run(load())
