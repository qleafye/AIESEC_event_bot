"""Quick 260904-dq1: «🌙 Тихие часы» для уведомлений делегатам.

Файл наполняется по задачам плана:
- Task 1 (этот срез) — реестровая часть: четыре ключа существуют, дефолты/типы/группы
  верные, валидатор `format: "time"` принимает/отклоняет по правилам.
- Task 2 — окно (`services.comms.quiet_hours.is_quiet`/`next_window_end`/`window_for_city`),
  очередь `delayed_notifications`, джоба `flush_due`.
- Task 3 — обёртка `apply_decision_effects`, дедуп «последнее решение», приписка менеджеру.
- Task 4 — гейма/монеты/напоминания.
- Task 5 — предупреждение о рассылке, счётчик очереди.

pytest-asyncio недоступен в этом окружении — async через `asyncio.run()`, `config.DB_PATH`
указывает на файл в `tmp_path` (конвенция сьюта, см. `tests/test_settings_int_validation_260819.py`).
"""
from __future__ import annotations

import asyncio

import pytest

from config import config
from database import db
from domain.settings.schema import SETTINGS_SCHEMA
from domain.settings.validation import validate_setting_value


# ── Task 1: реестр ──────────────────────────────────────────────────────────────────────

def test_quiet_hours_enabled_is_toggles_enum_default_off():
    entry = SETTINGS_SCHEMA["quiet_hours_enabled"]
    assert entry["type"] == "enum"
    assert entry["group"] == "toggles"
    assert entry["options"] == ["on", "off"]
    assert entry["prompt"] is None
    assert entry["default"] == "off"
    assert entry.get("per_city") is True


@pytest.mark.parametrize("key", ["quiet_hours_start", "quiet_hours_end"])
def test_quiet_hours_time_keys_are_per_city_text_with_time_format(key):
    entry = SETTINGS_SCHEMA[key]
    assert entry["type"] == "text"
    assert entry["group"] == "apps"
    assert entry.get("per_city") is True
    assert entry.get("format") == "time"


def test_quiet_hours_start_end_defaults():
    assert SETTINGS_SCHEMA["quiet_hours_start"]["default"] == "22:00"
    assert SETTINGS_SCHEMA["quiet_hours_end"]["default"] == "09:00"


def test_quiet_hours_manager_notice_text_is_global_text():
    entry = SETTINGS_SCHEMA["quiet_hours_manager_notice_text"]
    assert entry["type"] == "text"
    assert entry["group"] == "apps"
    assert not entry.get("per_city")
    assert "{time}" in entry["default"]


@pytest.mark.parametrize("raw, expected", [
    ("22:00", "22:00"),
    ("9:00", "09:00"),
    ("00:00", "00:00"),
    (" 09:05 ", "09:05"),
])
def test_time_format_validator_accepts_and_normalizes(raw, expected):
    value, error = validate_setting_value("quiet_hours_start", raw)
    assert error is None
    assert value == expected


@pytest.mark.parametrize("raw", ["25:00", "22:60", "22-00", "вечером", "", "9", "99:99"])
def test_time_format_validator_rejects_with_example(raw):
    value, error = validate_setting_value("quiet_hours_end", raw)
    assert value is None
    assert error
    assert "22:00" in error
    assert "«-»" in error


def test_time_format_validator_per_city_composite_uses_base_type():
    value, error = validate_setting_value("quiet_hours_start__city__msk", "25:99")
    assert value is None and error
    value, error = validate_setting_value("quiet_hours_start__city__msk", "9:00")
    assert value == "09:00" and error is None


def _ready(tmp_path, name):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()


# ── Task 2: механика — окно, очередь delayed_notifications, джоба разбора ─────────────────

from datetime import datetime, time as dtime, timedelta

from domain.cities import per_city_key
import services.comms.quiet_hours as qh
from tests.test_miniapp_labels_drift import _loaded_aiogram

DELEGATE = 940901


def test_quiet_hours_module_does_not_load_aiogram():
    loaded = _loaded_aiogram("import services.comms.quiet_hours")
    assert loaded == [], f"services.comms.quiet_hours потянул aiogram: {loaded}"


# ── чистые функции ──────────────────────────────────────────────────────────────────────

