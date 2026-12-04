"""Phase 21 Plan 02 (FORM-SYNC-04, D-25): реестр текстов анкеты Mini App — сторож полноты и
человечности для планов 21-07..21-11, которые эти ключи ЧИТАЮТ, а не заводят заново.

Закрытый список из 36 текстовых ключей группы «reg» — добавление 37-го обязано осознанно
ломать этот тест (Phase 23.1: +5 подписей экрана мастера; Phase 25: +1 «резюме только
текстом»). Группа большинства ключей —
"reg" (D-25), не "miniapp" (имена `reg_form_*`/`reg_resume_*` не совпадают с UI-SPEC
`miniapp_form_*` намеренно — префикс `miniapp_` у КАЖДОГО ключа обязан иметь
group == "miniapp", tests/test_miniapp_registry.py).

pytest-asyncio недоступен в этом окружении — тест синхронный, чтения только из
SETTINGS_SCHEMA (модуль-уровня dict, БД не требуется).
"""
import re

import handlers.settings.admin_miniapp as admin_miniapp
import miniapp.deps as miniapp_deps
from domain.settings.schema import SETTINGS_SCHEMA

# Закрытый список 36 текстов фазы (Task 1 + Phase 23.1 + Phase 25) — добавление 37-го обязано
# осознанно ломать этот тест.
REG_FORM_TEXT_KEYS = [
    "reg_form_cta_text",
    "reg_resume_continue_label",
    "reg_resume_restart_label",
    "reg_resume_restart_confirm_text",
    "reg_sync_from_app_text",
    "reg_form_conflict_text",
    "reg_form_not_set_text",
    "reg_form_submit_cta_text",
    "reg_form_edit_submit_cta_text",
    "reg_form_cancel_changes_text",
    "reg_form_cancel_changes_confirm_text",
    "reg_form_continue_in_chat_text",
    "reg_form_consent_required_text",
    "reg_form_resume_too_large_text",
    "reg_form_resume_wrong_type_text",
    "reg_form_prior_answer_badge_text",
    "reg_form_updated_in_chat_badge_text",
    "reg_form_complete_heading_text",
    "reg_form_complete_body_text",
    "reg_form_edited_heading_text",
    "reg_form_edited_pending_heading_text",
    "reg_form_resubmit_heading_text",
    "reg_form_closed_text",
    "reg_form_rejected_banner_text",
    "reg_form_profile_edit_cta_text",
    "reg_edited_admin_label",
    "reg_resubmit_admin_label",
    "reg_edit_history_button_label",
    "reg_nudge_chat_button_text",
    "reg_nudge_app_button_text",
    # Phase 23.1 (UI-REDESIGN-04): подписи экрана мастера по макетам 03.09.
    "reg_form_questions_eyebrow",
    "reg_form_more_questions_text",
    "reg_form_draft_saved_text",
    "reg_form_next_cta_text",
    "reg_form_back_cta_text",
    # Отказ «резюме только текстом»: город уже в гейте файла, пустое поле оставляет общий текст.
    "reg_form_resume_text_only_text",
]

# Закрытый список per_city среди REG_FORM_TEXT_KEYS. Первые девять — тексты делегату
# из контракта копирайта. Подписи мастера добавлены следом: город уже лежит в ответе
# черновика, пустое поле города оставляет общий текст.
PER_CITY_KEYS = {
    "reg_form_cta_text",
    "reg_nudge_app_button_text",
    "reg_form_complete_heading_text",
    "reg_form_complete_body_text",
    "reg_form_edited_heading_text",
    "reg_form_edited_pending_heading_text",
    "reg_form_resubmit_heading_text",
    "reg_form_closed_text",
    "reg_form_rejected_banner_text",
    "reg_form_profile_edit_cta_text",
    "reg_form_questions_eyebrow",
    "reg_form_more_questions_text",
    "reg_form_draft_saved_text",
    "reg_form_next_cta_text",
    "reg_form_back_cta_text",
    "reg_form_updated_in_chat_badge_text",
    "reg_form_prior_answer_badge_text",
    "reg_form_not_set_text",
    "reg_form_submit_cta_text",
    "reg_form_edit_submit_cta_text",
    "reg_form_cancel_changes_text",
    "reg_form_cancel_changes_confirm_text",
    "reg_form_consent_required_text",
    "reg_form_resume_too_large_text",
    "reg_form_resume_text_only_text",
    "reg_form_resume_wrong_type_text",
    # Экран «незаконченная анкета»: город уже лежит в черновике.
    "reg_resume_continue_label",
    "reg_resume_restart_label",
    # Подтверждение «Начать заново»: город уже лежит в том же черновике.
    "reg_resume_restart_confirm_text",
}

