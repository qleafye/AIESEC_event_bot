import asyncio

from database import db
from domain.cities import per_city_key
from handlers.settings import admin_sections
from tests.test_notify_scope_yl import EDITOR, SPB, ready


def test_guide_tracks_effective_modes_and_values(ready):
    async def scenario():
        text, keyboard = await admin_sections.section_screen(EDITOR, "apps")
        assert "общий таймер" in text and "Изменить для города»" in text
        assert any(b.callback_data == "settings_notify:change:spb" for row in keyboard.inline_keyboard for b in row)
        await db.set_setting(per_city_key("pending_notify_mode", SPB), "instant")
        await db.set_setting(per_city_key("reg_submit_notify_mode", SPB), "digest")
        await db.set_setting(per_city_key("reg_submit_digest_max_minutes", SPB), "0")
        text, _ = await admin_sections.section_screen(EDITOR, "apps")
        assert "выбрана пачка" in text and "без предела" in text
        assert "после каждой заявки" in text and "от первой неотправленной заявки" in text
        assert "Отчётность" in text and "По одной" in text
        await db.set_setting(per_city_key("reg_submit_notify_mode", SPB), "each")
        text, _ = await admin_sections.section_screen(EDITOR, "apps")
        assert "выбрана отправка по одной" in text and "Полная анкета»" in text

    asyncio.run(scenario())
