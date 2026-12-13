"""Выбор города в анкете ВК: название до запятой, без угадывания и без закрытых."""
import asyncio

import pytest

import domain.cities as cities
from config import config
from database import db
from domain.regform.engine import CITY_CLOSED_TEXT
from handlers.vk import vk_registration


_CHOICES = [
    {"code": "spb", "label": "Санкт-Петербург, 12 марта 2027"},
    {"code": "tyumen", "label": "Тюмень, 12 марта 2027"},
    {"code": "ekb", "label": "Екатеринбург, 12 марта 2027"},
]


@pytest.fixture(autouse=True)
def _registry():
    saved = [dict(row) for row in cities.CITIES]
    fresh = [dict(row) for row in _CHOICES]
    cities.CITIES.clear()
    cities.CITIES.extend(fresh)
    yield
    cities.CITIES.clear()
    cities.CITIES.extend(saved)


def _use_tmp_db(tmp_path):
    config.DB_PATH = str(tmp_path / "vk_city_selection.db")


def _capture(monkeypatch):
    sent = []

    async def _send(vk_id, text, keyboard_json=None):
        sent.append((vk_id, text, keyboard_json))

    monkeypatch.setattr(vk_registration, "send_vk_message", _send)
    return sent


def _quiet(monkeypatch):
    async def _pre(_answers, _meta):
        return []

    async def _enabled(_answers, _city):
        return []

    monkeypatch.setattr(vk_registration, "pre_flow", _pre)
    monkeypatch.setattr(vk_registration, "enabled_steps", _enabled)


def _watch_validate(monkeypatch):
    seen = []
    real = vk_registration.validate_city_choice

    async def _watch(code):
        seen.append(code)
        return await real(code)

    monkeypatch.setattr(vk_registration, "validate_city_choice", _watch)
    return seen


async def _server_labels():
    await db.set_setting("event_city_enabled", "on")


def test_rows_keep_code_and_full_label():
    rows = vk_registration._city_rows(_CHOICES + [
        {"code": "tyumen", "label": "Тюмень, 19 марта 2027"},
    ])
    assert rows == [
        {"code": "spb", "label": "Санкт-Петербург, 12 марта 2027", "name": "Санкт-Петербург"},
        {"code": "tyumen", "label": "Тюмень, 12 марта 2027", "name": "Тюмень"},
        {"code": "ekb", "label": "Екатеринбург, 12 марта 2027", "name": "Екатеринбург"},
    ]


def test_unique_name_before_comma_matches_ignoring_case_and_edge_spaces():
    assert vk_registration._match_city("Тюмень", _CHOICES) == "tyumen"
    assert vk_registration._match_city("  тЮмЕнЬ  ", _CHOICES) == "tyumen"
    assert vk_registration._match_city("екатеринбург", _CHOICES) == "ekb"
    assert vk_registration._match_city("  Санкт-Петербург, 12 марта 2027  ", _CHOICES) == "spb"
    assert vk_registration._match_city("TYUMEN", _CHOICES) == "tyumen"


def test_partial_name_and_unknown_city_do_not_match():
    assert vk_registration._match_city("Тюм", _CHOICES) is None
    assert vk_registration._match_city("Петербург", _CHOICES) is None
    assert vk_registration._match_city("Тю мень", _CHOICES) is None
    assert vk_registration._match_city("Тюмень, 12", _CHOICES) is None
    assert vk_registration._match_city("Казань", _CHOICES) is None
    assert vk_registration._match_city("   ", _CHOICES) is None


def test_shared_name_is_not_guessed_but_full_line_is():
    choices = [
        {"code": "tyumen", "label": "Тюмень, 12 марта 2027"},
        {"code": "ekb", "label": "Тюмень, 19 марта 2027"},
    ]
    assert vk_registration._match_city("Тюмень", choices) is None
    assert vk_registration._match_city("  тюмень  ", choices) is None
    assert vk_registration._match_city("Тюмень, 19 марта 2027", choices) == "ekb"
    assert vk_registration._match_city("тюмень, 12 марта 2027", choices) == "tyumen"


def test_name_that_is_also_another_full_label_is_not_guessed():
    choices = [
        {"code": "a", "label": "Тюмень"},
        {"code": "b", "label": "Тюмень, 12 марта 2027"},
    ]
    assert vk_registration._match_city("Тюмень", choices) is None
    assert vk_registration._match_city("Тюмень, 12 марта 2027", choices) == "b"


