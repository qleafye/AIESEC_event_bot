"""Город делегата на текстах экрана «Информация о форуме».

Город уже считается для `info_lines`. Тот же `code` уходит в три текста экрана.
Второго поиска нет. Подпись времени на строках читается через `ui_text` с этим городом.
Пустое поле города сводится к городу по умолчанию, поэтому своя фраза стоит
на другом городе.
"""
import asyncio
import time
from pathlib import Path

from config import config
from database import db
import domain.cities as cities
from handlers import user_actions as ua_mod
from tests._dbtpl import fast_init_db


TITLE = "info_screen_title_text"
PENDING = "info_pending_text"
CHOOSE = "info_choose_text"
DATE = "12 марта"
PLACE = "Технопарк"
KEYS = (TITLE, PENDING, CHOOSE)

_USERS = {
    "spb": 980301,
    "msk": 980302,
    "none": 980303,
    "all": 980304,
    "kzn": 980305,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_info_menu_city_texts.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


class _User:
    def __init__(self, uid):
        self.id = uid


class _Message:
    def __init__(self, uid):
        self.from_user = _User(uid)
        self.answers = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.answers.append((text, reply_markup, parse_mode))


def test_info_menu_texts_follow_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на заголовке, «пока заполняется» и «выбери кнопку»."""
    for key in KEYS:
        assert cities.is_per_city(key) is True
    assert cities.is_per_city("info_date_label_text") is True
    assert cities.is_per_city("info_place_label_text") is True
    assert cities.is_per_city("info_time_label_text") is True

    src = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    for key in KEYS:
        assert src.count(f'"{key}"') == 1
        assert f"ui_tr('{key}'" not in src
        assert f'ui_tr("{key}"' not in src

    body = _slice("async def show_info_menu", "async def info_date")
    assert body.count("_delegate_city") == 1
    assert "code = await _delegate_city(message.from_user.id)" in body
    assert "await info_lines(code, tr)" in body
    assert "await info_lines(await _delegate_city" not in body
    assert 'ui_text("info_screen_title_text", code)' in body
    assert 'ui_text("info_pending_text", code)' in body
    assert 'ui_text("info_choose_text", code)' in body
    assert "html.escape(tr(await ui_text(" in body

    lines_src = Path("services/forum/event_info.py").read_text(encoding="utf-8")
    for key in KEYS:
        assert key not in lines_src
    assert 'ui_text("info_date_label_text", code)' in lines_src
    assert 'ui_text("info_time_label_text", code)' in lines_src
    assert 'ui_text("info_place_label_text", code)' in lines_src
    assert "ui_tr('info_date_label_text'" not in lines_src
    assert "ui_tr('info_time_label_text'" not in lines_src
    assert "ui_tr('info_place_label_text'" not in lines_src

    date_body = _slice("async def info_date", "async def info_place")
    place_body = _slice("async def info_place", "async def show_program")
    for key in KEYS:
        assert key not in date_body
        assert key not in place_body

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    titles = ("ОБЩЗАГ", "СПБ<ЗАГ>", "КАЗЗАГ")
    pending = ("ОБЩЖДЁМ", "СПБ<ЖДЁМ>", "КАЗЖДЁМ")
    choose = ("ОБЩКНОП", "СПБ<КНОП>", "КАЗКНОП")
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(_set_phrase(TITLE, *titles))
        asyncio.run(_set_phrase(PENDING, *pending))
        asyncio.run(_set_phrase(CHOOSE, *choose))
        asyncio.run(_seed())

        asyncio.run(_set_fact("event_date", DATE))
        _check_title(titles)
        asyncio.run(db.set_setting(cities.per_city_key(TITLE, "spb"), ""))
        _expect_title(_USERS["spb"], titles[0])
        asyncio.run(db.set_setting(cities.per_city_key(TITLE, "spb"), titles[1]))
        asyncio.run(db.set_setting("event_city_enabled", "off"))
        _expect_title(_USERS["spb"], titles[0])
        asyncio.run(db.set_setting("event_city_enabled", "on"))

        asyncio.run(_set_fact("event_date", ""))
        asyncio.run(_set_fact("event_place_name", PLACE))
        _check_title(titles, marker=PLACE)
        asyncio.run(_clear_facts())

        _check_empty(pending, choose)
        asyncio.run(db.set_setting(cities.per_city_key(PENDING, "spb"), ""))
        _expect_empty(_USERS["spb"], pending[0], "СПБ&lt;КНОП&gt;")
        asyncio.run(db.set_setting(cities.per_city_key(PENDING, "spb"), pending[1]))
        asyncio.run(db.set_setting(cities.per_city_key(CHOOSE, "spb"), ""))
        _expect_empty(_USERS["spb"], "СПБ&lt;ЖДЁМ&gt;", choose[0])
        asyncio.run(db.set_setting(cities.per_city_key(CHOOSE, "spb"), choose[1]))
        asyncio.run(db.set_setting("event_city_enabled", "off"))
        _expect_empty(_USERS["spb"], pending[0], choose[0])
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _slice(start_def: str, end_def: str) -> str:
    src = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    return src[src.index(start_def):src.index(end_def)]


async def _set_fact(key: str, value: str):
    await db.set_setting(key, value)
    for code in ("msk", "spb", "kzn"):
        await db.set_setting(cities.per_city_key(key, code), value)


async def _clear_facts():
    for key in ("event_date", "event_time", "event_place_name", "event_place_address", "forum_date"):
        await _set_fact(key, "")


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


def _shown(uid):
    message = _Message(uid)
    asyncio.run(ua_mod.show_info_menu(message))
    assert len(message.answers) == 1
    text, markup, parse_mode = message.answers[0]
    assert parse_mode == "HTML"
    assert markup is not None
    return text


def _shown_title(triple, kind):
    raw = _word(triple, kind)
    if raw == "СПБ<ЗАГ>":
        return "СПБ&lt;ЗАГ&gt;"
    return raw


def _expect_title(uid, phrase, marker=DATE):
    text = _shown(uid)
    assert text.split("\n", 1)[0] == f"<b>{phrase}</b>"
    assert marker in text
    assert "пока заполняется" not in text
    assert "Выбери, что тебя интересует" not in text
    assert "ОБЩЖДЁМ" not in text
    assert "ОБЩКНОП" not in text


def _check_title(triple, marker=DATE):
    shown = {"own": _shown_title(triple, "own"), "common": triple[0], "kzn": triple[2]}
    for kind, uid in _cases():
        _expect_title(uid, shown[kind], marker)
        text = _shown(uid)
        for other in shown.values():
            if other != shown[kind]:
                assert other not in text


def _expect_empty(uid, pending, choose):
    text = _shown(uid)
    assert text == f"{pending}\n\n{choose}"
    assert DATE not in text
    assert PLACE not in text
    assert "<b>" not in text


def _check_empty(pending, choose):
    shown_pending = {"own": "СПБ&lt;ЖДЁМ&gt;", "common": pending[0], "kzn": pending[2]}
    shown_choose = {"own": "СПБ&lt;КНОП&gt;", "common": choose[0], "kzn": choose[2]}
    for kind, uid in _cases():
        _expect_empty(uid, shown_pending[kind], shown_choose[kind])
