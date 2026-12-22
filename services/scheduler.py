"""Phase 3: persistent AsyncIOScheduler (SCHED-01) + interval jobs (SCHED-03, VERIF refresh).

Tech-stack lock (CLAUDE.md): APScheduler 3.x `AsyncIOScheduler` + `SQLAlchemyJobStore`
on a SEPARATE sqlite file (data/jobs.sqlite), never forum.db (Pitfall 2). Do NOT use the
APScheduler-4.0 API, the in-memory job store, or the thread-based (background) scheduler
— see CLAUDE.md "What NOT to Use".

Job targets are module-level coroutines taking only picklable primitives (an int id /
no args) — never a Bot/closure (Pitfall 3). The Bot is injected once via a module global.
"""
import asyncio
import html
import json
import logging
import os
import time
from datetime import datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from config import config
from database.db import get_setting
from domain.cities import get_setting_typed_for_city
from domain.settings.schema import get_setting_typed
from services.infra.timeutil import MOSCOW_TZ, msk_now

logger = logging.getLogger(__name__)

_JOBSTORE_URL = "sqlite:///data/jobs.sqlite"

# TZFIX-260816: the scheduler pin below (init_scheduler) and _now_moscow_naive() read the SAME
# MOSCOW_TZ constant, so they structurally cannot drift apart — that drift (pin=Moscow,
# checks=container clock/UTC) was exactly the bug this fix closes. See .planning/TZFIX-260816.md.
# Quick 260904-kk6 (Q1): the literal itself now lives in `services/infra/timeutil.py` (leaf module,
# no aiogram import) — `services/comms/questions.py::format_stamp` needs it too and cannot import
# this module (aiogram + APScheduler), and the "exactly one literal" guard
# (tests/test_timezone_fix_260816.py::test_moscow_literal_declared_exactly_once) forbids a
# second copy. This is a re-export, not a second source of truth.

# Night review 260816 (review/services.md #2, #4). ONE source for the misfire grace: it feeds
# both `job_defaults` below and the staleness threshold in reconcile_scheduled_broadcasts(), so
# the reconciliation cannot drift away from the grace the executor actually enforces.
_MISFIRE_GRACE_SECONDS = 86400
# How soon after boot an interval job whose saved run time already passed is caught up. Not
# "right now": it keeps the first run from colliding with startup (long polling still coming up).
_BOOT_CATCHUP = timedelta(minutes=2)
# Review 260817 §B2 (п.10): a 'sending' broadcast row older than this is treated as a crashed
# send and reclaimed at boot (reconcile_scheduled_broadcasts → db.reclaim_stale_sending). The
# re-run is idempotent per recipient (scheduled_broadcast_deliveries), so the threshold only
# guards against reclaiming a send that is genuinely still running in a sibling process
# (rolling restart), not against double delivery.
_STALE_SENDING_MINUTES = 10

# Injected once at startup. Job coroutines read these module globals — never receive
# a Bot as an arg (keeps persisted job args picklable, Pitfall 3).
_scheduler: AsyncIOScheduler | None = None
_bot = None


# ── Pure helpers (no async, no DB — the unit-test surface) ────────────────────

def _int_or_default(raw, default: int) -> int:
    """Positive int or default. None/empty/garbage/<=0 -> default."""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _interval_matches(job, interval: timedelta) -> bool:
    """True only if `job` is an existing interval job running on exactly `interval`.

    Deliberately duck-typed (getattr, no isinstance against APScheduler classes): the only
    thing that matters is that the persisted trigger fires on the same period, so its saved
    `next_run_time` is still meaningful. Anything else — no job, a date trigger, a period the
    manager has since changed in the settings — is False, and the schedule is recomputed.
    """
    trigger = getattr(job, "trigger", None)
    return bool(getattr(trigger, "interval", None) == interval)


def _parse_schedule_dt(raw):
    """Parse admin datetime 'ДД.ММ.ГГГГ ЧЧ:ММ' -> datetime; None on bad input.

    # REG-02: sweep_payment_overdue no longer calls this directly for payment_deadline
    # (reads via get_setting_typed instead) — retained as the parse oracle for
    # tests/test_settings_consumers_phase6.py and tests/test_settings_groups_c0x.py.
    """
    try:
        return datetime.strptime(raw.strip(), "%d.%m.%Y %H:%M")
    except (TypeError, ValueError, AttributeError):
        return None


def _fmt_dt(dt: datetime) -> str:
    """ISO storage format matching db.py ('%Y-%m-%d %H:%M:%S'), lexicographic-safe."""
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def when_from_fsm(raw):
    """Дата из FSM. В SQLite лежит строка _fmt_dt; старый объект datetime тоже принимаем."""
    if isinstance(raw, datetime):
        return raw
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _now_moscow_naive() -> datetime:
    """TZFIX-260816: naive (tzinfo=None) Moscow wall-clock time.

    Naive because it is compared against naive admin input (`_parse_schedule_dt`) and naive
    values pulled from settings — the same shape the scheduler pin in `init_scheduler` (MOSCOW_TZ,
    ~line 98) already expects. The bug this fixes: the container clock (python:3.11-slim, no
    ENV TZ) runs on UTC, while the scheduler is pinned to Europe/Moscow. A bare `datetime.now()`
    reads the container's UTC clock, so in the 3-hour window between UTC and MSK wall-clock, a
    validation that should reject a past broadcast/deadline time instead let it through — and
    `misfire_grace_time=86400` then fired the stale job immediately to the whole audience.

    Quick 260912-mcj: семья меток времени, которую бот сам стамповал (`reg_started.started_at`
    и вся остальная семья naive-local в `database/db.py`), теперь ТОЖЕ московская
    (`services.infra.timeutil.msk_now()`), а не часы контейнера — поэтому сравнивать с ней НУЖНО
    именно этим хелпером (см. `_nudge_cutoff` ниже — прежний запрет снят вместе со сменой
    зоны хранения).
    """
    return msk_now()


