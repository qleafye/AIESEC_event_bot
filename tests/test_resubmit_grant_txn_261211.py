"""Повторная подача отклонённой анкеты текущего сезона — одна транзакция.

Исключение гасится вместе с полями, статусом pending и историей. Триггер
BEFORE UPDATE OF expectations, который рвёт запись, откатывает и гашение:
анкета остаётся отклонённой, то же исключение живо, повтор после снятия
триггера проходит им один раз.
"""
from __future__ import annotations

import asyncio
import sqlite3

import aiosqlite
import pytest

from config import config
from database import db
from services.applications import delegate_overrides
from services.registration import reg_finalize as rf
from tests._dbtpl import fast_init_db

UID = 261211012
ADMIN = 261211001
SEASON = "2026"


def _run(coro):
    return asyncio.run(coro)


def _ready(tmp_path, name: str) -> None:
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()
    config.GOOGLE_SHEET_ID = ""
    config.GOOGLE_CREDENTIALS_FILE = ""


async def _rejected(*, season: str, expectations: str = "старые") -> None:
    await db.set_setting("event_season", SEASON)
    await db.set_setting("reg_resubmit_after_reject", "deny")
    await db.add_user({
        "telegram_id": UID,
        "full_name": "Тест Тестов",
        "username": "@resubmit",
        "registration_date": "2026-01-01",
        "event_city": None,
        "participant_type": "full",
        "season": season,
        "expectations": expectations,
    })
    await db.set_user_status(UID, "rejected")


def _draft(expectations: str = "новые ожидания") -> dict:
    return {
        "telegram_id": UID,
        "kind": "edit",
        "answers": {"expectations": expectations},
        "updated_by": "bot",
    }


async def _install_expectations_trigger() -> None:
    async with db._connect() as conn:
        await conn.execute(
            "CREATE TRIGGER abort_expectations_update "
            "BEFORE UPDATE OF expectations ON users "
            "BEGIN SELECT RAISE(ABORT, 'expectations locked'); END"
        )
        await conn.commit()


async def _drop_expectations_trigger() -> None:
    async with db._connect() as conn:
        await conn.execute("DROP TRIGGER IF EXISTS abort_expectations_update")
        await conn.commit()


async def _override_rows() -> list[dict]:
    async with db._connect() as conn:
        conn.row_factory = aiosqlite.Row
        async with conn.execute(
            "SELECT id, consumed_at, revoked_at FROM admin_delegate_overrides "
            "WHERE telegram_id = ? AND kind = ? ORDER BY id",
            (UID, delegate_overrides.KIND_RESUBMIT),
        ) as cursor:
            return [dict(row) for row in await cursor.fetchall()]


