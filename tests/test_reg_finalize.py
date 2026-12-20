"""Phase 21 Plan 08 (FORM-SYNC-02/04): контракт общего финала — `services.registration.reg_finalize.
finalize_data`/`post_finalize` — единого для бота (`handlers/registration.py::
finalize_registration`) и джобы очереди Mini App (`services/infra/miniapp_outbox.py`, kind
`reg_finalized`/`reg_edited`).

pytest-asyncio недоступен — async через asyncio.run(), фикстура временной БД — тот же приём,
что `tests/test_reg_drafts.py::_ready(tmp_path)`. Внешние эффекты (Sheets/Nextcloud/Telegram)
мокаются monkeypatch'ем на модулях, где они реально импортированы и вызываются
(`services.registration.reg_finalize.post_finalize` делает ЛОКАЛЬНЫЕ импорты внутри функции — они
резолвятся заново при каждом вызове, поэтому монкипатч исходного модуля срабатывает).
"""
import asyncio
import json

from config import config
from database import db
from handlers.access import admin_caps
from handlers import registration as reg_mod
import domain.regform.engine as reg_engine
from services.registration import reg_finalize as rf
from services.infra import miniapp_outbox
from services.sheets import sheets as sheets_service
from miniapp import outbox as mo
from tests._dbtpl import fast_init_db

UID = 900800100


def _ready(tmp_path, name="reg_finalize.db"):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()


async def _seed_user(uid, status="approved", **overrides):
    row = {
        "telegram_id": uid,
        "full_name": "Иван Иванов",
        "username": "@ivan",
        "phone": "+79990000000",
        "university": "СПбГУ",
        "referrer_id": 42,
        "registration_date": "2026-08-01 10:00:00",
        "source": "friend",
        "event_city": None,
        "participant_type": "full",
        "season": "YL'26",
    }
    row.update(overrides)
    await db.add_user(row)
    await db.set_user_status(uid, status)
    return row


def _offline(monkeypatch):
    monkeypatch.setattr(config, "GOOGLE_SHEET_ID", "")
    monkeypatch.setattr(config, "GOOGLE_CREDENTIALS_FILE", "")


class FakeBot:
    def __init__(self):
        self.sent_documents = []
        self.sent_messages = []

    async def send_document(self, chat_id, file_id, caption=None):
        self.sent_documents.append((chat_id, file_id, caption))

    async def send_message(self, chat_id, text, **kwargs):
        self.sent_messages.append((chat_id, text))


def _patch_sheet_calls(monkeypatch):
    """Ловит и append (новая заявка), и update_row_by_id (правка) в один общий журнал."""
    calls = []

    async def fake_append(row):
        calls.append(("append", None, list(row)))

    async def fake_append_named(tab, row):
        calls.append(("append", tab, list(row)))

    async def fake_update_row_by_id(tab_name, telegram_id, row, expected_header=None):
        calls.append(("update_row_by_id", tab_name, list(row)))
        return True

    monkeypatch.setattr(reg_mod, "append_to_sheet", fake_append)
    monkeypatch.setattr(reg_mod, "append_to_named_sheet", fake_append_named)
    monkeypatch.setattr(sheets_service, "update_row_by_id", fake_update_row_by_id)
    return calls


def _patch_notify(monkeypatch):
    calls = []

    async def fake_notify(bot, capability, text, **kwargs):
        calls.append((capability, text, kwargs.get("city")))

    # Квик 260916: post_finalize больше не зовёт notify_by_capability напрямую — оно ушло за
    # services.reg_digest.notify_application, которая резолвит его ЛЕНИВЫМ импортом `from
    # handlers.access.admin_caps import notify_by_capability` внутри функции при каждом вызове.
    # Патч на reg_mod.notify_by_capability (прежняя ссылка в handlers.registration) этот
    # вызов больше не перехватывает — источник импорта теперь handlers.access.admin_caps, патчим его.
    monkeypatch.setattr(admin_caps, "notify_by_capability", fake_notify)
    monkeypatch.setattr(reg_mod, "notify_by_capability", fake_notify)
    return calls


# ── finalize_data: режим new ────────────────────────────────────────────────────────────

