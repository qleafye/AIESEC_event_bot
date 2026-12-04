"""Город делегата на подписях экрана «Контакты».

Город уже в `code` из `_delegate_city`. Другого чтения нет. Контакт, VK и TG
уже городские. Пустой экран остаётся общим. `_delegate_city` сводит отсутствие
города и «*» к городу по умолчанию, поэтому своя подпись стоит не на нём.
"""
import asyncio
import html
import time
from pathlib import Path

from config import config
from database import db
import domain.cities as cities
from handlers import user_actions as ua_mod
from tests._dbtpl import fast_init_db


PERSON_KEY = "contacts_person_label_text"
GROUPS_KEY = "contacts_groups_label_text"
PERSON = "@lead"
VK = "https://vk.com/yl"
TG = "https://t.me/yl"
EMPTY = "ОБЩПУСТО"

_USERS = {
    "spb": 980301,
    "msk": 980302,
    "none": 980303,
    "all": 980304,
    "kzn": 980305,
}


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_contacts_label_city_texts.db")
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
        self.answers.append(text)


def test_contacts_labels_follow_delegate_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на подписи человека и на подписи групп."""
    assert cities.is_per_city(PERSON_KEY) is True
    assert cities.is_per_city(GROUPS_KEY) is True
    for key in ("contacts_empty_text", "program_empty_text", "speakers_empty_text"):
        assert cities.is_per_city(key) is False, key

    body = _slice("async def show_contacts", "def _msk_now_str")
    assert body.count("_delegate_city") == 1
    assert "code = await _delegate_city(message.from_user.id)" in body
    assert 'html.escape(tr(await ui_text("contacts_person_label_text", code)))' in body
    assert 'html.escape(tr(await ui_text("contacts_groups_label_text", code)))' in body
    assert "ui_tr('contacts_person_label_text'" not in body
    assert "ui_tr('contacts_groups_label_text'" not in body
    assert 'get_setting_for_city("contact_person", code)' in body
    assert 'get_setting_for_city("contact_vk", code)' in body
    assert 'get_setting_for_city("contact_tg", code)' in body
    assert 'get_setting_typed("contacts_empty_text")' in body

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    persons = ("ОБЩЧЕЛ", "СПБ<ЧЕЛ>", "КАЗЧЕЛ")
    groups = ("ОБЩГРУПП", "СПБ<ГРУПП>", "КАЗГРУПП")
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
        asyncio.run(_set_contacts(PERSON, VK, TG))
        asyncio.run(_set_phrase(PERSON_KEY, *persons))
        asyncio.run(_set_phrase(GROUPS_KEY, *groups))
        asyncio.run(_seed())

        _check_both(persons, groups)
        asyncio.run(db.set_setting(cities.per_city_key(PERSON_KEY, "spb"), ""))
        text = _shown(_USERS["spb"])
        assert _esc(persons[0]) in text and _esc(groups[1]) in text
        assert _esc(persons[1]) not in text
        asyncio.run(db.set_setting(cities.per_city_key(PERSON_KEY, "spb"), persons[1]))
        asyncio.run(db.set_setting(cities.per_city_key(GROUPS_KEY, "spb"), ""))
        text = _shown(_USERS["spb"])
        assert _esc(persons[1]) in text and _esc(groups[0]) in text
        assert _esc(groups[1]) not in text
        asyncio.run(db.set_setting(cities.per_city_key(GROUPS_KEY, "spb"), groups[1]))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        text = _shown(_USERS["spb"])
        assert _esc(persons[0]) in text and _esc(groups[0]) in text
        assert _esc(persons[1]) not in text and _esc(groups[2]) not in text
        text = _shown(_USERS["kzn"])
        assert _esc(persons[0]) in text and _esc(groups[0]) in text
        asyncio.run(db.set_setting("event_city_enabled", "on"))

        asyncio.run(_set_contacts(PERSON, "", ""))
        for _kind, uid in _cases():
            text = _shown(uid)
            assert "VK:" not in text and "TG:" not in text
            assert GROUPS_KEY not in text
        assert _esc(persons[1]) in _shown(_USERS["spb"])
        assert _esc(groups[1]) not in _shown(_USERS["spb"])
        assert _esc(persons[0]) in _shown(_USERS["msk"])

        asyncio.run(_set_contacts("", VK, ""))
        text = _shown(_USERS["spb"])
        assert text == f"{_esc(groups[1])}:\nVK: {VK}"
        assert _esc(persons[1]) not in text
        asyncio.run(_set_contacts("", "", TG))
        text = _shown(_USERS["spb"])
        assert text == f"{_esc(groups[1])}:\nTG: {TG}"
        assert PERSON not in text

        asyncio.run(_set_contacts("", "", ""))
        asyncio.run(db.set_setting("contacts_empty_text", EMPTY))
        asyncio.run(db.set_setting(cities.per_city_key("contacts_empty_text", "spb"), "СПБПУСТО"))
        for _kind, uid in _cases():
            assert _shown(uid) == EMPTY
    finally:
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded


def _slice(start_def: str, end_def: str) -> str:
    src = Path("handlers/user_actions.py").read_text(encoding="utf-8")
    return src[src.index(start_def):src.index(end_def)]


async def _set_contacts(person: str, vk: str, tg: str):
    for key, value in (("contact_person", person), ("contact_vk", vk), ("contact_tg", tg)):
        await db.set_setting(key, value)
        for code in ("msk", "spb", "kzn"):
            await db.set_setting(cities.per_city_key(key, code), value)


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


def _esc(value: str) -> str:
    return html.escape(value)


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
    asyncio.run(ua_mod.show_contacts(message))
    assert len(message.answers) == 1
    return message.answers[0]


def _check_both(persons, groups):
    for kind, uid in _cases():
        assert _shown(uid) == (
            f"{_esc(_word(persons, kind))}: {PERSON}\n\n"
            f"{_esc(_word(groups, kind))}:\n"
            f"VK: {VK}\n"
            f"TG: {TG}"
        )
