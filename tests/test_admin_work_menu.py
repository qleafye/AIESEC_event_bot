"""Рабочая клавиатура учитывает доступные экраны Mini App и город отбора."""
import asyncio

from config import config
from database import db
from domain import cities
from handlers.admin import cmd_admin_help
from tests.test_roles_phase8 import ADMIN_ID, GAME_MANAGER_ID, FakeMessage, _fresh_state, _roles_ready


def _buttons(user_id):
    message = FakeMessage(text="/admin", user_id=user_id)
    asyncio.run(cmd_admin_help(message, _fresh_state(user_id)))
    return [b for row in message.answers[-1][-1].inline_keyboard for b in row]


def test_empty_game_folder_keeps_work_menu_and_chat_review(tmp_path, monkeypatch):
    _roles_ready(tmp_path)
    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "https://example.test")
    asyncio.run(db.add_staff(GAME_MANAGER_ID, "game_manager", ADMIN_ID))
    for section in ("admin_tasks", "review", "coins", "stats", "checkin"):
        asyncio.run(db.set_setting("miniapp_section_" + section, "off"))
    buttons = _buttons(GAME_MANAGER_ID)
    assert not any(b.web_app for b in buttons)
    assert {"admin_game_review", "shp_work"} <= {b.callback_data for b in buttons}
    assert "admin_sec:game" not in {b.callback_data for b in buttons}

    asyncio.run(db.set_setting("miniapp_section_review", "on"))
    assert [b.web_app.url for b in _buttons(GAME_MANAGER_ID) if b.web_app] == [
        "https://example.test/app/#/coins-shop"
    ]


def test_candidates_row_follows_selected_city(tmp_path, monkeypatch):
    _roles_ready(tmp_path)
    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "https://example.test")
    asyncio.run(db.set_setting("event_city_enabled", "on"))
    asyncio.run(db.set_setting("amb_team_selection_enabled", "off"))
    asyncio.run(db.set_setting(cities.per_city_key("amb_team_selection_enabled", "spb"), "on"))
    for city, expected in (("spb", True), ("msk", False)):
        asyncio.run(cities.set_admin_city(ADMIN_ID, city))
        assert any(b.callback_data == "admin_amb_candidates" for b in _buttons(ADMIN_ID)) == expected