def test_finalize_data_new_creates_user_and_status(tmp_path, monkeypatch):
    _ready(tmp_path)
    monkeypatch.setattr(config, "ADMIN_IDS", [])

    async def go():
        await db.set_setting("registration_mode", "full")
        await db.set_setting("full_approval", "manual")
        draft = {"telegram_id": UID, "kind": "new", "answers": {"full_name": "Пётр Петров"}}
        result = await rf.finalize_data(UID, "@petr", draft)
        user = await db.get_user(UID)
        return result, user

    result, user = asyncio.run(go())
    assert result["mode"] == "new"
    assert result["status"] == "pending"
    assert user is not None and user["full_name"] == "Пётр Петров"
    assert user["status"] == "pending"


def test_finalize_data_new_clears_draft_and_reg_started(tmp_path):
    _ready(tmp_path)

    async def go():
        await db.set_setting("full_approval", "auto")
        await db.mark_reg_started(UID, "tester", participant_type="full")
        draft = {"telegram_id": UID, "kind": "new", "answers": {"full_name": "Аня"}}
        await rf.finalize_data(UID, "@a", draft)
        return await db.get_reg_started_track(UID)

    track = asyncio.run(go())
    assert track is None


# ── finalize_data: режим edit ───────────────────────────────────────────────────────────

def test_finalize_data_edit_preserves_attribution_and_writes_changed_columns(tmp_path):
    _ready(tmp_path)

    async def go():
        await _seed_user(UID, status="approved")
        draft = {
            "telegram_id": UID, "kind": "edit",
            "answers": {"phone": "+79991112233"}, "updated_by": "miniapp",
        }
        # Username передан ДРУГИМ (человек мог сменить @username в Telegram между анкетой и
        # правкой) — allowlist (reg_engine.answer_columns()) не содержит "username", узкий
        # UPDATE обязан оставить прежнее значение нетронутым (T-21-19).
        result = await rf.finalize_data(UID, "@changed_handle", draft)
        user = await db.get_user(UID)
        history = await db.get_answer_history(UID, limit=5)
        return result, user, history

    result, user, history = asyncio.run(go())
    assert result["mode"] == "edit"
    assert result["changed_columns"] == ["phone"]
    assert user["phone"] == "+79991112233"
    # Атрибуция/статус НЕ тронуты правкой.
    assert user["registration_date"] == "2026-08-01 10:00:00"
    assert user["referrer_id"] == 42
    assert user["username"] == "@ivan"  # НЕ "@changed_handle" — allowlist исключает username
    assert user["source"] == "friend"
    assert user["status"] == "approved"
    assert user.get("payment_status") in (None, "not_paid")
    assert len(history) == 1
    assert history[0]["changes"] == [{"column": "phone", "old": "+79990000000", "new": "+79991112233"}]
    assert user["edited_at"]
    assert user["edited_source"] == "miniapp"


def test_finalize_data_edit_empty_diff_writes_nothing(tmp_path):
    _ready(tmp_path)

    async def go():
        seeded = await _seed_user(UID, status="approved")
        draft = {
            "telegram_id": UID, "kind": "edit",
            "answers": {"phone": seeded["phone"]}, "updated_by": "miniapp",
        }
        result = await rf.finalize_data(UID, "@ivan", draft)
        user = await db.get_user(UID)
        history = await db.get_answer_history(UID, limit=5)
        return result, user, history

    result, user, history = asyncio.run(go())
    assert result["changed_columns"] == []
    assert history == []
    assert user.get("edited_at") is None


def test_finalize_data_edit_remoderation_toggle_on_sets_pending(tmp_path):
    _ready(tmp_path)

    async def go():
        await _seed_user(UID, status="approved")
        await db.set_setting("toggle_reg_edit_remoderation", "on")
        draft = {"telegram_id": UID, "kind": "edit", "answers": {"phone": "+79995556677"}, "updated_by": "bot"}
        result = await rf.finalize_data(UID, "@ivan", draft)
        user = await db.get_user(UID)
        return result, user

    result, user = asyncio.run(go())
    assert result["remoderated"] is True
    assert result["resubmitted"] is False
    assert result["status"] == "pending"
    assert user["status"] == "pending"