_PLACEHOLDER_RE = re.compile(r"\{\w+\}")


def test_exactly_30_reg_form_keys():
    assert len(REG_FORM_TEXT_KEYS) == 36
    assert len(set(REG_FORM_TEXT_KEYS)) == 36


def test_every_key_in_registry_as_reg_text():
    for key in REG_FORM_TEXT_KEYS:
        entry = SETTINGS_SCHEMA[key]
        assert entry["group"] == "reg", key
        assert entry["type"] == "text", key


def test_every_key_has_human_default_and_no_code_in_label():
    for key in REG_FORM_TEXT_KEYS:
        entry = SETTINGS_SCHEMA[key]
        default = entry["default"]
        assert isinstance(default, str) and default.strip(), key
        label = entry["label"]
        assert isinstance(label, str) and label.strip(), key
        # Код ключа человеку не показываем (CLAUDE.md «бот для людей»).
        assert "reg_form" not in label, key
        assert "reg_resume" not in label, key


def test_per_city_set_matches_closed_list():
    actual = {
        k for k in REG_FORM_TEXT_KEYS
        if SETTINGS_SCHEMA[k].get("per_city")
    }
    assert actual == PER_CITY_KEYS, (
        f"расхождение: только фактически {sorted(actual - PER_CITY_KEYS)}, "
        f"только в списке плана {sorted(PER_CITY_KEYS - actual)}"
    )
    # Ключи вне закрытого списка per_city обязаны не иметь флага вовсе.
    for key in REG_FORM_TEXT_KEYS:
        if key not in PER_CITY_KEYS:
            assert not SETTINGS_SCHEMA[key].get("per_city"), key


def test_default_placeholders_are_described_in_prompt():
    for key in REG_FORM_TEXT_KEYS:
        entry = SETTINGS_SCHEMA[key]
        default = entry["default"]
        prompt = entry.get("prompt") or ""
        for placeholder in _PLACEHOLDER_RE.findall(default):
            assert placeholder in prompt, (
                f"{key}: дефолт содержит {placeholder!r}, но prompt его не описывает"
            )


# ── Task 2: раздел «📝 Анкета» + тумблер повторной модерации ───────────────────────────

def test_form_section_registered_in_miniapp_deps():
    assert "form" in miniapp_deps.SECTIONS


def test_miniapp_section_form_default_on():
    assert SETTINGS_SCHEMA["miniapp_section_form"]["default"] == "on"


def test_toggle_reg_edit_remoderation_default_off():
    assert SETTINGS_SCHEMA["toggle_reg_edit_remoderation"]["default"] == "off"


def test_section_keys_match_sections():
    """Сторож от расхождения списка разделов бота (SECTION_KEYS) и веба (SECTIONS)."""
    assert set(admin_miniapp.SECTION_KEYS) == {
        f"miniapp_section_{s}" for s in miniapp_deps.SECTIONS
    }


