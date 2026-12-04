"""Город анкеты на текстах `step_spec`.

Счётчик выбранного, кнопка «нет резюме» и подписи пропуска. Другого чтения у
счётчика и подписей пропуска нет. «Нет резюме» публикует та же спека. Подстановка
`{max}` идёт после выбора шаблона, `{selected}` остаётся клиенту. «Выбери вариант»,
тексты ссылки, вопрос ветки «текстом» и остальные кнопки развилки остаются общими:
чат читает их без города.
"""
import asyncio
import time

from config import config
from database import db
import domain.cities as cities
from domain.regform.engine import step_spec
from tests._dbtpl import fast_init_db


FLAGGED = (
    "reg_multi_limit_counter_text",
    "reg_resume_fork_none_label",
    "reg_form_skip_cta_text",
    "reg_mini_portfolio_skip_label",
)
STILL_GLOBAL = (
    "reg_form_pick_option_text",
    "reg_resume_link_whitelist_hint_text",
    "reg_resume_link_other_hint_text",
    "reg_resume_link_invalid_text",
    "reg_resume_fork_text_prompt_text",
    "reg_resume_fork_file_label",
    "reg_resume_fork_link_label",
    "reg_resume_fork_text_label",
    "reg_multi_limit_error_text",
)


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_regform_step_spec_city.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


def test_step_spec_texts_follow_form_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль. Кнопка «файл» и вопрос «текстом» остаются общими."""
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
            "reg_multi_limit_counter_text": "ОБЩИЙ {selected} из {max}",
            "reg_resume_fork_none_label": "ОБЩЕЕ НЕТ",
            "reg_form_skip_cta_text": "ОБЩИЙ ПРОПУСК",
            "reg_mini_portfolio_skip_label": "ОБЩЕЕ ПОРТФОЛИО",
            "reg_resume_fork_file_label": "ОБЩИЙ ФАЙЛ",
            "reg_resume_fork_text_prompt_text": "ОБЩИЙ ВОПРОС",
        }
        own = {
            "reg_multi_limit_counter_text": "ГОРОД {selected} из {max}",
            "reg_resume_fork_none_label": "ГОРОД НЕТ",
            "reg_form_skip_cta_text": "ГОРОД ПРОПУСК",
            "reg_mini_portfolio_skip_label": "ГОРОД ПОРТФОЛИО",
        }
        disabled = {
            "reg_multi_limit_counter_text": "ВЫКЛ {selected} из {max}",
            "reg_resume_fork_none_label": "ВЫКЛ НЕТ",
            "reg_form_skip_cta_text": "ВЫКЛ ПРОПУСК",
            "reg_mini_portfolio_skip_label": "ВЫКЛ ПОРТФОЛИО",
        }
        common = (
            "ОБЩИЙ {selected} из 4",
            "ОБЩЕЕ НЕТ",
            "ОБЩИЙ ПРОПУСК",
            "ОБЩЕЕ ПОРТФОЛИО",
            "ОБЩИЙ ФАЙЛ",
            "ОБЩИЙ ВОПРОС",
        )
        city_row = (
            "ГОРОД {selected} из 4",
            "ГОРОД НЕТ",
            "ГОРОД ПРОПУСК",
            "ГОРОД ПОРТФОЛИО",
            "ОБЩИЙ ФАЙЛ",
            "ОБЩИЙ ВОПРОС",
        )
        off_row = (
            "ВЫКЛ {selected} из 4",
            "ВЫКЛ НЕТ",
            "ВЫКЛ ПРОПУСК",
            "ВЫКЛ ПОРТФОЛИО",
            "ОБЩИЙ ФАЙЛ",
            "ОБЩИЙ ВОПРОС",
        )

        async def seed():
            await db.set_setting("event_city_enabled", "on")
            await db.set_setting("reg_resume_mode", "fork")
            await db.set_setting("reg_multi_max_goal", "4")
            for key, value in shared.items():
                await db.set_setting(key, value)
            for key, value in own.items():
                await db.set_setting(cities.per_city_key(key, "msk"), value)
            for key, value in disabled.items():
                await db.set_setting(cities.per_city_key(key, "kzn"), value)
            await db.set_setting(
                cities.per_city_key("reg_resume_fork_file_label", "msk"), "ГОРОД ФАЙЛ",
            )
            await db.set_setting(
                cities.per_city_key("reg_resume_fork_text_prompt_text", "msk"), "ГОРОД ВОПРОС",
            )

        asyncio.run(seed())
        assert _shown("msk") == city_row
        assert _shown("spb") == common
        assert _shown(None) == common
        assert _shown("*") == common
        assert _shown("kzn") == off_row
        assert "{selected}" in _shown("msk")[0]
        assert "{max}" not in _shown("msk")[0]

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
        goal = await step_spec("goal", "full", city)
        resume = await step_spec("resume", "full", city)
        comments = await step_spec("comments", "full", city)
        portfolio = await step_spec("mini_portfolio", "full", city)
        none = next(item["label"] for item in resume["fork_options"] if item["code"] == "mini")
        file_label = next(item["label"] for item in resume["fork_options"] if item["code"] == "file")
        return (
            goal["limit_counter_text"],
            none,
            comments["skip_label"],
            portfolio["skip_label"],
            file_label,
            resume["fork_text_prompt"],
        )

    return asyncio.run(load())
