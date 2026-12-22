"""Вход на конференцию через сканер, стойку и журнал отметок."""
import asyncio
import sqlite3

import pytest

from config import config
from database import db
from domain.cities import per_city_key
from handlers import user_actions
from services import checkin_broadcast
from services.forum import checkin, conference_entry, onsite_reg, reserve
from tests.test_checkin_qr_260923 import _FakeMessage
from tests.test_miniapp_checkin_260924 import BASE, _grant_checkin_to_bound_manager, _insert_user, _qr
from tests.test_miniapp_onsite_reg_260927 import _grant_checkin_to_game_manager, _ready
from tests.test_miniapp_routes import BOUND_MANAGER_ID, GAME_MANAGER_ID, _hdr

UID = 715601
NAME = "Тестова Инга"
SEASON = "YL'26"
CATALOG = "Билет|2500|full;Льготный|0|full;Вечер|600|без ночёвки"
run = asyncio.run


def execute(sql, params=()):
    with sqlite3.connect(config.DB_PATH) as conn:
        return conn.execute(sql, params).fetchall()


def configure(key, value):
    run(db.set_setting(key, value))


def user():
    return run(db.get_user(UID))


def post(client, route, body, staff=GAME_MANAGER_ID):
    return client.post(f"{BASE}/{route}", json=body, headers=_hdr(staff))


@pytest.fixture
def client(tmp_path):
    api = _ready(tmp_path, enable=("spb", "msk"))
    configure("event_type", "conference")
    configure("payment_enabled", "off")
    configure(per_city_key("payment_enabled", "spb"), "on")
    configure(per_city_key("payment_options", "spb"), CATALOG)
    run(_insert_user(UID, full_name=NAME, city="spb"))
    execute("UPDATE users SET payment_option='Билет' WHERE telegram_id=?", (UID,))
    return api


@pytest.mark.parametrize("status,reason", [
    ("not_paid", "payment_required"), (None, "payment_required"), ("overdue", "payment_required"),
    ("receipt_sent", "receipt_pending"),
])
def test_scanner_search_old_qr_manual_retry_and_desk(client, status, reason):
    qr = _qr(UID)
    execute("UPDATE users SET payment_status=? WHERE telegram_id=?", (status, UID))
    before = user()
    denied = post(client, "manual", {"telegram_id": UID})
    assert denied.status_code == 403 and NAME not in denied.text and "оплат" not in denied.text
    _grant_checkin_to_game_manager()
    expected = conference_entry.REASONS[reason]
    search = client.get(f"{BASE}/search", params={"q": NAME}, headers=_hdr(GAME_MANAGER_ID))
    [row] = search.json()["items"]
    assert row["eligible"] is False and row["reason_text"] == expected
    for route, data in [("scan", {"payload": qr}), ("manual", {"telegram_id": UID, "force_day": True}),
                        ("onsite/approve", {"telegram_id": UID, "override_reject": True})]:
        body = post(client, route, data).json()
        assert body["status"] == "denied" and body["reason_text"] == expected
        assert not body.get("onsite_approve") and not body.get("onsite_override")
    assert execute("SELECT point FROM checkins") == []
    assert execute("SELECT decision FROM application_decisions") == []
    assert user() == before
    assert run(checkin.checkin_denial(user())) is None  # анкета для викторины и записи на сессии
    configure("checkin_qr_enabled", "on")
    message = _FakeMessage(UID)
    run(user_actions.show_my_checkin_qr(message))
    assert message.answers == [expected] and not message.photos
    assert not run(checkin_broadcast.eligible_recipients("spb"))
    execute("UPDATE users SET payment_status='paid' WHERE telegram_id=?", (UID,))
    assert run(db.count_checkins_by_point("entry")) == 0
    assert run(checkin_broadcast.eligible_recipients("spb"))[0]["telegram_id"] == UID
    configure("checkin_qr_enabled", "off")
    assert not run(checkin_broadcast.eligible_recipients("spb"))
    assert post(client, "manual", {"telegram_id": UID}).json()["status"] == "new"
    assert post(client, "scan", {"payload": qr}).json()["status"] == "duplicate"
    assert run(db.count_checkins_by_point("entry")) == 1