def test_is_quiet_normal_window():
    start, end = dtime(9, 0), dtime(22, 0)
    assert qh.is_quiet(datetime(2026, 9, 4, 10, 0), start, end) is True
    assert qh.is_quiet(datetime(2026, 9, 4, 8, 59), start, end) is False
    assert qh.is_quiet(datetime(2026, 9, 4, 22, 0), start, end) is False  # [start, end)


def test_is_quiet_through_midnight():
    start, end = dtime(22, 0), dtime(9, 0)
    assert qh.is_quiet(datetime(2026, 9, 4, 23, 30), start, end) is True
    assert qh.is_quiet(datetime(2026, 9, 4, 2, 0), start, end) is True
    assert qh.is_quiet(datetime(2026, 9, 4, 9, 0), start, end) is False
    assert qh.is_quiet(datetime(2026, 9, 4, 12, 0), start, end) is False
    assert qh.is_quiet(datetime(2026, 9, 4, 22, 0), start, end) is True  # включительно start


def test_is_quiet_start_equals_end_means_no_window():
    same = dtime(10, 0)
    assert qh.is_quiet(datetime(2026, 9, 4, 10, 0), same, same) is False
    assert qh.is_quiet(datetime(2026, 9, 4, 23, 59), same, same) is False


def test_next_window_end_today_vs_tomorrow():
    start, end = dtime(22, 0), dtime(9, 0)
    assert qh.next_window_end(datetime(2026, 9, 4, 2, 0), start, end) == datetime(2026, 9, 4, 9, 0)
    assert qh.next_window_end(datetime(2026, 9, 4, 23, 30), start, end) == datetime(2026, 9, 5, 9, 0)


def test_parse_hhmm():
    assert qh.parse_hhmm("22:00") == dtime(22, 0)
    assert qh.parse_hhmm("9:05") == dtime(9, 5)
    assert qh.parse_hhmm(None) is None
    assert qh.parse_hhmm("") is None
    assert qh.parse_hhmm("вечером") is None
    assert qh.parse_hhmm("25:00") is None


# ── window_for_city ──────────────────────────────────────────────────────────────────────

def test_window_for_city_toggle_off_returns_none_even_with_hours_set(tmp_path):
    _ready(tmp_path, "test_qh_toggle_off.db")

    async def scenario():
        await db.set_setting("quiet_hours_start", "22:00")
        await db.set_setting("quiet_hours_end", "09:00")
        assert await qh.window_for_city(None) is None

    asyncio.run(scenario())


def test_window_for_city_per_city_hours_differ(tmp_path):
    _ready(tmp_path, "test_qh_percity.db")

    async def scenario():
        await db.set_setting("quiet_hours_enabled", "on")
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("quiet_hours_start", "22:00")
        await db.set_setting("quiet_hours_end", "09:00")
        await db.set_setting(per_city_key("quiet_hours_start", "spb"), "23:00")
        await db.set_setting(per_city_key("quiet_hours_end", "spb"), "08:00")

        assert await qh.window_for_city("msk") == (dtime(22, 0), dtime(9, 0))
        assert await qh.window_for_city("spb") == (dtime(23, 0), dtime(8, 0))

    asyncio.run(scenario())


def test_window_for_city_cities_module_off_uses_global(tmp_path):
    _ready(tmp_path, "test_qh_cities_off.db")

    async def scenario():
        await db.set_setting("quiet_hours_enabled", "on")
        # event_city_enabled НЕ выставляется -> модуль городов выключен
        await db.set_setting("quiet_hours_start", "22:00")
        await db.set_setting("quiet_hours_end", "09:00")
        await db.set_setting(per_city_key("quiet_hours_start", "spb"), "23:30")

        assert await qh.window_for_city("spb") == (dtime(22, 0), dtime(9, 0))

    asyncio.run(scenario())


def test_window_for_city_start_equals_end_is_no_window(tmp_path):
    _ready(tmp_path, "test_qh_percity_same.db")

    async def scenario():
        await db.set_setting("quiet_hours_enabled", "on")
        await db.set_setting("quiet_hours_start", "10:00")
        await db.set_setting("quiet_hours_end", "10:00")
        assert await qh.window_for_city(None) is None

    asyncio.run(scenario())


# ── defer_until ──────────────────────────────────────────────────────────────────────────

