"""Решение по сохранённому чеку и физический вход на локальную конференцию."""
import pytest

from database import db
from domain.cities import per_city_key
from handlers import user_actions
from services import checkin_broadcast
from services.forum import checkin, conference_entry, reserve
from tests.test_checkin_qr_260923 import _FakeMessage
from tests.test_conference_paid_entry_yl import UID, client, configure, execute, post, run, user
from tests.test_miniapp_checkin_260924 import BASE, _insert_user, _qr
from tests.test_miniapp_onsite_reg_260927 import _grant_checkin_to_game_manager
from tests.test_miniapp_routes import GAME_MANAGER_ID, _hdr


FILE = "receipt-before-terms-changed"
PENDING = conference_entry.REASONS["receipt_pending"]


@pytest.mark.parametrize("change", ["local-off", "global-zero"])
def test_manual_entry_waits_for_receipt_decision(client, change):
    _grant_checkin_to_game_manager()
    qr = _qr(UID)
    if change == "local-off":
        configure("payment_enabled", "on")
        configure(per_city_key("payment_enabled", "spb"), "off")
    else:
        configure("event_city_enabled", "off")
        configure("onsite_reg_enabled", "on")
        configure("payment_enabled", "on")
        configure("payment_options", "Билет|0|full")

    before_submission = user()
    assert run(checkin.physical_entry_denial(before_submission)) is None
    assert run(db.submit_payment_receipt(UID, FILE, 23))
    pending = user()
    assert pending["payment_status"] == "receipt_sent" and pending["paid_at"] is None
    assert run(db.get_receipt_pending_count()) == 1

    manual = post(client, "manual", {"telegram_id": UID}).json()
    assert manual["status"] == "denied"
    assert manual["reason_text"] == PENDING
    for route, data in [("scan", {"payload": qr}), ("onsite/approve", {"telegram_id": UID})]:
        result = post(client, route, data).json()
        assert result["status"] == "denied" and result["reason_text"] == PENDING
    result = run(checkin.record_arrival(before_submission, "entry", source="manual"))
    assert result["status"] == "denied" and result["reason_text"] == PENDING
    assert run(db.count_checkins_by_point("entry")) == 0
    assert user() == pending and run(db.get_receipt_pending_count()) == 1

    configure("checkin_qr_enabled", "on")
    message = _FakeMessage(UID)
    run(user_actions.show_my_checkin_qr(message))
    assert message.answers == [PENDING] and not message.photos
    assert not run(checkin_broadcast.eligible_recipients("spb"))

    assert run(db.update_payment_status(UID, "paid", require_receipt_file_id=FILE)) == 1
    confirmed = user()
    assert confirmed["paid_at"] and run(db.get_receipt_pending_count()) == 0
    assert post(client, "scan", {"payload": qr}).json()["status"] == "new"
    assert post(client, "manual", {"telegram_id": UID}).json()["status"] == "duplicate"
    assert user()["paid_at"] == confirmed["paid_at"] and run(db.count_checkins_by_point("entry")) == 1


@pytest.mark.parametrize("event", ["conference", "forum"])
def test_admission_without_manual_receipt_decision(client, event):
    _grant_checkin_to_game_manager()
    configure("event_type", event)
    uid = UID
    if event == "conference":
        uid = UID + 1
        configure("event_season", "NatCo27")
        configure("checkin_qr_enabled", "off")
        configure(per_city_key("payment_options", "spb"), "Свободный вход|0")
        run(_insert_user(uid, city="spb", season="NatCo27"))
        message = _FakeMessage(uid)
        run(user_actions.show_my_checkin_qr(message))
        assert message.answers and not message.photos
        assert not run(checkin_broadcast.eligible_recipients("spb"))
    else:
        assert run(db.submit_payment_receipt(UID, FILE, 24))
    before = run(db.get_user(uid))
    assert post(client, "manual", {"telegram_id": uid}).json()["status"] == "new"
    assert run(db.count_checkins_by_point("entry")) == 1
    after = run(db.get_user(uid))
    for field in ("payment_status", "payment_option", "receipt_file_id", "payment_due", "paid_at"):
        assert after[field] == before[field]
    assert after["paid_at"] is None


def test_prior_denials_and_walkin_queue_with_pending_receipt(client):
    _grant_checkin_to_game_manager()
    configure(per_city_key("payment_enabled", "spb"), "off")
    assert run(db.submit_payment_receipt(UID, FILE, 25))
    approved = user()
    configure("checkin_qr_enabled", "off")
    assert run(conference_entry.preview(approved, issue_qr=True)) == "qr_disabled"
    execute("UPDATE users SET status='pending', onsite_kind='walkin', registration_date=? WHERE telegram_id=?",
            (reserve.today_msk() + " 10:00:00", UID))
    assert run(conference_entry.preview(approved)) == "entry_changed"
    assert run(checkin.physical_entry_denial(user())) == "not_approved"
    [item] = client.get(f"{BASE}/onsite/pending?city=spb", headers=_hdr(GAME_MANAGER_ID)).json()["items"]
    assert item["reason_text"] == PENDING
    assert post(client, "onsite/approve", {"telegram_id": UID}).json()["status"] == "denied"
    assert user()["status"] == "pending" and not execute("SELECT decision FROM application_decisions")
    execute("UPDATE users SET status='rejected' WHERE telegram_id=?", (UID,))
    run(db.upsert_auto_reject_log(UID, "[1]", '["курс"]', "2026-01-01 10:00:00"))
    assert run(conference_entry.preview(user())) == "reserve_not_invited"
    run(db.invite_reserve([UID], reserve.today_msk(), city="spb", invited_by=1))
    assert run(conference_entry.preview(user())) == "reserve_review"
    execute("UPDATE users SET season='прошлый' WHERE telegram_id=?", (UID,))
    assert run(conference_entry.preview(user())) == "past_season"


def test_confirmed_delegation_with_pending_receipt(client):
    configure(per_city_key("payment_options", "spb"), "Билет|0")
    assert run(db.submit_payment_receipt(UID, FILE, 26))
    execute("UPDATE users SET delegation_answer_id='university', payment_option=NULL WHERE telegram_id=?", (UID,))
    execute("INSERT INTO delegation_answers(form_id, answer_id, ta_status, linked_telegram_id) "
            "VALUES (9, 'university', 'ok', ?)", (UID,))
    assert run(db.record_checkin(UID, "entry", source="manual"))[0] == "receipt_pending"
    assert run(db.count_checkins_by_point("entry")) == 0
