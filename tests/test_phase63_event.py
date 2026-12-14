import asyncio

from database import db
from domain.access.assignments import Assignment
from services.forum.calendar_file import calendar_for_city, event_card
from tests.test_staff_assignments_phase63 import USER, roster, change
from tests.test_admin_roles_phase63 import mixed
from tests.test_roles_phase8 import dispatch_callback


def test_no_free_text_hours(roster):
    run = asyncio.run
    mixed()
    run(db.set_setting("forum_date__city__spb","12.03.2027"))
    run(db.set_setting("event_time__city__spb","13:00, начало регистрации с 12:00"))
    card = run(event_card("spb"))
    assert "только дата" in card and "12:00" in card
    assert "DTSTART;VALUE=DATE:20270312" in run(calendar_for_city("spb"))[0].decode()
    run(db.set_setting("forum_time","13:00"))
    run(db.set_setting("forum_end_time__city__spb","12:00"))
    card = run(event_card("spb"))
    assert "общее поле" in card and "диапазон" in card
    text = run(calendar_for_city("spb"))[0].decode()
    assert "DTSTART:20270312T100000Z" in text and "DTEND" not in text


def test_program_editor(roster):
    mixed()
    change(USER+5, Assignment("program_manager", "spb"))
    _, event = dispatch_callback("admin_program", USER+5)
    assert "Программа форума" in event.message.text
    _, denied = dispatch_callback("prog_city:tyumen", USER+5)
    assert denied.answers and denied.answers[0][1]
    _, denied = dispatch_callback("admin_settings", USER+5)
    assert denied.answers[0][0] == "Недостаточно прав"


from tests.test_miniapp_staff_roles_phase63 import BASE, client63, _hdr


def test_city_card_atomic(client63):
    c, h = client63, _hdr(USER)
    asyncio.run(db.set_setting("forum_time", "09:00"))
    data = c.get(BASE, headers=h).json()
    assert data["scope"] == "spb"
    card = c.get(BASE+"/event", headers=h).json()
    assert card["fields"]["forum_time"]["common"] == "09:00"
    def save(**changes):
        return c.post(BASE+"/event", headers=h, json=dict(version=data["version"],
                      revision=card["revision"], changes=changes))
    assert save(forum_time="13:00", forum_end_time="12:00").status_code == 409
    assert not asyncio.run(db.get_setting("forum_time__city__spb"))
    assert save(forum_timezone="Invalid/Zone").status_code == 409
    assert save(role_caps_owner="event").status_code == 409
    response = save(forum_date="12.03.2027", forum_time="13:00", event_time="Регистрация с 12:00")
    assert response.status_code == 200, response.text
    assert "13:00" in response.json()["text"]
    assert save(forum_time="14:00").status_code == 409
    assert asyncio.run(db.get_setting("forum_time")) == "09:00"
    assert not asyncio.run(db.get_setting("forum_time__city__tyumen"))
    assert "DTSTART:20270312T100000Z" in asyncio.run(calendar_for_city("spb"))[0].decode()


def test_common_date_does_not_activate_city(roster):
    from services.access.workspace import stage
    from services.infra.timeutil import msk_now
    mixed()
    asyncio.run(db.set_setting("forum_date", msk_now().strftime("%d.%m.%Y")))
    assert asyncio.run(calendar_for_city("spb")) is None
    assert "Подготовка" in asyncio.run(stage("spb"))
