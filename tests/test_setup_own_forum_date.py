"""Мастер первой настройки: при включённых городах forum_date — только своя дата города.

Общая дата и шапка «Все города» шаг не закрывают и в поле не попадают.
Модуль выключен — общая дата закрывает шаг и показывается.
"""
from __future__ import annotations

import asyncio

from config import config
from database import db
from domain.cities import ALL_CITIES
from handlers.settings import admin_setup_wizard as wiz
from miniapp.setup_wizard import STEPS
from tests._dbtpl import fast_init_db
from tests.test_miniapp_routes import (
    ADMIN_ID,
    _cfg,
    _client,
    _hdr,
    _set,
    _standard_seed,
    _use_tmp_db,
)

BOT_ADMIN = 900261041
SEASON = "YL'27"
COMMON = "15.10.2026"
OWN = "12.10.2026"
OTHER = "01.11.2026"
PICK_CITY = "Выберите город в шапке"


def _run(coro):
    return asyncio.run(coro)


def _bot_ready(tmp_path, name: str) -> None:
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()
    config.ADMIN_IDS = [BOT_ADMIN]
    wiz._return_to.clear()


def _season_step():
    return next(step for step in STEPS if step.key == "season")


def _put(key: str, value: str) -> None:
    _run(db.set_setting(key, value))


def _header(code: str) -> None:
    _put(f"admin_city__{BOT_ADMIN}", code)


def _forum_filled(city: str | None) -> bool:
    return _run(wiz._filled(_season_step(), "forum_date", set(), city))


def _api(tmp_path, name: str):
    db_path = _use_tmp_db(tmp_path, name)
    _standard_seed()
    _set("event_season", SEASON)
    return _client(_cfg(db_path))


def _setup_body(client):
    resp = client.get("/app/api/admin/setup", headers=_hdr(ADMIN_ID))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    step = next(item for item in body["steps"] if item["key"] == "season")
    forum = next(item for item in step["fields"] if item["base_key"] == "forum_date")
    season = next(item for item in step["fields"] if item["base_key"] == "event_season")
    return step, forum, season


def _visible(field: dict) -> str:
    return " ".join(str(field.get(key) or "") for key in ("value", "display", "raw"))


def test_bot_module_off_common_forum_date_closes_season(tmp_path):
    _bot_ready(tmp_path, "setup_own_forum_off.db")
    _put("event_city_enabled", "off")
    _put("event_season", SEASON)
    _put("forum_date", COMMON)
    _header(ALL_CITIES)

    assert _forum_filled(None) is True
    done, filled = _run(wiz._status([_season_step()], BOT_ADMIN))["season"]
    assert filled["event_season"] is True and filled["forum_date"] is True and done is True
    text, _kb = _run(wiz.step_screen("season", BOT_ADMIN))
    assert "Дата начала форума — задано" in text
    _overview, kb = _run(wiz.overview_screen(BOT_ADMIN))
    labels = [btn.text for row in kb.inline_keyboard for btn in row]
    assert any(label.startswith("✅") and "Сезон" in label for label in labels)


def test_bot_all_cities_and_inherited_date_leave_season_open(tmp_path):
    _bot_ready(tmp_path, "setup_own_forum_borrowed.db")
    _put("event_city_enabled", "on")
    _put("event_season", SEASON)
    _put("forum_date", COMMON)
    _put("forum_date__city__msk", OTHER)
    _header(ALL_CITIES)

    assert _forum_filled(None) is False
    assert _forum_filled("spb") is False
    done, filled = _run(wiz._status([_season_step()], BOT_ADMIN))["season"]
    assert filled["event_season"] is True and filled["forum_date"] is False and done is False
    text, kb = _run(wiz.step_screen("season", BOT_ADMIN))
    assert "Дата начала форума — не задано" in text
    assert COMMON not in text and OTHER not in text
    labels = [btn.text for row in kb.inline_keyboard for btn in row]
    assert "Выберите город проведения форума" in labels
    assert all(btn.callback_data != "setupw_f:season:forum_date" for row in kb.inline_keyboard for btn in row)
    _overview, overview_kb = _run(wiz.overview_screen(BOT_ADMIN))
    overview_labels = [btn.text for row in overview_kb.inline_keyboard for btn in row]
    assert any(label.startswith("⬜") and "Сезон" in label for label in overview_labels)

    _header("spb")
    assert _forum_filled("spb") is False
    done, filled = _run(wiz._status([_season_step()], BOT_ADMIN))["season"]
    assert filled["forum_date"] is False and done is False
    text, _kb = _run(wiz.step_screen("season", BOT_ADMIN))
    assert "Дата начала форума — не задано" in text
    assert COMMON not in text and OTHER not in text