def test_draft_wizard_labels_follow_form_city(tmp_path, monkeypatch):
    """Свои подписи мастера видны только городу анкеты.

    Пустое поле, чужой город, отсутствие города, «все города» и выключенный модуль
    совпадают с общим. Тексты перехода между чатом и приложением остаются общими.
    """
    import asyncio

    import domain.cities as cities_mod
    from config import config
    from database import db
    from domain.regform.engine import _v2_texts_for
    from miniapp.routers.form import _draft_response_impl
    from tests._dbtpl import fast_init_db

    flagged = (
        "reg_form_questions_eyebrow",
        "reg_form_more_questions_text",
        "reg_form_draft_saved_text",
        "reg_form_next_cta_text",
        "reg_form_back_cta_text",
        "reg_form_updated_in_chat_badge_text",
        "reg_form_progress_text",
    )
    for key in flagged:
        assert cities_mod.is_per_city(key) is True, key
    for key in (
        "reg_form_conflict_text",
        "reg_form_held_by_bot_text",
        "reg_form_takeover_cta_text",
        "reg_form_continue_in_chat_text",
        "reg_show_progress",
    ):
        assert cities_mod.is_per_city(key) is False, key

    config.DB_PATH = str(tmp_path / "draft_wizard_labels.db")
    fast_init_db()
    saved = list(cities_mod.CITIES)
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
        ])

        async def _ru(_telegram_id):
            return "ru", {}

        async def _spec(*_args, **_kwargs):
            return {"steps": [{"key": "full_name", "flags": {}}], "pre": [], "progress": {}}

        async def _no_consents(*_args, **_kwargs):
            return []

        async def _open(_city):
            return False

        monkeypatch.setattr("miniapp.routers.form.i18n.context", _ru)
        monkeypatch.setattr("miniapp.routers.form.reg_engine.form_spec", _spec)
        monkeypatch.setattr("miniapp.routers.form.outstanding_consents", _no_consents)
        monkeypatch.setattr("miniapp.routers.form._registration_closed", _open)

        shared = {
            "reg_form_questions_eyebrow": "ОБЩИЙ НАДЗАГОЛОВОК",
            "reg_form_more_questions_text": "ОБЩИЙ ВПЕРЕДИ {n}",
            "reg_form_draft_saved_text": "ОБЩИЙ ЧЕРНОВИК",
            "reg_form_next_cta_text": "ОБЩИЙ ДАЛЬШЕ",
            "reg_form_back_cta_text": "ОБЩИЙ НАЗАД",
            "reg_form_updated_in_chat_badge_text": "ОБЩИЙ БЕЙДЖ",
            "reg_form_progress_text": "ОБЩИЙ {step} из {total}",
        }
        own_text = {
            "reg_form_questions_eyebrow": "ГОРОД НАДЗАГОЛОВОК",
            "reg_form_more_questions_text": "ГОРОД ВПЕРЕДИ {n}",
            "reg_form_draft_saved_text": "ГОРОД ЧЕРНОВИК",
            "reg_form_next_cta_text": "ГОРОД ДАЛЬШЕ",
            "reg_form_back_cta_text": "ГОРОД НАЗАД",
            "reg_form_updated_in_chat_badge_text": "ГОРОД БЕЙДЖ",
            "reg_form_progress_text": "ГОРОД {step} из {total}",
        }

        def ctx_for(city):
            payload = {
                "kind": "new",
                "holder": "miniapp",
                "draft": {"id": 1},
                "step": "full_name",
                "version": 1,
                "user_row": None,
                "prior": None,
                "answers": {},
                "participant_type": "full",
                "event_city": city,
            }
            return payload

        async def shown(city):
            body = await _draft_response_impl(941243, ctx_for(city), bot_username=None)
            button = (await _v2_texts_for("multi", "formats", city))["continue_button"]
            return {
                "questions_eyebrow": body["questions_eyebrow"],
                "more_questions_text": body["more_questions_text"],
                "draft_saved_text": body["draft_saved_text"],
                "next_cta_text": body["next_cta_text"],
                "back_cta_text": body["back_cta_text"],
                "updated_in_chat_badge_text": body["updated_in_chat_badge_text"],
                "progress_text": body["progress_text"],
                "continue_button": button,
            }

        async def go():
            await db.set_setting("event_city_enabled", "on")
            await db.set_setting("reg_show_progress", "on")
            for key, value in shared.items():
                await db.set_setting(key, value)
                await db.set_setting(cities_mod.per_city_key(key, "msk"), own_text[key])
            own = await shown("msk")
            other = await shown("spb")
            missing = await shown(None)
            star = await shown("*")
            for key in flagged:
                await db.set_setting(cities_mod.per_city_key(key, "msk"), "")
            empty = await shown("msk")
            for key, value in own_text.items():
                await db.set_setting(cities_mod.per_city_key(key, "msk"), value)
            await db.set_setting("event_city_enabled", "off")
            off = await shown("msk")
            return own, other, missing, star, empty, off

        own, other, missing, star, empty, off = asyncio.run(go())
        assert own["questions_eyebrow"] == "ГОРОД НАДЗАГОЛОВОК"
        assert own["back_cta_text"] == "ГОРОД НАЗАД"
        assert own["next_cta_text"] == "ГОРОД ДАЛЬШЕ"
        assert own["continue_button"] == "ГОРОД ДАЛЬШЕ"
        assert own["progress_text"] == "ГОРОД {step} из {total}"
        assert own["more_questions_text"] == "ГОРОД ВПЕРЕДИ {n}"
        assert own["draft_saved_text"] == "ГОРОД ЧЕРНОВИК"
        assert own["updated_in_chat_badge_text"] == "ГОРОД БЕЙДЖ"
        for body in (other, missing, star, empty, off):
            assert body["questions_eyebrow"] == "ОБЩИЙ НАДЗАГОЛОВОК"
            assert body["back_cta_text"] == "ОБЩИЙ НАЗАД"
            assert body["next_cta_text"] == "ОБЩИЙ ДАЛЬШЕ"
            assert body["continue_button"] == "ОБЩИЙ ДАЛЬШЕ"
            assert body["progress_text"] == "ОБЩИЙ {step} из {total}"
            assert "ГОРОД" not in body["more_questions_text"]
            assert body["draft_saved_text"] == "ОБЩИЙ ЧЕРНОВИК"
            assert body["updated_in_chat_badge_text"] == "ОБЩИЙ БЕЙДЖ"
    finally:
        cities_mod.set_cities_for_test(saved)


