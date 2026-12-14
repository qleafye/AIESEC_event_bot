"""Загрузка менеджером и выдача одного ключа с разными PDF в двух городах."""
import asyncio

from database import db
from domain import cities
from domain.regform import engine
from domain.regform.consent_pdf import consent_pdf_id, storage_key
from handlers import registration
from handlers.reg.reg_flow import process_consent_accept
from handlers.reg.reg_consent import _send_renew_card, consent_renew_accept
from handlers.settings import admin_settings as admin
from handlers.states import EditSetting, Registration
from tests.test_admin_sections_ia20 import FakeAnswerMessage, FakeCallback, FakeDocument
from tests.test_common_settings_bound_manager_261010 import _bound_manager, _state
from tests.test_consent_title_i18n_260917 import _FakeMessage
from tests.test_roles_phase8 import ADMIN_ID, MANAGER_ID
from tests.test_uat9_261211_cub import _Cb, _approved

run = asyncio.run
KEY = "personal_data"
COMMON = "BQACAgIAAxkBAAIconsEntPDF001"
LOCAL = "BQACAgIAAxkBAAIconsEntPDF002"


def _menu(uid=MANAGER_ID):
    callback = FakeCallback("admin_consent_pdfs", user_id=uid)
    run(admin.admin_consent_pdfs(callback))
    return callback.message


def _open(uid=MANAGER_ID):
    button = _menu(uid).markup.inline_keyboard[0][0]
    cb = FakeCallback(button.callback_data, user_id=uid)
    state = _state(uid)
    run(admin.consent_pdf_set(cb, state))
    assert run(state.get_state()) == EditSetting.waiting_for_file
    return state


def _upload(state, pdf=LOCAL, uid=MANAGER_ID, mime="application/pdf"):
    msg = FakeAnswerMessage(user_id=uid, document=FakeDocument(pdf, mime))
    run(admin.settings_receive_file_doc(msg, state))
    return msg.sent[0][0]


def test_manager_upload_toggle_and_registration(tmp_path):
    city = _bound_manager(tmp_path)
    other = cities.city_codes()[0]
    run(db.set_setting(storage_key(KEY), COMMON))
    menu = _menu()
    assert run(cities.city_label(city)) in menu.text
    assert menu.markup.inline_keyboard[0][0].text.startswith("🌍")
    state = _open()
    assert "только PDF" in _upload(state, mime="text/plain")
    assert run(consent_pdf_id(KEY, city)) == COMMON
    assert "сохранён" in _upload(state)
    assert run(state.get_state()) is None
    assert _menu().markup.inline_keyboard[0][0].text.startswith("✅")
    assert run(consent_pdf_id(KEY, city)) == LOCAL
    assert run(consent_pdf_id(KEY, other)) == run(consent_pdf_id(KEY)) == COMMON
    assert run(engine.get_consent_steps(city)) == []
    run(admin.toggle_consent_enabled(FakeCallback("toggle_consent_enabled", user_id=MANAGER_ID)))
    assert run(engine.get_consent_steps(city)) == ["consent:personal_data"]
    assert run(engine.get_consent_steps(other)) == []
    assert "включён" in _menu().text
    for code, expected in [(city, LOCAL), (other, COMMON)]:
        msg = _FakeMessage()
        state = _state(msg.chat.id)
        run(state.update_data(event_city=code))
        run(registration._ask_step("consent:personal_data", msg, state, 1, 1))
        assert run(state.get_state()) == Registration.consent_pending
        run(_send_renew_card(msg, "ПД", KEY, code))
        assert [doc[0] for doc in msg.documents] == [expected, expected]
        accept, renew = [doc[2]["reply_markup"].inline_keyboard[0][0].callback_data for doc in msg.documents]
        assert accept.startswith("consent_accept:") and renew.startswith("consent_renew:")
        assert (accept == "consent_accept:personal_data") == (code == other)
    run(db.set_setting("event_city_enabled", "off"))
    assert run(consent_pdf_id(KEY, city)) == COMMON


