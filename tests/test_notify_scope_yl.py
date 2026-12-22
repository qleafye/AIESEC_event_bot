import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config import config
from database import db
from database.staff_assignments import change_assignment, migrate_staff_assignments
from domain.access.assignments import Assignment, load_access
from domain.cities import ALL_CITIES, get_setting_typed_for_city, per_city_key, set_admin_city
from domain.settings.ops import can_write_common
from handlers import admin
from handlers.access.admin_caps import required_capability
from handlers.settings import admin_sections, admin_settings, admin_settings_notify
from services import reg_digest, scheduler
from services.comms import reminders
from services.registration import reg_finalize
from services.settings.audit import set_setting_by_admin
from tests._dbtpl import fast_init_db
from tests.test_admin_sections_ia20 import FakeCallback
from tests.test_reg_digest_city_261128 import _FakeScheduler


ADMIN = 970001
EDITOR = 970002
SPB_MODERATOR = 970003
TYUMEN_MODERATOR = 970004
SPB = "spb"
TYUMEN = "tyumen"
MODE = "pending_notify_mode"
SPB_MODE = per_city_key(MODE, SPB)
TYUMEN_MODE = per_city_key(MODE, TYUMEN)


@pytest.fixture
def ready(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "notify_scope_yl.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])
    fast_init_db()

    async def seed():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("city_label__spb", "Петербург")
        await db.set_setting("city_label__tyumen", "Тюмень")
        await db.set_setting(MODE, "batched")
        await db.set_setting(SPB_MODE, "batched")
        await db.set_setting("pending_reminder_interval", "1800")
        await db.set_setting("reg_submit_digest_minutes", "15")
        await db.set_setting("reg_submit_digest_max_minutes", "20")
        assert await db.add_staff(EDITOR, "owner", ADMIN)
        assert await db.add_staff(SPB_MODERATOR, "reg_manager", ADMIN, city=SPB)
        assert await db.add_staff(TYUMEN_MODERATOR, "reg_manager", ADMIN, city=TYUMEN)
        assert await set_admin_city(EDITOR, SPB)

    asyncio.run(seed())


def _button(keyboard, text):
    return next(
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
        if text in button.text
    )


def _callbacks(keyboard):
    return [button.callback_data for row in keyboard.inline_keyboard for button in row]


async def _tap(data, uid=EDITOR, *, message_id=1, chat_id=None):
    callback = FakeCallback(data, user_id=uid)
    callback.message.chat = SimpleNamespace(id=uid if chat_id is None else chat_id)
    callback.message.message_id = message_id
    await admin.router.propagate_event("callback_query", callback, event_from_user=callback.from_user)
    return callback


async def _snapshot():
    common = await db.get_setting(MODE)
    spb = await db.get_setting(SPB_MODE)
    tyumen = await db.get_setting(TYUMEN_MODE)
    return common, spb, tyumen


async def _preview(text, uid=EDITOR, *, message_id=1, chat_id=None):
    _, keyboard = await admin_sections.section_screen(uid, "apps")
    return await _tap(_button(keyboard, text), uid, message_id=message_id, chat_id=chat_id)


async def _confirm(preview, uid=EDITOR):
    return await _tap(
        _button(preview.message.markup, "Подтвердить"), uid,
        message_id=preview.message.message_id, chat_id=preview.message.chat.id,
    )


def test_legacy_button_never_writes_common(ready):
    async def scenario():
        before = await _snapshot()
        callback = FakeCallback("settings_toggle_notify", user_id=EDITOR)
        await admin_settings.toggle_notify_mode(callback)
        after = await _snapshot()
        print(f"Ключи общий, Петербург, Тюмень: {before} → {after}")
        assert before == after == ("batched", "batched", None)
        assert callback.answers[0][1]

    asyncio.run(scenario())


def test_city_change_requires_confirmation_and_preserves_audit(ready):
    async def scenario():
        text, keyboard = await admin_sections.section_screen(EDITOR, "apps")
        print(f"Исходный экран:\n{text}")
        print([button.text for row in keyboard.inline_keyboard for button in row if "заявках:" in button.text])
        assert "Петербург" in text and "свой режим" in text
        start = _button(keyboard, "Изменить для города")
        assert required_capability(callback_data=start) == "settings"
        preview = await _tap(start)
        assert await _snapshot() == ("batched", "batched", None)
        assert "Петербург" in preview.message.text and "О каждой" in preview.message.text
        confirmed = await _confirm(preview)
        after = await _snapshot()
        print(f"Ключи общий, Петербург, Тюмень после подтверждения: {after}")
        print(f"Экран после подтверждения:\n{confirmed.message.text}")
        assert after == ("batched", "instant", None)
        assert "О каждой" in confirmed.message.text and "свой режим" in confirmed.message.text
        assert await get_setting_typed_for_city(MODE, TYUMEN) == "batched"
        async with db._connect() as conn:
            async with conn.execute(
                "SELECT admin_id, action, setting_key FROM staff_audit WHERE setting_key = ?",
                (SPB_MODE,),
            ) as cursor:
                assert await cursor.fetchall() == [(EDITOR, "set", SPB_MODE)]

    asyncio.run(scenario())


def test_stale_header_modified_value_cancel_and_repeated_confirmation(ready):
    async def scenario():
        _, keyboard = await admin_sections.section_screen(EDITOR, "apps")
        start = _button(keyboard, "Изменить для города")
        preview = await _tap(start)
        assert await set_admin_city(EDITOR, TYUMEN)
        stale = await _tap(start)
        assert "Шапка изменилась" in stale.answers[0][0]
        assert "Шапка изменилась" in (await _confirm(preview)).answers[0][0]
        assert await _snapshot() == ("batched", "batched", None)
        assert await set_admin_city(EDITOR, SPB)

        preview = await _preview("Изменить для города")
        wrong_message = await _tap(_button(preview.message.markup, "Подтвердить"), message_id=2)
        assert "устарело" in wrong_message.answers[0][0]
        cancel = await _tap(_button(preview.message.markup, "Отмена"))
        assert "отменено" in cancel.answers[0][0]
        assert "устарело" in (await _confirm(preview)).answers[0][0]
        assert await _snapshot() == ("batched", "batched", None)

        preview = await _preview("Изменить для города")
        await db.delete_setting(SPB_MODE)  # Режим совпадает, источник меняется.
        assert "Режим уже изменился" in (await _confirm(preview)).answers[0][0]
        assert await _snapshot() == ("batched", None, None)

        preview = await _preview("Изменить для города")
        results = await asyncio.gather(_confirm(preview), _confirm(preview))
        assert sum("Сохранено" in result.answers[0][0] for result in results) == 1
        assert sum("устарело" in result.answers[0][0] for result in results) == 1
        assert await _snapshot() == ("batched", "instant", None)
        async with db._connect() as conn:
            assert await conn.execute_fetchall(
                "SELECT action FROM staff_audit WHERE setting_key = ?", (SPB_MODE,),
            ) == [("set",)]

    asyncio.run(scenario())


def test_explicit_common_confirmation_reset_and_city_without_override(ready):
    async def scenario():
        assert await set_admin_city(EDITOR, TYUMEN)
        text, keyboard = await admin_sections.section_screen(EDITOR, "apps")
        assert "Тюмень" in text and "наследует общий режим" in text
        assert not any(":reset:" in cb for cb in _callbacks(keyboard) if cb)
        forged_reset = await _tap("settings_notify:reset:tyumen")
        assert "нет своего режима" in forged_reset.answers[0][0]
        forged_general = await _tap("settings_notify:change:*")
        assert "Шапка изменилась" in forged_general.answers[0][0]
        assert await _snapshot() == ("batched", "batched", None)

        assert await set_admin_city(EDITOR, ALL_CITIES)
        text, keyboard = await admin_sections.section_screen(EDITOR, "apps")
        assert "Общий режим" in text
        assert _button(keyboard, "Изменить общий режим") == "settings_notify:change:*"
        preview = await _preview("Изменить общий режим")
        assert "города, которые наследуют общий режим" in preview.message.text
        assert await _snapshot() == ("batched", "batched", None)
        saved = await _confirm(preview)
        assert "Общий режим" in saved.message.text and "О каждой" in saved.message.text
        assert await _snapshot() == ("instant", "batched", None)
        assert await get_setting_typed_for_city(MODE, TYUMEN) == "instant"

        assert await set_admin_city(EDITOR, SPB)
        preview = await _preview("Наследовать общий режим")
        assert "Петербург" in preview.message.text and "О каждой" in preview.message.text
        assert await _snapshot() == ("instant", "batched", None)
        reset = await _confirm(preview)
        assert "наследует общий режим" in reset.message.text and "О каждой" in reset.message.text
        assert await _snapshot() == ("instant", None, None)
        assert "устарело" in (await _confirm(preview)).answers[0][0]
        async with db._connect() as conn:
            rows = await conn.execute_fetchall(
                "SELECT admin_id, action, setting_key FROM staff_audit WHERE setting_key IN (?, ?) ORDER BY id",
                (MODE, SPB_MODE),
            )
        assert rows == [(EDITOR, "set", MODE), (EDITOR, "delete", SPB_MODE)]

    asyncio.run(scenario())


def test_limited_roles_and_revocation_at_confirmation(ready):
    async def scenario():
        async def grant(uid, row):
            owner = await load_access(ADMIN)
            current = await load_access(uid)
            await change_assignment(ADMIN, uid, row, actor_version=owner.version,
                                    target_version=current.version)

        _, keyboard = await admin_sections.section_screen(SPB_MODERATOR, "apps")
        assert not any(cb.startswith("settings_notify:") for cb in _callbacks(keyboard) if cb)
        denied = await _tap("settings_notify:change:spb", SPB_MODERATOR)
        assert denied.answers[0][1] and denied.message.edit_calls == 0

        assert await migrate_staff_assignments() == 3
        await grant(SPB_MODERATOR, Assignment("reg_manager", SPB, allow=frozenset({"settings"})))
        city_only = await _preview("Изменить для города", SPB_MODERATOR)
        await _confirm(city_only, SPB_MODERATOR)
        assert await _snapshot() == ("batched", "instant", None)
        assert not await set_admin_city(SPB_MODERATOR, ALL_CITIES)
        assert not await can_write_common(SPB_MODERATOR)

        await grant(EDITOR, Assignment("owner", ALL_CITIES))
        assert await set_admin_city(EDITOR, ALL_CITIES)
        preview = await _preview("Изменить общий режим")
        await db.set_setting("role_caps_owner", "settings\nmoderate_reg")
        assert not await can_write_common(EDITOR)
        denied = await _confirm(preview)
        assert "нет права" in denied.answers[0][0]
        _, keyboard = await admin_sections.section_screen(EDITOR, "apps")
        assert "settings_notify:change:*" not in _callbacks(keyboard)
        assert await _snapshot() == ("batched", "instant", None)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("header", "button", "key"),
    [(SPB, "Изменить для города", SPB_MODE), (ALL_CITIES, "Изменить общий режим", MODE)],
)
def test_independent_admin_confirmations_compete_only_at_write(ready, header, button, key):
    async def scenario():
        assert await set_admin_city(EDITOR, header)
        assert await set_admin_city(ADMIN, header)
        chat_id = -970200
        first = await _preview(button, EDITOR, message_id=2, chat_id=chat_id)
        second = await _preview(button, ADMIN, message_id=2, chat_id=chat_id)
        assert _button(first.message.markup, "Подтвердить") != _button(second.message.markup, "Подтвердить")
        denied = await _confirm(first, ADMIN)
        assert "устарело" in denied.answers[0][0]
        assert await _snapshot() == ("batched", "batched", None)
        results = await asyncio.gather(_confirm(first, EDITOR), _confirm(second, ADMIN))
        assert sum("Сохранено" in result.answers[0][0] for result in results) == 1
        assert sum("Режим уже изменился" in result.answers[0][0] for result in results) == 1
        winner = next(result.from_user.id for result in results if "Сохранено" in result.answers[0][0])
        assert await db.get_setting(key) == "instant"
        other_key = SPB_MODE if key == MODE else MODE
        assert await db.get_setting(other_key) == "batched"
        async with db._connect() as conn:
            assert await conn.execute_fetchall(
                "SELECT admin_id, action, old_value, new_value FROM staff_audit WHERE setting_key = ?", (key,),
            ) == [(winner, "set", "batched", "instant")]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("header", "button"), [(SPB, "Изменить для города"), (ALL_CITIES, "Изменить общий режим")],
)
def test_role_update_committed_before_setting_write_is_used(ready, monkeypatch, header, button):
    async def scenario():
        assert await set_admin_city(EDITOR, header)
        preview = await _preview(button)
        entered_write = asyncio.Event()
        write = admin_settings_notify.write_confirmed_setting_by_admin

        async def watch_write(*args):
            entered_write.set()
            return await write(*args)

        monkeypatch.setattr(admin_settings_notify, "write_confirmed_setting_by_admin", watch_write)
        async with db._connect() as role_writer:
            await role_writer.execute("BEGIN IMMEDIATE")
            await role_writer.execute(
                "INSERT OR REPLACE INTO bot_settings (key, value) VALUES ('role_caps_owner', 'moderate_reg')",
            )
            click = asyncio.create_task(_confirm(preview))
            await asyncio.wait_for(entered_write.wait(), timeout=10)
            await role_writer.commit()
        denied = await click
        assert "нет права" in denied.answers[0][0]
        assert await _snapshot() == ("batched", "batched", None)
        async with db._connect() as conn:
            assert await conn.execute_fetchall(
                "SELECT setting_key FROM staff_audit WHERE setting_key IN (?, ?)", (MODE, SPB_MODE),
            ) == []

    asyncio.run(scenario())