def test_finalize_data_edit_remoderation_toggle_off_keeps_status(tmp_path):
    _ready(tmp_path)

    async def go():
        await _seed_user(UID, status="approved")
        await db.set_setting("toggle_reg_edit_remoderation", "off")
        draft = {"telegram_id": UID, "kind": "edit", "answers": {"phone": "+79995556677"}, "updated_by": "bot"}
        result = await rf.finalize_data(UID, "@ivan", draft)
        user = await db.get_user(UID)
        return result, user

    result, user = asyncio.run(go())
    assert result["remoderated"] is False
    assert result["status"] == "approved"
    assert user["status"] == "approved"


def test_finalize_data_edit_resubmit_rejected_sets_pending_and_marks_history(tmp_path):
    _ready(tmp_path)

    async def go():
        await _seed_user(UID, status="rejected")
        draft = {"telegram_id": UID, "kind": "edit", "answers": {"phone": "+79997778899"}, "updated_by": "miniapp"}
        result = await rf.finalize_data(UID, "@ivan", draft)
        user = await db.get_user(UID)
        history = await db.get_answer_history(UID, limit=5)
        return result, user, history

    result, user, history = asyncio.run(go())
    assert result["resubmitted"] is True
    assert result["status"] == "pending"
    assert user["status"] == "pending"
    markers = [h for h in history if h["changes"] == [{"column": "status", "old": "rejected", "new": "pending"}]]
    assert len(markers) == 1


# ── Phase 31 (31-06, D-19/D-23): правила автоотказа не трогают уже поданные заявки ──────────

def test_reject_rules_do_not_touch_pending(tmp_path, monkeypatch):
    """T-31-06-01/D-19: сохранение/включение правила НЕ меняет статус уже поданных заявок.
    Оценка правил происходит ТОЛЬКО внутри `_finalize_data_impl` (подача/правка СВОЕЙ анкеты)
    — пакетного прохода по очереди в проекте нет и не появится."""
    _ready(tmp_path)
    monkeypatch.setattr(config, "ADMIN_IDS", [1])

    async def go():
        uids = [900800501, 900800502, 900800503]
        for uid in uids:
            await _seed_user(uid, status="pending", course="1")

        from services.applications.reject_rules import save_rule
        rule_id, err = await save_rule(
            1, None, name=None, city=None, tracks=["full"],
            conditions=[[{"step": "course", "op": "in", "values": ["1", "2"]}]],
            action="reject", reject_text="Курс закрыт.", enabled=True,
        )
        await db.set_setting("reject_rules_enabled", "on")

        users_after = {uid: await db.get_user(uid) for uid in uids}
        log_rows = await db.list_auto_reject_log(include_returned=True)
        decisions = [await db.get_last_application_decision(uid) for uid in uids]
        return err, rule_id, users_after, log_rows, decisions

    err, rule_id, users_after, log_rows, decisions = asyncio.run(go())
    assert err is None
    assert rule_id is not None
    for user in users_after.values():
        assert user["status"] == "pending"
        assert user.get("auto_reject_rule_ids") in (None, "null")
    assert log_rows == []
    assert all(d is None for d in decisions)


