"""Неизвестный аргумент /start не начинает регистрацию. Известные входы остаются."""
import asyncio

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
from handlers import registration as reg
from handlers.reg.start_payload import UNKNOWN_START_TEXT, known_start_payload
from tests._dbtpl import fast_init_db

APPROVED = 910001
NEWCOMER = 910002


def _use_tmp_db(tmp_path):
    config.DB_PATH = str(tmp_path / "test_start_payload.db")
    fast_init_db()
    config.ADMIN_IDS = []


def _state(uid):
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


class _User:
    def __init__(self, uid):
        self.id = uid
        self.username = "delegate"


class _Msg:
    def __init__(self, uid):
        self.from_user = _User(uid)
        self.chat = self.from_user
        self.sent = []

    async def answer(self, text=None, reply_markup=None, **kwargs):
        self.sent.append(text)

    async def answer_photo(self, *args, **kwargs):
        self.sent.append("<photo>")


class _Cmd:
    def __init__(self, args):
        self.args = args


def test_known_routes_stay_known():
    assert known_start_payload(None) is True
    assert known_start_payload("") is True
    assert known_start_payload("  ") is True
    for token in (
        "continue", "edit", "sessions", "quiz", "app",
        "party_over", "party_noover", "12345", "amb_77", "src_vk",
        "vol_abc", "walkin", "walkin_spb", "survey_3",
    ):
        assert known_start_payload(token) is True
    assert known_start_payload("city_msk") is True
    assert known_start_payload("city_no_such") is False
    assert known_start_payload("editorial") is False
    assert known_start_payload("meetup_old") is False
    assert known_start_payload("survey_\u00b2") is False


def _event_count(uid):
    async def go():
        async with db._connect() as conn:
            cur = await conn.execute(
                "SELECT COUNT(*) FROM reg_events WHERE telegram_id = ?", (uid,)
            )
            row = await cur.fetchone()
            return row[0]
    return asyncio.run(go())


def test_unknown_start_approved_has_no_registration_side_effects(tmp_path):
    _use_tmp_db(tmp_path)

    async def go():
        await db.add_user({
            "telegram_id": APPROVED, "full_name": "Approved",
            "registration_date": "2026-08-01", "status": "approved",
        })
        await db.set_user_status(APPROVED, "approved")
        msg = _Msg(APPROVED)
        state = _state(APPROVED)
        await state.update_data(keep="yes")
        await reg.cmd_start(msg, state, bot=object(), command=_Cmd("meetup_old"))
        user = await db.get_user(APPROVED)
        data = await state.get_data()
        return msg.sent, user["status"], data

    sent, status, data = asyncio.run(go())
    assert sent == [UNKNOWN_START_TEXT]
    assert "/start" in UNKNOWN_START_TEXT
    assert status == "approved"
    assert data == {"keep": "yes"}
    assert _event_count(APPROVED) == 0
    assert asyncio.run(db.get_reg_started_track(APPROVED)) is None


def test_unknown_start_newcomer_has_no_registration_side_effects(tmp_path):
    _use_tmp_db(tmp_path)

    async def go():
        msg = _Msg(NEWCOMER)
        state = _state(NEWCOMER)
        await reg.cmd_start(msg, state, bot=object(), command=_Cmd("city_no_such"))
        return msg.sent, await db.get_user(NEWCOMER), await state.get_data()

    sent, user, data = asyncio.run(go())
    assert sent == [UNKNOWN_START_TEXT]
    assert user is None
    assert data == {}
    assert _event_count(NEWCOMER) == 0
    assert asyncio.run(db.get_reg_started_track(NEWCOMER)) is None