def test_defer_until_resolves_city_before_reading_toggle(tmp_path, monkeypatch):
    """Общий тумблер больше не читается раньше города. Резолв, который вернул None,
    оставляет общий «выкл» — слать сразу."""
    _ready(tmp_path, "test_qh_defer_off.db")

    calls = []

    async def fake_resolve(uid):
        calls.append(uid)
        return None

    monkeypatch.setattr(qh, "_resolve_delegate_city", fake_resolve)

    async def scenario():
        return await qh.defer_until(datetime(2026, 9, 4, 23, 0), DELEGATE)

    assert asyncio.run(scenario()) is None
    assert calls == [DELEGATE]


def test_quiet_hours_web_facing_functions_never_import_game_digest_or_scheduler():
    """Инвариант 1 докстринга модуля: путь, которым идёт веб-процесс (defer_until и всё, что
    его вызывает), не тянет aiogram даже ленивым импортом внутри функции — только flush_due и
    её приватные помощники (вызывает исключительно бот) вправе это делать."""
    import inspect
    web_facing = [
        qh.window_for_city, qh.defer_until, qh._resolve_delegate_city,
        qh.enqueue, qh.manager_notice, qh.queued_count, qh.serialize_markup,
        qh._send_or_queue, qh.send_or_queue_text, qh.send_or_queue_text_due,
        qh.send_or_queue_media, qh.send_or_queue_copy, qh.send_or_queue_poll,
    ]
    for func in web_facing:
        lines = [ln.strip() for ln in inspect.getsource(func).splitlines()]
        import_lines = [ln for ln in lines if ln.startswith("import ") or ln.startswith("from ")]
        joined = " ".join(import_lines)
        assert "game_digest" not in joined, (func.__name__, import_lines)
        assert "scheduler" not in joined, (func.__name__, import_lines)


def test_defer_until_in_window_returns_next_end_for_delegate_city(tmp_path):
    _ready(tmp_path, "test_qh_defer_in.db")

    async def scenario():
        await db.add_user({
            "telegram_id": DELEGATE, "event_city": "spb",
            "registration_date": "2026-09-04 00:00:00",
        })
        await db.set_setting("quiet_hours_enabled", "on")
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("quiet_hours_start", "22:00")
        await db.set_setting("quiet_hours_end", "09:00")
        await db.set_setting(per_city_key("quiet_hours_end", "spb"), "08:00")

        due = await qh.defer_until(datetime(2026, 9, 4, 23, 0), DELEGATE)
        assert due == datetime(2026, 9, 5, 8, 0)  # городской конец окна, не глобальный

    asyncio.run(scenario())


def test_defer_until_outside_window_returns_none(tmp_path):
    _ready(tmp_path, "test_qh_defer_out.db")

    async def scenario():
        await db.add_user({
            "telegram_id": DELEGATE, "event_city": "spb",
            "registration_date": "2026-09-04 00:00:00",
        })
        await db.set_setting("quiet_hours_enabled", "on")
        await db.set_setting("quiet_hours_start", "22:00")
        await db.set_setting("quiet_hours_end", "09:00")

        due = await qh.defer_until(datetime(2026, 9, 4, 12, 0), DELEGATE)
        assert due is None

    asyncio.run(scenario())


# ── enqueue / дедуп ──────────────────────────────────────────────────────────────────────

def test_enqueue_replace_keeps_one_row_per_user_and_kind(tmp_path):
    _ready(tmp_path, "test_qh_enqueue_replace.db")

    async def scenario():
        now = datetime(2026, 9, 4, 23, 0)
        due = datetime(2026, 9, 5, 9, 0)
        await qh.enqueue(DELEGATE, qh.KIND_APPLICATION_DECISION, {"status": "approved"}, due, now)
        await qh.enqueue(DELEGATE, qh.KIND_APPLICATION_DECISION, {"status": "rejected"}, due, now)
        rows = await db.list_due_delayed_notifications(due.strftime("%Y-%m-%d %H:%M:%S"))
        assert len(rows) == 1
        assert rows[0]["payload"]["status"] == "rejected"

    asyncio.run(scenario())


