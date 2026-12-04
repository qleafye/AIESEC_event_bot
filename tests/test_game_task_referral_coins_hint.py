"""PARITY 6.9: категория Referral не молчит, если за приглашённого уже есть баллы.

Предупреждение — одна фраза перед вопросом о баллах задания. Шаг не блокируется,
второго подтверждения нет. Ноль и пусто выключают награду. Город берётся только из
`gt_event_city`, если мастер его уже положил.
"""
import asyncio

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
from domain.cities import per_city_key
from handlers.game import admin_gamification
from handlers.states import GameTaskCreate
from tests._dbtpl import fast_init_db


ADMIN_ID = 941431
HINT = "Приглашённый друг может получить баллы и за это задание, и отдельно за приглашение."
QUESTION = "Сколько баллов за это задание?"
CITY = "spb"


def _run(coro):
    return asyncio.run(coro)


def _db(tmp_path):
    config.DB_PATH = str(tmp_path / "referral_coins_hint.db")
    fast_init_db()
    config.ADMIN_IDS = [ADMIN_ID]


def _state() -> FSMContext:
    return FSMContext(
        storage=MemoryStorage(),
        key=StorageKey(bot_id=1, chat_id=ADMIN_ID, user_id=ADMIN_ID),
    )


class _User:
    def __init__(self, uid):
        self.id = uid


class _Message:
    def __init__(self, text=None):
        self.text = text
        self.from_user = _User(ADMIN_ID)
        self.answers_sent = []

    async def answer(self, text, parse_mode=None, reply_markup=None):
        self.answers_sent.append(text)
        self.text = text


class _Callback:
    def __init__(self, data):
        self.data = data
        self.from_user = _User(ADMIN_ID)
        self.message = _Message()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


def _pick(category, *, city=None):
    state = _state()
    if city is not None:
        _run(state.update_data(gt_event_city=city))
    callback = _Callback(f"gtcat:{category}")
    _run(admin_gamification.game_task_category_step(callback, state))
    return state, callback


def test_referral_reward_on_warns_and_continues_to_coins(tmp_path):
    _db(tmp_path)
    _run(db.set_setting("ambassador_referral_coins", "50"))
    state, callback = _pick("Referral")
    text = callback.message.answers_sent[-1]
    assert text == f"{HINT}\n\n{QUESTION}"
    assert "ambassador_referral_coins" not in text
    assert _run(state.get_state()) == GameTaskCreate.coins
    assert _run(state.get_data())["gt_category"] == "Referral"
    assert callback.answers == [(None, False)]
    coins = _Message(text="30")
    _run(admin_gamification.game_task_coins_step(coins, state))
    assert _run(state.get_state()) == GameTaskCreate.proof_type
    assert _run(state.get_data())["gt_coins"] == 30


def test_referral_reward_off_has_no_extra_phrase(tmp_path):
    _db(tmp_path)
    state, callback = _pick("Referral")
    assert callback.message.answers_sent[-1] == QUESTION
    for raw in ("0", ""):
        _run(db.set_setting("ambassador_referral_coins", raw))
        state, callback = _pick("Referral")
        assert callback.message.answers_sent[-1] == QUESTION
        assert _run(state.get_state()) == GameTaskCreate.coins


def test_other_category_with_reward_on_has_no_phrase(tmp_path):
    _db(tmp_path)
    _run(db.set_setting("ambassador_referral_coins", "50"))
    state, callback = _pick("Light")
    assert callback.message.answers_sent[-1] == QUESTION
    assert HINT not in callback.message.answers_sent[-1]
    assert _run(state.get_state()) == GameTaskCreate.coins


def test_city_in_state_reads_that_city_reward(tmp_path):
    _db(tmp_path)
    _run(db.set_setting("event_city_enabled", "on"))
    _run(db.set_setting("ambassador_referral_coins", "0"))
    city_key = per_city_key("ambassador_referral_coins", CITY)
    assert city_key
    _run(db.set_setting(city_key, "40"))
    _state_on, callback_on = _pick("Referral", city=CITY)
    assert callback_on.message.answers_sent[-1] == f"{HINT}\n\n{QUESTION}"
    assert _run(_state_on.get_state()) == GameTaskCreate.coins
    _run(db.set_setting("ambassador_referral_coins", "50"))
    _run(db.set_setting(city_key, "0"))
    _state_off, callback_off = _pick("Referral", city=CITY)
    assert callback_off.message.answers_sent[-1] == QUESTION
    assert _run(_state_off.get_state()) == GameTaskCreate.coins


def test_without_city_in_state_reads_global_not_city_override(tmp_path):
    _db(tmp_path)
    _run(db.set_setting("event_city_enabled", "on"))
    _run(db.set_setting("ambassador_referral_coins", "0"))
    city_key = per_city_key("ambassador_referral_coins", CITY)
    _run(db.set_setting(city_key, "40"))
    _state_global, callback = _pick("Referral")
    assert callback.message.answers_sent[-1] == QUESTION
    assert _run(_state_global.get_state()) == GameTaskCreate.coins
