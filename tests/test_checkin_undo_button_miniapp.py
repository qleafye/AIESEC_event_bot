"""Подпись отмены скана видна в настройках приложения и остаётся в группе event.

Группа event входит в корпус перевода волонтёру. Группа miniapp туда не входит,
поэтому ключ не переезжает. Сборщик разделов добавляет его на экран приложения.
"""
from __future__ import annotations

from database import db as bot_db
from domain.settings.schema import SETTINGS_SCHEMA
from services.i18n.i18n_sources import delegate_registry_keys

from tests.test_miniapp_checkin_undo_260924 import (
    BASE,
    _grant_checkin_to_game_manager,
    _insert_user,
    _qr,
    _run,
    client_with,
)
from tests.test_miniapp_routes import GAME_MANAGER_ID, _hdr
from tests.test_miniapp_settings_registry import _all, _setup

_KEY = "checkin_undo_button_text"


def _group_keys(body, token: str) -> set[str]:
    found: set[str] = set()
    for section in body["sections"]:
        for group in section["groups"]:
            if group["token"] != token:
                continue
            for item in group["items"]:
                found.add(item["key"])
                found.add(item["base_key"])
    return found


def test_undo_button_stays_in_event_group_for_translation():
    meta = SETTINGS_SCHEMA[_KEY]
    assert meta["group"] == "event"
    assert meta["type"] == "text"
    assert meta["label"] == "↩️ Сканер: кнопка отмены скана"
    assert meta["default"] == "↩️ Отменить"
    assert _KEY in delegate_registry_keys()
    assert SETTINGS_SCHEMA["checkin_undo_done_text"]["group"] == "event"
    assert SETTINGS_SCHEMA["onsite_approve_button_text"]["group"] == "event"


def test_app_settings_show_undo_button(tmp_path):
    body = _all(_setup(tmp_path)).json()
    assert _KEY in _group_keys(body, "miniapp")
    assert _KEY in _group_keys(body, "event")


def test_scanner_still_reads_undo_button_key(tmp_path):
    client = client_with(tmp_path)
    _grant_checkin_to_game_manager()
    _run(bot_db.set_setting(_KEY, "Снять отметку"))
    uid = 951201
    _run(_insert_user(uid, city="spb"))
    body = client.post(f"{BASE}/scan", json={"payload": _qr(uid)}, headers=_hdr(GAME_MANAGER_ID)).json()
    assert body["status"] == "new"
    assert body["undo"]["label"] == "Снять отметку"
