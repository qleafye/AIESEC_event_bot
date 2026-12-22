"""После «Всё верно» чек можно прислать сразу, даже когда выбора тарифа нет."""
import asyncio

import pytest
from aiogram.types import Document

from config import config
from database import db
from handlers import payment
from handlers.registration import Registration
from tests._dbtpl import fast_init_db
from tests._forum_day_world import RecordingBot, World, attached_dispatcher


@pytest.mark.parametrize("track,approval,price,expects_receipt", [
    ("full", "auto", 100, True),
    ("party_overnight", "auto", 80, True),
    ("party_noovernight", "auto", 50, True),
    ("full", "manual", 100, False),
    ("full", "auto", 0, False),
])
def test_confirmation_hands_off_to_payment(tmp_path, monkeypatch, track, approval, price, expects_receipt):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "conf.db"))
    monkeypatch.setattr(config, "GOOGLE_SHEET_ID", "")
    monkeypatch.setattr(payment, "_last_receipt_upload", {})
    monkeypatch.setattr(payment, "_storage", None)
    fast_init_db()

    async def run():
        for key, value in {
            "event_type": "conference", "registration_mode": "full",
            "party_enabled": "on", "full_approval": approval, "party_approval": approval,
            "payment_enabled": "on", "payment_options": f"Билет|{price}|{track}",
        }.items():
            await db.set_setting(key, value)
        uid = 702222
        bot = RecordingBot()
        with attached_dispatcher() as dp:
            world = World(dp, bot, None, None)
            state = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await state.set_state(Registration.confirm)
            await state.set_data({"full_name": "Тест Делегат", "participant_type": track})
            await world.send(uid, "Всё верно")
            expected = "pending" if approval == "manual" else "approved"
            assert (await db.get_user(uid))["status"] == expected
            assert await state.get_data() == {}
            if expects_receipt:
                assert await state.get_state() == Registration.receipt_upload.state
                await world.send(uid, document=Document(
                    file_id="test_pdf", file_unique_id="test_pdf", mime_type="application/pdf",
                    file_name="test.pdf", file_size=100,
                ))
                assert (await db.get_user(uid))["payment_status"] == "receipt_sent"
                assert await db.get_receipt_pending_count() == 1
            assert await state.get_state() is None
        await bot.session.close()

    asyncio.run(run())