def test_telegram_requires_current_city_document_before_name(tmp_path):
    city = _bound_manager(tmp_path)
    _upload(_open())
    run(db.set_setting(cities.per_city_key("consent_enabled", city), "on"))
    uid = 920125
    state = _state(uid)
    cb = _Cb("consent_accept:personal_data", uid)
    docs = _FakeMessage(uid)
    cb.message.answer_document = docs.answer_document
    run(registration._start_registration_flow(cb.message, state, event_city=city))
    assert docs.documents[0][0] == LOCAL
    assert run(state.get_state()) == Registration.consent_pending
    run(process_consent_accept(cb, state, None))
    assert run(db.get_user_consents(uid)) == []
    cb.data = docs.documents[-1][2]["reply_markup"].inline_keyboard[0][0].callback_data
    _upload(_open(), LOCAL + "2")
    run(process_consent_accept(cb, state, None))
    assert run(db.get_user_consents(uid)) == []
    assert docs.documents[-1][0] == LOCAL + "2"
    cb.data = docs.documents[-1][2]["reply_markup"].inline_keyboard[0][0].callback_data
    run(process_consent_accept(cb, state, None))
    assert run(db.get_user_consent_versions(uid)) == [(KEY, f"1 [{city}]")]
    assert run(state.get_state()) == Registration.full_name


def test_renewal_uses_city_and_ignores_old_button(tmp_path):
    city = _bound_manager(tmp_path)
    uid = 920126
    run(_approved(uid, event_city=city))
    for key in ("consent_enabled", "consent_recollect_enabled"):
        run(db.set_setting(cities.per_city_key(key, city), "on"))
    _upload(_open())
    msg = _FakeMessage(uid)
    run(_send_renew_card(msg, "ПД", KEY, city))
    cb = _Cb("consent_renew:personal_data", uid)
    run(consent_renew_accept(cb))
    assert run(db.get_user_consents(uid)) == []
    cb.data = msg.documents[-1][2]["reply_markup"].inline_keyboard[0][0].callback_data
    run(consent_renew_accept(cb))
    assert run(db.get_user_consent_versions(uid)) == [(KEY, f"1 [{city}]")]


def test_city_change_and_stale_list_cancel_upload(tmp_path):
    city = _bound_manager(tmp_path)
    other = cities.city_codes()[0]
    old_button = _menu().markup.inline_keyboard[0][0]
    state = _open()
    run(db.set_staff_city(MANAGER_ID, other))
    assert "заново" in _upload(state)
    assert run(state.get_state()) is None
    cb = FakeCallback(old_button.callback_data, user_id=MANAGER_ID)
    run(admin.consent_pdf_set(cb, state))
    assert run(state.get_state()) is None
    state = _open()
    run(db.set_setting(cities.per_city_key("consent_list", other), "Только город|local"))
    assert "заново" in _upload(state)
    for code in (None, city, other):
        assert run(db.get_setting(storage_key(KEY, code))) is None
    _upload(_open())
    assert run(consent_pdf_id("local", other)) == LOCAL
    assert run(consent_pdf_id("local", city)) is None


def test_common_replacement_does_not_change_own_pdf(tmp_path):
    city = _bound_manager(tmp_path)
    _upload(_open())
    run(cities.set_admin_city(ADMIN_ID, cities.ALL_CITIES))
    _upload(_open(ADMIN_ID), COMMON, ADMIN_ID)
    assert run(consent_pdf_id(KEY, city)) == LOCAL
    assert run(consent_pdf_id(KEY, cities.city_codes()[0])) == COMMON
    assert run(consent_pdf_id(KEY, cities.ALL_CITIES)) == COMMON
    assert run(consent_pdf_id(KEY + cities.PER_CITY_SEP + city)) is None
