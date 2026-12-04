"""Город делегата на алертах и кнопке ответа на частый вопрос.

Город — один вызов `_delegate_city_for_faq`, выше проверки битого id.
Другого чтения нет. `_delegate_city_for_faq` сводит отсутствие города и «*»
к городу по умолчанию, а при выключенном модуле возвращает None, поэтому
своя фраза стоит не на городе по умолчанию.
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


NOT_FOUND_KEY = "faq_question_not_found_text"
GONE_KEY = "faq_question_gone_text"
BACK_KEY = "faq_back_button_text"
VISIBLE_Q = "Где проходит форум?"
HIDDEN_Q = "Что взять с собой?"

_USERS = {
    "spb": 981301,
    "msk": 981302,
    "none": 981303,
    "all": 981304,
    "kzn": 981305,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_faq_answer_city_texts.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


class _User:
    def __init__(self, uid):
        self.id = uid


class _Message:
    def __init__(self, uid):
        self.from_user = _User(uid)
        self.text_edited = None
        self.edit_markup = None

    async def edit_text(self, text, parse_mode=None, reply_markup=None):
        self.text_edited = text
        self.edit_markup = reply_markup


class _Callback:
    def __init__(self, uid, data):
        self.data = data
        self.from_user = _User(uid)
        self.message = _Message(uid)
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


def test_faq_answer_texts_follow_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на алерте «вопрос недоступен» и на кнопке «К вопросам»."""
    assert cities.is_per_city(NOT_FOUND_KEY) is True
    assert cities.is_per_city(GONE_KEY) is True
    assert cities.is_per_city(BACK_KEY) is True
    assert SETTINGS_SCHEMA[NOT_FOUND_KEY]["group"] == "event"
    assert SETTINGS_SCHEMA[GONE_KEY]["group"] == "event"
    assert SETTINGS_SCHEMA[BACK_KEY]["group"] == "event"
    for key in ("faq_ask_button_text", "faq_empty_text"):
        assert cities.is_per_city(key) is True, key

    schema = Path("domain/settings/schema.py").read_text(encoding="utf-8")
    loop = schema[schema.index("for _del_meta in _DELEGATE_TEXT_SCHEMA.values()"):schema.index("del _del_meta")]
    assert NOT_FOUND_KEY not in loop and GONE_KEY not in loop and BACK_KEY not in loop

    body = _slice("async def faq_open_answer", "async def faq_ask")
    assert body.count("_delegate_city_for_faq") == 1
    assert body.index("city = await _delegate_city_for_faq") < body.index(
        'ui_text("faq_question_not_found_text", city)'
    )
    assert 'reg_i18n.tr_text(await ui_text("faq_question_not_found_text", city), lang, tr_map)' in body
    assert 'html.escape(await ui_text("faq_question_not_found_text"' not in body
    assert 'reg_i18n.tr_text(await ui_text("faq_question_gone_text", city), lang, tr_map)' in body
    assert 'reg_i18n.tr_text(await ui_text("faq_back_button_text", city), lang, tr_map)' in body
    assert 'html.escape(await ui_text("faq_question_gone_text"' not in body
    assert 'html.escape(await ui_text("faq_back_button_text"' not in body
    assert 'get_setting_typed_for_city("faq_ask_button_text", city)' in body
    assert 'get_setting_typed("faq_ask_button_text")' not in body
    assert 'ui_text("faq_ask_button_text"' not in body

    screen = _slice("async def faq_screen", "async def _start_question_form")
    assert screen.count('get_setting_typed_for_city("faq_empty_text", city_code)') == 1
    assert screen.count('get_setting_typed_for_city("faq_ask_button_text", city_code)') == 2
    assert 'get_setting_typed("faq_empty_text")' not in screen
    assert 'get_setting_typed("faq_ask_button_text")' not in screen
    assert 'ui_text("faq_empty_text"' not in screen
    assert 'ui_text("faq_ask_button_text"' not in screen

    mini = Path("miniapp/routers/faq.py").read_text(encoding="utf-8")
    mini_list = mini[mini.index("async def faq_list"):mini.index("class FaqIn")]
    assert mini_list.count("_delegate_city") == 1
    assert 'i18n.tr_setting_for_city("faq_empty_text", city, lang, tr_map)' in mini_list
    assert 'i18n.tr_setting("faq_empty_text"' not in mini_list
    assert 'i18n.tr(row["question"], lang, tr_map)' in mini_list
    assert 'i18n.tr(row["answer"], lang, tr_map)' in mini_list
    assert "get_setting_typed_for_city" not in mini

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    gone = ("ОБЩНЕТ", "СПБ<НЕТ>", "КАЗНЕТ")
    back = ("ОБЩНАЗАД", "СПБ<НАЗАД>", "КАЗНАЗАД")
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        # Своя фраза у spb, не у города по умолчанию: отсутствие города и «*»
        # _delegate_city_for_faq сводит к нему, и они увидели бы чужую фразу.
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(_set_phrase(GONE_KEY, *gone))
        asyncio.run(_set_phrase(BACK_KEY, *back))
        visible_id, hidden_id = asyncio.run(_seed())

        _check_both(gone, back, visible_id, hidden_id)

        broken = _open(_USERS["spb"], "faq_q:nope")
        assert broken.answers == [(SETTINGS_SCHEMA["faq_question_not_found_text"]["default"], True)]
        assert gone[1] not in broken.answers[0][0]

        asyncio.run(db.set_setting(cities.per_city_key(GONE_KEY, "spb"), ""))
        alert, button = _pair(_USERS["spb"], visible_id, hidden_id)
        assert alert == gone[0] and button == back[1]
        assert gone[1] not in alert
        asyncio.run(db.set_setting(cities.per_city_key(GONE_KEY, "spb"), gone[1]))
        asyncio.run(db.set_setting(cities.per_city_key(BACK_KEY, "spb"), ""))
        alert, button = _pair(_USERS["spb"], visible_id, hidden_id)
        assert alert == gone[1] and button == back[0]
        assert back[1] not in button
        asyncio.run(db.set_setting(cities.per_city_key(BACK_KEY, "spb"), back[1]))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        for _kind, uid in _cases():
            alert, button = _pair(uid, visible_id, hidden_id)
            assert alert == gone[0] and button == back[0]
            assert gone[1] not in alert and gone[2] not in alert
            assert back[1] not in button and back[2] not in button
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        alert, button = _pair(_USERS["kzn"], visible_id, hidden_id)
        assert alert == gone[2] and button == back[2]
        alert, button = _pair(_USERS["spb"], visible_id, hidden_id)
        assert alert == gone[1] and button == back[1]
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _slice(start_def: str, end_def: str) -> str:
    src = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    return src[src.index(start_def):src.index(end_def)]


