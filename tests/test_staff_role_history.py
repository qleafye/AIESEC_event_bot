import asyncio
import re
from html import unescape
from unittest.mock import AsyncMock

from config import config
from database import db
from domain.cities import city_label
from services.settings import audit
from tests._dbtpl import fast_init_db
from tests._forum_day_world import RecordingBot, World, attached_dispatcher


def test_owner_sees_grant_and_revoke_with_the_city_at_each_action(tmp_path, monkeypatch):
    from handlers.settings import admin_settings_history as screen

    owner, manager, recipient = 990090, 990091, 990092
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "role-history.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [owner])
    fast_init_db()

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("role_caps_reg_manager", "settings")
        bot = RecordingBot()
        try:
            with attached_dispatcher() as dp:
                w = World(dp, bot, None, None)
                await w.send(owner, "/admin")
                await w.tap(owner, "admin_sec:manage")
                await w.tap(owner, "admin_settings_history")
                keyboard = bot.last_markup(owner)
                assert any(b.callback_data == "admin_role_history" for row in keyboard.inline_keyboard for b in row)
                await w.tap(owner, "admin_role_history")
                assert "Пока нет записей" in bot.texts_to(owner)[-1]
                await db.add_staff(manager, "reg_manager", owner, city="spb")
                await db.add_user({"telegram_id": recipient, "full_name": "Сотрудник <А>",
                                   "registration_date": "2026-12-10 09:00:00"})
                grant = f"roles_addrole:{recipient}:marketing_manager"
                await w.tap(manager, grant)
                await w.tap(manager, grant)
                assert await db.get_staff_city(recipient) == "spb"
                await w.tap(owner, f"roles_city_pick:{recipient}:msk")
                assert await db.get_staff_city(recipient) == "msk"
                await w.tap(owner, f"roles_del:{recipient}:marketing_manager")
                confirm = f"roles_del_ok:{recipient}:marketing_manager"
                assert any(b.callback_data == confirm for row in bot.last_markup(owner).inline_keyboard for b in row)
                await w.tap(owner, confirm)
                await w.tap(owner, confirm)
                assert "marketing_manager" not in await db.get_staff_roles(recipient)

                await w.tap(owner, "admin_role_history")
                text = bot.texts_to(owner)[-1]
                events = [row for row in await audit.latest_role_changes() if row[2] == recipient]
                assert [tuple(row[1:]) for row in events] == [
                    (owner, recipient, "role_revoke", "marketing_manager", "msk"),
                    (manager, recipient, "role_grant", "marketing_manager", "spb"),
                ]
                assert text.index("Роль отозвана") < text.index("Роль выдана")
                assert text.count("Сотрудник &lt;А&gt;") == 2
                assert "Маркетинг" in text and await city_label("spb") in text and await city_label("msk") in text
                assert "admin_settings_history" in {
                    b.callback_data for row in bot.last_markup(owner).inline_keyboard for b in row
                }
                await w.tap(owner, "admin_settings_history")
                assert "Журнал изменений настроек" in bot.texts_to(owner)[-1]

                await db.add_staff(recipient, "owner", owner)
                await w.tap(recipient, "admin_role_history")
                assert "История ролей" in bot.texts_to(recipient)[-1]
                await db.add_staff(manager, "owner", owner, city="spb")
                await w.tap(owner, f"roles_del_ok:{recipient}:owner")
                assert "owner" not in await db.get_staff_roles(recipient)
                read = AsyncMock()
                monkeypatch.setattr(screen, "role_history_text", read)
                for uid in (manager, recipient):
                    await w.tap(uid, "admin_role_history")
                    assert "владельцу" in bot.alerts()[-1]
                read.assert_not_awaited()
        finally:
            await bot.session.close()

    asyncio.run(scenario())


def test_ten_role_events_fit_in_one_message_and_keep_distinct_people(tmp_path, monkeypatch):
    from handlers.settings.admin_settings_history import role_history_text

    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "long-names.db"))
    fast_init_db()

    async def scenario():
        stamp = "2026-12-10 09:00:00"
        user_ids = (990111, 990112)
        name = "🏙" * 100 + "<учебный>"
        for uid in user_ids:
            await db.add_user({"telegram_id": uid, "full_name": name, "registration_date": stamp})
        async with db._connect() as conn:
            rows = [(stamp, *user_ids, "role_grant", "старая роль", None)]
            rows += [(stamp, *user_ids, "role_grant", "роль<" + "🎟" * 100, "город<" + "🏙" * 100)] * 9
            rows += [(stamp, None, user_ids[1], "role_revoke", "volunteer", None)]
            await conn.executemany(
                "INSERT INTO staff_audit (created_at,admin_id,subject_id,action,setting_key,city) "
                "VALUES (?,?,?,?,?,?)", rows,
            )
            await conn.commit()
        text = await role_history_text()
        assert text.index("Роль отозвана") < text.index("Роль выдана")
        assert text.count("Роль выдана") == 9
        assert all(str(uid) in text for uid in user_ids)
        assert "старая роль" not in text and "город&lt;" in text and "роль&lt;" in text
        assert "Все города" in text
        visible = unescape(re.sub(r"<[^>]+>", "", text))
        assert len(visible.encode("utf-16-le")) // 2 <= 4096

    asyncio.run(scenario())


def test_volunteer_invite_records_link_creator_and_person_who_revoked_it(tmp_path, monkeypatch):
    creator, remover, volunteer = 990121, 990122, 990123
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "invite-events.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [creator, remover])
    fast_init_db()

    async def scenario():
        await db.set_setting("volunteer_invite_enabled", "on")
        await db.set_setting("event_city_enabled", "on")
        await db.create_volunteer_invite("history", "spb", creator, None, None, max_uses=1)
        bot = RecordingBot()
        try:
            with attached_dispatcher() as dp:
                w = World(dp, bot, None, None)
                await w.send(volunteer, "/start vol_history")
                await w.send(volunteer, "/start vol_history")
                assert await db.get_staff_roles(volunteer) == ["volunteer"]
                assert (await db.get_volunteer_invite("history"))["used"] == 1
                await w.tap(remover, "volinv_users:history")
                remove = f"volinv_removeuser:history:{volunteer}"
                assert any(b.callback_data == remove for row in bot.last_markup(remover).inline_keyboard for b in row)
                await w.tap(remover, remove)
                await w.tap(remover, remove)
                assert await db.get_staff_roles(volunteer) == []
                events = await audit.latest_role_changes()
                assert [tuple(row[1:]) for row in events] == [
                    (remover, volunteer, "role_revoke", "volunteer", "spb"),
                    (creator, volunteer, "role_grant", "volunteer", "spb"),
                ]
        finally:
            await bot.session.close()

    asyncio.run(scenario())
