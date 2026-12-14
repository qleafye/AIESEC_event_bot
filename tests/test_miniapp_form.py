"""Phase 21 Plan 10 (FORM-SYNC-03/04/05) — HTTP-контракт анкеты Mini App: `GET/PATCH
/app/api/reg/draft`, `POST /app/api/reg/draft/submit`, `POST /app/api/reg/consent/{key}`,
резюме через `POST /app/api/uploads?target=resume`.

Красное состояние (до реализации) — 404 на новых маршрутах / `ModuleNotFoundError:
miniapp.routers.form`. Харнесс — `tests/test_miniapp_routes.py` (`TestClient` + временная БД),
подпись initData — `tests/test_miniapp_auth.py::make_init_data`. Тексты ошибок валидации
сверяются с `VALIDATION_GOLDEN` (`tests/test_reg_engine_parity.py`) — расхождение с текстом
бота ловится автоматически (T-21-05), не читкой глазами.
"""
from __future__ import annotations
from tests._paths import REPO_ROOT

import asyncio

import aiosqlite
import httpx
import pytest

import domain.regform.options as reg_options
from database import db as bot_db

from miniapp import telegram_api

from tests.test_miniapp_routes import (
    DELEGATE_ID,
    PENDING_ID,
    REJECTED_ID,
    UNREGISTERED_ID,
    _cfg,
    _client,
    _cookie_client,
    _hdr,
    _seed,
    _set,
    _standard_seed,
    _use_tmp_db,
)
from tests.test_reg_engine_parity import AGE_ERROR, VALIDATION_GOLDEN

ADMIN_ID_FOR_COOKIE = 900001


def _run(coro):
    return asyncio.run(coro)


async def _fetchall(query, params=()):
    async with bot_db._connect() as conn:
        conn.row_factory = aiosqlite.Row
        async with conn.execute(query, params) as cur:
            return [dict(r) for r in await cur.fetchall()]


def _fill(telegram_id: int, **columns):
    sets = ", ".join(f"{c} = ?" for c in columns)

    async def go():
        async with bot_db._connect() as conn:
            await conn.execute(f"UPDATE users SET {sets} WHERE telegram_id = ?", (*columns.values(), telegram_id))
            await conn.commit()

    _run(go())


def _draft_row(telegram_id: int) -> dict | None:
    return _run(bot_db.get_reg_draft(telegram_id))


def _seed_draft(telegram_id: int, *, kind="new", event_city=None, patch=None, source="bot", meta_patch=None):
    return _run(bot_db.upsert_reg_draft(
        telegram_id, kind=kind, participant_type="full", event_city=event_city,
        step=None, patch=patch or {}, meta_patch=meta_patch, source=source,
    ))


def _outbox_rows(kind: str) -> list[dict]:
    return _run(_fetchall("SELECT * FROM miniapp_outbox WHERE kind = ?", (kind,)))


class FakeBotApi:
    def __init__(self):
        self.messages: list[dict] = []
        self.documents: list[dict] = []
        self.fail = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        if self.fail:
            return httpx.Response(502, text="bad gateway")
        if method == "sendMessage":
            import json
            self.messages.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
        if method == "sendDocument":
            body = request.content
            marker = b'name="document"; filename="'
            i = body.find(marker)
            filename = None
            if i >= 0:
                j = body.find(b'"', i + len(marker))
                filename = body[i + len(marker):j].decode()
            self.documents.append({"filename": filename})
            return httpx.Response(200, json={"ok": True, "result": {"document": {"file_id": "BQACresume"}}})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 2}})


@pytest.fixture
def bot_api(monkeypatch):
    fake = FakeBotApi()
    monkeypatch.setattr(
        telegram_api, "_make_client",
        lambda cfg, timeout: httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)),
    )
    return fake


@pytest.fixture
def db_path(tmp_path):
    path = _use_tmp_db(tmp_path, "miniapp_form.db")
    _standard_seed()
    return path


@pytest.fixture
def client(db_path):
    return _client(_cfg(db_path))


# ── Права: form_gate, а не delegate_gate (Pitfall 9) ────────────────────────────────────────

def test_draft_get_requires_initdata_401(client):
    resp = client.get("/app/api/reg/draft")
    assert resp.status_code == 401
    assert resp.json() == {"reason": "no_auth"}


def test_draft_get_rejects_cookie_branch_403(db_path):
    cfg = _cfg(db_path)
    cookie_client = _cookie_client(cfg, ADMIN_ID_FOR_COOKIE)
    resp = cookie_client.get("/app/api/reg/draft")
    assert resp.status_code == 403
    assert resp.json() == {"reason": "delegate_gate", "kind": "cookie"}


@pytest.mark.parametrize("user_id", [PENDING_ID, REJECTED_ID, UNREGISTERED_ID])
def test_draft_get_200_for_non_approved_unlike_delegate_gate(client, user_id):
    """Pitfall 9: незарегистрированный/pending/rejected — законный пользователь анкеты."""
    resp = client.get("/app/api/reg/draft", headers=_hdr(user_id))
    assert resp.status_code == 200, resp.text