def test_edit_clears_auto_reject_badge(tmp_path):
    """T-31-06 acceptance: правка, снявшая правило, отправляет заявку на РУЧНУЮ модерацию с
    отдельным бейджем (auto_reject_cleared), даже если на событии ВКЛЮЧЕНО автоодобрение —
    оценщик структурно не умеет вернуть "approved" (план 31-01), решает человек."""
    _ready(tmp_path)

    async def go():
        await db.set_setting("registration_mode", "full")
        await db.set_setting("full_approval", "manual")
        await db.set_setting("reject_rules_enabled", "on")
        await db.create_reject_rule(
            name=None, city=None, tracks=json.dumps(["full"]),
            conditions=json.dumps([[{"step": "course", "op": "in", "values": ["1", "2"]}]]),
            action="reject", reject_text="Курс закрыт.", enabled=1, created_by=1,
        )

        draft = {"telegram_id": UID, "kind": "new", "answers": {"course": "1"}}
        result_new = await rf.finalize_data(UID, "@x", draft)
        assert result_new["status"] == "rejected"

        # Включённое автоодобрение — гарантия D-23 «даже если включено».
        await db.set_setting("full_approval", "auto")

        edit_draft = {
            "telegram_id": UID, "kind": "edit",
            "answers": {"course": "3"}, "updated_by": "miniapp",
        }
        result_edit = await rf.finalize_data(UID, "@x", edit_draft)
        user = await db.get_user(UID)
        history = await db.get_answer_history(UID, limit=5)
        return result_edit, user, history

    result_edit, user, history = asyncio.run(go())
    assert result_edit["status"] == "pending"
    assert user["status"] == "pending"
    assert user.get("auto_reject_rule_ids") in (None, "null")

    cleared_rows = [
        h for h in history
        if any(c.get("auto_reject_cleared") for c in (h.get("changes") or []))
    ]
    assert len(cleared_rows) == 1
    marker = next(c for c in cleared_rows[0]["changes"] if c.get("auto_reject_cleared"))
    assert marker["column"] == "status" and marker["old"] == "rejected" and marker["new"] == "pending"
    assert marker["rule_field"] == "course"
    assert marker["rule_field_old"] == "1"
    assert marker["rule_field_new"] == "3"

    # НЕ тот же маркер, что обычная повторная подача (та не несёт auto_reject_cleared).
    plain_resubmit = [
        h for h in history
        if h["changes"] == [{"column": "status", "old": "rejected", "new": "pending"}]
    ]
    assert plain_resubmit == []


def test_edit_still_matching_rule_rejects_again_with_growing_attempt_count(tmp_path):
    """D-24: делегат, переподавший анкету с тем же ответом, получает отказ снова — лимита
    попыток в финале нет, в журнале растёт счётчик."""
    _ready(tmp_path)

    async def go():
        await db.set_setting("registration_mode", "full")
        await db.set_setting("full_approval", "manual")
        await db.set_setting("reject_rules_enabled", "on")
        await db.create_reject_rule(
            name=None, city=None, tracks=json.dumps(["full"]),
            conditions=json.dumps([[{"step": "course", "op": "in", "values": ["1", "2"]}]]),
            action="reject", reject_text="Курс закрыт.", enabled=1, created_by=1,
        )
        draft = {"telegram_id": UID, "kind": "new", "answers": {"course": "1"}}
        await rf.finalize_data(UID, "@x", draft)

        # Правка НЕ трогает условие правила — оно срабатывает снова.
        edit_draft = {
            "telegram_id": UID, "kind": "edit",
            "answers": {"phone": "+79990001122"}, "updated_by": "bot",
        }
        result_edit = await rf.finalize_data(UID, "@x", edit_draft)
        log_rows = await db.list_auto_reject_log(include_returned=True)
        return result_edit, log_rows

    result_edit, log_rows = asyncio.run(go())
    assert result_edit["status"] == "rejected"
    assert len(log_rows) == 1
    assert log_rows[0]["attempt_count"] == 2


# ── двойной финал (T-21-02) ──────────────────────────────────────────────────────────────