async def _set_phrase(key: str, common: str, spb: str, kzn: str):
    await db.set_setting(key, common)
    await db.set_setting(cities.per_city_key(key, "spb"), spb)
    await db.set_setting(cities.per_city_key(key, "kzn"), kzn)


async def _seed():
    rows = (
        (_USERS["spb"], "spb"),
        (_USERS["msk"], "msk"),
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
    visible = await db.create_faq_item(
        city=None, question=VISIBLE_Q, answer="В зале.", created_by=1,
    )
    hidden = await db.create_faq_item(
        city="ekb", question=HIDDEN_Q, answer="Не видно.", created_by=1,
    )
    return visible, hidden


def _word(triple, kind):
    common, spb_word, kzn_word = triple
    return {"own": spb_word, "common": common, "kzn": kzn_word}[kind]


def _cases():
    return (
        ("own", _USERS["spb"]),
        ("common", _USERS["msk"]),
        ("common", _USERS["none"]),
        ("common", _USERS["all"]),
        ("kzn", _USERS["kzn"]),
    )


def _open(uid, data):
    if isinstance(data, int):
        data = f"faq_q:{data}"
    callback = _Callback(uid, data)
    asyncio.run(ua_mod.faq_open_answer(callback))
    return callback


def _button(callback):
    row = callback.message.edit_markup.inline_keyboard[0][0]
    assert row.callback_data == "faq_list:0"
    assert VISIBLE_Q.rstrip("?") in (callback.message.text_edited or "")
    return row.text


def _alert(callback):
    assert callback.answers and callback.answers[0][1] is True
    return callback.answers[0][0]


def _pair(uid, visible_id, hidden_id):
    return _alert(_open(uid, hidden_id)), _button(_open(uid, visible_id))


def _check_both(gone, back, visible_id, hidden_id):
    for kind, uid in _cases():
        alert, button = _pair(uid, visible_id, hidden_id)
        assert alert == _word(gone, kind), (kind, uid, alert)
        assert button == _word(back, kind), (kind, uid, button)


def test_faq_question_not_found_follows_delegate_city(tmp_path):
    """Битый номер вопроса: свой город, чужой, пустое поле, отсутствие города,
    «все города», выключенный город и выключенный модуль."""
    phrase = ("ОБЩНОМЕР", "СПБНОМЕР", "КАЗНОМЕР")
    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(_set_phrase(NOT_FOUND_KEY, *phrase))
        asyncio.run(_seed())

        for kind, uid in _cases():
            assert _broken(uid) == _word(phrase, kind), (kind, uid)

        asyncio.run(db.set_setting(cities.per_city_key(NOT_FOUND_KEY, "spb"), ""))
        empty = _broken(_USERS["spb"])
        assert empty == phrase[0]
        assert phrase[1] not in empty
        asyncio.run(db.set_setting(cities.per_city_key(NOT_FOUND_KEY, "spb"), phrase[1]))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        for _kind, uid in _cases():
            alert = _broken(uid)
            assert alert == phrase[0]
            assert phrase[1] not in alert and phrase[2] not in alert
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        assert _broken(_USERS["kzn"]) == phrase[2]
        assert _broken(_USERS["spb"]) == phrase[1]
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _broken(uid):
    callback = _open(uid, "faq_q:nope")
    assert callback.message.text_edited is None
    return _alert(callback)


ASK_KEY = "faq_ask_button_text"


def test_faq_open_answer_ask_button_follows_delegate_city(tmp_path):
    """Кнопка «спросить» под открытым ответом, когда пункт есть: свой город, чужой,
    пустое поле, отсутствие города, «все города», выключенный город и выключенный модуль.
    Своя подпись не на городе по умолчанию: отсутствие города и «*» сводятся к нему."""
    phrase = ("ОБЩКНОПКА", "СПБКНОПКА", "КАЗКНОПКА")
    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(_set_phrase(ASK_KEY, *phrase))
        visible_id, _hidden_id = asyncio.run(_seed())

        for kind, uid in _cases():
            assert _ask_on_open(uid, visible_id) == _word(phrase, kind), (kind, uid)

        asyncio.run(db.set_setting(cities.per_city_key(ASK_KEY, "spb"), ""))
        empty = _ask_on_open(_USERS["spb"], visible_id)
        assert empty == phrase[0]
        assert phrase[1] not in empty
        asyncio.run(db.set_setting(cities.per_city_key(ASK_KEY, "spb"), phrase[1]))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        for _kind, uid in _cases():
            button = _ask_on_open(uid, visible_id)
            assert button == phrase[0], (uid, button)
            assert phrase[1] not in button and phrase[2] not in button
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        assert _ask_on_open(_USERS["kzn"], visible_id) == phrase[2]
        assert _ask_on_open(_USERS["spb"], visible_id) == phrase[1]
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _ask_on_open(uid, visible_id):
    callback = _open(uid, visible_id)
    row = callback.message.edit_markup.inline_keyboard[1][0]
    assert row.callback_data == "faq_ask"
    assert VISIBLE_Q.rstrip("?") in (callback.message.text_edited or "")
    return row.text


EMPTY_KEY = "faq_empty_text"


def test_faq_list_empty_text_follows_delegate_city(tmp_path):
    """Поле empty_text списка мини-приложения: свой город, чужой, пустое поле,
    отсутствие города, «все города», выключенный город и выключенный модуль.
    Своя фраза не на городе по умолчанию: отсутствие города и «*» сводятся к нему.
    Выключенный модуль — `_delegate_city` возвращает None."""
    phrase = ("ОБЩМИНИ", "СПБМИНИ", "КАЗМИНИ")
    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(_set_phrase(EMPTY_KEY, *phrase))
        asyncio.run(_seed_people())

        for kind, uid in _cases():
            assert _empty_text(uid) == _word(phrase, kind), (kind, uid)

        asyncio.run(db.set_setting(cities.per_city_key(EMPTY_KEY, "spb"), ""))
        empty = _empty_text(_USERS["spb"])
        assert empty == phrase[0]
        assert phrase[1] not in empty
        asyncio.run(db.set_setting(cities.per_city_key(EMPTY_KEY, "spb"), phrase[1]))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        for _kind, uid in _cases():
            text = _empty_text(uid)
            assert text == phrase[0], (uid, text)
            assert phrase[1] not in text and phrase[2] not in text
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        assert _empty_text(_USERS["kzn"]) == phrase[2]
        assert _empty_text(_USERS["spb"]) == phrase[1]
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


async def _seed_people():
    rows = (
        (_USERS["spb"], "spb"),
        (_USERS["msk"], "msk"),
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


def _empty_text(uid):
    from miniapp.deps import Principal
    from miniapp.routers.faq import faq_list

    principal = Principal(telegram_id=uid, via="cookie", caps=frozenset(), city=None)
    payload = asyncio.run(faq_list(principal))
    assert payload["items"] == []
    return payload["empty_text"]
