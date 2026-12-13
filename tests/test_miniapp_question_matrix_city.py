"""Вопросы анкеты в Mini App. Одна матрица для города и общих настроек."""

import asyncio

from domain.cities import ALL_CITIES, per_city_key
from domain.regform import engine
from tests.test_miniapp_routes import ADMIN_ID, _hdr, _set
from tests.test_miniapp_settings_batch import _batch
from tests.test_web_settings_parity import (
    SETTINGS_MANAGER_SPB,
    _all,
    _raw,
    _reg_questions_group,
    _setup,
)

TRACKS = {"full": "full", "party": "party_overnight", "short": "short"}


def _pick(client, code):
    response = client.post("/app/api/admin/settings/city", headers=_hdr(ADMIN_ID), json={"code": code})
    assert response.status_code == 200 and response.json()["selected"] == code


def _questions(client, user=ADMIN_ID):
    response = _all(client, user)
    assert response.status_code == 200
    group = _reg_questions_group(response.json())
    rows = group["matrix"]["rows"]
    assert {row["full"]["key"] for row in rows} == {item["key"] for item in group["items"]}
    return {row["step_key"]: row for row in rows}


def _target(key, track, city):
    tracked = key if track == "full" else f"{key}__{track}"
    return per_city_key(tracked, city) if city else tracked


def test_city_matrix_matches_actual_questionnaire_for_all_tracks(tmp_path):
    client = _setup(tmp_path)
    _set("event_city_enabled", "on")
    _set("reg_q_age", "on")
    _set("reg_q_age__short", "on")
    _set("reg_q_age__city__spb", "off")
    _set("reg_q_city__party", "off")
    _set("reg_q_city__party__city__spb", "on")

    for city in ("spb", "msk", ALL_CITIES):
        _pick(client, city)
        rows = _questions(client)
        target_city = None if city == ALL_CITIES else city

        async def verify():
            for step, base, *_ in engine.REG_FLOW:
                for column, participant in TRACKS.items():
                    cell = rows[step][column]
                    assert cell["key"] == _target(base, column, target_city)
                    value = await engine.is_step_enabled_for_track(base, participant, target_city)
                    assert cell["value"] == ("on" if value else "off"), (city, step, column)
        asyncio.run(verify())
        if city == "spb":
            assert rows["age"]["party"]["is_inherited"]
            assert rows["age"]["short"]["is_inherited"]
            assert not rows["city"]["party"]["is_inherited"]


def test_manager_saves_thirty_answers_locally_and_reopens(tmp_path):
    client = _setup(tmp_path)
    _set("event_city_enabled", "on")
    user = SETTINGS_MANAGER_SPB
    rows = _questions(client, user)
    changes = []
    for row in list(rows.values())[:10]:
        for track in TRACKS:
            cell = row[track]
            key = cell["key"]
            assert key.endswith("__city__spb")
            changes.append((key, "off" if cell["value"] == "on" else "on"))
    assert len(changes) == 30
    before = {key: None for key, _value in changes}
    response = _batch(client, changes, user=user, base=before, base_contract="local")
    assert response.status_code == 200
    body = response.json()
    assert body["errors"] == {} and not body["stale"] and not body["needs_confirm"]
    assert set(body["saved"]) == set(before)
    after = _questions(client, user)
    cells = {row[t]["key"]: row[t]["value"] for row in after.values() for t in TRACKS}
    for key, value in changes:
        assert cells[key] == _raw(key) == value
        common = key.split("__city__")[0]
        assert _raw(common) is None
        assert _raw(per_city_key(common, "msk")) is None


def test_concurrent_city_edit_blocks_entire_question_batch(tmp_path):
    client = _setup(tmp_path)
    _set("event_city_enabled", "on")
    _set("reg_q_age__short", "on")
    _pick(client, "spb")
    row = _questions(client)["age"]
    short, full = row["short"]["key"], row["full"]["key"]
    assert row["short"]["value"] == "on" and row["short"]["is_inherited"]
    _set(short, "on")
    response = _batch(client, [(short, "off"), (full, "off")],
                      base={short: None, full: None}, base_contract="local").json()
    assert response["saved"] == []
    assert [item["key"] for item in response["stale"]] == [short]
    assert _raw(full) is None and _raw(short) == "on"


def test_real_registration_follows_city_question_switch(tmp_path):
    client = _setup(tmp_path)
    _set("event_city_enabled", "on")
    _set("reg_q_age", "off")
    _pick(client, "spb")
    key = _questions(client)["age"]["full"]["key"]

    def asks_age(code):
        return "age" in asyncio.run(engine.enabled_steps({"participant_type": "full"}, code))

    assert not asks_age("spb") and not asks_age("msk")
    saved = _batch(client, [(key, "on")], base={key: None}, base_contract="local").json()
    assert saved["saved"] == [key] and not saved["stale"]
    assert asks_age("spb") and not asks_age("msk")
    assert _questions(client)["age"]["full"]["value"] == "on"
    _pick(client, "msk")
    assert _questions(client)["age"]["full"]["value"] == "off"