def test_double_finalize_second_claim_returns_none_and_never_writes(tmp_path, monkeypatch):
    _ready(tmp_path)
    calls = _patch_sheet_calls(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_IDS", [])

    async def go():
        await db.set_setting("full_approval", "manual")
        await db.upsert_reg_draft(
            UID, kind="new", step="confirm", patch={"full_name": "Клэймд"}, source="bot",
        )
        first = await db.claim_reg_draft(UID)
        second = await db.claim_reg_draft(UID)
        assert second is None
        result = await rf.finalize_data(UID, "@claimed", first)
        return result

    result = asyncio.run(go())
    assert result["mode"] == "new"
    user = asyncio.run(db.get_user(UID))
    assert user is not None
    # Только ОДНА запись — второй вызывающий не получил черновик, значит и не писал.
    assert asyncio.run(db.get_user(UID))["full_name"] == "Клэймд"


# ── сбой внутри finalize_data освобождает claim (T-21-24) ───────────────────────────────

def test_finalize_data_failure_releases_draft_for_retry(tmp_path, monkeypatch):
    _ready(tmp_path)

    def boom(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(reg_engine, "decide_status", boom)

    async def go():
        await db.set_setting("full_approval", "manual")
        await db.upsert_reg_draft(UID, kind="new", step="confirm", patch={"full_name": "X"}, source="bot")
        draft = await db.claim_reg_draft(UID)
        try:
            await rf.finalize_data(UID, "@x", draft)
        except RuntimeError:
            pass
        else:
            raise AssertionError("finalize_data must propagate the exception")
        return await db.claim_reg_draft(UID)  # claimable again -> release worked

    reclaimed = asyncio.run(go())
    assert reclaimed is not None


# ── post_finalize: new -> append, edit -> update_row_by_id, fallback ────────────────────

def test_post_finalize_new_mode_appends_row(tmp_path, monkeypatch):
    """Регрессия «новый делегат» (инцидент 13.09): строки в таблице ЕЩЁ нет —
    `update_row_by_id` честно возвращает False, и только тогда идёт append. До фикса этот
    тест утверждал, что `update_row_by_id` вообще не звался для mode="new" — теперь он
    зовётся ВСЕГДА (наличие строки спрашиваем у таблицы, а не выводим из режима), просто для
    настоящего нового делегата отвечает False."""
    _ready(tmp_path)
    _offline(monkeypatch)
    calls = []

    async def fake_append(row):
        calls.append(("append", None, list(row)))

    async def fake_update_row_by_id(tab_name, telegram_id, row, expected_header=None):
        calls.append(("update_row_by_id", tab_name, list(row)))
        return False  # строки в таблице ещё нет

    monkeypatch.setattr(reg_mod, "append_to_sheet", fake_append)
    monkeypatch.setattr(sheets_service, "update_row_by_id", fake_update_row_by_id)
    monkeypatch.setattr(config, "ADMIN_IDS", [])

    async def go():
        await _seed_user(UID, status="approved", event_city=None)
        await rf.post_finalize(FakeBot(), UID, "new")

    asyncio.run(go())
    assert [c[0] for c in calls] == ["update_row_by_id", "append"]


def test_post_finalize_resubmit_rejected_updates_existing_row_no_append(tmp_path, monkeypatch):
    """Отклонённый, перезаполнивший анкету после /start: `finalize_data`/бот шлют сюда
    mode="new" (путь анкеты — обычная регистрация), но строка делегата в таблице УЖЕ есть от
    прошлой подачи — `update_row_by_id` находит её и обновляет на месте, append не идёт
    вовсе (инцидент 13.09: без этого фикса — вторая строка-дубль по тому же ID)."""
    _ready(tmp_path)
    _offline(monkeypatch)
    calls = _patch_sheet_calls(monkeypatch)  # fake_update_row_by_id тут всегда True
    monkeypatch.setattr(config, "ADMIN_IDS", [])

    async def go():
        await _seed_user(UID, status="rejected", event_city=None)
        await rf.post_finalize(FakeBot(), UID, "new")

    asyncio.run(go())
    assert [c[0] for c in calls] == ["update_row_by_id"]
    assert not any(c[0] == "append" for c in calls)


def test_post_finalize_resubmit_with_city_tab_updates_named_tab(tmp_path, monkeypatch):
    """Делегат прошлого сезона (is_returning_row) перезаполнил анкету и теперь числится в
    городе с именованной вкладкой: `update_row_by_id` обязан получить ИМЯ ТОЙ ЖЕ вкладки,
    куда ушёл бы append (`_resolve_update_tab` повторяет маршрут `city_row_tab`) — иначе
    строка на главном листе не найдётся и уедет дублем в городскую вкладку."""
    _ready(tmp_path)
    _offline(monkeypatch)
    calls = _patch_sheet_calls(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_IDS", [])

    async def fake_city_row_tab(event_city, participant_type):
        return "СПб"

    monkeypatch.setattr(reg_mod, "city_row_tab", fake_city_row_tab)

    async def go():
        await _seed_user(UID, status="pending", event_city="spb")
        await rf.post_finalize(FakeBot(), UID, "new")

    asyncio.run(go())
    update_calls = [c for c in calls if c[0] == "update_row_by_id"]
    assert len(update_calls) == 1
    assert update_calls[0][1] == "СПб"
    assert not any(c[0] == "append" for c in calls)


def test_post_finalize_edit_mode_updates_row_by_id(tmp_path, monkeypatch):
    _ready(tmp_path)
    _offline(monkeypatch)
    calls = _patch_sheet_calls(monkeypatch)

    async def go():
        await _seed_user(UID, status="approved")
        await rf.post_finalize(FakeBot(), UID, "edit", changed_columns=["phone"])

    asyncio.run(go())
    assert [c for c in calls if c[0] == "update_row_by_id"], "правка обязана идти через update_row_by_id"
    assert not any(c[0] == "append" for c in calls)


def test_post_finalize_edit_row_not_found_falls_back_to_append(tmp_path, monkeypatch):
    _ready(tmp_path)
    _offline(monkeypatch)
    calls = []

    async def fake_append(row):
        calls.append(("append", None, list(row)))

    async def fake_update_row_by_id(tab_name, telegram_id, row, expected_header=None):
        calls.append(("update_row_by_id", tab_name, list(row)))
        return False  # строка не найдена

    monkeypatch.setattr(reg_mod, "append_to_sheet", fake_append)
    monkeypatch.setattr(sheets_service, "update_row_by_id", fake_update_row_by_id)

    async def go():
        await _seed_user(UID, status="approved")
        await rf.post_finalize(FakeBot(), UID, "edit", changed_columns=["phone"])

    asyncio.run(go())  # не должно упасть
    kinds = [c[0] for c in calls]
    assert kinds == ["update_row_by_id", "append"]


def test_post_finalize_edit_empty_diff_never_touches_sheet(tmp_path, monkeypatch):
    _ready(tmp_path)
    _offline(monkeypatch)
    calls = _patch_sheet_calls(monkeypatch)

    async def go():
        await _seed_user(UID, status="approved")
        await rf.post_finalize(FakeBot(), UID, "edit", changed_columns=[])

    asyncio.run(go())
    assert calls == []


# ── бот напрямую vs через очередь — одинаковый журнал (Task 3 acceptance) ────────────────

def test_direct_call_and_drain_produce_the_same_edit_journal(tmp_path, monkeypatch):
    """T-21-02 / Task 3 acceptance: `post_finalize`, вызванный ботом напрямую, и та же джоба,
    разобранная из очереди по kind `reg_edited` (payload несёт только `telegram_id`,
    `derive_edit_facts` дочитывает недостающее из `reg_answer_history`/`users.status`), дают
    один и тот же журнал вызовов Sheets/уведомлений — с точностью до ID-ячейки строки."""
    _ready(tmp_path)
    _offline(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_IDS", [777])
    sheet_calls = _patch_sheet_calls(monkeypatch)
    notify_calls = _patch_notify(monkeypatch)

    uid_direct, uid_queue = 900800201, 900800202

    async def go():
        results = {}
        for uid in (uid_direct, uid_queue):
            await _seed_user(uid, status="rejected", full_name="Общее Имя", username="@same")
            draft = {
                "telegram_id": uid, "kind": "edit",
                "answers": {"phone": "+79990001122"}, "updated_by": "miniapp",
            }
            results[uid] = await rf.finalize_data(uid, "@same", draft)

        bot = FakeBot()
        # Прямой вызов бота — вызывающий (в проде: finalize_registration) передаёт то, что
        # вернул сам finalize_data.
        r = results[uid_direct]
        await rf.post_finalize(
            bot, uid_direct, r["mode"],
            changed_columns=r["changed_columns"], remoderated=r["remoderated"],
            resubmitted=r["resubmitted"],
        )
        direct_snapshot = list(sheet_calls), list(notify_calls)
        sheet_calls.clear()
        notify_calls.clear()

        # Тот же путь через очередь (Mini App) — payload несёт только telegram_id.
        await mo.enqueue("reg_edited", {"telegram_id": uid_queue})
        drained = await miniapp_outbox.drain(bot)
        queue_snapshot = list(sheet_calls), list(notify_calls)
        return direct_snapshot, queue_snapshot, drained

    (direct_sheet, direct_notify), (queue_sheet, queue_notify), drained = asyncio.run(go())

    assert drained == 1
    assert [c[0] for c in direct_sheet] == [c[0] for c in queue_sheet] == ["update_row_by_id"]
    # Один и тот же формат строки за вычетом ID-ячейки (первая колонка — ID Telegram).
    assert direct_sheet[0][2][1:] == queue_sheet[0][2][1:]
    assert [n[0] for n in direct_notify] == [n[0] for n in queue_notify] == ["moderate_reg"]


# ── неизвестный kind по-прежнему бросает исключение (закрытый набор) ─────────────────────

def test_unknown_kind_still_raises_via_handle_row(tmp_path):
    _ready(tmp_path)

    async def go():
        try:
            await miniapp_outbox._handle_row(FakeBot(), "reg_totally_unknown", {"telegram_id": UID})
        except ValueError:
            return True
        return False

    assert asyncio.run(go()) is True


# ── Quick 260904-3vm (E2): автоприём читает «заявка принята», не «прошёл отбор» ────────────

def test_post_finalize_new_approved_sends_auto_approve_text(tmp_path, monkeypatch):
    """post_finalize решает `mode == "new" and status == "approved"` -> это ВСЕГДА автоприём
    (модерация дала бы status='pending', одобрение менеджером идёт отдельным путём) — делегат
    должен получить DEFAULT_APPROVE_AUTO_TEXT, а не общий DEFAULT_APPROVE_TEXT."""
    _ready(tmp_path)
    _offline(monkeypatch)
    _patch_sheet_calls(monkeypatch)
    _patch_notify(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_IDS", [])

    from handlers.reg import reg_schema

    async def go():
        await _seed_user(UID, status="approved", event_city=None)
        bot = FakeBot()
        await rf.post_finalize(bot, UID, "new")
        return bot

    bot = asyncio.run(go())
    assert len(bot.sent_messages) == 1
    _, text = bot.sent_messages[0]
    assert text == reg_schema.DEFAULT_APPROVE_AUTO_TEXT
    assert text != reg_schema.DEFAULT_APPROVE_TEXT


def test_post_finalize_new_approved_respects_approve_text_auto_override(tmp_path, monkeypatch):
    _ready(tmp_path)
    _offline(monkeypatch)
    _patch_sheet_calls(monkeypatch)
    _patch_notify(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_IDS", [])

    async def go():
        await db.set_setting("approve_text__auto", "Готово! Ты в деле ✅")
        await _seed_user(UID, status="approved", event_city=None)
        bot = FakeBot()
        await rf.post_finalize(bot, UID, "new")
        return bot

    bot = asyncio.run(go())
    assert bot.sent_messages[0][1] == "Готово! Ты в деле ✅"


def test_manual_approve_still_uses_default_approve_text(tmp_path, monkeypatch):
    """Ручное одобрение менеджером (handlers.reg.reg_schema.approve_user БЕЗ auto_approved) —
    прежний текст «🎉 После одобрения», регресс не допускается."""
    _ready(tmp_path)
    _offline(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_IDS", [])

    from handlers.reg import reg_schema

    async def go():
        await _seed_user(UID, status="approved")
        bot = FakeBot()
        await reg_schema.approve_user(bot, UID)
        return bot

    bot = asyncio.run(go())
    assert len(bot.sent_messages) == 1
    assert bot.sent_messages[0][1] == reg_schema.DEFAULT_APPROVE_TEXT


def test_post_finalize_auto_approve_records_decision_delivery(tmp_path, monkeypatch):
    """Автоодобрение на подаче пишет учёт доставки письма (инцидент 06.09: 38 одобренных без
    письма) — «Сверить с БД» должна видеть и этот путь, не только решения модератора."""
    _ready(tmp_path)
    _offline(monkeypatch)
    _patch_sheet_calls(monkeypatch)
    _patch_notify(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_IDS", [])

    async def go():
        await _seed_user(UID, status="approved", event_city=None)
        await rf.post_finalize(FakeBot(), UID, "new")
        return await db.get_user(UID)

    user = asyncio.run(go())
    assert user["decision_delivery_status"] == "delivered"
    assert user["decision_delivery_decision"] == "approved"
