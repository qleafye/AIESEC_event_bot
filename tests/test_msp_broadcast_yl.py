"""Обычный редактор рассылок, тестовый Telegram и постоянное состояние SQLite."""
import asyncio
import sys
from contextlib import asynccontextmanager
from types import ModuleType

import pytest
from aiogram.methods import SendMessage

from config import config
from database import db
from database.fsm_storage import SqliteStorage
from handlers.comms import admin_broadcast_msp as msp, admin_broadcasts as editor
from tests import _forum_day_world as kit
from tests._dbtpl import fast_init_db

OWNER = kit.ADMIN_ID
BODY = "Напоминаем о регистрации на выборы"
POLL = 71


async def sql(statement, *values):
    async with db._connect() as conn:
        await conn.execute(statement, values)
        await conn.commit()


@pytest.fixture
def registration(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "synthetic.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [OWNER])
    fast_init_db()
    forms = ModuleType("services.comms.msp_forms")
    forms.current = POLL

    async def active_msp():
        return forms.current

    forms.active_msp = active_msp
    monkeypatch.setitem(sys.modules, forms.__name__, forms)
    async def seed():
        await db.set_setting("event_season", "Сезон теста")
        await db.set_setting("event_city_enabled", "off")
        for pid, uid, status in [(POLL, 11, "done"), (POLL, 12, "done"), (POLL, 13, "active"),
                                 (POLL, -7, "done"), (POLL, 0, "done"), (POLL+1, 21, "done"),
                                 (POLL, 14, "done")]:
            await sql("INSERT INTO survey_progress(poll_id,user_id,state) VALUES (?,?,?)", pid, uid, status)
        await sql("INSERT INTO users(telegram_id,status,payment_status,participant_type,season) "
                  "VALUES(12,'rejected','unpaid','full','Другой сезон')")
        await sql("INSERT INTO users(telegram_id,mute_broadcasts) VALUES(14,1)")
    asyncio.run(seed())
    return forms


@asynccontextmanager
async def session(monkeypatch):
    storage = SqliteStorage()
    bot = kit.RecordingBot()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(kit, "MemoryStorage", lambda: storage)
            with kit.attached_dispatcher() as dispatcher:
                yield kit.World(dispatcher, bot, None, None)
    finally:
        await storage.close()
        await bot.session.close()


def buttons(world, uid=OWNER):
    return {b.text: b.callback_data for row in world.bot.last_markup(uid).inline_keyboard for b in row}


async def compose(w):
    await w.send(OWNER, "/broadcast")
    await w.tap(OWNER, buttons(w)[msp.LABEL])
    await w.send(OWNER, BODY)
    options = buttons(w)
    assert "❌ Отмена" in options
    assert "Только одобренные" not in str(options) and "Только текущий сезон" not in str(options)
    assert f"{msp.LABEL} · 3" in w.bot.texts_to(OWNER)[-1]
    assert "Отправить это 2 пользователям?" in w.bot.texts_to(OWNER)[-1]
    return next(key for key in options.values() if key.startswith(msp.SEND))


def test_editor_quiet_repeat_restart_and_membership(registration, monkeypatch):
    queued = []
    monkeypatch.setattr(editor, "_spawn", queued.append)

    async def go():
        from datetime import datetime
        monkeypatch.setattr(editor, "_now_moscow_naive", lambda: datetime(2026, 12, 22, 23, 10))
        for key, value in [("enabled", "on"), ("start", "22:00"), ("end", "09:00")]:
            await db.set_setting("quiet_hours_" + key, value)
        async with session(monkeypatch) as w:
            key = await compose(w)
            assert "Всё равно отправить сейчас (2)" in str(buttons(w))
            assert not queued and not await db.list_recent_broadcasts(5)
        async with session(monkeypatch) as w:
            await sql("INSERT INTO survey_progress(poll_id,user_id,state) VALUES (?,18,'done')", POLL)
            await db.set_notice_flag(14, "broadcasts", False)
            await asyncio.gather(w.tap(OWNER, key), w.tap(OWNER, key))
            assert len(queued) == 1
            await queued.pop()
            got = [int(c.chat_id) for c in w.bot.calls if isinstance(c, SendMessage) and c.text == BODY]
            assert sorted(got) == [11, 12]
            row, = await db.list_recent_broadcasts(5)
            assert row["delivered"] == 2 and row["total"] == 2
        async with session(monkeypatch) as w:
            await w.tap(OWNER, key)
            assert not queued and len(await db.list_recent_broadcasts(5)) == 1

    asyncio.run(go())


@pytest.mark.parametrize("change", ["closed", "form", "season", "city", "bound", "owner", "empty",
                                   "cancel", "permission", "version", "new_card", "all_muted"])
def test_changed_draft_cannot_send(registration, monkeypatch, change):
    async def go():
        async with session(monkeypatch) as w:
            key = await compose(w)
            if change == "closed":
                registration.current = None
            elif change == "form":
                registration.current += 1
            elif change == "season":
                await db.set_setting("event_season", "Следующий сезон")
            elif change == "city":
                await db.set_setting("event_city_enabled", "on")
            elif change == "bound":
                await db.add_staff(OWNER, "marketing_manager", OWNER, city="msk")
            elif change == "owner":
                monkeypatch.setattr(config, "ADMIN_IDS", [])
                await db.add_staff(OWNER, "marketing_manager", None)
            elif change == "empty":
                await sql("UPDATE survey_progress SET state='active' WHERE poll_id=?", POLL)
            elif change == "cancel":
                await w.tap(OWNER, "bc_no")
            elif change == "permission":
                from shared.staff_access import Access
                monkeypatch.setattr(Access, "allows", lambda self, action, scope: False)
            elif change == "version":
                await db.set_setting("role_marketing_manager_enabled", "off")
            elif change == "new_card":
                await w.tap(OWNER, "bc_important_toggle")
            elif change == "all_muted":
                await db.set_notice_flag(12, "broadcasts", True)
                await sql("INSERT INTO users(telegram_id,mute_broadcasts) VALUES(11,1)")
            await w.tap(OWNER, key)
            assert not await db.list_recent_broadcasts(10)
            assert not any(w.bot.texts_to(uid) for uid in (11, 12, 14))

    asyncio.run(go())


def test_menu_scope_and_empty(registration, monkeypatch):
    async def go():
        async with session(monkeypatch) as w:
            await db.set_setting("event_city_enabled", "on")
            await w.tap(OWNER, "admin_broadcast")
            assert msp.LABEL not in buttons(w)
            await db.set_setting(f"admin_city__{OWNER}", "*")
            await w.tap(OWNER, "admin_broadcast")
            pick = buttons(w)[msp.LABEL]
            await db.add_staff(333, "broadcast_manager", OWNER)
            await w.send(333, "/broadcast")
            assert msp.LABEL not in buttons(w, 333)
            await w.tap(333, pick)
            assert not await db.list_recent_broadcasts(5)
            await sql("UPDATE survey_progress SET state='active' WHERE poll_id=?", POLL)
            await w.tap(OWNER, pick)
            assert "Получателей" in w.bot.alerts()[-1]
            registration.current = None
            await w.tap(OWNER, "admin_broadcast")
            assert msp.LABEL not in buttons(w)
            assert "broadcast_all" in buttons(w).values()

    asyncio.run(go())


def test_cancel_while_preview_is_in_flight(registration, monkeypatch):
    async def go():
        reached, release = asyncio.Event(), asyncio.Event()
        transport = kit.RecordingBot.__call__

        async def hold_preview(bot, method, request_timeout=None):
            if isinstance(method, SendMessage) and method.chat_id == OWNER and method.text == BODY:
                reached.set()
                await release.wait()
            return await transport(bot, method, request_timeout)

        monkeypatch.setattr(kit.RecordingBot, "__call__", hold_preview)
        async with session(monkeypatch) as w:
            await w.send(OWNER, "/broadcast")
            await w.tap(OWNER, buttons(w)[msp.LABEL])
            rendering = asyncio.create_task(w.send(OWNER, BODY))
            try:
                await asyncio.wait_for(reached.wait(), timeout=10)
                await w.send(OWNER, "Отмена")
            finally:
                release.set()
                await rendering
            state = w.dp.fsm.get_context(bot=w.bot, chat_id=OWNER, user_id=OWNER)
            assert await state.get_state() is None
            await w.tap(OWNER, "bc_go")
            assert not await db.list_recent_broadcasts(5)

    asyncio.run(go())
