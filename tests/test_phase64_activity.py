"""64-03: пять независимых вопросов активности сразу перед амбассадором.

Закрытый одиночный выбор, тумблер reg_q_<key> выключен и городской, текст вопроса
переопределяется, ответ — строка в своей колонке (Telegram, ВК и Mini App читают
один и тот же движок).
"""
from __future__ import annotations

import asyncio
import os

os.environ["BOT_TOKEN"] = "123456:unit_test"
os.environ["ADMIN_IDS"] = "[123456]"

import config
from tests._dbtpl import fast_init_db

import database.db as db
from domain.regform import engine as reg
from domain.regform.moderation_card import CARD_STEPS, DEFAULT_CARD_STEPS, answer_value
from domain.regform.options import (
    ACTIVITY_BREAK_OPTIONS,
    ACTIVITY_CHAT_OPTIONS,
    ACTIVITY_COUNT_OPTIONS,
    YES_NO_OPTIONS,
)
from domain.settings.schema import SETTINGS_SCHEMA
from handlers.states import Registration

KEYS = (
    "activity_org",
    "activity_forums",
    "activity_count",
    "activity_chat",
    "activity_break",
)
PROMPTS = {
    "activity_org": "Участвовали ли вы в организации мероприятий от университета?",
    "activity_forums": "Участвовали ли вы в форумах?",
    "activity_count": "Сколько мероприятий вы посетили за последние полгода?",
    "activity_chat": "Вас добавили в новый чат. Как вы обычно себя ведёте?",
    "activity_break": "На форуме появилась свободная минута. Что вы сделаете?",
}
SUMMARY = {
    "activity_org": "Организация мероприятий",
    "activity_forums": "Участие в форумах",
    "activity_count": "Мероприятия за полгода",
    "activity_chat": "Поведение в новом чате",
    "activity_break": "Свободная минута",
}
CSV_LABELS = (
    "Организация мероприятий",
    "Форумы",
    "Мероприятия за полгода",
    "Новый чат",
    "Свободная минута",
)


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "phase64_activity.db")
    fast_init_db()


def test_flow_sits_immediately_before_ambassador():
    steps = [step for step, _setting, _kind in reg.REG_FLOW]
    index = steps.index("ambassador")
    assert steps[index - 5:index] == list(KEYS)
    assert all(reg.REG_STEP_TYPES[key] == "text" for key in KEYS)
    assert all(reg.STEP_TO_COLUMN[key] == key for key in KEYS)
    assert all(key in reg.RECALLABLE_STEPS for key in KEYS)


def test_toggles_default_off_per_city_and_prompts_editable():
    for key in KEYS:
        toggle = SETTINGS_SCHEMA[f"reg_q_{key}"]
        assert toggle["type"] == "toggle"
        assert toggle["group"] == "reg_questions"
        assert toggle["default"] == "off"
        assert toggle["per_city"] is True
        assert reg.REG_DEFAULTS[f"reg_q_{key}"] == "off"
        prompt_key = SETTINGS_SCHEMA[f"reg_prompt_{key}"]
        assert prompt_key["group"] == "reg_prompts"
        assert prompt_key["type"] == "text"
        assert prompt_key["per_city"] is True
        assert prompt_key["default"] is None
        assert getattr(Registration, key)


def test_native_options_are_closed(tmp_path):
    _ready(tmp_path)

    async def lists():
        return {key: await reg.options(key) for key in KEYS}

    options = asyncio.run(lists())
    assert options["activity_org"] == YES_NO_OPTIONS
    assert options["activity_forums"] == YES_NO_OPTIONS
    assert options["activity_count"] == ACTIVITY_COUNT_OPTIONS == [
        "0", "1–2", "3–5", "6–10", "Более 10",
    ]
    assert options["activity_chat"] == ACTIVITY_CHAT_OPTIONS
    assert options["activity_break"] == ACTIVITY_BREAK_OPTIONS
    assert "Другое" not in {item for values in options.values() for item in values}

    accepted = {
        "activity_org": "Да",
        "activity_forums": "Нет",
        "activity_count": "6–10",
        "activity_chat": ACTIVITY_CHAT_OPTIONS[0],
        "activity_break": ACTIVITY_BREAK_OPTIONS[-1],
    }
    for key, choice in accepted.items():
        value, error = reg.validate_answer(key, choice)
        assert error is None and value == choice and isinstance(value, str)
    for key in KEYS:
        for junk in ("Другое", "не из списка", "Yes", True, ""):
            value, error = reg.validate_answer(key, junk)
            assert value is None and error
    hyphen = ACTIVITY_COUNT_OPTIONS[1].replace("–", "-")
    value, error = reg.validate_answer("activity_count", hyphen)
    assert value is None and error