@pytest.mark.parametrize("catalog,track,choice,status,reason", [
    (CATALOG, "full", "Льготный", "not_paid", None),
    (CATALOG, "party_overnight", None, "not_paid", None),
    (CATALOG, "party_noovernight", None, "not_paid", "payment_required"),
    (CATALOG, "full", None, "not_paid", "entry_review"),
    (CATALOG, "full", "Старый тариф", "not_paid", "entry_review"),
    ("Один|0;Один|100", "full", "Один", "not_paid", "entry_review"),
    ("Один|опечатка", "full", "Один", "not_paid", "entry_review"),
    ("Один|-20", "full", "Один", "not_paid", "entry_review"),
    ("Один|500|typo", "full", None, "not_paid", "entry_review"),
    ("Один|500|full", "unsupported_track", None, "not_paid", "entry_review"),
])
def test_track_choice_and_ambiguity(client, catalog, track, choice, status, reason):
    configure(per_city_key("payment_options", "spb"), catalog)
    execute("UPDATE users SET participant_type=?, payment_option=?, payment_status=? WHERE telegram_id=?",
            (track, choice, status, UID))
    assert run(checkin.physical_entry_denial(user())) == reason
    direct, _ = run(db.record_checkin(UID, "entry", source="manual"))
    assert direct == (reason or "new")


def test_conference_reserve_cannot_be_flipped(client):
    _grant_checkin_to_game_manager()
    execute("UPDATE users SET status='rejected', payment_status='paid' WHERE telegram_id=?", (UID,))
    run(db.upsert_auto_reject_log(UID, "[1]", '["курс"]', "2026-01-01 10:00:00"))
    day = reserve.today_msk()
    run(db.invite_reserve([UID], day, city="msk", invited_by=1))
    assert run(checkin.physical_entry_denial(user())) == "reserve_not_invited"
    execute("UPDATE reserve_invites SET city='spb' WHERE telegram_id=?", (UID,))
    before = user()
    for _ in range(2):
        for route in ("manual", "onsite/approve"):
            result = post(client, route, {"telegram_id": UID, "override_reject": True}).json()
            assert result["status"] == "denied" and result["reason_text"] == conference_entry.REASONS["reserve_review"]
    assert user() == before
    assert not run(db.approve_onsite(UID, by_staff_id=1, season=SEASON, override_reject=True))
    assert not execute("SELECT point FROM checkins")
    assert not execute("SELECT decision FROM application_decisions")
    configure("event_type", "forum")
    assert post(client, "manual", {"telegram_id": UID}).json()["status"] == "new"


def test_revalidation_of_city_tariff_and_stale_paid_session(client):
    paid = "UPDATE users SET payment_status='paid' WHERE telegram_id=?"
    execute(paid, (UID,))
    allowed = user()
    assert run(checkin.physical_entry_denial(allowed)) is None
    sid = run(db.create_program_session("spb", "2027-04-17", "10:00", "11:00", "Сессия"))
    execute("UPDATE users SET payment_status='receipt_sent' WHERE telegram_id=?", (UID,))
    stamp = "2027-04-17 10:05:00"
    for point in (f"session:{sid}", "entry"):
        result = run(checkin.record_arrival(allowed, point, source="csv", scanned_at=stamp))
        assert result["status"] == "denied"
    assert not execute("SELECT point FROM checkins")
    execute(paid, (UID,))
    result = run(checkin.record_arrival(user(), f"session:{sid}", source="csv", scanned_at=stamp))
    assert result["status"] == "new"
    assert set(execute("SELECT point FROM checkins")) == {("entry",), (f"session:{sid}",)}
    execute("UPDATE users SET event_city='msk' WHERE telegram_id=?", (UID,))
    assert run(checkin.record_arrival(allowed, "entry", source="manual"))["status"] == "denied"


def test_door_destination_and_changed_configuration(client, monkeypatch):
    _grant_checkin_to_game_manager()
    execute("UPDATE users SET status='pending', onsite_kind='walkin', payment_option=NULL, event_city='msk' "
            "WHERE telegram_id=?", (UID,))
    before = user()
    result = post(client, "onsite/approve", {"telegram_id": UID, "city": "spb"}).json()
    assert result["status"] == "denied" and user() == before
    configure(per_city_key("payment_enabled", "spb"), "off")
    original = onsite_reg.approve_onsite
    async def change_configuration(*args, **kwargs):
        await db.set_setting(per_city_key("payment_enabled", "spb"), "on")
        return await original(*args, **kwargs)
    monkeypatch.setattr(onsite_reg, "approve_onsite", change_configuration)
    result = post(client, "onsite/approve", {"telegram_id": UID, "city": "spb"}).json()
    assert result["status"] == "denied" and user() == before
    assert not execute("SELECT point FROM checkins")
    assert not execute("SELECT decision FROM application_decisions")


