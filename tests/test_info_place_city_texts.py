"""Город делегата на текстах кнопки «Место».

Город уже в `code` из `_delegate_city`. Другого чтения нет. Фото площадки
остаётся общим. Пустое поле города сводится к городу по умолчанию, поэтому
своя фраза стоит на другом городе.
"""
import asyncio
import time
from pathlib import Path

from config import config
from database import db
import domain.cities as cities
from handlers import user_actions as ua_mod
from tests._dbtpl import fast_init_db


TITLE = "info_venue_title_text"
ADDRESS = "info_address_label_text"
PENDING = "info_place_pending_text"
PLACE = "Технопарк"
ADDR = "наб. 14"

_USERS = {
    "spb": 980201,
    "msk": 980202,
    "none": 980203,
    "all": 980204,
    "kzn": 980205,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_info_place_city_texts.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


class _User:
    def __init__(self, uid):
        self.id = uid


class _Message:
    def __init__(self):
        self.answers = []
        self.photos = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.answers.append((text, parse_mode))

    async def answer_photo(self, photo, caption=None, parse_mode=None):
        self.photos.append((caption, parse_mode))


class _Callback:
    def __init__(self, uid):
        self.from_user = _User(uid)
        self.message = _Message()
        self.answered = False

    async def answer(self, *args, **kwargs):
        self.answered = True


def test_info_place_texts_follow_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на заголовке, подписи адреса и «пока уточняется»."""
    for key in (TITLE, ADDRESS, PENDING):
        assert cities.is_per_city(key) is True
    assert cities.is_per_city("info_place_label_text") is False
    assert cities.is_per_city("info_time_label_text") is False

    body = _slice("async def info_place", "async def show_program")
    assert body.count("_delegate_city") == 1
    assert "code = await _delegate_city(callback.from_user.id)" in body
    assert 'ui_text("info_venue_title_text", code)' in body
    assert 'ui_text("info_address_label_text", code)' in body
    assert 'ui_text("info_place_pending_text", code)' in body
    assert "ui_tr('info_venue_title_text'" not in body
    assert "ui_tr('info_address_label_text'" not in body
    assert 'ui_tr("info_place_pending_text"' not in body
    assert "venue_photo_file_id" in body

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    titles = ("ОБЩПЛОЩ", "СПБПЛОЩ", "КАЗПЛОЩ")
    labels = ("ОБЩАДР", "СПБАДР", "КАЗАДР")
    pending = ("ОБЩМЕСТО", "СПБ<МЕСТО>", "КАЗМЕСТО")
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()
        assert cities.default_city_code() == "msk"
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(_set_place(PLACE, ADDR))
        asyncio.run(_set_phrase(TITLE, *titles))
        asyncio.run(_set_phrase(ADDRESS, *labels))
        asyncio.run(_set_phrase(PENDING, *pending))
        asyncio.run(_seed())

        _check_filled(titles, labels)
        asyncio.run(db.set_setting(cities.per_city_key(TITLE, "spb"), ""))
        text = _shown(_USERS["spb"])
        assert "ОБЩПЛОЩ" in text and "СПБАДР" in text and "СПБПЛОЩ" not in text
        asyncio.run(db.set_setting(cities.per_city_key(TITLE, "spb"), titles[1]))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        text = _shown(_USERS["spb"])
        assert "ОБЩПЛОЩ" in text and "ОБЩАДР" in text
        asyncio.run(db.set_setting("event_city_enabled", "on"))

        asyncio.run(_clear_place())
        _check_pending(pending)
        asyncio.run(db.set_setting(cities.per_city_key(PENDING, "spb"), ""))
        assert _shown(_USERS["spb"]) == pending[0]
        asyncio.run(db.set_setting(cities.per_city_key(PENDING, "spb"), pending[1]))
        asyncio.run(db.set_setting("event_city_enabled", "off"))
        assert _shown(_USERS["spb"]) == pending[0]
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _slice(start_def: str, end_def: str) -> str:
    src = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    return src[src.index(start_def):src.index(end_def)]


async def _set_place(name: str, address: str):
    for key, value in (("event_place_name", name), ("event_place_address", address)):
        await db.set_setting(key, value)
        for code in ("msk", "spb", "kzn"):
            await db.set_setting(cities.per_city_key(key, code), value)


async def _clear_place():
    for key in ("event_place_name", "event_place_address"):
        await db.set_setting(key, "")
        for code in ("msk", "spb", "kzn"):
            await db.set_setting(cities.per_city_key(key, code), "")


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
    callback = _Callback(uid)
    asyncio.run(ua_mod.info_place(callback))
    assert callback.answered is True
    if callback.message.photos:
        caption, parse_mode = callback.message.photos[-1]
        assert parse_mode == "HTML"
        return caption
    assert len(callback.message.answers) == 1
    text, parse_mode = callback.message.answers[0]
    return text


def _check_filled(titles, labels):
    for kind, uid in _cases():
        text = _shown(uid)
        assert text == (
            f"<b>{_word(titles, kind)} — {PLACE}!</b> 🚀"
            f"\n\n📍 <b>{_word(labels, kind)}:</b> {ADDR}"
        )


def _check_pending(triple):
    shown = {"own": "СПБ&lt;МЕСТО&gt;", "common": triple[0], "kzn": triple[2]}
    for kind, uid in _cases():
        text = _shown(uid)
        assert text == shown[kind]
        assert PLACE not in text
