"""Стойкая идемпотентность POST /app/api/shop/reserve.

Один SQLite-файл, два процесса: повтор того же `(telegram_id, request_id)` не списывает
второй раз и возвращает тот же ответ. Другой товар с тем же ключом — явный конфликт.
Другой делегат с тем же ключом независим. Отказ и смерть процесса до commit не оставляют ключ.
Старая база, чат, отмена и выдача на стойке остаются рабочими.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import aiosqlite
import pytest

from config import config
from database import db as bot_db
from database import shop_db

from tests.test_miniapp_routes import _cfg, _client, _hdr, _seed, _set, _use_tmp_db

DELEGATE, OTHER, PENDING = 282801501, 282801502, 282801503
ROOT = str(Path(__file__).resolve().parents[1])
_PY = sys.executable

_WORKER = r'''
import asyncio
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.environ["X28_ROOT"])

from config import config
assert config.DB_PATH == os.environ["DB_PATH"], (config.DB_PATH, os.environ["DB_PATH"])

if os.environ.get("X28_PAUSE") == "1":
    import database.shop_db as shop_db
    _real_reserve_sale = shop_db._reserve_sale

    async def _paused_reserve_sale(db, item_id, telegram_id, stamp):
        sale = await _real_reserve_sale(db, item_id, telegram_id, stamp)
        Path(os.environ["X28_INSIDE"]).write_text("1", encoding="utf-8")
        release = os.environ["X28_RELEASE"]
        deadline = time.time() + 30
        while not os.path.exists(release):
            if time.time() > deadline:
                raise RuntimeError("release timeout")
            await asyncio.sleep(0.02)
        return sale

    shop_db._reserve_sale = _paused_reserve_sale

from fastapi.testclient import TestClient
from dashboard.config import DashboardConfig
from miniapp.main import create_app
from tests.test_miniapp_auth import TOKEN, make_init_data

reached = os.environ.get("X28_REACHED")
if reached:
    Path(reached).write_text("1", encoding="utf-8")

cfg = DashboardConfig(
    db_path=os.environ["DB_PATH"],
    public_url="https://yl26.example.com",
    session_secret="test-session-secret",
    bot_username="YouLead_test_bot",
    bot_token=TOKEN,
    admin_ids=(1,),
    proxy_url=None,
    event_city_default="msk",
    trusted_proxies="172.31.0.0/16",
)
item_id = int(os.environ["X28_ITEM"])
uid = int(os.environ["X28_UID"])
rid = os.environ["X28_RID"]
import sqlite3
with sqlite3.connect(os.environ["DB_PATH"]) as _conn:
    _row = _conn.execute("SELECT price FROM shop_items WHERE id = ?", (item_id,)).fetchone()
shown_price = int(_row[0]) if _row is not None else None
body = {"item_id": item_id, "request_id": rid}
if shown_price is not None:
    body["price"] = shown_price
with TestClient(create_app(cfg=cfg), base_url="https://testserver") as client:
    resp = client.post(
        "/app/api/shop/reserve",
        headers={"X-Telegram-Init-Data": make_init_data(user_id=uid, token=TOKEN)},
        json=body,
    )
    try:
        body = resp.json()
    except Exception:
        body = {"raw": resp.text}
Path(os.environ["X28_OUT"]).write_text(
    json.dumps({"status": resp.status_code, "body": body}, ensure_ascii=False),
    encoding="utf-8",
)
'''


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(shop_db, "_note_shop_sheet", lambda: None)
    db_path = _use_tmp_db(tmp_path, "reserve_x28.db")
    _seed(
        users=[(DELEGATE, "approved"), (OTHER, "approved"), (PENDING, "pending")],
        settings={"miniapp_enabled": "on", "event_name": "Юлид", "registration_mode": "full"},
    )
    _run(bot_db.add_coins(DELEGATE, 100, reason="задания", changed_by=1, source="manual"))
    _run(bot_db.add_coins(OTHER, 500, reason="задания", changed_by=1, source="manual"))
    return _client(_cfg(db_path))


def _open():
    _run(shop_db.set_open(True))
    _run(shop_db.set_reserve(True))


def _reserve(client, item_id, rid="req-00000001", uid=DELEGATE, price=None):
    if price is None:
        price = _run(shop_db.get_item(item_id))["price"]
    return client.post(
        "/app/api/shop/reserve", headers=_hdr(uid),
        json={"item_id": item_id, "request_id": rid, "price": price},
    )


def _keys():
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(
            "SELECT telegram_id, request_id, item_id, sale_id FROM shop_reserve_keys "
            "ORDER BY telegram_id, request_id"
        )]
    finally:
        conn.close()


def _active_sales():
    conn = sqlite3.connect(config.DB_PATH)
    try:
        return conn.execute("SELECT COUNT(*) FROM shop_sales WHERE undone_at IS NULL").fetchone()[0]
    finally:
        conn.close()


def _script(tmp_path) -> Path:
    path = tmp_path / "_x28_worker.py"
    if not path.exists():
        path.write_text(_WORKER, encoding="utf-8")
    return path


def _env(db_path, *, item, uid, rid, out, pause=False, inside=None, release=None, reached=None):
    env = os.environ.copy()
    env["BOT_TOKEN"] = "123456:synthetic-audit-token"
    env["ADMIN_IDS"] = "[1]"
    env["PYTHONUTF8"] = "1"
    env["DB_PATH"] = db_path
    env["GOOGLE_SHEET_ID"] = ""
    env["GOOGLE_CREDENTIALS_FILE"] = ""
    env["X28_ROOT"] = ROOT
    env["X28_ITEM"] = str(item)
    env["X28_UID"] = str(uid)
    env["X28_RID"] = rid
    env["X28_OUT"] = str(out)
    env["X28_PAUSE"] = "1" if pause else "0"
    if inside is not None:
        env["X28_INSIDE"] = str(inside)
    if release is not None:
        env["X28_RELEASE"] = str(release)
    if reached is not None:
        env["X28_REACHED"] = str(reached)
    return env


def _popen(tmp_path, env):
    return subprocess.Popen(
        [_PY, str(_script(tmp_path))],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _wait_file(path: Path, proc: subprocess.Popen, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists():
            return
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise AssertionError(f"worker died before {path.name}\n{out}\n{err}")
        time.sleep(0.02)
    proc.terminate()
    out, err = proc.communicate(timeout=15)
    raise AssertionError(f"timeout waiting for {path.name}\n{out}\n{err}")


def _result(proc: subprocess.Popen, out: Path, timeout=90) -> dict:
    stdout, stderr = proc.communicate(timeout=timeout)
    if proc.returncode != 0:
        raise AssertionError(f"exit {proc.returncode}\nstdout:\n{stdout}\nstderr:\n{stderr}")
    return json.loads(out.read_text(encoding="utf-8"))


def test_route_keeps_auth(client):
    _open()
    item = _run(shop_db.add_item("Шоппер", 40, 2, None))
    bare = client.post("/app/api/shop/reserve", json={"item_id": item, "request_id": "req-00000001"})
    assert bare.status_code == 401 and bare.json()["reason"] == "no_auth"
    pending = _reserve(client, item, uid=PENDING)
    assert pending.status_code == 403 and pending.json()["reason"] == "delegate_gate"
    _set("miniapp_section_coins", "off")
    closed = _reserve(client, item)
    assert closed.status_code == 403 and closed.json()["reason"] == "section_off"
    assert _keys() == [] and _run(bot_db.get_balance(DELEGATE)) == 100


def test_retry_returns_the_same_response(client):
    _open()
    item = _run(shop_db.add_item("Шоппер", 40, 2, None))
    first = _reserve(client, item, rid="retry-aaaaaaaa")
    assert first.status_code == 200, first.text
    again = _reserve(client, item, rid="retry-aaaaaaaa")
    assert again.status_code == 200
    assert again.json() == first.json()
    assert _run(bot_db.get_balance(DELEGATE)) == 60
    assert _run(shop_db.get_item(item))["stock_left"] == 1
    assert _active_sales() == 1
    keys = _keys()
    assert len(keys) == 1
    assert keys[0]["sale_id"] == first.json()["reservation"]["id"]
    assert keys[0]["item_id"] == item and keys[0]["telegram_id"] == DELEGATE


def test_fresh_process_replays_without_a_second_charge(client, tmp_path):
    _open()
    item = _run(shop_db.add_item("Шоппер", 40, 2, None))
    first = _reserve(client, item, rid="restart-aaaaaa")
    assert first.status_code == 200, first.text
    out = tmp_path / "replay.json"
    proc = _popen(tmp_path, _env(config.DB_PATH, item=item, uid=DELEGATE, rid="restart-aaaaaa", out=out))
    got = _result(proc, out)
    assert got["status"] == 200
    assert got["body"] == first.json()
    assert _active_sales() == 1
    assert _run(bot_db.get_balance(DELEGATE)) == 60
    assert _run(shop_db.get_item(item))["stock_left"] == 1
    assert len(_keys()) == 1


def test_two_processes_race_same_request(client, tmp_path):
    _open()
    item = _run(shop_db.add_item("Шоппер", 40, 2, None))
    inside, release = tmp_path / "inside", tmp_path / "release"
    reached = tmp_path / "reached"
    out_a, out_b = tmp_path / "a.json", tmp_path / "b.json"
    db = config.DB_PATH
    holder = _popen(tmp_path, _env(
        db, item=item, uid=DELEGATE, rid="race-aaaaaaaa", out=out_a,
        pause=True, inside=inside, release=release,
    ))
    _wait_file(inside, holder)
    assert _active_sales() == 0 and _keys() == []
    assert _run(bot_db.get_balance(DELEGATE)) == 100
    other = _popen(tmp_path, _env(
        db, item=item, uid=DELEGATE, rid="race-aaaaaaaa", out=out_b, reached=reached,
    ))
    _wait_file(reached, other)
    time.sleep(0.5)
    assert other.poll() is None
    assert _active_sales() == 0
    release.write_text("1", encoding="utf-8")
    got_a = _result(holder, out_a)
    got_b = _result(other, out_b)
    assert got_a["status"] == 200 and got_b["status"] == 200, (got_a, got_b)
    assert got_a["body"] == got_b["body"]
    assert got_a["body"]["reservation"]["id"] == _keys()[0]["sale_id"]
    assert _active_sales() == 1
    assert _run(bot_db.get_balance(DELEGATE)) == 60
    assert _run(shop_db.get_item(item))["stock_left"] == 1


def test_other_payload_conflicts_and_other_user_is_independent(client, tmp_path):
    _open()
    shopper = _run(shop_db.add_item("Шоппер", 40, 2, None))
    hoodie = _run(shop_db.add_item("Худи", 40, 2, None))
    first = _reserve(client, shopper, rid="same-key-0001")
    assert first.status_code == 200, first.text
    conflict = _reserve(client, hoodie, rid="same-key-0001")
    assert conflict.status_code == 409
    assert conflict.json()["reason"] == "request_conflict"
    assert conflict.json()["text"] == shop_db.RESERVE_KEY_CONFLICT
    assert _run(bot_db.get_balance(DELEGATE)) == 60
    assert _run(shop_db.get_item(hoodie))["stock_left"] == 2
    assert _active_sales() == 1

    other = _reserve(client, shopper, rid="same-key-0001", uid=OTHER)
    assert other.status_code == 200, other.text
    assert other.json()["reservation"]["id"] != first.json()["reservation"]["id"]
    assert _run(bot_db.get_balance(DELEGATE)) == 60
    assert _run(bot_db.get_balance(OTHER)) == 460
    assert len(_keys()) == 2

    mug = _run(shop_db.add_item("Кружка", 40, 2, None))
    notebook = _run(shop_db.add_item("Блокнот", 40, 2, None))
    inside, release = tmp_path / "inside2", tmp_path / "release2"
    reached = tmp_path / "reached2"
    out_a, out_b = tmp_path / "ca.json", tmp_path / "cb.json"
    rid = "race-item-0001"
    holder = _popen(tmp_path, _env(
        config.DB_PATH, item=mug, uid=DELEGATE, rid=rid, out=out_a,
        pause=True, inside=inside, release=release,
    ))
    _wait_file(inside, holder)
    rival = _popen(tmp_path, _env(
        config.DB_PATH, item=notebook, uid=DELEGATE, rid=rid, out=out_b, reached=reached,
    ))
    _wait_file(reached, rival)
    time.sleep(0.5)
    assert rival.poll() is None and _run(bot_db.get_balance(DELEGATE)) == 60
    release.write_text("1", encoding="utf-8")
    winner = _result(holder, out_a)
    loser = _result(rival, out_b)
    assert winner["status"] == 200, winner
    assert loser["status"] == 409 and loser["body"]["reason"] == "request_conflict"
    assert _run(bot_db.get_balance(DELEGATE)) == 20
    assert _active_sales() == 3
    assert sum(1 for row in _keys() if row["request_id"] == rid) == 1


def test_cancel_then_retry_does_not_charge_again(client):
    _open()
    item = _run(shop_db.add_item("Шоппер", 40, 2, None))
    first = _reserve(client, item, rid="cancel-aaaaaaaa")
    assert first.status_code == 200, first.text
    sale_id = first.json()["reservation"]["id"]
    cancelled = client.post(f"/app/api/shop/reservations/{sale_id}/cancel", headers=_hdr(DELEGATE))
    assert cancelled.status_code == 200 and cancelled.json()["balance"] == 100
    again = _reserve(client, item, rid="cancel-aaaaaaaa")
    assert again.status_code == 200 and again.json() == first.json()
    assert _run(bot_db.get_balance(DELEGATE)) == 100
    assert _run(shop_db.get_item(item))["stock_left"] == 2
    assert _active_sales() == 0
    assert len(_keys()) == 1


def test_refusal_and_killed_process_leave_no_key(client, tmp_path, monkeypatch):
    _open()
    item = _run(shop_db.add_item("Шоппер", 40, 2, None))
    pricey = _run(shop_db.add_item("Ужин", 10000, 2, None))
    refused = _reserve(client, pricey, rid="fail-aaaaaaaa")
    assert refused.status_code == 409 and refused.json()["reason"] == "sale_error"
    assert _keys() == [] and _active_sales() == 0
    assert _run(bot_db.get_balance(DELEGATE)) == 100

    real = shop_db._reserve_sale

    async def boom(db, item_id, telegram_id, stamp):
        await real(db, item_id, telegram_id, stamp)
        raise RuntimeError("crash before commit")

    monkeypatch.setattr(shop_db, "_reserve_sale", boom)
    with pytest.raises(RuntimeError, match="crash before commit"):
        _reserve(client, item, rid="crash-aaaaaaa")
    assert _keys() == [] and _active_sales() == 0
    assert _run(bot_db.get_balance(DELEGATE)) == 100
    monkeypatch.setattr(shop_db, "_reserve_sale", real)

    inside, release = tmp_path / "die-inside", tmp_path / "die-release"
    out = tmp_path / "die.json"
    holder = _popen(tmp_path, _env(
        config.DB_PATH, item=item, uid=DELEGATE, rid="killed-aaaaaaaa", out=out,
        pause=True, inside=inside, release=release,
    ))
    _wait_file(inside, holder)
    assert _keys() == [] and _run(bot_db.get_balance(DELEGATE)) == 100
    holder.terminate()
    holder.wait(timeout=15)
    assert _keys() == [] and _active_sales() == 0
    assert _run(bot_db.get_balance(DELEGATE)) == 100

    replay_out = tmp_path / "after-kill.json"
    proc = _popen(tmp_path, _env(
        config.DB_PATH, item=item, uid=DELEGATE, rid="killed-aaaaaaaa", out=replay_out,
    ))
    got = _result(proc, replay_out)
    assert got["status"] == 200, got
    again = _popen(tmp_path, _env(
        config.DB_PATH, item=item, uid=DELEGATE, rid="killed-aaaaaaaa", out=tmp_path / "after-kill-2.json",
    ))
    second = _result(again, tmp_path / "after-kill-2.json")
    assert second["body"] == got["body"]
    assert _active_sales() == 1
    assert _run(bot_db.get_balance(DELEGATE)) == 60
    assert len(_keys()) == 1

    ok = _reserve(client, item, rid="crash-aaaaaaa")
    assert ok.status_code == 200, ok.text
    assert _reserve(client, item, rid="crash-aaaaaaa").json() == ok.json()
    assert _run(bot_db.get_balance(DELEGATE)) == 20
    assert _active_sales() == 2


def test_old_database_keeps_sales_chat_cancel_and_counter(tmp_path, monkeypatch):
    monkeypatch.setattr(shop_db, "_note_shop_sheet", lambda: None)
    config.DB_PATH = str(tmp_path / "old.db")

    async def legacy():
        async with aiosqlite.connect(config.DB_PATH) as conn:
            await conn.execute(
                "CREATE TABLE shop_sales (id INTEGER PRIMARY KEY AUTOINCREMENT, item_id INTEGER NOT NULL, "
                "telegram_id INTEGER NOT NULL, title TEXT NOT NULL, price INTEGER NOT NULL, coin_id INTEGER, "
                "sold_by INTEGER NOT NULL, sold_at TEXT NOT NULL, undone_at TEXT, undone_by INTEGER)"
            )
            await conn.execute(
                "INSERT INTO shop_sales (item_id, telegram_id, title, price, sold_by, sold_at) "
                "VALUES (1, 5, 'Шоппер', 10, 7, '2026-10-27 12:00:00')"
            )
            await conn.commit()

    _run(legacy())
    _run(bot_db.init_db())
    assert _run(shop_db.get_sale(1))["status"] == "issued"
    _run(bot_db.init_db())
    assert _run(shop_db.get_sale(1))["title"] == "Шоппер"
    assert _run(shop_db.get_sale(1))["sold_at"] == "2026-10-27 12:00:00"
    assert _keys() == []

    uid = 282801601
    _run(bot_db.add_user({"telegram_id": uid, "full_name": "Старая Анна", "registration_date": "2026-01-01"}))
    _run(bot_db.add_coins(uid, 80, reason="задания", changed_by=1, source="manual"))
    _run(shop_db.set_open(True))
    _run(shop_db.set_reserve(True))
    item = _run(shop_db.add_item("Стикер", 10, 5, None))
    other = _run(shop_db.add_item("Худи", 10, 5, None))

    def render(sale):
        return {
            "reservation": {"id": sale["id"], "code": sale["code"], "title": sale["title"], "price": sale["price"]},
            "balance": sale["balance"],
            "text": "ok",
        }

    first = _run(shop_db.reserve_for_request(item, uid, "mig-00000001", render))
    assert _run(shop_db.reserve_for_request(item, uid, "mig-00000001", render)) == first
    assert _run(bot_db.get_balance(uid)) == 70
    with pytest.raises(shop_db.ReserveKeyConflict) as err:
        _run(shop_db.reserve_for_request(other, uid, "mig-00000001", render))
    assert err.value.human == shop_db.RESERVE_KEY_CONFLICT
    assert _run(bot_db.get_balance(uid)) == 70

    chat = _run(shop_db.reserve(item, uid))
    assert chat["id"] != first["reservation"]["id"]
    assert _run(bot_db.get_balance(uid)) == 60
    cancelled = _run(shop_db.cancel_reservation(chat["id"], uid, owner_id=uid))
    assert cancelled is not None and cancelled["balance"] == 70
    sold = _run(shop_db.sell(other, uid, 1))
    assert sold["balance"] == 60
    keys = _keys()
    assert len(keys) == 1 and keys[0]["request_id"] == "mig-00000001" and keys[0]["sale_id"] == first["reservation"]["id"]
    assert _run(shop_db.get_sale(1))["title"] == "Шоппер" and _run(shop_db.get_sale(1))["price"] == 10