def test_draft_get_403_when_section_off(client):
    _set("miniapp_section_form", "off")
    resp = client.get("/app/api/reg/draft", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 403
    assert resp.json() == {"reason": "section_off", "section": "form"}


def test_draft_get_no_telegram_id_in_contract(client):
    """В контракте нет параметра telegram_id ни в пути, ни в теле — id только из initData."""
    resp = client.get("/app/api/reg/draft", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 200
    assert "telegram_id" not in resp.json()


# ── GET: kind/exists, спека формы ───────────────────────────────────────────────────────────

def test_draft_get_approved_delegate_is_edit_kind(client):
    resp = client.get("/app/api/reg/draft", headers=_hdr(DELEGATE_ID))
    body = resp.json()
    assert body["kind"] == "edit"
    assert body["exists"] is False  # черновика ещё не заводилось


def test_edit_review_seeds_answers_from_users_row_without_draft(client):
    """UAT 21-12 находка 4 / БАГ: approved-делегат без строки `reg_drafts` открывает обзор
    «Изменить анкету» — сервер обязан подставить текущие ответы из `users` (тем же приёмом,
    что чат-recall `reg_engine.prior_answers_for`/`STEP_TO_COLUMN`), а не отдавать пустые
    поля. `exists` остаётся False (черновика физически нет) — но `steps[].value` не пуст."""
    _fill(
        DELEGATE_ID, age=25, education_status="Нет, не получал(а) образование",
        source=reg_options.SOURCE_NOT_ASKED,
    )
    resp = client.get("/app/api/reg/draft", headers=_hdr(DELEGATE_ID))
    body = resp.json()
    assert body["kind"] == "edit"
    assert body["exists"] is False
    for key, expected in (
        ("age", 25),
        ("education_status", "Нет, не получал(а) образование"),
        ("source", reg_options.SOURCE_NOT_ASKED),
    ):
        step = next(s for s in body["steps"] if s["key"] == key)
        assert step["value"] == expected, f"{key}: {step}"
        assert step["value_source"] == "answer", f"{key}: {step}"


def test_draft_get_unregistered_newcomer_is_new_kind_no_prior(client):
    resp = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID))
    body = resp.json()
    assert body["kind"] == "new"
    assert body["prior_badge_text"] is None
    for step in body["steps"]:
        assert step["prior"] is None
        assert step["value_source"] != "prior"


# ── Прогресс мастера «N из M» (UAT 21-12 находка 2) ──────────────────────────────────────────

def test_draft_get_exposes_progress_text_template_when_toggle_on(client):
    """Подпись прогресс-бара мастера — из реестра (reg_form_progress_text), не литерал JS
    (D-25). `{step}`/`{total}` подставляет фронт (номер шага меняется без похода на сервер,
    тем же приёмом `.replace`, что reg_resume_continue_label в чате бота)."""
    _set("reg_show_progress", "on")
    resp = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID))
    body = resp.json()
    assert body["show_progress"] is True
    assert body["progress_text"] == "Шаг {step} из {total}"


def test_draft_get_progress_text_absent_when_toggle_off(client):
    resp = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID))
    body = resp.json()
    assert body["show_progress"] is False
    assert body["progress_text"] is None


# ── Подписи экрана мастера (Phase 23.1, UI-REDESIGN-04) ──────────────────────────────────────

def test_draft_get_exposes_wizard_screen_texts(client):
    """Пять подписей экрана мастера приезжают тем же ответом черновика, что и остальные
    тексты — тем же приёмом get_setting_typed, что continue_in_chat_text."""
    resp = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID))
    body = resp.json()
    assert body["questions_eyebrow"] == "Вопросы анкеты"
    assert body["more_questions_text"] == "Впереди ещё вопросов: {n}"
    assert body["draft_saved_text"] == "Черновик сохранён"
    assert body["next_cta_text"] == "Дальше"
    assert body["back_cta_text"] == "Назад"


def test_continue_in_chat_and_profile_edit_defaults_have_no_emoji(client):
    """D-04: эмодзи-иконки убираем — кнопки и так рисуют icon("message-circle")/
    icon("pen-line"), эмодзи в подписи дублировал бы иконку."""
    from domain.settings.schema import SETTINGS_SCHEMA

    resp = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID))
    body = resp.json()
    assert body["continue_in_chat_text"] == "Продолжить в чате"
    assert "💬" not in body["continue_in_chat_text"]
    assert "✏️" not in SETTINGS_SCHEMA["reg_form_profile_edit_cta_text"]["default"]


# ── Регистрация закрыта (D-11) ──────────────────────────────────────────────────────────────

def test_new_draft_closed_when_city_disabled(client):
    _set("event_city_enabled", "on")
    _set("city_enabled__spb", "off")
    # Quick 260904-3vm: черновик заводится ЭТИМ делегатом через приложение — active_surface
    # должен быть 'app', иначе PATCH ловит 409 held_by_bot раньше, чем 403 registration_closed.
    _seed_draft(UNREGISTERED_ID, kind="new", event_city="spb", source="miniapp")
    resp = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID))
    body = resp.json()
    assert body["closed"] is True
    assert body["closed_text"]

    patch_resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID),
        json={"version": 0, "answers": {"age": "25"}},
    )
    assert patch_resp.status_code == 403
    assert patch_resp.json()["reason"] == "registration_closed"


def test_edit_of_approved_works_even_when_city_closed(client):
    _fill(DELEGATE_ID, event_city="spb")
    _set("event_city_enabled", "on")
    _set("city_enabled__spb", "off")
    resp = client.get("/app/api/reg/draft", headers=_hdr(DELEGATE_ID))
    body = resp.json()
    assert body["kind"] == "edit"
    assert body["closed"] is False

    patch_resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
        json={"version": 0, "answers": {"age": "25"}},
    )
    assert patch_resp.status_code == 200, patch_resp.text


# ── PATCH: allowlist, ошибки, паритет с ботом ────────────────────────────────────────────────

def test_patch_unknown_column_is_bad_field_and_writes_nothing(client):
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
        json={"version": 0, "answers": {"not_a_real_column": "x"}},
    )
    assert resp.status_code == 400
    assert resp.json() == {"reason": "bad_field", "field": "not_a_real_column"}
    assert _draft_row(DELEGATE_ID) is None


def test_patch_invalid_format_matches_bot_error_text(client):
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
        json={"version": 0, "answers": {"age": "abc"}},
    )
    assert resp.status_code == 400
    assert resp.json() == {"reason": "invalid", "errors": {"age": AGE_ERROR}}
    # Сверка с golden-таблицей паритета бота, не с константой в этом файле.
    golden = next(e for e in VALIDATION_GOLDEN if e["step"] == "age" and e["raw"] == "abc")
    assert resp.json()["errors"]["age"] == golden["error"]


def test_patch_bumps_version_and_activity(client):
    before = client.get("/app/api/reg/draft", headers=_hdr(DELEGATE_ID)).json()
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
        json={"version": before["version"], "answers": {"age": "25"}},
    )
    assert resp.status_code == 200, resp.text
    after = resp.json()
    assert after["version"] > before["version"]
    row = _draft_row(DELEGATE_ID)
    assert row["updated_at"]


