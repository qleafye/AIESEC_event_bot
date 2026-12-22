"""Доставка чат-событий: транспорт, выключенный журнал, голый /start."""
import asyncio
import sqlite3
import time
import traceback
from datetime import datetime, timezone

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from domain.cities import default_city_code
from database import db
from handlers.applications import admin_moderation
from handlers.game import shop_delegate
from handlers.registration import cmd_start
from handlers.settings import admin_lookup
from handlers.user_actions import open_miniapp_button
from services import product_analytics as pa
from services import product_chat as pc
from tests._dbtpl import fast_init_db

ACTOR = 6602001
CARD = 6602002


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "product_chat_delivery.db")
    fast_init_db()
    pa.reset_for_tests()
    pc.reset_for_tests()
    pa.configure(enabled=True, hmac_key=b"test-delivery-key", db_path=config.DB_PATH)


def _off():
    pa.reset_for_tests()
    pc.reset_for_tests()


def _rows():
    pa.shutdown_producer(timeout=2)
    conn = sqlite3.connect(config.DB_PATH)
    try:
        return conn.execute(
            "SELECT actor_alias, role_code, goal, outcome, step, button, event_id, entry_type "
            "FROM interaction_events ORDER BY recorded_at, event_id"
        ).fetchall()
    finally:
        conn.close()


class _User:
    def __init__(self, uid):
        self.id = uid
        self.username = "actor"
        self.is_bot = False
        self.first_name = "A"


class _Chat:
    def __init__(self, cid):
        self.id = cid


class _Message:
    def __init__(self, uid, message_id):
        self.from_user = _User(uid)
        self.chat = _Chat(uid)
        self.message_id = message_id
        self.text = "/start"
        self.answers = []
        self.edits = []

    async def answer(self, text=None, **kwargs):
        self.answers.append(text)
        return None

    async def answer_photo(self, *args, **kwargs):
        return None

    async def edit_text(self, text=None, **kwargs):
        self.edits.append(text)
        return None

    async def edit_reply_markup(self, **kwargs):
        return None

    def model_copy(self, update=None):
        return self


class _Callback:
    def __init__(self, data, uid, callback_id, message_id=1):
        self.data = data
        self.id = callback_id
        self.from_user = _User(uid)
        self.message = _Message(uid, message_id)
        self.bot = None
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


class _Command:
    def __init__(self, args=None):
        self.args = args


def _state(uid):
    return FSMContext(
        storage=MemoryStorage(),
        key=StorageKey(bot_id=1, chat_id=uid, user_id=uid),
    )


def _seed_pending():
    async def go():
        await db.add_user({
            "telegram_id": CARD,
            "full_name": "Card",
            "registration_date": "2026-01-01 10:00:00",
        })
        await db.set_user_status(CARD, "pending")

    asyncio.run(go())


def test_duplicate_transport_is_one_row_two_taps_stay_distinct(tmp_path):
    _ready(tmp_path)
    _seed_pending()

    async def go():
        state = _state(ACTOR)
        first = _Callback(f"appr_approve:{CARD}", ACTOR, "cb-1")
        try:
            await admin_moderation.appr_approve(first, state)
        except Exception:
            pass
        try:
            await admin_moderation.appr_approve(first, state)
        except Exception:
            pass
        second = _Callback(f"appr_approve:{CARD}", ACTOR, "cb-2")
        try:
            await admin_moderation.appr_approve(second, state)
        except Exception:
            pass
        pc.reset_for_tests()
        try:
            await admin_moderation.appr_approve(first, state)
        except Exception:
            pass

    asyncio.run(go())
    rows = [row for row in _rows() if row[5] == "approve"]
    assert [row[3] for row in rows].count("stepped") == 1
    assert [row[3] for row in rows].count("already_processed") == 2
    assert len({row[6] for row in rows}) == 3
    assert len({row[0] for row in rows}) == 1