def test_track_match_stays_on_the_full_label():
    choices = [{"code": "full", "label": "Форум, полный день"}]
    assert asyncio.run(vk_registration._match_choice("Форум", choices)) is None
    assert asyncio.run(vk_registration._match_choice("Форум, полный день", choices)) == "full"


def test_ask_city_lists_full_names_and_explains(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    asyncio.run(_server_labels())
    sent = _capture(monkeypatch)

    asyncio.run(vk_registration._ask_city(7))

    body = sent[-1][1]
    assert "Выбери город мероприятия:" in body
    prompt_at = body.index("Выбери город мероприятия:")
    tyumen_at = body.index("Тюмень, 12 марта 2027")
    hint_at = body.index("Напишите название города.")
    assert prompt_at < body.index("Санкт-Петербург, 12 марта 2027") < hint_at
    assert prompt_at < tyumen_at < hint_at
    assert prompt_at < body.index("Екатеринбург, 12 марта 2027") < hint_at
    assert "tyumen" not in body and "spb" not in body and "ekb" not in body


def test_tyumen_short_name_passes_validate_and_is_stored(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    asyncio.run(_server_labels())
    _capture(monkeypatch)
    _quiet(monkeypatch)
    seen = _watch_validate(monkeypatch)

    asyncio.run(vk_registration._take_city(7, "  тЮмЕнЬ  ", {}))

    assert seen == ["tyumen"]
    row = asyncio.run(db.get_vk_user(7))
    assert row["event_city"] == "tyumen"
    assert row["status"] is None
    assert row["telegram_id"] is None


def test_full_city_line_passes_validate_and_is_stored(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    asyncio.run(_server_labels())
    _capture(monkeypatch)
    _quiet(monkeypatch)
    seen = _watch_validate(monkeypatch)

    asyncio.run(vk_registration._take_city(7, "екатеринбург, 12 марта 2027", {}))

    assert seen == ["ekb"]
    assert asyncio.run(db.get_vk_user(7))["event_city"] == "ekb"


def test_ambiguous_short_name_is_not_stored_and_explains(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    seen = _watch_validate(monkeypatch)

    async def _options():
        return [
            {"code": "tyumen", "label": "Тюмень, 12 марта 2027"},
            {"code": "ekb", "label": "Тюмень, 19 марта 2027"},
        ]

    monkeypatch.setattr(vk_registration, "city_fork_options", _options)
    asyncio.run(db.set_setting("city_enabled__ekb", "off"))

    asyncio.run(vk_registration._take_city(7, "Тюмень", {}))

    assert seen == []
    assert asyncio.run(db.get_vk_user(7)) is None
    assert sent[0][1] == "Есть несколько вариантов. Напишите строку целиком."
    assert "Тюмень, 12 марта 2027" in sent[1][1]
    assert "Тюмень, 19 марта 2027" in sent[1][1]
    assert "Напишите название города." in sent[1][1]


def test_unknown_city_asks_again_from_the_list(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    asyncio.run(_server_labels())
    sent = _capture(monkeypatch)

    asyncio.run(vk_registration._take_city(7, "Казань", {}))

    assert asyncio.run(db.get_vk_user(7)) is None
    assert sent[0][1] == vk_registration._CITY_HINT
    assert "Тюмень, 12 марта 2027" in sent[1][1]


def test_closed_city_outside_open_list_is_not_accepted(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    asyncio.run(_server_labels())
    sent = _capture(monkeypatch)
    seen = _watch_validate(monkeypatch)
    asyncio.run(db.set_setting("city_enabled__spb", "off"))

    asyncio.run(vk_registration._take_city(7, "Санкт-Петербург", {}))

    assert seen == []
    assert asyncio.run(db.get_vk_user(7)) is None
    assert sent[0][1] == vk_registration._CITY_HINT


def test_stale_closed_city_is_rejected_by_validate(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    seen = _watch_validate(monkeypatch)
    asyncio.run(db.set_setting("city_enabled__spb", "off"))

    async def _options():
        return [
            {"code": "spb", "label": "Санкт-Петербург, 12 марта 2027"},
            {"code": "tyumen", "label": "Тюмень, 12 марта 2027"},
        ]

    monkeypatch.setattr(vk_registration, "city_fork_options", _options)

    asyncio.run(vk_registration._take_city(7, "Санкт-Петербург", {}))

    assert seen == ["spb"]
    assert sent[0][1] == CITY_CLOSED_TEXT
    assert asyncio.run(db.get_vk_user(7)) is None
