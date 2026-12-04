"""Phase 23 План 04 (APP-TINDER-02, D-04..D-08): API отбора заявок Mini App —
`GET /app/api/applications/next`, `POST /{tid}/approve|reject`, `POST /undo`,
`POST /approve_all`.

Контракт зафиксирован ДО роутера (Wave 0-снимок плана): импорт `miniapp.routers.applications`
на уровне модуля красный, пока задача 2 не создаст файл.

Харнесс — `tests/test_miniapp_routes.py` (тот же процесс/БД, что у `tests/test_miniapp_review.py`).
Bot API (`getUserProfilePhotos` для аватара) мокается целиком — ни один тест не ходит в сеть.
Окно отмены (5с, `services.applications.applications.UNDO_WINDOW_SECONDS`) проверяется прямой записью
просроченного `effects_due_at` в БД, а не `sleep`.
"""
from __future__ import annotations
from tests._paths import REPO_ROOT

import asyncio

import aiosqlite
import httpx
import pytest

from database import db as bot_db

from miniapp import telegram_api

import miniapp.routers.applications  # noqa: F401 — RED до задачи 2 (ModuleNotFoundError)

from tests.test_miniapp_auth import make_init_data
from tests.test_miniapp_routes import (
    _cfg,
    _client,
    _hdr,
    _seed,
    _set,
    _use_tmp_db,
)

REG_MANAGER_ID = 900603        # reg_manager, без привязки к городу (видит все)
BOUND_REG_MANAGER_ID = 900604  # reg_manager, привязан к spb


def _run(coro):
    return asyncio.run(coro)


def _seed_user(tid, **fields):
    """Тот же приём, что `tests/test_applications_service.py::_seed_user` — add_user
    (частичный набор колонок) + отдельный set_user_status."""
    row = {
        "telegram_id": tid,
        "full_name": fields.pop("full_name", f"Delegate {tid}"),
        "registration_date": fields.pop("registration_date", f"2026-01-01 00:00:{tid % 60:02d}"),
    }
    row.update(fields)
    _run(bot_db.add_user(row))
    _run(bot_db.set_user_status(tid, fields.get("status", "pending")))


async def _exec(query, params=()):
    async with bot_db._connect() as conn:
        await conn.execute(query, params)
        await conn.commit()


async def _fetchall(query, params=()):
    async with bot_db._connect() as conn:
        conn.row_factory = aiosqlite.Row
        async with conn.execute(query, params) as cur:
            return [dict(r) for r in await cur.fetchall()]


def _outbox_rows(kind):
    return _run(_fetchall("SELECT * FROM miniapp_outbox WHERE kind = ?", (kind,)))


def _decision_rows(tid):
    return _run(_fetchall(
        "SELECT * FROM application_decisions WHERE telegram_id = ? ORDER BY id", (tid,)
    ))


def _user_status(tid):
    rows = _run(_fetchall("SELECT status FROM users WHERE telegram_id = ?", (tid,)))
    return rows[0]["status"] if rows else None


def _expire(decision_id):
    """Пишет просроченный `effects_due_at` напрямую — без sleep окно уже «истекло»."""
    _run(_exec(
        "UPDATE application_decisions SET effects_due_at = ? WHERE id = ?",
        ("2000-01-01 00:00:00", decision_id),
    ))


class FakeBotApi:
    def __init__(self):
        self.calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        self.calls.append(method)
        if method == "getUserProfilePhotos":
            return httpx.Response(200, json={"ok": True, "result": {"total_count": 0, "photos": []}})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})


@pytest.fixture(autouse=True)
def bot_api(monkeypatch):
    fake = FakeBotApi()
    monkeypatch.setattr(
        telegram_api, "_make_client",
        lambda cfg, timeout: httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)),
    )
    return fake


@pytest.fixture
def client(tmp_path):
    # НЕ _standard_seed() — она сидирует делегата PENDING_ID, который тихо всплыл бы в КАЖДОЙ
    # проверке очереди/remaining этого файла. Сидируем только то, что нужно API заявок.
    db_path = _use_tmp_db(tmp_path, "miniapp_applications.db")
    _seed(
        staff=[(REG_MANAGER_ID, "reg_manager", None), (BOUND_REG_MANAGER_ID, "reg_manager", "spb")],
        settings={"miniapp_enabled": "on", "event_name": "форума YouLead"},
    )
    return _client(_cfg(db_path))


# ── права / раздел ───────────────────────────────────────────────────────────────────────

def test_next_without_moderate_reg_403_no_cap(client):
    # переиспользуем make_init_data напрямую (не только через _hdr) — приём readonly-задачи.
    headers = {"X-Telegram-Init-Data": make_init_data(user_id=900999)}
    resp = client.get("/app/api/applications/next", headers=headers)
    assert resp.status_code == 403
    assert resp.json() == {"reason": "no_cap", "cap": "moderate_reg"}