def test_cancel_restart_and_old_message_cannot_commit_same_snapshot(ready, monkeypatch):
    async def scenario():
        assert await set_admin_city(EDITOR, ALL_CITIES)
        canceled = await _preview("Изменить общий режим", message_id=10)
        cancel = await _tap(_button(canceled.message.markup, "Отмена"), message_id=10)
        assert "отменено" in cancel.answers[0][0]
        assert "устарело" in (await _confirm(canceled)).answers[0][0]
        legacy = await _tap("settings_toggle_notify", message_id=9)
        assert "устарела" in legacy.answers[0][0]
        assert await _snapshot() == ("batched", "batched", None)

        before_restart = await _preview("Изменить общий режим", message_id=11)
        monkeypatch.setattr(admin_settings_notify, "_pending_notify_confirmations", {})
        assert "устарело" in (await _confirm(before_restart)).answers[0][0]
        assert await _snapshot() == ("batched", "batched", None)

        present = await _preview("Изменить общий режим", message_id=12)
        assert "Сохранено" in (await _confirm(present)).answers[0][0]
        reverse = await _preview("Изменить общий режим", message_id=13)
        assert "Сохранено" in (await _confirm(reverse)).answers[0][0]
        assert await _snapshot() == ("batched", "batched", None)

        for preview in (canceled, before_restart, present):
            assert "устарело" in (await _confirm(preview)).answers[0][0]
        assert "устарела" in (await _tap("settings_toggle_notify", message_id=9)).answers[0][0]
        assert await _snapshot() == ("batched", "batched", None)
        async with db._connect() as conn:
            assert await conn.execute_fetchall(
                "SELECT old_value, new_value FROM staff_audit WHERE setting_key = ? ORDER BY id", (MODE,),
            ) == [("batched", "instant"), ("instant", "batched")]

    asyncio.run(scenario())


