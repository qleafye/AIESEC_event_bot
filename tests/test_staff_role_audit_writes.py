import asyncio
import sqlite3

import pytest

from config import config
from database import db
from tests._dbtpl import fast_init_db


async def _events():
    async with db._connect() as conn:
        return await conn.execute_fetchall(
            "SELECT action, admin_id, subject_id, setting_key, city FROM staff_audit "
            "WHERE action IN ('role_grant','role_revoke') ORDER BY id"
        )


@pytest.fixture
def ready(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "roles.db"))
    fast_init_db()


def test_legacy_roles_and_journal_are_not_backfilled(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    monkeypatch.setattr(config, "DB_PATH", str(path))
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE staff (telegram_id INTEGER, role TEXT, added_by INTEGER, added_at TEXT,
                                city TEXT, expires_at TEXT, PRIMARY KEY (telegram_id, role));
            CREATE TABLE staff_audit (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT,
                                      admin_id INTEGER, action TEXT, setting_key TEXT,
                                      old_value TEXT, new_value TEXT, city TEXT, outcome TEXT);
            INSERT INTO staff VALUES (10,'volunteer',1,'2026-01-01',NULL,NULL),
                                     (10,'reg_manager',1,'2026-01-02','spb',NULL);
            INSERT INTO staff_audit (created_at,admin_id,action,setting_key)
            VALUES ('2026-01-01',1,'set','some_key');
        """)

    async def scenario():
        await db.init_db()
        await db.init_db()
        assert await _events() == []
        assert await db.get_staff_city(10) == "spb"
        assert await db.remove_staff(10, "volunteer")
        assert await _events() == [("role_revoke", None, 10, "volunteer", "spb")]
        async with db._connect() as conn:
            assert await conn.execute_fetchall(
                "SELECT setting_key, subject_id FROM staff_audit WHERE action = 'set'"
            ) == [("some_key", None)]

    asyncio.run(scenario())


def test_concurrent_grants_and_revokes_record_each_transition_once(ready):
    async def scenario():
        grants = await asyncio.gather(*(db.add_staff(10, "volunteer", 5, city="spb") for _ in range(5)))
        assert sum(grants) == 1
        assert await db.set_staff_city(10, "tyumen")
        assert await db.set_staff_expiry(10, "volunteer", "2099-12-31")
        assert await db.add_staff(10, "reg_manager", 7)  # inherit the person's binding
        removed = await asyncio.gather(*(db.remove_staff(10, "volunteer", 6) for _ in range(5)))
        assert sum(removed) == 1
        expect = [
            ("role_grant", 5, 10, "volunteer", "spb"),
            ("role_grant", 7, 10, "reg_manager", "tyumen"),
            ("role_revoke", 6, 10, "volunteer", "tyumen"),
        ]
        await db.purge_user(10)
        assert await db.get_staff_roles(10) == ["reg_manager"]
        assert await _events() == expect

    asyncio.run(scenario())


def test_last_owner_and_conflicting_city_writes_are_serialized(ready):
    async def scenario():
        for owner in (10, 11):
            assert await db.add_staff(owner, "owner", 1)
        removed = await asyncio.gather(db.remove_staff(10, "owner", 1), db.remove_staff(11, "owner", 1))
        assert sum(removed) == 1
        assert len(await _events()) == 3

        grants = await asyncio.gather(
            db.add_staff(12, "volunteer", 10, city="msk", require_same_city=True),
            db.add_staff(12, "reg_manager", 11, city="spb", require_same_city=True),
        )
        assert sum(grants) == 1
        assert len(await _events()) == 4
        assert await db.get_staff_city(12) == ("msk" if grants[0] else "spb")

    asyncio.run(scenario())


def test_audit_error_rolls_back_role_and_invite_slot_and_allows_retry(ready):
    async def scenario():
        await db.add_staff(10, "reg_manager", 1, city="spb")
        await db.create_volunteer_invite("test", "spb", 1, None, None, 1)

        async def use_city(city):
            return city

        async with db._connect() as conn:
            await conn.execute("CREATE TRIGGER broken_audit BEFORE INSERT ON staff_audit "
                               "BEGIN SELECT RAISE(FAIL,'audit unavailable'); END")
            await conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            await db.add_staff(10, "volunteer", 1)
        with pytest.raises(sqlite3.IntegrityError):
            await db.remove_staff(10, "reg_manager", 1)
        with pytest.raises(sqlite3.IntegrityError):
            await db.claim_volunteer_invite("test", 11, city_for_grant=use_city)
        assert await db.get_staff_roles(10) == ["reg_manager"]
        assert await db.get_staff_roles(11) == []
        assert (await db.get_volunteer_invite("test"))["used"] == 0
        assert await db.list_volunteer_invite_uses("test") == []
        assert len(await _events()) == 1
        async with db._connect() as conn:
            await conn.execute("DROP TRIGGER broken_audit")
            await conn.commit()
        claims = await asyncio.gather(*(
            db.claim_volunteer_invite("test", 11, city_for_grant=use_city) for _ in range(3)
        ))
        assert sorted(claims) == ["already_used", "already_used", "ok"]
        assert await db.get_staff_roles(11) == ["volunteer"]
        assert len(await _events()) == 2
        assert (await _events())[-1] == ("role_grant", 1, 11, "volunteer", "spb")

    asyncio.run(scenario())


def test_uat_self_grants_and_revokes_capture_scope(ready):
    from handlers.access.uat_seed import _seed_role

    async def scenario():
        await _seed_role(20, "vol", "spb")
        await _seed_role(20, "vol", "spb")
        await _seed_role(20, "reg")
        assert await _events() == [
            ("role_grant", 20, 20, "volunteer", "spb"),
            ("role_revoke", 20, 20, "volunteer", "spb"),
            ("role_grant", 20, 20, "reg_manager", None),
        ]

    asyncio.run(scenario())


def test_revoke_rechecks_person_city_under_the_write_lock(tmp_path, monkeypatch):
    from handlers.access import admin_roles
    from tests.test_admin_sections_ia20 import FakeCallback
    from tests.test_roles_bound_manager_261011 import MANAGER_ID, _bound_manager

    original_city = _bound_manager(tmp_path)
    target = 34201

    async def scenario():
        await db.add_staff(target, "volunteer", MANAGER_ID, city=original_city)
        before = await _events()
        original_revoke = db.remove_staff

        async def revoke_after_rebinding(*args, **kwargs):
            await db.set_staff_city(target, None)
            return await original_revoke(*args, **kwargs)

        monkeypatch.setattr(admin_roles, "remove_staff", revoke_after_rebinding)
        cb = FakeCallback(f"roles_del_ok:{target}:volunteer", user_id=MANAGER_ID)
        await admin_roles.roles_remove_yes(cb)
        assert cb.answers == [(admin_roles.ROLES_ALL_CITIES_REMOVE_TEXT, True)]
        assert await db.get_staff_roles(target) == ["volunteer"]
        assert await _events() == before

    asyncio.run(scenario())