def test_patch_resume_text_wrapper_advances_step(client):
    """UAT 21-12 находка 5 / БАГ: шаг «Резюме» рисует дропзону (`miniapp/static/js/form.js::
    fileControl`), текстовый ответ уходит `onChange({text: ...})` — та же обёртка, что
    `{"other": ...}` для choice-шагов с "Другое" (Pitfall 10), только под другим ключом.
    `_unwrap_other` её не знал -> `reg_engine.validate_answer("resume", {"text": ...})` падал
    на `.strip()` словаря -> PATCH 500 -> мастер не продвигался."""
    _set("reg_q_resume", "on")
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
        json={"version": 0, "answers": {"resume": {"text": "Тестовое резюме UAT 21-12"}}},
    )
    assert resp.status_code == 200, resp.text
    row = _draft_row(DELEGATE_ID)
    # Quick 260904-aup (D6): STEP_TO_COLUMN["resume"] теперь "resume_text" (была мёртвая
    # идентити-запись "resume" — такой колонки в `users` нет, ответ пропадал на финализации).
    assert row["answers"]["resume_text"] == "Тестовое резюме UAT 21-12"


def test_patch_stale_version_saves_field_and_reports_conflicts(client):
    # Клиент рисует форму на version=0. Пока он печатал, "бот" (чат) поменял тот же phone.
    _set("reg_q_phone", "on")  # выключен по умолчанию — этому тесту нужен шаг в спеке формы
    r1 = client.patch(
        "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
        json={"version": 0, "answers": {"phone": "+79990000001"}},
    )
    assert r1.status_code == 200, r1.text
    base_version = r1.json()["version"]  # клиент запомнил этот version

    _seed_draft(DELEGATE_ID, kind="edit", patch={"phone": "+79990000002"}, source="bot")

    r2 = client.patch(
        "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
        json={"version": base_version, "answers": {"phone": "+79995551122"}},
    )
    assert r2.status_code == 200, r2.text
    body = r2.json()
    assert "phone" in body["conflicts"]
    phone_step = next(s for s in body["steps"] if s["key"] == "phone")
    assert phone_step["value"] == "+79995551122"  # patch всегда побеждает


def test_patch_bad_format_writes_nothing(client):
    before = _draft_row(DELEGATE_ID)
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
        json={"version": 0, "answers": {"age": "abc"}},
    )
    assert resp.status_code == 400
    assert _draft_row(DELEGATE_ID) == before


# ── Префилл возвращенца (D-07) ──────────────────────────────────────────────────────────────

def test_returning_delegate_gets_prior_prefill(client):
    _fill(REJECTED_ID, age=25)
    resp = client.get("/app/api/reg/draft", headers=_hdr(REJECTED_ID))
    body = resp.json()
    assert body["kind"] == "new"
    assert body["prior_badge_text"]
    age_step = next(s for s in body["steps"] if s["key"] == "age")
    assert age_step["value_source"] == "prior"
    assert age_step["prior"] == {"value": 25, "display": "25"}
    assert age_step["value"] == 25


def test_prior_not_persisted_until_patch_confirms(client):
    _fill(REJECTED_ID, age=25)
    client.get("/app/api/reg/draft", headers=_hdr(REJECTED_ID))
    assert _draft_row(REJECTED_ID) is None  # GET ничего не пишет

    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(REJECTED_ID),
        json={"version": 0, "answers": {"age": "25"}},
    )
    assert resp.status_code == 200, resp.text
    row = _draft_row(REJECTED_ID)
    assert row["answers"]["age"] == 25
    age_step = next(s for s in resp.json()["steps"] if s["key"] == "age")
    assert age_step["value_source"] == "answer"


def test_resume_prior_is_flag_only_no_raw_value_leaks(client):
    _set("reg_q_resume", "on")  # выключен по умолчанию — этому тесту нужен шаг в спеке формы
    _fill(REJECTED_ID, resume_text="Секретный текст моего старого резюме")
    resp = client.get("/app/api/reg/draft", headers=_hdr(REJECTED_ID))
    assert resp.status_code == 200
    assert "Секретный текст" not in resp.text
    resume_step = next(s for s in resp.json()["steps"] if s["key"] == "resume")
    # Квик 260912-l53 (задача 3, deviation Rule 1 — см. SUMMARY): мёртвый ключ has_prior_resume
    # убран из контракта. Для ЭТОГО сценария (REJECTED_ID, kind=new) замена — value_source по
    # набору колонок шага — ничего не показывает: `prior_answers_for` намеренно исключает шаг
    # "resume" (Pitfall 3), а `ctx["answers"]` для kind=new пуст, поэтому value_source остаётся
    # None байт-в-байт, как и ДО этого квика (`has_prior_resume` был отдельным сигналом,
    # читавшим `user_row` напрямую, в обход value_source). Проверка не ослаблена: по-прежнему
    # ловит утечку сырого текста резюме и теперь дополнительно ловит воскрешение мёртвого ключа.
    assert "has_prior_resume" not in resume_step
    assert resume_step["value_source"] is None
    assert resume_step["prior"] is None


# ── Согласия ─────────────────────────────────────────────────────────────────────────────────

def test_consent_post_is_idempotent(client):
    r1 = client.post("/app/api/reg/consent/personal_data", headers=_hdr(DELEGATE_ID))
    assert r1.status_code == 200
    assert r1.json() == {"ok": True, "key": "personal_data"}
    r2 = client.post("/app/api/reg/consent/personal_data", headers=_hdr(DELEGATE_ID))
    assert r2.status_code == 200
    rows = _run(bot_db.get_user_consents(DELEGATE_ID))
    assert rows == ["personal_data"]  # не задвоилось


