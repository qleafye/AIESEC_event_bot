import asyncio
import sqlite3

import pytest

from database import db, survey_db
from domain.settings.schema import get_setting_typed
from handlers.access.admin_caps import required_capability
from handlers.comms import admin_msp, admin_polls
from services.comms import msp_forms
from tests.test_polls_260822 import ADMIN_ID, STRANGER_ID, FakeBot, _cb, _ready, _state
from tests.test_roles_phase8 import _flat_callback_data


run = asyncio.run


def event(season="Конференция 27", kind="conference"):
    run(db.set_setting("event_type", kind))
    run(db.set_setting("event_season", season))


def draft(*, city=None, questions=True):
    pid = run(survey_db.create_survey_draft("Регистрация на выборы", ADMIN_ID, city))
    if questions:
        run(survey_db.add_survey_question(pid, "text", "Как вас зовут?"))
    return pid


def card(pid, uid=ADMIN_ID):
    return _flat_callback_data(run(admin_polls.render_poll_card(pid, uid))[1])


def test_choose_confirm_cancel_restart_and_close(tmp_path):
    _ready(tmp_path)
    event()
    pid = draft()
    state, bot = _state(ADMIN_ID), FakeBot()
    ask = f"psv_draft:{pid}:msp"
    assert ask in card(pid)

    def tap(data, current=state):
        return _cb(data, current, bot)[1]

    copied = tap(f"psv_copy:{pid}")
    assert any(data.endswith(":msp") for data in _flat_callback_data(copied.message.markup))
    preview = tap(ask)
    confirm, cancel = _flat_callback_data(preview.message.markup)
    assert "Конференция 27" in preview.message.text and "Рассылки не будет" in preview.message.text
    assert required_capability(callback_data=confirm) == "broadcast"
    assert run(msp_forms.active_msp()) is None
    assert "устарело" in tap(confirm, _state(ADMIN_ID)).answers[-1][0]
    tap(cancel)
    assert "устарело" in tap(confirm).answers[-1][0]
    confirm = _flat_callback_data(tap(ask).message.markup)[0]
    assert "открыта" in tap(confirm).message.text
    assert "устарело" in tap(confirm).answers[-1][0]
    assert (run(db.get_poll(pid)))["status"] == "open"
    assert run(msp_forms.active_msp()) == pid and run(msp_forms.is_msp(pid))
    assert f"poll_del:{pid}" not in card(pid)
    assert f"poll_close:{pid}" not in card(pid, STRANGER_ID)
    assert "сохраняются" in tap(f"poll_del_go:{pid}").answers[-1][0]
    assert "Закрыть" in tap(f"poll_close:{pid}").message.text
    assert run(msp_forms.active_msp()) == pid
    tap(f"poll_close:{pid}:yes")
    assert run(msp_forms.active_msp()) is None and run(msp_forms.is_msp(pid))
    assert "уже подключена" in tap(f"psv_draft:{draft()}:msp").answers[-1][0]
    assert run(db.count_poll_deliveries(pid)) == (0, 0)
    assert bot.sent_polls == bot.sent_messages == bot.stopped == []


def test_scope_and_rights_at_confirm(tmp_path, monkeypatch):
    _ready(tmp_path)
    event()
    pid = draft()
    city = draft(city="spb")
    ask = f"psv_draft:{pid}:msp"
    state, bot = _state(ADMIN_ID), FakeBot()

    def tap(data, uid=ADMIN_ID):
        return _cb(data, state, bot, user_id=uid)[1]

    assert f"psv_draft:{city}:msp" not in card(city)
    assert "общая" in tap(f"psv_draft:{city}:msp").answers[-1][0]
    run(db.add_staff(STRANGER_ID, "broadcast_manager", ADMIN_ID))
    assert ask not in card(pid, STRANGER_ID)
    assert "владелец" in tap(ask, STRANGER_ID).answers[-1][0]
    assert "Добавить вопрос" in tap(f"psv_draft:{draft(questions=False)}:msp").answers[-1][0]
    confirm = _flat_callback_data(tap(ask).message.markup)[0]
    run(db.set_setting("event_city_enabled", "on"))
    assert ask not in card(pid) and "Все города" in tap(confirm).answers[-1][0]
    run(db.set_setting(f"admin_city__{ADMIN_ID}", "*"))
    assert ask in card(pid)
    confirm = _flat_callback_data(tap(ask).message.markup)[0]

    async def no_capability(*args):
        return False

    monkeypatch.setattr(admin_msp, "has_capability", no_capability)
    assert ask not in card(pid) and "правом" in tap(confirm).answers[-1][0]
    assert run(msp_forms.active_msp()) is None


