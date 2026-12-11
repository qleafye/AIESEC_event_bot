import asyncio

import pytest

from config import config
from database import db
from domain.settings.schema import SETTINGS_SCHEMA
from services.settings import audit
from tests._dbtpl import fast_init_db
from tests._forum_day_world import RecordingBot, World, attached_dispatcher
from services.access.person_label import masked_person_id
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
                assert "Общая настройка" in text and masked_person_id(ADMIN_ID) in text
                assert str(ADMIN_ID) not in text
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


@pytest.mark.parametrize(("view", "renderer"), [
    ("show_settings_history", "history_text"),
    ("show_export_history", "export_history_text"),
    ("show_role_history", "role_history_text"),
])
def test_owner_cannot_open_history_in_group(view, renderer, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from handlers.settings import admin_settings_history as screen

    read = AsyncMock()
    monkeypatch.setattr(screen, renderer, read)
    edit = AsyncMock()
    cb = SimpleNamespace(message=SimpleNamespace(chat=SimpleNamespace(type="supergroup"), edit_text=edit),
                         from_user=SimpleNamespace(id=ADMIN_ID), answer=AsyncMock())
    asyncio.run(getattr(screen, view)(cb))
    cb.answer.assert_awaited_once()
    edit.assert_not_awaited()
    read.assert_not_awaited()


def test_export_command_then_owner_opens_history_and_returns(tmp_path, monkeypatch):
    from aiogram.methods import SendDocument
    from domain import cities
    from handlers.settings import admin_settings_history as screen
    from unittest.mock import AsyncMock

    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "csv-screen.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID])
    fast_init_db()

    async def scenario():
        owner = 990014
        await db.add_staff(owner, "owner", ADMIN_ID)
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("city_label__spb", "СПб <учебный>")
        await cities.set_admin_city(ADMIN_ID, "spb")
        await db.add_user({"telegram_id": 990020, "full_name": "Учебный участник CSV",
                           "registration_date": "2026-12-10 10:00:00", "event_city": "spb"})
        bot = RecordingBot()
        try:
            with attached_dispatcher() as dp:
                w = World(dp, bot, None, None)
                await w.send(owner, "/admin")
                await w.tap(owner, "admin_sec:manage")
                await w.tap(owner, "admin_settings_history")
                assert "admin_export_history" in _buttons(bot, owner)
                await w.tap(owner, "admin_export_history")
                assert "Пока нет записей" in bot.texts_to(owner)[-1]

                await w.send(ADMIN_ID, "/export")
                [document] = [m.document for m in bot.calls if isinstance(m, SendDocument)]
                assert "Учебный участник CSV" in document.data.decode("utf-8-sig")
                await w.tap(owner, "admin_settings_history")
                await w.tap(owner, "admin_export_history")
                text = bot.texts_to(owner)[-1]
                assert "СПб &lt;учебный&gt;" in text and masked_person_id(ADMIN_ID) in text
                assert str(ADMIN_ID) not in text
                assert "Telegram принял файл" in text and "База пользователей" in text
                assert "Учебный участник CSV" not in text
                assert sum(isinstance(m, SendDocument) for m in bot.calls) == 1
                assert "admin_settings_history" in _buttons(bot, owner)
                await w.tap(owner, "admin_settings_history")
                assert "Журнал изменений настроек" in bot.texts_to(owner)[-1]

                read = AsyncMock()
                monkeypatch.setattr(screen, "export_history_text", read)
                await db.set_staff_city(owner, "spb")
                await w.tap(owner, "admin_export_history")
                assert "владельцу" in bot.alerts()[-1]
                await db.remove_staff(owner, "owner")
                await db.add_staff(owner, "reg_manager", ADMIN_ID)
                await db.set_setting("role_caps_reg_manager", "settings")
                await w.tap(owner, "admin_export_history")
                assert "владельцу" in bot.alerts()[-1]
                read.assert_not_awaited()
        finally:
            await bot.session.close()

    asyncio.run(scenario())


def test_csv_history_preserves_order_and_transport_outcomes(tmp_path, monkeypatch):
    from handlers.settings.admin_settings_history import export_history_text

    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "csv-outcomes.db"))
    fast_init_db()

    async def scenario():
        stamp = "2026-12-10 11:22:33"
        await db.add_user({"telegram_id": 4008, "full_name": "Волонтёр <СПб>",
                           "registration_date": stamp, "event_city": "spb"})
        rows = [(stamp, 4000 + i, "export", "users_csv", None, "success") for i in range(7)]
        rows += [
            (stamp, 4007, "export", "participants_csv", "*", "started"),
            (stamp, 4008, "export", "partner_csv", "бывший<город>", "failure"),
            (stamp, 4009, "export", "users_csv", "spb", "unknown"),
            (stamp, None, "export", "архивный-вид", None, None),
            (stamp, 4011, "set", "закрытая-настройка", None, None),
        ]
        async with db._connect() as conn:
            await conn.executemany(
                "INSERT INTO staff_audit (created_at,admin_id,action,setting_key,city,outcome,old_value,new_value) "
                "VALUES (?,?,?,?,?,?,'скрытое значение','другое скрытое значение')", rows,
            )
            await conn.commit()
        records = await audit.latest_export_attempts()
        assert [row[1] for row in records] == [None, *range(4009, 4000, -1)]
        text = await export_history_text()
        for expected in ("Список участников", "Партнёрская выгрузка", "Попытка начата",
                         "Telegram отклонил отправку", "Результат отправки неизвестен",
                         "Результат не указан", "Все города", "бывший&lt;город&gt;",
                         "Волонтёр &lt;СПб&gt;", "Вид CSV не указан", "Автор не указан", stamp):
            assert expected in text
        for hidden in ("закрытая-настройка", "скрытое значение", "4000", "архивный-вид"):
            assert hidden not in text
        assert text.index(masked_person_id(4009)) < text.index(masked_person_id(4001))
        assert "4009" not in text and "4001" not in text

    asyncio.run(scenario())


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
