"""Регрессии пробелов UAT-9 (261211): согласия, FAQ, телефон, длина, номер шага.

Codex запускает файл. Здесь только проверки затронутых сценариев.
"""
from __future__ import annotations

import asyncio

import pytest

from database import db
from domain.cities import current_consent_version
from domain.regform import engine as reg_engine
from handlers import registration as reg
from handlers.reg import reg_flow, reg_resume
from services.registration import reg_finalize
from tests._paths import REPO_ROOT
from tests.test_miniapp_form import _draft_row, _fill, bot_api, client, db_path  # noqa: F401
from tests.test_miniapp_routes import DELEGATE_ID, UNREGISTERED_ID, _hdr, _set
from tests.test_reg_resume_draft import _KBCapturingMessage
from tests.test_uat9_261211_cub import _Msg, _approved, _joined, _state, _use

_EXAMPLE = "+79161234567"
_KEPT_PHONE = "+79990000000"


def _texts(msg):
    return [text for text, _markup, _mode in msg.sent]


def _continue_label(msg) -> str:
    for _text, markup, _mode in msg.sent:
        for row in getattr(markup, "inline_keyboard", None) or []:
            for button in row:
                if button.callback_data == "reg_resume:continue":
                    return button.text
    raise AssertionError(msg.sent)


async def _boom(*_args, **_kwargs):
    raise RuntimeError("transient lookup")


# ── X74: согласия правки и финал ─────────────────────────────────────────────────────────

def test_edit_consent_version_read_failure_asks_current_consent(tmp_path, monkeypatch):
    _use(tmp_path, "gaps_consent_filter.db")
    monkeypatch.setattr(reg_flow, "get_user_consent_versions", _boom)

    async def go():
        await db.set_setting("consent_enabled", "on")
        uid = 910501
        await _approved(uid)
        await db.upsert_reg_draft(
            uid, kind="edit", event_city="msk",
            patch={"phone": _KEPT_PHONE}, source="bot",
        )
        msg = _Msg(uid)
        state = _state(uid)
        await reg._start_registration_flow(msg, state, event_city="msk")
        draft = await db.get_reg_draft(uid)
        return _joined(msg), await state.get_state(), draft

    text, fsm, draft = asyncio.run(go())
    assert "Обновляем анкету" in text
    assert "Согласие на обработку" in text
    assert "Напиши свои ФИО" not in text
    assert "consent" in (fsm or "")
    assert draft is not None
    assert draft["answers"].get("phone") == _KEPT_PHONE


def test_edit_consent_steps_failure_keeps_draft(tmp_path, monkeypatch):
    _use(tmp_path, "gaps_consent_steps.db")
    monkeypatch.setattr(reg_flow, "get_consent_steps", _boom)

    async def go():
        uid = 910502
        await _approved(uid)
        await db.upsert_reg_draft(
            uid, kind="edit", event_city="msk",
            patch={"phone": _KEPT_PHONE}, source="bot",
        )
        msg = _Msg(uid)
        state = _state(uid)
        await reg._start_registration_flow(msg, state, event_city="msk")
        draft = await db.get_reg_draft(uid)
        return _joined(msg), await state.get_state(), draft

    text, fsm, draft = asyncio.run(go())
    assert "Черновик сохранён" in text
    assert "Напиши свои ФИО" not in text
    assert "full_name" not in (fsm or "")
    assert "consent" not in (fsm or "")
    assert draft is not None
    assert draft["answers"].get("phone") == _KEPT_PHONE


def test_edit_signed_current_consent_still_skips(tmp_path):
    _use(tmp_path, "gaps_consent_signed.db")

    async def go():
        await db.set_setting("consent_enabled", "on")
        uid = 910503
        await _approved(uid)
        version = await current_consent_version("msk")
        await db.record_user_consent(uid, "personal_data", consent_version=version)
        msg = _Msg(uid)
        state = _state(uid)
        await reg._start_registration_flow(msg, state, event_city="msk")
        return _joined(msg), await state.get_state()

    text, fsm = asyncio.run(go())
    assert "Обновляем анкету" in text
    assert "Согласие на обработку" not in text
    assert "Напиши свои ФИО" in text
    assert "consent" not in (fsm or "")
    assert "full_name" in (fsm or "")