def test_next_section_off_403(client):
    _set("miniapp_section_applications", "off")
    resp = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID))
    assert resp.status_code == 403
    assert resp.json() == {"reason": "section_off", "section": "applications"}


# ── пустая очередь: три ветки текста ────────────────────────────────────────────────────

def test_next_empty_queue_nothing_at_all(client):
    resp = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID))
    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "empty": True, "remaining": 0, "offset": 0,
        "empty_text": "Заявок на модерации нет.",
    }


def test_next_empty_queue_all_skipped_by_offset(client):
    _seed_user(920001)
    body = client.get(
        "/app/api/applications/next", params={"offset": 5}, headers=_hdr(REG_MANAGER_ID)
    ).json()
    assert body["empty"] is True and body["remaining"] == 1
    assert body["empty_text"] == "Пропущено всё — осталось 1."


def test_next_empty_queue_filtered_by_track(client):
    _seed_user(920002, participant_type="full")
    body = client.get(
        "/app/api/applications/next", params={"track": "short"}, headers=_hdr(REG_MANAGER_ID)
    ).json()
    assert body["empty"] is True and body["remaining"] == 0
    assert body["empty_text"] == "По этому фильтру заявок нет — снимите фильтр."


# ── карточка ─────────────────────────────────────────────────────────────────────────────

def test_next_returns_one_card_oldest_first_with_avatar_and_fields(client):
    import domain.regform.moderation_card as moderation_card
    _seed_user(930001, age="20", full_name="Иван Петров", registration_date="2026-01-01 00:00:01")
    _seed_user(930002, age="21", full_name="Пётр Иванов", registration_date="2026-01-01 00:00:02")
    resp = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "empty" not in body
    assert body["application"]["telegram_id"] == 930001
    assert body["application"]["full_name"] == "Иван Петров"
    assert body["remaining"] == 2 and body["position"] == 1 and body["offset"] == 0
    assert body["avatar"] == {"url": None, "initials": "ИП"}
    assert {"label": moderation_card.CARD_STEPS["age"], "value": "20"} in body["main_fields"]
    assert body["resume"] == {"kind": "none", "warning": False}
    assert body["badges"] == [{"kind": "messenger", "text": "Telegram"}]
    assert body["history"] == []
    assert body["filters"]["reject_templates"][0] == "Анкета заполнена не полностью"


def test_next_resume_file_without_nextcloud_url_uses_token_endpoint(client):
    """Приёмка 17.09 (п.2): файл резюме без успешной загрузки в Nextcloud (`resume_url`
    пуст) — карточка отдаёт безопасную ссылку через существующий токен-эндпоинт файла, НЕ
    сырой `file_id`."""
    _seed_user(930003, resume_file_id="file-abc")
    resp = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID))
    assert resp.status_code == 200, resp.text
    resume = resp.json()["resume"]
    assert resume["kind"] == "file"
    assert resume["url"].startswith("/app/api/file/file-abc?t=")
    assert "file-abc" not in resume["url"].split("?t=")[1]  # токен, не второй раз file_id


def test_next_resume_file_with_nextcloud_url_used_directly(client):
    """Приёмка 17.09 (п.2): загрузка в Nextcloud удалась (`resume_url` есть) — карточка
    отдаёт её как есть, без похода за токен-эндпоинтом."""
    _seed_user(930004, resume_file_id="file-xyz", resume_url="https://cloud.example.com/s/tok/file.pdf")
    resp = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID))
    assert resp.status_code == 200, resp.text
    resume = resp.json()["resume"]
    assert resume == {"kind": "file", "url": "https://cloud.example.com/s/tok/file.pdf", "warning": False}


def test_next_resume_link_kind(client):
    """Приёмка 17.09 (п.2): развилка резюме R2b — делегат дал ссылку, карточка отбора её
    показывает, а не молча падает в «нет резюме»."""
    _seed_user(930005, resume_link="https://example.com/cv")
    resp = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID))
    assert resp.status_code == 200, resp.text
    resume = resp.json()["resume"]
    assert resume == {"kind": "link", "url": "https://example.com/cv", "warning": False}


def test_next_resume_mini_kind(client):
    """Приёмка 19.09 (review-260919, находки №2/№3 «Модерация»): развилка резюме, ветка
    «мини-профиль» — карточка Mini App показывает три подполя, а не «нет резюме»."""
    import domain.regform.moderation_card as moderation_card

    _seed_user(930006, mini_projects="Бот для АЙСЕК", mini_direction="Бэкенд")
    _run(bot_db.update_user_answers(930006, {"resume_type": "mini"}, allowed_columns=["resume_type"]))
    resp = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID))
    assert resp.status_code == 200, resp.text
    resume = resp.json()["resume"]
    assert resume["kind"] == "mini"
    assert resume["warning"] is False
    values = {f["label"]: f["value"] for f in resume["mini"]}
    assert values[moderation_card.CARD_STEPS["mini_projects"]] == "Бот для АЙСЕК"
    assert values[moderation_card.CARD_STEPS["mini_direction"]] == "Бэкенд"