def test_new_confirmation_replaces_previous_message_for_same_editor_and_area(ready):
    async def scenario():
        old = await _preview("Изменить для города", message_id=15)
        current = await _preview("Изменить для города", message_id=16)
        assert await _snapshot() == ("batched", "batched", None)
        assert "устарело" in (await _confirm(old)).answers[0][0]
        assert await _snapshot() == ("batched", "batched", None)
        assert "Сохранено" in (await _confirm(current)).answers[0][0]
        assert await _snapshot() == ("batched", "instant", None)

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["mode", "common_mode", "inheritance", "header", "role_template", "assignment"])
def test_changes_restored_to_the_original_values_still_expire_confirmation(ready, change):
    async def scenario():
        scope, change_button = (
            (ALL_CITIES, "Изменить общий режим") if change == "common_mode" else (SPB, "Изменить для города")
        )
        assert await set_admin_city(EDITOR, scope)
        if change == "inheritance":
            await db.delete_setting(SPB_MODE)
        if change == "role_template":
            await set_setting_by_admin(ADMIN, "role_caps_owner", "settings\ncommon\nmoderate_reg")
        if change == "assignment":
            assert await migrate_staff_assignments() == 3
            original_access = await load_access(EDITOR)
        previous = await _snapshot()
        old = await _preview(change_button, message_id=17)
        if change in ("mode", "common_mode", "inheritance"):
            assert await set_admin_city(ADMIN, scope)
            first = await _preview(change_button, ADMIN)
            assert "Сохранено" in (await _confirm(first, ADMIN)).answers[0][0]
            button = "Наследовать общий режим" if change == "inheritance" else change_button
            second = await _preview(button, ADMIN)
            assert "Сохранено" in (await _confirm(second, ADMIN)).answers[0][0]
        elif change == "header":
            assert await set_admin_city(EDITOR, TYUMEN)
            assert await set_admin_city(EDITOR, SPB)
        elif change == "role_template":
            await set_setting_by_admin(ADMIN, "role_caps_owner", "moderate_reg")
            await set_setting_by_admin(ADMIN, "role_caps_owner", "settings\ncommon\nmoderate_reg")
        else:
            owner = await load_access(ADMIN)
            original = Assignment("reg_manager", TYUMEN)
            editor = await load_access(EDITOR)
            await change_assignment(ADMIN, EDITOR, original, actor_version=owner.version,
                                    target_version=editor.version)
            updated = await load_access(EDITOR)
            await change_assignment(ADMIN, EDITOR, original, actor_version=owner.version,
                                    target_version=updated.version, remove=True)
            assert (await load_access(EDITOR)).version == original_access.version
        assert await _snapshot() == previous
        denied = await _confirm(old)
        assert "менялись" in denied.answers[0][0]
        assert await _snapshot() == previous

    asyncio.run(scenario())


