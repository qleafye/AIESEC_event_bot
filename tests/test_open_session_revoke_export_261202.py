"""F24: открытая сессия после снятия роли и CSV привязанного менеджера.

Два города, синтетические маркеры. Права Mini App перечитываются на том же
TestClient. Выгрузка привязанного менеджера не берёт устаревшую шапку.
"""
import asyncio
import csv
import html
import io
import sqlite3
from contextlib import closing

import pytest

from config import config
from database import db
from domain.cities import ADMIN_CITY_KEY_PREFIX
import domain.cities as cities
from handlers.access import admin_roles
from handlers.comms import admin_broadcasts
from handlers.settings import admin_settings
from tests.test_miniapp_routes import ADMIN_ID as OWNER_ID, _cfg, _cookie_client, _use_tmp_db


SPB_MANAGER = 26120202
SPB_OK = 26120211
SPB_HOLD = 26120212
MSK_USER = 26120213
SPB_STATS = 26120221
MSK_STATS = 26120222
SPB_ROW = 26120231
MSK_ROW = 26120232
SPB_MARKER = "SPB-MARKER-261202"
MSK_MARKER = "MSK-ONLY-MARKER-261202"
_FETCH = {"X-Requested-With": "fetch"}


@pytest.fixture(autouse=True)
def _restore_admin_ids():
    saved = list(config.ADMIN_IDS)
    yield
    config.ADMIN_IDS = saved


def _user(telegram_id, full_name, event_city):
    asyncio.run(db.add_user({
        "telegram_id": telegram_id,
        "full_name": full_name,
        "registration_date": "2026-12-02 12:00:00",
        "event_city": event_city,
    }))
    asyncio.run(db.set_user_status(telegram_id, "pending"))


def _snapshot(*tids):
    async def _load():
        out = {}
        async with db._connect() as conn:
            for tid in tids:
                cursor = await conn.execute(
                    "SELECT status FROM users WHERE telegram_id = ?", (tid,),
                )
                status = (await cursor.fetchone())[0]
                cursor = await conn.execute(
                    "SELECT COUNT(*) FROM application_decisions WHERE telegram_id = ?",
                    (tid,),
                )
                out[tid] = (status, (await cursor.fetchone())[0])
        return out

    return asyncio.run(_load())


class _User:
    def __init__(self, uid):
        self.id = uid


class _Message:
    def __init__(self, uid=None):
        self.from_user = _User(uid) if uid is not None else None
        self.documents = []
        self.text = None

    async def answer_document(self, document, caption=None):
        self.documents.append((document, caption))

    async def edit_text(self, text, parse_mode=None, reply_markup=None):
        self.text = text


class _Callback:
    def __init__(self, data, uid):
        self.data = data
        self.from_user = _User(uid)
        self.message = _Message()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


def _ids_and_text(document):
    text = document.data.decode("utf-8-sig")
    body = list(csv.reader(io.StringIO(text), delimiter=";"))[1:]
    return {row[0] for row in body}, text


def test_open_session_denies_repeat_after_role_removed(tmp_path):
    db_path = _use_tmp_db(tmp_path, "f24_session.db")
    config.ADMIN_IDS = [OWNER_ID]
    asyncio.run(db.set_setting("event_city_enabled", "on"))
    asyncio.run(db.add_staff(SPB_MANAGER, "reg_manager", OWNER_ID, city="spb"))
    _user(SPB_OK, "Заявка СПб разрешённая", "spb")
    _user(SPB_HOLD, "Заявка СПб после снятия", "spb")
    _user(MSK_USER, "Заявка Москва чужая", "msk")

    client = _cookie_client(_cfg(db_path), SPB_MANAGER)
    allowed = client.post(f"/app/api/applications/{SPB_OK}/approve", headers=_FETCH)
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["ok"] is True
    assert _snapshot(SPB_OK)[SPB_OK] == ("approved", 1)

    foreign = client.post(f"/app/api/applications/{MSK_USER}/approve", headers=_FETCH)
    assert foreign.status_code == 403
    assert foreign.json()["reason"] == "out_of_scope"
    assert _snapshot(MSK_USER)[MSK_USER] == ("pending", 0)

    assert asyncio.run(db.get_staff_roles(SPB_MANAGER)) == ["reg_manager"]
    asyncio.run(admin_roles.roles_remove_yes(
        _Callback(f"roles_del_ok:{SPB_MANAGER}:reg_manager", OWNER_ID),
    ))
    assert asyncio.run(db.get_staff_roles(SPB_MANAGER)) == []

    before = _snapshot(SPB_OK, SPB_HOLD, MSK_USER)
    denied = client.post(f"/app/api/applications/{SPB_HOLD}/approve", headers=_FETCH)
    assert denied.status_code == 403
    assert denied.json() == {"reason": "staff_only"}
    assert _snapshot(SPB_OK, SPB_HOLD, MSK_USER) == before
    assert before[SPB_HOLD] == ("pending", 0)
    assert before[MSK_USER] == ("pending", 0)
    assert before[SPB_OK] == ("approved", 1)