def test_finalize_user_lookup_failure_does_not_overwrite_approved(tmp_path, monkeypatch):
    _use(tmp_path, "gaps_finalize.db")
    monkeypatch.setattr(reg_finalize, "get_user", _boom)

    async def go():
        uid = 910504
        user = await _approved(uid, phone=_KEPT_PHONE)
        stamp = user["approved_at"]
        await db.upsert_reg_draft(
            uid, kind="new",
            patch={"phone": "+79991112233", "full_name": "Иван Иванов"},
            source="bot",
        )
        draft = await db.claim_reg_draft(uid)
        assert draft is not None
        with pytest.raises(RuntimeError, match="transient lookup"):
            await reg_finalize.finalize_data(uid, "@ivan", draft)
        saved = await db.get_user(uid)
        again = await db.claim_reg_draft(uid)
        return stamp, saved, again

    stamp, saved, again = asyncio.run(go())
    assert saved["phone"] == _KEPT_PHONE
    assert saved["status"] == "approved"
    assert saved["approved_at"] == stamp
    assert again is not None


def test_submit_outdated_consent_version_is_required(client):
    _set("consent_enabled", "on")
    signed = client.post("/app/api/reg/consent/personal_data", headers=_hdr(DELEGATE_ID))
    assert signed.status_code == 200, signed.text
    _set("consent_version", "2")
    asyncio.run(db.upsert_reg_draft(
        DELEGATE_ID, kind="edit", participant_type="full",
        step="phone", patch={"phone": "+79997776655"}, source="bot",
    ))
    resp = client.post("/app/api/reg/draft/submit", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["reason"] == "consent_required"
    assert "personal_data" in body["keys"]
    assert _draft_row(DELEGATE_ID) is not None


def test_submit_current_consent_version_is_accepted(client, bot_api):
    _set("consent_enabled", "on")
    _set("consent_version", "2")
    signed = client.post("/app/api/reg/consent/personal_data", headers=_hdr(DELEGATE_ID))
    assert signed.status_code == 200, signed.text
    asyncio.run(db.upsert_reg_draft(
        DELEGATE_ID, kind="edit", participant_type="full",
        patch={"phone": "+79997776655"}, source="bot",
    ))
    resp = client.post("/app/api/reg/draft/submit", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 200, resp.text
    assert resp.json()["mode"] == "edit"
    assert len(bot_api.messages) == 1


def test_submit_consent_version_read_failure_does_not_accept(client, monkeypatch):
    _set("consent_enabled", "on")
    asyncio.run(db.upsert_reg_draft(
        DELEGATE_ID, kind="edit", participant_type="full",
        patch={"age": 25}, source="bot",
    ))
    monkeypatch.setattr("miniapp.routers.form.current_consent_version", _boom)
    resp = client.post("/app/api/reg/draft/submit", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["reason"] == "consent_required"
    assert "personal_data" in body["keys"]
    assert _draft_row(DELEGATE_ID) is not None


# ── FAQ: www-хост и ссылка менеджеру ─────────────────────────────────────────────────────

def test_faq_js_keeps_www_host_and_manager_anchor():
    src = (REPO_ROOT / "miniapp" / "static" / "js" / "screens" / "faq.js").read_text(encoding="utf-8")
    assert "slice(4)" not in src
    assert "https://" not in src
    assert "http://" not in src
    assert '"https:" + "//"' in src
    render_list = src.split("function renderList()", 1)[1].split("\n  }\n", 1)[0]
    assert "stagger(" not in render_list
    assert "emptyState(" in render_list
    assert "list.append(link)" in render_list
    assert 'h("a"' in src
    assert "manager.href" in src


def test_faq_manager_link_when_contacts_on(client):
    resp = client.get("/app/api/faq", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 200, resp.text
    manager = resp.json()["manager"]
    assert manager["href"] == "#/contacts"
    assert manager["label"]
    assert "#/questions" not in manager["href"]


def test_faq_hides_manager_when_contacts_off_even_if_questions_on(client):
    _set("menu_contacts", "off")
    _set("menu_question", "on")
    resp = client.get("/app/api/faq", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["manager"] is None
    assert "items" in body
    assert "#/questions" not in resp.text


def test_faq_manager_link_follows_city_contacts(client):
    import domain.cities as cities

    snapshot = list(cities.CITIES)
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "Санкт-Петербург", "tab_base": "", "enabled": 1, "sort_order": 1},
        ])
        _set("event_city_enabled", "on")
        _set(cities.per_city_key("menu_contacts", "msk"), "off")
        _fill(DELEGATE_ID, event_city="msk")
        hidden = client.get("/app/api/faq", headers=_hdr(DELEGATE_ID))
        assert hidden.status_code == 200, hidden.text
        assert hidden.json()["manager"] is None

        _fill(DELEGATE_ID, event_city="spb")
        shown = client.get("/app/api/faq", headers=_hdr(DELEGATE_ID))
        assert shown.status_code == 200, shown.text
        manager = shown.json()["manager"]
        assert manager["href"] == "#/contacts"
        assert "#/questions" not in manager["href"]
    finally:
        cities.set_cities_for_test(snapshot)


def test_faq_manager_link_hidden_when_contacts_setting_fails(client, monkeypatch):
    monkeypatch.setattr("miniapp.routers.faq.get_setting_typed_for_city", _boom)
    resp = client.get("/app/api/faq", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["manager"] is None
    assert "items" in body


# ── U08 / X74: пример телефона и граница свободного ответа ───────────────────────────────

def test_phone_errors_and_question_include_example(tmp_path):
    _use(tmp_path, "gaps_phone.db")
    _value, empty = reg_engine.validate_answer("phone", "")
    _value, invalid = reg_engine.validate_answer("phone", "abc")
    _value, app_err = reg_engine.validate_answer("phone", "abc", surface="app")
    assert _EXAMPLE in empty and "Пропустить" in empty
    assert _EXAMPLE in invalid and "Пропустить" in invalid
    assert app_err == reg_engine.PHONE_ERROR_APP
    assert _EXAMPLE in app_err and "Пропустить" not in app_err

    async def go():
        msg = _Msg(910601)
        await reg._ask_step("phone", msg, _state(910601), 1, 3)
        return _joined(msg)

    asked = asyncio.run(go())
    assert "Укажи номер телефона:" in asked
    assert _EXAMPLE in asked


def test_freeform_limit_honors_saved_value():
    text = "я" * 1001
    _value, err = reg_engine.validate_answer("department", text)
    assert err and "1000" in err
    value, err = reg_engine.validate_answer("department", text, saved=text)
    assert err is None and value == text
    _value, err = reg_engine.validate_answer("department", "а" + "я" * 1000, saved=text)
    assert err and "1000" in err
    _value, err = reg_engine.validate_answer("department", text, saved=1001)
    assert err and "1000" in err

    field = "ф" * 1001
    _value, err = reg_engine.validate_answer("study_field", field)
    assert err and "1000" in err
    value, err = reg_engine.validate_answer("study_field", field, saved=field)
    assert err is None and value == field

    long_name = "Иван " + ("А" * 200)
    _value, err = reg_engine.validate_answer("full_name", long_name)
    assert err and "200" in err
    value, err = reg_engine.validate_answer("full_name", long_name, saved=long_name)
    assert err is None and value == long_name

    mini = "я" * 501
    _value, err = reg_engine.validate_answer("mini_projects", mini)
    assert err and "500" in err
    value, err = reg_engine.validate_answer("mini_projects", mini, saved=mini)
    assert err is None and value == mini

    assert reg_engine._max_len_for("work_status", "yesno") is None
    assert reg_engine._max_len_for("goal", "multi") is None
    assert reg_engine._max_len_for("mini_projects", "textarea") == 500
    assert reg_engine._max_len_for("department", "choice-chips") == 1000
    assert reg_engine.step_on_enabled_list("housing", ["age", "bed_sharing"]) == "bed_sharing"
    assert reg_engine.step_on_enabled_list("a_step_turned_off_meanwhile", ["age"]) is None
    assert reg_engine.step_on_enabled_list(reg_engine.STEP_DONE, ["age"]) == reg_engine.STEP_DONE
    assert reg_engine.step_on_enabled_list("volunteer", ["age"]) == reg_engine.STEP_DONE

    probe = reg_resume.draft_probe({
        "participant_type": "full",
        "event_city": "msk",
        "answers": {"arrival": "В дни конфы"},
        "meta": {"referrer_id": 42, "source_from_tag": True},
    })
    assert probe["referrer_id"] == 42
    assert probe["_source_from_tag"] is True
    assert probe["arrival"] == "В дни конфы"
    assert "referrer_id" not in reg_resume.draft_probe({"meta": {"referrer_id": 0}})


def test_patch_over_limit_department_honors_saved_value(client):
    fresh = "я" * 1001
    rejected = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID),
        json={"version": 0, "answers": {"department": fresh}},
    )
    assert rejected.status_code == 400, rejected.text
    assert "1000" in rejected.json()["errors"]["department"]

    _fill(DELEGATE_ID, department=fresh)
    kept = client.patch(
        "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
        json={"version": 0, "answers": {"department": fresh}},
    )
    assert kept.status_code == 200, kept.text

    changed = client.patch(
        "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
        json={"version": kept.json()["version"], "answers": {"department": "а" + "я" * 1000}},
    )
    assert changed.status_code == 400, changed.text
    assert "1000" in changed.json()["errors"]["department"]


def test_app_phone_error_includes_example_without_skip(client):
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID),
        json={"version": 0, "answers": {"phone": "abc"}},
    )
    assert resp.status_code == 400, resp.text
    err = resp.json()["errors"]["phone"]
    assert err == reg_engine.PHONE_ERROR_APP
    assert _EXAMPLE in err and "Пропустить" not in err


