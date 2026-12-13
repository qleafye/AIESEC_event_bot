"""Сезон и дата начала в мастере первой настройки.

Отдельный шаг после текстов заявки. Видимая дата, дата начала и дата отсчёта
не смешиваются. Город проживания в анкете — не город мероприятия.
"""
from __future__ import annotations

from domain.settings.ops import EXCLUDED_KEYS, editable_keys
from domain.settings.schema import SETTINGS_SCHEMA

from miniapp.setup_wizard import STEPS, step_done

from tests.test_miniapp_routes import ADMIN_ID, _cfg, _client, _hdr, _standard_seed, _use_tmp_db

def _step(key: str):
    return next(s for s in STEPS if s.key == key)


def test_season_step_follows_texts_and_keeps_existing_order():
    keys = [s.key for s in STEPS]
    assert keys[0] == "event_type"
    assert keys[-1] == "readiness"
    assert keys[keys.index("texts_after") + 1] == "season"
    assert keys.index("event_cities") < keys.index("event_info")
    assert keys[-2] == "registration_close"
    assert _step("event_info").fields == (
        "event_name", "event_date", "event_time", "event_place_name", "event_place_address",
    )
    assert _step("menu").fields == (
        "menu_info", "menu_program", "menu_speakers", "menu_contacts",
        "menu_question", "menu_faq", "menu_referral", "menu_invites",
    )
    assert _step("texts_after").fields == ("reg_complete_text", "approve_text", "reject_text")


def test_season_fields_are_editable_in_miniapp_and_not_duplicated():
    step = _step("season")
    assert step.kind == "fields"
    assert step.fields == ("event_season", "forum_date")
    assert step.done_rule == "all"
    editable = set(editable_keys())
    for key in step.fields:
        assert key in SETTINGS_SCHEMA, key
        assert key in editable, key
        assert key not in EXCLUDED_KEYS, key
        owners = [s.key for s in STEPS if key in s.fields]
        assert owners == ["season"], owners
    assert step_done(step, {"event_season": True, "forum_date": True}) is True
    assert step_done(step, {"event_season": True, "forum_date": False}) is False
    assert step_done(step, {"event_season": False, "forum_date": True}) is False
    assert step_done(step, {"event_season": False, "forum_date": False}) is False


def test_setup_distinguishes_event_city_from_question_and_links_to_full_panel():
    assert "проживания" in _step("cities").hint
    assert _step("cities").fields == ("reg_q_city", "city_options")
    assert "/admin tools" in _step("readiness").hint
    assert "без даты закрытия уже принимает заявки" in _step("readiness").hint
    assert "контрольную регистрацию" in _step("reg_prompts").hint


def test_setup_api_returns_season_fields(tmp_path):
    db_path = _use_tmp_db(tmp_path, "setup_season_fields.db")
    _standard_seed()
    client = _client(_cfg(db_path))
    body = client.get("/app/api/admin/setup", headers=_hdr(ADMIN_ID))
    assert body.status_code == 200, body.text
    steps = body.json()["steps"]
    keys = [s["key"] for s in steps]
    assert keys[keys.index("texts_after") + 1] == "season"
    fields = next(s for s in steps if s["key"] == "season")["fields"]
    assert [item["base_key"] for item in fields] == ["event_season", "forum_date"]
    assert [item["type"] for item in fields] == ["text", "date_only"]

    listed = client.get("/app/api/admin/settings/all", headers=_hdr(ADMIN_ID))
    assert listed.status_code == 200, listed.text
    seen = set()
    for section in listed.json()["sections"]:
        for item in section["toggles"]:
            seen.add(item["key"])
            seen.add(item.get("base_key"))
        for group in section["groups"]:
            for item in group["items"]:
                seen.add(item["key"])
                seen.add(item.get("base_key"))
    assert {"event_season", "forum_date"} <= seen