def test_consent_post_unknown_key_400(client):
    resp = client.post("/app/api/reg/consent/bogus", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 400
    assert resp.json() == {"reason": "bad_key"}


def test_draft_get_skips_already_signed_current_version_consent(client):
    """UAT 21-12 находка 1 / БАГ: мастер переспрашивал согласие на КАЖДОЕ открытие, даже
    секунды после подписи в чате той же сессией (`user_consents` уже содержит свежую запись
    текущей редакции). Ожидание: уже подписанная ТЕКУЩЕЙ редакцией согласие-экран не
    показывается повторно (тот же фильтр версий, что `services.registration.consent.outstanding_consents`
    у гейта пересогласия — вторая копия не заводится)."""
    _set("consent_enabled", "on")
    resp = client.get("/app/api/reg/draft", headers=_hdr(DELEGATE_ID))
    body = resp.json()
    assert "consent:personal_data" in body["pre"]  # ещё не подписано — экран нужен

    client.post("/app/api/reg/consent/personal_data", headers=_hdr(DELEGATE_ID))
    resp2 = client.get("/app/api/reg/draft", headers=_hdr(DELEGATE_ID))
    body2 = resp2.json()
    assert "consent:personal_data" not in body2["pre"]
    assert not any(item["type"] == "consent" for item in body2["pre_items"])


def test_draft_get_reshows_consent_signed_with_outdated_version(client):
    """Подпись СТАРОЙ редакции согласия не гасит экран — владелец поднял `consent_version`,
    делегат обязан подтвердить заново (паритет с гейтом пересогласия `outstanding_consents`)."""
    _set("consent_enabled", "on")
    client.post("/app/api/reg/consent/personal_data", headers=_hdr(DELEGATE_ID))
    _set("consent_version", "2")  # новая редакция после подписи -> старая подпись устарела

    resp = client.get("/app/api/reg/draft", headers=_hdr(DELEGATE_ID))
    body = resp.json()
    assert "consent:personal_data" in body["pre"]
    assert any(item["type"] == "consent" for item in body["pre_items"])


# ── submit: гейт согласий, claim, финал ─────────────────────────────────────────────────────

def test_submit_without_required_consents_409(client):
    _set("consent_enabled", "on")
    _seed_draft(DELEGATE_ID, kind="edit", patch={"age": 25})
    resp = client.post("/app/api/reg/draft/submit", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 409
    body = resp.json()
    assert body["reason"] == "consent_required"
    assert "personal_data" in body["keys"]


def test_submit_already_submitting_409_no_second_write(client, bot_api):
    _seed_draft(DELEGATE_ID, kind="edit", patch={"age": 25})
    claimed = _run(bot_db.claim_reg_draft(DELEGATE_ID))
    assert claimed is not None  # симулируем «уже отправляется» (чат отправляет прямо сейчас)

    resp = client.post("/app/api/reg/draft/submit", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 409
    assert resp.json() == {"reason": "already_submitting"}
    assert _outbox_rows("reg_edited") == []
    assert _outbox_rows("reg_finalized") == []


def test_submit_edit_success_queues_one_event_and_replies(client, bot_api):
    _seed_draft(DELEGATE_ID, kind="edit", patch={"phone": "+79997776655"})
    resp = client.post("/app/api/reg/draft/submit", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "edit"
    assert body["heading"]

    assert len(_outbox_rows("reg_edited")) == 1
    assert _outbox_rows("reg_finalized") == []
    assert _draft_row(DELEGATE_ID) is None  # claim -> finalize -> delete
    user = _run(bot_db.get_user(DELEGATE_ID))
    assert user["phone"] == "+79997776655"
    assert len(bot_api.messages) == 1  # мгновенный ответ в чат


def test_submit_no_draft_at_all_409_no_draft(client, bot_api):
    """UAT round 2, находка 1: approved-делегат БЕЗ строки `reg_drafts` жмёт «Отправить
    изменения» напрямую (обзор ничего не PATCH-ил) — раньше сервер путал это с
    `already_submitting` (гонка с чатом), хотя черновика вообще не существует."""
    assert _draft_row(DELEGATE_ID) is None
    resp = client.post("/app/api/reg/draft/submit", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 409
    body = resp.json()
    assert body["reason"] == "no_draft"
    assert body["text"]
    assert _outbox_rows("reg_edited") == []
    assert _outbox_rows("reg_finalized") == []


def test_edit_approved_without_prior_draft_patch_then_submit_succeeds(client, bot_api):
    """UAT round 2, находка 1: тот же approved-делегат без черновика, но правка ПРОШЛА через
    `PATCH /app/api/reg/draft` (то, что теперь делает `submitChanges()` обзора правки перед
    отправкой) — черновик материализуется, `submit` его находит, `users`/история/статус
    обновляются как в обычной правке."""
    assert _draft_row(DELEGATE_ID) is None
    patch_resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
        json={"version": 0, "answers": {"phone": "+79997776655"}},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    assert _draft_row(DELEGATE_ID) is not None

    resp = client.post("/app/api/reg/draft/submit", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "edit"
    assert body["status"] == "approved"

    user = _run(bot_db.get_user(DELEGATE_ID))
    assert user["phone"] == "+79997776655"
    assert user["status"] == "approved"
    history = _run(bot_db.get_answer_history(DELEGATE_ID))
    assert len(history) == 1
    assert any(c["column"] == "phone" for c in history[0]["changes"])
    assert _draft_row(DELEGATE_ID) is None  # claim -> finalize -> delete


def test_submit_new_success_creates_user_and_queues_reg_finalized(client, bot_api):
    _seed_draft(UNREGISTERED_ID, kind="new", patch={"age": 22, "full_name": "Иван Иванов"})
    resp = client.post("/app/api/reg/draft/submit", headers=_hdr(UNREGISTERED_ID))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "new"
    assert body["heading"]
    assert body["body"]

    assert len(_outbox_rows("reg_finalized")) == 1
    user = _run(bot_db.get_user(UNREGISTERED_ID))
    assert user is not None
    assert user["age"] == 22


# ── Резюме: POST /app/api/uploads?target=resume ─────────────────────────────────────────────

def _upload_resume(client, user_id, data: bytes, *, name="resume.pdf", ctype="application/pdf"):
    return client.post(
        "/app/api/uploads?target=resume", files={"file": (name, data, ctype)}, headers=_hdr(user_id),
    )


def test_resume_upload_pdf_accepted_and_queued(client, bot_api):
    _seed_draft(DELEGATE_ID, kind="edit")
    resp = _upload_resume(client, DELEGATE_ID, b"%PDF-1.4 fake")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["file_id"] == "BQACresume"
    row = _draft_row(DELEGATE_ID)
    assert row["answers"]["resume_file_id"] == "BQACresume"
    assert row["answers"]["resume_file_name"] == "resume.pdf"
    assert len(_outbox_rows("reg_resume_upload")) == 1
    assert bot_api.documents[0]["filename"] == "resume.pdf"


def test_resume_upload_wrong_type_rejected(client, bot_api):
    _seed_draft(DELEGATE_ID, kind="edit")
    resp = _upload_resume(client, DELEGATE_ID, b"plain text", name="resume.txt", ctype="text/plain")
    assert resp.status_code == 400
    assert resp.json()["reason"] == "bad_type"
    assert resp.json()["text"]
    assert bot_api.documents == []


def test_resume_upload_too_large_rejected(client, bot_api):
    _seed_draft(DELEGATE_ID, kind="edit")
    big = b"x" * (11 * 1024 * 1024)  # > 10 МБ (лимит резюме, не общий потолок сервиса)
    resp = _upload_resume(client, DELEGATE_ID, big)
    assert resp.status_code == 413
    assert resp.json()["reason"] == "too_large"


def test_resume_upload_without_draft_404(client, bot_api):
    # DELEGATE_ID проходит upload_actor напрямую (одобрен), но ещё не открывал форму правки —
    # черновика нет; PENDING_ID для этого не годится: без черновика его отсекает сам upload_actor.
    resp = _upload_resume(client, DELEGATE_ID, b"%PDF-1.4 fake")
    assert resp.status_code == 404
    assert resp.json() == {"reason": "no_draft"}


def test_resume_upload_denied_for_pending_without_draft(client, bot_api):
    """`upload_actor` третья ветка требует ЖИВОЙ черновик — без него pending получает
    обычный `delegate_gate`, а не «404 no_draft» (тот приходит уже ПОСЛЕ актора)."""
    resp = _upload_resume(client, PENDING_ID, b"%PDF-1.4 fake")
    assert resp.status_code == 403
    assert resp.json() == {"reason": "delegate_gate", "kind": "pending"}


def test_resume_upload_allowed_for_unregistered_with_draft(client, bot_api):
    """Актор `upload_actor` — третья ветка: unregistered/pending/rejected + живой черновик."""
    _seed_draft(UNREGISTERED_ID, kind="new")
    resp = _upload_resume(client, UNREGISTERED_ID, b"%PDF-1.4 fake")
    assert resp.status_code == 200, resp.text


# ── Тело > 1 МиБ ─────────────────────────────────────────────────────────────────────────────

def test_patch_body_over_1mib_413(client):
    huge_answer = "x" * (2 * 1024 * 1024)
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
        json={"version": 0, "answers": {"comments": huge_answer}},
    )
    assert resp.status_code == 413


# ── Логи: только telegram_id/step/version/коды, никогда ответы ──────────────────────────────

def test_patch_does_not_log_answer_values(client, caplog):
    import logging
    with caplog.at_level(logging.INFO):
        client.patch(
            "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
            json={"version": 0, "answers": {"comments": "секретный текст ответа делегата"}},
        )
    assert "секретный текст ответа делегата" not in caplog.text

# ── Развилки город/трек: PATCH через движок (gap closure, D-01/FORM-SYNC-02) ────────────────
# Выбор города и формата участия в мастере приложения идёт теми же валидаторами и тем же
# `resolve_track`, что тап по кнопке развилки в боте; варианты пикера — из ответа сервера
# (те же города и те же подписи, что у клавиатур бота); deep-link/edit приоритетны (409).

def test_pre_items_city_fork_carries_field_and_server_options(client):
    import domain.cities as cities

    _set("event_city_enabled", "on")
    body = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID)).json()
    assert "city_fork" in body["pre"]
    item = next(i for i in body["pre_items"] if i["type"] == "city_fork")
    assert item["field"] == "event_city"
    assert item["text"]
    assert item["value"] is None
    assert [o["code"] for o in item["options"]] == ["msk", "spb", "tyumen"]
    for opt in item["options"]:
        assert opt["label"]
        assert opt["label"] == asyncio.run(cities.city_label(opt["code"]))


def test_pre_items_party_fork_options_match_bot_keyboard(client):
    import handlers.registration as reg

    _set("party_enabled", "on")
    _set("party_fork_question", "on")
    body = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID)).json()
    assert "party_fork" in body["pre"]
    item = next(i for i in body["pre_items"] if i["type"] == "party_fork")
    assert item["field"] == "participant_type"
    assert item["text"]
    assert [o["code"] for o in item["options"]] == ["full", "party_overnight", "party_noovernight"]
    kb = reg._party_fork_kb().inline_keyboard
    assert [o["label"] for o in item["options"]] == [btn.text for row in kb for btn in row]
    assert [btn.callback_data for row in kb for btn in row] == [
        "party_pick:full", "party_pick:party_over", "party_pick:party_noover",
    ]


def test_consent_uses_chosen_draft_city_before_user_exists(client):
    from domain.cities import per_city_key

    _set("event_city_enabled", "on")
    _set("consent_enabled", "on")
    _set("consent_pdf_personal_data", "common")
    _set(per_city_key("consent_list", "spb"), "Документ города|local")
    _set(per_city_key("consent_pdf_local", "spb"), "city_pdf")
    _set(per_city_key("consent_version", "spb"), "vSPB")
    headers = _hdr(UNREGISTERED_ID)
    body = client.get("/app/api/reg/draft", headers=headers).json()
    assert body["pre"] == ["city_fork"]
    assert client.post("/app/api/reg/consent/personal_data", headers=headers).status_code == 409
    response = client.patch("/app/api/reg/draft", headers=headers, json={"version": 0, "event_city": "spb"})
    assert response.status_code == 200, response.text
    item = response.json()["pre_items"][0]
    assert (item["key"], item["pdf_file_id"]) == ("local", "city_pdf")
    assert client.post("/app/api/reg/consent/personal_data", headers=headers).status_code == 400
    assert client.post("/app/api/reg/consent/local", headers=headers).status_code == 200
    assert _run(bot_db.get_user_consent_versions(UNREGISTERED_ID)) == [("local", "vSPB [spb]")]
    assert "consent:local" not in client.get("/app/api/reg/draft", headers=headers).json()["pre"]


def test_only_open_city_uses_own_pdf_even_before_first_patch(client):
    from domain.cities import city_codes, per_city_key

    _set("event_city_enabled", "on")
    for code in city_codes():
        _set(f"city_enabled__{code}", "on" if code == "spb" else "off")
    _set(per_city_key("consent_enabled", "spb"), "on")
    _set(per_city_key("consent_pdf_personal_data", "spb"), "local_pdf")
    _run(bot_db.record_user_consent(UNREGISTERED_ID, "personal_data"))
    headers = _hdr(UNREGISTERED_ID)
    body = client.get("/app/api/reg/draft", headers=headers).json()
    assert body["pre_items"][0]["pdf_file_id"] == "local_pdf"
    assert client.post("/app/api/reg/consent/personal_data", headers=headers).status_code == 200
    assert "consent:personal_data" not in client.get("/app/api/reg/draft", headers=headers).json()["pre"]


def test_patch_city_choice_persists_and_hides_fork(client):
    _set("event_city_enabled", "on")
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID),
        json={"version": 0, "event_city": "spb"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "city_fork" not in body["pre"]
    assert body["kind"] == "new"
    row = _draft_row(UNREGISTERED_ID)
    assert row["event_city"] == "spb"
    assert row["updated_by"] == "miniapp"


def test_patch_city_choice_invalid_and_closed_match_bot_texts(client):
    import domain.regform.engine as reg_engine

    assert reg_engine.CITY_CHOICE_INVALID_TEXT == "Некорректный выбор."
    assert reg_engine.CITY_CLOSED_TEXT == "Регистрация на этот город закрыта."
    _set("event_city_enabled", "on")
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID),
        json={"version": 0, "event_city": "xxx"},
    )
    assert resp.status_code == 400
    assert resp.json() == {"reason": "invalid", "errors": {"event_city": reg_engine.CITY_CHOICE_INVALID_TEXT}}

    _set("city_enabled__spb", "off")
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID),
        json={"version": 0, "event_city": "spb"},
    )
    assert resp.status_code == 400
    assert resp.json()["errors"]["event_city"] == reg_engine.CITY_CLOSED_TEXT
    assert _draft_row(UNREGISTERED_ID) is None