def test_enqueue_non_replaceable_kind_accumulates(tmp_path):
    _ready(tmp_path, "test_qh_enqueue_accum.db")

    async def scenario():
        now = datetime(2026, 9, 4, 23, 0)
        due = datetime(2026, 9, 5, 9, 0)
        await qh.enqueue(DELEGATE, qh.KIND_TEXT, {"text": "first"}, due, now)
        await qh.enqueue(DELEGATE, qh.KIND_TEXT, {"text": "second"}, due, now)
        rows = await db.list_due_delayed_notifications(due.strftime("%Y-%m-%d %H:%M:%S"))
        assert len(rows) == 2

    asyncio.run(scenario())


def test_enqueue_replace_does_not_touch_already_sent_rows(tmp_path):
    _ready(tmp_path, "test_qh_enqueue_sent.db")

    async def scenario():
        now = datetime(2026, 9, 4, 23, 0)
        due = datetime(2026, 9, 5, 9, 0)
        row_id = await qh.enqueue(
            DELEGATE, qh.KIND_APPLICATION_DECISION, {"status": "approved"}, due, now,
        )
        await db.mark_delayed_notification_sent(row_id, "2026-09-05 09:00:00")
        await qh.enqueue(DELEGATE, qh.KIND_APPLICATION_DECISION, {"status": "rejected"}, due, now)
        rows = await db.list_due_delayed_notifications(due.strftime("%Y-%m-%d %H:%M:%S"))
        assert len(rows) == 1
        assert rows[0]["payload"]["status"] == "rejected"
        assert await db.count_pending_delayed_notifications() == 1

    asyncio.run(scenario())


# ── flush_due / джоба ────────────────────────────────────────────────────────────────────

class _FakeBot:
    def __init__(self):
        self.sent = []
        self.sent_full = []

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        # `sent` — историческая тройка (её ждут тесты ниже); `sent_full` добавлена 16.09
        # вместе с клавиатурой в очереди (kind text_html несёт reply_markup).
        self.sent.append((chat_id, text, parse_mode))
        self.sent_full.append((chat_id, text, parse_mode, reply_markup))


def test_flush_due_sends_only_due_rows_and_marks_sent(tmp_path):
    _ready(tmp_path, "test_qh_flush.db")
    from services import scheduler as sched
    bot = _FakeBot()
    sched._bot = bot

    async def scenario():
        now = datetime(2026, 9, 5, 9, 0)
        await qh.enqueue(DELEGATE, qh.KIND_TEXT, {"text": "due"}, now - timedelta(minutes=1), now)
        await qh.enqueue(DELEGATE + 1, qh.KIND_TEXT, {"text": "not yet"}, now + timedelta(hours=1), now)
        sent_count = await qh.flush_due(now)
        assert sent_count == 1
        assert bot.sent == [(DELEGATE, "due", "HTML")]
        assert await db.count_pending_delayed_notifications() == 1

    asyncio.run(scenario())


def test_flush_due_unknown_kind_marked_error_never_executed(tmp_path):
    _ready(tmp_path, "test_qh_flush_unknown.db")
    from services import scheduler as sched
    bot = _FakeBot()
    sched._bot = bot

    async def scenario():
        now = datetime(2026, 9, 5, 9, 0)
        await qh.enqueue(DELEGATE, "some_future_kind", {"x": 1}, now - timedelta(minutes=1), now)
        sent_count = await qh.flush_due(now)
        assert sent_count == 1
        assert bot.sent == []
        assert await db.count_pending_delayed_notifications() == 0

    asyncio.run(scenario())


def test_flush_due_twice_does_not_resend(tmp_path):
    _ready(tmp_path, "test_qh_flush_twice.db")
    from services import scheduler as sched
    bot = _FakeBot()
    sched._bot = bot

    async def scenario():
        now = datetime(2026, 9, 5, 9, 0)
        await qh.enqueue(DELEGATE, qh.KIND_TEXT, {"text": "once"}, now - timedelta(minutes=1), now)
        first = await qh.flush_due(now)
        second = await qh.flush_due(now)
        assert first == 1
        assert second == 0
        assert len(bot.sent) == 1

    asyncio.run(scenario())