def _nudge_cutoff(now: datetime, minutes: int) -> str:
    """now minus `minutes`, ISO-formatted — the started_at threshold for the scan.

    Quick 260912-mcj: `reg_started.started_at` теперь пишется московским `msk_now()` (раньше —
    часами контейнера/UTC на проде), а старые строки сдвинуты одноразовой миграцией квика на
    +3 часа. Обе стороны сравнения обязаны быть на одних часах — `now` сюда приходит из
    `_now_moscow_naive()` (см. вызов в `nudge_incomplete_registrations`). Инверсия решения
    TZFIX-260816 (тогда обе стороны держали на часах контейнера) — не регрессия, а следствие
    смены зоны хранения самой колонки.
    """
    return (now - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def _nudge_enabled(raw) -> bool:
    """on/None -> True, off -> False (default on)."""
    return raw != "off"


# ── Scheduler lifecycle ──────────────────────────────────────────────────────

def get_scheduler() -> AsyncIOScheduler:
    if _scheduler is None:
        raise RuntimeError("Scheduler not initialised — call init_scheduler(bot) first")
    return _scheduler


def get_bot():
    """Тот же Bot, что схватил `init_scheduler` — единственный внешний доступ к модульному
    `_bot` (Pitfall 3: job-таргеты этого файла берут Bot из `_bot` напрямую, а не как
    аргумент). Нужен `chat_tracking.bind_reconcile_job` (квик 260915-twr, D2) — job-таргет
    ДРУГОГО модуля, которому Bot нужен без протаскивания его через picklable-аргументы
    APScheduler; сам `chat_tracking.py` держит импорт этого модуля ленивым (докстринг :1-17,
    aiogram-free)."""
    if _bot is None:
        raise RuntimeError("Scheduler not initialised — call init_scheduler(bot) first")
    return _bot


def _add_interval_job(func, job_id: str, interval: timedelta, *,
                       first_run_delay: timedelta | None = None):
    """Register one interval job, KEEPING the schedule persisted in the jobstore.

    Night review 260816 (review/services.md #2). Why the explicit `next_run_time` is the whole
    point: `add_job` without it lets `_real_add_job` fill in
    `trigger.get_next_fire_time(None, now)` (schedulers/base.py:1068-1071), and an
    `IntervalTrigger` with no `start_date` answers `now + interval`
    (triggers/interval.py:69). With `replace_existing=True` the store is then rewritten via
    `update_job` (schedulers/base.py:1075-1080) — so every boot pushed the next run to
    boot+interval. A bot restarted more often than once a day therefore NEVER ran the 24h
    `sweep_payment_overdue`: nobody was flipped to 'overdue' and the «неоплатившие» segment
    stayed empty.

    Rules:
      * same interval + saved run time still in the future -> reuse it (the fix);
      * same interval + saved run time already passed / missing -> now + `_BOOT_CATCHUP`.
        Passing the past time back would be dropped as a misfire for anything older than
        `misfire_grace_time` (executors/base.py:117-127) — the silent loss we are closing;
      * no job yet, or the manager changed the interval in the settings -> no explicit
        `next_run_time` at all, i.e. byte-for-byte the previous behaviour (boot + new
        interval) — UNLESS `first_run_delay` is given (fourth rule below).
      * (квик 260915-twr, D3) no job yet / interval changed, AND `first_run_delay` is passed ->
        `next_run_time = now + first_run_delay`. For a job whose very first run should not
        wait a full interval (e.g. a 6h chat-membership sweep that should also run 2 minutes
        after boot instead of 6 hours after it). Never applies to the "same interval, reuse
        saved schedule" branch above — the whole point of this function is to NOT overwrite a
        schedule that already lives in the jobstore, and `first_run_delay` only fires the FIRST
        time a job is registered (or after the manager changes its interval).

    Requires the scheduler to be started (paused is enough): while it is STATE_STOPPED,
    `get_job()` only looks at `_pending_jobs` and never reads the jobstore
    (schedulers/base.py:1012-1016).
    """
    kwargs = {}
    existing = _scheduler.get_job(job_id)
    if _interval_matches(existing, interval):
        now = datetime.now(MOSCOW_TZ)
        saved = getattr(existing, "next_run_time", None)
        if saved is not None and saved > now:
            kwargs["next_run_time"] = saved
        else:
            kwargs["next_run_time"] = now + _BOOT_CATCHUP
            logger.info(
                f"Job {job_id}: saved run time {saved} already passed (downtime) — "
                f"catching up at {kwargs['next_run_time']}"
            )
    elif first_run_delay is not None:
        kwargs["next_run_time"] = datetime.now(MOSCOW_TZ) + first_run_delay
    _scheduler.add_job(
        func, "interval", seconds=int(interval.total_seconds()),
        id=job_id, replace_existing=True, **kwargs,
    )


def _setting_interval_jobs() -> dict:
    """Ключ настройки -> джобы, чей интервал он задаёт: (id, функция, единица, дефолт,
    first_run_delay). Функцией, а не константой модуля: цели джоб объявлены ниже по файлу.

    * `incomplete_sync_hours` задаёт ДВЕ джобы: вкладку автоотказов (квик 260923,
      AUTOREJ-REPORT, D-F) обновляем в той же каденции, что «Незавершённые», — отдельного
      ключа нет; джоба автоотказов сама молчит, если auto_reject_sheet_tab пуст.
    * `resume_retry_minutes` (квик 260907-4ai): догрузка резюме, не улетевшего в Nextcloud;
      джоба сама молчит, когда облако не настроено.
    * `chat_refresh_minutes` (квики 260914-rgr / 260915-twr, D3): первый прогон — через
      `_BOOT_CATCHUP`, а не через полный интервал (6 часов), иначе новопривязанный чат молчит
      до вечера; сохранённое в jobstore расписание это не трогает (`_add_interval_job`).
    """
    return {
        "nudge_scan_minutes": (
            ("nudge_scan", nudge_incomplete_registrations, "minutes", 15, None),),
        "allowlist_refresh_minutes": (
            ("allowlist_refresh", allowlist_refresh_job, "minutes", 60, None),),
        "incomplete_sync_hours": (
            ("incomplete_sheet_sync", sync_incomplete_sheet_job, "hours", 2, None),
            ("auto_reject_sheet_sync", sync_auto_reject_sheet_job, "hours", 2, None)),
        "resume_retry_minutes": (
            ("resume_upload_retry", resume_upload_retry_job, "minutes", 10, None),),
        "chat_refresh_minutes": (
            ("chat_membership_refresh", chat_membership_refresh_job, "minutes", 360,
             _BOOT_CATCHUP),),
    }


async def _apply_setting_interval(key: str) -> None:
    """(Пере)ставить джобы ключа на интервал из настроек. Интервал не менялся — джоба и её
    сохранённое расписание остаются как есть (`_add_interval_job`); поменялся — следующий
    прогон через новый интервал от текущего момента (или через `first_run_delay`)."""
    for job_id, func, unit, default, first_run_delay in _setting_interval_jobs()[key]:
        interval = timedelta(**{unit: _int_or_default(await get_setting(key), default)})
        _add_interval_job(func, job_id, interval, first_run_delay=first_run_delay)


async def on_setting_written(key: str) -> None:
    """Хук записи настройки (`settings_audit.run_setting_hooks` — и из бота, и из Mini App
    через очередь): новый интервал фоновой джобы действует сразу, без перезапуска бота."""
    if key == DEADLINE_REMINDER_HOURS_KEY and _scheduler is not None:
        # Срок напоминания о дедлайне: переставить уже стоящие джобы заданий на новый момент.
        await load_deadline_reminder_hours()
        await reconcile_wave_jobs()
        logger.info("Срок напоминания о дедлайне обновлён без перезапуска")
        return
    if key not in _setting_interval_jobs() or _scheduler is None:
        return  # не тайминг, или планировщика нет (веб-процесс, тесты) — интервал возьмёт старт
    await _apply_setting_interval(key)
    logger.info(f"Интервал фоновой джобы по ключу {key} обновлён без перезапуска")


# Идеи №16/№23 бэклога чек-ина (отчёт дня форума / опрос неявившихся): периодическая сверка
# (`_add_interval_job` ниже) требует МОДУЛЬНУЮ функцию, не локальное замыкание — job store
# (SQLAlchemyJobStore) ссылается на джобу по `module:qualname`, а не пиклит замыкание целиком
# (тот же довод, что у остальных целей интервальных джоб этого файла, все — функции верхнего
# уровня). Mini App правит forum_date/тумблеры обеих функций из своего процесса, где
# планировщика нет — тот же довод, что у `checkin_forum_reconcile` выше.
async def _amb_journal_reconcile_job() -> None:
    """Сверка журнала зачётов приглашённых (отзывы, пропущенные строки, места амбассадоров), вторым
    шагом — сверка ступеней амбассадоров.
    Модульная функция: SQLAlchemyJobStore хранит её как module:qualname."""
    try:
        from services.amb.amb_journal import reconcile
        await reconcile()
    except Exception as e:
        logger.error(f"_amb_journal_reconcile_job failed: {e}")
    try:
        # Ступени амбассадоров: дозапись пропущенных и повторная постановка зависших уведомлений.
        from services.amb.amb_tiers import reconcile_tiers
        await reconcile_tiers()
    except Exception as e:
        logger.error(f"_amb_journal_reconcile_job: reconcile_tiers failed: {e}")


async def _reconcile_forum_report_and_poll_job() -> None:
    try:
        from services.forum_day_report import reconcile as _reconcile_day_report
        await _reconcile_day_report()
    except Exception as e:
        logger.error(f"_reconcile_forum_report_and_poll_job: forum_day_report failed: {e}")
    try:
        from services.forum_noshow_poll import reconcile as _reconcile_noshow_poll
        await _reconcile_noshow_poll()
    except Exception as e:
        logger.error(f"_reconcile_forum_report_and_poll_job: forum_noshow_poll failed: {e}")
    try:
        # Трек «региональные форумы → Москва»: та же сверка, зависит от тех же forum_date/
        # тумблеров (плюс собственных двух) — регистрирует и свою one-shot джобу на город, и
        # интервальную джобу сводки менеджеру (`services.regional_noshow_move.reconcile`).
        from services.regional_noshow_move import reconcile as _reconcile_regional_noshow_move
        await _reconcile_regional_noshow_move()
    except Exception as e:
        logger.error(f"_reconcile_forum_report_and_poll_job: regional_noshow_move failed: {e}")


async def init_scheduler(bot):
    """Build the AsyncIOScheduler with a persistent jobstore, register the interval
    jobs, and start it. Date jobs (scheduled broadcasts) auto-restore from the jobstore
    on boot. Returns the running scheduler."""
    global _scheduler, _bot
    _bot = bot
    os.makedirs("data", exist_ok=True)  # jobstore file lives here; SQLAlchemy won't mkdir

    _scheduler = AsyncIOScheduler(
        jobstores={"default": SQLAlchemyJobStore(url=_JOBSTORE_URL)},
        # ME-01: pin the scheduler timezone to Europe/Moscow. Admin-entered times ("14:30") are
        # parsed into NAIVE datetimes and both scheduled targets (broadcast run_date, payment
        # reminders derived from payment_deadline) are absolute wall-clock times the admin means
        # in Moscow time — never now()+offset. Without this pin APScheduler localizes naive
        # run_dates to the container's tzlocal, so a UTC container fires a "14:30" broadcast 3h
        # off the intended Moscow wall-clock. Pinning makes the naive time fire at 14:30 MSK.
        # TZFIX-260816: same MOSCOW_TZ constant now also feeds _now_moscow_naive() below, so this
        # pin and the admin-input validations can no longer read the timezone differently.
        timezone=MOSCOW_TZ,
        # WR-04: 1h grace silently DROPPED any date job (scheduled broadcast / payment
        # reminder) whose run_date passed during >1h of downtime — the job never fired, the
        # broadcast row stayed 'pending' forever, no alert. 24h covers realistic deploy/crash
        # windows; send_payment_reminder self-guards on paid/receipt_sent so a late fire is safe.
        job_defaults={"misfire_grace_time": _MISFIRE_GRACE_SECONDS, "coalesce": True},
    )

    # Night review 260816 (review/services.md #2): started BEFORE the jobs are registered,
    # because while the scheduler is STATE_STOPPED `get_job()` only consults `_pending_jobs`
    # and never opens the jobstore (schedulers/base.py:1012-1016) — the schedule saved by the
    # previous run would be unreadable, and `_add_interval_job` could not preserve it.
    # `paused=True` rather than a plain start(): it brings the jobstore up without waking
    # anything, so there is no window in which an overdue saved job fires a split second
    # before our add_job rewrites it. resume() happens once the whole schedule is assembled.
    _scheduler.start(paused=True)

    # ── interval jobs (registered fresh each boot; replace_existing avoids dupes) ──
    # Интервалы из настроек (догонялка, предотбор, «Незавершённые»/автоотказы, повтор
    # выгрузки резюме, сверка чата) — одной таблицей `_setting_interval_jobs`: её же читает
    # `on_setting_written`, чтобы правка в админке перепланировала джобу без перезапуска.
    for _key in _setting_interval_jobs():
        await _apply_setting_interval(_key)

    # PAY-06: daily overdue sweep (no-op until a payment_deadline is set and passes).
    _add_interval_job(sweep_payment_overdue, "payment_overdue_sweep", timedelta(hours=24))

    # Phase 19 (08, D-01/Pattern 7): разбор miniapp_outbox — побочные эффекты записи из
    # Mini App (уведомление менеджерам о сдаче, пересборка вкладок геймы). 30с — короче
    # остальных интервалов намеренно: делегат ждёт быстрой реакции менеджеров.
    _add_interval_job(miniapp_outbox_drain_job, "miniapp_outbox_drain", timedelta(seconds=30))

    # Нагрузочный прогон 25.09: запись «Пришёл» в лист пачками из очереди sheet_arrival_queue
    # (отметки бота и Mini App). coalesce/max_instances=1 — из job_defaults/умолчаний
    # APScheduler: долгий проход через медленный прокси не наслаивается на следующий.
    _add_interval_job(sheet_arrival_drain_job, "sheet_arrival_drain", timedelta(seconds=30))
    # 29.09: колонка «В чате» — события чата/одобрения/сверки из sheet_chat_queue пачкой. 60 с, а
    # не 30: событие чата не срочное, меньше заходов в квоту Sheets.
    _add_interval_job(sheet_chat_drain_job, "sheet_chat_drain", timedelta(seconds=60))

    # Внешние формы: дочитывание вебхуков, сверка/бэкфилл + позднее сопоставление, опрос Google,
    # зеркало в лист, уведомления пачкой.
    _add_interval_job(ext_forms_pending_job, "ext_forms_pending", timedelta(seconds=30))
    _add_interval_job(
        ext_forms_reconcile_job, "ext_forms_reconcile", timedelta(minutes=10),
        first_run_delay=timedelta(minutes=2),
    )
    _add_interval_job(ext_forms_google_job, "ext_forms_google", timedelta(minutes=5))
    _add_interval_job(ext_forms_sheet_drain_job, "ext_forms_sheet_drain", timedelta(seconds=60))
    _add_interval_job(ext_forms_notify_job, "ext_forms_notify", timedelta(minutes=5))

    # Сверка журнала зачётов приглашённых: отзывы по статусу, недостающие строки за 72 часа,
    # места амбассадоров.
    _add_interval_job(
        _amb_journal_reconcile_job, "amb_journal_reconcile", timedelta(minutes=10),
        first_run_delay=timedelta(minutes=2),
    )

    # Phase 27 (27-03, LANG-04): разбор очереди перевода делегатской анкеты. 30с — тот же
    # интервал, что у miniapp_outbox выше (батч ограничен services/i18n/i18n_worker.py::BATCH_SIZE,
    # инференс — в отдельном потоке, длинный батч не морозит long polling ни на одном тике).
    _add_interval_job(translation_drain_job, "translation_drain", timedelta(seconds=30))

    # Quick 260904-dq1: разбор очереди «🌙 Тихие часы» — каждую минуту, ре-арм на старте не
    # нужен (см. докстринг quiet_hours_flush_job).
    _add_interval_job(quiet_hours_flush_job, "quiet_hours_flush", timedelta(minutes=1))

    # Квик 260927: срок хранения истории рейтинга чата — раз в сутки, первый прогон вскоре после
    # старта (бот, перезапускаемый чаще раза в сутки, иначе не чистил бы никогда).
    _add_interval_job(
        chat_history_prune_job, "chat_history_prune", timedelta(hours=24),
        first_run_delay=_BOOT_CATCHUP,
    )
    # Phase 66: срок журнала действий. Джоба сама выходит, если таблиц ещё нет.
    # Тумблер сбора её не отключает: выключение не должно оставлять старые строки навсегда.
    _add_interval_job(
        analytics_retention_job, "analytics_retention", timedelta(hours=24),
        first_run_delay=_BOOT_CATCHUP,
    )
    # Отложенное удаление служебных уведомлений: одна джоба разбирает очередь в БД
    # (chat_cleanup_queue) — вместо date-джобы на каждое уведомление.
    _add_interval_job(chat_cleanup_drain_job, "chat_cleanup_drain", CHAT_CLEANUP_DRAIN_INTERVAL)

    # Квик 260916: «📊 Итоги дня» — ОДНА cron-джоба на весь бот, время из реестра
    # (daily_digest_time, ЧЧ:ММ МСК). Регистрируется на каждом старте с replace_existing, как
    # интервальные соседи выше; правку времени без перезапуска переносит
    # `services.daily_digest.on_setting_written` (хук записи настройки). Сам тумблер джоба перечитывает у себя
    # внутри: выключенный даёт ранний выход, снимать джобу не нужно.
    from services.daily_digest import JOB_ID as _DIGEST_JOB_ID, daily_digest_job, parse_time
    _digest_hour, _digest_minute = parse_time(await get_setting_typed("daily_digest_time"))
    _scheduler.add_job(
        daily_digest_job, "cron", hour=_digest_hour, minute=_digest_minute,
        id=_DIGEST_JOB_ID, replace_existing=True,
    )

    # «✅ Готовность к форуму»: утреннее напоминание менеджерам о ненастроенном за
    # ready_remind_days дней до даты форума города. Одна cron-джоба, 10:00 МСК, на каждом старте
    # заново (replace_existing); тумблер и окно джоба перечитывает у себя.
    from services.forum.readiness import JOB_ID as _READY_JOB_ID, READY_REMIND_HOUR, readiness_remind_job
    _scheduler.add_job(
        readiness_remind_job, "cron", hour=READY_REMIND_HOUR, minute=0,
        id=_READY_JOB_ID, replace_existing=True,
    )

    # ME-03: re-arm any pending broadcast whose date job was dropped from the jobstore during a
    # downtime longer than misfire_grace — otherwise it stays 'pending' forever and never fires.
    await reconcile_scheduled_broadcasts()
    # Quick 260822: дослать накопленные дайджесты сдач (services/game_digest.py). Ленивый
    # импорт — game_digest сам импортирует этот модуль.
    from services.game_digest import rearm_pending_digests
    await rearm_pending_digests()
    # Квик 260916: то же самое для дайджеста ЗАЯВОК (services/reg_digest.py) — своя очередь,
    # свои джобы reg_digest:{city}. Алиас при импорте: имя функции у обоих модулей одно и то
    # же (родные братья), а второй импорт затёр бы первый.
    from services.reg_digest import rearm_pending_digests as rearm_pending_reg_digests
    await rearm_pending_reg_digests()
    # Опросы: та же реконсиляция для отложенных/недосланных опросов (poll_{id} date jobs).
    await reconcile_scheduled_polls()
    # Phase 32 (32-08, T-32-08-07): то же самое для трёх джоб амбассадорских волн (старт,
    # напоминание о дедлайне, конец волны) — вызывается ПОСЛЕДНЕЙ из реконсиляций namespace'а
    # (после опросов), тот же порядок, что у остальных «дослать пропущенное на старте» шагов.
    await load_deadline_reminder_hours()
    await reconcile_wave_jobs()
    # Форум-ночь п.3 (D-03, идея №2): (пере)ставить джобы рассылки QR перед форумом на каждый
    # город — ленивый импорт, тот же приём, что у соседей выше (services.checkin_broadcast сама
    # не импортирует этот модуль на верхнем уровне, но порядок ленивых импортов внутри
    # init_scheduler держим единообразным).
    from services.checkin_broadcast import reconcile_broadcasts as _reconcile_checkin_qr
    await _reconcile_checkin_qr()
    # D-33 (решение владельца 24.09): то же самое для шпаргалки волонтёра накануне форума —
    # своя джоба на город (checkin_volunteer_guide:{city}), тот же приём, что QR-рассылка выше.
    from services.checkin_volunteer_broadcast import reconcile as _reconcile_volunteer_guide
    await _reconcile_volunteer_guide()
    # Mini App правит forum_date/«🎟 Вход по QR»/время рассылок из своего процесса, где
    # планировщика нет, — поэтому бот сам сверяет обе форумные рассылки раз в 10 минут
    # (идемпотентно: догоны и повторы отсекает schedule_city_jobs/schedule_city_job).
    from services.checkin_broadcast import reconcile_forum_jobs as _reconcile_forum_jobs
    _add_interval_job(_reconcile_forum_jobs, "checkin_forum_reconcile", timedelta(minutes=10))
    # Форум-ночь п.9 (идея №15, D-24): «⭐ Отзыв о сессии одним тапом» — (пере)ставить джобы
    # отзыва всех сессий программы (пересозданный jobs.sqlite/простой дольше misfire_grace),
    # тот же приём, что реконсиляции выше.
    from services.session_feedback import reconcile_all as _reconcile_session_feedback
    await _reconcile_session_feedback()
    # Напоминания о сессиях делегатам (за N минут и утренняя программа) — тот же приём.
    from services.forum.session_remind import reconcile as _reconcile_session_remind
    await _reconcile_session_remind()
    # Идея №16 бэклога чек-ина: «📊 Отчёт дня форума» вечером — (пере)ставить self-rescheduling
    # джобу каждого города на старте, тот же приём, что у соседей выше.
    from services.forum_day_report import reconcile as _reconcile_day_report
    await _reconcile_day_report()
    # Идея №23 бэклога чек-ина: опрос неявившихся «почему не пришёл» — та же реконсиляция.
    from services.forum_noshow_poll import reconcile as _reconcile_noshow_poll
    await _reconcile_noshow_poll()
    # Mini App правит forum_date/тумблеры этих двух функций из своего процесса, где
    # планировщика нет (тот же довод, что у `checkin_forum_reconcile` выше) — периодическая
    # сверка раз в 10 минут через МОДУЛЬНУЮ функцию `_reconcile_forum_report_and_poll_job`
    # (см. её докстринг), идемпотентная (schedule_city_job сама решает, ставить ли и на какой
    # момент).
    _add_interval_job(
        _reconcile_forum_report_and_poll_job, "forum_report_poll_reconcile", timedelta(minutes=10),
    )
    # Квик 260927: еженедельный пост рейтинга в чат города — cron-джоба на город; сверка сразу и
    # раз в 10 минут (день/время/тумблер правит и Mini App, где планировщика нет).
    from services.chat_rating_post import reconcile as _reconcile_chat_rating_post
    await _reconcile_chat_rating_post()
    _add_interval_job(_reconcile_chat_rating_post, "chat_rating_post_reconcile", timedelta(minutes=10))
    # Сертификаты после форума: с момента открытия выдачи — «сертификат готов» каждому, кому
    # положен, один раз, и PDF волонтёра/амбассадора (announce_job, идемпотентна).
    from services.forum.certificates import announce_job as _certificate_announce
    _add_interval_job(_certificate_announce, "certificate_announce", timedelta(minutes=5))
    # Nothing (interval or date) may fire until the whole schedule above is assembled.
    _scheduler.resume()
    _nudge, _allow = _scheduler.get_job("nudge_scan"), _scheduler.get_job("allowlist_refresh")
    logger.info(
        f"Scheduler started (nudge scan every {_nudge.trigger.interval}, "
        f"allowlist refresh every {_allow.trigger.interval})"
    )
    return _scheduler


async def reconcile_scheduled_broadcasts():
    """ME-03: on boot, re-schedule any 'pending' scheduled broadcast whose APScheduler date job
    is missing from the jobstore (dropped because its run_date passed during a downtime longer
    than misfire_grace_time). Re-adding with the stored past run_date lets APScheduler fire it
    within the 24h grace; genuinely stale rows (>24h past) still get re-armed and fire on the
    next tick, converting a silently-lost broadcast into a late one. Fail-soft: never blocks
    startup. A job that is still present in the store is left untouched (no double-fire).

    Night review 260816 (review/services.md #4) — HOW that last promise is kept. Handing the
    executor a run older than `misfire_grace_time` makes it drop the run as a misfire
    (executors/base.py:117-127) and, a date job having no next run, the job is deleted: the row
    stayed 'pending' forever and every boot repeated the same silent drop. So a row older than
    `_MISFIRE_GRACE_SECONDS` is re-armed at now+1min instead — inside the grace, therefore it
    actually fires. Deliberate blast radius: such a broadcast DOES go out to its whole audience
    a minute after the restart, late. That is the documented trade — a late send beats a silent
    loss — and it is logged as a WARNING with the original time.

    The DB row is NOT rewritten: `scheduled_at` keeps what the manager typed, so the /scheduled
    screen (handlers/admin.py:2373, which prints the column verbatim) shows exactly what it
    showed before. Follow-up parked outside this fix: an `expired` status plus an admin screen
    «просроченные рассылки» with «отправить сейчас / отменить» instead of an automatic late send.
    """
    try:
        from database.db import list_pending_broadcasts, reclaim_stale_sending
        # Review 260817 §B2: a row stuck in 'sending' is a send that died mid-loop. Flip it
        # back to 'pending' so the same path below re-arms it; send_scheduled_broadcast skips
        # every chat already checkpointed in scheduled_broadcast_deliveries, so only the unsent
        # tail goes out. Fail-soft on its own so a DB hiccup here cannot block the pending pass.
        try:
            reclaimed = await reclaim_stale_sending(_STALE_SENDING_MINUTES)
            if reclaimed:
                logger.warning(
                    f"reconcile: reclaimed {len(reclaimed)} broadcast(s) stuck in 'sending' "
                    f"for >{_STALE_SENDING_MINUTES}m — resuming the unsent tail: {reclaimed}"
                )
        except Exception as e:
            logger.error(f"reconcile: reclaim_stale_sending failed: {e}")
        pending = await list_pending_broadcasts()
        sched = get_scheduler()
        recovered = 0
        # One "now" for the whole pass, so every row of a boot is measured from the same moment.
        now = _now_moscow_naive()
        for row in pending:
            bid = row["id"]
            if sched.get_job(f"bcast_{bid}") is not None:
                continue  # live job already scheduled — leave it
            try:
                run_at = datetime.strptime(row["scheduled_at"].strip(), "%Y-%m-%d %H:%M:%S")
            except (KeyError, TypeError, ValueError, AttributeError):
                logger.warning(f"reconcile: broadcast {bid} has unparseable scheduled_at — skipped")
                continue
            if (now - run_at).total_seconds() > _MISFIRE_GRACE_SECONDS:
                late_at = now + timedelta(minutes=1)
                logger.warning(
                    f"reconcile: broadcast {bid} scheduled at {row['scheduled_at']} is older "
                    f"than the misfire grace — sending late at {_fmt_dt(late_at)} instead of "
                    f"dropping it silently"
                )
                schedule_broadcast_job(bid, late_at)
            else:
                schedule_broadcast_job(bid, run_at)
            recovered += 1
        if recovered:
            logger.warning(f"Reconciled {recovered} pending broadcast(s) with dropped jobs")
    except Exception as e:
        logger.error(f"reconcile_scheduled_broadcasts failed: {e}")


# ── SCHED-01: scheduled-broadcast date job ───────────────────────────────────

# Night review 260815 (review/services.md #1): a send that dies with TelegramBadRequest
# ("chat not found", deleted account) is just as undeliverable as one that dies with
# TelegramForbiddenError — it only arrives as HTTP 400 instead of 403. Same class of bug the
# 14.08 quick fix `260813-833` closed in `admin_reply_to_question` (see
# handlers/admin.py::_PERMANENT_DELIVERY_ERRORS) — the pattern is copied, not reinvented.
#
# D-01: the WHOLE of TelegramBadRequest counts as permanent, deliberately. It is a wide class
# (it also covers "message is too long" / "can't parse entities"), but every caller here sends a
# FIXED payload to one chat_id: if the 400 came from the text rather than the chat, resending
# the same text to the same chat fails identically — the retry is useless under either reading.
# We do NOT sniff `e.message` for "chat not found": that pins us to Telegram's wording, which
# changes without notice. Transient failures (TelegramRetryAfter, TelegramNetworkError,
# timeouts) keep their own branches below and are still retried.
_PERMANENT_SEND_ERRORS = (TelegramForbiddenError, TelegramBadRequest)


async def _safe_send(send_coro_factory, chat_id, on_permanent_failure=None) -> bool:
    """Run one send with the 429-safe single-retry pattern (D-07/D-08).
    Returns True if delivered (first try or retry), False on genuine failure.

    `TelegramForbiddenError` (user blocked the bot / deactivated account) and
    `TelegramBadRequest` (chat unreachable / deleted account — "chat not found" arrives as
    HTTP 400) are PERMANENT failures: retrying them later can never succeed. Callers that
    would otherwise re-queue the same chat_id forever pass `on_permanent_failure` — an async
    callback run once so they can record the give-up. Without it a blocked user stayed a nudge candidate on every 15-minute
    scan (observed in production: 2934 + 2064 identical ERROR lines for two chat_ids).
    Logged at WARNING, not ERROR — it is a fact about the user, not a bot malfunction."""
    try:
        await send_coro_factory(chat_id)
        return True
    except _PERMANENT_SEND_ERRORS as e:
        logger.warning(f"Scheduled send permanently undeliverable for {chat_id}: {e}")
        if on_permanent_failure is not None:
            try:
                await on_permanent_failure(chat_id)
            except Exception as e2:
                logger.error(f"on_permanent_failure hook failed for {chat_id}: {e2}")
        return False
    except TelegramRetryAfter as e:
        await asyncio.sleep(e.retry_after + 1)
        try:
            await send_coro_factory(chat_id)
            return True
        except Exception as e2:
            logger.error(f"Scheduled send retry failed for {chat_id}: {e2}")
            return False
    except Exception as e:
        logger.error(f"Scheduled send failed for {chat_id}: {e}")
        return False


async def _render_delegate_text(bot, chat_id: int, text):
    """{chat} в письме делегату становится ссылкой на этого человека. Без токена Telegram молчит."""
    from services.chat.city_chat_api import client_from_bot, notify_if_bot_ready
    from services.city_chat_link import render_for_delegate

    return await render_for_delegate(
        text, chat_id, client_from_bot(bot), notify=notify_if_bot_ready,
    )


async def _send_delegate_message(
    chat_id, text, *, bot=None, on_permanent_failure=None, **send_kwargs,
) -> bool:
    """Напоминание делегату: ссылка чата, затем обычный _safe_send. Сообщения админам сюда не идут."""
    sender = bot or _bot
    body = await _render_delegate_text(sender, chat_id, text)

    async def _send(cid, _body=body, _kwargs=send_kwargs):
        await sender.send_message(cid, _body, **_kwargs)

    return await _safe_send(_send, chat_id, on_permanent_failure=on_permanent_failure)


# ── Форум-ночь п.7: «❗ Важное» + «🔕 Не присылать сегодня» — общий хвост доставки ────────────
# Ревью 470ce5e..3703ba4 (находки): пометка важности и предложение «🔕» больше НЕ уходят
# отдельными сообщениями — `bot.copy_message` умеет подменить CAPTION медиа-сообщения (в
# отличие от .text чисто текстового — тот идёт через `bot.send_message` с готовым текстом), а
# `reply_markup` копированием/отправкой поддерживают И send_message, И copy_message — единое
# место правки нашлось. Осталось ровно одно исключение: `bot.send_media_group` не принимает
# `reply_markup` вовсе, поэтому альбом несёт пометку важности ВНУТРИ подписи первого элемента
# (см. `services.comms.broadcast_run.media_from_album_dicts`), а предложение «🔕» для альбома
# по-прежнему отдельное сообщение — но не чаще раза в сутки на получателя (см.
# `send_mute_offer_if_eligible` ниже), а не после КАЖДОЙ неважной альбомной рассылки.
#
# Итог: 1 API-вызов на получателя для text/фото/видео/документа, до 2 — только для альбома в
# редкий день, когда предложение ещё не показывалось.

# Сколько строк журнала отзыва (`broadcast_deliveries`) копить до записи пачкой. Журнал нужен
# только отзыву после рассылки; при крахе процесса теряется не больше этого хвоста.
_JOURNAL_FLUSH_EVERY = 25

MUTE_TODAY_CALLBACK = "bc_mute_today"
UNMUTE_TODAY_CALLBACK = "bc_unmute_today"

# Подписи по умолчанию; сами подписи — настройки `broadcast_(un)mute_button_text` (экран
# «📋 Заявки»), читаются в `mute_button`/`unmute_button`/`load_recipient_langs`.
MUTE_BUTTON_TEXT = "🔕 Не присылать сегодня"
UNMUTE_BUTTON_TEXT = "🔔 Присылать всё"

# D-34 (24.09): дефолт зеркалит registry-ключ `broadcast_mute_offer_text` (domain/settings/schema.py)
# — менеджер правит текст в самом боте, здесь только fail-soft на случай пустого реестра.
_MUTE_OFFER_TEXT = "Сегодня многовато рассылок? Можно отключить необязательные до завтра:"


async def important_prefix() -> str:
    """Пометка важности (реестр `important_broadcast_label`) — теперь ПЕРВАЯ строка самого
    сообщения/подписи, не отдельное сообщение (см. докстринг раздела выше)."""
    label = await get_setting("important_broadcast_label")
    return (label or "❗ Важно").strip() or "❗ Важно"


def apply_important_prefix(content: str | None, important: bool, prefix: str) -> str | None:
    """Склеивает пометку важности С содержимым. `important=False` -> `content` без изменений
    (байт-в-байт для обычных рассылок — ни одной лишней пустой строки). `content` пусто (медиа
    без подписи) -> пометка сама по себе, не пустая строка с двумя переводами строки."""
    if not important:
        return content
    if content:
        return f"{prefix}\n\n{content}"
    return prefix


async def _translated_button(text: str, callback_data: str, chat_id: int) -> InlineKeyboardButton:
    from handlers.i18n import reg_i18n
    from services.i18n import i18n as i18n_service
    lang, tr_map = await i18n_service.context(chat_id)
    return InlineKeyboardButton(text=reg_i18n.tr_text(text, lang, tr_map), callback_data=callback_data)


async def mute_button(chat_id: int) -> InlineKeyboardButton:
    from domain.settings.ui_text_fields import ui_text  # подпись — настройка «📋 Заявки»
    return await _translated_button(await ui_text("broadcast_mute_button_text"), MUTE_TODAY_CALLBACK, chat_id)


class RecipientLangs:
    """Язык и карта перевода получателей рассылки, прочитанные ОДИН раз на рассылку.

    Бенчмарк 25.09 (tools/bench_broadcast.py): `i18n.context(chat_id)` на каждого получателя —
    это 2–3 похода в БД (тумблер языка, `users.lang`, карта переводов), треть времени прогона.
    Здесь то же правило `i18n.delegate_lang`/`load_map`, но тумблер и языки всех читаются одним
    запросом, английская карта — один раз, кнопка «🔕» — одна на язык. Язык, сменённый делегатом
    во время самой рассылки, до конца этой рассылки не подхватывается."""

    def __init__(self, module_on: bool, stored: dict[int, str], tr_map_en: dict[str, str],
                 mute_text: str = MUTE_BUTTON_TEXT):
        self._mute_text = mute_text
        self._module_on = module_on
        self._stored = stored
        self._tr_map_en = tr_map_en
        self._buttons: dict[str, InlineKeyboardButton] = {}
        self._offer_text: str | None = None

    def context(self, chat_id: int) -> tuple[str, dict]:
        from services.i18n import i18n as i18n_service
        lang = i18n_service.resolve_lang(self._module_on, self._stored.get(chat_id), None)
        return lang, (self._tr_map_en if lang == "en" else {})

    def mute_button(self, chat_id: int) -> InlineKeyboardButton:
        from handlers.i18n import reg_i18n
        lang, tr_map = self.context(chat_id)
        button = self._buttons.get(lang)
        if button is None:
            button = InlineKeyboardButton(
                text=reg_i18n.tr_text(self._mute_text, lang, tr_map),
                callback_data=MUTE_TODAY_CALLBACK,
            )
            self._buttons[lang] = button
        return button

    async def mute_offer_text(self) -> str:
        if self._offer_text is None:
            self._offer_text = (
                await get_setting_typed("broadcast_mute_offer_text") or _MUTE_OFFER_TEXT
            )
        return self._offer_text


async def load_recipient_langs() -> RecipientLangs:
    """Fail-soft как у `i18n.delegate_lang`: сбой чтения — всем русский и `logger.error`."""
    from database.db import list_stored_langs
    from services.i18n import i18n as i18n_service
    try:
        module_on = await get_setting_typed("delegate_lang_enabled") == "on"
        stored = await list_stored_langs() if module_on else {}
        tr_map_en = await i18n_service.load_map("en") if module_on else {}
    except Exception:  # noqa: BLE001 — тот же широкий fail-soft, что у delegate_lang
        logger.error("load_recipient_langs: сбой чтения языков получателей", exc_info=True)
        return RecipientLangs(False, {}, {})
    from domain.settings.ui_text_fields import ui_text  # подпись «🔕» — настройка «📋 Заявки»
    try:
        mute_text = await ui_text("broadcast_mute_button_text")
    except Exception:  # noqa: BLE001 — без настройки кнопка с подписью по умолчанию
        logger.error("load_recipient_langs: сбой чтения подписи «🔕»", exc_info=True)
        mute_text = MUTE_BUTTON_TEXT
    return RecipientLangs(module_on, stored, tr_map_en, mute_text)


async def unmute_button(chat_id: int) -> InlineKeyboardButton:
    from domain.settings.ui_text_fields import ui_text
    return await _translated_button(await ui_text("broadcast_unmute_button_text"), UNMUTE_TODAY_CALLBACK, chat_id)


def markup_for_fsm(markup):
    """В FSM — словарь кнопок, не объект aiogram: хранилище сериализует data в JSON."""
    if markup is None or isinstance(markup, dict):
        return markup
    dump = getattr(markup, "model_dump", None)
    if dump is None:
        return markup
    return dump(mode="json")


def markup_from_fsm(raw):
    if not isinstance(raw, dict):
        return raw
    return InlineKeyboardMarkup.model_validate(raw)


async def recipient_markup(
    chat_id: int, important: bool, base_markup: InlineKeyboardMarkup | None = None,
    langs: RecipientLangs | None = None,
) -> InlineKeyboardMarkup | None:
    """Клавиатура ПОЛУЧАТЕЛЯ рассылки: собственная клавиатура менеджера (`base_markup`, если
    есть — например, пересланный пост с кнопками-ссылками) + строка «🔕» ПОСЛЕДНЕЙ, когда
    рассылка неважная. Кнопка ВНУТРИ клавиатуры самой рассылки, не отдельным сообщением —
    правит находку ревью «предложение шлётся после каждой рассылки» (было — спам ×2 на каждую
    неважную рассылку). `None`, если добавить нечего (нет ни своей клавиатуры, ни повода
    предложить «🔕»).

    D-30 (решение владельца 24.09): кнопка доступна ВЕСЬ СЕЗОН, не только в день форума —
    раньше гейт `offer_mute_today_if_forum_day` показывал её только в день форума города
    получателя («иначе кнопка лишняя»), но заглушка полезна и вне форумных дней (например,
    делегат хочет не получать анонсы до самого события). Гейт убран целиком.

    `langs` — языки, прочитанные один раз на рассылку (`load_recipient_langs`); без него язык
    читается из БД на этого получателя, как раньше."""
    rows = [list(row) for row in (base_markup.inline_keyboard if base_markup else [])]
    if not important:
        rows.append([langs.mute_button(chat_id) if langs else await mute_button(chat_id)])
    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_mute_offer_if_eligible(
    bot, chat_id: int, important: bool, langs: RecipientLangs | None = None,
) -> int | None:
    """ТОЛЬКО для альбома — `bot.send_media_group` не принимает `reply_markup`, поэтому
    предложение «🔕» для альбомной рассылки остаётся ОТДЕЛЬНЫМ сообщением (в отличие от
    text/фото/видео/документа — там кнопка теперь внутри `recipient_markup`). Не чаще раза в
    сутки (MSK) на получателя (`users.mute_offer_shown_date`) — иначе предложение спамило бы
    после КАЖДОЙ неважной альбомной рассылки за день (находка ревью). Важные рассылки никогда
    не предлагают отключиться (важное приходит всегда).

    D-30 (24.09): весь сезон, не только в день форума — гейт `offer_mute_today_if_forum_day`
    убран, см. докстринг `recipient_markup`."""
    if important:
        return None
    try:
        from database.db import get_mute_offer_shown_ids, mark_mute_offer_shown
        today = _now_moscow_naive().strftime("%Y-%m-%d")
        already_shown = await get_mute_offer_shown_ids(today)
        if chat_id in already_shown:
            return None
        from handlers.i18n import reg_i18n
        from services.i18n import i18n as i18n_service
        if langs is not None:
            lang, tr_map = langs.context(chat_id)
            base_text = await langs.mute_offer_text()
            button = langs.mute_button(chat_id)
        else:
            lang, tr_map = await i18n_service.context(chat_id)
            base_text = await get_setting_typed("broadcast_mute_offer_text") or _MUTE_OFFER_TEXT
            button = await mute_button(chat_id)
        text = reg_i18n.tr_text(base_text, lang, tr_map)
        text = await _render_delegate_text(bot, chat_id, text)
        kb = InlineKeyboardMarkup(inline_keyboard=[[button]])
        msg = await bot.send_message(chat_id, text, reply_markup=kb)
        await mark_mute_offer_shown(chat_id, today)
        return msg.message_id
    except Exception as e:
        logger.warning(f"send_mute_offer_if_eligible({chat_id}) failed: {e}")
        return None


async def send_scheduled_broadcast(broadcast_id: int):
    """Date-job target: read the payload row by id, resolve the audience, send, mark sent.
    Arg is the int id ONLY (picklable) — the Bot comes from the module global."""
    try:
        from database.db import (
            get_scheduled_broadcast, mark_broadcast_sending, mark_broadcast_sent,
            get_all_users_ids, count_and_list_filtered,
            list_delivered_chat_ids, mark_delivery, cleanup_deliveries,
            create_broadcast, set_scheduled_log_broadcast_id,
            record_broadcast_deliveries, finish_broadcast, delivery_writer,
            claim_broadcast_attempt, set_broadcast_attempt, quarantine_attempting,
            save_broadcast_resume,
        )
        row = await get_scheduled_broadcast(broadcast_id)
        if not row or row.get("status") != "pending":
            return
        # ME-02: atomically claim (pending → sending) BEFORE the send loop. If this returns 0
        # another fire already claimed it (double-schedule race), so bail. A crash mid-send
        # leaves it 'sending'; the boot reconciliation reclaims such rows (review 260817 §B2)
        # and this function runs again — idempotently, because every attempt is checkpointed
        # per recipient below and already-handled chats are skipped. The unsent tail is no
        # longer forfeited: it is resumed after the restart.
        if not await mark_broadcast_sending(broadcast_id):
            return

        filter_spec = row.get("filter_spec")
        interview_on = False
        if filter_spec:
            try:
                spec = json.loads(filter_spec)
                from services.comms.broadcast_interview import peel_interview_flag
                interview_on, spec = peel_interview_flag(spec)
                if not spec:
                    target_ids = await get_all_users_ids()
                else:
                    # WR-02: the `exclude` list inside an `event_city` filter is a SNAPSHOT of "the
                    # other known city codes" taken when the manager built the filter. EVENT_CITIES
                    # is an .env list edited between scheduling and sending, so a city added after
                    # scheduling is missing from the frozen exclude — the default-city condition
                    # (`event_city NOT IN (...)`) stops excluding it and its delegates leak into a
                    # broadcast addressed to another city. Re-resolve against the LIVE registry at
                    # send time; the stored exclude is only a fallback for pre-WR-02 rows.
                    from domain.cities import refresh_city_filter_spec
                    spec = refresh_city_filter_spec(spec)
                    if spec is None:
                        # An event_city filter names a code the registry no longer knows. Refuse:
                        # normalizing it would silently redirect the whole broadcast to the DEFAULT
                        # city, which is worse than not sending at all.
                        logger.error(
                            f"Scheduled broadcast {broadcast_id} targets an unknown event_city — "
                            "refusing to send (empty audience)"
                        )
                        target_ids = []
                    else:
                        # Квик 260914-rgr (RGR-01..07): та же забота, что у event_city выше —
                        # карта `chats` внутри спеки delegate_chat пересобирается ЗАНОВО на
                        # момент отправки, а не хранится замороженной со времени планирования.
                        # Выбрано пересобирать (не отдельный `refresh_*_spec`, как у городов) —
                        # проще и честнее: чат, отвязанный между планированием и отправкой, не
                        # должен давать аудиторию «все», а замороженная карта именно так бы и
                        # сделала (пустой EXISTS -> фрагмент "0" -> пустая, но НЕ ошибочная
                        # аудитория есть только если карта пуста целиком, а не устарела).
                        if any(isinstance(f, dict) and f.get("field") == "delegate_chat" for f in spec):
                            from domain.cities import city_scope as _city_scope
                            from services.chat_tracking import bound_chats

                            bound = await bound_chats()
                            chats_payload = []
                            for entry in bound:
                                sc = _city_scope(entry["city"]) if entry["city"] else None
                                chats_payload.append({
                                    "city": entry["city"], "chat_id": entry["chat_id"],
                                    "exclude": list(sc[1]) if sc else [],
                                })
                            spec = [
                                {**f, "chats": chats_payload}
                                if isinstance(f, dict) and f.get("field") == "delegate_chat" else f
                                for f in spec
                            ]
                        target_ids = await count_and_list_filtered(spec)
            except Exception as e:
                logger.error(f"Scheduled broadcast {broadcast_id} bad filter_spec: {e}")
                target_ids = []
        else:
            target_ids = await get_all_users_ids()

        # Менеджер, привязанный к городу, рассылает только своему городу (автор строки).
        from services.comms.broadcast_scope import restrict_to_sender_city
        target_ids = await restrict_to_sender_city(row.get("created_by"), target_ids)

        # Форум-ночь п.7: важная рассылка идёт ВСЕМ независимо от «🔕» (D-XX); неважная —
        # минус тех, кто отключил сегодня. Считается ДО create_broadcast — total в журнале
        # отражает реально отправляемую аудиторию, mute_skipped — отдельная цифра отчёта.
        important = bool(row.get("important"))
        mute_skipped = 0
        if not important:
            from database.db import notice_blocked_ids
            muted = await notice_blocked_ids("broadcasts", _now_moscow_naive())
            before = len(target_ids)
            target_ids = [tid for tid in target_ids if tid not in muted]
            mute_skipped = before - len(target_ids)

        # Квик 260915-twr (Task B1): один журнал, одна таблица broadcast_deliveries — отложенная
        # рассылка заводит (или переиспользует после рестарта) ту же строку `broadcasts`, что
        # мгновенная. `broadcast_id` в этой функции — id строки `scheduled_broadcasts`
        # (им владеют mark_delivery/cleanup_deliveries — чекпоинт идемпотентности повтора);
        # `log_bid` — id строки `broadcasts` (им владеют record_broadcast_delivery/
        # finish_broadcast — журнал «Последние рассылки» и отзыв). Не перепутать.
        log_bid = row.get("log_broadcast_id")
        consent_key = (row.get("consent_key") or "").strip() or None
        if not log_bid:
            log_bid = await create_broadcast(
                row.get("created_by") or 0, (row.get("text") or "")[:80], len(target_ids),
                important=important, full_text=row.get("text"), consent_key=consent_key,
            )
            await set_scheduled_log_broadcast_id(broadcast_id, log_bid)

        photo = row.get("photo_file_id")
        prefix = await important_prefix() if important else ""
        raw_text = row.get("text")
        alt_text = (row.get("text_alt") or "") or None
        alt_lang = row.get("alt_lang")
        from services.comms.broadcast_lang import chosen_text
        from services.comms.broadcast_run import classify_send_error
        await quarantine_attempting(int(log_bid))
        await save_broadcast_resume(int(log_bid), {
            "audience": [int(tid) for tid in target_ids],
            "kind": "photo" if photo else "text",
            "html": raw_text,
            "html_alt": alt_text,
            "base_lang": row.get("base_lang"),
            "alt_lang": alt_lang,
            "photo": photo,
            "from_chat_id": None,
            "message_id": None,
            "album": None,
            "markup": None,
            "important": important,
            "mute_skipped": mute_skipped,
        })
        # Чекпоинт прошлого прогона (ok и failed) и любая строка попытки: повтор сам не шлёт.
        already = await list_delivered_chat_ids(broadcast_id)
        sent = skipped = failed = uncertain = 0
        sent_message_ids: dict[int, int] = {}
        langs = await load_recipient_langs() if (not important or alt_text) else None
        from services.comms.broadcast_interview import with_interview_button
        from services.comms.broadcast_consent import with_consent_button
        interview_base = with_interview_button(None, interview_on)
        interview_base = await with_consent_button(interview_base, log_bid, consent_key)
        # Чекпоинт `mark_delivery` остаётся на КАЖДОГО получателя (он и есть защита от дубля
        # после краха), но пишется через одно соединение на весь цикл (`delivery_writer`);
        # строки журнала отзыва копятся и сбрасываются пачкой.
        journal: list[tuple[int, int, int, str]] = []
        async with delivery_writer():
            try:
                for chat_id in target_ids:
                    if chat_id in already:
                        skipped += 1
                        continue
                    if not await claim_broadcast_attempt(int(log_bid), chat_id):
                        skipped += 1
                        continue
                    body = apply_important_prefix(
                        chosen_text(langs, chat_id, raw_text, alt_text, alt_lang),
                        important, prefix,
                    )
                    markup = await recipient_markup(
                        chat_id, important, interview_base, langs=langs,
                    )
                    error_box: dict = {}

                    async def _capture(cid, _inner):
                        try:
                            return await _inner(cid)
                        except Exception as exc:
                            error_box["exc"] = exc
                            raise

                    if photo:
                        async def _inner(cid, _photo=photo, _caption=body, _markup=markup):
                            caption = await _render_delegate_text(_bot, cid, _caption)
                            msg = await _bot.send_photo(
                                cid, _photo, caption=caption, reply_markup=_markup,
                            )
                            sent_message_ids[cid] = msg.message_id
                            return msg
                    else:
                        async def _inner(cid, _text=body, _markup=markup):
                            text = await _render_delegate_text(_bot, cid, _text)
                            msg = await _bot.send_message(cid, text, reply_markup=_markup)
                            sent_message_ids[cid] = msg.message_id
                            return msg
                    ok = await _safe_send(
                        lambda cid, _inner=_inner: _capture(cid, _inner), chat_id,
                    )
                    exc = error_box.get("exc")
                    if ok:
                        kind, reason = "delivered", ""
                    else:
                        kind = classify_send_error(exc) if exc is not None else "failed"
                        if kind == "retry":
                            kind = "uncertain"
                        reason = str(exc or "")[:300]
                    await set_broadcast_attempt(int(log_bid), chat_id, kind, reason)
                    await mark_delivery(broadcast_id, chat_id, bool(ok))
                    if ok and chat_id in sent_message_ids:
                        # fail-soft: отсутствие id (странный ответ API) не должно ронять рассылку
                        journal.append((
                            log_bid, chat_id, sent_message_ids[chat_id],
                            msk_now().strftime("%Y-%m-%d %H:%M:%S"),
                        ))
                        if len(journal) >= _JOURNAL_FLUSH_EVERY:
                            await record_broadcast_deliveries(journal)
                            journal = []
                    if ok:
                        sent += 1
                    else:
                        failed += 1
                        if kind == "uncertain":
                            uncertain += 1
                    await asyncio.sleep(0.05)
            finally:
                await record_broadcast_deliveries(journal)

        await mark_broadcast_sent(broadcast_id)
        # sent + skipped: skipped — доставленные ПРЕДЫДУЩИМ прогоном после рестарта, для
        # менеджера они доставлены не меньше, чем sent из этого прогона.
        await finish_broadcast(log_bid, "done", sent + skipped, failed, mute_skipped, uncertain)
        logger.info(
            f"Scheduled broadcast {broadcast_id} done: sent {sent}, "
            f"skipped {skipped} (already), failed {failed} of {len(target_ids)}, "
            f"mute_skipped {mute_skipped}"
        )
        # The checkpoint rows only matter for resume; drop them once the row is 'sent'.
        try:
            await cleanup_deliveries(broadcast_id)
        except Exception as e:
            logger.warning(f"cleanup_deliveries({broadcast_id}): {e}")
    except Exception as e:
        logger.error(f"send_scheduled_broadcast({broadcast_id}) failed: {e}")


def schedule_broadcast_job(broadcast_id: int, run_at: datetime):
    get_scheduler().add_job(
        send_scheduled_broadcast, "date",
        run_date=run_at, args=[broadcast_id],
        id=f"bcast_{broadcast_id}", replace_existing=True,
    )


def cancel_broadcast_job(broadcast_id: int):
    try:
        get_scheduler().remove_job(f"bcast_{broadcast_id}")
    except Exception as e:
        logger.warning(f"cancel_broadcast_job({broadcast_id}): {e}")


# ── Опросы: отложенная отправка (зеркало scheduled broadcasts) ───────────────────────────────

async def send_scheduled_poll(poll_id: int):
    """Date-job target: рассылает опрос его аудитории. Аргумент — только int (picklable),
    бот — из модульного глобала. Клейм/чекпоинт/идемпотентность — внутри deliver_poll."""
    try:
        from services.comms.polls import deliver_poll
        await deliver_poll(_bot, poll_id)
    except Exception as e:
        logger.error(f"send_scheduled_poll({poll_id}) failed: {e}")


def schedule_poll_job(poll_id: int, run_at: datetime):
    get_scheduler().add_job(
        send_scheduled_poll, "date",
        run_date=run_at, args=[poll_id],
        id=f"poll_{poll_id}", replace_existing=True,
    )


def cancel_poll_job(poll_id: int):
    try:
        get_scheduler().remove_job(f"poll_{poll_id}")
    except Exception as e:
        logger.warning(f"cancel_poll_job({poll_id}): {e}")


async def reconcile_scheduled_polls():
    """На буте: 'sending' старше порога → обратно в 'scheduled' (крах посреди рассылки),
    затем каждому 'scheduled' без живой джобы ставится джоба заново. Просроченные дальше
    misfire-грейса уходят через минуту (поздно лучше, чем никогда — та же сделка, что у
    рассылок). Fail-soft: никогда не блокирует старт."""
    try:
        from database.db import list_polls, reclaim_stale_sending_polls
        try:
            reclaimed = await reclaim_stale_sending_polls(_STALE_SENDING_MINUTES)
            if reclaimed:
                logger.warning(f"reconcile: reclaimed poll(s) stuck in 'sending': {reclaimed}")
        except Exception as e:
            logger.error(f"reconcile: reclaim_stale_sending_polls failed: {e}")
        sched = get_scheduler()
        now = _now_moscow_naive()
        recovered = 0
        for row in await list_polls(statuses=("scheduled",)):
            pid = row["id"]
            if sched.get_job(f"poll_{pid}") is not None:
                continue
            try:
                run_at = datetime.strptime((row.get("scheduled_at") or "").strip(), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                logger.warning(f"reconcile: poll {pid} has unparseable scheduled_at — skipped")
                continue
            if (now - run_at).total_seconds() > _MISFIRE_GRACE_SECONDS:
                late_at = now + timedelta(minutes=1)
                logger.warning(
                    f"reconcile: poll {pid} scheduled at {row['scheduled_at']} is older than the "
                    f"misfire grace — sending late at {_fmt_dt(late_at)}"
                )
                schedule_poll_job(pid, late_at)
            else:
                schedule_poll_job(pid, run_at)
            recovered += 1
        if recovered:
            logger.warning(f"Reconciled {recovered} scheduled poll(s) with dropped jobs")
    except Exception as e:
        logger.error(f"reconcile_scheduled_polls failed: {e}")


# ── PAY-06: payment-deadline reminders (D-13) ────────────────────────────────

def schedule_payment_reminder(user_id: int, run_at: datetime, label: str):
    """One-shot deadline reminder for one user. label: 'minus3d' | 'minus1d'
    (disambiguates the job id). replace_existing=True so re-uploading a receipt
    re-schedules cleanly."""
    get_scheduler().add_job(
        send_payment_reminder, "date",
        run_date=run_at, args=[user_id],
        id=f"pay_reminder_{user_id}_{label}", replace_existing=True,
    )


def cancel_payment_reminders(user_id: int):
    """Cancel both outstanding reminders for a user (called on receipt confirm)."""
    for label in ("minus3d", "minus1d", "quiet_hours_shift"):
        try:
            get_scheduler().remove_job(f"pay_reminder_{user_id}_{label}")
        except Exception:
            pass  # already fired or never scheduled — both fine


# Only these fields determine a job's recipient and payment obligation.
_PAYMENT_FIELDS = ("status", "payment_status", "event_city", "delegation_answer_id",
                   "payment_option", "payment_due", "participant_type")


def _payment_snapshot(user):
    return tuple(user.get(field) for field in _PAYMENT_FIELDS) if user else None


async def _payment_job_deadline(user, required_status):
    from domain.cities import cities_module_on, get_city
    from domain.payment import parse_options

    if not user or user["status"] != "approved" or user["payment_status"] != required_status:
        return None
    if user.get("delegation_answer_id") or not (user.get("payment_option") or user.get("payment_due")):
        return None
    city = user.get("event_city")
    if city and await cities_module_on() and not get_city(city):
        return None  # The city resolver would otherwise substitute another city's terms.
    if await get_setting_typed_for_city("payment_enabled", city) != "on":
        return None
    raw = await get_setting_typed_for_city("payment_options", city)
    options = parse_options("\n".join(raw) if isinstance(raw, list) else raw or "")
    selected = user.get("payment_option")
    track = user.get("participant_type") or "full"
    matches = [
        price for label, price, tracks in options
        if (not selected or label == selected) and (tracks is None or track in tracks)
    ]
    if matches and not any(matches):
        return None  # Every matching tariff is explicitly free.
    if not matches and options and (not selected or any(label == selected for label, _, _ in options)):
        return None  # Known tariff unavailable for this track (payment entry's free path).
    # Removed/renamed tariffs have no recorded price. Preserve the existing flow marker.
    return await get_setting_typed_for_city("payment_deadline", city)


async def _payment_reminder_slot(deadline, city, now):
    if now >= deadline:
        return None
    fired = []
    for key in ("payment_reminder_first_days", "payment_reminder_second_days"):
        days = await get_setting_typed_for_city(key, city)
        if days and days > 0:
            when = deadline - timedelta(days=days)
            if when <= now:
                fired.append(when)
    # Persisted jobs carry only user_id. If two jobs wake up late, serve the current
    # reminder once. The next distinct configured window can still fire normally.
    return max(fired, default=None)


async def _deliver_payment_notice(user, deadline, *, slot=None):
    """Recheck the debt at the transport boundary, including the 429 retry."""
    from database import session_remind_db as journal
    from database.db import get_user

    tid, city = user["telegram_id"], user["event_city"]
    overdue = slot is None
    text_key = "payment_overdue_text" if overdue else "payment_reminder_text"
    text = await get_setting_typed_for_city(text_key, city)
    body = await _render_delegate_text(_bot, tid, text)
    ref = None
    if slot is not None:
        ref = json.dumps([city, _fmt_dt(deadline), _fmt_dt(slot)])
        if not await journal.reserve(tid, journal.KIND_PAYMENT_REMINDER, ref, _fmt_dt(_now_moscow_naive())):
            return True
    attempted = False

    async def send(cid):
        nonlocal attempted
        # A previous attempt can reach this callback again only after Telegram's explicit
        # 429 rejection. A state change during the wait must release this unused claim.
        attempted = False
        if await get_setting_typed_for_city("payment_reminders_enabled", city) != "on":
            return
        expected = "overdue" if overdue else "not_paid"
        if await _payment_job_deadline(user, expected) != deadline:
            return
        if not overdue and await _payment_reminder_slot(deadline, city, _now_moscow_naive()) != slot:
            return
        if _payment_snapshot(await get_user(cid)) != _payment_snapshot(user):
            return
        if (_now_moscow_naive() >= deadline) != overdue:
            return
        attempted = True
        try:
            await _bot.send_message(cid, body, parse_mode="HTML")
        except TelegramRetryAfter:
            # Telegram explicitly rejected this request. If both attempts were throttled,
            # allow a later job for this slot to claim and deliver it.
            attempted = False
            raise

    try:
        return await _safe_send(send, tid)
    finally:
        if ref is not None and not attempted:
            await journal.release(tid, journal.KIND_PAYMENT_REMINDER, ref)


async def send_payment_reminder(user_id: int):
    """One-shot job. Keep the historical single-int signature for persisted jobs."""
    try:
        from database.db import get_user
        from services.comms import quiet_hours

        user = await get_user(user_id)
        deadline = await _payment_job_deadline(user, "not_paid")
        if deadline is None:
            return
        city = user["event_city"]
        if await get_setting_typed_for_city("payment_reminders_enabled", city) != "on":
            return
        now = _now_moscow_naive()
        slot = await _payment_reminder_slot(deadline, city, now)
        if slot is None:
            return
        due = await quiet_hours.defer_until(now, user_id)
        if due is not None:
            if due < deadline:
                get_scheduler().add_job(
                    send_payment_reminder, "date", run_date=due, args=[user_id],
                    id=f"pay_reminder_{user_id}_quiet_hours_shift", replace_existing=True,
                )
            return
        await _deliver_payment_notice(user, deadline, slot=slot)
    except Exception as e:
        logger.error(f"send_payment_reminder({user_id}) failed: {e}")


def schedule_interview_reminder(user_id: int, slot_id: int, run_at: datetime):
    """Напоминание за 2 часа. Один id на человека: новая запись заменяет старую.

    Если время уже прошло (слот ближе чем через 2 часа), джобу не ставим."""
    if run_at <= _now_moscow_naive():
        return
    get_scheduler().add_job(
        send_interview_reminder, "date",
        run_date=run_at, args=[int(user_id), int(slot_id)],
        id=f"interview_rem_{int(user_id)}", replace_existing=True,
    )


def cancel_interview_reminder(user_id: int):
    try:
        get_scheduler().remove_job(f"interview_rem_{int(user_id)}")
    except Exception:
        pass


async def send_interview_reminder(user_id: int, slot_id: int):
    """Перед отправкой бронь читается заново. Чужой или старый slot_id молчит.

    Тихие часы не переносят напоминание на момент слота или позже: тогда письмо
    уходит сразу, иначе человек получил бы его уже на созвоне."""
    try:
        from database import interview_db
        from services.comms import quiet_hours

        if await get_setting_typed("interview_booking_enabled") != "on":
            return
        booking = await interview_db.get_booking(int(user_id))
        if not booking or int(booking["slot_id"]) != int(slot_id):
            return
        slot = await interview_db.get_slot(int(slot_id))
        if not slot:
            return
        try:
            starts = datetime.strptime(slot["starts_at"].strip(), "%Y-%m-%d %H:%M")
        except (TypeError, ValueError, AttributeError):
            return
        now = _now_moscow_naive()
        if now >= starts:
            return
        due = await quiet_hours.defer_until(now, int(user_id))
        if due is not None and due < starts:
            get_scheduler().add_job(
                send_interview_reminder, "date",
                run_date=due, args=[int(user_id), int(slot_id)],
                id=f"interview_rem_{int(user_id)}", replace_existing=True,
            )
            return
        text = await get_setting_typed("interview_reminder_text") or (
            "Напоминание: интервью {when}. До встречи."
        )
        when = starts.strftime("%d.%m.%Y %H:%M")
        await _safe_send(
            lambda cid: _bot.send_message(cid, str(text).replace("{when}", when)),
            int(user_id),
        )
    except Exception as e:
        logger.error(f"send_interview_reminder({user_id}) failed: {e}")


async def _deliver_queued_payment_overdue(tid, payload):
    from database.db import get_user

    user = await get_user(tid)
    if not user or user["event_city"] != payload.get("city"):
        return True
    deadline = await _payment_job_deadline(user, "overdue")
    if not deadline or _fmt_dt(deadline) != payload.get("deadline"):
        return True
    return await _deliver_payment_notice(user, deadline)


async def _overdue_candidates(users, now):
    """Use one settings snapshot for both the decision and the later compare-and-set."""
    from database.db import settings_snapshot
    from domain.cities import per_city_key

    candidates = []
    terms = ("payment_enabled", "payment_options", "payment_deadline")
    settings_by_city = {}
    async with settings_snapshot():
        for user in users:
            city = user["event_city"]
            if city not in settings_by_city:
                keys = ["event_city_enabled", *terms]
                for term in terms:
                    override = per_city_key(term, city)
                    if override:
                        keys.append(override)
                # Record missing/empty overrides and global fallbacks too. All read from
                # the same SQLite snapshot as the canonical typed city resolver below.
                settings_by_city[city] = [(key, await get_setting(key)) for key in keys]
            deadline = await _payment_job_deadline(user, "not_paid")
            if deadline is not None and now >= deadline:
                candidates.append((user, deadline, settings_by_city[city]))
    return candidates


async def _claim_payment_overdue(user, settings):
    from database.db import _connect

    guards = [f"{field} IS ?" for field in _PAYMENT_FIELDS]
    params = [user["telegram_id"], *_payment_snapshot(user)]
    for key, raw in settings:
        guards.append("(SELECT value FROM bot_settings WHERE key=?) IS ?")
        params.extend((key, raw))
    async with _connect() as db:
        cursor = await db.execute(
            "UPDATE users SET payment_status='overdue' WHERE telegram_id=? AND " + " AND ".join(guards),
            params,
        )
        await db.commit()
        return cursor.rowcount == 1


async def sweep_payment_overdue():
    """Only the sweep that commits the transition can send or enqueue its notification."""
    try:
        from database.db import _connect
        from services.comms import quiet_hours

        columns = ", ".join(("telegram_id", *_PAYMENT_FIELDS))
        async with _connect() as db:
            cursor = await db.execute(
                f"SELECT {columns} FROM users WHERE payment_status='not_paid' "
                "AND status='approved' AND delegation_answer_id IS NULL "
                "AND (payment_option IS NOT NULL OR payment_due IS NOT NULL) "
                "AND telegram_id IS NOT NULL"
            )
            fields = [column[0] for column in cursor.description]
            owing = [dict(zip(fields, row)) for row in await cursor.fetchall()]
        now = _now_moscow_naive()
        for user, deadline, settings in await _overdue_candidates(owing, now):
            tid, city = user["telegram_id"], user["event_city"]
            if not await _claim_payment_overdue(user, settings):
                # A changed (possibly masked) setting can still leave this user overdue.
                # Re-evaluate once without holding a SQLite write lock.
                fresh = await _overdue_candidates([user], now)
                if not fresh:
                    continue
                _, deadline, settings = fresh[0]
                if not await _claim_payment_overdue(user, settings):
                    continue
            user["payment_status"] = "overdue"
            if await get_setting_typed_for_city("payment_reminders_enabled", city) != "on":
                continue
            due = await quiet_hours.defer_until(now, tid)
            if due is None:
                await _deliver_payment_notice(user, deadline)
            else:
                await quiet_hours.enqueue(tid, quiet_hours.KIND_PAYMENT_OVERDUE, {
                    "city": city, "deadline": _fmt_dt(deadline),
                }, due, now)
            await asyncio.sleep(0.05)
    except Exception as e:
        logger.error(f"sweep_payment_overdue failed: {e}")


# ── SCHED-03: dropout-nudge interval job ─────────────────────────────────────

DEFAULT_NUDGE_TEXT = (
    "👋 Ты начал(а) регистрацию, но не закончил(а). "
    "Нажми кнопку ниже или отправь /start — это займёт пару минут."
)


async def sync_incomplete_sheet_job():
    """Interval-job target (no args, picklable). Full-refresh every «Незавершённые» sheet tab
    (one per city, Phase 07.1 CITY-04) with the current dropout list every
    incomplete_sync_hours. Fail-soft."""
    try:
        from services.sheets.sheets import sync_named_worksheet
        from handlers.registration import incomplete_city_batches
        # Phase 07.1 (CITY-04): incomplete_city_batches() is the SINGLE shared helper for both
        # this auto-sync and the admin-triggered export (handlers/admin.py::export_incomplete)
        # — headers are computed once inside it and rows are grouped by resolved tab name, so
        # the two callers can no longer drift (WR-01 parity, now extended to per-city tabs).
        # When adding columns to the «Незавершённые» tabs, edit only the helpers in
        # handlers/registration.py, not this job.
        batches = await incomplete_city_batches()
        for tab, headers, sheet_rows in batches:
            await sync_named_worksheet(tab, headers, sheet_rows)
    except Exception as e:
        logger.error(f"sync_incomplete_sheet_job failed: {e}")


async def sync_auto_reject_sheet_job() -> int:
    """Квик 260923 (AUTOREJ-REPORT, D-E/D-F): interval-job target (no args, picklable) — та же
    форма, что `sync_incomplete_sheet_job` выше, та же каденция (`incomplete_sync_hours`,
    подпись ключа расширена на обе вкладки — отдельного интервала под эту вкладку не заводим).

    Пустое/пробельное `auto_reject_sheet_tab` -> вкладка НЕ ведётся, до `sync_named_worksheet`
    дело не доходит вовсе (D-E: событие без модуля автоотказа не получает лишней вкладки).
    Возвращает число строк (0 при пустом имени/пустом журнале), -1 при ошибке — тот же
    контракт, что у `services.sheets.sheets.sync_named_worksheet`, чтобы вызывающий (`arp_sync`,
    handlers/applications/admin_reject_reports.py) мог отличить «нечего было выгружать» от «сбой листа»."""
    try:
        tab = (await get_setting("auto_reject_sheet_tab") or "").strip()
        if not tab:
            return 0
        from database.db import auto_reject_sheet_rows
        from services.sheets.sheets import sync_named_worksheet
        headers, rows = await auto_reject_sheet_rows()
        return await sync_named_worksheet(tab, headers, rows)
    except Exception as e:
        logger.error(f"sync_auto_reject_sheet_job failed: {e}")
        return -1


async def _flush_due_application_decisions(now: datetime) -> None:
    """Phase 23 (23-04, D-06/T-23-18): crash-safety sweep — if the web process died inside
    the undo window, the decision's deferred effect (`application_decided`) would otherwise
    never leave `application_decisions` for `miniapp_outbox`. Same translation as
    `miniapp/outbox.py::flush_application_decisions` (kind/payload shape, collect-then-gather
    around `services.applications.applications.flush_due_decisions`'s sync unawaited callback) — duplicated
    here on purpose rather than imported: `services/scheduler.py` (bot process) must never
    depend on `miniapp.*` (the one-way boundary every other job in this file already respects,
    see the docstring above). Lazy import of `services.applications.applications`/`database.db.
    enqueue_miniapp_outbox` for the same reason the sibling job below stays lazy — this
    function only runs from inside a job, never at module import time."""
    from database.db import enqueue_miniapp_outbox
    from services.applications import applications

    pending = []
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")

    def _collect(decision: str, row: dict) -> None:
        payload = {
            "telegram_id": row["telegram_id"],
            "status": row.get("decision", decision),
            "reason": row.get("reason"),
        }
        pending.append(enqueue_miniapp_outbox("application_decided", payload, now_str))

    await applications.flush_due_decisions(now, _collect)
    if pending:
        await asyncio.gather(*pending)


async def miniapp_outbox_drain_job():
    """Interval-job target (no args, picklable — Pitfall 3: a job function must never close
    over a Bot). Delegates to services/infra/miniapp_outbox.py::drain(bot), reading the injected
    bot from THIS module's own global — same shape as sweep_payment_overdue/
    nudge_incomplete_registrations above. Lazy import: services.infra.miniapp_outbox imports
    services.game_digest, which imports this module at ITS top level (`from services import
    scheduler as _sched`) — importing it at OUR top level would run that import mid-module,
    before `_bot`/`_scheduler` exist yet.

    Phase 23 (23-04, D-06): runs `_flush_due_application_decisions` FIRST — the web process's
    own request-time/background sweep (`miniapp/outbox.py::flush_application_decisions`)
    normally beats this job to it, this is only the safety net for a web process that died
    inside the undo window (known limit: effect delay then grows from 5s to <= this job's
    30s interval, documented in the plan's SUMMARY)."""
    try:
        await _flush_due_application_decisions(_now_moscow_naive())
        from services.infra.miniapp_outbox import drain
        await drain(_bot)
    except Exception as e:
        logger.error(f"miniapp_outbox_drain_job failed: {e}")


async def sheet_arrival_drain_job():
    """Interval-job target (no args, picklable): очередь «Пришёл» -> Google-лист пачкой
    (`services/sheets/sheet_arrival_sync.py::drain`). Сбой прохода не роняет планировщик — события
    остаются в очереди до следующего тика."""
    try:
        from services.sheets.sheet_arrival_sync import drain
        await drain()
    except Exception as e:
        logger.error(f"sheet_arrival_drain_job failed: {e}")


async def sheet_chat_drain_job():
    """Interval-job target (no args, picklable): очередь «В чате» -> Google-лист пачкой
    (`services/sheets/sheet_chat_sync.py::drain`). Сбой прохода не роняет планировщик."""
    try:
        from services.sheets.sheet_chat_sync import drain
        await drain()
    except Exception as e:
        logger.error(f"sheet_chat_drain_job failed: {e}")


async def ext_forms_pending_job():
    """Interval-job target (no args, picklable): тонкая обёртка, логика в сервисе внешних форм.
    Сбой прохода не роняет планировщик."""
    try:
        from services.ext_forms.ext_forms_yandex_sync import drain_pending
        await drain_pending()
    except Exception as e:
        logger.error(f"ext_forms_pending_job failed: {e}")


async def ext_forms_reconcile_job():
    """Interval-job target (no args, picklable): тонкая обёртка, логика в сервисе внешних форм.
    Сбой прохода не роняет планировщик."""
    try:
        from services.ext_forms.ext_forms_yandex_sync import reconcile_all
        await reconcile_all()
    except Exception as e:
        logger.error(f"ext_forms_reconcile_job failed: {e}")


async def ext_forms_google_job():
    """Interval-job target (no args, picklable): тонкая обёртка, логика в сервисе внешних форм.
    Сбой прохода не роняет планировщик."""
    try:
        from services.ext_forms.ext_forms_google import poll_google_forms
        await poll_google_forms()
    except Exception as e:
        logger.error(f"ext_forms_google_job failed: {e}")


async def ext_forms_sheet_drain_job():
    """Interval-job target (no args, picklable): тонкая обёртка, логика в сервисе внешних форм.
    Сбой прохода не роняет планировщик."""
    try:
        from services.ext_forms.ext_forms_mirror import drain_mirror
        await drain_mirror()
    except Exception as e:
        logger.error(f"ext_forms_sheet_drain_job failed: {e}")


async def ext_forms_notify_job():
    """Interval-job target (no args, picklable): тонкая обёртка, логика в сервисе внешних форм.
    Сбой прохода не роняет планировщик."""
    try:
        from services.ext_forms.ext_forms_notify import alert_reauth, notify_new_answers
        await notify_new_answers(_bot)
        await alert_reauth(_bot)
    except Exception as e:
        logger.error(f"ext_forms_notify_job failed: {e}")
    # Отдельным блоком: сбой уведомлений о новых ответах не должен глушить предупреждение
    # о форме с вопросом про вуз при выключенных делегациях (и наоборот).
    try:
        from services.delegations.delegations_off_alert import alert_off_delegations
        await alert_off_delegations(_bot)
    except Exception as e:
        logger.error(f"ext_forms_notify_job: alert_off_delegations failed: {e}")


async def translation_drain_job():
    """Interval-job target (no args, picklable — Pitfall 3), ровно по образцу
    `miniapp_outbox_drain_job` выше. Выключенный модуль (`delegate_lang_enabled` != "on",
    A-05 27-CONTEXT.md) выходит НЕМЕДЛЕННО, не читая очередь ни разу — 30-секундный тик не
    должен стоить ни одного запроса, пока делегатский английский не включён. Ленивый импорт
    `services.i18n.i18n_worker` внутри функции — тот же приём, что у соседей (сам
    `services.i18n.i18n_worker` лениво импортирует `argostranslate` только внутри драйвера, не
    здесь и не при импорте этого модуля)."""
    try:
        if await get_setting_typed("delegate_lang_enabled") != "on":
            return
        from services.i18n.i18n_worker import drain
        await drain()
    except Exception as e:
        logger.error(f"translation_drain_job failed: {e}")


async def resume_upload_retry_job():
    """Interval-job target (no args, picklable — Pitfall 3), ровно по образцу
    `translation_drain_job`/`quiet_hours_flush_job` выше. Ленивый импорт
    `services.registration.reg_finalize` (сам джоба-модуль ничего не знает про Nextcloud/Sheets —
    догрузку резюме, не улетевшего в облако на финале). Джоба сама молчит, когда Nextcloud
    не настроен (`nextcloud.is_configured()` проверяется внутри `retry_pending_resume_uploads`
    ДО любого обращения к БД/боту) — отдельного тумблера на эту джобу поэтому нет."""
    try:
        from services.registration.reg_finalize import retry_pending_resume_uploads
        await retry_pending_resume_uploads(_bot)
    except Exception as e:
        logger.error(f"resume_upload_retry_job failed: {e}")


async def quiet_hours_flush_job():
    """Interval-job target (no args, picklable — Pitfall 3), ровно по образцу
    `miniapp_outbox_drain_job` выше. Ленивый импорт `services.comms.quiet_hours` (aiogram-free
    модуль, его же импортирует веб-процесс — не тащить его собственный импорт в верхний
    уровень этого файла было бы поводом для цикла, если бы quiet_hours когда-нибудь захотел
    что-то отсюда). Ре-арм на старте не нужен: interval-джоба взводится каждым бутом, а
    просроченные строки разбираются первым же тиком по `due_at <= now`."""
    try:
        from services.comms import quiet_hours
        await quiet_hours.flush_due(_now_moscow_naive())
    except Exception as e:
        logger.error(f"quiet_hours_flush_job failed: {e}")


async def _nudge_remaining_for(tid: int) -> int | None:
    """Phase 28 (28-09, SU-09, Pitfall 6): остаток вопросов для ОДНОГО кандидата — свой
    `get_reg_draft` + `reg_engine.enabled_steps` внутри цикла (не пересчёт по батчу разом,
    иначе все делегаты получили бы одно и то же число). Зовётся ТОЛЬКО когда `nudge_text`
    реально содержит `{remaining}` (T-28-09-01) — редкий батч, но лишний запрос на кандидата
    без надобности не тратим.

    `None` — черновика нет или остаток посчитать не удалось; вызывающий подставляет
    нейтральное слово вместо числа, а не пустые фигурные скобки (T-28-09-04)."""
    try:
        from database.db import get_reg_draft
        import domain.regform.engine as reg_engine
        draft = await get_reg_draft(tid)
        if not draft:
            return None
        answers = draft.get("answers") or {}
        enabled = await reg_engine.enabled_steps(answers, draft.get("event_city"))
        return sum(1 for step_key in enabled if not answers.get(step_key))
    except Exception as e:
        logger.warning(f"nudge remaining count failed for {tid}: {e}")
        return None


async def _record_nudged_event(tid: int) -> None:
    """Append-only `reg_events.nudged` после ДОСТАВЛЕННОГО напоминания — след, который, в отличие
    от `reg_started.nudged_at`, не стирается при подаче анкеты. Город — из `reg_started`, сезон —
    текущий `event_season`, как у остальных событий журнала. Fail-soft: сбой записи не должен
    сорвать ни рассылку остальным кандидатам, ни уже поставленную one-shot пометку."""
    try:
        from database import db as _db
        city = await _db.get_reg_started_city(tid)
        season = await get_setting_typed("event_season") or None
        await _db.record_reg_event(tid, "nudged", event_city=city, season=season)
    except Exception as e:
        logger.warning(f"record_reg_event(nudged) failed for {tid}: {e}")


async def nudge_incomplete_registrations():
    """Interval-job target (no args, picklable). Nudge each incomplete registration
    older than the threshold exactly once, then stamp nudged_at (D-14).

    Quick 260904-dq1 (mechanism 3 of 3 — skip without stamping, no queue): a candidate caught
    in quiet hours is skipped WITHOUT calling `mark_nudged` — this job re-scans every
    `nudge_scan_minutes` (default 15) and will pick the same candidate up again right after
    the window ends. A queue entry here would be the wrong tool twice over: it would burn the
    one-shot `mark_nudged` budget (D-14) on a message that hasn't gone out yet, and the delay
    is short enough (one scan tick past the window) that a persisted row buys nothing.

    Phase 28 (28-09, SU-09): `nudge_text` без `{remaining}` не читает ни одного черновика —
    байт-в-байт прежнее поведение. С плейсхолдером текст ПОДСТАВЛЯЕТСЯ (`.replace`, не
    `.format` — текст менеджера может содержать посторонние фигурные скобки, T-28-09-04)
    заново на КАЖДОГО кандидата внутри цикла (`_nudge_remaining_for`), сам `text`
    (общий, прочитанный один раз) не перезаписывается."""
    try:
        from database.db import (
            get_nudge_candidates, mark_nudged, get_reg_started_by_id, get_reg_draft,
            notice_blocked_ids,
        )
        # Quick 260912-mcj: `reg_started.started_at` пишется московским `msk_now()`.
        # Широкое окно в SQL (1 минута), чтобы короткий городской срок не потерялся.
        # Минуты, тумблер и текст каждого человека проверяются внутри цикла: и старт, и
        # черновик сверяются с ЕГО порогом, иначе недавняя правка анкеты не защитит.
        now_for_cutoff = _now_moscow_naive()
        cutoff = _nudge_cutoff(now_for_cutoff, 1)
        candidates = await get_nudge_candidates(cutoff)
        if not candidates:
            return
        # Phase 21 (21-09, D-21): вторая поверхность — «в чате» (deep-link ?start=continue) и
        # «📱 в приложении» (web_app, только при включённом разделе «📝 Анкета» и самом Mini
        # App). Построены ОДИН раз на весь прогон джобы, не на каждого делегата — get_me()/
        # тумблеры не меняются посреди одного цикла. nudge_text и mark_nudged НЕ трогаем; отбор
        # кандидатов ("активен в приложении сейчас" -> не в списке) уже сделан внутри
        # database.db.get_nudge_candidates (план 21-05) — второй копии этого условия здесь
        # быть не должно.
        kb = await _nudge_keyboard()
        from services.comms import quiet_hours
        from services.i18n import i18n as i18n_service
        now = _now_moscow_naive()
        blocked = await notice_blocked_ids("reminders", now)
        tr_maps: dict[str, dict] = {}
        for tid in candidates:
            started = await get_reg_started_by_id(tid)
            if not started:
                continue
            nudge_city = started.get("event_city")
            if not _nudge_enabled(await get_setting_typed_for_city("nudge_enabled", nudge_city)):
                continue
            minutes = _int_or_default(
                await get_setting_typed_for_city("nudge_after_minutes", nudge_city), 120,
            )
            city_cutoff = _nudge_cutoff(now_for_cutoff, minutes)
            if (started.get("started_at") or "") >= city_cutoff:
                continue
            draft = await get_reg_draft(tid)
            draft_touch = (draft or {}).get("updated_at") or ""
            if draft_touch >= city_cutoff:
                continue
            text = await get_setting_typed_for_city("nudge_text", nudge_city) or DEFAULT_NUDGE_TEXT
            has_remaining_placeholder = "{remaining}" in text
            if tid in blocked:
                continue  # выключатель напоминаний — без mark_nudged, заберёт следующий тик
            if await quiet_hours.defer_until(now, tid) is not None:
                continue  # тихие часы -- пропуск без mark_nudged, заберёт следующий тик
            # Делегат, выбравший английский до обрыва анкеты, получал напоминание и кнопки
            # по-русски. Шаблон переводится ДО подстановки {remaining}. Перевод целиком
            # (`i18n.tr`), не `reg_i18n.tr_text`: ручной словарь держит эти реестровые тексты
            # вместе с ведущим эмодзи («👋 …», «💬 Продолжить в чате»).
            lang, tr_map = await i18n_service.context_cached(tid, tr_maps)
            msg_text = i18n_service.tr(text, lang, tr_map)
            user_kb = _tr_markup(kb, lang, tr_map)
            if has_remaining_placeholder:
                remaining = await _nudge_remaining_for(tid)
                if remaining is None:
                    fallback = await get_setting_typed_for_city(
                        "nudge_remaining_fallback_text", nudge_city,
                    )
                    msg_text = msg_text.replace("{remaining}", fallback)
                else:
                    msg_text = msg_text.replace("{remaining}", str(remaining))
            # A blocked user can never receive the nudge, so stamping nudged_at on permanent
            # failure is what keeps the "exactly once" contract (D-14) from degenerating into
            # "forever" — the give-up is the one-shot.
            ok = await _send_delegate_message(
                tid, msg_text, reply_markup=user_kb, on_permanent_failure=mark_nudged,
            )
            if ok:
                await mark_nudged(tid)  # one-shot only after a successful send
                await _record_nudged_event(tid)
            await asyncio.sleep(0.05)
    except Exception as e:
        logger.error(f"nudge_incomplete_registrations failed: {e}")


def _tr_markup(markup: InlineKeyboardMarkup | None, lang: str, tr_map: dict) -> InlineKeyboardMarkup | None:
    """Подписи инлайн-кнопок через `i18n.tr` целиком (с эмодзи) — для реестровых подписей,
    чей ручной перевод заведён вместе с ведущим эмодзи. Русский -> тот же объект."""
    from services.i18n import i18n as i18n_service

    if markup is None or lang != "en":
        return markup
    rows = [
        [btn.model_copy(update={"text": i18n_service.tr(btn.text, lang, tr_map)}) for btn in row]
        for row in markup.inline_keyboard
    ]
    return markup.model_copy(update={"inline_keyboard": rows})


async def _nudge_keyboard() -> InlineKeyboardMarkup | None:
    """Phase 21 (21-09, D-21): the догонялка's own two-button keyboard — «в чате» (always, if
    the bot's username is resolvable) and «📱 в приложении» (only when the delegate-facing
    form section AND the Mini App master toggle are both on and a public URL is configured).
    None (no keyboard at all) if even the bot username can't be resolved — the plain-text
    nudge still goes out, same as before this plan."""
    bot_username = None
    try:
        me = await _bot.get_me()
        bot_username = me.username
    except Exception as e:
        logger.warning(f"nudge: get_me failed, chat button omitted: {e}")
    if not bot_username:
        return None
    rows = [[InlineKeyboardButton(
        text=await get_setting_typed("reg_nudge_chat_button_text"),
        url=f"https://t.me/{bot_username}?start=continue",
    )]]
    try:
        if await get_setting_typed("miniapp_section_form") == "on" \
                and await get_setting_typed("miniapp_enabled") == "on" \
                and config.DASHBOARD_PUBLIC_URL:
            rows.append([InlineKeyboardButton(
                text=await get_setting_typed("reg_nudge_app_button_text"),
                web_app=WebAppInfo(url=config.DASHBOARD_PUBLIC_URL.rstrip("/") + "/app"),
            )])
    except Exception as e:
        logger.warning(f"nudge: app button build failed: {e}")
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ── VERIF: mandatory allowlist-refresh interval job (D-11) ───────────────────

async def allowlist_refresh_job():
    """Interval-job target: reload the RAM allowlist. Alert admins only when gating is
    ON and the list is fail-open (no snapshot was ever stored). An honest empty tab
    is a stored empty list, not fail-open, and does not alert."""
    try:
        from services.access.allowlist import refresh_allowlist, preselect_fail_open
        # With gating OFF the cached set is never read, so refreshing it buys nothing and
        # costs a Sheets API call every hour — one that logs a WARNING forever when the
        # allowlist tab does not exist (the production default: no «Отобранные» tab).
        # Manual /refresh_allowlist stays available and still refreshes unconditionally.
        gating_on = (await get_setting("preselect_enabled") or "off") == "on"
        if not gating_on:
            logger.debug("Allowlist refresh skipped: preselect gating is off")
            return
        await refresh_allowlist()
        if await preselect_fail_open():
            for admin_id in config.ADMIN_IDS:
                try:
                    await _bot.send_message(
                        admin_id,
                        "⚠️ Allowlist пуст — предотбор работает в режиме FAIL-OPEN, "
                        "впускаются ВСЕ. Проверьте Google-таблицу.",
                    )
                except Exception as e:
                    logger.error(f"Allowlist empty-alert to {admin_id} failed: {e}")
    except Exception as e:
        logger.error(f"allowlist_refresh_job failed: {e}")


async def chat_membership_refresh_job():
    """Interval-job target: периодическая сверка состава чата(ов) делегатов с Telegram.
    Тумблер выключен -> ни одного вызова `get_chat_member`; только права бота
    (getChatAdministrators), если включена автоочистка. Ленивый импорт — `services.chat_tracking`
    сама ничего из `services/scheduler.py` не импортирует, но порядок импорта модулей внутри
    `services/` держим единообразно ленивым для job-таргетов (тот же приём везде в этом файле)."""
    try:
        from services.chat_tracking import refresh_all_chats

        # Тумблер учёта гейтит внутри refresh_all_chats: при выключенном учёте сверки состава
        # нет, но права бота перечитываются, если включена автоочистка служебных уведомлений.
        await refresh_all_chats(_bot)
    except Exception as e:
        logger.error(f"chat_membership_refresh_job failed: {e}")


CHAT_CLEANUP_DRAIN_INTERVAL = timedelta(seconds=15)


async def chat_cleanup_drain_job():
    """Разбор очереди отложенного удаления служебных уведомлений (services/chat_cleanup.py):
    галочка типа, привязка чата и право удалять перепроверяются там же, перед удалением."""
    try:
        from services.chat_cleanup import drain_queue

        await drain_queue(_bot)
    except Exception as e:
        logger.error(f"chat_cleanup_drain_job failed: {e}")


# Один суточный заход может не дочистить большой журнал. Бюджет ограничивает тик,
# хвост забирает следующий запуск.
_ANALYTICS_RETENTION_BUDGET_S = 30.0


def _retention_deleted(result, field: str) -> int:
    if result is None:
        return 0
    if isinstance(result, dict):
        value = result.get(field, 0)
    else:
        value = getattr(result, field, 0)
    return int(value or 0)


async def analytics_retention_job():
    """Снимает пачки журнала, пока они есть. Между пачками отдаёт цикл событий.
    Бюджет кончился — остаток на следующем запуске, не одна пачка в сутки."""
    try:
        from services.product_analytics import run_retention_batch
    except Exception as exc:
        logger.error("analytics_retention_job failed: %s", exc)
        return
    started = time.monotonic()
    try:
        while True:
            result = await asyncio.to_thread(run_retention_batch)
            if (
                _retention_deleted(result, "events_deleted") == 0
                and _retention_deleted(result, "links_deleted") == 0
            ):
                return
            if time.monotonic() - started >= _ANALYTICS_RETENTION_BUDGET_S:
                logger.info(
                    "analytics retention: бюджет исчерпан, хвост на следующем запуске"
                )
                return
            await asyncio.sleep(0)
    except Exception as exc:
        logger.error("analytics_retention_job failed: %s", exc)


async def chat_history_prune_job():
    """Квик 260927: удаляет журнал рейтинга чата (сообщения без текста, реакции) старше
    «Сколько дней хранить историю чата» (дефолт 180). Тумблер учёта НЕ гейтит: срок хранения —
    про приватность, а не про учёт; выключенный учёт не должен оставлять старую историю
    навсегда."""
    try:
        import shared.chat_score as chat_score
        from database.db import prune_chat_history
        from domain.settings.schema import get_setting_typed

        days = _int_or_default(await get_setting_typed(chat_score.RETENTION_KEY),
                               chat_score.DEFAULT_RETENTION_DAYS)
        cutoff = (msk_now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        counts = await prune_chat_history(cutoff)
        logger.info(f"chat_history_prune_job: старше {days} дн. удалено {counts}")
    except Exception as e:
        logger.error(f"chat_history_prune_job failed: {e}")


# ── Phase 32 (32-08, D-11/D-26/D-30): джобы амбассадорских волн ──────────────────────────
# Тот же приём, что у напоминаний об оплате выше (schedule_payment_reminder/send_payment_
# reminder, ~строка 683): разовая `date`-джоба, детерминированный id, `replace_existing=True`,
# цель принимает только int-аргументы (picklable, Pitfall 3) и перечитывает живое состояние
# ПЕРЕД отправкой — джоба, поставленная неделю назад, исполняется в мире, которого не было
# при постановке (T-32-08-01/T-32-08-03).
#
# ОДНА джоба НА ВОЛНУ (не пер-амбассадорский фан-аут на постановке): круг получателей
# разворачивается в момент СРАБАТЫВАНИЯ (`send_wave_start`), а не в момент постановки
# (`schedule_wave_start_for_all`). Иначе амбассадор, вступивший ПОСЛЕ активации волны, но ДО
# её `starts_at`, — полноправный участник по `wave_eligible` — не получал бы стартового
# сообщения никогда: джобы на него не было, а `reconcile_wave_jobs` пропускает волны с уже
# выставленной `started_notified_at`. Тот же эффект чинит вторую половину бага: `started_
# notified_at` теперь ставится при ОТПРАВКЕ, а не при постановке — до этого она вставала
# сразу после активации волны и запирала правку дат (`wave_editable_fields`) ещё до того, как
# кто-либо что-либо получил.

async def _wave_eligible_ambassador_ids(wave: dict) -> list[int]:
    """Круг амбассадоров, подходящих волне `wave` ПРЯМО СЕЙЧАС (`wave_eligible`) — общий
    помощник для информативного числа на постановке (`schedule_wave_start_for_all`) и
    реального фан-аута на отправке (`send_wave_start`). `cities.city_scope(...)` ОБЯЗАТЕЛЕН
    — `wave["event_city"]` без обёртки роняет `database.db._city_clause` (`code, exclude =
    scope` на голой строке)."""
    from database.db import list_ambassadors
    from services.amb.ambassador_waves import wave_eligible
    import domain.cities as cities

    ambassadors = await list_ambassadors(city_scope=cities.city_scope(wave.get("event_city")))
    ids: list[int] = []
    for a in ambassadors:
        user = dict(a)
        user["is_ambassador"] = 1  # list_ambassadors уже отфильтровал WHERE is_ambassador = 1
        if wave_eligible(user, wave):
            ids.append(int(a["telegram_id"]))
    return ids


def schedule_wave_start(wave_id: int, run_at: datetime) -> None:
    """Разовая джоба старта ОДНОЙ волны, id `wave_start_{wave_id}`. Повторная постановка
    (переармирование при рестарте, правка дат активной волны до отправки) заменяет джобу, а
    не плодит вторую — `replace_existing=True`, тот же приём, что у `schedule_payment_
    reminder`."""
    get_scheduler().add_job(
        send_wave_start, "date", run_date=run_at, args=[wave_id],
        id=f"wave_start_{wave_id}", replace_existing=True,
    )


def cancel_wave_jobs(wave_id: int) -> None:
    """Снимает джобу старта волны, джобу конца волны и джобу рассылки итогов. Каждое снятие в
    своём `try/except` (та же идиома, что `cancel_payment_reminders`) — джоба уже сработала
    или её вовсе не было, оба случая нормальные, не ошибка вызывающего.

    IN-07 (32-REVIEW.md): `wave_results_broadcast_{wave_id}` (`schedule_wave_results_
    broadcast`) раньше не входил в этот список — удаление волны (`wave_delete_go`) не снимало
    джобу рассылки итогов, если она успела встать до удаления (объявили — сразу удалили);
    джоба переживала волну и на сработавшем таймере читала уже несуществующий `wave_id` из
    БД, ничего не находила и не отправляла, но не собиралась вовсе."""
    sched = get_scheduler()
    for job_id in (
        f"wave_start_{wave_id}", f"wave_end_{wave_id}", f"wave_results_broadcast_{wave_id}",
    ):
        try:
            sched.remove_job(job_id)
        except Exception:
            pass


async def schedule_wave_start_for_all(wave_id: int) -> int:
    """Ставит ОДНУ джобу старта волны (D-30) на `starts_at`; если он уже прошёл (волна
    создана и сразу пущена, либо переармирование после простоя бота) — «сейчас + минута»,
    чтобы попасть в окно `_MISFIRE_GRACE_SECONDS`, а не молча пропустить рассылку. Круг
    получателей сюда больше не входит — это `send_wave_start`, срабатывающая на самой
    отправке (см. комментарий к разделу выше про главный баг фикса). Имя функции сохранено —
    её импортируют `handlers/game/admin_game_waves.py` и мокают тесты. Возвращаемое число — сколько
    амбассадоров подходят волне ПРЯМО СЕЙЧАС; чисто информативно, вызывающий код его не
    использует."""
    from database.db import get_wave

    wave = await get_wave(wave_id)
    if not wave:
        return 0

    now = _now_moscow_naive()
    try:
        starts_dt = datetime.strptime(wave["starts_at"], "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, KeyError):
        starts_dt = now
    run_at = starts_dt if starts_dt > now else now + timedelta(minutes=1)
    schedule_wave_start(wave_id, run_at)

    return len(await _wave_eligible_ambassador_ids(wave))


async def send_wave_start(wave_id: int) -> None:
    """Date-job target: единственная джоба старта ОДНОЙ волны (D-30). Круг получателей
    разворачивается ЗДЕСЬ, на срабатывании, а не на постановке — вступивший в амбассадоры
    ПОСЛЕ активации волны, но ДО её `starts_at`, тоже участник (`wave_eligible` это уже
    разрешала), и теперь действительно получает сообщение. Волны нет или она не `active` —
    молча выходим. `starts_at` сдвинули вперёд после постановки — переставляем джобу на новый
    момент (тот же приём, что `send_task_deadline_reminder`) и выходим, не рассылая рано.

    `mark_wave_started` ставится ДО фан-аута сознательно: при падении посреди рассылки лучше
    недослать хвосту получателей, чем задвоить всем после рестарта. Метка атомарна (`WHERE
    started_notified_at IS NULL`) — повторное срабатывание/переармирование той же волны не
    проходит и не шлёт ничего."""
    try:
        from database.db import get_wave, mark_wave_started

        wave = await get_wave(wave_id)
        if not wave or wave.get("state") != "active":
            return

        now = _now_moscow_naive()
        try:
            starts_dt = datetime.strptime(wave["starts_at"], "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError, KeyError):
            starts_dt = now
        if starts_dt > now:
            schedule_wave_start(wave_id, starts_dt)
            return

        if not await mark_wave_started(wave_id, now.strftime("%Y-%m-%d %H:%M:%S")):
            return  # уже разослано — повторное срабатывание/переармирование, тишина

        for ambassador_id in await _wave_eligible_ambassador_ids(wave):
            await send_wave_start_dm(wave_id, ambassador_id)
            await asyncio.sleep(0.05)  # та же пауза между отправками, что в broadcast_run.py
    except Exception as e:
        logger.error(f"send_wave_start({wave_id}) failed: {e}")


async def send_wave_start_dm(wave_id: int, ambassador_id: int) -> None:
    """Отправка ОДНОГО стартового сообщения волны ОДНОМУ получателю — вызывается из фан-аута
    `send_wave_start` (D-30). Аргументы — только int. Перечитывает живое состояние ПЕРЕД
    отправкой (T-32-08-01): волна должна существовать и не быть в 'draft', получатель —
    по-прежнему амбассадор и участник ИМЕННО этой волны (`wave_eligible`). Любое из условий не
    выполнено — молча выходим, ничего не отправляя (вышедший из амбассадоров не получает
    ничего — D-30/D-32); свой try/except — сбой одного получателя (например, заблокировал
    бота) не обрывает фан-аут остальным."""
    try:
        from database.db import get_wave, get_user, list_wave_tasks, task_title
        from services.amb.ambassador_waves import wave_eligible
        from services.comms import quiet_hours
        from services.i18n import i18n
        import domain.game.labels as game_labels

        wave = await get_wave(wave_id)
        if not wave or wave.get("state") == "draft":
            return
        user = await get_user(ambassador_id)
        if not user or not wave_eligible(dict(user), wave):
            return
        # Тот же допуск, что у напоминания о дедлайне. Ряд — полный `get_user`
        # (`SELECT *`): урезанный список амбассадоров колонки status не несёт,
        # и пустой статус там читался бы как одобренный.
        allowed = await _game_open_filter()
        if not allowed(user):
            return

        tasks = await list_wave_tasks(wave_id, active_only=True)
        lang, tr_map = await i18n.context(ambassador_id)

        # IN-06 (32-REVIEW.md): «баллов»/«до» собирались f-строкой в обход i18n.tr — англоязычный
        # амбассадор видел их русскими, хотя весь остальной текст ЛС переведён.
        coins_word = i18n.tr("баллов", lang, tr_map)
        deadline_prefix = i18n.tr("до", lang, tr_map)
        # Тот же `event_city` получателя, что ниже уходит в шаблон волны как `wave_city`.
        # «без срока» — городской ключ реестра; пользователь уже загружен.
        wave_city = user.get("event_city")
        lines = []
        for t in tasks:
            # WR-12: `game_labels.task_deadline_text` уже возвращает готовое «без срока» для
            # задания без дедлайна — приклеивать «до » нужно ТОЛЬКО когда срок реально есть,
            # иначе делегат видит «до без срока».
            if game_labels.task_has_deadline(t):
                deadline_tail = f"{deadline_prefix} {await game_labels.task_deadline_text(t, wave_city)}"
            else:
                deadline_tail = await game_labels.task_deadline_text(t, wave_city)
            amount = game_labels.fill_template("{n} " + coins_word, n=int(t["coins"]))  # «1 балл»
            lines.append(f"• {html.escape(str(task_title(t)))} — {amount}, {deadline_tail}")
        tasks_block = "\n".join(lines)

        try:
            ends_dt = datetime.strptime(wave["ends_at"], "%Y-%m-%d %H:%M:%S")
            ends_txt = ends_dt.strftime("%d.%m")
        except (TypeError, ValueError, KeyError):
            ends_txt = str(wave.get("ends_at") or "")

        # D-11: вводный текст волны необязателен — {intro} подставляет пустую строку, а не
        # обрубок/висящее двоеточие; дефолт шаблона несёт перевод строки ПЕРЕД {intro}, так
        # что пустая подстановка оставляет лишнюю пустую строку — схлопываем её здесь, а не
        # правкой дефолта реестра (менеджер волен переписать шаблон по-своему).
        # WR-09: `intro_text` в БД — уже готовый HTML (`message.html_text` на записи), НЕ
        # сырой текст — повторный `html.escape` здесь превращал форматирование менеджера в
        # буквальные `&amp;`/`<b>`.
        intro = (wave.get("intro_text") or "").strip()
        intro_block = intro

        # CR-05: подстановка в текст, который правит менеджер, — цепочкой `.replace`
        # (`game_labels.fill_template`), НЕ `.format()`: посторонний `{`/`}` в тексте
        # менеджера не должен ронять рассылку целиком (T-073-03-05).
        from services.game import city_texts
        city = await city_texts.delegate_city(dict(user))
        template = i18n.tr(
            await get_setting_typed_for_city("wave_start_message_text", city), lang, tr_map,
        )
        text = game_labels.fill_template(
            await city_texts.fill_chat(template, city), wave=wave["number"], ends=ends_txt, intro=intro_block, tasks=tasks_block,
        )
        if not intro:
            text = text.replace("\n\n\n", "\n\n")

        button_text = i18n.tr(
            await get_setting_typed_for_city("wave_start_button_text", wave_city), lang, tr_map,
        )
        markup = InlineKeyboardMarkup(inline_keyboard=[[
            # Переиспользуем существующий делегатский экран списка заданий (page 0) —
            # handlers/user_actions.py::F.data.startswith("gtasks_page:") — вместо нового
            # обработчика: список заданий уже есть, отдельного «экрана волны» план не заводит.
            InlineKeyboardButton(text=button_text, callback_data="gtasks_page:0"),
        ]])

        now = _now_moscow_naive()

        async def _sender():
            await _send_delegate_message(
                ambassador_id, text, parse_mode="HTML", reply_markup=markup,
            )

        await quiet_hours.send_or_queue_text(
            now, ambassador_id, text, sender=_sender, parse_mode="HTML", reply_markup=markup,
        )
    except Exception as e:
        logger.error(f"send_wave_start_dm({wave_id}, {ambassador_id}) failed: {e}")


# ── Phase 32 (32-08, D-26): напоминание за сутки до дедлайна задания ─────────────────────

# Ночь 10.10: за сколько часов до дедлайна — настройка `wave_deadline_reminder_hours` (было 24 ч
# литералом). `schedule_task_deadline_reminder` синхронная (её зовут визард и сверка), поэтому
# значение держится здесь: читается на старте планировщика и в хуке записи настройки.
DEADLINE_REMINDER_HOURS_KEY = "wave_deadline_reminder_hours"
_deadline_reminder_hours = 24


async def load_deadline_reminder_hours() -> int:
    global _deadline_reminder_hours
    try:
        hours = int(await get_setting_typed(DEADLINE_REMINDER_HOURS_KEY))
    except (TypeError, ValueError):
        hours = 24
    _deadline_reminder_hours = hours if hours >= 1 else 24
    return _deadline_reminder_hours


def _deadline_lead() -> timedelta:
    return timedelta(hours=_deadline_reminder_hours)


def schedule_task_deadline_reminder(task_id: int, deadline: datetime) -> bool:
    """Разовая джоба напоминания до дедлайна ОДНОГО задания, на `deadline - N ч` (N —
    `wave_deadline_reminder_hours`, по умолчанию 24).
    Момент уже в прошлом — напоминать поздно, джоба НЕ ставится вовсе (не «догоняющая»
    отправка задним числом, в отличие от рассылки старта волны). Возвращает признак,
    поставлена ли она — `reconcile_wave_jobs` использует его, чтобы отличить «уже стоит» от
    «дедлайн слишком близко, реального пропуска нет»."""
    run_at = deadline - _deadline_lead()
    if run_at <= _now_moscow_naive():
        # Ревью 10.10: срок напоминания увеличили — новый момент уже прошёл, а старая
        # джоба стоит и сработала бы по прежнему сроку. Снимаем её и говорим в лог.
        cancel_task_deadline_reminder(task_id)
        logger.info(
            "Напоминания о дедлайне задания %s не будет: до дедлайна меньше %s ч",
            task_id, _deadline_reminder_hours,
        )
        return False
    get_scheduler().add_job(
        send_task_deadline_reminder, "date", run_date=run_at, args=[task_id],
        id=f"task_deadline_reminder_{task_id}", replace_existing=True,
    )
    return True


def _already_reminded(task: dict) -> bool:
    """Напоминание по ТЕКУЩЕМУ сроку задания уже ушло (`game_tasks.deadline_reminded_for`)."""
    sent_for = task.get("deadline_reminded_for")
    return bool(sent_for) and sent_for == task.get("deadline_at")


def cancel_task_deadline_reminder(task_id: int) -> None:
    """Fail-soft снятие по тому же id — уже сработала или не стояла вовсе, оба случая ОК."""
    try:
        get_scheduler().remove_job(f"task_deadline_reminder_{task_id}")
    except Exception:
        pass


async def _game_open_filter():
    """Тот же гейт, что пускает делегата в задания (`handlers.user_actions`:
    `ensure_registered` + `ensure_current_season` + `ensure_game_allowed`): заявка не
    pending/rejected, строка текущего сезона, делегации вуза — только при включённой игре.
    Жалоба 08.10: напоминание о дедлайне «Задания 15» ушло всем делегатам города, включая
    ~1000 отклонённых и только что подавших — им задания закрыты, а письмо «не сдано» пришло."""
    from domain.regform.engine import is_past_season_row

    event_season = await get_setting_typed("event_season") or None
    delegation_on = await get_setting_typed("delegation_game_enabled") == "on"

    def allowed(u: dict) -> bool:
        if not u:
            return False
        if (u.get("status") or "approved") in ("pending", "rejected"):
            return False
        if is_past_season_row(u, event_season):
            return False
        if u.get("delegation") and not delegation_on:
            return False
        return True

    return allowed


async def _task_out_of_wave_recipients(task: dict) -> list[int]:
    """Круг получателей задания ВНЕ волн (D-26, task.wave_id пуст): `audience == 'ambassadors'`
    — амбассадоры города задания, иначе — все делегаты этого города (`event_city` пуст —
    все города, без фильтра, тот же смысл, что и везде в проекте). Собственного аксессора в
    `database/db.py` для «все делегаты одного города» нет — этот план не имеет права трогать
    этот файл (вне `files_modified`), поэтому фильтрация — здесь, по уже существующим
    `list_ambassadors`/`get_all_users_dicts`."""
    from database.db import list_ambassadors, get_all_users_dicts
    import domain.cities as cities

    if task.get("audience") == "ambassadors":
        rows = await list_ambassadors(city_scope=cities.city_scope(task.get("event_city")))
        return [int(r["telegram_id"]) for r in rows]
    city = task.get("event_city")
    users = await get_all_users_dicts()
    if not city:
        return [int(u["telegram_id"]) for u in users]
    # WR-03 (32-REVIEW.md), тот же хвост в задании вне волн: «пусто/неизвестно = дефолтный
    # город» — везде в проекте (`cities.normalize_city`), а не только там, где город явно
    # заполнен. Сырое `== city` теряло делегатов дефолтного города с `event_city IS NULL`
    # (легаси-строки, импорт прошлого сезона) — они видят задание в списке (та же
    # `visible_tasks_for`/`list_active_tasks(city_scope=...)` нормализация), но напоминание о
    # дедлайне до них не доходило. Нормализация включается только при включённом модуле
    # городов — при выключенном `event_city` у задания в принципе не выставляется.
    if await cities.cities_module_on():
        target = cities.normalize_city(city)
        return [
            int(u["telegram_id"]) for u in users
            if cities.normalize_city(u.get("event_city")) == target
        ]
    return [int(u["telegram_id"]) for u in users if u.get("event_city") == city]


async def send_task_deadline_reminder(task_id: int) -> None:
    """Date-job target: напоминание за сутки до дедлайна ОДНОГО задания, только тем, кто ещё
    НЕ сдал (D-26 — `get_active_submission` не видит отклонённые сдачи, поэтому отклонённая
    сдача тоже считается «не сдал», делегат может пересдать). Перечитывает задание ДО
    формирования круга получателей: архивное или без срока — выход; срок сдвинули так, что
    до него снова больше суток — переставляем джобу на новый момент (та же id, `replace_
    existing=True` не удваивает) и выходим, не рассылая рано."""
    try:
        from database.db import (
            get_task, get_active_submission, get_user, list_ambassadors, get_wave, task_title,
            notice_blocked_ids,
        )
        from services.amb.ambassador_waves import wave_eligible, wave_open
        from services.comms import quiet_hours
        from services.i18n import i18n
        import domain.game.labels as game_labels

        task = await get_task(task_id)
        if not task or task.get("archived_at"):
            return
        deadline = game_labels.task_deadline(task)
        if deadline is None:
            return
        if _already_reminded(task):
            return  # по этому сроку уже напомнили — повтора нет (ревью 10.10)
        now = _now_moscow_naive()
        await load_deadline_reminder_hours()
        if deadline - _deadline_lead() > now:
            schedule_task_deadline_reminder(task_id, deadline)
            return
        if deadline <= now:
            # Дедлайн сдвинули РАНЬШЕ уже после постановки этой джобы — «скоро дедлайн» после
            # самого дедлайна вводит в заблуждение (WR-13в), не переставляем на прошедший
            # момент, просто не шлём.
            return

        wave_id = task.get("wave_id")
        if wave_id:
            wave = await get_wave(int(wave_id))
            # Задание волны, которая ещё не началась (черновик или запущенная заранее), делегатам
            # не видно — напоминать о нём нечего. Джоба взводится при создании задания, а волна
            # может так и остаться черновиком.
            if not wave or not wave_open(wave, now=now):
                return
            import domain.cities as cities
            recipients = []
            for a in await list_ambassadors(city_scope=cities.city_scope(wave.get("event_city"))):
                user = dict(a)
                user["is_ambassador"] = 1
                if wave_eligible(user, wave):
                    recipients.append(int(a["telegram_id"]))
        else:
            recipients = await _task_out_of_wave_recipients(task)

        # Шаблон — по городу ПОЛУЧАТЕЛЯ, один раз на город за прогон (кэш ниже).
        from domain.cities import get_setting_typed_for_city
        from services.game import city_texts
        templates: dict = {}
        game_open = await _game_open_filter()
        from database.db import mark_task_deadline_reminded
        # Отметка ДО рассылки: лучше недослать одному при сбое, чем разослать всем дважды.
        await mark_task_deadline_reminded(task_id, task.get("deadline_at") or "")
        title = task_title(task)
        # В карточке делегату — только день. В напоминании нужен час: иначе «12.10» не говорит,
        # что день ещё входит до 23:59. Подсказка настройки обещает в {deadline} дату и время.
        deadline_txt = game_labels.task_deadline_admin(task)
        blocked = await notice_blocked_ids("reminders", now)

        for uid in recipients:
            # CR-05: сбой у ОДНОГО получателя (например, кривой src в i18n) не должен
            # обрывать напоминание остальным несдавшим — тот же приём, что в `send_wave_results`.
            try:
                recipient = await get_user(uid) or {}
                if not game_open(recipient):
                    continue  # задания ему закрыты (отклонён, ждёт решения, прошлый сезон)
                if await get_active_submission(task_id, uid):
                    continue  # уже сдал (сдача не отклонена) — D-26: только несдавшим
                if uid in blocked:
                    continue  # отметка задания уже стоит; этому человеку письмо не кладём
                # Тихие часы откладывают текст на утро. Если утро уже после дедлайна,
                # «скоро срок» приходит задним числом — не ставим в очередь.
                due = await quiet_hours.defer_until(now, uid)
                if due is not None and due >= deadline:
                    continue
                city = await city_texts.delegate_city(recipient)
                if city not in templates:
                    templates[city] = await get_setting_typed_for_city(
                        "wave_deadline_reminder_text", city,
                    )
                lang, tr_map = await i18n.context(uid)
                template = await city_texts.fill_chat(i18n.tr(templates[city], lang, tr_map), city)
                text = game_labels.fill_template(
                    template, task=html.escape(str(title)), coins=int(task["coins"]),
                    deadline=deadline_txt,
                )

                async def _sender(cid=uid, txt=text):
                    await _send_delegate_message(cid, txt, parse_mode="HTML")

                await quiet_hours.send_or_queue_text(now, uid, text, sender=_sender, parse_mode="HTML")
                await asyncio.sleep(0.05)  # та же пауза между отправками, что в broadcast_run.py
            except Exception as e:
                logger.error(f"send_task_deadline_reminder({task_id}) recipient {uid} failed: {e}")
    except Exception as e:
        logger.error(f"send_task_deadline_reminder({task_id}) failed: {e}")


# ── Phase 32 (32-08, D-16/D-30): сводка менеджеру в конце волны ──────────────────────────

def schedule_wave_end(wave_id: int, ends_at: datetime) -> None:
    """Разовая джоба `f"wave_end_{wave_id}"` на момент конца волны. `replace_existing=True` —
    сдвиг даты волны просто перезаписывает джобу, без ручной отмены со стороны вызывающего.

    WR-05: `ends_at` в прошлом (бот лежал дольше `_MISFIRE_GRACE_SECONDS`, `jobs.sqlite`
    пересоздан, или волну завели/запустили задним числом) — та же ловушка и тот же приём, что
    уже применяется к старту волны (`schedule_wave_start_for_all`): «сейчас + минута», а не
    просроченный `run_date`, который APScheduler тихо выбрасывает как misfire — без этого
    волна оставалась `active` навсегда, а объявить итоги было неоткуда (карточка `active`-волны
    кнопки «Итоги» не показывает)."""
    now = _now_moscow_naive()
    run_at = ends_at if ends_at > now else now + timedelta(minutes=1)
    get_scheduler().add_job(
        send_wave_end_ping, "date", run_date=run_at, args=[wave_id],
        id=f"wave_end_{wave_id}", replace_existing=True,
    )


async def send_wave_end_ping(wave_id: int) -> None:
    """Date-job target: сводка менеджерам о конце волны (D-16/D-30), ровно один раз.
    `close_wave` — атомарный переход `active -> closing`; `False` (волна уже не 'active' —
    повторное срабатывание после переармирования, или менеджер уже объявил итоги руками) —
    молча выходим, ни одного сообщения (T-32-08-03).

    Текстовая обёртка над капабилити в `handlers/access/admin_caps.py` не поддерживает `reply_markup`
    (текст и кнопки шли бы раздельно), поэтому здесь используется публичный примитив резолва
    получателей `capability_holders(cap, city=...)` напрямую — тот же city-скоуп и тот же
    fallback на `config.ADMIN_IDS`, если у capability вовсе нет держателей (T-32-08-02).

    IN-09а (32-REVIEW.md): переход волны `active -> closing` (`close_wave`) происходит
    ВСЕГДА, независимо от тихих часов — только сама отправка менеджерам откладывается
    (`quiet_hours.send_or_queue_text`, тот же приём, что `send_wave_start_dm`). Раньше
    сообщение уходило напрямую через `_safe_send` в 23:59:59 (момент конца волны) мимо тихих
    часов менеджера."""
    try:
        import domain.game.labels as game_labels
        from services.comms import quiet_hours
        from services.amb.ambassador_waves import close_wave, wave_end_summary
        from handlers.access.admin_caps import capability_holders

        if not await close_wave(wave_id):
            return
        summary = await wave_end_summary(wave_id)
        wave = summary["wave"] or {}
        city = wave.get("event_city")

        top_lines = [
            f"{row['place']}. {html.escape(str(row.get('name') or row['user_id']))} — {row['points']}"
            for row in summary["top"]
        ]
        top_txt = "; ".join(top_lines) if top_lines else "пока пусто"

        # CR-05: `.replace`-подстановка (fill_template), не `.format()` — менеджерский текст
        # может содержать посторонний `{`/`}`.
        template = await get_setting_typed_for_city("wave_end_manager_text", city)
        text = game_labels.fill_template(
            template, wave=wave.get("number"), top=top_txt, pending=summary["pending"],
        )
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🏁 Объявить итоги", callback_data=f"wavefin:{wave_id}")],
            [InlineKeyboardButton(text="📋 Открыть сдачи на проверке", callback_data="admin_game_review")],
        ])

        recipients = await capability_holders("moderate_game", city=city)
        if not recipients:
            recipients = list(config.ADMIN_IDS)
        now = _now_moscow_naive()
        for uid in recipients:
            async def _sender(cid=uid):
                await _safe_send(
                    lambda c: _bot.send_message(c, text, parse_mode="HTML", reply_markup=markup), cid,
                )
            await quiet_hours.send_or_queue_text(
                now, uid, text, sender=_sender, parse_mode="HTML", reply_markup=markup,
            )
    except Exception as e:
        logger.error(f"send_wave_end_ping({wave_id}) failed: {e}")


# ── Phase 32 (32-11, D-16/D-17): рассылка итогов волны из неизменяемого снимка ───────────
# CR-06: джоба принимает ТОЛЬКО `wave_id` (как все остальные джобы этого файла) и читает ВЕСЬ
# снимок из БД (`database.db.get_wave_results(wave_id, winners_only=False)`) — до этой правки
# личные места/баллы всех НЕ-призёров жили ТОЛЬКО в JSON-аргументе джобы: потеря джобы
# (`jobs.sqlite` пересоздан, простой дольше `_MISFIRE_GRACE_SECONDS`) или падение посреди
# рассылки теряло их навсегда — пересчитать из `wave_rating` задним числом D-17 запрещает.
# Персональная отметка `notified_at` на каждой строке снимка делает рассылку идемпотентной и
# возобновляемой: повторный запуск (после сбоя, после `reconcile_wave_jobs`) шлёт только тем,
# кому ещё не ушло, не задваивая уже получивших.

def schedule_wave_results_broadcast(wave_id: int) -> None:
    """Разовая джоба рассылки итогов ОДНОЙ волны, id `wave_results_broadcast_{wave_id}`,
    `replace_existing=True`. «Сейчас + минута», не «прямо сейчас внутри хендлера»: рассылка
    сотням участников не должна выполняться внутри обработчика кнопки менеджера (T-32-11-06) и
    обязана пережить рестарт бота — тот же приём, что `schedule_payment_reminder`/`schedule_
    wave_start`."""
    run_at = _now_moscow_naive() + timedelta(minutes=1)
    get_scheduler().add_job(
        send_wave_results, "date", run_date=run_at, args=[wave_id],
        id=f"wave_results_broadcast_{wave_id}", replace_existing=True,
    )


async def send_wave_results(wave_id: int) -> None:
    """Date-job target: рассылка итогов волны (D-16/D-17). Идемпотентна и возобновляема: волна
    не в состоянии 'announced' (откатили руками) — молча выходим; каждая строка снимка с уже
    проставленным `notified_at` пропускается (CR-06) — повторное срабатывание/переармирование
    досылает только хвост, не задваивая доставленное.

    Снимок — ЕДИНСТВЕННЫЙ источник личных мест/баллов (`database.db.get_wave_results(wave_id,
    winners_only=False)`), не пересчитанный на лету рейтинг волны (сдача, одобренная уже ПОСЛЕ
    объявления, не имеет права задним числом поменять то, что участник увидит в сообщении об
    итогах — T-32-11-01). Каждому неотправленному участнику уходит `wave_results_announce_text`;
    призёрам (`is_winner` в снимке) ДОПОЛНИТЕЛЬНО — `wave_results_winner_text` с текстом приза
    `wave_results_prize_text` (D-19: сам приз бот не выдаёт, это только текст). Оба сообщения —
    через `services.i18n.i18n.context` (язык участника), `quiet_hours.send_or_queue_text` и
    `_safe_send` (внутри `sender`), с паузой между получателями; свой `try/except` НА КАЖДОГО
    получателя (CR-05) — сбой одного (кривой src в i18n, блокировка бота) не обрывает рассылку
    остальным."""
    try:
        from database.db import (
            get_wave, get_wave_results, get_display_names, mark_wave_result_notified, get_user,
        )
        import domain.game.labels as game_labels
        from services.comms import quiet_hours
        from services.i18n import i18n

        wave = await get_wave(wave_id)
        if not wave or wave.get("state") != "announced":
            return

        snapshot = await get_wave_results(wave_id, winners_only=False)  # уже ORDER BY place ASC
        if not snapshot:
            return
        total = len(snapshot)

        winners = [r for r in snapshot if r["is_winner"]]
        winner_ids = {int(w["user_id"]) for w in winners}
        winner_names = await get_display_names([int(w["user_id"]) for w in winners])
        winners_txt = "; ".join(
            f"{w['place']}. {html.escape(game_labels.public_participant_name(winner_names.get(int(w['user_id'])), None))}"
            for w in winners
        ) or "—"

        # Тексты — по городу ПОЛУЧАТЕЛЯ (у джобы нет контекста города), один раз на город.
        from database.db import get_user
        from domain.cities import get_setting_typed_for_city
        from services.game import city_texts
        texts_by_city: dict = {}

        async def _raw(city):
            if city not in texts_by_city:
                texts_by_city[city] = [
                    await get_setting_typed_for_city(k, city) for k in (
                        "wave_results_announce_text", "wave_results_winner_text",
                        "wave_results_prize_text",
                    )
                ]
            return texts_by_city[city]
        wave_number = wave.get("number")
        now = _now_moscow_naive()

        for row in snapshot:
            if row.get("notified_at"):
                continue  # этому участнику итоги уже ушли — не задваиваем (CR-06)
            user_id = int(row["user_id"])
            place = int(row["place"])
            points = int(row["points"])
            try:
                if not await mark_wave_result_notified(
                    wave_id, user_id, now.strftime("%Y-%m-%d %H:%M:%S"),
                ):
                    continue  # отметил параллельный тик той же джобы — не шлём вторично

                city = await city_texts.delegate_city(dict(await get_user(user_id) or {}))
                announce_raw, winner_raw, prize_raw = await _raw(city)
                lang, tr_map = await i18n.context(user_id)
                text = game_labels.fill_template(
                    await city_texts.fill_chat(i18n.tr(announce_raw, lang, tr_map), city),
                    wave=wave_number, winners=winners_txt, place=place, total=total, points=points,
                )

                async def _sender(cid=user_id, txt=text):
                    await _send_delegate_message(cid, txt, parse_mode="HTML")

                await quiet_hours.send_or_queue_text(now, user_id, text, sender=_sender, parse_mode="HTML")
                await asyncio.sleep(0.05)  # та же пауза между отправками, что в broadcast_run.py

                if user_id not in winner_ids:
                    continue
                prize_text = await city_texts.fill_chat(i18n.tr(prize_raw, lang, tr_map), city)
                winner_text = game_labels.fill_template(
                    await city_texts.fill_chat(i18n.tr(winner_raw, lang, tr_map), city),
                    wave=wave_number, place=place, points=points, prize=prize_text,
                )

                async def _winner_sender(cid=user_id, txt=winner_text):
                    await _send_delegate_message(cid, txt, parse_mode="HTML")

                await quiet_hours.send_or_queue_text(
                    now, user_id, winner_text, sender=_winner_sender, parse_mode="HTML",
                )
                await asyncio.sleep(0.05)
            except Exception as e:
                logger.error(f"send_wave_results({wave_id}) recipient {user_id} failed: {e}")
    except Exception as e:
        logger.error(f"send_wave_results({wave_id}) failed: {e}")


# ── Phase 32 (32-08, T-32-08-07): переармирование джоб волн на старте бота ───────────────

async def reconcile_wave_jobs() -> None:
    """Вызывается из `init_scheduler` после существующих реконсиляций. По АКТИВНЫМ волнам
    заново ставит недостающие джобы: стартовую рассылку (только для волн, у которых
    `started_notified_at` пуст — уже стартовавшая волна не рассылается заново),
    напоминания по заданиям волны (только для заданий с будущим сроком — прошедшее
    напоминание не воскрешается) и джобу конца волны. Идемпотентно: все идентификаторы
    детерминированные, `replace_existing=True` не плодит дублей — повторный вызов на уже
    полностью взведённом хранилище — no-op по факту (джобы просто перезаписываются теми же
    значениями).

    CR-06: по волнам `announced` с неразосланными строками снимка (`notified_at IS NULL` хотя
    бы у одной) заново ставит джобу рассылки итогов — потерянная джоба (пересозданный
    `jobs.sqlite`, простой дольше `_MISFIRE_GRACE_SECONDS`, необработанное исключение в старой
    версии рассылки) лечится обычным рестартом бота, без ручного SQL и без повторной отправки
    уже уведомлённым (`send_wave_results` сама пропускает строки с проставленным `notified_at`).

    WR-13(б) (32-FIX-common-2): выше переармируются только задания волн из `states=("active",)`
    — задание ВНЕ волн (`wave_id` пуст) со своим сроком раньше вообще не переармировалось,
    хотя напоминание о нём ставит тот же `schedule_task_deadline_reminder` (визард бота при
    создании — `handlers/game/admin_game_waves.py`, а любую правку дедлайна из Mini App лечит
    отдельная точка `task_changed`). Ниже — второй проход по всем активным (не архивным)
    заданиям без волны; идемпотентно (та же `replace_existing=True`), прошедшее напоминание не
    воскрешается — `schedule_task_deadline_reminder` сама возвращает `False` на прошедший
    момент и джобу не ставит."""
    try:
        from database.db import (
            list_active_tasks, list_waves, list_wave_tasks, count_wave_results_pending_notify,
        )
        import domain.game.labels as game_labels

        waves = await list_waves(states=("active",))
        for wave in waves:
            wave_id = int(wave["id"])
            if not wave.get("started_notified_at"):
                await schedule_wave_start_for_all(wave_id)
            try:
                ends_dt = datetime.strptime(wave["ends_at"], "%Y-%m-%d %H:%M:%S")
                schedule_wave_end(wave_id, ends_dt)
            except (TypeError, ValueError, KeyError):
                pass

            tasks = await list_wave_tasks(wave_id, active_only=True)
            for t in tasks:
                deadline = game_labels.task_deadline(t)
                if deadline is not None and not _already_reminded(t):
                    schedule_task_deadline_reminder(int(t["id"]), deadline)

        for t in await list_active_tasks():
            if t.get("wave_id"):
                continue  # уже переармировано выше вместе со своей волной
            deadline = game_labels.task_deadline(t)
            if deadline is not None and not _already_reminded(t):
                schedule_task_deadline_reminder(int(t["id"]), deadline)

        for wave in await list_waves(states=("announced",)):
            wave_id = int(wave["id"])
            if await count_wave_results_pending_notify(wave_id) > 0:
                schedule_wave_results_broadcast(wave_id)
    except Exception as e:
        logger.error(f"reconcile_wave_jobs failed: {e}")
