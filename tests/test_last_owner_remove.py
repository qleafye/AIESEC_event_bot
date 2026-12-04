"""Снятие последнего действующего владельца в staff остаётся запрещено.

Суперадмин из ADMIN_IDS и уже истёкший owner заменой не считаются. Два одновременных
снятия оставляют одного действующего. Срок роли и снятие других ролей это правило не трогает.
"""
import asyncio

from config import config
from database import db
from handlers.access import admin_roles
from tests.test_admin_sections_ia20 import FakeCallback
from tests.test_roles_phase8 import ADMIN_ID, _roles_ready

OWNER_A = 910001
OWNER_B = 910002
VOLUNTEER = 910003
EXPIRED = "2000-01-01"


def _run(coro):
    return asyncio.run(coro)


def _effective_owners():
    return _run(db.get_staff_ids_by_role("owner"))


def test_last_effective_owner_stays_despite_bootstrap_admin(tmp_path):
    _roles_ready(tmp_path)
    config.ADMIN_IDS = [ADMIN_ID]
    assert _run(db.add_staff(OWNER_A, "owner", ADMIN_ID)) is True
    assert _run(db.add_staff(VOLUNTEER, "volunteer", ADMIN_ID)) is True

    assert _run(db.remove_staff(VOLUNTEER, "volunteer")) is True
    assert _run(db.remove_staff(OWNER_A, "owner")) is False
    assert _effective_owners() == [OWNER_A]

    confirm = FakeCallback(f"roles_del:{OWNER_A}:owner", user_id=ADMIN_ID)
    _run(admin_roles.roles_remove(confirm))
    assert confirm.answers == [(admin_roles._LAST_OWNER_REMOVE_TEXT, True)]
    assert confirm.message.edit_calls == 0

    yes = FakeCallback(f"roles_del_ok:{OWNER_A}:owner", user_id=ADMIN_ID)
    _run(admin_roles.roles_remove_yes(yes))
    assert yes.answers == [(admin_roles._LAST_OWNER_REMOVE_TEXT, True)]
    assert _effective_owners() == [OWNER_A]

    assert _run(db.set_staff_expiry(OWNER_A, "owner", "2099-01-01")) is True


def test_second_effective_owner_can_be_removed(tmp_path):
    _roles_ready(tmp_path)
    config.ADMIN_IDS = [ADMIN_ID]
    _run(db.add_staff(OWNER_A, "owner", ADMIN_ID))
    _run(db.add_staff(OWNER_B, "owner", ADMIN_ID))

    confirm = FakeCallback(f"roles_del:{OWNER_B}:owner", user_id=ADMIN_ID)
    _run(admin_roles.roles_remove(confirm))
    assert confirm.answers == [(None, False)]
    assert "Снять роль" in confirm.message.text

    assert _run(db.remove_staff(OWNER_B, "owner")) is True
    assert _effective_owners() == [OWNER_A]
    assert _run(db.remove_staff(OWNER_A, "owner")) is False


def test_expired_owner_is_not_a_replacement(tmp_path):
    _roles_ready(tmp_path)
    config.ADMIN_IDS = [ADMIN_ID]
    _run(db.add_staff(OWNER_A, "owner", ADMIN_ID))
    _run(db.add_staff(OWNER_B, "owner", ADMIN_ID, expires_at=EXPIRED))

    assert _run(db.remove_staff(OWNER_A, "owner")) is False
    assert _run(db.remove_staff(OWNER_B, "owner")) is True
    assert _effective_owners() == [OWNER_A]
    assert _run(db.remove_staff(OWNER_A, "owner")) is False


def test_concurrent_owner_revokes_keep_one(tmp_path):
    _roles_ready(tmp_path)
    _run(db.add_staff(OWNER_A, "owner", ADMIN_ID))
    _run(db.add_staff(OWNER_B, "owner", ADMIN_ID))

    async def both():
        return await asyncio.gather(
            db.remove_staff(OWNER_A, "owner"),
            db.remove_staff(OWNER_B, "owner"),
        )

    results = _run(both())
    assert sorted(results) == [False, True]
    assert len(_effective_owners()) == 1


def test_stale_and_non_owner_removal_unchanged(tmp_path):
    _roles_ready(tmp_path)
    config.ADMIN_IDS = [ADMIN_ID]
    _run(db.add_staff(OWNER_A, "owner", ADMIN_ID))
    _run(db.add_staff(VOLUNTEER, "volunteer", ADMIN_ID))

    confirm = FakeCallback(f"roles_del:{VOLUNTEER}:volunteer", user_id=ADMIN_ID)
    _run(admin_roles.roles_remove(confirm))
    assert "Снять роль" in confirm.message.text
    assert confirm.answers == [(None, False)]

    stale = FakeCallback(f"roles_del_ok:{VOLUNTEER}:reg_manager", user_id=ADMIN_ID)
    _run(admin_roles.roles_remove_yes(stale))
    assert stale.answers == []
    assert stale.message.edit_calls == 1
    assert "owner" in _run(db.get_staff_roles(OWNER_A))
    assert _run(db.get_staff_roles(VOLUNTEER)) == ["volunteer"]