def test_patch_empty_city_and_track_ask_to_choose(client):
    """Приёмка 10.10: «Дальше» без выбора города отвечал «Некорректный выбор.» — человеку
    непонятно, что делать. Пустой выбор — просьба выбрать, а не «некорректно»."""
    import domain.regform.engine as reg_engine

    _set("event_city_enabled", "on")
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID),
        json={"version": 0, "event_city": ""},
    )
    assert resp.status_code == 400
    assert resp.json()["errors"]["event_city"] == reg_engine.CITY_CHOICE_EMPTY_TEXT == "Выбери город."

    _set("party_enabled", "on")
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID + 7),
        json={"version": 0, "participant_type": ""},
    )
    assert resp.status_code == 400
    assert resp.json()["errors"]["participant_type"] == reg_engine.TRACK_CHOICE_EMPTY_TEXT
    assert _draft_row(UNREGISTERED_ID) is None


def test_empty_choice_texts_have_english():
    import domain.regform.engine as reg_engine
    from services.i18n import i18n_form_manual

    for text in (reg_engine.CITY_CHOICE_EMPTY_TEXT, reg_engine.TRACK_CHOICE_EMPTY_TEXT):
        assert text in i18n_form_manual._ENGINE_DYNAMIC_EN, text


def test_patch_city_when_already_set_409_deeplink_wins(client):
    _set("event_city_enabled", "on")
    # Quick 260904-3vm: тем же приёмом — черновик "принадлежит" приложению, иначе PATCH
    # отбивается 409 held_by_bot раньше, чем 409 already_set.
    _seed_draft(UNREGISTERED_ID, event_city="msk", source="miniapp")
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID),
        json={"version": 0, "event_city": "spb"},
    )
    assert resp.status_code == 409
    assert resp.json() == {"reason": "already_set", "field": "event_city"}
    assert _draft_row(UNREGISTERED_ID)["event_city"] == "msk"


