"""Замена оператора не выдаёт роль менеджера. Коммит сверяется без Docker.

Идентификаторы вымышленные. Секреты и адреса машин в вывод не попадают.
"""
from __future__ import annotations

import asyncio
import sqlite3
import time

from config import config
from database import db
from handlers.access.admin_caps import resolve_capabilities
from tools.check_prod_git import SERVICES, compare_prod_git

OWNER = 700001
DEPUTY = 88001
SPB = 88002
MSK = 88003
PINNED = "a" * 40
PREVIOUS = "b" * 40


def _run(coro):
    return asyncio.run(coro)


def test_deputy_restore_and_revoke_do_not_keep_manager_role(tmp_path, capsys):
    started = time.perf_counter()
    config.DB_PATH = str(tmp_path / "data" / "forum.db")
    config.ADMIN_IDS = [OWNER]
    (tmp_path / "data").mkdir()
    _run(db.init_db())
    assert _run(db.add_staff(SPB, "reg_manager", OWNER, city="spb")) is True
    assert _run(db.add_staff(MSK, "reg_manager", OWNER, city="msk")) is True

    assert _run(resolve_capabilities(DEPUTY)) == set()
    assert "moderate_reg" in _run(resolve_capabilities(OWNER))
    assert "moderate_reg" in _run(resolve_capabilities(SPB))

    backup = db.backup_stand(str(tmp_path / "data"), str(tmp_path / "reserve"))
    restored = db.restore_stand(str(tmp_path / "reserve"), str(tmp_path / "empty-stand" / "data"))
    assert backup["forum_integrity"] == "ok"
    assert restored["forum_integrity"] == "ok"
    copy = tmp_path / "empty-stand" / "data" / "forum.db"
    config.DB_PATH = str(copy)
    _run(db.init_db())
    assert _run(resolve_capabilities(DEPUTY)) == set()

    pinned_ok, pinned_lines = compare_prod_git(PINNED, False, {name: PINNED for name in SERVICES})
    rolled_ok, rolled_lines = compare_prod_git(
        PREVIOUS, False, {name: PINNED for name in SERVICES},
    )
    assert pinned_ok is True
    assert rolled_ok is False
    assert any("другой коммит" in line for line in rolled_lines)
    assert "BOT_TOKEN" not in "\n".join(pinned_lines + rolled_lines)
    assert ".env" not in "\n".join(pinned_lines + rolled_lines)

    assert _run(db.add_staff(DEPUTY, "reg_manager", OWNER, city="spb")) is True
    assert "moderate_reg" in _run(resolve_capabilities(DEPUTY))
    conn = sqlite3.connect(config.DB_PATH)
    city = conn.execute(
        "SELECT city FROM staff WHERE telegram_id = ? AND role = 'reg_manager'", (DEPUTY,)
    ).fetchone()
    conn.close()
    assert city == ("spb",)

    assert _run(db.remove_staff(DEPUTY, "reg_manager")) is True
    assert _run(resolve_capabilities(DEPUTY)) == set()
    conn = sqlite3.connect(config.DB_PATH)
    left = conn.execute(
        "SELECT city, COUNT(*) FROM staff WHERE role = 'reg_manager' GROUP BY city ORDER BY city"
    ).fetchall()
    deputy_rows = conn.execute(
        "SELECT COUNT(*) FROM staff WHERE telegram_id = ?", (DEPUTY,)
    ).fetchone()
    conn.close()
    assert left == [("msk", 1), ("spb", 1)]
    assert deputy_rows[0] == 0
    assert "moderate_reg" in _run(resolve_capabilities(SPB))
    assert "moderate_reg" not in _run(resolve_capabilities(DEPUTY))

    elapsed = time.perf_counter() - started
    print(f"HANDOVER_EXERCISE_S={elapsed:.3f}")
    captured = capsys.readouterr()
    assert "HANDOVER_EXERCISE_S=" in captured.out
    assert "SECRET" not in captured.out
