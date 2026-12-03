"""Резюме не того формата (`.doc` — так прислали двое делегатов): отказ называет принимаемые
форматы («PDF, DOCX» — из одной константы `RESUME_ALLOWED_EXTS`) и объясняет, как пересохранить
файл. Текст — ключ реестра `reg_form_resume_wrong_type_text`, один и тот же в Mini App и в чате;
`{formats}` подставляется после перевода.

Отдельный файл, а не блок в `test_miniapp_upload_client_timing_261028.py`: фикстуры `client`
Mini App-анкеты (`tests/test_miniapp_form.py`) и сдачи (`tests/test_miniapp_submissions.py`)
называются одинаково и в одном модуле не уживаются.
"""
from __future__ import annotations

import asyncio

import httpx

import domain.regform.engine as reg_engine
from database import db
from domain.settings.schema import SETTINGS_SCHEMA
from handlers.reg import reg_flow

from tests.test_miniapp_form import (  # noqa: F401 — фикстуры client, bot_api, db_path
    DELEGATE_ID,
    _draft_row,
    _seed_draft,
    _set,
    _upload_resume,
    bot_api,
    client,
    db_path,
)
from tests.test_reg_resume_draft import (
    USER_ID,
    _FakeDocument,
    _FakeResumeMessage,
    _new_state,
    _texts,
    _use_tmp_db,
)

CHAT_UID = USER_ID + 2810


def test_allowed_exts_and_label():
    assert reg_engine.RESUME_ALLOWED_EXTS == (".pdf", ".docx")
    assert reg_engine.resume_formats_label() == "PDF, DOCX"
    assert reg_engine.is_allowed_resume("cv.doc") is False
    assert reg_engine.is_allowed_resume("CV.PDF") is True
    assert reg_engine.is_allowed_resume("cv.docx") is True


def test_registry_default_has_formats_placeholder():
    default = SETTINGS_SCHEMA["reg_form_resume_wrong_type_text"]["default"]
    assert "{formats}" in default and "Сохранить как" in default


def test_too_large_default_matches_resume_limit():
    limit_mb = reg_engine.RESUME_MAX_BYTES // (1024 * 1024)
    default = SETTINGS_SCHEMA["reg_form_resume_too_large_text"]["default"]
    assert f"{limit_mb} МБ" in default
    assert "20 МБ" not in default


def test_miniapp_doc_resume_rejected_with_formats(client, bot_api):
    _seed_draft(DELEGATE_ID, kind="edit")
    resp = _upload_resume(client, DELEGATE_ID, b"\xd0\xcf\x11\xe0 doc", name="cv.doc", ctype="application/msword")
    assert resp.status_code == 400
    body = resp.json()
    assert body["reason"] == "bad_type"
    assert "PDF, DOCX" in body["text"] and "Сохранить как" in body["text"]
    assert "{formats}" not in body["text"]
    assert bot_api.documents == []


def test_miniapp_manager_text_without_placeholder_goes_as_is(client, bot_api):
    asyncio.run(db.set_setting("reg_form_resume_wrong_type_text", "Только PDF, пожалуйста."))
    _seed_draft(DELEGATE_ID, kind="edit")
    resp = _upload_resume(client, DELEGATE_ID, b"doc", name="cv.doc", ctype="application/msword")
    assert resp.status_code == 400
    assert resp.json()["text"] == "Только PDF, пожалуйста."


def _chat_resume(file_name: str):
    async def go():
        await db.upsert_reg_draft(CHAT_UID, kind="new", participant_type="full", source="bot")
        state = _new_state(CHAT_UID)
        await state.update_data(participant_type="full", _draft_kind="new")
        msg = _FakeResumeMessage(CHAT_UID, "delegate", document=_FakeDocument(file_name=file_name))
        await reg_flow.process_resume(msg, state, bot=None)
        return msg, await state.get_data(), await db.get_reg_draft(CHAT_UID)

    return asyncio.run(go())