def test_trigger_rolls_back_grant_and_retry_uses_the_same_one(tmp_path):
    _ready(tmp_path, "resubmit_grant_txn.db")

    async def scenario():
        await _rejected(season=SEASON)
        granted = await delegate_overrides.grant_override(
            UID, delegate_overrides.KIND_RESUBMIT, ADMIN,
        )
        await _install_expectations_trigger()
        with pytest.raises(sqlite3.DatabaseError) as caught:
            await rf.finalize_data(UID, "@resubmit", _draft())
        failed_user = await db.get_user(UID)
        failed_active = await delegate_overrides.active_override(
            UID, delegate_overrides.KIND_RESUBMIT,
        )
        failed_history = await db.get_answer_history(UID)
        failed_rows = await _override_rows()
        await _drop_expectations_trigger()
        result = await rf.finalize_data(UID, "@resubmit", _draft())
        saved = await db.get_user(UID)
        active = await delegate_overrides.active_override(
            UID, delegate_overrides.KIND_RESUBMIT,
        )
        history = await db.get_answer_history(UID)
        rows = await _override_rows()
        return {
            "error_type": type(caught.value).__name__,
            "error": str(caught.value),
            "failed_status": failed_user["status"],
            "failed_expectations": failed_user["expectations"],
            "failed_active_id": None if failed_active is None else failed_active["id"],
            "failed_history": failed_history,
            "failed_rows": failed_rows,
            "grant_id": granted["id"],
            "result_status": result["status"],
            "resubmitted": result["resubmitted"],
            "resubmit_denied": result["resubmit_denied"],
            "saved_status": saved["status"],
            "saved_expectations": saved["expectations"],
            "active_after": active,
            "history": history,
            "rows": rows,
        }

    seen = _run(scenario())
    assert "expectations" in seen["error"].casefold() or "locked" in seen["error"].casefold(), seen
    assert seen["failed_status"] == "rejected", seen
    assert seen["failed_expectations"] == "старые", seen
    assert seen["failed_active_id"] == seen["grant_id"], seen
    assert seen["failed_history"] == [], seen
    assert seen["failed_rows"] == [
        {"id": seen["grant_id"], "consumed_at": None, "revoked_at": None}
    ], seen
    assert seen["resubmitted"] is True, seen
    assert seen["resubmit_denied"] is False, seen
    assert seen["result_status"] == "pending", seen
    assert seen["saved_status"] == "pending", seen
    assert seen["saved_expectations"] == "новые ожидания", seen
    assert seen["active_after"] is None, seen
    assert len(seen["rows"]) == 1, seen
    assert seen["rows"][0]["id"] == seen["grant_id"], seen
    assert seen["rows"][0]["consumed_at"], seen
    columns = [change["column"] for entry in seen["history"] for change in entry["changes"]]
    assert columns.count("expectations") == 1, seen["history"]
    assert columns.count("status") == 1, seen["history"]
    status_change = next(
        change for entry in seen["history"] for change in entry["changes"]
        if change["column"] == "status"
    )
    assert status_change == {"column": "status", "old": "rejected", "new": "pending"}, seen["history"]


def test_failed_policy_read_does_not_allow_or_consume(tmp_path, monkeypatch):
    _ready(tmp_path, "resubmit_policy_read.db")

    async def broken(key, city):
        if key == "reg_resubmit_after_reject":
            raise RuntimeError("settings down")
        return await real(key, city)

    real = rf.get_setting_typed_for_city
    monkeypatch.setattr(rf, "get_setting_typed_for_city", broken)

    async def scenario():
        await _rejected(season=SEASON)
        granted = await delegate_overrides.grant_override(
            UID, delegate_overrides.KIND_RESUBMIT, ADMIN,
        )
        with pytest.raises(RuntimeError, match="settings down"):
            await rf.finalize_data(UID, "@resubmit", _draft())
        user = await db.get_user(UID)
        active = await delegate_overrides.active_override(
            UID, delegate_overrides.KIND_RESUBMIT,
        )
        return user["status"], user["expectations"], None if active is None else active["id"], granted["id"]

    status, expectations, active_id, grant_id = _run(scenario())
    assert status == "rejected", status
    assert expectations == "старые", expectations
    assert active_id == grant_id, (active_id, grant_id)


def test_deny_without_grant_leaves_rejected(tmp_path):
    _ready(tmp_path, "resubmit_deny.db")

    async def scenario():
        await _rejected(season=SEASON)
        result = await rf.finalize_data(UID, "@resubmit", _draft())
        user = await db.get_user(UID)
        return result, user["status"], user["expectations"]

    result, status, expectations = _run(scenario())
    assert result["resubmit_denied"] is True, result
    assert result["resubmitted"] is False, result
    assert status == "rejected", status
    assert expectations == "старые", expectations


def test_allow_without_grant_becomes_pending(tmp_path):
    _ready(tmp_path, "resubmit_allow.db")

    async def scenario():
        await _rejected(season=SEASON)
        await db.set_setting("reg_resubmit_after_reject", "allow")
        result = await rf.finalize_data(UID, "@resubmit", _draft())
        user = await db.get_user(UID)
        return result["status"], result["resubmitted"], result["resubmit_denied"], user["expectations"]

    status, resubmitted, denied, expectations = _run(scenario())
    assert (status, resubmitted, denied, expectations) == (
        "pending", True, False, "новые ожидания",
    ), (status, resubmitted, denied, expectations)