def test_denial_is_stored_once_per_transport(tmp_path):
    _ready(tmp_path)
    _seed_pending()

    async def go():
        await db.set_setting("event_city_enabled", "on")
        from domain import cities
        await cities.set_admin_city(ACTOR, "spb")
        state = _state(ACTOR)
        denied = _Callback(f"appr_approve:{CARD}", ACTOR, "deny-1")
        await admin_moderation.appr_approve(denied, state)
        await admin_moderation.appr_approve(denied, state)
        other = _Callback(f"appr_approve:{CARD}", ACTOR, "deny-2")
        await admin_moderation.appr_approve(other, state)

    asyncio.run(go())
    rows = [row for row in _rows() if row[3] == "denied"]
    assert len(rows) == 2
    assert len({row[6] for row in rows}) == 2


def test_same_person_keeps_one_alias_across_roles(tmp_path):
    _ready(tmp_path)

    async def go():
        shop = _Callback("shopv", ACTOR, "shop-1")
        try:
            await shop_delegate.shop_showcase(shop)
        except Exception:
            pass
        look = _Callback("admin_lookup", ACTOR, "look-1")
        await admin_lookup.admin_lookup(look)

    asyncio.run(go())
    rows = _rows()
    roles = {row[1]: row[0] for row in rows}
    assert roles["participant"] == roles["organizer"]
    assert "shop" in {row[2] for row in rows}
    assert "participant_search" in {row[2] for row in rows}


def test_bare_start_is_not_registration_and_miniapp_choice_is_not_the_offer(tmp_path, monkeypatch):
    _ready(tmp_path)

    async def opened(_uid):
        return True

    monkeypatch.setattr("services.access.miniapp_access.miniapp_open_for", opened)
    config.DASHBOARD_PUBLIC_URL = "https://example.test"

    async def go():
        message = _Message(ACTOR, 42)
        await cmd_start(message, _state(ACTOR), bot=object(), command=_Command(None))
        await open_miniapp_button(message)
        linked = _Message(ACTOR, 43)
        await cmd_start(linked, _state(ACTOR), bot=object(), command=_Command("city_spb"))

    asyncio.run(go())
    rows = _rows()
    goals = [(row[2], row[3], row[4], row[5]) for row in rows]
    starts = [row for row in rows if row[5] == "start"]
    assert len(starts) == 2
    assert all(row[2] is None and row[3] == "stepped" and row[4] == "start" and row[7] == "command" for row in starts)
    assert (None, "stepped", "open", "menu_item") in goals
    assert (None, "rendered", "render", "miniapp_offer") in goals
    assert all(row[2] != "registration" for row in rows)
    assert "city_spb" not in repr(rows)


def test_disabled_path_does_not_touch_storage(tmp_path, monkeypatch):
    config.DB_PATH = str(tmp_path / "disabled.db")
    fast_init_db()
    _off()
    sentinel = tmp_path / "analytics-should-not-exist.db"
    real_connect = sqlite3.connect

    def guard(path, *args, **kwargs):
        stack = "".join(traceback.format_stack())
        if "product_chat.py" in stack or "product_analytics.py" in stack:
            raise AssertionError("analytics touched storage")
        if str(path) == str(sentinel):
            raise AssertionError("analytics db path")
        return real_connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", guard)

    async def go():
        await pc.track(
            surface="participant_registration", channel="telegram", raw_id=ACTOR,
            goal=None, entry_type="text_menu", outcome="opened",
            button="start", delivery_key="1:1",
        )
        message = _Message(ACTOR, 7)
        await cmd_start(message, _state(ACTOR), bot=object(), command=_Command(None))

    asyncio.run(go())
    conn = real_connect(config.DB_PATH)
    try:
        count = conn.execute("SELECT COUNT(*) FROM interaction_events").fetchone()[0]
    finally:
        conn.close()
    assert count == 0
    assert not sentinel.exists()
    assert pc.track.__doc__ and "Каноническая запись" in pc.track.__doc__