# ── Номер шага на продолжении = номер заданного вопроса ──────────────────────────────────

async def _offered_and_asked(uid, *, step, patch, meta=None):
    await db.upsert_reg_draft(
        uid, kind="new", participant_type="full", event_city="msk",
        step=step, patch=patch, meta_patch=meta, source="bot",
    )
    draft = await db.get_reg_draft(uid)
    probe = reg_resume.draft_probe(draft)
    enabled = await reg._get_enabled_steps(probe)
    target = reg_engine.step_on_enabled_list(draft.get("step"), enabled)
    offer = _KBCapturingMessage(uid, "delegate")
    await reg_resume.offer_resume(offer, draft)
    msg = _KBCapturingMessage(uid, "delegate")
    state = _state(uid)
    await reg_resume.resume_from_draft(msg, state, bot=object(), draft=await db.get_reg_draft(uid))
    saved = await db.get_reg_draft(uid)
    return target, enabled, _continue_label(offer), _texts(msg), saved, await state.get_data()


def test_resume_step_number_matches_question_after_housing_hides(tmp_path):
    _use(tmp_path, "gaps_housing.db")

    async def go():
        await db.set_setting("reg_show_progress", "on")
        for key in ("reg_q_arrival", "reg_q_housing", "reg_q_bed_sharing"):
            await db.set_setting(key, "on")
        return await _offered_and_asked(910701, step="housing", patch={"arrival": "В дни конфы"})

    target, enabled, label, asked, saved, _data = asyncio.run(go())
    assert target == "bed_sharing"
    step, total = enabled.index(target) + 1, len(enabled)
    assert f"с шага {step} из {total}" in label
    prefix = f"({step}/{total}) "
    assert any((text or "").startswith(prefix) and "кроват" in (text or "") for text in asked)
    assert not any("Где будешь жить?" in (text or "") for text in asked)
    assert saved["step"] == "bed_sharing"