async def _application(uid, name, city):
    await db.add_user({
        "telegram_id": uid, "full_name": name, "participant_type": "full",
        "registration_date": "2026-12-22 11:38:00", "event_city": city,
        "goal": f"Детали анкеты {name}",
    })
    await db.set_user_status(uid, "pending")


def test_each_format_uses_actual_delivery_and_does_not_send_to_another_city(ready, monkeypatch):
    async def scenario():
        bot = SimpleNamespace(send_message=AsyncMock())
        monkeypatch.setattr(reg_finalize, "write_sheet_row", AsyncMock())
        preview = await _preview("Изменить для города")
        before_text, _ = await admin_sections.section_screen(EDITOR, "apps")
        assert "1800 с" in before_text and "15 мин" in before_text and "предел 20 мин" in before_text
        assert "не действует для заявок на рассмотрении" in before_text
        await _confirm(preview)
        await _application(970101, "Первая", SPB)
        await _application(970102, "Соседняя", TYUMEN)
        await reg_finalize.post_finalize(bot, 970101, "new")
        assert {call.args[0] for call in bot.send_message.await_args_list} == {
            ADMIN, EDITOR, SPB_MODERATOR,
        }
        short = [call.args[1] for call in bot.send_message.await_args_list]
        assert all("Первая" in text and "Детали анкеты" not in text for text in short)

        bot.send_message.reset_mock()
        await reg_finalize.post_finalize(bot, 970102, "new")
        bot.send_message.assert_not_awaited()
        typed_format = per_city_key("reg_submit_notify_format", SPB)
        await db.set_setting(typed_format, "full")
        await _application(970103, "Вторая", SPB)
        await reg_finalize.post_finalize(bot, 970103, "new")
        assert {call.args[0] for call in bot.send_message.await_args_list} == {
            ADMIN, EDITOR, SPB_MODERATOR,
        }
        full = [call.args[1] for call in bot.send_message.await_args_list]
        assert all("Детали анкеты Вторая" in text for text in full)
        active_text, _ = await admin_sections.section_screen(EDITOR, "apps")
        assert "Полная анкета (действует при отправке по одной)" in active_text
        assert "не действует при отправке по одной" in active_text

    asyncio.run(scenario())