def test_queued_count_matches_pending(tmp_path):
    _ready(tmp_path, "test_qh_count.db")

    async def scenario():
        now = datetime(2026, 9, 4, 23, 0)
        due = datetime(2026, 9, 5, 9, 0)
        assert await qh.queued_count() == 0
        await qh.enqueue(DELEGATE, qh.KIND_TEXT, {"text": "a"}, due, now)
        assert await qh.queued_count() == 1

    asyncio.run(scenario())


# ── Task 4: гейма, ручные монеты, напоминания ─────────────────────────────────────────────

import tests.test_gamification_review_phase9 as gr_mod
from handlers import admin as admin_mod
from handlers.game import admin_gamification


async def _set_quiet_hours_on_all_day():
    await db.set_setting("quiet_hours_enabled", "on")
    await db.set_setting("quiet_hours_start", "00:00")
    await db.set_setting("quiet_hours_end", "23:59")


def test_grev_approve_default_amount_in_quiet_hours_queues_not_sends(tmp_path):
    gr_mod._db_ready(tmp_path)
    task_id = gr_mod._seed_task(coins=10)
    sub_id = gr_mod._seed_submission(task_id)

    async def scenario():
        await _set_quiet_hours_on_all_day()
        callback = gr_mod.FakeCallback(f"grev_approve:{sub_id}")
        state = gr_mod._new_state()
        await admin_gamification.grev_approve(callback, state)
        assert callback.message.bot.sent == []
        assert await qh.queued_count() == 1
        # монеты и статус не отложены -- только пуш
        submission = await db.get_submission(sub_id)
        assert submission["status"] == "approved"
        assert await db.get_balance(gr_mod.DELEGATE_ID) == 10

    asyncio.run(scenario())


def test_grev_approve_custom_amount_in_quiet_hours_queues_not_sends(tmp_path):
    gr_mod._db_ready(tmp_path)
    task_id = gr_mod._seed_task(coins=5)
    sub_id = gr_mod._seed_submission(task_id)

    async def scenario():
        await _set_quiet_hours_on_all_day()
        state = gr_mod._new_state()
        await admin_gamification.grev_approve_custom_start(
            gr_mod.FakeCallback(f"grev_approve_custom:{sub_id}"), state,
        )
        amount_msg = gr_mod.FakeMessage(text="45")
        await admin_gamification.grev_approve_amount_step(amount_msg, state)
        assert amount_msg.bot.sent == []
        assert await qh.queued_count() == 1

    asyncio.run(scenario())


def test_grev_reject_reason_in_quiet_hours_queues_not_sends(tmp_path):
    gr_mod._db_ready(tmp_path)
    task_id = gr_mod._seed_task(coins=10)
    sub_id = gr_mod._seed_submission(task_id)

    async def scenario():
        await _set_quiet_hours_on_all_day()
        state = gr_mod._new_state()
        await state.update_data(grev_submission_id=sub_id)
        from handlers.states import GameReview
        await state.set_state(GameReview.reject_reason)
        msg = gr_mod.FakeMessage(text="не по теме")
        await admin_gamification.grev_reject_reason(msg, state)
        assert msg.bot.sent == []
        assert await qh.queued_count() == 1

    asyncio.run(scenario())


def test_two_game_approvals_same_night_both_queued_and_both_flushed(tmp_path):
    """kind text_html НЕ схлопывается (REPLACEABLE_KINDS не содержит его) -- вторая сдача той
    же ночью даёт ВТОРУЮ строку, утром уходят оба сообщения."""
    gr_mod._db_ready(tmp_path)
    task1 = gr_mod._seed_task(text="Задание А", coins=10)
    task2 = gr_mod._seed_task(text="Задание Б", coins=20)
    sub1 = gr_mod._seed_submission(task1, user_id=gr_mod.DELEGATE_ID)
    sub2 = gr_mod._seed_submission(task2, user_id=gr_mod.DELEGATE_ID)

    async def scenario():
        await _set_quiet_hours_on_all_day()
        state = gr_mod._new_state()
        await admin_gamification.grev_approve(gr_mod.FakeCallback(f"grev_approve:{sub1}"), state)
        await admin_gamification.grev_approve(gr_mod.FakeCallback(f"grev_approve:{sub2}"), state)
        assert await qh.queued_count() == 2

        from services import scheduler as sched
        bot = _FakeBot()
        sched._bot = bot
        sent = await qh.flush_due(datetime(2030, 1, 1))
        assert sent == 2
        assert len(bot.sent) == 2

    asyncio.run(scenario())