def test_draft_submit_labels_follow_form_city(tmp_path, monkeypatch):
    """Свои подписи отправки видны только городу анкеты.

    Новая анкета и правка берут разные кнопки. Пустое поле, чужой город, отсутствие
    города, «все города» и выключенный модуль совпадают с общим. Тексты перехода
    между чатом и приложением остаются общими.
    """
    import asyncio

    import domain.cities as cities_mod
    from config import config
    from database import db
    from miniapp.routers.form import _draft_response_impl
    from tests._dbtpl import fast_init_db

    flagged = (
        "reg_form_not_set_text",
        "reg_form_submit_cta_text",
        "reg_form_edit_submit_cta_text",
        "reg_form_cancel_changes_text",
        "reg_form_cancel_changes_confirm_text",
        "reg_form_consent_required_text",
    )
    for key in flagged:
        assert cities_mod.is_per_city(key) is True, key
    for key in (
        "reg_form_continue_in_chat_text",
        "reg_form_conflict_text",
        "reg_form_held_by_bot_text",
    ):
        assert cities_mod.is_per_city(key) is False, key

    config.DB_PATH = str(tmp_path / "draft_submit_labels.db")
    fast_init_db()
    saved = list(cities_mod.CITIES)
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
        ])

        async def _ru(_telegram_id):
            return "ru", {}

        async def _spec(*_args, **_kwargs):
            return {"steps": [{"key": "full_name", "flags": {}}], "pre": [], "progress": {}}

        async def _no_consents(*_args, **_kwargs):
            return []

        async def _open(_city):
            return False

        monkeypatch.setattr("miniapp.routers.form.i18n.context", _ru)
        monkeypatch.setattr("miniapp.routers.form.reg_engine.form_spec", _spec)
        monkeypatch.setattr("miniapp.routers.form.outstanding_consents", _no_consents)
        monkeypatch.setattr("miniapp.routers.form._registration_closed", _open)

        shared = {
            "reg_form_not_set_text": "ОБЩЕЕ ПУСТО",
            "reg_form_submit_cta_text": "ОБЩАЯ ОТПРАВКА",
            "reg_form_edit_submit_cta_text": "ОБЩАЯ ПРАВКА",
            "reg_form_cancel_changes_text": "ОБЩАЯ ОТМЕНА",
            "reg_form_cancel_changes_confirm_text": "ОБЩЕЕ ПОДТВЕРЖДЕНИЕ",
            "reg_form_consent_required_text": "ОБЩЕЕ СОГЛАСИЕ",
        }
        own_text = {
            "reg_form_not_set_text": "ГОРОД ПУСТО",
            "reg_form_submit_cta_text": "ГОРОД ОТПРАВКА",
            "reg_form_edit_submit_cta_text": "ГОРОД ПРАВКА",
            "reg_form_cancel_changes_text": "ГОРОД ОТМЕНА",
            "reg_form_cancel_changes_confirm_text": "ГОРОД ПОДТВЕРЖДЕНИЕ",
            "reg_form_consent_required_text": "ГОРОД СОГЛАСИЕ",
        }

        def ctx_for(city, kind):
            return {
                "kind": kind,
                "holder": "miniapp",
                "draft": {"id": 1},
                "step": "full_name",
                "version": 1,
                "user_row": None,
                "prior": None,
                "answers": {},
                "participant_type": "full",
                "event_city": city,
            }

        async def shown(city, kind):
            body = await _draft_response_impl(941244, ctx_for(city, kind), bot_username=None)
            return {
                "not_set_text": body["not_set_text"],
                "submit_cta_text": body["submit_cta_text"],
                "cancel_changes_text": body["cancel_changes_text"],
                "cancel_changes_confirm_text": body["cancel_changes_confirm_text"],
                "consent_required_text": body["consent_required_text"],
            }

        async def go():
            await db.set_setting("event_city_enabled", "on")
            for key, value in shared.items():
                await db.set_setting(key, value)
                await db.set_setting(cities_mod.per_city_key(key, "msk"), own_text[key])
            own_new = await shown("msk", "new")
            own_edit = await shown("msk", "edit")
            other = await shown("spb", "new")
            missing = await shown(None, "new")
            star = await shown("*", "edit")
            for key in flagged:
                await db.set_setting(cities_mod.per_city_key(key, "msk"), "")
            empty = await shown("msk", "new")
            for key, value in own_text.items():
                await db.set_setting(cities_mod.per_city_key(key, "msk"), value)
            await db.set_setting("event_city_enabled", "off")
            off = await shown("msk", "edit")
            return own_new, own_edit, other, missing, star, empty, off

        own_new, own_edit, other, missing, star, empty, off = asyncio.run(go())
        assert own_new["not_set_text"] == "ГОРОД ПУСТО"
        assert own_new["submit_cta_text"] == "ГОРОД ОТПРАВКА"
        assert own_new["cancel_changes_text"] == "ГОРОД ОТМЕНА"
        assert own_new["cancel_changes_confirm_text"] == "ГОРОД ПОДТВЕРЖДЕНИЕ"
        assert own_new["consent_required_text"] == "ГОРОД СОГЛАСИЕ"
        assert own_edit["submit_cta_text"] == "ГОРОД ПРАВКА"
        assert own_edit["not_set_text"] == "ГОРОД ПУСТО"
        for body in (other, missing, empty):
            assert body["submit_cta_text"] == "ОБЩАЯ ОТПРАВКА"
            assert body["not_set_text"] == "ОБЩЕЕ ПУСТО"
            assert body["cancel_changes_text"] == "ОБЩАЯ ОТМЕНА"
            assert body["consent_required_text"] == "ОБЩЕЕ СОГЛАСИЕ"
            assert "ГОРОД" not in body["cancel_changes_confirm_text"]
        assert star["submit_cta_text"] == "ОБЩАЯ ПРАВКА"
        assert star["consent_required_text"] == "ОБЩЕЕ СОГЛАСИЕ"
        assert off["submit_cta_text"] == "ОБЩАЯ ПРАВКА"
        assert off["not_set_text"] == "ОБЩЕЕ ПУСТО"
    finally:
        cities_mod.set_cities_for_test(saved)