@pytest.mark.parametrize(("cap", "due"), [(0, "12:02"), (20, "11:58")])
def test_digest_deadlines_empty_restart_delivery_and_repeat(ready, monkeypatch, cap, due):
    class FrozenClock:
        def __init__(self):
            self.value = None

        def now(self, tz=None):
            return self.value

        strptime = staticmethod(datetime.strptime)

    async def scenario():
        bot = SimpleNamespace(send_message=AsyncMock())
        clock = FrozenClock()
        fake_scheduler = _FakeScheduler()
        monkeypatch.setattr(reg_finalize, "write_sheet_row", AsyncMock())
        monkeypatch.setattr(reg_digest, "datetime", clock)
        monkeypatch.setattr(reg_digest, "msk_now", clock.now)
        monkeypatch.setattr(scheduler, "_bot", bot)
        monkeypatch.setattr(scheduler, "_scheduler", fake_scheduler)
        assert await reg_digest.send_reg_digest(SPB) == 0
        assert await reg_digest.rearm_pending_digests() == []
        bot.send_message.assert_not_awaited()

        await _confirm(await _preview("Изменить для города"))
        await db.set_setting(per_city_key("reg_submit_notify_mode", SPB), "digest")
        await db.set_setting(per_city_key("reg_submit_digest_max_minutes", SPB), str(cap))
        clock.value = datetime(2026, 12, 22, 11, 38, tzinfo=scheduler.MOSCOW_TZ)
        await _application(970111, "Первая", SPB)
        await reg_finalize.post_finalize(bot, 970111, "new")
        clock.value = clock.value.replace(minute=47)
        await _application(970112, "Вторая", SPB)
        await reg_finalize.post_finalize(bot, 970112, "new")
        await _application(970113, "Соседняя", TYUMEN)
        await reg_finalize.post_finalize(bot, 970113, "new")
        assert await db.list_unsent_reg_digest(TYUMEN) == []
        assert [row["telegram_id"] for row in await db.list_unsent_reg_digest(SPB)] == [970111, 970112]
        job_id = reg_digest.digest_job_id(SPB)
        assert fake_scheduler.jobs[job_id]["run_date"].strftime("%H:%M") == due
        bot.send_message.assert_not_awaited()

        restarted_scheduler = _FakeScheduler()
        monkeypatch.setattr(scheduler, "_scheduler", restarted_scheduler)
        clock.value = clock.value.replace(minute=50)
        assert await reg_digest.rearm_pending_digests() == [SPB]
        assert restarted_scheduler.jobs[job_id]["run_date"].strftime("%H:%M") == due
        assert await reg_digest.rearm_pending_digests() == []

        overdue_scheduler = _FakeScheduler()
        monkeypatch.setattr(scheduler, "_scheduler", overdue_scheduler)
        clock.value = clock.value.replace(hour=12, minute=5)
        assert await reg_digest.rearm_pending_digests() == [SPB]
        assert overdue_scheduler.jobs[job_id]["run_date"] == clock.value
        assert await reg_digest.rearm_pending_digests() == []

        persisted_scheduler = _FakeScheduler()
        persisted_scheduler.jobs[job_id] = SimpleNamespace(
            next_run_time=restarted_scheduler.jobs[job_id]["run_date"], misfire_grace_time=86400,
        )
        monkeypatch.setattr(scheduler, "_scheduler", persisted_scheduler)
        assert await reg_digest.rearm_pending_digests() == []  # APScheduler ещё может исполнить джобу.
        clock.value += timedelta(days=2)
        assert await reg_digest.rearm_pending_digests() == [SPB]
        assert persisted_scheduler.jobs[job_id]["run_date"] == clock.value
        assert await reg_digest.rearm_pending_digests() == []

        func, trigger, kwargs = persisted_scheduler.add_calls[0]
        assert trigger == "date" and kwargs["args"] == [SPB]
        assert kwargs["replace_existing"] is True
        assert await func(*kwargs["args"]) == 3
        assert {call.args[0] for call in bot.send_message.await_args_list} == {
            ADMIN, EDITOR, SPB_MODERATOR,
        }
        assert all("Первая" in call.args[1] and "Вторая" in call.args[1]
                   and "Соседняя" not in call.args[1] for call in bot.send_message.await_args_list)
        assert await db.list_unsent_reg_digest(SPB) == []
        assert await func(*kwargs["args"]) == 0
        assert bot.send_message.await_count == 3
        print(f"Дайджест: 11:38 и 11:47 + 15 мин, предел {cap}: {due}")

    asyncio.run(scenario())