def test_concurrent_manual_entry_and_preservation_after_terms_change(client):
    execute("UPDATE users SET payment_status='paid' WHERE telegram_id=?", (UID,))

    async def concurrent():
        return await asyncio.gather(*(db.record_checkin(UID, "entry", source="manual") for _ in range(2)))

    marks = run(concurrent())
    assert {status for status, _ in marks} == {"duplicate", "new"}
    previous = execute("SELECT * FROM checkins")
    configure(per_city_key("payment_enabled", "spb"), "опечатка")
    assert run(checkin.physical_entry_denial(user())) == "entry_review"
    execute("UPDATE users SET payment_status='receipt_sent' WHERE telegram_id=?", (UID,))

    async def stale_settings():
        configure_key = per_city_key("payment_enabled", "spb")
        await db.set_setting(configure_key, "off")
        async with db.settings_snapshot():
            execute("UPDATE bot_settings SET value='on' WHERE key=?", (configure_key,))
            assert await db.get_setting(configure_key) == "off"
            return await db.record_checkin(UID, "entry", source="manual", scanned_at="2027-04-19 10:00:00")

    assert run(stale_settings())[0] == "receipt_pending"
    assert execute("SELECT * FROM checkins") == previous


def test_verified_delegation_and_conflicting_tariff(client):
    execute("UPDATE users SET delegation_answer_id='заявка-вуз', payment_option=NULL WHERE telegram_id=?", (UID,))
    assert run(checkin.physical_entry_denial(user())) == "entry_review"
    execute("INSERT INTO delegation_answers(form_id, answer_id, ta_status, linked_telegram_id) "
            "VALUES (9, 'заявка-вуз', 'ok', ?)", (UID + 1,))
    assert run(checkin.physical_entry_denial(user())) == "entry_review"
    execute("UPDATE delegation_answers SET linked_telegram_id=?", (UID,))
    assert run(checkin.physical_entry_denial(user())) is None
    execute("UPDATE users SET payment_option='Билет' WHERE telegram_id=?", (UID,))
    assert run(checkin.physical_entry_denial(user())) == "entry_review"
    execute("UPDATE users SET delegation_answer_id=NULL WHERE telegram_id=?", (UID,))
    _grant_checkin_to_game_manager()
    spoofed = post(client, "manual", {"telegram_id": UID, "delegation_answer_id": "заявка-вуз", "payment_status": "paid"})
    assert spoofed.json()["status"] == "denied"


def test_pending_walkin_list_reloads_terms(client):
    _grant_checkin_to_game_manager()
    execute("UPDATE users SET status='pending', onsite_kind='walkin', registration_date=? WHERE telegram_id=?",
            (reserve.today_msk() + " 10:00:00", UID))
    url = f"{BASE}/onsite/pending?city=spb"
    [item] = client.get(url, headers=_hdr(GAME_MANAGER_ID)).json()["items"]
    assert item["reason_text"] == conference_entry.REASONS["payment_required"]
    configure(per_city_key("payment_enabled", "spb"), "off")
    [item] = client.get(url, headers=_hdr(GAME_MANAGER_ID)).json()["items"]
    assert not item.get("reason_text")
    assert post(client, "onsite/approve", {"telegram_id": UID, "city": "spb"}).json()["status"] == "new"


@pytest.mark.parametrize(("event_type", "qr_expected"), [("conference", False), ("forum", True)])
def test_reserve_letter_and_attachment_survive_qr_decision(client, event_type, qr_expected):
    from services.forum import reserve_invite
    from tests.test_admin_reserve_46 import _Bot

    configure("event_type", event_type)
    configure("checkin_qr_enabled", "on")
    execute("UPDATE users SET status='rejected' WHERE telegram_id=?", (UID,))
    run(db.upsert_auto_reject_log(UID, "[1]", '["курс"]', "2026-01-01 10:00:00"))
    bot = _Bot()
    result = run(reserve_invite.deliver(bot, 1, [UID], city_code="spb", rule_id=None,
                                        attachment={"kind": "document", "file_id": "test-invite"}))
    assert result["new"] == 1 and not result["qr_miss"]
    kinds = [item[0] for item in bot.sent]
    assert kinds == (["msg", "document", "photo"] if qr_expected else ["msg", "document"])
    assert user()["status"] == "rejected"