def test_next_resume_warning_when_type_set_but_data_lost(client):
    """`resume_type` задан, но ни один карман не заполнен — карточка сигналит потерю данных,
    а не молчит «резюме не приложено»."""
    _seed_user(930007)
    _run(bot_db.update_user_answers(930007, {"resume_type": "mini"}, allowed_columns=["resume_type"]))
    resp = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID))
    assert resp.status_code == 200, resp.text
    resume = resp.json()["resume"]
    assert resume == {"kind": "none", "warning": True}


# ── история правок: сервер отдаёт готовые подписи, а не сырые коды (23-06, Known Stub 23-05) ──

def test_next_history_carries_labels_and_source_not_raw_columns(client):
    import domain.regform.moderation_card as moderation_card

    _seed_user(931001, age="20", registration_date="2026-01-01 00:00:01")
    _run(bot_db.record_answer_history(
        931001,
        [
            {"column": "age", "old": "20", "new": "21"},
            # маркер повторной подачи (D-10) — уже показан бейджем resubmit, в history не идёт.
            {"column": "status", "old": "rejected", "new": "pending"},
        ],
        "bot",
    ))
    body = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID)).json()
    assert len(body["history"]) == 1
    entry = body["history"][0]
    assert set(entry.keys()) == {"when", "source_label", "changes"}
    assert entry["source_label"] == "в чате"
    assert entry["changes"] == [
        {"label": moderation_card.CARD_STEPS["age"], "old": "20", "new": "21"}
    ]
    # ни один сырой код (имя колонки/источника) не утёк в JSON менеджеру.
    assert "column" not in entry["changes"][0]
    assert "status" not in [c["label"] for c in entry["changes"]]


def test_next_history_entry_with_only_resubmit_marker_is_dropped(client):
    _seed_user(931002, registration_date="2026-01-01 00:00:01")
    _run(bot_db.record_answer_history(
        931002, [{"column": "status", "old": "rejected", "new": "pending"}], "miniapp",
    ))
    body = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID)).json()
    assert body["history"] == []


# ── city_label для «Принять всех N» (D-07, Known Stub 23-05) ─────────────────────────────

def test_next_city_label_absent_when_cities_module_off(client):
    _seed_user(932001, registration_date="2026-01-01 00:00:01")
    body = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID)).json()
    assert body["city_label"] is None


def test_next_city_label_all_cities_for_unbound_manager(client):
    from domain.cities import ALL_CITIES_LABEL

    _set("event_city_enabled", "on")
    _seed_user(932002, registration_date="2026-01-01 00:00:01")
    body = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID)).json()
    assert body["city_label"] == ALL_CITIES_LABEL


def test_next_city_label_matches_bound_manager_city(client):
    from domain.cities import city_label as _city_label_fn

    _set("event_city_enabled", "on")
    _seed_user(932003, event_city="spb", registration_date="2026-01-01 00:00:01")
    body = client.get("/app/api/applications/next", headers=_hdr(BOUND_REG_MANAGER_ID)).json()
    assert body["city_label"] == _run(_city_label_fn("spb"))


def test_next_track_filter_party_only(client):
    _seed_user(940001, participant_type="full", registration_date="2026-01-01 00:00:01")
    _seed_user(940002, participant_type="party_overnight", registration_date="2026-01-01 00:00:02")
    body = client.get(
        "/app/api/applications/next", params={"track": "party"}, headers=_hdr(REG_MANAGER_ID)
    ).json()
    assert body["application"]["telegram_id"] == 940002
    assert body["remaining"] == 1


def test_next_changed_filter_only_edited(client):
    _seed_user(950001, registration_date="2026-01-01 00:00:01")
    _seed_user(950002, registration_date="2026-01-01 00:00:02")
    _run(bot_db.mark_user_edited(950002, "bot"))
    body = client.get(
        "/app/api/applications/next", params={"changed": "1"}, headers=_hdr(REG_MANAGER_ID)
    ).json()
    assert body["application"]["telegram_id"] == 950002
    assert body["remaining"] == 1
    assert any(b["kind"] == "edited" for b in body["badges"])


def test_next_resubmitted_rejected_has_prev_reject_badge_with_reason(client):
    # Quick 260904-liz: делегат отклонён с причиной, подал заново — журнал (application_decisions,
    # прямым INSERT, тот же приём, что _expire) отдаёт причину бейджем в карточке менеджера.
    _seed_user(951001, registration_date="2026-01-01 00:00:01")
    _run(_exec(
        "INSERT INTO application_decisions "
        "(telegram_id, decision, reason, decided_by, decided_at, effects_due_at, effects_sent_at) "
        "VALUES (?, 'rejected', ?, 999, '2026-01-01 00:00:00', '2026-01-01 00:00:00', "
        "'2026-01-01 00:00:00')",
        (951001, "Мало опыта"),
    ))
    body = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID)).json()
    prev_badge = next((b for b in body["badges"] if b["kind"] == "prev_reject"), None)
    assert prev_badge is not None
    assert prev_badge["text"] == "🚫 Ранее отклонена: Мало опыта"


