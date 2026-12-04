"""Город делегата на кнопках «Да, выйти» и «Отмена».

Флаг уже стоит. Других чтений нет. Текст подтверждения в той же функции
уже читался с городом и не меняется. Кнопка выхода с экрана ссылки и
текст «готово» не в этой карточке.
"""
import asyncio
import time
from pathlib import Path

from config import config
from database import db
import domain.cities as cities
from domain.settings.schema import SETTINGS_SCHEMA
from handlers import user_actions as ua_mod
from tests._dbtpl import fast_init_db


YES = "ambassador_leave_confirm_yes_button_text"
NO = "ambassador_leave_confirm_no_button_text"
CONFIRM = "ambassador_leave_confirm_text"

_USERS = {
    "msk": 990101,
    "spb": 990102,
    "none": 990103,
    "all": 990104,
    "kzn": 990105,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_ambassador_leave_confirm_buttons_city.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


class _User:
    def __init__(self, uid):
        self.id = uid


class _Message:
    def __init__(self):
        self.edits = []

    async def edit_text(self, text=None, parse_mode=None, reply_markup=None):
        labels = []
        data = []
        if reply_markup is not None:
            for row in reply_markup.inline_keyboard:
                for button in row:
                    labels.append(button.text)
                    data.append(button.callback_data)
        self.edits.append((text, tuple(labels), tuple(data)))


class _Callback:
    def __init__(self, user_id):
        self.data = "ambleave"
        self.from_user = _User(user_id)
        self.message = _Message()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


def test_leave_confirm_buttons_follow_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на обеих кнопках. Текст подтверждения остаётся прежним."""
    assert cities.is_per_city(YES) is True
    assert cities.is_per_city(NO) is True

    body = _slice("async def ambassador_leave_start", "async def ambassador_leave_cancel")
    assert 'city = (await get_user(callback.from_user.id) or {}).get("event_city")' in body
    assert 'get_setting_typed_for_city("ambassador_leave_confirm_text", city)' in body
    assert f'ui_text("{YES}", city)' in body
    assert f'ui_text("{NO}", city)' in body
    assert f'ui_text("{YES}")' not in body
    assert f'ui_text("{NO}")' not in body
    assert "ambassador_leave_button_text" not in body
    assert "ambassador_leave_done_text" not in body

    done = _slice("async def ambassador_leave_confirm", "async def ambassador_join")
    assert 'city_text("ambassador_leave_done_text"' in done
    referral = Path("handlers/game/referral_screen.py").read_text(encoding="utf-8")
    assert '_tr_key("ambassador_leave_button_text", lang, tr_map, city)' in referral

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    yes_words = ("ОБЩДА", "МОСДА", "КАЗДА")
    no_words = ("ОБЩНЕТ", "МОСНЕТ", "КАЗНЕТ")
    confirm = SETTINGS_SCHEMA[CONFIRM]["default"]
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(db.set_setting(YES, yes_words[0]))
        asyncio.run(db.set_setting(NO, no_words[0]))
        asyncio.run(db.set_setting(cities.per_city_key(YES, "msk"), yes_words[1]))
        asyncio.run(db.set_setting(cities.per_city_key(NO, "msk"), no_words[1]))
        asyncio.run(db.set_setting(cities.per_city_key(YES, "kzn"), yes_words[2]))
        asyncio.run(db.set_setting(cities.per_city_key(NO, "kzn"), no_words[2]))
        asyncio.run(_seed_users())

        _check_both(yes_words, no_words, confirm)

        asyncio.run(db.set_setting(cities.per_city_key(YES, "msk"), ""))
        asyncio.run(db.set_setting(cities.per_city_key(NO, "msk"), ""))
        _expect(_USERS["msk"], yes_words[0], no_words[0], confirm)
        asyncio.run(db.set_setting(cities.per_city_key(YES, "msk"), yes_words[1]))
        asyncio.run(db.set_setting(cities.per_city_key(NO, "msk"), no_words[1]))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        _expect(_USERS["msk"], yes_words[0], no_words[0], confirm)
        asyncio.run(db.set_setting("event_city_enabled", "on"))
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _slice(start_def: str, end_def: str) -> str:
    src = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    return src[src.index(start_def):src.index(end_def)]


async def _seed_users():
    rows = (
        (_USERS["msk"], "msk"),
        (_USERS["spb"], "spb"),
        (_USERS["none"], None),
        (_USERS["all"], "*"),
        (_USERS["kzn"], "kzn"),
    )
    for uid, city in rows:
        await db.add_user({
            "telegram_id": uid,
            "full_name": "D",
            "registration_date": "2026-08-01",
            "event_city": city,
        })
        await db.set_user_status(uid, "approved")


def _pair(yes_words, no_words, kind):
    common_yes, msk_yes, kzn_yes = yes_words
    common_no, msk_no, kzn_no = no_words
    table = {
        "own": (msk_yes, msk_no),
        "common": (common_yes, common_no),
        "kzn": (kzn_yes, kzn_no),
    }
    return table[kind]


def _cases():
    return (
        ("own", _USERS["msk"]),
        ("common", _USERS["spb"]),
        ("common", _USERS["none"]),
        ("common", _USERS["all"]),
        ("kzn", _USERS["kzn"]),
    )


def _expect(uid, yes, no, confirm):
    callback = _Callback(uid)
    asyncio.run(ua_mod.ambassador_leave_start(callback))
    assert callback.message.edits == [(confirm, (yes, no), ("ambleave_go", "ambleave_no"))]
    assert callback.answers == [(None, False)]


def _check_both(yes_words, no_words, confirm):
    for kind, uid in _cases():
        yes, no = _pair(yes_words, no_words, kind)
        _expect(uid, yes, no, confirm)
