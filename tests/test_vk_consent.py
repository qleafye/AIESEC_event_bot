"""Подтверждение в чате ВК. Каждый тест работает с отдельной базой."""
import asyncio
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config import config
from database import db
from handlers.vk.vk_bot import handle_vk_message
from handlers.vk.vk_registration import start_vk_registration
from services.vk.consent import pending_consent
from services.vk.vk_fsm import get_vk_fsm_data, get_vk_fsm_state
from tests._dbtpl import fast_init_db
from tests.test_vk_registration import _capture, _gate, _steps

PDF = "BQACAgIAAxkBAAIconsEntPDF001"
run = asyncio.run


@pytest.fixture
def sent(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "vk.db"))
    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "https://yl27.example/")
    fast_init_db()
    _gate(monkeypatch, code="spb")
    _steps(monkeypatch, [])
    run(db.set_setting("consent_enabled", "on"))
    run(db.set_setting("consent_pdf_personal_data", PDF))
    return _capture(monkeypatch)


def _buttons(sent):
    link, accept = json.loads(sent[-1][2])["buttons"]
    assert link[0]["action"]["type"] == "open_link"
    return link[0]["action"]["link"], json.loads(accept[0]["action"]["payload"])


def _records():
    with sqlite3.connect(config.DB_PATH) as conn:
        return conn.execute(
            "SELECT vk_id,event_city,consent_key,consent_version,raw_button,accepted_at "
            "FROM vk_consents ORDER BY rowid"
        ).fetchall()


def test_vk_explicit_click_only_and_one_user_per_city(sent):
    run(handle_vk_message(7, "Начать"))
    assert run(get_vk_fsm_state(7)) == "consent"
    assert run(db.get_vk_user(7)) is None
    url, expired = _buttons(sent)
    assert url.startswith("https://yl27.example/app/consents/personal_data.pdf?rev=")
    assert PDF not in str(sent) and "t.me/" not in str(sent)
    run(handle_vk_message(7, "Согласен(-на)"))
    run(handle_vk_message(7, "Согласен(-на)", expired))
    assert not _records()
    _, click = _buttons(sent)
    run(handle_vk_message(7, "Согласен(-на)", click))
    assert run(get_vk_fsm_state(7)) == "full_name"
    assert "ФИО" in sent[-1][1]
    run(handle_vk_message(7, "Согласен(-на)", click))
    assert run(get_vk_fsm_state(7)) == "full_name"
    record, = _records()
    assert record[:-1] == (7, "spb", "personal_data", "1", "Согласен(-на)")
    assert record[-1] and not run(db.get_user_consents(7))
    assert run(pending_consent(7, "spb")) is None
    assert run(pending_consent(7, "other")) and run(pending_consent(8, "spb"))


def test_vk_uses_city_settings_after_fork_before_party(sent, monkeypatch):
    from domain.cities import city_codes, per_city_key
    from handlers.vk import vk_registration as reg

    code = city_codes()[0]
    _gate(monkeypatch, "fork", None)
    monkeypatch.setattr(reg, "city_fork_options", AsyncMock(return_value=[{"code": code, "label": "Форум"}]))
    monkeypatch.setattr(reg, "validate_city_choice", AsyncMock(return_value=(code, None)))
    monkeypatch.setattr(reg, "pre_flow", AsyncMock(return_value=["consent:city_pd", "party_fork"]))
    monkeypatch.setattr(reg, "party_track_options", AsyncMock(return_value=[{"code": "full", "label": "Форум"}]))
    run(db.set_setting("event_city_enabled", "on"))
    run(db.set_setting("consent_enabled", "off"))
    run(db.set_setting(per_city_key("consent_enabled", code), "on"))
    run(db.set_setting(per_city_key("consent_list", code), "Согласие города|city_pd"))
    run(db.set_setting("consent_pdf_city_pd", PDF))
    run(start_vk_registration(7))
    assert run(get_vk_fsm_state(7)) == "city_fork"
    run(handle_vk_message(7, "Форум", {"step": "city_fork", "code": code}))
    url, click = _buttons(sent)
    assert "city_pd.pdf?" in url and "Согласие города" in sent[-1][1]
    assert run(db.get_vk_user(7)) is None
    run(handle_vk_message(7, "Согласен(-на)", click))
    assert run(get_vk_fsm_state(7)) == "party_fork"
    assert _records()[0][1:3] == (code, "city_pd")


