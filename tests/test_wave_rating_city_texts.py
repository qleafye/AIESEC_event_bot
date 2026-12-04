"""Город делегата на ответах show_wave_rating.

Флаг у ключей уже стоит. Кнопка «Назад» городская на экране закрывающейся волны
и на пустом экране, где нет ни текущей, ни закрывающейся волны.
Пустое поле города совпадает с общим текстом.
"""
import asyncio
import time
from datetime import timedelta

from config import config
from database import db
import domain.cities as cities
from handlers import user_actions as ua_mod
from services.infra.timeutil import msk_now
from tests._dbtpl import fast_init_db


KEYS = (
    "wave_ended_note_text",
    "wave_rating_not_eligible_text",
)

_NOTE = {
    "msk": 970101,
    "spb": 970102,
    "none": 970103,
    "all": 970104,
    "kzn": 970105,
}
_ALERT = {
    "msk": 970201,
    "spb": 970202,
    "none": 970203,
    "all": 970204,
    "kzn": 970205,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_wave_rating_city_texts.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


class _User:
    def __init__(self, uid):
        self.id = uid


class _Message:
    def __init__(self):
        self.edits = []

    async def edit_text(self, text=None, parse_mode=None, reply_markup=None):
        self.edits.append((text, reply_markup))


class _Callback:
    def __init__(self, user_id):
        self.data = "ambwave"
        self.from_user = _User(user_id)
        self.message = _Message()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


def _fmt(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _show(uid):
    callback = _Callback(uid)
    asyncio.run(ua_mod.show_wave_rating(callback))
    return callback


def test_wave_rating_texts_follow_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль на заметке о конце волны, на кнопке «Назад» закрывающейся
    волны, на кнопке «Назад» пустого экрана и на отказе не-участнику."""
    for key in KEYS:
        assert cities.is_per_city(key) is True

    body = _show_wave_source()
    assert 'ui_text("wave_ended_note_text", city)' in body
    assert 'ui_text("wave_rating_not_eligible_text", city)' in body
    assert 'ui_text("game_back_button_text", city)' in body
    assert 'ui_text("game_back_button_text")' not in body

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    words = {
        "wave_ended_note_text": ("ОБЩКОНЕЦ", "МОСКОНЕЦ", "КАЗКОНЕЦ"),
        "wave_rating_not_eligible_text": ("ОБЩОТКАЗ", "МОСОТКАЗ", "КАЗОТКАЗ"),
    }
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(db.set_setting(cities.per_city_key("game_back_button_text", "msk"), "МОСНАЗАД"))
        asyncio.run(db.set_setting(cities.per_city_key("game_back_button_text", "kzn"), "КАЗНАЗАД"))
        for key, (common, msk_word, kzn_word) in words.items():
            asyncio.run(db.set_setting(key, common))
            asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), msk_word))
            asyncio.run(db.set_setting(cities.per_city_key(key, "kzn"), kzn_word))
        asyncio.run(_seed())
        _check_empty_back()
        asyncio.run(_closing_wave())

        _check_note(words["wave_ended_note_text"])
        asyncio.run(_active_wave())
        _check_alert(words["wave_rating_not_eligible_text"])
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _show_wave_source() -> str:
    from pathlib import Path

    src = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    start = src.index("async def show_wave_rating")
    end = src.index("async def ambassador_path_pick")
    return src[start:end]


async def _seed():
    rows = (
        (_NOTE["msk"], "msk", True),
        (_NOTE["spb"], "spb", True),
        (_NOTE["none"], None, True),
        (_NOTE["all"], "*", True),
        (_NOTE["kzn"], "kzn", True),
        (_ALERT["msk"], "msk", False),
        (_ALERT["spb"], "spb", False),
        (_ALERT["none"], None, False),
        (_ALERT["all"], "*", False),
        (_ALERT["kzn"], "kzn", False),
    )
    for uid, city, ambassador in rows:
        await db.add_user({
            "telegram_id": uid,
            "full_name": "D",
            "registration_date": "2026-08-01",
            "event_city": city,
        })
        await db.set_user_status(uid, "approved")
        if ambassador:
            await db.set_ambassador_flag(uid, active=True, at="2020-01-01 00:00:00")


async def _closing_wave():
    now = msk_now()
    wave_id = await db.create_wave(
        _fmt(now - timedelta(days=10)), _fmt(now - timedelta(hours=1)),
    )
    assert await db.set_wave_state(wave_id, "active")
    assert await db.set_wave_state(wave_id, "closing", expected_state="active")


async def _active_wave():
    now = msk_now()
    wave_id = await db.create_wave(
        _fmt(now - timedelta(days=1)), _fmt(now + timedelta(days=5)),
    )
    assert await db.set_wave_state(wave_id, "active")


def _word(triple, kind):
    common, msk_word, kzn_word = triple
    return {"own": msk_word, "common": common, "kzn": kzn_word}[kind]


def _cases(users):
    return (
        ("own", users["msk"]),
        ("common", users["spb"]),
        ("common", users["none"]),
        ("common", users["all"]),
        ("kzn", users["kzn"]),
    )


_CLOSED = "Сейчас нет активной волны"
_BACKS = {"own": "МОСНАЗАД", "common": "◀️ Назад", "kzn": "КАЗНАЗАД"}


def _check_empty_back():
    """Кнопка «Назад» на пустом экране: нет текущей и нет закрывающейся волны."""
    for kind, uid in _cases(_NOTE):
        callback = _show(uid)
        text, kb = callback.message.edits[-1]
        assert _CLOSED in text
        assert callback.answers[-1] == (None, False)
        assert kb.inline_keyboard[0][0].text == _BACKS[kind]
        assert kb.inline_keyboard[0][0].callback_data == "gtasks_back:0"
        assert "МОСНАЗАД" not in text
        assert "КАЗНАЗАД" not in text

    asyncio.run(db.set_setting(cities.per_city_key("game_back_button_text", "msk"), ""))
    callback = _show(_NOTE["msk"])
    text, kb = callback.message.edits[-1]
    assert _CLOSED in text
    assert kb.inline_keyboard[0][0].text == "◀️ Назад"
    asyncio.run(db.set_setting(cities.per_city_key("game_back_button_text", "msk"), "МОСНАЗАД"))

    asyncio.run(db.set_setting("event_city_enabled", "off"))
    callback = _show(_NOTE["msk"])
    text, kb = callback.message.edits[-1]
    assert _CLOSED in text
    assert kb.inline_keyboard[0][0].text == "◀️ Назад"
    asyncio.run(db.set_setting("event_city_enabled", "on"))


def _check_note(triple):
    backs = {"own": "МОСНАЗАД", "common": "◀️ Назад", "kzn": "КАЗНАЗАД"}
    for kind, uid in _cases(_NOTE):
        callback = _show(uid)
        text, kb = callback.message.edits[-1]
        assert triple and _word(triple, kind) in text
        assert callback.answers[-1] == (None, False)
        assert kb.inline_keyboard[0][0].text == backs[kind]
        assert kb.inline_keyboard[0][0].callback_data == "gtasks_back:0"
        assert "МОСНАЗАД" not in text
        assert "КАЗНАЗАД" not in text

    key = "wave_ended_note_text"
    asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), ""))
    callback = _show(_NOTE["msk"])
    assert _word(triple, "common") in callback.message.edits[-1][0]
    assert "МОСКОНЕЦ" not in callback.message.edits[-1][0]
    asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), triple[1]))

    asyncio.run(db.set_setting(cities.per_city_key("game_back_button_text", "msk"), ""))
    callback = _show(_NOTE["msk"])
    assert callback.message.edits[-1][1].inline_keyboard[0][0].text == "◀️ Назад"
    asyncio.run(db.set_setting(cities.per_city_key("game_back_button_text", "msk"), "МОСНАЗАД"))

    asyncio.run(db.set_setting("event_city_enabled", "off"))
    callback = _show(_NOTE["msk"])
    assert _word(triple, "common") in callback.message.edits[-1][0]
    assert "МОСКОНЕЦ" not in callback.message.edits[-1][0]
    assert callback.message.edits[-1][1].inline_keyboard[0][0].text == "◀️ Назад"
    asyncio.run(db.set_setting("event_city_enabled", "on"))


def _check_alert(triple):
    for kind, uid in _cases(_ALERT):
        callback = _show(uid)
        assert callback.answers[-1] == (_word(triple, kind), True)
        assert callback.message.edits == []

    key = "wave_rating_not_eligible_text"
    asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), ""))
    callback = _show(_ALERT["msk"])
    assert callback.answers[-1] == (_word(triple, "common"), True)
    asyncio.run(db.set_setting(cities.per_city_key(key, "msk"), triple[1]))

    asyncio.run(db.set_setting("event_city_enabled", "off"))
    callback = _show(_ALERT["msk"])
    assert callback.answers[-1] == (_word(triple, "common"), True)
    asyncio.run(db.set_setting("event_city_enabled", "on"))