def test_notify_manual_coins_in_quiet_hours_returns_true_and_queues(tmp_path):
    _ready(tmp_path, "test_qh_manual_coins.db")

    async def scenario():
        await _set_quiet_hours_on_all_day()
        bot = _FakeBot()
        ok = await admin_mod._notify_manual_coins(bot, DELEGATE, 5, "молодец", 10)
        assert ok is True
        assert bot.sent == []
        assert await qh.queued_count() == 1

    asyncio.run(scenario())


def test_notify_manual_coins_toggle_off_sends_immediately(tmp_path):
    _ready(tmp_path, "test_qh_manual_coins_off.db")

    async def scenario():
        bot = _FakeBot()
        ok = await admin_mod._notify_manual_coins(bot, DELEGATE, 5, "молодец", 10)
        assert ok is True
        assert len(bot.sent) == 1
        assert await qh.queued_count() == 0

    asyncio.run(scenario())


def test_send_payment_reminder_in_quiet_hours_reschedules_self(tmp_path, monkeypatch):
    _ready(tmp_path, "test_qh_payment_reminder.db")
    from services import scheduler as sched
    from tests.test_game_submit_digest_260822 import _FakeScheduler

    fake_sched = _FakeScheduler()
    bot = _FakeBot()
    monkeypatch.setattr(sched, "_now_moscow_naive", lambda: datetime(2027, 4, 14, 15))
    monkeypatch.setattr(sched, "_scheduler", fake_sched)
    monkeypatch.setattr(sched, "_bot", bot)

    async def scenario():
        await db.add_user({
            "telegram_id": DELEGATE, "registration_date": "2026-09-04 00:00:00",
        })
        async with db._connect() as conn:
            await conn.execute(
                "UPDATE users SET payment_status='not_paid', payment_option='A' "
                "WHERE telegram_id=?",
                (DELEGATE,),
            )
            await conn.commit()
        await _set_quiet_hours_on_all_day()
        await db.set_setting("payment_deadline", "17.04.2027 15:00")
        await db.set_setting("payment_enabled", "on")
        await db.set_user_status(DELEGATE, "pending")
        assert (await db.get_user(DELEGATE))["status"] == "pending"
        await sched.send_payment_reminder(DELEGATE)
        assert not fake_sched.add_calls and not bot.sent
        await db.set_user_status(DELEGATE, "approved")
        assert (await db.get_user(DELEGATE))["status"] == "approved"
        await sched.send_payment_reminder(DELEGATE)

    asyncio.run(scenario())
    assert bot.sent == []
    assert fake_sched.add_calls, "джоба обязана перевзвестись, а не пропасть"
    _func, trigger, kw = fake_sched.add_calls[-1]
    assert trigger == "date"
    assert kw["id"].startswith(f"pay_reminder_{DELEGATE}_")
    assert kw["args"] == [DELEGATE]


def test_nudge_in_quiet_hours_skips_without_marking(tmp_path, monkeypatch):
    _ready(tmp_path, "test_qh_nudge.db")
    from services import scheduler as sched
    from database import db as db_mod

    marked, sent = [], []

    async def fake_get_candidates(_cutoff):
        return [DELEGATE]

    async def fake_mark_nudged(uid):
        marked.append(uid)

    async def fake_get_setting(key):
        return {"nudge_enabled": "on", "nudge_after_minutes": "120", "nudge_text": "Продолжите"}.get(key)

    class _FakeMeBot:
        async def get_me(self):
            class _Me:
                username = "test_bot"
            return _Me()

        async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
            sent.append((chat_id, text))

    monkeypatch.setattr(db_mod, "get_nudge_candidates", fake_get_candidates)
    monkeypatch.setattr(db_mod, "mark_nudged", fake_mark_nudged)
    monkeypatch.setattr(sched, "get_setting", fake_get_setting)
    sched._bot = _FakeMeBot()

    async def scenario():
        await _set_quiet_hours_on_all_day()
        await sched.nudge_incomplete_registrations()

    asyncio.run(scenario())
    assert sent == []
    assert marked == []