def test_mode_and_season_isolation(tmp_path):
    _ready(tmp_path)
    pid = draft()
    ask = f"psv_draft:{pid}:msp"
    assert ask not in card(pid)
    event("")
    assert ask not in card(pid)
    event("  \tКонференция 27\u00a0")
    season = run(get_setting_typed("event_season")).strip()
    assert run(msp_forms.conference_season()) == season
    state, bot = _state(ADMIN_ID), FakeBot()
    preview = _cb(ask, state, bot)[1]
    confirm = _flat_callback_data(preview.message.markup)[0]
    event("Конференция 28")
    assert "сезон" in _cb(confirm, state, bot)[1].answers[-1][0]
    assert not run(msp_forms.is_msp(pid))
    event(season)
    assert run(msp_forms.open_draft(pid, season, ADMIN_ID)) is None
    for changed, kind in ((season, "forum"), ("", "conference"), ("\t ", "conference"),
                          ("Конференция 28", "conference")):
        event(changed, kind)
        assert run(msp_forms.active_msp()) is None and run(msp_forms.is_msp(pid))
    next_pid = draft()
    assert run(msp_forms.open_draft(next_pid, "Конференция 28", ADMIN_ID)) is None
    assert run(msp_forms.active_msp()) == next_pid
    _cb(f"poll_close:{pid}:yes", state, bot)
    assert run(msp_forms.active_msp()) == next_pid


def test_existing_progress_and_answers_are_preserved(tmp_path):
    _ready(tmp_path)
    event()
    pid, other = draft(), draft()
    qid = run(survey_db.list_survey_questions(pid))[0]["id"]
    run(survey_db.start_survey_progress(pid, 7, qid))
    assert "использовали" in run(msp_forms.open_draft(pid, "Конференция 27", ADMIN_ID))
    qid = run(survey_db.list_survey_questions(other))[0]["id"]
    run(survey_db.upsert_survey_answer(other, 7, qid, "", "Имя"))
    assert "использовали" in run(msp_forms.open_draft(other, "Конференция 27", ADMIN_ID))
    assert run(survey_db.list_survey_answers(other))[0]["value"] == "Имя"
    assert run(db.get_user(7)) is None


def test_atomic_claim_and_delete_rollback(tmp_path):
    _ready(tmp_path)
    event()
    pids = draft(), draft()

    async def race():
        return await asyncio.gather(*(msp_forms.open_draft(pid, "Конференция 27", ADMIN_ID) for pid in pids))

    assert run(race()).count(None) == 1
    winner = run(msp_forms.active_msp())
    loser = next(pid for pid in pids if pid != winner)
    assert run(db.get_poll(loser))["status"] == "draft"
    qid = run(survey_db.list_survey_questions(winner))[0]["id"]
    run(survey_db.start_survey_progress(winner, 3, qid))
    run(survey_db.upsert_survey_answer(winner, 3, qid, "", "Имя"))
    run(db.set_poll_status(winner, "closed"))
    with pytest.raises(sqlite3.IntegrityError, match="msp_keep_form"):
        run(db.delete_poll(winner))
    assert run(survey_db.get_survey_progress(winner, 3))
    assert run(survey_db.list_survey_answers(winner))[0]["value"] == "Имя"
    assert run(survey_db.get_survey_question(qid))
    run(db.purge_user(3))
    assert run(survey_db.get_survey_progress(winner, 3)) is None
    assert not run(survey_db.list_survey_answers(winner))
    assert run(msp_forms.is_msp(winner)) and run(survey_db.get_survey_question(qid))
    run(db.delete_poll(loser))
    assert run(db.get_poll(loser)) is None


def test_upgrade_repeated_over_old_database(tmp_path, monkeypatch):
    from config import config
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "old.db"))
    with sqlite3.connect(config.DB_PATH) as conn:
        conn.execute(
            "CREATE TABLE polls(id INTEGER PRIMARY KEY AUTOINCREMENT, question TEXT NOT NULL, "
            "options_json TEXT NOT NULL, is_anonymous INTEGER DEFAULT 0, allows_multiple INTEGER DEFAULT 0, "
            "created_by INTEGER, created_at TEXT, city TEXT, audience_json TEXT, status TEXT, "
            "scheduled_at TEXT, sending_since TEXT, closed_at TEXT)"
        )
        conn.execute("INSERT INTO polls(id, question, options_json, status) VALUES(3, 'Обычный опрос', '[]', 'open')")
    run(db.init_db())
    run(db.init_db())
    with sqlite3.connect(config.DB_PATH) as conn:
        assert conn.execute("SELECT id, kind, status FROM polls").fetchall() == [(3, "poll", "open")]
        assert conn.execute("SELECT * FROM msp_forms").fetchall() == []
