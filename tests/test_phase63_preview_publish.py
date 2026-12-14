import asyncio

import pytest

from database import db
from domain.access.assignments import Assignment, load_access
from services.registration.manager_preview import draft, finish
from tests.test_staff_assignments_phase63 import USER, change, roster

run = asyncio.run


def test_draft_confirmation(roster):
    run(db.set_setting("event_city_enabled", "on"))
    run(db.migrate_staff_assignments())
    change(USER, Assignment("content_manager", "spb"))
    change(USER+1, Assignment("city_lead", "spb"))
    author = run(load_access(USER)).version
    editor = run(load_access(USER+1)).version
    key = "start_text__city__spb"
    def prepare():
        return run(draft(USER, "spb", "start_text", "Привет!", author))
    item = prepare()
    assert run(db.get_setting(key)) is None
    with pytest.raises(PermissionError):
        run(finish(USER, "spb", item, author, True))
    with pytest.raises(PermissionError):
        run(finish(USER+1, "tyumen", item, editor, True))
    run(finish(USER, "spb", item, author, False))
    assert run(db.get_setting(key)) is None
    item = prepare()
    run(db.set_setting("start_text", "Обновление"))
    with pytest.raises(PermissionError):
        run(finish(USER+1, "spb", item, editor, True))
    item = prepare()
    run(finish(USER+1, "spb", item, editor, True))
    assert run(db.get_setting(key)) == "Привет!"
    with pytest.raises(PermissionError):
        run(finish(USER+1, "spb", item, editor, True))
    item = prepare()
    change(USER+1, Assignment("city_lead", "spb"), remove=True)
    with pytest.raises(PermissionError):
        run(finish(USER+1, "spb", item, editor, True))