# ── Task 5: предупреждение о рассылке, «в очереди: N», разделы ────────────────────────────

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from handlers.comms import admin_broadcasts
from handlers.states import Broadcast
import handlers.settings.admin_sections as sections_mod
from tests.test_roles_phase8 import ADMIN_ID as _ROLES_ADMIN_ID, _roles_ready
from tests._dbtpl import fast_init_db


def _bcast_state(uid=1) -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


class _BcastFakeMessage:
    def __init__(self, text=None):
        self.text = text
        self.answers_sent = []
        self.markups = []
        self.deleted = False

    async def answer(self, text, parse_mode=None, reply_markup=None):
        self.answers_sent.append(text)
        self.markups.append(reply_markup)

    async def delete(self):
        self.deleted = True


class _BcastFakeCallback:
    def __init__(self, data):
        self.data = data
        self.message = _BcastFakeMessage()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


def _flat_bcast_callback_data(markup):
    return [btn.callback_data for row in markup.inline_keyboard for btn in row]


def test_broadcast_schedule_in_quiet_hours_asks_shift_or_keep(tmp_path, monkeypatch):
    _ready(tmp_path, "test_qh_bcast_ask.db")
    orig = admin_broadcasts._now_moscow_naive
    admin_broadcasts._now_moscow_naive = lambda: datetime(2026, 7, 1, 10, 0)

    async def scenario():
        await db.set_setting("quiet_hours_enabled", "on")
        await db.set_setting("quiet_hours_start", "22:00")
        await db.set_setting("quiet_hours_end", "09:00")
        state = _bcast_state()
        await state.set_state(Broadcast.schedule_when)
        msg = _BcastFakeMessage(text="01.07.2026 23:00")
        await admin_broadcasts.broadcast_schedule_when(msg, state)

        assert await state.get_state() == Broadcast.schedule_when, "остаёмся на шаге, ждём выбор"
        assert "тихие часы" in msg.answers_sent[-1].lower()
        kb = msg.markups[-1]
        cbs = _flat_bcast_callback_data(kb)
        assert "bcast_quiet:shift" in cbs and "bcast_quiet:keep" in cbs

        data = await state.get_data()
        assert data["schedule_dt_pending"] == "2026-07-01 23:00:00"
        assert data["schedule_dt_shift"] == "2026-07-02 09:00:00"

    try:
        asyncio.run(scenario())
    finally:
        admin_broadcasts._now_moscow_naive = orig


def test_broadcast_schedule_quiet_shift_rewrites_to_window_end(tmp_path, monkeypatch):
    _ready(tmp_path, "test_qh_bcast_shift.db")
    orig = admin_broadcasts._now_moscow_naive
    admin_broadcasts._now_moscow_naive = lambda: datetime(2026, 7, 1, 10, 0)

    async def scenario():
        await db.set_setting("quiet_hours_enabled", "on")
        await db.set_setting("quiet_hours_start", "22:00")
        await db.set_setting("quiet_hours_end", "09:00")
        state = _bcast_state()
        await state.set_state(Broadcast.schedule_when)
        msg = _BcastFakeMessage(text="01.07.2026 23:00")
        await admin_broadcasts.broadcast_schedule_when(msg, state)

        callback = _BcastFakeCallback("bcast_quiet:shift")
        await admin_broadcasts.broadcast_schedule_quiet_choice(callback, state)
        assert await state.get_state() == Broadcast.schedule_message
        data = await state.get_data()
        assert data["schedule_dt"] == "2026-07-02 09:00:00"

    try:
        asyncio.run(scenario())
    finally:
        admin_broadcasts._now_moscow_naive = orig


def test_broadcast_schedule_quiet_keep_preserves_entered_time(tmp_path, monkeypatch):
    _ready(tmp_path, "test_qh_bcast_keep.db")
    orig = admin_broadcasts._now_moscow_naive
    admin_broadcasts._now_moscow_naive = lambda: datetime(2026, 7, 1, 10, 0)

    async def scenario():
        await db.set_setting("quiet_hours_enabled", "on")
        await db.set_setting("quiet_hours_start", "22:00")
        await db.set_setting("quiet_hours_end", "09:00")
        state = _bcast_state()
        await state.set_state(Broadcast.schedule_when)
        msg = _BcastFakeMessage(text="01.07.2026 23:00")
        await admin_broadcasts.broadcast_schedule_when(msg, state)

        callback = _BcastFakeCallback("bcast_quiet:keep")
        await admin_broadcasts.broadcast_schedule_quiet_choice(callback, state)
        assert await state.get_state() == Broadcast.schedule_message
        data = await state.get_data()
        assert data["schedule_dt"] == "2026-07-01 23:00:00"

    try:
        asyncio.run(scenario())
    finally:
        admin_broadcasts._now_moscow_naive = orig