def test_next_scope_hides_other_city_offset_is_skip_only(client):
    _set("event_city_enabled", "on")
    _seed_user(960001, event_city="spb", registration_date="2026-01-01 00:00:01")
    _seed_user(960002, event_city="msk", registration_date="2026-01-01 00:00:02")
    body = client.get("/app/api/applications/next", headers=_hdr(BOUND_REG_MANAGER_ID)).json()
    assert body["application"]["telegram_id"] == 960001
    assert body["remaining"] == 1
    # «Пропустить» ничего не меняет на сервере
    client.get("/app/api/applications/next", params={"offset": 1}, headers=_hdr(BOUND_REG_MANAGER_ID))
    assert _user_status(960001) == "pending"


# ── решения: approve/reject атомарны, эффектов пока нет ────────────────────────────────────

def test_approve_flips_status_no_outbox_no_effects_yet(client, bot_api):
    _seed_user(970001)
    resp = client.post("/app/api/applications/970001/approve", headers=_hdr(REG_MANAGER_ID))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["undo_seconds"] == 5 and "decision_id" in body
    # Quick 260904-dq1: тихие часы выключены по умолчанию -- приписка пустая.
    assert body["quiet_notice"] == ""
    assert _user_status(970001) == "approved"
    assert _outbox_rows("application_decided") == []
    assert "sendMessage" not in bot_api.calls


def test_approve_in_quiet_hours_returns_manager_notice(client, bot_api):
    """Quick 260904-dq1: снимок «попадёт ли в тихие часы» в ответе решения — окно 00:00-23:59
    накрывает любое «сейчас», проверяем только что приписка непустая и несёт время конца окна."""
    _set("quiet_hours_enabled", "on")
    _set("quiet_hours_start", "00:00")
    _set("quiet_hours_end", "23:59")
    _seed_user(970099)
    resp = client.post("/app/api/applications/970099/approve", headers=_hdr(REG_MANAGER_ID))
    body = resp.json()
    assert body["ok"] is True
    assert body["quiet_notice"] != ""
    assert "23:59" in body["quiet_notice"]


def test_approve_twice_second_is_already(client):
    _seed_user(970002)
    first = client.post("/app/api/applications/970002/approve", headers=_hdr(REG_MANAGER_ID)).json()
    second = client.post("/app/api/applications/970002/approve", headers=_hdr(REG_MANAGER_ID)).json()
    assert first["ok"] is True
    assert second == {"ok": False, "reason": "already"}
    assert len(_decision_rows(970002)) == 1


def test_reject_with_blank_reason_is_allowed(client):
    _seed_user(970003)
    resp = client.post("/app/api/applications/970003/reject", json={}, headers=_hdr(REG_MANAGER_ID))
    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is True
    assert _user_status(970003) == "rejected"
    assert _decision_rows(970003)[0]["reason"] is None


def test_reject_reason_truncated_to_limit(client):
    _seed_user(970004)
    resp = client.post(
        "/app/api/applications/970004/reject", json={"reason": "x" * 600}, headers=_hdr(REG_MANAGER_ID)
    )
    assert resp.json()["ok"] is True
    reason = _decision_rows(970004)[0]["reason"]
    assert reason is not None and len(reason) <= 500


# ── undo: один шаг, окно отмены ────────────────────────────────────────────────────────────

def test_undo_within_window_reverts_and_requeues(client):
    _seed_user(970005)
    decision_id = client.post(
        "/app/api/applications/970005/approve", headers=_hdr(REG_MANAGER_ID)
    ).json()["decision_id"]
    resp = client.post(
        "/app/api/applications/undo", json={"decision_id": decision_id}, headers=_hdr(REG_MANAGER_ID)
    )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    assert _user_status(970005) == "pending"
    assert _outbox_rows("application_decided") == []
    body = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID)).json()
    assert body["application"]["telegram_id"] == 970005


def test_undo_after_flush_is_too_late(client):
    _seed_user(970006)
    decision_id = client.post(
        "/app/api/applications/970006/approve", headers=_hdr(REG_MANAGER_ID)
    ).json()["decision_id"]
    _expire(decision_id)
    client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID))  # триггерит flush
    resp = client.post(
        "/app/api/applications/undo", json={"decision_id": decision_id}, headers=_hdr(REG_MANAGER_ID)
    )
    assert resp.json() == {"ok": False, "reason": "too_late"}
    assert _user_status(970006) == "approved"