def test_patch_track_choice_resolves_like_bot(client):
    import domain.regform.engine as reg_engine

    _set("party_enabled", "on")
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID),
        json={"version": 0, "participant_type": "party_overnight"},
    )
    assert resp.status_code == 200, resp.text
    assert "party_fork" not in resp.json()["pre"]
    assert _draft_row(UNREGISTERED_ID)["participant_type"] == "party_overnight"

    # Правило `_resolve_track` шаг 2: глобальный «short» перебивает выбор «Полная регистрация».
    _set("registration_mode", "short")
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(REJECTED_ID),
        json={"version": 0, "participant_type": "full"},
    )
    assert resp.status_code == 200, resp.text
    assert _draft_row(REJECTED_ID)["participant_type"] == "short"

    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID + 7),
        json={"version": 0, "participant_type": "bogus"},
    )
    assert resp.status_code == 400
    assert resp.json()["errors"]["participant_type"] == reg_engine.CITY_CHOICE_INVALID_TEXT

    _set("party_enabled", "off")
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID + 7),
        json={"version": 0, "participant_type": "party_noovernight"},
    )
    assert resp.status_code == 400
    assert resp.json()["errors"]["participant_type"] == reg_engine.PARTY_CLOSED_TEXT
    assert reg_engine.PARTY_CLOSED_TEXT == "Регистрация на вечеринку уже закрыта."
    assert _draft_row(UNREGISTERED_ID + 7) is None


def test_patch_pre_choice_for_edit_kind_409(client):
    for field, value in (("event_city", "spb"), ("participant_type", "full")):
        resp = client.patch(
            "/app/api/reg/draft", headers=_hdr(DELEGATE_ID),
            json={"version": 0, field: value},
        )
        assert resp.status_code == 409, resp.text
        assert resp.json() == {"reason": "already_set", "field": field}