def test_resume_step_number_matches_when_referral_hides_source(tmp_path):
    _use(tmp_path, "gaps_referral.db")

    async def go():
        await db.set_setting("reg_show_progress", "on")
        await db.set_setting("reg_skip_source_for_referred", "on")
        await db.set_setting("reg_q_source", "on")
        await db.set_setting("reg_q_ambassador", "on")
        return await _offered_and_asked(
            910702, step="source", patch={"age": "22"},
            meta={"referrer_id": 42, "source_from_tag": True},
        )

    target, enabled, label, asked, saved, data = asyncio.run(go())
    assert target == "ambassador"
    step, total = enabled.index(target) + 1, len(enabled)
    assert f"с шага {step} из {total}" in label
    prefix = f"({step}/{total}) "
    assert any((text or "").startswith(prefix) and "амбассадор" in (text or "").casefold() for text in asked)
    assert not any("Откуда ты узнал" in (text or "") for text in asked)
    assert saved["step"] == "ambassador"
    assert data.get("referrer_id") == 42
    assert data.get("_source_from_tag") is True


def test_unknown_resume_step_still_offers_step_one_and_sends_a_screen(tmp_path, monkeypatch):
    _use(tmp_path, "gaps_unknown.db")
    calls = []

    async def fake_finalize(*_args, **_kwargs):
        calls.append("finalize")

    monkeypatch.setattr(reg_resume, "finalize_registration", fake_finalize)

    async def go():
        uid = 910703
        await db.upsert_reg_draft(
            uid, kind="new", participant_type="full", event_city="msk",
            step="a_step_turned_off_meanwhile", patch={"age": "22"}, source="bot",
        )
        draft = await db.get_reg_draft(uid)
        offer = _KBCapturingMessage(uid, "delegate")
        await reg_resume.offer_resume(offer, draft)
        msg = _KBCapturingMessage(uid, "delegate")
        await reg_resume.resume_from_draft(msg, _state(uid), bot=object(), draft=draft)
        return _continue_label(offer), msg.sent, await db.get_user(uid)

    label, sent, user = asyncio.run(go())
    assert "с шага 1 из" in label
    assert sent
    assert calls == []
    assert user is None