@pytest.mark.parametrize(("event_type", "qr_mode", "payment_status", "sent"), [
    ("conference", "on", "receipt_sent", False), ("conference", "off", "paid", False),
    ("conference", "on", "paid", True), ("forum", "on", "not_paid", True),
])
def test_admin_reissue_rotates_token_and_checks_delivery(client, monkeypatch, event_type, qr_mode,
                                                          payment_status, sent):
    from handlers.forum import admin_checkin
    from tests.test_checkin_reissue_260924 import ADMIN_ID, _FakeCallback

    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID])
    configure("event_type", event_type)
    configure("checkin_qr_enabled", qr_mode)
    execute("UPDATE users SET payment_status=? WHERE telegram_id=?", (payment_status, UID))
    old = run(db.get_or_create_checkin_token(UID))
    callback = _FakeCallback(f"checkin_reissue_yes:{UID}", ADMIN_ID)
    run(admin_checkin.checkin_reissue_go(callback))
    assert bool(callback.bot.sent_photos) is sent
    assert user()["checkin_token"] != old
    assert "перевыпущен" in callback.message.edits[-1]


def test_saved_card_rechecks_before_telegram_send(client):
    configure("checkin_qr_enabled", "on")
    execute("UPDATE users SET payment_status='paid' WHERE telegram_id=?", (UID,))
    stale = user()
    execute("UPDATE users SET payment_status='receipt_sent' WHERE telegram_id=?", (UID,))
    message = _FakeMessage(UID)
    run(checkin.deliver_checkin_card(message, stale, "old-file-id", None, "Мой QR"))
    assert not message.photos and message.answers == [conference_entry.REASONS["receipt_pending"]]


def test_disabled_during_qr_preparation(client, monkeypatch):
    configure("checkin_qr_enabled", "on")
    execute("UPDATE users SET payment_status='paid' WHERE telegram_id=?", (UID,))

    async def disable_during_render(*args, **kwargs):
        await db.set_setting("checkin_qr_enabled", "off")
        return "Тест", None

    async def photo(*args):
        return "фото", None

    async def forbidden(*args, **kwargs):
        pytest.fail("После выключения модуля фотография не должна уйти")

    monkeypatch.setattr(checkin_broadcast, "_photo_for", photo)
    monkeypatch.setattr(checkin_broadcast, "_render_for", disable_during_render)
    monkeypatch.setattr(checkin_broadcast, "_send_one", forbidden)
    assert run(checkin_broadcast.send_broadcast("spb"))["sent"] == 0


def test_reopen_after_database_failure(client, monkeypatch):
    _grant_checkin_to_game_manager()
    configure(per_city_key("payment_enabled", "spb"), "off")
    original = db._insert_checkin

    async def interrupted(*args, **kwargs):
        await original(*args, **kwargs)
        raise sqlite3.OperationalError("synthetic write interrupted")

    monkeypatch.setattr(db, "_insert_checkin", interrupted)
    with pytest.raises(sqlite3.OperationalError):
        run(checkin.record_arrival(user(), "entry", source="manual"))
    assert not execute("SELECT point FROM checkins")
    monkeypatch.setattr(db, "_insert_checkin", original)
    for expected in ("new", "duplicate"):
        assert post(client, "manual", {"telegram_id": UID}).json()["status"] == expected


def test_other_events_current_season_and_city(client):
    _grant_checkin_to_bound_manager()
    for event_type in ("forum", "custom", "skillup"):
        configure("event_type", event_type)
        assert run(checkin.physical_entry_denial(user())) is None
    configure("event_type", "conference")
    execute("UPDATE users SET season='прошлый', payment_status='paid' WHERE telegram_id=?", (UID,))
    assert run(checkin.physical_entry_denial(user())) == "past_season"
    before = user()
    assert post(client, "onsite/approve", {"telegram_id": UID}, BOUND_MANAGER_ID).json()["status"] == "denied"
    assert user() == before
    execute("UPDATE users SET season=?, event_city='msk', payment_status='not_paid' WHERE telegram_id=?",
            (SEASON, UID))
    assert run(checkin.physical_entry_denial(user())) is None
    configure(per_city_key("payment_enabled", "msk"), "on")
    configure(per_city_key("payment_options", "msk"), "Билет|5000")
    result = post(client, "manual", {"telegram_id": UID}, BOUND_MANAGER_ID).json()
    assert result["status"] == "wrong_city" and "оплат" not in str(result) and NAME not in str(result)