def _export_pair(uid):
    message = _Message(uid)
    asyncio.run(admin_broadcasts.cmd_export(message))
    button = _Callback("admin_export_csv", uid)
    asyncio.run(admin_settings.show_admin_export(button))
    command = _ids_and_text(message.documents[0][0])
    clicked = _ids_and_text(button.message.documents[0][0])
    assert command == clicked
    assert message.documents[0][0].filename == button.message.documents[0][0].filename
    assert message.documents[0][1] == button.message.documents[0][1]
    return message.documents[0][0].filename, message.documents[0][1], command[0], command[1]


def test_bound_manager_csv_omits_other_city_marker(tmp_path):
    _use_tmp_db(tmp_path, "f24_export.db")
    config.ADMIN_IDS = [OWNER_ID]
    asyncio.run(db.set_setting("event_city_enabled", "on"))
    asyncio.run(db.add_staff(SPB_STATS, "stats_manager", OWNER_ID, city="spb"))
    asyncio.run(db.add_staff(MSK_STATS, "stats_manager", OWNER_ID, city="msk"))
    asyncio.run(db.set_setting(f"{ADMIN_CITY_KEY_PREFIX}{SPB_STATS}", "msk"))
    asyncio.run(db.set_setting(f"{ADMIN_CITY_KEY_PREFIX}{MSK_STATS}", "spb"))
    _user(SPB_ROW, SPB_MARKER, "spb")
    _user(MSK_ROW, MSK_MARKER, "msk")
    contacts = ("moscow@example.test", "+1 (202) 555-0183", "receipt-synthetic-msk")
    with closing(sqlite3.connect(config.DB_PATH)) as conn:
        conn.execute("UPDATE users SET email=?, phone=?, receipt_file_id=? WHERE telegram_id=?",
                     (*contacts, MSK_ROW))
        conn.commit()

    filename, caption, ids, text = _export_pair(SPB_STATS)
    assert filename == "users_spb.csv"
    assert html.escape(asyncio.run(cities.city_label("spb"))) in caption
    assert ids == {str(SPB_ROW)}
    assert SPB_MARKER in text
    assert MSK_MARKER not in text
    assert all(value not in text for value in contacts)
    assert asyncio.run(db.get_setting(f"{ADMIN_CITY_KEY_PREFIX}{SPB_STATS}")) == "msk"

    filename, caption, ids, text = _export_pair(MSK_STATS)
    assert filename == "users_msk.csv"
    assert html.escape(asyncio.run(cities.city_label("msk"))) in caption
    assert ids == {str(MSK_ROW)}
    assert MSK_MARKER in text
    assert all(value in text for value in contacts)
    assert SPB_MARKER not in text
    assert asyncio.run(db.get_setting(f"{ADMIN_CITY_KEY_PREFIX}{MSK_STATS}")) == "spb"
    with closing(sqlite3.connect(config.DB_PATH)) as conn:
        rows = conn.execute(
            "SELECT admin_id, city, setting_key, outcome, old_value, new_value, created_at "
            "FROM staff_audit WHERE action='export' ORDER BY id"
        ).fetchall()
    assert [r[:6] for r in rows] == (
        [(SPB_STATS, "spb", "users_csv", "success", None, None)] * 2
        + [(MSK_STATS, "msk", "users_csv", "success", None, None)] * 2
    )
    assert all(r[6] for r in rows)
