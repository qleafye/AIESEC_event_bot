"""Проверка двух маршрутов, выбора и смены города при заполнении."""
import asyncio

from database import db
from domain.cities import ALL_CITIES
from domain.regform.engine import city_gate, is_step_enabled_for_track, options
from handlers.settings import admin_setup_wizard as wizard
from tests.test_miniapp_routes import ADMIN_ID, _hdr, _set
from tests.test_miniapp_settings_batch import _batch, _raw
from tests.test_miniapp_setup_wizard_260915 import _setup, _step
from tests.test_setup_wizard_bot_261010 import ADMIN, _CB, _callbacks, _ready, _state


def _get(client, mode="city"):
    response = client.get("/app/api/admin/setup", params={"mode": mode}, headers=_hdr(ADMIN_ID))
    assert response.status_code == 200
    return response.json()


def _pick(client, code):
    response = client.post("/app/api/admin/settings/city", json={"code": code}, headers=_hdr(ADMIN_ID))
    assert response.status_code == 200 and response.json()["selected"] == code


def test_city_mode_never_offers_common_fields(tmp_path):
    client = _setup(tmp_path)
    _set("event_city_enabled", "off")
    assert _get(client)["steps"] == []
    assert _step(_get(client, "full"), "event_cities")["fields"][0]["key"] == "event_city_enabled"
    _set("event_city_enabled", "on")
    _pick(client, ALL_CITIES)
    assert _get(client)["steps"] == []
    assert not _step(_get(client, "full"), "registration_close")["fields"][0]["editable"]
    _pick(client, "spb")
    result = _get(client)
    assert result["city_header"]["selected"] == "spb"
    assert result["steps"] and all(field["key"].endswith("__city__spb")
                                   for step in result["steps"] for field in step["fields"])
    assert _step(result, "season")["fields"][0]["key"] == "forum_date__city__spb"
    assert _step(result, "registration_close")["fields"][0]["key"] == "city_reg_close_date__city__spb"
    assert result["steps"][-1]["key"] == "readiness"
    assert not ({"event_type", "botfather", "theme", "roles", "sheet", "event_cities"}
                & {step["key"] for step in result["steps"]})


def test_change_residence_options_keeps_event_city_and_sibling(tmp_path):
    client = _setup(tmp_path)
    _set("event_city_enabled", "on")
    _set("reg_q_city", "off")
    _pick(client, "spb")
    gate = asyncio.run(city_gate("spb"))
    step = _step(_get(client), "cities")
    assert "Enter" in step["fields"][1]["help"]
    assert "проживания" in step["hint"]
    changes = [("reg_q_city__city__spb", "on"), ("city_options__city__spb", "Казань;Уфа")]
    result = _batch(client, changes, base={k: None for k, _ in changes}, base_contract="local").json()
    assert result["errors"] == {} and len(result["saved"]) == 2
    assert asyncio.run(is_step_enabled_for_track("reg_q_city", "full", "spb"))
    assert not asyncio.run(is_step_enabled_for_track("reg_q_city", "full", "msk"))
    assert asyncio.run(options("city", "spb"))[:2] == ["Казань", "Уфа"]
    assert asyncio.run(city_gate("spb")) == gate
    _pick(client, "msk")
    sibling = _step(_get(client), "cities")["fields"]
    assert sibling[0]["value"] is False and sibling[1]["value"] == []
    assert _raw("city_options__city__msk") is None
    assert _raw("city_options") is None
    assert _raw("event_city_enabled") == "on"


def test_bot_city_picker_and_stale_buttons(tmp_path):
    _ready(tmp_path)
    run = asyncio.run
    run(db.set_setting("event_city_enabled", "on"))
    run(db.set_setting("event_type", "skillup"))
    run(db.set_setting(f"admin_city__{ADMIN}", ALL_CITIES))
    cb = _CB("setupw_city")
    run(wizard.setup_wizard_overview(cb))
    choices = _callbacks(cb.edited[-1][1])
    assert "setupw_pick:city:spb" in choices
    assert not any(key.startswith("setupw_s:") for key in choices)
    pick = _CB("setupw_pick:city:spb")
    run(wizard.setup_wizard_overview(pick))
    buttons = _callbacks(pick.edited[-1][1])
    keys = [b.split(":", 1)[1] for b in buttons if b.startswith("setupw_s:")]
    assert keys and not any(k.endswith(".event_type") for k in keys)
    for k in keys:
        text, kb = run(wizard.step_screen(k, ADMIN))
        assert all(len(cb.encode()) <= 64 for cb in _callbacks(kb))
        assert "setupw_city" in _callbacks(kb)
    info = next(k for k in keys if k.endswith(".event_info"))
    _, kb = run(wizard.step_screen(info, ADMIN))
    field = next(c for c in _callbacks(kb) if c.endswith(":event_time"))
    assert not any(c.endswith(":event_name") for c in _callbacks(kb))
    run(wizard.setup_wizard_overview(_CB("setupw_pick:city:msk")))
    old = _CB(field)
    run(wizard.setup_wizard_field(old, _state()))
    assert old.alerts and not old.edited
    assert run(wizard.step_screen(info, ADMIN)) is None
