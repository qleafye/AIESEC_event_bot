import asyncio
import sqlite3

import pytest

from database import db
from database.staff_assignments import restore_legacy_staff
from domain.access.assignments import Assignment, load_access
from domain.cities import set_admin_city
from services.access.workspace import my_links, remember_link
from tests.test_staff_assignments_phase63 import ADMIN, USER, roster, change

run = asyncio.run


def test_rollout_independent_of_grants(roster):
    run(db.set_setting("event_city_enabled", "on"))
    for uid in (USER, USER+1):
        run(db.add_staff(uid, "marketing_manager", ADMIN, city="spb"))
    before = run(db.list_staff())
    assert run(db.migrate_staff_assignments()) == 2
    assert run(restore_legacy_staff())
    assert not run(restore_legacy_staff())
    assert run(db.list_staff()) == before
    run(db.migrate_staff_assignments())
    run(db.set_setting("staff_workspace", str(USER)))
    assert run(load_access(USER)).workspace and not run(load_access(USER+1)).workspace
    run(remember_link(USER, "spb", "campus"))
    change(USER, Assignment("volunteer", "tyumen"))
    assert run(set_admin_city(USER, "tyumen"))
    assert run(load_access(USER)).caps("tyumen") == {"checkin"}
    run(db.set_setting("staff_workspace", "off"))
    assert not run(load_access(USER)).workspace
    with pytest.raises(ValueError, match="scoped_assignments_present"):
        run(restore_legacy_staff())
    assert run(load_access(USER)).caps("spb") == {"source_links"}
    assert run(load_access(USER)).caps("tyumen") == {"checkin"}
    assert run(my_links(USER, "spb")) == ["campus"]
    with sqlite3.connect(roster) as conn:
        assert conn.execute("SELECT action,city FROM staff_audit WHERE action='role_grant' AND city='tyumen'").fetchall() == [
            ("role_grant", "tyumen")]
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_disabled_city_filter_never_broadens_local_grants(roster):
    run(db.set_setting("event_city_enabled", "on"))
    run(db.migrate_staff_assignments())
    change(USER, Assignment("city_lead", "spb"))
    change(USER, Assignment("stats_manager", "*"))
    original = run(load_access(USER))
    assert "team" in original.caps("spb")
    run(db.set_setting("event_city_enabled", "off"))
    restricted = run(load_access(USER))
    assert restricted.version != original.version
    assert restricted.caps("spb") == restricted.caps("*") == {"stats"}
    run(db.set_setting("event_city_enabled", "on"))
    assert "team" in run(load_access(USER)).caps("spb")