def test_draft_resume_step_labels_follow_form_city(tmp_path, monkeypatch):
    """Свои подписи шага резюме и телефона видны только городу анкеты.

    Пустое поле, чужой город, отсутствие города, «все города» и выключенный
    модуль совпадают с общим. Тексты перехода между чатом и приложением и
    соседние подписи резюме остаются общими.
    """
    import asyncio

    import domain.cities as cities_mod
    from config import config
    from database import db
    from miniapp.routers.form import _draft_response_impl
    from tests._dbtpl import fast_init_db

    flagged = (
        "reg_form_share_contact_text",
        "reg_form_resume_other_way_text",
        "reg_form_resume_upload_error_text",
    )
    for key in flagged:
        assert cities_mod.is_per_city(key) is True, key
    for key in (
        "reg_form_continue_in_chat_text",
        "reg_form_conflict_text",
        "reg_form_held_by_bot_text",
        "reg_form_takeover_cta_text",
    ):
        assert cities_mod.is_per_city(key) is False, key

    config.DB_PATH = str(tmp_path / "draft_resume_step_labels.db")
    fast_init_db()
    saved = list(cities_mod.CITIES)
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
        ])

        async def _ru(_telegram_id):
            return "ru", {}

        async def _spec(*_args, **_kwargs):
            return {"steps": [{"key": "full_name", "flags": {}}], "pre": [], "progress": {}}

        async def _no_consents(*_args, **_kwargs):
            return []

        async def _open(_city):
            return False

        monkeypatch.setattr("miniapp.routers.form.i18n.context", _ru)
        monkeypatch.setattr("miniapp.routers.form.reg_engine.form_spec", _spec)
        monkeypatch.setattr("miniapp.routers.form.outstanding_consents", _no_consents)
        monkeypatch.setattr("miniapp.routers.form._registration_closed", _open)

        shared = {
            "reg_form_share_contact_text": "ОБЩИЙ НОМЕР",
            "reg_form_resume_other_way_text": "ОБЩИЙ СПОСОБ",
            "reg_form_resume_upload_error_text": "ОБЩАЯ ЗАГРУЗКА",
        }
        own_text = {
            "reg_form_share_contact_text": "ГОРОД НОМЕР",
            "reg_form_resume_other_way_text": "ГОРОД СПОСОБ",
            "reg_form_resume_upload_error_text": "ГОРОД ЗАГРУЗКА",
        }

        def ctx_for(city, kind):
            return {
                "kind": kind,
                "holder": "miniapp",
                "draft": {"id": 1},
                "step": "full_name",
                "version": 1,
                "user_row": None,
                "prior": None,
                "answers": {},
                "participant_type": "full",
                "event_city": city,
            }

        async def shown(city, kind):
            body = await _draft_response_impl(941245, ctx_for(city, kind), bot_username=None)
            return {
                "share_contact_text": body["share_contact_text"],
                "resume_other_way_text": body["resume_other_way_text"],
                "resume_upload_error_text": body["resume_upload_error_text"],
            }

        async def go():
            await db.set_setting("event_city_enabled", "on")
            for key, value in shared.items():
                await db.set_setting(key, value)
                await db.set_setting(cities_mod.per_city_key(key, "msk"), own_text[key])
            own_new = await shown("msk", "new")
            own_edit = await shown("msk", "edit")
            other = await shown("spb", "new")
            missing = await shown(None, "new")
            star = await shown("*", "edit")
            for key in flagged:
                await db.set_setting(cities_mod.per_city_key(key, "msk"), "")
            empty = await shown("msk", "new")
            for key, value in own_text.items():
                await db.set_setting(cities_mod.per_city_key(key, "msk"), value)
            await db.set_setting("event_city_enabled", "off")
            off = await shown("msk", "edit")
            return own_new, own_edit, other, missing, star, empty, off

        own_new, own_edit, other, missing, star, empty, off = asyncio.run(go())
        assert own_new["share_contact_text"] == "ГОРОД НОМЕР"
        assert own_new["resume_other_way_text"] == "ГОРОД СПОСОБ"
        assert own_new["resume_upload_error_text"] == "ГОРОД ЗАГРУЗКА"
        assert own_edit["share_contact_text"] == "ГОРОД НОМЕР"
        assert own_edit["resume_other_way_text"] == "ГОРОД СПОСОБ"
        for body in (other, missing, empty):
            assert body["share_contact_text"] == "ОБЩИЙ НОМЕР"
            assert body["resume_other_way_text"] == "ОБЩИЙ СПОСОБ"
            assert body["resume_upload_error_text"] == "ОБЩАЯ ЗАГРУЗКА"
        assert star["share_contact_text"] == "ОБЩИЙ НОМЕР"
        assert star["resume_upload_error_text"] == "ОБЩАЯ ЗАГРУЗКА"
        assert off["resume_other_way_text"] == "ОБЩИЙ СПОСОБ"
        assert off["share_contact_text"] == "ОБЩИЙ НОМЕР"
    finally:
        cities_mod.set_cities_for_test(saved)


