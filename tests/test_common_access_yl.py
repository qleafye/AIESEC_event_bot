"""Показанные права общих и городских полей совпадают с правом записи."""
import asyncio

import pytest

from config import config
from database import db
from domain import cities
from domain.access.assignments import Assignment
from domain.cities import per_city_key
from domain.settings.ops import CITIES_OFF_TEXT, FOREIGN_CITY_TEXT
from tests.test_miniapp_routes import _cfg, _client, _hdr, _seed, _set
from tests.test_miniapp_settings_batch import _raw
from tests.test_miniapp_settings_city_inherit_base_d006 import _all, _item, _select
from tests.test_miniapp_settings_perf_260917 import MAX_CONNECTS_PER_REQUEST, _ConnectCounter
from tests.test_staff_assignments_phase63 import ADMIN, USER, change, roster


LOCAL = USER + 1
LEGACY = USER + 2
OWNER = USER + 3
VALUES = {"pending_notify_mode": "instant", "payment_deadline": "25.04.2099 18:00"}
ORIGINAL = {"pending_notify_mode": "batched", "payment_deadline": "21.04.2099 10:00"}
API = "/app/api/admin/settings"


@pytest.fixture
def client(roster, monkeypatch, request):
    monkeypatch.setattr(config, "EVENT_CITIES", "spb|Петербург|СПб;msk|Москва|Мск")
    previous_cities = cities.all_cities()
    request.addfinalizer(lambda: cities.set_cities_for_test(previous_cities))
    asyncio.run(cities.seed_cities_if_empty())
    asyncio.run(cities.reload_cities())
    _seed(staff=[(LEGACY, "reg_manager", "spb")], settings={
        **ORIGINAL, "miniapp_enabled": "on", "event_city_enabled": "on",
        "role_caps_reg_manager": "moderate_reg;settings",
    })
    asyncio.run(db.migrate_staff_assignments())
    change(USER, Assignment("reg_manager", "*"))
    change(LOCAL, Assignment("reg_manager", "spb"))
    change(OWNER, Assignment("owner", "*"))
    with _client(_cfg(roster, admin_ids=(ADMIN,))) as client:
        yield client


def _write(client, uid, version, changes):
    return client.post(API + "/batch", headers=_hdr(uid), json={
        "assignment_version": version,
        "changes": [{"key": k, "value": v} for k, v in changes.items()],
    })


def _setup_field(client, uid, base):
    resp = client.get("/app/api/admin/setup", headers=_hdr(uid))
    assert resp.status_code == 200, resp.text
    return next(f for step in resp.json()["steps"] for f in step["fields"] if f["base_key"] == base)


def _party_age_key(screen):
    matrix = next(g["matrix"] for s in screen["sections"] for g in s["groups"] if g["token"] == "reg_questions")
    return next(row["party"]["key"] for row in matrix["rows"] if row["step_key"] == "age")


def test_global_assignment_without_common_switches_between_global_and_local(client):
    _set("event_city_enabled", "off")
    with _ConnectCounter() as connections:
        screen = _all(client, USER)
    assert connections.n <= MAX_CONNECTS_PER_REQUEST
    version = screen["assignment_version"]
    assert version and screen["city_header"] is None
    for key, value in VALUES.items():
        denied = _write(client, USER, version, {key: value})
        assert denied.status_code == 403 and denied.json()["reason"] == "common_denied"
        assert _raw(key) == ORIGINAL[key]
    key = per_city_key("payment_deadline", "spb")
    closed = _write(client, USER, version, {key: VALUES["payment_deadline"]})
    assert closed.status_code == 200 and closed.json()["errors"] == {key: CITIES_OFF_TEXT}
    assert closed.json()["saved"] == [] and _raw(key) is None
    track = _party_age_key(screen)
    assert track == "reg_q_age__party"
    denied = _write(client, USER, version, {track: "off"})
    assert denied.status_code == 403 and denied.json()["reason"] == "common_denied"
    assert _raw(track) is None
    assert all(_item(screen, key)["editable"] is False for key in VALUES)
    assert _setup_field(client, USER, "event_city_enabled")["editable"] is False

    _set("event_city_enabled", "on")
    header = _select(client, "spb", USER)
    assert {city["code"] for city in header["cities"]} == {"spb", "msk"}
    assert not header["can_select_all"]
    screen = _all(client, USER)
    local_values = {per_city_key(k, "spb"): v for k, v in VALUES.items()}
    assert all(_item(screen, k)["editable"] is True for k in local_values)
    city_track = _party_age_key(screen)
    assert city_track == per_city_key(track, "spb")
    local_values[city_track] = "off"
    assert _setup_field(client, USER, "event_city_enabled")["editable"] is False
    stale = _write(client, USER, version, local_values)
    assert stale.status_code == 409 and stale.json()["reason"] == "assignment_changed"
    saved = _write(client, USER, screen["assignment_version"], local_values)
    assert saved.status_code == 200 and saved.json()["saved"] == list(local_values)
    assert _raw(city_track) == "off" and _raw(track) is None
    reopened = _all(client, USER)
    for k, value in VALUES.items():
        local_key = per_city_key(k, "spb")
        assert _item(reopened, local_key)["local_raw"] == _raw(local_key) == value
        assert _raw(k) == ORIGINAL[k] and _raw(per_city_key(k, "msk")) is None
    _set("event_city_enabled", "off")
    reopened = _all(client, USER)
    assert all(_item(reopened, k)["raw"] == ORIGINAL[k] for k in VALUES)
    assert not any(_item(reopened, k)["editable"] for k in VALUES)


