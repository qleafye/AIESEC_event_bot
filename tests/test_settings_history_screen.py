import asyncio

from config import config
from database import db
from domain.settings.schema import SETTINGS_SCHEMA
from services.settings import audit
from tests._dbtpl import fast_init_db
from tests._forum_day_world import RecordingBot, World, attached_dispatcher
from tests.test_miniapp_routes import ADMIN_ID
from tests.test_miniapp_settings_batch import _batch
from tests.test_miniapp_settings_city_inherit_base_d006 import _select, _setup


def _buttons(bot, uid):
    return {b.callback_data for row in bot.last_markup(uid).inline_keyboard for b in row}


def test_web_save_and_reset_visible_from_owner_menu(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID])
    client = _setup(tmp_path)
    key = "interview_booked_text__city__spb"
    value = "Учебное подтверждение {when}"
    _select(client, "spb")
    assert _batch(client, [(key, value)], base={key: None}).json()["saved"] == [key]
    assert _batch(client, [(key, None)], base={key: value}).json()["saved"] == [key]

    async def scenario():
        from domain.cities import city_label

        await audit.set_setting_by_admin(ADMIN_ID, "interview_moved_text", "Другой текст {when}")
        owner = 990012
        await db.add_staff(owner, "owner", ADMIN_ID)
        bot = RecordingBot()
        try:
            with attached_dispatcher() as dp:
                w = World(dp, bot, None, client)
                await w.send(owner, "/admin")
                assert "admin_sec:manage" in _buttons(bot, owner)
                await w.tap(owner, "admin_sec:manage")
                assert "admin_settings_history" in _buttons(bot, owner)
                await w.tap(owner, "admin_settings_history")
                text = bot.texts_to(owner)[-1]
                booked = SETTINGS_SCHEMA["interview_booked_text"]["label"]
                moved = SETTINGS_SCHEMA["interview_moved_text"]["label"]
                assert text.index(moved) < text.index(booked)
                assert text.count(booked) == 2 and text.count(await city_label("spb")) == 2
                assert "Общая настройка" in text and str(ADMIN_ID) in text
                assert "Сброс" in text and text.rindex("Изменение") > text.index("Сброс")
                assert value not in text and "Другой текст" not in text
                assert "admin_sec:manage" in _buttons(bot, owner)
                await w.tap(owner, "admin_sec:manage")
                assert "admin_settings_history" in _buttons(bot, owner)

                await db.set_staff_city(owner, "spb")
                await w.tap(owner, "admin_sec:manage")
                assert "admin_settings_history" not in _buttons(bot, owner)
                await w.tap(owner, "admin_settings_history")
                assert "владельцу" in bot.alerts()[-1]
                await db.remove_staff(owner, "owner")
                delivered = len(bot.texts_to(owner))
                await w.tap(owner, "admin_settings_history")
                assert len(bot.texts_to(owner)) == delivered
        finally:
            await bot.session.close()

    asyncio.run(scenario())


def test_history_access_follows_current_owner_grant(tmp_path, monkeypatch):
    from services.access.role_registry import role_caps_key, role_enabled_key

    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "roles.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID])
    fast_init_db()

    async def scenario():
        uid = 990013
        await db.add_staff(uid, "reg_manager", ADMIN_ID)
        await db.set_setting(role_caps_key("reg_manager"), "settings")
        assert not await audit.can_read_settings_history(uid)
        await db.add_staff(uid, "owner", ADMIN_ID)
        assert await audit.can_read_settings_history(uid)
        await db.set_setting(role_enabled_key("owner"), "off")
        assert not await audit.can_read_settings_history(uid)
        await db.set_setting(role_enabled_key("owner"), "on")
        await db.set_setting(role_caps_key("owner"), "moderate_reg")
        assert not await audit.can_read_settings_history(uid)
        assert await audit.can_read_settings_history(ADMIN_ID)

    asyncio.run(scenario())


def test_owner_cannot_open_history_in_group():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from handlers.settings.admin_settings_history import show_settings_history

    edit = AsyncMock()
    cb = SimpleNamespace(message=SimpleNamespace(chat=SimpleNamespace(type="supergroup"), edit_text=edit),
                         from_user=SimpleNamespace(id=ADMIN_ID), answer=AsyncMock())
    asyncio.run(show_settings_history(cb))
    cb.answer.assert_awaited_once()
    edit.assert_not_awaited()


def test_history_limits_rows_and_excludes_other_actions(tmp_path, monkeypatch):
    from handlers.settings.admin_settings_history import history_text

    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "history.db"))
    fast_init_db()

    async def scenario():
        assert "Пока нет записей" in await history_text()
        for i in range(10):
            await audit.write_setting_logged(None, f"field<{i}>", "Личное значение")
        await audit.revert_setting(None, "bot_name", None)
        async with db._connect() as conn:
            await conn.execute(
                "INSERT INTO staff_audit (created_at, action, setting_key) VALUES (?, ?, ?)",
                ("2026-12-10 10:00:00", "export", "Служебное событие"),
            )
            await conn.commit()
        text = await history_text()
        assert "Откат" in text and "Автор не указан" in text
        assert "field&lt;9&gt;" in text and "field&lt;0&gt;" not in text
        assert "Личное значение" not in text and "Служебное событие" not in text
        assert len(await audit.latest_settings_changes()) == 10

    asyncio.run(scenario())