def test_draft_prior_badge_follows_form_city(tmp_path, monkeypatch):
    """Своя метка прошлого ответа видна только городу анкеты.

    Без прошлого ответа метки нет. Пустое поле, чужой город, отсутствие города,
    «все города» и выключенный модуль совпадают с общим. Тексты перехода между
    чатом и приложением остаются общими.
    """
    import asyncio

    import domain.cities as cities_mod
    from config import config
    from database import db
    from miniapp.routers.form import _draft_response_impl
    from tests._dbtpl import fast_init_db

    key = "reg_form_prior_answer_badge_text"
    assert cities_mod.is_per_city(key) is True
    for other_key in (
        "reg_form_continue_in_chat_text",
        "reg_form_conflict_text",
        "reg_form_held_by_bot_text",
        "reg_form_takeover_cta_text",
    ):
        assert cities_mod.is_per_city(other_key) is False, other_key

    config.DB_PATH = str(tmp_path / "draft_prior_badge.db")
    fast_init_db()
    saved = list(cities_mod.CITIES)
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
        ])

        async def _ru(_telegram_id):
            return "ru", {}

        async def _spec(*_args, **_kwargs):
            return {"steps": [{"key": "full_name", "flags": {}}], "pre": [], "progress": {}}

        async def _no_consents(*_args, **_kwargs):
            return []

        async def _open(_city):
            return False

        monkeypatch.setattr("miniapp.routers.form.i18n.context", _ru)
        monkeypatch.setattr("miniapp.routers.form.reg_engine.form_spec", _spec)
        monkeypatch.setattr("miniapp.routers.form.outstanding_consents", _no_consents)
        monkeypatch.setattr("miniapp.routers.form._registration_closed", _open)

        def ctx_for(city, kind, prior):
            return {
                "kind": kind,
                "holder": "miniapp",
                "draft": {"id": 1},
                "step": "full_name",
                "version": 1,
                "user_row": None,
                "prior": prior,
                "answers": {},
                "participant_type": "full",
                "event_city": city,
            }

        async def shown(city, kind, prior):
            body = await _draft_response_impl(941246, ctx_for(city, kind, prior), bot_username=None)
            return body["prior_badge_text"]

        async def go():
            await db.set_setting("event_city_enabled", "on")
            await db.set_setting(key, "ОБЩАЯ МЕТКА")
            await db.set_setting(cities_mod.per_city_key(key, "msk"), "ГОРОД МЕТКА")
            prior = {"full_name": "Аня"}
            own_new = await shown("msk", "new", prior)
            own_edit = await shown("msk", "edit", prior)
            bare = await shown("msk", "new", None)
            other = await shown("spb", "new", prior)
            missing = await shown(None, "new", prior)
            star = await shown("*", "edit", prior)
            await db.set_setting(cities_mod.per_city_key(key, "msk"), "")
            empty = await shown("msk", "new", prior)
            await db.set_setting(cities_mod.per_city_key(key, "msk"), "ГОРОД МЕТКА")
            await db.set_setting("event_city_enabled", "off")
            off = await shown("msk", "edit", prior)
            return own_new, own_edit, bare, other, missing, star, empty, off

        own_new, own_edit, bare, other, missing, star, empty, off = asyncio.run(go())
        assert own_new == "ГОРОД МЕТКА"
        assert own_edit == "ГОРОД МЕТКА"
        assert bare is None
        assert other == "ОБЩАЯ МЕТКА"
        assert missing == "ОБЩАЯ МЕТКА"
        assert empty == "ОБЩАЯ МЕТКА"
        assert star == "ОБЩАЯ МЕТКА"
        assert off == "ОБЩАЯ МЕТКА"
    finally:
        cities_mod.set_cities_for_test(saved)