def test_vk_version_pdf_and_label_change_invalidate_buttons(sent):
    run(start_vk_registration(7))
    for key, value in [("consent_version", "v2"), ("consent_pdf_personal_data", PDF + "2"),
                       ("consent_button_text", "Принимаю")]:
        _, click = _buttons(sent)
        run(db.set_setting(key, value))
        run(handle_vk_message(7, "Согласен(-на)", click))
        assert not _records()
    run(handle_vk_message(7, "Принимаю", _buttons(sent)[1]))
    assert _records()[0][3:5] == ("v2", "Принимаю")


def test_vk_multiple_consents_skip_broadcast_and_resume_draft(sent):
    run(db.set_setting("consent_enabled", "off"))
    run(start_vk_registration(7))
    assert run(get_vk_fsm_state(7)) == "full_name"
    run(db.set_setting("consent_list", "Данные|personal_data;Новости|mail;Правила|rules"))
    run(db.set_setting("consent_broadcast_list", "Новости|mail"))
    run(db.set_setting("consent_pdf_rules", PDF + "2"))
    run(db.set_setting("consent_enabled", "on"))
    run(handle_vk_message(7, "Иван Иванов"))
    assert "Данные" in sent[-1][1]
    run(handle_vk_message(7, "Согласен(-на)", _buttons(sent)[1]))
    assert "Правила" in sent[-1][1]
    run(handle_vk_message(7, "Согласен(-на)", _buttons(sent)[1]))
    assert [row[2] for row in _records()] == ["personal_data", "rules"]
    assert run(get_vk_fsm_state(7)) == "full_name"
    assert "full_name" not in run(get_vk_fsm_data(7))["answers"]


def test_vk_cannot_confirm_without_pdf_or_https(sent, monkeypatch):
    run(db.delete_setting("consent_pdf_personal_data"))
    run(start_vk_registration(7))
    assert sent[-1][2] is None and "недоступен" in sent[-1][1]
    run(db.set_setting("consent_pdf_personal_data", PDF))
    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "")
    run(handle_vk_message(7, "Начать"))
    assert sent[-1][2] is None and not _records()
    run(db.set_setting("consent_enabled", "off"))
    run(handle_vk_message(7, "Начать"))
    assert run(get_vk_fsm_state(7)) == "full_name" and not _records()


def test_vk_recollection_does_not_reopen_submitted_form(sent):
    run(db.create_vk_user(7, {"event_city": "spb", "status": "pending"}))
    run(start_vk_registration(7))
    assert "уже есть анкета" in sent[-1][1]
    run(db.set_setting("consent_recollect_enabled", "on"))
    run(start_vk_registration(7))
    run(handle_vk_message(7, "Согласен(-на)", _buttons(sent)[1]))
    assert len(_records()) == 1
    assert run(get_vk_fsm_state(7)) is None
    assert run(db.get_vk_user(7))["status"] == "pending"


def test_admin_upload_default_consent_reaches_vk(sent, monkeypatch):
    from handlers.settings import admin_settings as admin
    from handlers.settings import admin_sections

    run(db.delete_setting("consent_pdf_personal_data"))
    callback = SimpleNamespace(message=AsyncMock(), answer=AsyncMock(), from_user=SimpleNamespace(id=123456))
    run(admin.admin_consent_pdfs(callback))
    kb = callback.message.edit_text.await_args.kwargs["reply_markup"]
    callback.data = kb.inline_keyboard[0][0].callback_data
    assert callback.data == "consent_pdf_set:personal_data"
    state = AsyncMock()
    monkeypatch.setattr(admin.gscope, "deny", AsyncMock(return_value=False))
    run(admin.consent_pdf_set(callback, state))
    state.get_data.return_value = state.set_data.await_args.args[0]
    message = SimpleNamespace(from_user=callback.from_user, answer=AsyncMock(),
                              document=SimpleNamespace(mime_type="application/pdf", file_id=PDF))
    monkeypatch.setattr(admin_sections, "settings_return_screen", AsyncMock(return_value=("OK", None)))
    run(admin.settings_receive_file_doc(message, state))
    assert run(db.get_setting("consent_pdf_personal_data")) == PDF
    run(start_vk_registration(7))
    assert "/personal_data.pdf?" in _buttons(sent)[0]