def test_chat_doc_resume_rejected_with_formats(tmp_path):
    _use_tmp_db(tmp_path, "resume_wrong_type_chat.db")
    msg, data, draft = _chat_resume("cv.doc")
    texts = _texts(msg)
    assert len(texts) == 1
    assert "PDF, DOCX" in texts[0] and "{formats}" not in texts[0]
    assert "resume_file_id" not in data
    assert not (draft or {}).get("answers", {}).get("resume_file_id")


def test_chat_manager_text_without_placeholder_goes_as_is(tmp_path):
    _use_tmp_db(tmp_path, "resume_wrong_type_chat_custom.db")
    asyncio.run(db.set_setting("reg_form_resume_wrong_type_text", "Нужен PDF."))
    msg, _, _ = _chat_resume("cv.doc")
    assert _texts(msg) == ["Нужен PDF."]


def test_upload_refusal_texts_follow_draft_city(client, bot_api, monkeypatch):
    """Свой текст отказа загрузки виден только городу анкеты.

    Чужой город, пустое поле, отсутствие города, «все города» и выключенный модуль
    совпадают с общим. Выключенный город с заполненным полем видит своё: резолвер
    не смотрит колонку enabled. «Только текстом» и подписи кнопок остаются общими.
    Слишком большой файл в чате по-прежнему отвечает прежним литералом.
    """
    import time

    import domain.cities as cities_mod

    keys = (
        "reg_form_resume_too_large_text",
        "reg_form_resume_wrong_type_text",
        "reg_form_resume_no_chat_text",
    )
    for key in keys:
        assert cities_mod.is_per_city(key) is True, key
    for other in (
        "reg_form_resume_text_only_text",
        "reg_form_resume_upload_button_text",
        "reg_form_resume_text_button_text",
    ):
        assert cities_mod.is_per_city(other) is False, other

    monkeypatch.setattr(reg_engine, "RESUME_MAX_BYTES", 4)
    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        own = {
            "reg_form_resume_too_large_text": ("ОБЩИЙ РАЗМЕР", "ГОРОД РАЗМЕР", "ВЫКЛ РАЗМЕР"),
            "reg_form_resume_wrong_type_text": ("ОБЩИЙ ФОРМАТ", "ГОРОД ФОРМАТ", "ВЫКЛ ФОРМАТ"),
            "reg_form_resume_no_chat_text": ("ОБЩИЙ ЧАТ", "ГОРОД ЧАТ", "ВЫКЛ ЧАТ"),
        }
        for key, (common, city, disabled) in own.items():
            _set(key, common)
            _set(cities_mod.per_city_key(key, "msk"), city)
            _set(cities_mod.per_city_key(key, "kzn"), disabled)

        def seed(city):
            # COALESCE не затирает город: отсутствие города — это новая строка с NULL.
            if city is None:
                asyncio.run(db.delete_reg_draft(DELEGATE_ID))
            _seed_draft(DELEGATE_ID, kind="edit", event_city=city)
            assert _draft_row(DELEGATE_ID)["event_city"] == city

        def wrong(city):
            seed(city)
            resp = _upload_resume(client, DELEGATE_ID, b"doc", name="cv.doc", ctype="application/msword")
            assert resp.status_code == 400, resp.text
            body = resp.json()
            assert body["reason"] == "bad_type"
            assert "{formats}" not in body["text"]
            return body["text"]

        def too_large(city):
            seed(city)
            resp = _upload_resume(client, DELEGATE_ID, b"12345", name="resume.pdf")
            assert resp.status_code == 413, resp.text
            body = resp.json()
            assert body["reason"] == "too_large"
            return body["text"]

        def chat_wrong(city):
            async def go():
                state = _new_state(CHAT_UID)
                await state.update_data(event_city=city)
                msg = _FakeResumeMessage(
                    CHAT_UID, "delegate", document=_FakeDocument(file_name="cv.doc"),
                )
                await reg_flow.process_resume(msg, state, bot=None)
                return _texts(msg)

            return asyncio.run(go())

        assert wrong("msk") == "ГОРОД ФОРМАТ"
        assert too_large("msk") == "ГОРОД РАЗМЕР"
        assert chat_wrong("msk") == ["ГОРОД ФОРМАТ"]
        assert wrong("spb") == "ОБЩИЙ ФОРМАТ"
        assert too_large("spb") == "ОБЩИЙ РАЗМЕР"
        assert chat_wrong("spb") == ["ОБЩИЙ ФОРМАТ"]
        assert wrong("kzn") == "ВЫКЛ ФОРМАТ"
        assert too_large("kzn") == "ВЫКЛ РАЗМЕР"
        assert chat_wrong("kzn") == ["ВЫКЛ ФОРМАТ"]
        assert wrong(None) == "ОБЩИЙ ФОРМАТ"
        assert too_large(None) == "ОБЩИЙ РАЗМЕР"
        assert chat_wrong(None) == ["ОБЩИЙ ФОРМАТ"]
        assert wrong("*") == "ОБЩИЙ ФОРМАТ"
        assert too_large("*") == "ОБЩИЙ РАЗМЕР"
        assert chat_wrong("*") == ["ОБЩИЙ ФОРМАТ"]
        assert bot_api.documents == []
        assert not (_draft_row(DELEGATE_ID)["answers"] or {}).get("resume_file_id")

        for key in keys:
            _set(cities_mod.per_city_key(key, "msk"), "")
        assert wrong("msk") == "ОБЩИЙ ФОРМАТ"
        assert too_large("msk") == "ОБЩИЙ РАЗМЕР"
        assert chat_wrong("msk") == ["ОБЩИЙ ФОРМАТ"]
        for key, (_common, city, _disabled) in own.items():
            _set(cities_mod.per_city_key(key, "msk"), city)

        def no_chat(city):
            def handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(400, json={
                    "ok": False, "error_code": 400, "description": "Bad Request: chat not found",
                })

            bot_api.handler = handler
            seed(city)
            resp = _upload_resume(client, DELEGATE_ID, b"%PDF", name="resume.pdf")
            assert resp.status_code == 409, resp.text
            body = resp.json()
            assert body["reason"] == "no_chat"
            return body["text"]

        assert no_chat("msk") == "ГОРОД ЧАТ"
        assert no_chat("spb") == "ОБЩИЙ ЧАТ"
        assert no_chat("kzn") == "ВЫКЛ ЧАТ"
        assert no_chat(None) == "ОБЩИЙ ЧАТ"
        assert no_chat("*") == "ОБЩИЙ ЧАТ"
        _set(cities_mod.per_city_key("reg_form_resume_no_chat_text", "msk"), "")
        assert no_chat("msk") == "ОБЩИЙ ЧАТ"
        _set(cities_mod.per_city_key("reg_form_resume_no_chat_text", "msk"), "ГОРОД ЧАТ")
        assert not (_draft_row(DELEGATE_ID)["answers"] or {}).get("resume_file_id")

        _set("event_city_enabled", "off")
        assert wrong("msk") == "ОБЩИЙ ФОРМАТ"
        assert too_large("msk") == "ОБЩИЙ РАЗМЕР"
        assert chat_wrong("msk") == ["ОБЩИЙ ФОРМАТ"]
        assert no_chat("msk") == "ОБЩИЙ ЧАТ"

        async def chat_big():
            state = _new_state(CHAT_UID)
            await state.update_data(event_city="msk")
            msg = _FakeResumeMessage(
                CHAT_UID, "delegate",
                document=_FakeDocument(file_name="cv.pdf", file_size=11 * 1024 * 1024),
            )
            await reg_flow.process_resume(msg, state, bot=None)
            return _texts(msg)

        assert asyncio.run(chat_big()) == [
            "❌ Файл слишком большой (максимум 10 МБ). Прикрепи резюме меньшего размера.",
        ]
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded
