"""VK: регистрация, повтор, отказ и связка без сырого идентификатора."""
from __future__ import annotations

import asyncio
import sqlite3

from config import config
from services import product_analytics as pa
from services import product_chat
from tests.product_analytics_fixtures import CITY, SEASON, TEST_HMAC_KEY, open_analytics_db


def _setup(path, monkeypatch):
    open_analytics_db(str(path))
    monkeypatch.setattr(config, "DB_PATH", str(path))
    pa.reset_for_tests()
    product_chat.reset_for_tests()
    pa.configure(enabled=True, hmac_key=TEST_HMAC_KEY, db_path=str(path), write_timeout=0.2)

    async def scope(channel, raw_id):
        return CITY, SEASON

    monkeypatch.setattr(product_chat, "_scope_from_server", scope)


def _rows(path):
    pa.flush(2)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return list(conn.execute(
            "SELECT channel, entry_type, outcome, button, actor_alias, session_id, flow_id "
            "FROM interaction_events ORDER BY recorded_at, event_id"
        ))
    finally:
        conn.close()


def test_vk_limits_stay_outside_telegram_base():
    limits = pa.CHANNEL_OBSERVATION["vk"]
    assert "оплат" in limits["limits"].lower() or "оплат" in limits["result"].lower()
    unavailable = [
        point for point in pa.SOURCE_MATRIX
        if point.channel == "vk" and point.goal == "receipt"
    ]
    assert unavailable and all(point.available is False for point in unavailable)
    assert "Telegram" in limits["steps"]


def test_repeat_and_closed_registration(tmp_path, monkeypatch):
    path = tmp_path / "vk.db"
    _setup(path, monkeypatch)
    from handlers.vk import vk_registration as reg

    sent = []

    async def send(vk_id, text, keyboard=None):
        sent.append(text)

    async def pending(vk_id):
        return {"status": "pending", "event_city": CITY}

    async def gate(*args, **kwargs):
        return False

    monkeypatch.setattr(reg, "get_vk_user", pending)
    monkeypatch.setattr(reg, "_consent_gate", gate)
    monkeypatch.setattr(reg, "send_vk_message", send)
    asyncio.run(reg.start_vk_registration(88001))

    async def nobody(vk_id):
        return None

    async def no_state(vk_id):
        return None

    async def no_data(vk_id):
        return {}

    async def closed(city):
        return "all_closed", None

    async def closed_text(kind, code):
        return "closed"

    monkeypatch.setattr(reg, "get_vk_user", nobody)
    monkeypatch.setattr(reg, "get_vk_fsm_state", no_state)
    monkeypatch.setattr(reg, "get_vk_fsm_data", no_data)
    monkeypatch.setattr(reg, "city_gate", closed)
    monkeypatch.setattr(reg, "_closed_text", closed_text)
    asyncio.run(reg.start_vk_registration(88001))
    rows = _rows(path)
    assert sorted(row["outcome"] for row in rows) == ["already_processed", "failed", "started"]
    assert all(row["channel"] == "vk" for row in rows)
    assert "88001" not in " ".join(row["session_id"] or "" for row in rows)
    assert sent


def test_message_text_is_not_stored(tmp_path, monkeypatch):
    path = tmp_path / "text.db"
    _setup(path, monkeypatch)
    from handlers.vk import vk_bot, vk_registration as reg

    phrase = "секретная фраза анкеты"
    answer = "Иван Иванов"
    state = {"name": None}
    saved = []

    async def fsm_state(_vk_id):
        return state["name"]

    async def fsm_data(_vk_id):
        return {"answers": {}}

    async def no(*_args, **_kwargs):
        return None

    async def statuses(_city):
        return []

    async def remember(*_args, **_kwargs):
        return None

    async def no_user(_vk_id):
        return None

    async def created(_vk_id, answers):
        saved.append(dict(answers))

    monkeypatch.setattr(reg, "get_vk_fsm_state", fsm_state)
    monkeypatch.setattr(reg, "get_vk_fsm_data", fsm_data)
    monkeypatch.setattr(reg, "_consent_gate", no)
    monkeypatch.setattr(reg, "send_vk_message", no)
    monkeypatch.setattr(reg, "_remember", remember)
    monkeypatch.setattr(reg, "get_vk_user", no_user)
    monkeypatch.setattr(reg, "create_vk_user", created)
    monkeypatch.setattr(reg, "_ask_next", no)
    monkeypatch.setattr(reg, "_ask_current", no)
    monkeypatch.setattr(reg, "_reply_keyboard", no)
    monkeypatch.setattr(reg, "studying_statuses", statuses)

    asyncio.run(vk_bot.handle_vk_message(55, phrase, None, None))
    state["name"] = "full_name"
    asyncio.run(vk_bot.handle_vk_message(55, "Иван", None, delivery_key="ext-msg-bad"))
    asyncio.run(vk_bot.handle_vk_message(
        55, answer, {"step": "city_fork", "code": "msk"}, delivery_key="ext-msg-deny",
    ))
    asyncio.run(vk_bot.handle_vk_message(55, answer, None, delivery_key="ext-msg-9001"))
    asyncio.run(vk_bot.handle_vk_message(55, answer, None, delivery_key="ext-msg-9002"))
    pa.flush(2)
    conn = sqlite3.connect(path)
    try:
        blob = repr(conn.execute("SELECT * FROM interaction_events").fetchall())
        ids = [row[0] for row in conn.execute(
            "SELECT event_id FROM interaction_events WHERE outcome = 'stepped' ORDER BY recorded_at"
        )]
    finally:
        conn.close()
    assert phrase not in blob
    assert answer not in blob
    assert "SECRET-PHRASE" not in blob
    assert "vk-registration" not in blob
    assert "render" not in blob
    rows = _rows(path)
    by_outcome: dict[str, list[str]] = {}
    for row in rows:
        by_outcome.setdefault(row["outcome"], []).append(row["entry_type"])
    assert sorted(by_outcome) == ["denied", "failed", "stepped"]
    assert by_outcome["failed"] == ["accepted_step"]
    assert by_outcome["denied"] == ["button"]
    assert by_outcome["stepped"] == ["accepted_step", "accepted_step"]
    assert saved and saved[0]["full_name"] == answer
    assert len(ids) == 2 and ids[0] != ids[1]
    separate = pa.actor_alias("vk", "55", key=TEST_HMAC_KEY)
    assert all(row["actor_alias"] == separate for row in rows)