def test_pending_queue_summary_checks_seconds_empty_queue_and_city(ready, monkeypatch):
    class EndIteration(Exception):
        pass

    async def scenario():
        async def stop_after_iteration(interval, event):
            assert interval == 1800
            raise EndIteration

        bot = SimpleNamespace(send_message=AsyncMock())
        monkeypatch.setattr(reminders, "_last_summary_at", None)
        monkeypatch.setattr(reminders, "_blocked_admins", set())
        monkeypatch.setattr(reminders, "_wait_for_next_summary", stop_after_iteration)
        with pytest.raises(EndIteration):
            await reminders.pending_reminder_loop(bot)
        bot.send_message.assert_not_awaited()

        await _application(970121, "Первая", SPB)
        await _application(970122, "Соседняя", TYUMEN)
        await _application(970123, "Третья", TYUMEN)
        with pytest.raises(EndIteration):
            await reminders.pending_reminder_loop(bot)
        messages = {call.args[0]: call.args[1] for call in bot.send_message.await_args_list}
        assert "Петербург): 1" in messages[SPB_MODERATOR]
        assert "Тюмень): 2" in messages[TYUMEN_MODERATOR]
        assert "в ожидании: 3" in messages[ADMIN]
        assert all("Первая" not in text and "Соседняя" not in text for text in messages.values())

    asyncio.run(scenario())