def test_patch_pre_choice_and_answer_in_one_body(client):
    _set("event_city_enabled", "on")
    # Атомарно: ошибка в ответе — город тоже не записан (ошибки собираются до upsert).
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID),
        json={"version": 0, "event_city": "spb", "answers": {"age": "abc"}},
    )
    assert resp.status_code == 400
    assert resp.json()["reason"] == "invalid"
    assert "age" in resp.json()["errors"]
    assert _draft_row(UNREGISTERED_ID) is None

    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID),
        json={"version": 0, "event_city": "spb", "answers": {"age": "25"}},
    )
    assert resp.status_code == 200, resp.text
    row = _draft_row(UNREGISTERED_ID)
    assert row["event_city"] == "spb"
    assert row["answers"]["age"] == 25


def test_engine_aliases_are_same_objects():
    from pathlib import Path

    import handlers.registration as reg
    import domain.regform.engine as reg_engine

    assert reg._resolve_track is reg_engine.resolve_track
    assert reg._PARTY_TAG_MAP is reg_engine.PARTY_TAG_MAP
    src = (REPO_ROOT / "handlers" / "reg" / "reg_flow.py").read_text(encoding="utf-8")
    for literal in ("Некорректный выбор.", "Регистрация на этот город закрыта.",
                    "Регистрация на вечеринку уже закрыта."):
        assert literal not in src, literal
    for name in ("CITY_CHOICE_INVALID_TEXT", "CITY_CLOSED_TEXT", "PARTY_CLOSED_TEXT"):
        assert name in src, name


def test_form_spec_hides_party_fork_when_track_known(db_path):
    import domain.regform.engine as reg_engine

    _set("party_enabled", "on")
    _set("party_fork_question", "on")
    spec = asyncio.run(reg_engine.form_spec({}, "party_overnight", None))
    assert "party_fork" not in spec["pre"]
    spec = asyncio.run(reg_engine.form_spec({}, None, None))
    assert "party_fork" in spec["pre"]


# ── D-27: возвращенец видит развилки города/трека так же, как бот, с предзаполнением ────────
# (владелец, 02.09) — `is_registered=bool(prior)` больше не прячет развилку; см. domain/regform/engine.py
# `form_spec` и `miniapp/routers/form.py::_load_context`/`_pre_items`.

def test_pre_items_preselect_prior_value_for_returning_delegate(client):
    _set("event_city_enabled", "on")
    _set("party_enabled", "on")
    _set("party_fork_question", "on")
    _fill(REJECTED_ID, event_city="spb", participant_type="party_overnight")

    body = client.get("/app/api/reg/draft", headers=_hdr(REJECTED_ID)).json()
    assert "city_fork" in body["pre"]
    assert "party_fork" in body["pre"]
    city_item = next(i for i in body["pre_items"] if i["type"] == "city_fork")
    party_item = next(i for i in body["pre_items"] if i["type"] == "party_fork")
    assert city_item["value"] == "spb"
    assert party_item["value"] == "party_overnight"


def test_pre_items_no_fork_for_returning_delegate_when_module_off(client):
    _fill(REJECTED_ID, event_city="spb", participant_type="party_overnight")
    body = client.get("/app/api/reg/draft", headers=_hdr(REJECTED_ID)).json()
    assert "city_fork" not in body["pre"]
    assert "party_fork" not in body["pre"]
    assert body["pre_items"] == [] or all(i["type"] not in ("city_fork", "party_fork") for i in body["pre_items"])


# ── Живой баг владельца (03.09): GET short-трека раньше отдавал все 43 шага ────────────────
# `reg_engine.form_spec` игнорировал аргумент `participant_type` -- `ctx["answers"]` черновика
# Mini App вообще не содержит ключа `participant_type` (он едет отдельным аргументом, см.
# `_load_context`), поэтому движок тихо считал каждого веб-делегата full-треком.

def test_draft_get_short_track_returns_only_short_steps_and_progress_total(client):
    _set("reg_q_age__short", "on")
    _set("reg_q_vk__short", "on")
    _run(bot_db.upsert_reg_draft(
        UNREGISTERED_ID, kind="new", participant_type="short",
        step=None, patch={}, source="miniapp",
    ))

    resp = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID))
    body = resp.json()
    step_keys = [s["key"] for s in body["steps"]]
    # Приёмка 16.09 (п.1): первым шагом мастера идёт ФИО — в чате его спрашивает
    # `_ask_full_name` до движка шагов, у приложения такого «до» нет.
    assert step_keys == ["full_name", "age", "vk"]
    assert body["progress"]["total"] == 3
    assert body["progress"]["total"] < 43


def test_patch_city_choice_accepted_for_returning_delegate_not_already_set(client):
    """D-27: у возвращенца (kind='new', есть прошлая заявка) прошлый город НЕ переносится в
    `ctx["event_city"]` (это решало бы за него, как rereg_start бота никогда не делает) — PATCH
    новой развилки принимается, а не 409 already_set."""
    _set("event_city_enabled", "on")
    _fill(REJECTED_ID, event_city="spb")

    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(REJECTED_ID),
        json={"version": 0, "event_city": "msk"},
    )
    assert resp.status_code == 200, resp.text
    assert _draft_row(REJECTED_ID)["event_city"] == "msk"


# ── Метка кампании (quick 260906-4rg): веб не спрашивает «Источник» у делегата с меткой ──────
# Бот пропускает шаг "source" когда `_source_from_tag` есть в answers (domain/regform/engine.py:348).
# Веб собирал answers только из draft["answers"]/users, маркер туда не попадал -- делегат с
# меткой (`src_*`) видел вопрос, ответ на который у бота уже есть. Швом чинится
# `miniapp/routers/form.py::_load_context`, один и тот же для GET (form_spec) и PATCH
# (enabled_now), поэтому проверяем оба маршрута.

def test_source_step_hidden_when_draft_meta_marks_campaign_tag(client):
    _seed_draft(
        UNREGISTERED_ID, kind="new",
        meta_patch={"source_from_tag": True, "source": "src_vk"},
    )
    resp = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID))
    body = resp.json()
    assert "source" not in [s["key"] for s in body["steps"]]