def test_broadcast_schedule_toggle_off_no_question(tmp_path, monkeypatch):
    _ready(tmp_path, "test_qh_bcast_off.db")
    orig = admin_broadcasts._now_moscow_naive
    admin_broadcasts._now_moscow_naive = lambda: datetime(2026, 7, 1, 10, 0)

    async def scenario():
        state = _bcast_state()
        await state.set_state(Broadcast.schedule_when)
        msg = _BcastFakeMessage(text="01.07.2026 23:00")
        await admin_broadcasts.broadcast_schedule_when(msg, state)
        assert await state.get_state() == Broadcast.schedule_message
        assert "тихие часы" not in msg.answers_sent[-1].lower()

    try:
        asyncio.run(scenario())
    finally:
        admin_broadcasts._now_moscow_naive = orig


def test_settings_hints_quiet_queue_only_when_nonempty(tmp_path):
    _ready(tmp_path, "test_qh_hints.db")

    async def scenario():
        from miniapp.routers.settings import _quiet_queue_hint
        assert await _quiet_queue_hint() is None
        await qh.enqueue(DELEGATE, qh.KIND_TEXT, {"text": "x"}, datetime(2026, 9, 5, 9, 0), datetime(2026, 9, 4, 23, 0))
        hint = await _quiet_queue_hint()
        assert hint is not None
        assert "1" in hint["text"]
        assert hint["hash"] == "#/settings"

    asyncio.run(scenario())


def test_apps_section_shows_queue_counter_only_when_nonzero(tmp_path):
    _roles_ready(tmp_path)

    async def scenario():
        text0, _ = await sections_mod.section_screen(_ROLES_ADMIN_ID, "apps")
        assert "в очереди" not in text0

        await qh.enqueue(DELEGATE, qh.KIND_TEXT, {"text": "x"}, datetime(2026, 9, 5, 9, 0), datetime(2026, 9, 4, 23, 0))

        text1, _ = await sections_mod.section_screen(_ROLES_ADMIN_ID, "apps")
        assert "🌙 Тихие часы: в очереди 1" in text1

    asyncio.run(scenario())


def test_nudge_toggle_off_sends_and_marks_as_before(tmp_path, monkeypatch):
    _ready(tmp_path, "test_qh_nudge_off.db")
    from services import scheduler as sched
    from database import db as db_mod

    marked, sent = [], []

    async def fake_get_candidates(_cutoff):
        return [DELEGATE]

    async def fake_mark_nudged(uid):
        marked.append(uid)

    async def fake_started(tid):
        return {"telegram_id": tid, "event_city": None, "started_at": "2020-01-01 00:00:00"}

    async def fake_city_setting(key, city_code=None):
        return {"nudge_enabled": "on", "nudge_after_minutes": "120", "nudge_text": "Продолжите"}.get(key)

    async def fake_get_reg_draft(_tid):
        return {"updated_at": "2020-01-01 00:00:00"}

    class _FakeMeBot:
        async def get_me(self):
            class _Me:
                username = "test_bot"
            return _Me()

        async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
            sent.append((chat_id, text))

    monkeypatch.setattr(db_mod, "get_nudge_candidates", fake_get_candidates)
    monkeypatch.setattr(db_mod, "mark_nudged", fake_mark_nudged)
    monkeypatch.setattr(db_mod, "get_reg_started_by_id", fake_started)
    monkeypatch.setattr(db_mod, "get_reg_draft", fake_get_reg_draft)
    monkeypatch.setattr(sched, "get_setting_typed_for_city", fake_city_setting)
    sched._bot = _FakeMeBot()

    asyncio.run(sched.nudge_incomplete_registrations())
    assert sent == [(DELEGATE, "Продолжите")]
    assert marked == [DELEGATE]