def test_scope_uses_server_values_and_does_not_wait_on_a_busy_db(tmp_path):
    _ready(tmp_path)
    # WAL не отдаёт блокировку читателю после обычного BEGIN. EXCLUSIVE держит файл.
    holder = sqlite3.connect(config.DB_PATH, timeout=2)
    holder.execute("PRAGMA locking_mode=EXCLUSIVE")
    holder.execute("BEGIN EXCLUSIVE")

    async def go():
        started = time.perf_counter()
        code = default_city_code()
        flow = await pc.track(
            surface="participant_shop", channel="telegram", raw_id=ACTOR,
            goal="shop", entry_type="button", outcome="stepped",
            button="shop_open", screen="shop", step="open",
            delivery_key="busy-1", city=code, season="YL26",
        )
        elapsed = time.perf_counter() - started
        started = time.perf_counter()
        await pc.track(
            surface="participant_shop", channel="telegram", raw_id=ACTOR,
            goal="shop", entry_type="button", outcome="stepped",
            button="shop_open", screen="shop", step="open",
            delivery_key="busy-2",
        )
        waited = time.perf_counter() - started
        return flow, elapsed, waited

    try:
        flow, elapsed, waited = asyncio.run(go())
    finally:
        holder.rollback()
        holder.close()
    assert flow
    assert elapsed < 1
    assert waited < 1
    assert pa.flush(2)
    conn = sqlite3.connect(config.DB_PATH)
    try:
        stored = conn.execute(
            "SELECT city, season FROM interaction_events WHERE city IS NOT NULL"
        ).fetchall()
    finally:
        conn.close()
    assert stored
    assert stored[0][0] == default_city_code()
    assert stored[0][1] == "YL26"


def test_event_id_known_delivery_is_stable_absent_delivery_is_not(monkeypatch):
    frozen = datetime(2026, 1, 1, tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen

    monkeypatch.setattr(pc, "datetime", _Clock)
    monkeypatch.setattr(pc.time, "time_ns", lambda: 1)
    key = b"test-delivery-key"
    alias = "alias"
    same = (
        key, alias, "delivery-1", "open", "stepped", "shop_open", "button", "telegram",
    )
    first = pc._event_id(*same)
    second = pc._event_id(*same)
    missing_a = pc._event_id(
        key, alias, None, "open", "stepped", "shop_open", "button", "telegram",
    )
    missing_b = pc._event_id(
        key, alias, None, "open", "stepped", "shop_open", "button", "telegram",
    )
    other_channel = pc._event_id(
        key, alias, "delivery-1", "open", "stepped", "shop_open", "button", "vk",
    )
    assert first == second
    assert first != other_channel
    assert missing_a != missing_b
    assert first != missing_a


def test_session_expires_after_idle_and_caches_stay_bounded():
    pa.reset_for_tests()
    pc.reset_for_tests()
    pa.configure(enabled=True, hmac_key=b"test-delivery-key", db_path=None)

    async def go():
        await pc.track(
            surface="participant_shop", channel="telegram", raw_id=ACTOR,
            goal="shop", entry_type="button", outcome="stepped",
            button="shop_open", screen="shop", step="open", delivery_key="s-1",
            city="msk", season="YL26",
        )
        alias = next(iter(pc._SESSIONS))
        first = pc._SESSIONS[alias][0]
        await pc.track(
            surface="participant_shop", channel="telegram", raw_id=ACTOR,
            goal="shop", entry_type="button", outcome="stepped",
            button="shop_open", screen="shop", step="open", delivery_key="s-2",
            city="msk", season="YL26",
        )
        assert pc._SESSIONS[alias][0] == first
        pc._SESSIONS[alias] = (first, time.monotonic() - pc._SESSION_IDLE_S - 1)
        await pc.track(
            surface="participant_shop", channel="telegram", raw_id=ACTOR,
            goal="shop", entry_type="button", outcome="stepped",
            button="shop_open", screen="shop", step="open", delivery_key="s-3",
            city="msk", season="YL26",
        )
        assert pc._SESSIONS[alias][0] != first

    asyncio.run(go())
    for index in range(pc._CACHE_MAX + 50):
        pc.open_flow("telegram", str(ACTOR), "shop", path=f"p{index}")
    assert len(pc._FLOWS) <= pc._CACHE_MAX
    assert len(pc._SEEN) <= pc._CACHE_MAX
    assert len(pc._SESSIONS) <= pc._CACHE_MAX
    pa.reset_for_tests()
