import asyncio
import sqlite3

import pytest

from config import config
from database import db
from domain.access.assignments import Assignment
from tests.test_admin_roles_phase63 import mixed
from tests.test_miniapp_routes import _cfg, _client, _hdr
from tests.test_staff_assignments_phase63 import USER, ADMIN, change, roster


@pytest.fixture
def client63(roster):
    mixed()
    with _client(_cfg(roster, admin_ids=(ADMIN,))) as client:
        yield client


BASE = "/app/api/workspace"


def test_team(client63):
    c = client63
    h = _hdr(USER)
    from domain.cities import set_admin_city
    assert asyncio.run(set_admin_city(USER, "spb"))
    response = c.get(BASE, headers=h)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["scope"] == "spb"
    uid = USER+4
    target = c.get(f"{BASE}/team/{uid}", headers=h).json()
    payload = dict(role="reg_volunteer", deny=["checkin_approve"], uid=uid, scope="spb",
                   version=data["version"], target=target["version"])
    check = c.post(BASE+"/team/check", json=payload, headers=h)
    assert check.json() == {"spb": ["checkin"]}, check.text
    assert c.post(BASE+"/team", json=payload, headers={**h, "X-Staff-Preview": "1"}).status_code == 403
    assert c.post(BASE+"/team", json={**payload, "scope":"tyumen"}, headers=h).status_code == 403
    assert c.post(BASE+"/team", json=payload, headers=h).status_code == 200
    assert c.post(BASE+"/team", json=payload, headers=h).status_code == 409
    info = c.get(f"{BASE}/team/{uid}", headers=h).json()
    assert info["rights"] == ["checkin"]
    assert {t["path"] for t in info["example"]} == {"scanner", "chat/lost"}
    path = f"{BASE}/team/{uid}/inspect"
    assert c.post(path, headers=h, json=dict(version=data["version"], value=info["version"])).status_code == 200
    assert c.get(BASE, headers=h).json()["inspecting"]
    assert c.post(BASE+"/city", headers=h, json=dict(version=data["version"], value="tyumen")).status_code == 403
    assert c.post(BASE+"/exit", headers={**h, "X-Staff-Preview": "1"}).status_code == 200
    assert not c.get(BASE, headers=h).json()["inspecting"]
    assert c.get(BASE+"/team", headers=_hdr(uid)).status_code == 403
    assert c.post(BASE+"/team", headers=h, json={**payload, "remove":True, "target":info["version"]}).status_code == 200
    assert c.get(BASE, headers=_hdr(uid)).status_code == 503  # Mini App disabled for delegates


def test_switch_invalidates_old_card(client63):
    h = _hdr(USER)
    data = client63.get(BASE, headers=h).json()
    dest = "spb" if data["scope"] != "spb" else "tyumen"
    body = dict(version=data["version"], value=dest)
    assert client63.post(BASE+"/city", headers=h, json=body).status_code == 200
    assert client63.post(BASE+"/city", headers=h, json=body).status_code == 409
    assert client63.get(BASE, headers=h).json()["scope"] == dest


def test_profile_impact(client63):
    c = client63
    path = BASE + "/profiles/volunteer"
    assert c.get(path, headers=_hdr(USER)).status_code == 403
    h = _hdr(ADMIN)
    version = c.get(BASE, headers=h).json()["version"]
    state = c.get(path, headers=h).json()
    assert state["affected"] == [dict(uid=USER, scope="tyumen", expires=None)]
    change(USER+7, Assignment("volunteer", "spb"))
    body = dict(version=version, revision=state["revision"], caps=[])
    assert c.post(path, headers=h, json=body).status_code == 409
    body["revision"] = c.get(path, headers=h).json()["revision"]
    assert c.post(path, headers=h, json=body).status_code == 200
    assert c.get(path, headers=h).json()["caps"] == []
    from domain.access.assignments import load_access
    assert not asyncio.run(load_access(USER+7)).caps("spb")