def test_source_step_shown_without_campaign_tag_control(client):
    """Контроль к предыдущему тесту: тот же черновик, но без `meta.source_from_tag` -- шаг
    "Источник" виден как раньше. Без этого теста предыдущий ничего не доказывает (шаг мог
    отсутствовать по другой причине)."""
    _seed_draft(UNREGISTERED_ID, kind="new")
    resp = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID))
    body = resp.json()
    assert "source" in [s["key"] for s in body["steps"]]


def test_source_step_hidden_even_when_answered_manually_if_tag_present(client):
    """Метка кампании приоритетнее ручного ответа: делегат успел ответить на "Источник"
    руками (`answers.source` уже заполнен), но `meta.source_from_tag` тоже стоит -- шаг всё
    равно скрыт, как у бота."""
    _seed_draft(
        UNREGISTERED_ID, kind="new",
        patch={"source": "Друзья"},
        meta_patch={"source_from_tag": True, "source": "src_vk"},
    )
    resp = client.get("/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID))
    body = resp.json()
    assert "source" not in [s["key"] for s in body["steps"]]


def test_patch_keeps_source_step_hidden_and_does_not_persist_marker(client):
    """PATCH любого поля помеченного делегата: шаг "Источник" по-прежнему отсутствует в ответе,
    а маркер `_source_from_tag` -- контекст запроса, а не данные -- в `reg_drafts.answers` не
    попадает (даже случайно, через `delta`)."""
    version = _seed_draft(
        UNREGISTERED_ID, kind="new", source="miniapp",
        meta_patch={"source_from_tag": True, "source": "src_vk"},
    )
    resp = client.patch(
        "/app/api/reg/draft", headers=_hdr(UNREGISTERED_ID),
        json={"version": version, "answers": {"comments": "тестовый комментарий"}},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "source" not in [s["key"] for s in body["steps"]]
    row = _draft_row(UNREGISTERED_ID)
    assert "_source_from_tag" not in row["answers"]


def test_source_step_hidden_for_edit_of_previously_tagged_delegate(client):
    """Правка уже поданной анкеты (`kind == 'edit'`, строки `reg_drafts` нет вовсе): метка
    кампании прошлого раза живёт в `users.source_from_tag` -- шаг "Источник" скрыт, как уже
    скрыт этот же вопрос в профиле того же делегата (`miniapp/routers/profile.py`)."""
    _fill(DELEGATE_ID, source_from_tag=1)
    assert _draft_row(DELEGATE_ID) is None
    resp = client.get("/app/api/reg/draft", headers=_hdr(DELEGATE_ID))
    body = resp.json()
    assert body["kind"] == "edit"
    assert "source" not in [s["key"] for s in body["steps"]]


def test_source_step_shown_for_returning_delegate_with_past_season_tag(client):
    """Возвращенец без метки в НОВОМ сезоне (`kind == 'new'`, `is_returning`): пометка
    `users.source_from_tag` -- это признак ПРОШЛОЙ анкеты (REJECTED_ID: `status='rejected'`
    => `is_returning=True`, но `kind='new'`, не `'edit'`). Она не должна глушить вопрос в
    новой анкете -- у бота в новой сессии без метки вопрос тоже задаётся."""
    _fill(REJECTED_ID, source_from_tag=1)
    assert _draft_row(REJECTED_ID) is None
    resp = client.get("/app/api/reg/draft", headers=_hdr(REJECTED_ID))
    body = resp.json()
    assert body["kind"] == "new"
    assert "source" in [s["key"] for s in body["steps"]]



def test_submit_auto_rejected_shows_reject_text_no_congrats_no_offer(client, bot_api, monkeypatch):
    """Приёмка 10.10: правило автоотказа отклонило заявку — экран показывает текст отказа из
    журнала, в чат «Заявка принята» не уходит (отказ пришлёт бот), оффера реф-ссылки нет."""
    from miniapp.routers import form as form_router

    async def fake_finalize(*a, **k):
        return {"mode": "new", "status": "rejected", "remoderated": False, "resubmitted": False,
                "auto_rejected": True}

    async def fake_entry(tid):
        return {"reject_texts": '["Пока берём только старшие курсы"]'}

    monkeypatch.setattr(form_router, "finalize_data", fake_finalize)
    monkeypatch.setattr(form_router.db, "get_live_auto_reject_log_entry", fake_entry)
    _set("reg_offer_ref_link", "on")
    _seed_draft(DELEGATE_ID, kind="edit", patch={"age": 25})

    resp = client.post("/app/api/reg/draft/submit", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["heading"] == "Пока берём только старшие курсы"
    assert "ambassador" not in body and "ambassador_link" not in body
    assert bot_api.messages == []


def test_lookup_uses_draft_city_and_keeps_search_global(client):
    import json
    from services.registration.lookup import merge_queue_items

    _set("lookup_city_seeds", json.dumps({
        "spb": {"university": ["ИТМО"]}, "tyu": {"university": ["ТюмГУ"]},
    }))
    _set("reg_form_v2_enabled", "on")
    _set("reg_form_lookup_search", "on")
    for code, name in (("spb", "ИТМО"), ("tyu", "ТюмГУ")):
        _seed_draft(UNREGISTERED_ID, event_city=code, source="miniapp")
        response = client.get("/app/api/reg/suggest", params={"step": "university", "q": "ИТМО"},
                              headers=_hdr(UNREGISTERED_ID))
        assert response.status_code == 200
        assert response.json()["chips"][0] == name
        assert "Университет ИТМО" in [item["canonical"] for item in response.json()["results"]]
    assert not _run(merge_queue_items("university"))


def test_new_lookup_answer_queued_on_submit(client, bot_api):
    from services.registration.lookup import merge_queue_items

    _set("reg_form_v2_enabled", "on")
    _set("reg_form_lookup_search", "on")
    raw = "Новый институт для проверки"
    _seed_draft(UNREGISTERED_ID, source="miniapp", patch={"full_name": "Иван Иванов", "university": raw, "city": "Тюмень"})
    response = client.post("/app/api/reg/draft/submit", headers=_hdr(UNREGISTERED_ID))
    assert response.status_code == 200, response.text
    item, = _run(merge_queue_items("university"))
    assert item["raw_text"] == raw
    assert not _run(merge_queue_items("city"))
