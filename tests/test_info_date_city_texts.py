"""Город делегата на фразе даты, тексте «пока уточняется» и подписи времени.

Город уже в `code` из `_delegate_city`. Подпись времени на кнопке читается
с этим городом. Экран информации всё ещё берёт её через `ui_tr` без города.
Пустое начало фразы после шаблона — «Форум пройдет» или «Конференция пройдет».
`_delegate_city` сводит отсутствие города и «*» к городу по умолчанию, поэтому
своя подпись стоит не на нём.
"""
import asyncio
import time
from pathlib import Path

from config import config
from database import db
import domain.cities as cities
from handlers import user_actions as ua_mod
from tests._dbtpl import fast_init_db


LEAD = "info_date_lead_text"
PENDING = "info_date_pending_text"
TIME = "info_time_label_text"
DATE = "12 марта"
WHEN = "10:00"

_USERS = {
    "spb": 980101,
    "msk": 980102,
    "none": 980103,
    "all": 980104,
    "kzn": 980105,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_info_date_city_texts.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


class _User:
    def __init__(self, uid):
        self.id = uid


class _Message:
    def __init__(self):
        self.answers = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.answers.append((text, reply_markup, parse_mode))


class _Callback:
    def __init__(self, uid):
        self.from_user = _User(uid)
        self.message = _Message()
        self.answered = False

    async def answer(self, *args, **kwargs):
        self.answered = True


def test_info_date_texts_follow_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на начале фразы и на «пока уточняется»."""
    assert cities.is_per_city(LEAD) is True
    assert cities.is_per_city(PENDING) is True
    assert cities.is_per_city("info_time_label_text") is True

    body = _slice("async def info_date", "async def info_place")
    assert body.count("_delegate_city") == 1
    assert "code = await _delegate_city(callback.from_user.id)" in body
    assert 'ui_text("info_date_lead_text", code)' in body
    assert 'ui_text("info_date_pending_text", code)' in body
    assert 'ui_text("info_date_lead_text")' not in body
    assert 'ui_tr("info_date_pending_text"' not in body
    assert 'html.escape(tr(await ui_text("info_date_pending_text", code)))' in body
    assert 'or ("Конференция пройдет"' in body
    assert '"Форум пройдет"' in body
    assert 'html.escape(tr(await ui_text("info_time_label_text", code)))' in body
    assert "ui_tr('info_time_label_text'" not in body
    assert "ui_text('info_time_label_text'" not in body
    assert "info_lines" not in body

    place = _slice("async def info_place", "async def show_program")
    assert "info_date_lead_text" not in place
    assert "info_date_pending_text" not in place

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    lead_words = ("ОБЩФРАЗА", "СПБФРАЗА", "КАЗФРАЗА")
    pending_words = ("ОБЩЖДЁМ", "СПБ<ЖДЁМ>", "КАЗЖДЁМ")
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        # _delegate_city сводит отсутствие города и «*» к городу по умолчанию.
        # Своя фраза стоит у spb, не у него: иначе эти двое увидели бы её.
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(_set_dates(DATE))
        asyncio.run(_set_phrase(LEAD, *lead_words))
        asyncio.run(_set_phrase(PENDING, *pending_words))
        asyncio.run(_seed())

        _check_lead(lead_words)
        asyncio.run(db.set_setting(cities.per_city_key(LEAD, "spb"), ""))
        _expect_lead(_USERS["spb"], lead_words[0])
        asyncio.run(db.set_setting(cities.per_city_key(LEAD, "spb"), lead_words[1]))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        _expect_lead(_USERS["spb"], lead_words[0])
        asyncio.run(db.set_setting("event_city_enabled", "on"))

        asyncio.run(_clear_phrase(LEAD))
        _expect_lead(_USERS["spb"], "Форум пройдет")
        asyncio.run(db.set_setting("event_type", "conference"))
        _expect_lead(_USERS["spb"], "Конференция пройдет")
        asyncio.run(db.set_setting("event_type", "forum"))
        asyncio.run(_set_phrase(LEAD, *lead_words))

        asyncio.run(_set_dates(""))
        _check_pending(pending_words)
        asyncio.run(db.set_setting(cities.per_city_key(PENDING, "spb"), ""))
        _expect_pending(_USERS["spb"], pending_words[0])
        asyncio.run(db.set_setting(cities.per_city_key(PENDING, "spb"), pending_words[1]))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        _expect_pending(_USERS["spb"], pending_words[0])
        asyncio.run(db.set_setting("event_city_enabled", "on"))
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def test_info_date_time_label_follows_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на подписи времени. Без заданного времени строки нет."""
    assert cities.is_per_city(TIME) is True

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    words = ("ОБЩВРЕМЯ", "СПБ<ВРЕМЯ>", "КАЗВРЕМЯ")
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        # Своя подпись у spb, не у города по умолчанию: отсутствие города и «*»
        # _delegate_city сводит к нему, и они увидели бы чужую подпись.
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(_set_dates(DATE))
        asyncio.run(_set_times(""))
        asyncio.run(_set_phrase(TIME, *words))
        asyncio.run(_seed())

        hidden = _date_text(_USERS["spb"])
        assert "⌚" not in hidden
        assert DATE in hidden
        for word in ("ОБЩВРЕМЯ", "СПБ", "КАЗВРЕМЯ"):
            assert word not in hidden

        asyncio.run(_set_times(WHEN))
        _check_time(words)
        asyncio.run(db.set_setting(cities.per_city_key(TIME, "spb"), ""))
        _expect_time(_USERS["spb"], words[0])
        asyncio.run(db.set_setting(cities.per_city_key(TIME, "spb"), words[1]))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        _expect_time(_USERS["spb"], words[0])
        _expect_time(_USERS["kzn"], words[0])
        asyncio.run(db.set_setting("event_city_enabled", "on"))
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _slice(start_def: str, end_def: str) -> str:
    src = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    return src[src.index(start_def):src.index(end_def)]


async def _set_dates(value: str):
    await db.set_setting("event_date", value)
    for code in ("msk", "spb", "kzn"):
        await db.set_setting(cities.per_city_key("event_date", code), value)


async def _set_times(value: str):
    await db.set_setting("event_time", value)
    for code in ("msk", "spb", "kzn"):
        await db.set_setting(cities.per_city_key("event_time", code), value)


async def _set_phrase(key: str, common: str, spb: str, kzn: str):
    await db.set_setting(key, common)
    await db.set_setting(cities.per_city_key(key, "spb"), spb)
    await db.set_setting(cities.per_city_key(key, "kzn"), kzn)


async def _clear_phrase(key: str):
    await db.set_setting(key, "")
    for code in ("spb", "kzn"):
        await db.set_setting(cities.per_city_key(key, code), "")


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


def _date_text(uid):
    callback = _Callback(uid)
    asyncio.run(ua_mod.info_date(callback))
    assert callback.answered is True
    assert len(callback.message.answers) == 1
    text, _markup, parse_mode = callback.message.answers[0]
    assert parse_mode == "HTML"
    return text


def _open(uid):
    text = _date_text(uid)
    assert "⌚" not in text
    return text


def _expect_lead(uid, phrase):
    assert _open(uid) == f"🗓 {phrase} <b>{DATE}</b>!"


def _expect_pending(uid, phrase):
    text = _open(uid)
    assert text == phrase
    assert DATE not in text
    assert "Форум пройдет" not in text


def _check_lead(triple):
    for kind, uid in _cases():
        phrase = _word(triple, kind)
        _expect_lead(uid, phrase)
        text = _open(uid)
        for other in triple:
            if other != phrase:
                assert other not in text


def _check_pending(triple):
    shown = {"own": "СПБ&lt;ЖДЁМ&gt;", "common": triple[0], "kzn": triple[2]}
    for kind, uid in _cases():
        text = _open(uid)
        assert text == shown[kind]
        assert DATE not in text
        for other in shown.values():
            if other != shown[kind]:
                assert other not in text


def _shown_time(triple, kind):
    return _word(triple, kind).replace("<", "&lt;").replace(">", "&gt;")


def _expect_time(uid, label):
    text = _date_text(uid)
    assert f"⌚ {label}: {WHEN}" in text
    assert text.startswith("🗓 ")
    assert DATE in text
    return text


def _check_time(triple):
    shown = {"own": _shown_time(triple, "own"), "common": triple[0], "kzn": triple[2]}
    for kind, uid in _cases():
        text = _expect_time(uid, shown[kind])
        for other in shown.values():
            if other != shown[kind]:
                assert other not in text