def test_done_resume_uses_review_label(tmp_path):
    _use(tmp_path, "gaps_done.db")

    async def go():
        await db.set_setting("reg_q_age", "on")
        uid = 910704
        await db.upsert_reg_draft(
            uid, kind="new", participant_type="full", event_city="msk",
            step=reg_engine.STEP_DONE, patch={"age": "22"}, source="bot",
        )
        draft = await db.get_reg_draft(uid)
        offer = _KBCapturingMessage(uid, "delegate")
        await reg_resume.offer_resume(offer, draft)
        msg = _KBCapturingMessage(uid, "delegate")
        await reg_resume.resume_from_draft(msg, _state(uid), bot=object(), draft=draft)
        return _continue_label(offer), _texts(msg)

    label, asked = asyncio.run(go())
    assert label == "▶️ К проверке ответов"
    assert "с шага" not in label
    assert any("Проверь свои ответы" in (text or "") for text in asked)


def test_web_draft_remaps_hidden_housing_step(client):
    _set("reg_q_arrival", "on")
    _set("reg_q_housing", "on")
    _set("reg_q_bed_sharing", "on")
    asyncio.run(db.upsert_reg_draft(
        DELEGATE_ID, kind="edit", participant_type="full",
        step="housing", patch={"arrival": "В дни конфы"}, source="bot",
    ))
    resp = client.get("/app/api/reg/draft", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    keys = [row["key"] for row in body["steps"]]
    assert body["step"] == "bed_sharing"
    assert body["step"] in keys
    assert "housing" not in keys
    assert body["step"] != reg_engine.STEP_DONE