def test_bot_own_city_date_closes_season(tmp_path):
    _bot_ready(tmp_path, "setup_own_forum_own.db")
    _put("event_city_enabled", "on")
    _put("event_season", SEASON)
    _put("forum_date", COMMON)
    _put("forum_date__city__spb", OWN)
    _header("spb")

    assert _forum_filled("spb") is True
    assert _forum_filled("msk") is False
    done, filled = _run(wiz._status([_season_step()], BOT_ADMIN))["season"]
    assert filled["forum_date"] is True and done is True
    text, kb = _run(wiz.step_screen("season", BOT_ADMIN))
    assert "Дата начала форума — задано" in text
    labels = [btn.text for row in kb.inline_keyboard for btn in row]
    assert any(label.startswith("✅") and "Дата начала" in label for label in labels)

    _header("msk")
    done, filled = _run(wiz._status([_season_step()], BOT_ADMIN))["season"]
    assert filled["forum_date"] is False and done is False


def test_api_module_off_shows_common_forum_date(tmp_path):
    client = _api(tmp_path, "setup_own_forum_api_off.db")
    _set("event_city_enabled", "off")
    _set("forum_date", COMMON)
    _set(f"admin_city__{ADMIN_ID}", ALL_CITIES)

    step, forum, season = _setup_body(client)
    assert season["value"] == SEASON
    assert step["done"] is True
    assert forum["value"] is not None
    assert "2026-10-15" in _visible(forum)
    assert PICK_CITY not in step["hint"]
    assert PICK_CITY not in (forum.get("help") or "")


def test_api_all_cities_hides_common_date_and_asks_for_city(tmp_path):
    client = _api(tmp_path, "setup_own_forum_api_all.db")
    _set("event_city_enabled", "on")
    _set("forum_date", COMMON)
    _set("forum_date__city__msk", OTHER)
    _set(f"admin_city__{ADMIN_ID}", ALL_CITIES)

    step, forum, season = _setup_body(client)
    assert season["value"] == SEASON
    assert step["done"] is False
    assert forum["value"] is None and forum["display"] == "" and forum["raw"] is None
    assert "2026-10-15" not in _visible(forum)
    assert "2026-11-01" not in _visible(forum)
    assert COMMON not in _visible(forum) and OTHER not in _visible(forum)
    assert forum["editable"] is False
    assert forum["local_raw"] == COMMON
    assert PICK_CITY in step["hint"]
    assert PICK_CITY in (forum.get("help") or "")


def test_api_inherited_date_hidden_own_date_shown(tmp_path):
    client = _api(tmp_path, "setup_own_forum_api_city.db")
    _set("event_city_enabled", "on")
    _set("forum_date", COMMON)
    _set("forum_date__city__msk", OTHER)
    _set(f"admin_city__{ADMIN_ID}", "spb")

    step, forum, season = _setup_body(client)
    assert season["value"] == SEASON
    assert step["done"] is False
    assert forum["value"] is None and forum["display"] == ""
    assert COMMON not in _visible(forum) and "2026-10-15" not in _visible(forum)
    assert OTHER not in _visible(forum)
    assert PICK_CITY not in step["hint"]

    _set("forum_date__city__spb", OWN)
    step, forum, _season = _setup_body(client)
    assert step["done"] is True
    assert "2026-10-12" in _visible(forum)
    assert "2026-10-15" not in _visible(forum)
    assert COMMON not in _visible(forum)
    assert forum["local_raw"] == OWN
    assert PICK_CITY not in step["hint"]