def test_undo_of_unknown_decision_404(client):
    resp = client.post(
        "/app/api/applications/undo", json={"decision_id": 999999}, headers=_hdr(REG_MANAGER_ID)
    )
    assert resp.status_code == 404
    assert resp.json() == {"reason": "not_found"}


def test_undo_of_someone_elses_decision_404(client):
    _seed_user(970009)
    decision_id = client.post(
        "/app/api/applications/970009/approve", headers=_hdr(REG_MANAGER_ID)
    ).json()["decision_id"]
    resp = client.post(
        "/app/api/applications/undo", json={"decision_id": decision_id},
        headers=_hdr(BOUND_REG_MANAGER_ID),
    )
    assert resp.status_code == 404
    assert _user_status(970009) == "approved"


# ── сметание: ровно одна строка outbox, идемпотентно ────────────────────────────────────────

def test_flush_enqueues_exactly_one_row_and_is_idempotent(client):
    _seed_user(970007)
    decision_id = client.post(
        "/app/api/applications/970007/reject", json={"reason": "тест"}, headers=_hdr(REG_MANAGER_ID)
    ).json()["decision_id"]
    _expire(decision_id)
    client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID))
    rows = _outbox_rows("application_decided")
    assert len(rows) == 1
    assert '"telegram_id": 970007' in rows[0]["payload"]
    assert '"status": "rejected"' in rows[0]["payload"]
    client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID))  # второй сметатель
    assert len(_outbox_rows("application_decided")) == 1


# ── городской скоуп на прямом POST ───────────────────────────────────────────────────────

def test_direct_post_on_wrong_city_is_forbidden(client):
    _set("event_city_enabled", "on")
    _seed_user(970008, event_city="msk")
    resp = client.post("/app/api/applications/970008/approve", headers=_hdr(BOUND_REG_MANAGER_ID))
    assert resp.status_code == 403
    assert resp.json()["reason"] == "out_of_scope"
    assert "другого города" in resp.json()["text"]
    assert _user_status(970008) == "pending"


# ── approve_all: город сверяется, без отмены ─────────────────────────────────────────────

def test_approve_all_requires_matching_city_and_succeeds_then_already(client):
    _set("event_city_enabled", "on")
    _seed_user(970101, event_city="spb")
    _seed_user(970102, event_city="spb")
    _seed_user(970103, event_city="msk")

    missing = client.post(
        "/app/api/applications/approve_all", json={}, headers=_hdr(BOUND_REG_MANAGER_ID)
    )
    assert missing.status_code == 400

    mismatch = client.post(
        "/app/api/applications/approve_all", json={"city": "msk"}, headers=_hdr(BOUND_REG_MANAGER_ID)
    )
    assert mismatch.status_code == 403

    ok = client.post(
        "/app/api/applications/approve_all", json={"city": "spb"}, headers=_hdr(BOUND_REG_MANAGER_ID)
    )
    assert ok.status_code == 200, ok.text
    assert ok.json() == {"ok": True, "count": 2}
    assert _user_status(970101) == "approved" and _user_status(970102) == "approved"
    assert _user_status(970103) == "pending"
    assert len(_outbox_rows("application_mass_approved")) == 1

    again = client.post(
        "/app/api/applications/approve_all", json={"city": "spb"}, headers=_hdr(BOUND_REG_MANAGER_ID)
    )
    assert again.json() == {"ok": False, "reason": "already"}


# ── структурный: screens/applications.js — resumeNode рисует все четыре исхода ──────────────

def test_resume_node_handles_link_kind_with_own_button_text():
    """Приёмка 17.09 (п.2): `resumeNode` рисует `kind === "link"` отдельной кнопкой-ссылкой
    (`texts.resume_open_link`), не смешивая с `kind === "file"` (`texts.resume_open`)."""
    from pathlib import Path

    from tests.test_miniapp_frontend import _js_without_comments

    applications_js = (
        REPO_ROOT / "miniapp" / "static" / "js" / "screens" / "applications.js"
    )
    src = _js_without_comments(applications_js)
    fn_start = src.index("function resumeNode(")
    fn_end = src.index("\n  }", fn_start)
    body = src[fn_start:fn_end]
    assert 'resume.kind === "file"' in body
    assert 'resume.kind === "link"' in body
    assert 'resume.kind === "text"' in body
    assert "texts.resume_open_link" in body
    assert "texts.resume_open ||" in body  # подпись файла — отдельная от ссылки, не подстрока
    assert "texts.resume_none" in body


def test_applications_waitlist_chip_reuses_back_button_and_server_labels():
    """Лист ожидания — чип из ответа сервера и BackButton Telegram, не новый маршрут."""
    from tests.test_miniapp_frontend import _js_without_comments

    applications_js = (
        REPO_ROOT / "miniapp" / "static" / "js" / "screens" / "applications.js"
    )
    src = _js_without_comments(applications_js)
    assert 'query.set("queue", "waitlist")' in src
    assert "queue_chips" in src
    assert "suspendBackButton" in src
    assert 'queue === "waitlist"' in src
    assert "#/applications-waitlist" not in src


