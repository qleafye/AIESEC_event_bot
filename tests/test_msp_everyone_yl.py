"""Общее напоминание конференции и выборов через редактор и тестовый Telegram."""
import asyncio

import pytest
from aiogram.methods import SendMessage

from config import config
from database import db
from handlers.comms import admin_broadcast_msp as msp, admin_broadcasts as editor
from tests._dbtpl import fast_init_db
from tests.test_msp_broadcast_yl import OWNER, buttons, session

POLL = 71
SEASON = "Тестовый сезон"
BODY = "Общее тестовое напоминание"


@pytest.fixture
def conference(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "synthetic.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [OWNER])
    fast_init_db()

    async def seed():
        async with db._connect() as conn:
            await conn.executemany("INSERT OR REPLACE INTO bot_settings(key,value) VALUES (?,?)", [
                ("event_type", "conference"), ("event_season", SEASON), ("event_city_enabled", "off"),
                ("payment_enabled", "on"), ("payment_options", "Билет|2500|full;Льгота|0|full"),
            ])
            await conn.execute(
                "INSERT INTO polls(id,question,options_json,kind,status) VALUES (?,'Тест','[]','survey','open')",
                (POLL,),
            )
            await conn.execute(
                "INSERT INTO msp_forms(poll_id,season,created_by,created_at) VALUES (?, ?, ?, '2026-01-01')",
                (POLL, SEASON, OWNER),
            )
            await conn.executemany(
                "INSERT INTO survey_progress(poll_id,user_id,state) VALUES (?,?,?)", [
                    (POLL, 11, "done"), (POLL, 12, "done"), (POLL, 13, "active"), (POLL, 17, "done"),
                    (POLL, 20, "active"), (POLL, -1, "done"), (POLL, 0, "done"), (POLL+1, 25, "done"),
                ],
            )
            def row(uid, tariff="Билет", pay="paid", status="approved", season=SEASON,
                    stamp="2026-01-01", due=None, receipt=None):
                return uid, tariff, pay, status, season, stamp, due, receipt
            await conn.executemany(
                "INSERT INTO users(telegram_id,payment_option,payment_status,status,season,registration_date,"
                "payment_due,receipt_file_id) VALUES (?,?,?,?,?,?,?,?)", [
                    row(11), row(13, "Льгота", "not_paid"), row(14, pay="not_paid"),
                    row(15, "Льгота", "receipt_sent"), row(16, "Льгота", "not_paid", due="2026-01-10"),
                    row(17, pay="not_paid"), row(18, season="Архив"), row(19, status="rejected"),
                    row(20, status="pending"), row(21, status="waitlist"), row(22, stamp=" "),
                    row(23, "Льгота", "overdue"), row(24, "Льгота", "not_paid", receipt="fake"),
                    row(26, "Неизвестный", "not_paid"), row(-2), row(0), row("invalid-id"), row(1.5), row(27, season=None),
                    row(28), row(29, None, "not_paid"),
                ],
            )
            await conn.execute("UPDATE users SET mute_broadcasts = 1 WHERE telegram_id = 28")
            await conn.commit()
    asyncio.run(seed())


async def compose(w, label=msp.EVERYONE):
    await w.send(OWNER, "/broadcast")
    await w.tap(OWNER, buttons(w)[label])
    await w.send(OWNER, BODY)
    return next(key for key in buttons(w).values() if key.startswith(msp.SEND))


def test_preview_union_quiet_delivery_and_one_claim_after_restart(conference, monkeypatch):
    queued = []
    monkeypatch.setattr(editor, "_spawn", queued.append)

    async def go():
        async with session(monkeypatch) as w:
            key = await compose(w)
            prompt = w.bot.texts_to(OWNER)[-1]
            for phrase in ("Подтверждённые участники конференции: 3", f"{msp.LABEL}: 3",
                           "В обеих группах: 1", "Всего без повторов: 5",
                           "Пропустят по настройкам уведомлений: 1", "Отправить это 4 пользователям?"):
                assert phrase in prompt
            assert not queued and not await db.list_recent_broadcasts(5)
        async with session(monkeypatch) as w:
            await db.set_notice_flag(28, "broadcasts", False)
            await asyncio.gather(w.tap(OWNER, key), w.tap(OWNER, key))
            assert len(queued) == 1
            await queued.pop()
            delivered = [int(msg.chat_id) for msg in w.bot.calls if isinstance(msg, SendMessage) and msg.text == BODY]
            assert sorted(delivered) == [11, 12, 13, 17]
            log, = await db.list_recent_broadcasts(5)
            assert log["delivered"] == log["total"] == 4
        async with session(monkeypatch) as w:
            await w.tap(OWNER, key)
            assert not queued and len(await db.list_recent_broadcasts(5)) == 1
    asyncio.run(go())


def test_close_requires_fresh_everyone_card_and_election_stays_closed(conference, monkeypatch):
    queued = []
    monkeypatch.setattr(editor, "_spawn", queued.append)

    async def go():
        async with session(monkeypatch) as w:
            election = await compose(w, msp.LABEL)
            opened = await compose(w)
            await w.tap(OWNER, election)
            await w.tap(OWNER, "bc_go")
            assert not queued
            await db.set_poll_status(POLL, "closed")
            await w.tap(OWNER, opened)
            assert not queued and not await db.list_recent_broadcasts(5)
            await w.send(OWNER, "/broadcast")
            menu = buttons(w)
            assert msp.LABEL not in menu and msp.EVERYONE in menu
            await w.tap(OWNER, menu[msp.EVERYONE])
            await w.send(OWNER, BODY)
            assert "анкета закрыта" in w.bot.texts_to(OWNER)[-1]
            closed = next(k for k in buttons(w).values() if k.startswith(msp.SEND))
            await w.tap(OWNER, opened)
            assert not queued
            await w.tap(OWNER, closed)
            assert len(queued) == 1
            await queued.pop()
            assert (await db.list_recent_broadcasts(5))[0]["delivered"] == 4
    asyncio.run(go())


@pytest.mark.parametrize("change", ["membership", "poll", "owner", "bound", "city", "season", "event"])
def test_claim_rechecks_membership_access_and_form(conference, monkeypatch, change):
    queued = []
    monkeypatch.setattr(editor, "_spawn", queued.append)

    async def go():
        async with session(monkeypatch) as w:
            key = await compose(w)
            if change == "membership":
                await db.set_setting("payment_options", "Билет|2500|full;Льгота|100|full")
            elif change == "poll":
                async with db._connect() as conn:
                    await conn.execute("UPDATE polls SET city = 'msk' WHERE id = ?", (POLL,))
                    await conn.commit()
            elif change == "owner":
                monkeypatch.setattr(config, "ADMIN_IDS", [])
            elif change == "bound":
                await db.add_staff(OWNER, "marketing_manager", OWNER, city="msk")
            elif change == "city":
                await db.set_setting("event_city_enabled", "on")
            elif change == "season":
                await db.set_setting("event_season", "Новый сезон")
            else:
                await db.set_setting("event_type", "forum")
            await w.tap(OWNER, key)
            assert not queued and not await db.list_recent_broadcasts(5)
    asyncio.run(go())


def test_city_tariff_and_verified_delegation_use_one_connection(conference, monkeypatch):
    from domain.cities import per_city_key
    from services.comms import msp_broadcast
    from services.forum import conference_entry

    async def go():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting(f"admin_city__{OWNER}", "*")
        await db.set_setting(per_city_key("payment_options", "spb"), "Билет|0|full")
        async with db._connect() as conn:
            await conn.execute("UPDATE users SET event_city = 'spb' WHERE telegram_id = 14")
            await conn.execute("UPDATE users SET delegation_answer_id = 'fake-link' WHERE telegram_id = 29")
            await conn.execute(
                "INSERT INTO delegation_answers(form_id,answer_id,ta_status,linked_telegram_id) "
                "VALUES (9,'fake-link','ok',29)"
            )
            await conn.commit()

        connections = set()
        original = conference_entry.denial
        async def record(conn, uid):
            connections.add(conn)
            return await original(conn, uid)
        monkeypatch.setattr(conference_entry, "denial", record)
        group = await msp_broadcast.load(OWNER, everyone=True, members=True)
        assert group.conference == {11, 13, 14, 28, 29}
        assert len(connections) == 1
    asyncio.run(go())


def test_menu_is_private_and_requires_the_current_shared_form(conference, monkeypatch):
    async def go():
        async with session(monkeypatch) as w:
            await w.send(OWNER, "/broadcast", chat_id=-9001, chat_type="group")
            markup = w.bot.last_markup(-9001)
            assert not markup or msp.EVERYONE not in str(markup)
            await db.add_staff(500, "broadcast_manager", OWNER)
            await w.send(500, "/broadcast")
            assert msp.EVERYONE not in buttons(w, 500)
            await w.send(OWNER, "/broadcast")
            menu = buttons(w)
            assert list(menu).index(msp.EVERYONE) == list(menu).index(msp.LABEL) + 1
            assert "broadcast_all" in menu.values()
            await db.set_setting("event_type", "forum")
            await w.tap(OWNER, menu[msp.EVERYONE])
            assert "изменились" in w.bot.alerts()[-1]
            await w.send(OWNER, "/broadcast")
            assert msp.EVERYONE not in buttons(w)
    asyncio.run(go())
