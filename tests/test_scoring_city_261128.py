"""Город на автобалле заявки.

Модуль городов включён. Общий тумблер выключен. У СПб, не у города по умолчанию,
свой «вкл» и свой порог курса. Пустое поле другого города читает общее.
Пустой город заявки не становится Москвой. Сбой формулы не теряет заявку.
"""
from __future__ import annotations

import asyncio

from config import config
from database import db
from domain.cities import default_city_code, is_per_city, per_city_key
import domain.regform.engine as reg_engine
from services.registration import reg_finalize as rf
from tests._dbtpl import fast_init_db

_SCORE_KEYS = (
    "reg_scoring_enabled",
    "score_course_from",
    "score_experience_counts",
    "score_it_fields",
    "score_readiness_counts",
    "score_senior_statuses",
    "score_stack_from",
)


def _ready(tmp_path, name):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()


def _run(coro):
    return asyncio.run(coro)


async def _submit(uid: int, city):
    answers = {"full_name": f"Делегат {uid}", "course": "4", "event_city": city}
    draft = {
        "telegram_id": uid, "kind": "new", "answers": answers, "event_city": city,
    }
    result = await rf.finalize_data(uid, f"@u{uid}", draft)
    return result, await db.get_user(uid)


def test_seven_score_keys_are_per_city():
    for key in _SCORE_KEYS:
        assert is_per_city(key) is True, key
    assert default_city_code() != "spb"


def test_spb_threshold_and_empty_city_is_not_moscow(tmp_path):
    _ready(tmp_path, "scoring_city.db")

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("reg_scoring_enabled", "off")
        await db.set_setting("score_course_from", "3")
        await db.set_setting(per_city_key("reg_scoring_enabled", "spb"), "on")
        await db.set_setting(per_city_key("score_course_from", "spb"), "5")
        # Город по умолчанию включён со своим низким порогом: если пустой город
        # заявки тихо станет Москвой, курс 4 получит 2 балла. СПб с порогом 5 — 0.
        await db.set_setting(per_city_key("reg_scoring_enabled", "msk"), "on")
        await db.set_setting(per_city_key("score_course_from", "msk"), "1")
        await db.set_setting(per_city_key("reg_scoring_enabled", "tyumen"), "")
        spb = await _submit(136001, "spb")
        other = await _submit(136002, "tyumen")
        blank = await _submit(136003, "")
        rules_blank = await reg_engine.scoring_rules("")
        rules_none = await reg_engine.scoring_rules()
        return spb, other, blank, rules_blank, rules_none

    (spb_result, spb), (other_result, other), (blank_result, blank), rules_blank, rules_none = _run(scenario())
    assert spb_result["mode"] == "new"
    assert spb["event_city"] == "spb"
    assert spb["score"] == 0
    assert other_result["mode"] == "new"
    assert other["event_city"] == "tyumen"
    assert other.get("score") is None
    assert blank_result["mode"] == "new"
    assert blank is not None and blank["full_name"] == "Делегат 136003"
    assert (blank.get("event_city") or "") == ""
    assert blank.get("event_city") != "msk"
    assert blank.get("score") is None
    assert rules_blank["course_from"] == 3
    assert rules_none["course_from"] == 3


def test_compute_score_failure_keeps_application(tmp_path, monkeypatch):
    _ready(tmp_path, "scoring_city_boom.db")

    def boom(answers, rules):
        raise RuntimeError("score broke")

    monkeypatch.setattr(reg_engine, "compute_score", boom)

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("reg_scoring_enabled", "off")
        await db.set_setting(per_city_key("reg_scoring_enabled", "spb"), "on")
        result, user = await _submit(136004, "spb")
        return result, user

    result, user = _run(scenario())
    assert result["mode"] == "new"
    assert user is not None and user["full_name"] == "Делегат 136004"
    assert user.get("score") is None