@pytest.mark.parametrize("uid", [ADMIN, OWNER, LEGACY], ids=["superadmin", "owner", "legacy_bound"])
def test_editable_global_values_can_be_saved_with_cities_off(client, uid):
    _set("event_city_enabled", "off")
    screen = _all(client, uid)
    assert all(_item(screen, k)["editable"] is True for k in VALUES)
    assert _setup_field(client, uid, "event_city_enabled")["editable"] is True
    saved = _write(client, uid, screen["assignment_version"], VALUES)
    assert saved.status_code == 200 and saved.json()["saved"] == list(VALUES)
    reopened = _all(client, uid)
    assert all(_item(reopened, k)["raw"] == _raw(k) == value for k, value in VALUES.items())


def test_common_right_is_reread_when_cities_are_enabled(client):
    screen = _all(client, USER)
    assert screen["city_header"]["selected"] == "*"
    assert not any(_item(screen, k)["editable"] for k in VALUES)
    _set("role_caps_reg_manager", "moderate_reg;settings;common")
    current = _all(client, USER)
    assert current["assignment_version"] != screen["assignment_version"]
    assert current["city_header"]["can_select_all"]
    assert all(_item(current, k)["editable"] for k in VALUES)
    assert all(g["token"] != "amb" for s in current["sections"] for g in s["groups"])
    hidden = "ambassador_referral_coins"
    previous = _raw(hidden)
    blocked = _write(client, USER, current["assignment_version"], {hidden: "7"})
    assert blocked.status_code == 403 and blocked.json()["reason"] == "not_editable"
    assert _raw(hidden) == previous
    field = _setup_field(client, USER, "event_city_enabled")
    assert field["editable"] is True
    unversioned = client.post(API + "/batch", headers=_hdr(USER), json={
        "changes": [{"key": field["key"], "value": "off"}],
        "base": {field["key"]: field["local_raw"]}, "confirm": [], "base_contract": "local",
    })
    assert unversioned.status_code == 409 and unversioned.json()["reason"] == "assignment_changed"
    assert _raw("event_city_enabled") == "on"
    saved = _write(client, USER, current["assignment_version"], VALUES)
    assert saved.status_code == 200 and saved.json()["saved"] == list(VALUES)
    assert all(_raw(k) == v for k, v in VALUES.items())


@pytest.mark.parametrize("uid", [LEGACY, LOCAL], ids=["legacy_bound", "scoped_bound"])
def test_city_assignment_writes_only_its_city(client, uid):
    screen = _all(client, uid)
    header = screen["city_header"]
    assert header["selected"] == "spb" and not header["can_select_all"]
    assert [city["code"] for city in header["cities"]] == ["spb"]
    version = screen["assignment_version"]
    for k in VALUES:
        assert _item(screen, per_city_key(k, "spb"))["editable"] is True
    key = per_city_key("payment_deadline", "msk")
    foreign = _write(client, uid, version, {key: VALUES["payment_deadline"]})
    assert foreign.status_code == 200 and foreign.json()["errors"] == {key: FOREIGN_CITY_TEXT}
    assert foreign.json()["saved"] == [] and _raw(key) is None
    local_values = {per_city_key(k, "spb"): v for k, v in VALUES.items()}
    saved = _write(client, uid, version, local_values)
    assert saved.status_code == 200 and saved.json()["saved"] == list(local_values)
    for k, value in VALUES.items():
        assert _raw(per_city_key(k, "spb")) == value and _raw(k) == ORIGINAL[k]


def test_lost_scope_and_closed_section_remain_closed(client):
    screen = _all(client, LOCAL)
    _set("event_city_enabled", "off")
    assert client.get(API + "/all", headers=_hdr(LOCAL)).status_code == 403
    assert _write(client, LOCAL, screen["assignment_version"], VALUES).status_code == 403
    _set("miniapp_section_settings", "off")
    denied = client.get(API + "/all", headers=_hdr(OWNER))
    assert denied.status_code == 403 and denied.json()["reason"] == "section_off"
    assert _write(client, OWNER, None, VALUES).status_code == 403
    assert all(_raw(k) == v for k, v in ORIGINAL.items())
