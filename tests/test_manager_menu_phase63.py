import asyncio

from database import db
from services.access.workspace import tasks
from services.infra.timeutil import msk_now
from shared.staff_access import ALL_CAPABILITIES
from tests.test_staff_assignments_phase63 import roster


def test_day_and_payment(roster):
    async def visible():
        return [r["callback"] for r in await tasks(set(ALL_CAPABILITIES), "spb")]
    run = asyncio.run
    run(db.set_setting("event_city_enabled", "on"))
    run(db.set_setting("payment_enabled", "off"))
    assert "admin_receipts" not in run(visible())
    run(db.set_setting("forum_date__city__spb", msk_now().strftime("%d.%m.%Y")))
    run(db.set_setting("payment_enabled", "on"))
    result = run(visible())
    assert result[0] == "admin_checkin" and "admin_receipts" in result
    assert len(result) == len(set(result))
    assert not run(tasks(set(), "spb"))
    assert all("utm" in row["tags"] for row in run(tasks({"source_links"}, "spb")))


def test_city_change_returns_to_desk(roster):
    from tests.test_admin_roles_phase63 import mixed, USER
    from tests.test_roles_phase8 import dispatch_callback
    mixed()
    _, event = dispatch_callback("admin_city_pick:tyumen", USER)
    assert "Рабочий стол" in event.message.text
    visible = {b.callback_data for row in event.message.markup.inline_keyboard for b in row}
    assert "admin_checkin" in visible and "desk:team" not in visible
    _, event = dispatch_callback("admin_menu", USER)
    assert "Рабочий стол" in event.message.text


def test_repeat_chat_utm(roster):
    from handlers.admin import cmd_admin_help
    from tests.test_marketing_role_261001 import _fresh_state
    from tests.test_roles_phase8 import FakeMessage
    from tests.test_staff_assignments_phase63 import USER, ADMIN
    run = asyncio.run
    run(db.set_setting("staff_workspace", str(USER)))
    run(db.add_staff(USER, "marketing_manager", ADMIN, city="spb"))
    for _ in range(2):
        message = FakeMessage("/admin utm", user_id=USER)
        run(cmd_admin_help(message, _fresh_state(USER)))
        rows = message.answers[-1][2].inline_keyboard
        assert {b.callback_data for row in rows for b in row if b.callback_data} == {
            "admin_city_switch", "srclink_new", "desk:mine", "admin_source_stats"}