def test_prompt_default_global_and_city_override(tmp_path):
    _ready(tmp_path)

    async def go():
        for key, text in PROMPTS.items():
            assert await reg.prompt(key, "full") == text
            assert await reg.prompt(key, "party_overnight", "spb") == text
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("reg_prompt_activity_org", "Общий вопрос об организации")
        await db.set_setting(
            "reg_prompt_activity_org__city__spb", "Питерский вопрос об организации",
        )
        return (
            await reg.prompt("activity_org", "full"),
            await reg.prompt("activity_org", "full", "spb"),
            await reg.prompt("activity_org", "short", "spb"),
        )

    general, city, short = asyncio.run(go())
    assert general == "Общий вопрос об организации"
    assert city == "Питерский вопрос об организации"
    assert short == "Общий вопрос об организации"


def test_enabled_only_when_on_and_directly_before_ambassador(tmp_path):
    _ready(tmp_path)
    data = {"participant_type": "full"}

    async def go():
        off = await reg.enabled_steps(data)
        await db.set_setting("reg_q_ambassador", "on")
        for key in KEYS:
            await db.set_setting(f"reg_q_{key}", "on")
        enabled = await reg.enabled_steps(data)
        await db.set_setting("reg_q_activity_org", "off")
        await db.set_setting("reg_q_activity_forums", "off")
        partial = await reg.enabled_steps(data)
        return off, enabled, partial

    off, enabled, partial = asyncio.run(go())
    assert all(key not in off for key in KEYS)
    index = enabled.index("ambassador")
    assert enabled[index - 5:index] == list(KEYS)
    partial_index = partial.index("ambassador")
    assert partial[partial_index - 3:partial_index] == [
        "activity_count", "activity_chat", "activity_break",
    ]


def test_summary_review_and_apply_keep_the_label():
    stored = {
        "activity_org": "Да",
        "activity_forums": "Нет",
        "activity_count": "0",
        "activity_chat": "Начинаю разговор",
        "activity_break": "Отдохну в стороне",
    }
    fields = dict(reg.summary_fields(stored))
    for key, label in SUMMARY.items():
        assert fields[label] == stored[key]
    hidden = dict(reg.summary_fields({}))
    assert all(label not in hidden for label in SUMMARY.values())
    edited = reg.apply_answer(stored, "activity_count", "Более 10")
    assert edited["activity_count"] == "Более 10"
    assert stored["activity_count"] == "0"
    assert not isinstance(edited["activity_org"], bool)


def test_step_spec_for_mini_app(tmp_path):
    _ready(tmp_path)

    async def go():
        return {key: await reg.step_spec(key, "full") for key in KEYS}

    specs = asyncio.run(go())
    for key in ("activity_org", "activity_forums"):
        assert specs[key]["type"] == "yesno"
        assert specs[key]["options"] == YES_NO_OPTIONS
    assert specs["activity_count"]["type"] == "choice-chips"
    assert specs["activity_count"]["options"] == ACTIVITY_COUNT_OPTIONS
    assert specs["activity_chat"]["options"] == ACTIVITY_CHAT_OPTIONS
    assert specs["activity_break"]["options"] == ACTIVITY_BREAK_OPTIONS
    for spec in specs.values():
        assert spec["other_allowed"] is False
        assert spec["skip_allowed"] is False
        assert spec["required"] is True
        assert spec["column"] == spec["key"]


def test_db_persists_and_csv_uses_labels(tmp_path):
    _ready(tmp_path)
    payload = {
        "telegram_id": 640301,
        "registration_date": "2026-12-20",
        "full_name": "Тест Активность",
        "activity_org": "Да",
        "activity_forums": "Нет",
        "activity_count": "3–5",
        "activity_chat": "Сначала читаю переписку",
        "activity_break": "Проведу время в телефоне",
    }

    async def go():
        await db.add_user(payload)
        row = await db.get_user(640301)
        headers, rows = await db.export_users_csv()
        return row, headers, rows

    row, headers, rows = asyncio.run(go())
    assert row is not None
    for key in KEYS:
        assert row[key] == payload[key]
    for label in CSV_LABELS:
        assert label in headers
    exported = rows[0][headers.index("Мероприятия за полгода")]
    assert exported == "3–5"


def test_moderation_prints_the_stored_word():
    for key in KEYS:
        assert key in CARD_STEPS
        assert key not in DEFAULT_CARD_STEPS
    user = {
        "activity_org": "Да",
        "activity_count": "-",
        "activity_chat": "Начинаю разговор",
    }
    assert answer_value(user, "activity_org") == "Да"
    assert answer_value(user, "activity_count") is None
    assert answer_value(user, "activity_chat") == "Начинаю разговор"


def test_telegram_receivers_are_registered():
    import handlers.reg.reg_extra_steps as extra

    assert extra._ACTIVITY_STEPS == set(KEYS)
    for key in KEYS:
        assert callable(getattr(extra, f"process_{key}"))