def test_past_season_reject_is_not_blocked_by_deny(tmp_path):
    _ready(tmp_path, "resubmit_legacy.db")

    async def scenario():
        await _rejected(season="2025")
        result = await rf.finalize_data(UID, "@resubmit", _draft())
        user = await db.get_user(UID)
        return result["status"], result["resubmitted"], result["resubmit_denied"], user["status"], user["expectations"]

    outcome = _run(scenario())
    assert outcome == ("pending", True, False, "pending", "новые ожидания"), outcome


def test_auto_reject_edit_does_not_need_resubmit_grant(tmp_path):
    _ready(tmp_path, "resubmit_auto.db")

    async def scenario():
        await _rejected(season=SEASON)
        await db.update_user_answers(
            UID, {"auto_reject_rule_ids": "9"}, allowed_columns=["auto_reject_rule_ids"],
        )
        result = await rf.finalize_data(UID, "@resubmit", _draft())
        user = await db.get_user(UID)
        return (
            result["resubmit_denied"], result["status"],
            user["status"], user["expectations"], user["auto_reject_rule_ids"],
        )

    outcome = _run(scenario())
    assert outcome[0] is False, outcome
    assert outcome[1] == "pending", outcome
    assert outcome[2] == "pending", outcome
    assert outcome[3] == "новые ожидания", outcome
    assert not outcome[4], outcome


def test_approved_edit_stays_approved_when_resubmit_is_denied(tmp_path):
    _ready(tmp_path, "resubmit_approved.db")

    async def scenario():
        await db.set_setting("event_season", SEASON)
        await db.set_setting("reg_resubmit_after_reject", "deny")
        await db.add_user({
            "telegram_id": UID,
            "full_name": "Тест Тестов",
            "username": "@resubmit",
            "registration_date": "2026-01-01",
            "season": SEASON,
            "expectations": "старые",
        })
        result = await rf.finalize_data(UID, "@resubmit", _draft())
        user = await db.get_user(UID)
        return result["status"], result["resubmitted"], result["resubmit_denied"], user["status"], user["expectations"]

    outcome = _run(scenario())
    assert outcome == ("approved", False, False, "approved", "новые ожидания"), outcome


def test_new_submit_trigger_rolls_back_grant_and_retry_uses_it(tmp_path):
    _ready(tmp_path, "resubmit_grant_new.db")

    async def scenario():
        await _rejected(season=SEASON)
        await db.set_setting("registration_mode", "full")
        await db.set_setting("full_approval", "manual")
        granted = await delegate_overrides.grant_override(
            UID, delegate_overrides.KIND_RESUBMIT, ADMIN,
        )
        draft = {
            "telegram_id": UID,
            "kind": "new",
            "answers": {"expectations": "новые ожидания", "full_name": "Тест Тестов"},
            "updated_by": "bot",
        }
        await _install_expectations_trigger()
        with pytest.raises(sqlite3.DatabaseError):
            await rf.finalize_data(UID, "@resubmit", draft)
        failed_user = await db.get_user(UID)
        failed_active = await delegate_overrides.active_override(
            UID, delegate_overrides.KIND_RESUBMIT,
        )
        await _drop_expectations_trigger()
        result = await rf.finalize_data(UID, "@resubmit", draft)
        saved = await db.get_user(UID)
        active = await delegate_overrides.active_override(
            UID, delegate_overrides.KIND_RESUBMIT,
        )
        return {
            "failed_status": failed_user["status"],
            "failed_expectations": failed_user["expectations"],
            "failed_active_id": None if failed_active is None else failed_active["id"],
            "grant_id": granted["id"],
            "status": result["status"],
            "denied": result["resubmit_denied"],
            "saved_status": saved["status"],
            "saved_expectations": saved["expectations"],
            "active_after": active,
        }

    seen = _run(scenario())
    assert seen["failed_status"] == "rejected", seen
    assert seen["failed_expectations"] == "старые", seen
    assert seen["failed_active_id"] == seen["grant_id"], seen
    assert seen["denied"] is False, seen
    assert seen["status"] == "pending", seen
    assert seen["saved_status"] == "pending", seen
    assert seen["saved_expectations"] == "новые ожидания", seen
    assert seen["active_after"] is None, seen
