"""Phase 63. Only synthetic employees, no network or production DB."""
import asyncio
import sqlite3
from datetime import date

import pytest

from config import config
from database import db
from domain.access.assignments import Assignment, decide, load_access
from domain.access.capabilities import ALL_CAPABILITIES, ROLES
from domain.settings.schema import SETTINGS_SCHEMA
from tests._dbtpl import fast_init_db

run = asyncio.run
ADMIN = 636300
USER = 636301


@pytest.fixture
def roster(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "roles.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])
    fast_init_db()
    return config.DB_PATH


@pytest.mark.parametrize("role,expected", {
    "reg_manager": "moderate_reg moderate_receipts",
    "marketing_manager": "source_links",
    "stats_manager": "stats",
    "game_manager": "moderate_game",
    "volunteer": "checkin",
    "reg_volunteer": "checkin checkin_approve",
    "content_manager": "content_text content_media preview draft",
    "program_manager": "program program_media",
    "broadcast_manager": "broadcast",
    "city_lead": ("event program program_media content_text content_media preview draft publish "
                  "team broadcast moderate_reg moderate_receipts moderate_game moderate_amb "
                  "stats source_links checkin checkin_approve"),
    "owner": " ".join(ALL_CAPABILITIES),
}.items())
def test_profiles(role, expected):
    assert set(ROLES[role]["default_caps"]) == set(expected.split())
    assert SETTINGS_SCHEMA[f"role_caps_{role}"]["default"] == ROLES[role]["default_caps"]
    assert SETTINGS_SCHEMA[f"role_{role}_enabled"]["default"] == "on"
    assert "admin" not in ROLES and len(ROLES) == 11


def test_overlaps_and_expiry():
    assignments = [
        Assignment("city_lead", "spb"), Assignment("stats_manager", "*"),
        Assignment("volunteer", "tyumen", "2026-12-14"),
        Assignment("program_manager", "msk", "2026-12-13"),
    ]
    access = decide(assignments, {}, date(2026, 12, 14))
    assert access.caps("tyumen") == {"stats", "checkin"}
    assert access.caps("msk") == access.caps("*") == {"stats"}
    assert access.allows("event", "spb") and access.allows("team", "spb")
    assert not access.allows("team", "tyumen")
    assert not access.allows("common", "*") and not access.allows("integration", "*")
    assert access.reason("checkin", "tyumen") == "allowed"
    assert access.reason("team", "tyumen") == "outside_scope"
    assert decide(assignments, {}, date(2026, 12, 15)).caps("tyumen") == {"stats"}


def test_explicit_scope_and_exceptions():
    settings = {"role_caps_reg_manager": "checkin;bogus\nstats"}
    grants = [Assignment("reg_manager", "spb", allow={"broadcast"}, deny={"checkin"}),
              Assignment("volunteer", "spb"), Assignment("volunteer", "tyumen")]
    access = decide(grants, settings, date.today())
    assert access.caps("spb") == {"stats", "broadcast"}
    assert access.caps("tyumen") == {"checkin"}
    settings["role_reg_manager_enabled"] = "off"
    assert decide(grants, settings, date.today()).caps("spb") == {"checkin"}
    access = decide([Assignment("owner", c) for c in ["spb", "msk", "tyumen"]], {}, date.today())
    assert not access.caps("*")
    assert not access.allows("common", "msk")
    assert not access.allows("integration", "*")
    assert decide([Assignment("owner", "*")], {}, date.today()).allows("common", "*")
    assert not decide([Assignment("owner", "*")], {}, date.today()).allows("integration", "*")
    assert decide([], {}, date.today(), superadmin=True).allows("integration", "*")


def test_schema_and_conversion(roster):
    run(db.add_staff(USER, "reg_manager", ADMIN, city="spb"))
    run(db.add_staff(USER, "stats_manager", ADMIN, expires_at="2001-01-01"))
    run(db.set_setting("role_caps_reg_manager", "moderate_reg;checkin"))
    prior = run(load_access(USER))
    assert prior.caps("spb") == {"moderate_reg", "checkin"}
    assert run(db.migrate_staff_assignments()) == 2
    run(db.init_db())
    assert run(db.migrate_staff_assignments()) == 0
    assert run(load_access(USER)).caps("spb") == prior.caps("spb")
    assert not run(load_access(USER)).caps("*")
    assert run(load_access(ADMIN)).caps("*") == set(ALL_CAPABILITIES)
    assert len(run(db.list_staff())) == 2
    with sqlite3.connect(roster) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def change(uid, row, actor=ADMIN, remove=False, **versions):
    for key, who in [("actor_version", actor), ("target_version", uid)]:
        versions.setdefault(key, run(load_access(who)).version)
    run(db.change_assignment(actor, uid, row, remove=remove, **versions))


def test_grant_revoke_and_delegation(roster):
    run(db.set_setting("event_city_enabled", "on"))
    run(db.migrate_staff_assignments())
    lead = Assignment("city_lead", "spb")
    change(USER, lead)
    change(USER, Assignment("stats_manager", "*"))
    other = USER+1
    row = Assignment("volunteer", "spb")
    change(other, row, USER)
    change(other, Assignment("volunteer", "tyumen"))
    assert run(load_access(other)).caps("spb") == {"checkin"}
    with pytest.raises(PermissionError):
        change(other, Assignment("volunteer", "tyumen"), USER, remove=True)
    for grant in [Assignment("owner", "spb"), Assignment("volunteer", "*"),
                  Assignment("volunteer", "spb", allow={"settings"})]:
        with pytest.raises(PermissionError):
            change(other, grant, USER)
    with pytest.raises(PermissionError):
        change(USER, row, USER)
    stale = run(load_access(other)).version
    change(other, row, USER, remove=True)
    assert run(db.migrate_staff_assignments()) == 0
    assert run(load_access(other)).caps("spb") == set()
    assert run(load_access(other)).caps("tyumen") == {"checkin"}
    with pytest.raises(PermissionError):
        change(other, row, USER, target_version=stale)
    actor_version = run(load_access(USER)).version
    run(db.set_setting("role_city_lead_enabled", "off"))
    with pytest.raises(PermissionError):
        change(other, row, USER, actor_version=actor_version)
    assert run(load_access(USER)).caps("spb") == {"stats"}