# ── лист ожидания: тот же next/approve/reject, город и идемпотентность ─────────────────────

def test_waitlist_param_ignored_while_toggle_off(client):
    _seed_user(980001, status="waitlist", registration_date="2026-01-01 00:00:01")
    _seed_user(980002, status="pending", registration_date="2026-01-01 00:00:02")
    body = client.get(
        "/app/api/applications/next", params={"queue": "waitlist"}, headers=_hdr(REG_MANAGER_ID),
    ).json()
    assert body["application"]["telegram_id"] == 980002
    assert "queue" not in body
    assert "queue_chips" not in body


def test_toggle_off_empty_queue_stays_the_old_body(client):
    body = client.get(
        "/app/api/applications/next", params={"queue": "waitlist"}, headers=_hdr(REG_MANAGER_ID),
    ).json()
    assert body == {
        "empty": True, "remaining": 0, "offset": 0,
        "empty_text": "Заявок на модерации нет.",
    }


def test_waitlist_queue_enters_from_empty_pending_and_decides(client):
    _set("apps_waitlist_enabled", "on")
    _seed_user(980011, status="pending", registration_date="2026-01-01 00:00:01")
    _seed_user(980012, status="waitlist", full_name="Лист Один",
               registration_date="2026-01-01 00:00:02")
    pending = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID)).json()
    assert pending["application"]["telegram_id"] == 980011
    assert pending["queue"] == "pending"
    assert pending["queue_chips"]["pending"]
    assert pending["queue_chips"]["waitlist"]
    assert pending["waitlist_enabled"] is True

    _run(bot_db.set_user_status(980011, "approved"))
    empty = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID)).json()
    assert empty["empty"] is True
    assert empty["queue"] == "pending"
    assert empty["queue_chips"]["waitlist"]

    listed = client.get(
        "/app/api/applications/next", params={"queue": "waitlist"}, headers=_hdr(REG_MANAGER_ID),
    ).json()
    assert listed["application"]["telegram_id"] == 980012
    assert listed["queue"] == "waitlist"
    assert listed["waitlist_enabled"] is False
    assert listed["waitlist_button"] is None
    assert listed["remaining"] == 1

    approved = client.post(
        "/app/api/applications/980012/approve", headers=_hdr(REG_MANAGER_ID),
    ).json()
    assert approved["ok"] is True
    again = client.post(
        "/app/api/applications/980012/approve", headers=_hdr(REG_MANAGER_ID),
    ).json()
    assert again == {"ok": False, "reason": "already"}
    assert _user_status(980012) == "approved"