def test_rejected_link_stays_separate(tmp_path, monkeypatch):
    path = tmp_path / "link-no.db"
    _setup(path, monkeypatch)
    from handlers.vk import vk_bot

    async def consume(secret):
        assert secret == "dead-secret"
        return None

    async def send(*args, **kwargs):
        return None

    monkeypatch.setattr("database.db.consume_link_secret", consume)
    monkeypatch.setattr(vk_bot, "send_vk_message", send)
    asyncio.run(vk_bot._handle_link_secret(55, "dead-secret"))
    rows = _rows(path)
    assert rows[-1]["outcome"] == "denied"
    assert rows[-1]["button"] == "vk_link"
    separate = pa.actor_alias("vk", "55", key=TEST_HMAC_KEY)
    telegram = pa.actor_alias("telegram", "77", key=TEST_HMAC_KEY)
    assert rows[-1]["actor_alias"] == separate
    assert rows[-1]["actor_alias"] != telegram


def test_confirmed_link_uses_telegram_alias(tmp_path, monkeypatch):
    path = tmp_path / "link-yes.db"
    _setup(path, monkeypatch)
    from handlers.vk import vk_bot

    seen = {"n": 0}

    async def consume(secret):
        return 77

    async def get_user(telegram_id):
        seen["n"] += 1
        if seen["n"] == 1:
            return {"vk_id": None, "status": "approved"}
        return {"vk_id": 55, "status": "approved"}

    async def get_vk_user(vk_id):
        return None

    async def link_vk_account(telegram_id, vk_id):
        return None

    async def send(*args, **kwargs):
        return None

    monkeypatch.setattr("database.db.consume_link_secret", consume)
    monkeypatch.setattr("database.db.get_user", get_user)
    monkeypatch.setattr("database.db.get_vk_user", get_vk_user)
    monkeypatch.setattr("database.db.link_vk_account", link_vk_account)
    monkeypatch.setattr(vk_bot, "send_vk_message", send)
    asyncio.run(vk_bot._handle_link_secret(55, "opaque-secret"))
    linked = pa.actor_alias(
        "vk", "55", key=TEST_HMAC_KEY, linked_telegram_id="77", link_confirmed=True,
    )
    separate = pa.actor_alias("vk", "55", key=TEST_HMAC_KEY)
    from handlers.vk import vk_registration as reg

    proof = {"on": False}
    answer = "Иван Иванов"

    async def fsm_state(_vk_id):
        return "full_name"

    async def fsm_data(_vk_id):
        return {"answers": {}}

    async def no(*_args, **_kwargs):
        return None

    async def statuses(_city):
        return []

    async def card(_vk_id):
        if proof["on"]:
            return {"telegram_id": 77, "status": "draft"}
        return None

    monkeypatch.setattr(reg, "get_vk_fsm_state", fsm_state)
    monkeypatch.setattr(reg, "get_vk_fsm_data", fsm_data)
    monkeypatch.setattr(reg, "_consent_gate", no)
    monkeypatch.setattr(reg, "send_vk_message", no)
    monkeypatch.setattr(reg, "_remember", no)
    monkeypatch.setattr(reg, "get_vk_user", card)
    monkeypatch.setattr(reg, "create_vk_user", no)
    monkeypatch.setattr(reg, "update_vk_user", no)
    monkeypatch.setattr(reg, "_ask_next", no)
    monkeypatch.setattr(reg, "_reply_keyboard", no)
    monkeypatch.setattr(reg, "studying_statuses", statuses)
    asyncio.run(reg.process_vk_registration_step(55, answer, None, "ext-before-link"))
    proof["on"] = True
    asyncio.run(reg.process_vk_registration_step(55, answer, None, "ext-after-link"))
    rows = _rows(path)
    assert rows and all(row["entry_type"] != "render" for row in rows)
    assert all(row["outcome"] != "rendered" for row in rows)
    by_alias = {row["actor_alias"]: row for row in rows}
    assert set(by_alias) == {separate, linked}
    assert by_alias[separate]["flow_id"] != by_alias[linked]["flow_id"]
    assert linked == pa.actor_alias("telegram", "77", key=TEST_HMAC_KEY)
    assert all(row["channel"] == "vk" for row in rows)
    assert by_alias[linked]["session_id"] not in {"55", "77", "opaque-secret"}
    conn = sqlite3.connect(path)
    try:
        blob = repr(conn.execute("SELECT * FROM interaction_events").fetchall())
    finally:
        conn.close()
    assert answer not in blob
    assert "opaque-secret" not in blob
    conn = sqlite3.connect(path)
    try:
        link = conn.execute(
            "SELECT subject_alias, canonical_alias, platform FROM analytics_identity_links"
        ).fetchone()
    finally:
        conn.close()
    assert link[0] == pa.actor_alias("vk", "55", key=TEST_HMAC_KEY)
    assert link[1] == linked
    assert link[2] == "vk"
