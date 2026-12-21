"""Путь от подачи до подробной анкеты через сводку без отправки в Telegram."""
import asyncio
import html
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
from handlers.applications import admin_moderation
from services import reg_digest
from services.applications import applications
from services.comms import reminders
from services.registration import reg_finalize
from tests._dbtpl import fast_init_db


def test_summary_opens_configured_card_then_complete_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "summary.db"))
    monkeypatch.setattr(config, "ADMIN_IDS", [101])
    fast_init_db()
    monkeypatch.setattr(reg_finalize, "write_sheet_row", AsyncMock())
    notify = AsyncMock()
    monkeypatch.setattr(reg_digest, "notify_application", notify)

    async def drive():
        await db.set_setting("event_city_enabled", "off")
        await db.set_setting("pending_notify_mode", "batched")
        await db.set_setting("reg_submit_notify_mode", "digest")
        await db.set_setting("modcard_fields", "goal")
        await db.set_setting("modcard_answer_limit", "50")
        goal = "Практика " + "а" * 100 + " конец"
        await db.add_user({
            "telegram_id": 202, "full_name": "Участник", "participant_type": "full",
            "goal": goal, "phone": "СКРЫТО", "event_city": "spb",
            "registration_date": "2026-12-21 01:00:00",
        })
        await db.set_user_status(202, "pending")
        await db.set_setting("city_label__spb", "Петербург")
        bot = AsyncMock()
        await reg_finalize.post_finalize(bot, 202, "new")
        notify.assert_not_awaited()
        bot.send_message.assert_not_awaited()

        summary = await reminders._text_for_recipient(101)
        assert "1" in summary and "Участник" not in summary and "СКРЫТО" not in summary
        callback = SimpleNamespace(
            data=reminders._OPEN_APPS_KB.inline_keyboard[0][0].callback_data,
            from_user=SimpleNamespace(id=101), message=SimpleNamespace(answer=AsyncMock()),
            answer=AsyncMock(),
        )
        assert callback.data == "admin_applications"
        state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=10, chat_id=101, user_id=101))
        await admin_moderation.show_applications(callback, state)
        card = callback.message.answer.await_args
        assert "Практика" in card.args[0] and "конец" not in card.args[0] and "СКРЫТО" not in card.args[0]
        web = await applications.card_payload(await db.get_user(202))
        assert any("Практика" in value for _, value in web["main_fields"])
        assert any(value == "СКРЫТО" for _, value in web["extra_fields"])

        buttons = card.kwargs["reply_markup"].inline_keyboard
        assert any(b.callback_data == "appr_full:202" for row in buttons for b in row)
        callback.data = "appr_full:202"
        callback.message.answer.reset_mock()
        await admin_moderation.appr_full(callback)
        details = html.unescape("".join(c.args[0] for c in callback.message.answer.await_args_list))
        assert goal in details and "СКРЫТО" in details
        assert "Полная анкета" in details and "Петербург" in details
        assert "Новая регистрация" not in details and "Тип заявки: full" not in details
        assert (await db.get_user(202))["status"] == "pending"

        # У старой кнопки сохраняется ID заявки, даже если модератор сменил город.
        from handlers.settings import admin_core
        monkeypatch.setattr(admin_core, "_admin_city_scope", AsyncMock(return_value=("other", ())))
        callback.message.answer.reset_mock()
        await admin_moderation.appr_full(callback)
        callback.message.answer.assert_not_awaited()
        assert callback.answer.await_args.kwargs["show_alert"]

    asyncio.run(drive())
