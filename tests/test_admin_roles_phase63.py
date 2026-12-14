import asyncio
import sqlite3

import pytest

from config import config
from dashboard.access import resolve_capabilities as web
from dashboard.db import read_conn
from database import db
from database.staff_assignments import convert_staff
from domain.access.assignments import Assignment, load_access
from domain.cities import set_admin_city
from domain.settings.ops import can_write_common
from handlers.access.admin_caps import resolve_capabilities as chat
from services.access.capability_holders import capability_holders
from tests.test_staff_assignments_phase63 import ADMIN, USER, roster, change

run = asyncio.run


def mixed():
    run(db.set_setting("event_city_enabled", "on"))
    run(db.set_setting("staff_workspace", "on"))
    run(db.migrate_staff_assignments())
    for role, city in [("city_lead", "spb"), ("volunteer", "tyumen"), ("stats_manager", "*")]:
        change(USER, Assignment(role, city))


def test_cross_channel(roster):
    mixed()
    for city, expected in [("spb", {"team", "stats"}), ("tyumen", {"checkin", "stats"}),
                           ("msk", {"stats"}), ("*", {"stats"})]:
        assert run(set_admin_city(USER, city))
        caps = run(chat(USER))
        with read_conn(roster) as conn:
            assert web(conn, USER, [ADMIN]) == caps
        assert expected <= caps
        if city != "spb":
            assert "team" not in caps
        assert not run(can_write_common(USER))
    assert USER in run(capability_holders("moderate_reg", city="spb"))
    assert USER not in run(capability_holders("moderate_reg", city="tyumen"))
    assert not run(db.remove_staff(USER, "volunteer"))
    assert not run(db.set_staff_city(USER, None))
    assert not run(db.set_staff_expiry(USER, "volunteer", None))


def test_migration_abort_and_restore(roster, tmp_path):
    run(db.add_staff(USER, "reg_manager", ADMIN, city="spb"))
    run(db.add_staff(USER+1, "stats_manager", ADMIN))
    run(db.add_staff(USER+2, "owner", ADMIN))
    run(db.add_staff(USER+3, "volunteer", ADMIN, expires_at="2001-01-01"))
    run(db.set_setting("role_caps_reg_manager", "stats;moderate_reg"))
    before = run(db.list_staff())
    copy = str(tmp_path / "before.db")
    with sqlite3.connect(roster) as src, sqlite3.connect(copy) as backup:
        src.backup(backup)

    async def interrupt():
        async with db._connect() as conn:
            await conn.execute("BEGIN IMMEDIATE")
            assert await convert_staff(conn) == 4
            await conn.rollback()

    def permissions():
        return {uid: [run(chat(uid, city=c)) for c in ("msk", "spb", "*")]
                for uid in (ADMIN, USER, USER+1, USER+2, USER+3)}

    access = permissions()
    run(interrupt())
    assert before == run(db.list_staff())
    assert run(db.migrate_staff_assignments()) == 4
    assert run(db.migrate_staff_assignments()) == 0
    assert access == permissions()
    assert before == run(db.list_staff())
    with sqlite3.connect(copy) as backup, sqlite3.connect(roster) as dst:
        backup.backup(dst)
        assert dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert "assignment_id" not in [r[1] for r in dst.execute("PRAGMA table_info(staff)")]
    assert before == run(db.list_staff()) and access == permissions()


def test_global_filter_does_not_grant_common_rule_edits(roster):
    from services.applications.reject_rules import can_edit_city, default_rule_city
    mixed()
    change(USER, Assignment("stats_manager", "*", allow={"settings"}))
    assert run(set_admin_city(USER, "*"))
    assert run(default_rule_city(USER)) is None
    assert not run(can_edit_city(USER, None))
    assert run(can_edit_city(USER, "spb"))