def test_waitlist_reject_and_bogus_queue_stay_on_pending(client):
    _set("apps_waitlist_enabled", "on")
    _seed_user(980013, status="waitlist", registration_date="2026-01-01 00:00:01")
    _seed_user(980014, status="pending", registration_date="2026-01-01 00:00:02")
    rejected = client.post(
        "/app/api/applications/980013/reject", json={"reason": ""}, headers=_hdr(REG_MANAGER_ID),
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["ok"] is True
    assert _user_status(980013) == "rejected"
    again = client.post(
        "/app/api/applications/980013/reject", json={"reason": ""}, headers=_hdr(REG_MANAGER_ID),
    ).json()
    assert again == {"ok": False, "reason": "already"}

    bogus = client.get(
        "/app/api/applications/next", params={"queue": "nope"}, headers=_hdr(REG_MANAGER_ID),
    ).json()
    assert bogus["application"]["telegram_id"] == 980014
    assert bogus["queue"] == "pending"


def test_waitlist_queue_keeps_city_and_track(client):
    _set("apps_waitlist_enabled", "on")
    _set("event_city_enabled", "on")
    _seed_user(980021, status="waitlist", event_city="spb", participant_type="party_overnight",
               registration_date="2026-01-01 00:00:01")
    _seed_user(980022, status="waitlist", event_city="msk", participant_type="full",
               registration_date="2026-01-01 00:00:02")
    _seed_user(980023, status="pending", event_city="spb",
               registration_date="2026-01-01 00:00:03")
    _run(_exec("UPDATE users SET onsite_kind = 'walkin' WHERE telegram_id = ?", (980023,)))
    scoped = client.get(
        "/app/api/applications/next", params={"queue": "waitlist"},
        headers=_hdr(BOUND_REG_MANAGER_ID),
    ).json()
    assert scoped["application"]["telegram_id"] == 980021
    assert scoped["remaining"] == 1
    party = client.get(
        "/app/api/applications/next",
        params={"queue": "waitlist", "track": "party"},
        headers=_hdr(REG_MANAGER_ID),
    ).json()
    assert party["application"]["telegram_id"] == 980021
    assert party["remaining"] == 1
    pending = client.get("/app/api/applications/next", headers=_hdr(REG_MANAGER_ID)).json()
    assert pending["empty"] is True


def test_waitlist_other_city_decision_is_forbidden(client):
    _set("apps_waitlist_enabled", "on")
    _set("event_city_enabled", "on")
    _seed_user(980031, status="waitlist", event_city="msk")
    resp = client.post(
        "/app/api/applications/980031/approve", headers=_hdr(BOUND_REG_MANAGER_ID),
    )
    assert resp.status_code == 403
    assert resp.json()["reason"] == "out_of_scope"
    assert _user_status(980031) == "waitlist"


def test_approve_all_still_skips_waitlist(client):
    _set("apps_waitlist_enabled", "on")
    _set("event_city_enabled", "on")
    _seed_user(980051, status="pending", event_city="spb")
    _seed_user(980052, status="waitlist", event_city="spb")
    ok = client.post(
        "/app/api/applications/approve_all", json={"city": "spb"},
        headers=_hdr(BOUND_REG_MANAGER_ID),
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["count"] == 1
    assert _user_status(980051) == "approved"
    assert _user_status(980052) == "waitlist"


def test_applications_next_texts_follow_manager_city(client):
    """Свои чипы и текст пустой очереди видны только городу менеджера.

    Чужой город, пустое поле, отсутствие города, «все города» и выключенный
    модуль совпадают с общим. Выключенный город с заполненным полем видит своё.
    У «всё пропущено» число подставляется после выбора шаблона. Подписи
    Telegram, ВК и «Все мессенджеры» остаются общими. Текст «нет по фильтру»
    у своего города — городской; полная матрица фильтра — отдельный тест.
    """
    import time

    import domain.cities as cities_mod

    msk_id = 900611
    kzn_id = 900612
    all_id = 900613
    keys = (
        "miniapp_empty_applications",
        "miniapp_empty_applications_skipped",
        "miniapp_applications_filter_all",
        "miniapp_applications_filter_full",
        "miniapp_applications_filter_party",
        "miniapp_applications_filter_short",
        "miniapp_applications_filter_changed",
        "miniapp_applications_filter_flagged",
    )
    for key in keys:
        assert cities_mod.is_per_city(key) is True
    assert cities_mod.is_per_city("miniapp_empty_applications_filtered") is True

    for tid, city in ((msk_id, "msk"), (kzn_id, "kzn"), (all_id, "*")):
        _run(_exec(
            "INSERT INTO staff (telegram_id, role, added_by, added_at, city) "
            "VALUES (?, 'reg_manager', 900001, '2026-01-01 00:00:00', ?)",
            (tid, city),
        ))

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
        pairs = (
            (keys[0], "ОБЩПУСТО", "ГОРПУСТО", "ВЫКПУСТО"),
            (keys[1], "ОБЩПРОП {count}", "ГОРПРОП {count}", "ВЫКПРОП {count}"),
            (keys[2], "ОБЩВСЕ", "ГОРВСЕ", "ВЫКВСЕ"),
            (keys[3], "ОБЩПОЛН", "ГОРПОЛН", "ВЫКПОЛН"),
            (keys[4], "ОБЩВЕЧ", "ГОРВЕЧ", "ВЫКВЕЧ"),
            (keys[5], "ОБЩКРАТ", "ГОРКРАТ", "ВЫККРАТ"),
            (keys[6], "ОБЩИЗМ", "ГОРИЗМ", "ВЫКИЗМ"),
            (keys[7], "ОБЩПРАВ", "ГОРПРАВ", "ВЫКПРАВ"),
        )
        for key, common, own, off in pairs:
            _set(key, common)
            _set(cities_mod.per_city_key(key, "msk"), own)
            _set(cities_mod.per_city_key(key, "kzn"), off)
        _set("miniapp_empty_applications_filtered", "ОБЩФИЛЬТР")
        _set(cities_mod.per_city_key("miniapp_empty_applications_filtered", "msk"), "ГОРФИЛЬТР")

        def empty_text(manager_id):
            resp = client.get("/app/api/applications/next", headers=_hdr(manager_id))
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["empty"] is True and body["remaining"] == 0
            assert "filters" not in body
            return body["empty_text"]

        def expect_empty(slot):
            return pairs[0][slot]

        assert empty_text(msk_id) == expect_empty(2)
        assert empty_text(BOUND_REG_MANAGER_ID) == expect_empty(1)
        assert empty_text(kzn_id) == expect_empty(3)
        assert empty_text(REG_MANAGER_ID) == expect_empty(1)
        assert empty_text(all_id) == expect_empty(1)

        filtered = client.get(
            "/app/api/applications/next", params={"track": "short"}, headers=_hdr(msk_id),
        ).json()
        assert filtered["empty"] is True and filtered["remaining"] == 0
        assert filtered["empty_text"] == "ГОРФИЛЬТР"

        for key, _common, _own, _off in pairs:
            _set(cities_mod.per_city_key(key, "msk"), "")
        assert empty_text(msk_id) == expect_empty(1)
        for key, _common, own_text, _off in pairs:
            _set(cities_mod.per_city_key(key, "msk"), own_text)

        _set("event_city_enabled", "off")
        assert empty_text(msk_id) == expect_empty(1)
        _set("event_city_enabled", "on")

        _seed_user(931001, event_city="msk", full_name="Москва Один")
        _seed_user(931002, event_city="spb", full_name="Питер Один")
        _seed_user(931003, event_city="kzn", full_name="Казань Один")

        def chips(manager_id):
            resp = client.get("/app/api/applications/next", headers=_hdr(manager_id))
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert "application" in body
            got = body["filters"]["chips"]
            assert got["messenger_telegram"] == "Telegram"
            assert got["messenger_vk"] == "ВК"
            assert got["messenger_all"] == "Все мессенджеры"
            return {name: got[name] for name in (
                "all", "full", "party", "short", "changed", "flagged",
            )}

        def skipped(manager_id):
            resp = client.get(
                "/app/api/applications/next", params={"offset": 50}, headers=_hdr(manager_id),
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["empty"] is True and body["remaining"] > 0
            assert "{count}" not in body["empty_text"]
            return body["empty_text"], body["remaining"]

        def expect_chips(slot):
            return {
                "all": pairs[2][slot],
                "full": pairs[3][slot],
                "party": pairs[4][slot],
                "short": pairs[5][slot],
                "changed": pairs[6][slot],
                "flagged": pairs[7][slot],
            }

        def expect_skipped(slot, remaining):
            return pairs[1][slot].replace("{count}", str(remaining))

        cases = (
            (msk_id, 2),
            (BOUND_REG_MANAGER_ID, 1),
            (kzn_id, 3),
            (REG_MANAGER_ID, 1),
            (all_id, 1),
        )
        for manager_id, slot in cases:
            assert chips(manager_id) == expect_chips(slot)
            text, remaining = skipped(manager_id)
            assert text == expect_skipped(slot, remaining)

        for key, _common, _own, _off in pairs:
            _set(cities_mod.per_city_key(key, "msk"), "")
        assert chips(msk_id) == expect_chips(1)
        text, remaining = skipped(msk_id)
        assert text == expect_skipped(1, remaining)
        for key, _common, own_text, _off in pairs:
            _set(cities_mod.per_city_key(key, "msk"), own_text)

        _set("event_city_enabled", "off")
        assert chips(msk_id) == expect_chips(1)
        text, remaining = skipped(msk_id)
        assert text == expect_skipped(1, remaining)
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_applications_next_filtered_empty_follows_manager_city(client):
    """Пустой ответ при включённом фильтре берёт городской текст «нет по фильтру».

    Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный
    город и выключенный модуль. Трек, «изменённые» и «помеченные» читают один
    и тот же ключ. Подстановок в тексте нет. Очередь без фильтра не проверяется.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_empty_applications_filtered"
    msk_id = 900621
    kzn_id = 900622
    all_id = 900623
    assert cities_mod.is_per_city(key) is True

    for tid, city in ((msk_id, "msk"), (kzn_id, "kzn"), (all_id, "*")):
        _run(_exec(
            "INSERT INTO staff (telegram_id, role, added_by, added_at, city) "
            "VALUES (?, 'reg_manager', 900001, '2026-01-01 00:00:00', ?)",
            (tid, city),
        ))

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
        common, own, off = "ОБЩФИЛЬТР", "ГОРФИЛЬТР", "ВЫКФИЛЬТР"
        _set(key, common)
        _set(cities_mod.per_city_key(key, "msk"), own)
        _set(cities_mod.per_city_key(key, "kzn"), off)
        _seed_user(931101, event_city="msk", participant_type="full", full_name="Москва Фильтр")

        filters = (
            {"track": "short"},
            {"changed": "1"},
            {"flagged": "1"},
        )

        def filtered_text(manager_id, params):
            resp = client.get(
                "/app/api/applications/next", params=params, headers=_hdr(manager_id),
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["empty"] is True and body["remaining"] == 0
            assert "{" not in body["empty_text"]
            return body["empty_text"]

        for params in filters:
            assert filtered_text(msk_id, params) == own
        assert filtered_text(BOUND_REG_MANAGER_ID, filters[0]) == common
        assert filtered_text(REG_MANAGER_ID, filters[2]) == common
        assert filtered_text(all_id, filters[0]) == common
        assert filtered_text(kzn_id, filters[1]) == off

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert filtered_text(msk_id, filters[1]) == common
        _set(cities_mod.per_city_key(key, "msk"), own)

        _set("event_city_enabled", "off")
        assert filtered_text(msk_id, filters[2]) == common
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded
