"""Phase 19 (08, D-01/RESEARCH Pattern 7) — джоба бота: разбор `miniapp_outbox`.

Веб-процесс `miniapp` пишет побочные эффекты своих write-действий в таблицу
`miniapp_outbox` (план 19-04, `miniapp/outbox.py::enqueue`) вместо того, чтобы говорить с
Telegram или пересобирать таблицу самому — единственный писатель в Bot API и владелец
`services/game/game_sync.py::request_resync` debounce-таймера остаётся бот. Эта джоба —
единственное место, где очередь читается и разбирается.

Диспетчер по `kind` — закрытый набор (T-19-55): неизвестный `kind` НЕ исполняется (никогда
не eval/exec произвольного payload), а помечается ошибкой как любой другой сбой.

- `submission_created` -> `services.game_digest.notify_submission(bot, ...)` — тот же путь
  уведомления менеджеров, что и у сдачи из бота (режим «каждую сдачу»/дайджест решает сама
  функция).
- `submission_reviewed` -> `services.game.game_sync.request_resync()` — debounced, синхронная,
  схлопывает пачку событий в один ребилд вкладок геймы. Делегата о решении по сдаче уведомляет
  сам Mini App (план 19-05) — повторно НЕ уведомляем.
- `task_changed` -> тот же `request_resync()` ПЛЮС (фикс WR-13 фазы 32) переармирование
  напоминания за сутки до дедлайна: перечитывает задание и зовёт
  `services.scheduler.schedule_task_deadline_reminder`/`cancel_task_deadline_reminder` —
  единственный путь, каким создание/правка/архивация/удаление задания в Mini App может
  тронуть джобу APScheduler бота (сам планировщик живёт только в процессе бота). До этого
  фикса задание, созданное или получившее срок ИЗ Mini App, никогда не получало напоминание —
  ветка умела только просить ребилд вкладок геймы.
- `coins_manual` (16.09) -> `services.game.coins_notify.notify_manual_coins(bot, ...)` + тот же
  `request_resync()`. Ручные монеты из приложения делегату НЕ приходили вовсе: ветка умела
  только ребилд вкладок, тогда как путь из чата (мастер «🪙 Монеты», `/coins`) уведомлял. Текст
  один на оба пути, уведомление идёт через тихие часы.
- `reg_finalized` / `reg_edited` -> `services.registration.reg_finalize.post_finalize(bot, telegram_id, mode,
  ...)` (Phase 21, 21-08) — тот же хвост (Sheets/уведомления менеджерам/приветствие при
  auto-approve), что и прямой вызов из чата (`handlers/registration.py::finalize_registration`).
  Payload несёт только `telegram_id` (T-21-08) — для `reg_edited` недостающие
  `changed_columns`/`remoderated`/`resubmitted` дочитывает `services.registration.reg_finalize.
  derive_edit_facts` из уже записанной `reg_answer_history`/`users.status`.
- `reg_resume_upload` -> `services.registration.reg_finalize.handle_resume_upload(bot, ...)` — резюме,
  загруженное в Mini App: Nextcloud + ячейка «Резюме (ссылка)» + копия делегату в чат (D-05).
- `reg_fsm_reset` (quick 260904-3vm, эстафета) -> сбрасывает FSM бота (`dp.storage`) для
  `telegram_id` из payload: `storage.set_state(key, None)` + `storage.set_data(key, {})`, где
  `key = StorageKey(bot_id=bot.id, chat_id=tid, user_id=tid)` (личка: chat_id == user_id, та
  же идиома, что `_stamp_reg_step`). Требует `init_fsm_storage(dp.storage)`, вызванный из
  `main.py` при старте — без него ветка логирует предупреждение и no-op (fail-soft: строка
  всё равно выходит из очереди обработанной, ретраить нечего чинить сбоем БД). При
  `reason="takeover"` дополнительно шлёт делегату `reg_handoff_to_app_text` — сбой отправки
  ловится отдельным try/except и не должен приводить к ретраю сброса FSM.
- `application_decided` -> `services.applications.application_effects.apply_decision_effects(bot,
  telegram_id, status, reason)` (Phase 23, план 23-04, D-06) — приветствие/отказ делегату
  по заявке отбора + лист, тот же хвост, что и прямой вызов из `handlers/applications/admin_moderation.py`.
  Событие ставится не сразу: `miniapp/outbox.py::flush_application_decisions` переносит его
  из журнала `application_decisions` только после истечения окна отмены.
- `application_mass_approved` -> `services.applications.application_effects.mass_approve_effects(bot,
  ids)` (D-07) — welcome-рассылка + один batch-sync листа для «Принять всех N»; у массового
  одобрения нет отмены, это событие ставится сразу в `miniapp/routers/applications.py`.
- `checkin_first_entry` -> `services.forum.checkin.fire_first_entry(bot, **payload)` (24.09) —
  слушатели первой отметки входа делегата, отмеченного сканером/поиском Mini App. Слушатели
  fail-soft сами, строка из очереди выходит обработанной даже при их сбое (не ретраим).
- `onsite_approved` -> `services.forum.onsite_reg.after_onsite_approved(bot, telegram_id)` (D-41) —
  человека одобрили у стойки в сканере Mini App: строка листа, сообщение и QR (только ПОСЛЕ
  одобрения, D-02). Каждый шаг fail-soft сам.
- `amb_tier_reached` -> `services.amb.amb_tiers_notify.deliver_tier_notification(bot, telegram_id,
  tier, left)` — амбассадор СкиллАп дошёл до новой ступени. Событие ставит
  `services.amb.amb_tiers.check_tiers` и из бота, и из веб-процесса (одобрение в Mini App после
  окна отмены); событие на старшую из новых ступеней и на ступень разбора резюме, если она
  среди новых (ступень 1 при прыжке помечается сразу). Повтор
  безопасен: доставка сначала атомарно ставит `notified_at`, второе сообщение не уходит.
- `reject_rules_recheck` -> `services.applications.reject_rules_notify.on_settings_written_batch(keys)` —
  веб выключил вопрос анкеты или поменял список вариантов. Payload — только ключи настроек.
  Повтор безопасен: сообщение уходит в том вызове, где пауза правила только что появилась.
- `participation_withdraw` -> `services.registration.participation_withdraw.notify_organizers` —
  делегат просит больше не участвовать. Payload — только `telegram_id` и `question_id`.
  Город сужает рассылку. Ноль получателей оставляет строку в очереди. Тот же payload второй
  раз не ставится (`enqueue_miniapp_outbox_once`).

At-least-once, с ретраями (T-19-56): исключение -> `mark_miniapp_outbox_failed` (`attempts+1`,
текст ошибки). Успех помечает строку сразу, до следующей в пачке: рестарт посреди пачки не
отправляет уже ушедшее ещё раз. Перед отправкой строка перечитывается — уже обработанную не
шлём. `personal_letter`, `application_decided` и `application_mass_approved` дополнительно
занимают каждого адресата в `miniapp_send_ledger` до вызова Telegram и закрывают фазу после
ответа. Обрыв между этими записями оставляет «исход неизвестен, требуется сверка» и сам
письмо не повторяет: ровно одну доставку внешнего Telegram обещать нельзя. Доказанный отказ
по-прежнему можно забрать снова. После `MAX_ATTEMPTS` строка сразу выходит из очереди, в лог пишется error, и владельцам
бота уходит то же предупреждение, что после исчерпанных ретраев листа (`_send_admin_alert`).
Одна битая строка проход не стопорит. Повтор обработчика безвреден (дайджест и ребилд листа
это уже переживают), но на него пачка больше не опирается.

Монет в очереди нет и быть не может (начисление делает `miniapp` напрямую через `add_coins`,
план 19-05) — `drain` не вызывает `add_coins` ни при каком `kind`.

Логи содержат только идентификаторы строки/сдачи, никогда payload целиком (T-19-57 — payload
может нести ПД, например имя делегата).
"""
import logging
from shared.secret_redact import redact_secrets

from database.db import (
    get_miniapp_outbox_row,
    list_unprocessed_miniapp_outbox,
    mark_miniapp_outbox_failed,
    mark_miniapp_outbox_processed,
    get_task,
    get_user,
    task_title,
)
from services.applications.application_effects import apply_decision_effects, mass_approve_effects
from services.game.coins_notify import notify_manual_coins
from services.game_digest import notify_submission
from services.game.game_sync import request_resync
from services.registration.reg_finalize import post_finalize, derive_edit_facts, handle_resume_upload
from services.infra.timeutil import msk_now
from domain.settings.schema import get_setting_typed

logger = logging.getLogger(__name__)

DRAIN_LIMIT = 50
MAX_ATTEMPTS = 5

# set once at startup (main.py -> init_fsm_storage(dp.storage)),
# same idiom as handlers/payment.py::init_payment_module. Хранилище — SQLite в forum.db;
# веб сбрасывает FSM только этой веткой (reg_fsm_reset).
_storage = None


def init_fsm_storage(storage) -> None:
    global _storage
    _storage = storage


async def _reset_fsm(bot, telegram_id: int, reason: str) -> None:
    """Сбрасывает FSM бота для `telegram_id` и (только при takeover) уведомляет делегата.
    Fail-soft: без `init_fsm_storage` — предупреждение, без падения (строка всё равно
    считается обработанной, ретраить нечего чинить сбоем настройки процесса)."""
    if _storage is None:
        logger.warning(
            "miniapp_outbox: reg_fsm_reset telegram_id=%s reason=%s — FSM storage не "
            "инициализирован (init_fsm_storage не вызван), пропуск", telegram_id, reason,
        )
        return
    from aiogram.fsm.storage.base import StorageKey

    key = StorageKey(bot_id=bot.id, chat_id=telegram_id, user_id=telegram_id)
    await _storage.set_state(key, None)
    await _storage.set_data(key, {})
    if reason == "takeover":
        try:
            text = await get_setting_typed("reg_handoff_to_app_text")
            await bot.send_message(telegram_id, text)
        except Exception as exc:
            logger.warning(
                "miniapp_outbox: reg_fsm_reset takeover-уведомление telegram_id=%s не "
                "доставлено (%s)", telegram_id, exc,
            )

# Закрытый набор kind -> "просто попросить ребилд" (T-19-55). submission_created, coins_manual
# и task_changed обрабатываются отдельными ветками ниже (у них свои обработчики поверх
# request_resync).
_RESYNC_KINDS = frozenset({"submission_reviewed"})


async def _handle_task_changed(payload: dict) -> None:
    """Фикс WR-13 (фаза 32): создание/правка/архивация/удаление задания из Mini App
    переармирует напоминание за сутки до дедлайна (D-26) — единственная точка, где событие
    Mini App доходит до планировщика бота. Перечитывает задание ЗАНОВО (не доверяет
    payload) — к моменту разбора очереди задание могло смениться ещё раз.

    Удалено / в архиве / без срока -> снимаем джобу (fail-soft, `cancel_task_deadline_
    reminder` сама терпит отсутствие джобы). Есть срок -> `schedule_task_deadline_reminder`;
    если он вернул False (момент `дедлайн - 24ч` уже в прошлом — дедлайн сдвинули раньше,
    чем на сутки вперёд), старую джобу снимаем явно — иначе она сработает уже ПОСЛЕ нового,
    более раннего дедлайна и напомнит слишком поздно."""
    from database.db import get_task
    from services.scheduler import cancel_task_deadline_reminder, schedule_task_deadline_reminder
    from domain.game.labels import task_deadline

    task_id = payload.get("task_id")
    if task_id is None:
        return
    task = await get_task(task_id)
    if task is None or task.get("archived_at"):
        cancel_task_deadline_reminder(task_id)
        return
    deadline = task_deadline(task)
    if deadline is None:
        cancel_task_deadline_reminder(task_id)
        return
    if not schedule_task_deadline_reminder(task_id, deadline):
        cancel_task_deadline_reminder(task_id)


async def _handle_manual_coins(bot, payload: dict) -> None:
    """16.09: ручные монеты из Mini App — уведомить делегата ТЕМ ЖЕ текстом, что путь из чата
    (`services/game/coins_notify.py`, общий и для мастера «🪙 Монеты», и для `/coins`), через тихие
    часы. До этой правки ветка только просила ребилд вкладок — делегат не узнавал о монетах
    вовсе, хотя в чате узнавал.

    `reason`/`balance` строка несёт с 16.09; у строк, поставленных ДО правки, их нет — баланс
    дочитываем из БД, причину оставляем пустой. Уведомление fail-soft (возвращает bool, не
    бросает): начисление уже записано, и ретраить весь ребилд из-за заблокировавшего бота
    делегата незачем."""
    from database.db import get_balance

    user_id = payload.get("user_id")
    balance = payload.get("balance")
    if balance is None:
        balance = await get_balance(user_id)
    await notify_manual_coins(
        bot, user_id, int(payload.get("delta") or 0), payload.get("reason") or "", int(balance),
    )
    request_resync()


async def _old_row_task_title(payload: dict) -> str:
    """Строка от приложения прежней версии несёт только текст задания: название берём у самого
    задания, а если его уже нет — первую строку текста (`task_title`)."""
    task = await get_task(payload["task_id"]) if payload.get("task_id") else None
    return task_title(task or {"text": payload.get("task_text")})


async def _handle_row(bot, kind: str, payload: dict, *, outbox_id: int | None = None) -> None:
    """Один вызов на строку. Бросает исключение на неизвестном `kind` или на сбое
    обработчика — `drain` решает, что делать с попыткой."""
    if kind == "submission_created":
        await notify_submission(
            bot,
            submission_id=payload.get("submission_id"),
            user_id=payload.get("user_id"),
            task_id=payload.get("task_id"),
            task_title=payload.get("task_title") or await _old_row_task_title(payload),
            submitter_name=payload.get("submitter_name"),
        )
        return
    if kind in _RESYNC_KINDS:
        request_resync()
        return
    if kind == "task_changed":
        await _handle_task_changed(payload)
        request_resync()
        return
    if kind == "coins_manual":
        await _handle_manual_coins(bot, payload)
        return
    if kind in ("reg_finalized", "reg_edited"):
        # Исход анкеты уже записан в finalize_data. Повтор строки не создаёт второй успех.
        # analytics — только техническая ссылка попытки, без ответов.
        telegram_id = payload.get("telegram_id")
        mode = "new" if kind == "reg_finalized" else "edit"
        changed_columns, remoderated, resubmitted = None, False, False
        if mode == "edit":
            full = await get_user(telegram_id) or {}
            changed_columns, remoderated, resubmitted = await derive_edit_facts(telegram_id, full)
        await post_finalize(
            bot, telegram_id, mode,
            changed_columns=changed_columns, remoderated=remoderated, resubmitted=resubmitted,
        )
        return
    if kind == "reg_resume_upload":
        await handle_resume_upload(
            bot, payload.get("telegram_id"), payload.get("file_id"), payload.get("filename")
        )
        return
    if kind == "reg_fsm_reset":
        await _reset_fsm(bot, payload.get("telegram_id"), payload.get("reason"))
        return
    if kind == "application_decided":
        await apply_decision_effects(
            bot, payload.get("telegram_id"), payload.get("status"), payload.get("reason"),
            outbox_id=outbox_id,
        )
        return
    if kind == "application_mass_approved":
        await mass_approve_effects(bot, payload.get("ids") or [], outbox_id=outbox_id)
        return
    if kind == "checkin_first_entry":
        from services.forum.checkin import fire_first_entry  # ленивый: checkin тянет segno/sheets

        await fire_first_entry(bot, **payload)
        return
    if kind == "onsite_approved":
        # D-41/D-02: одобрение у стойки из Mini App — лист, сообщение и QR человеку шлёт бот.
        from services.forum.onsite_reg import after_onsite_approved  # ленивый, как checkin выше

        await after_onsite_approved(bot, payload.get("telegram_id"))
        return
    if kind == "amb_tier_reached":
        # Ступень амбассадора СкиллАп: одно сообщение на ступень даже при повторной доставке.
        from services.amb.amb_tiers_notify import deliver_tier_notification  # ленивый, как выше

        await deliver_tier_notification(
            bot, payload.get("telegram_id"), payload.get("tier"), payload.get("left"),
        )
        return
    if kind == "bot_profile_changed":
        # 08.10: описание бота правят в приложении, а ставить его в Telegram может только бот.
        from services.bot.bot_profile import sync_bot_profile  # ленивый, как выше

        await sync_bot_profile(bot)
        return
    if kind == "reject_rules_recheck":
        # Идемпотентность держит active_rules: paused_changed истинен ровно в вызове,
        # где пауза появилась. Повтор того же события второго сообщения не шлёт.
        from services.applications import reject_rules_notify  # ленивый: модуль тянет планировщик

        await reject_rules_notify.on_settings_written_batch(list(payload.get("keys") or []))
        return
    if kind == "reserve_invite":
        # «Позвать резерв» из Mini App: тот же deliver, что кнопка чата.
        # Строка приглашения пишется внутри deliver до send_message.
        from domain.cities import ALL_CITIES, admin_selected_city
        from services.forum.reserve_invite import deliver, ids_for_action

        try:
            admin_id = int(payload.get("admin_id") or 0)
        except (TypeError, ValueError):
            return
        if admin_id <= 0:
            return
        code = await admin_selected_city(admin_id)
        if code == ALL_CITIES:
            return
        mode = payload.get("mode") if payload.get("mode") in ("all", "selected") else "selected"
        selected = []
        for item in payload.get("selected") or []:
            try:
                selected.append(int(item))
            except (TypeError, ValueError):
                continue
        ids = await ids_for_action(admin_id, rule_id=None, mode=mode, selected=selected)
        if not ids:
            return
        await deliver(bot, admin_id, ids, city_code=code, rule_id=None)
        return
    if kind == "survey_nudge":
        from database.db import get_poll
        from services.comms.survey_nudge import nudge_ids, nudge_scope, other_city, send_nudge

        try:
            admin_id = int(payload.get("admin_id") or 0)
            poll_id = int(payload.get("poll_id") or 0)
        except (TypeError, ValueError):
            return
        poll = await get_poll(poll_id) if poll_id else None
        if not poll or poll.get("kind") != "survey" or poll.get("status") != "open":
            return
        scope = await nudge_scope(admin_id)
        if other_city(scope, poll):
            return
        ids = await nudge_ids(poll_id, city_scope=scope)
        if not ids:
            return
        await send_nudge(bot, poll, ids)
        return
    if kind == "personal_letter":
        from services.applications.personal_letter import deliver_text

        await deliver_text(bot, payload, outbox_id=outbox_id)
        return
    if kind == "participation_withdraw":
        from services.registration.participation_withdraw import notify_organizers

        try:
            telegram_id = int(payload.get("telegram_id") or 0)
            question_id = int(payload.get("question_id") or 0)
        except (TypeError, ValueError):
            return
        if not telegram_id or not question_id:
            return
        sent = await notify_organizers(bot, telegram_id, question_id)
        if sent == 0:
            raise RuntimeError("participation_withdraw: organizers were not notified")
        return
    if kind == "settings_changed":
        # 09.10: правка в приложении запускает те же реакции, что запись из бота.
        from services.settings.audit import run_setting_hooks_batch  # ленивый, как выше

        if "bot_name" in (payload.get("keys") or []):
            # Имя бота из приложения: ставит бот, отказ Telegram — сообщением автору правки.
            from services.bot.bot_profile import apply_name_from_app

            await apply_name_from_app(bot, payload.get("by"), payload.get("prev_bot_name"))
        await run_setting_hooks_batch([str(key) for key in payload.get("keys") or []])
        # Выключение модерации из приложения. Кнопка бота это поле не ставит и шлёт текст сама.
        # Письмо регистрирует процесс бота: этот модуль handlers не импортирует.
        notifier = _approval_notifier
        if notifier is not None:
            await notifier(bot, payload.get("approval_turned_auto") or [], payload.get("by"))
        return
    raise ValueError(f"unknown miniapp_outbox kind: {kind!r}")


_approval_notifier = None


def register_approval_notifier(fn) -> None:
    """Бот подставляет письмо держателям `moderate_reg`. Пока никто не подписался — тишина."""
    global _approval_notifier
    _approval_notifier = fn


def _processed_stamp() -> str:
    return msk_now().strftime("%Y-%m-%d %H:%M:%S")


def _outbox_giveup_text(row_id: int, kind) -> str:
    """Тот же тон, что у `_alert_admins_sheet_failure`: что случилось и что сделать.
    Payload в текст не входит — там могут быть имя и контакты."""
    label = kind if isinstance(kind, str) and kind else "неизвестный"
    return (
        f"⚠️ Очередь приложения: не удалось выполнить действие после {MAX_ATTEMPTS} попыток "
        f"(строка {row_id}, {label}). Письмо или запись могли не дойти. "
        "Сверьте результат по номеру строки и виду операции. "
        "При подтверждённом сбое устраните причину и повторите действие в приложении. "
        "Если исход неизвестен, решение о повторе примите после сверки доставки."
    )


async def _notify_outbox_gave_up(row_id: int, kind) -> None:
    """Держатели — те же, что у пути таблицы: `config.ADMIN_IDS` через `_send_admin_alert`.
    Сбой письма не возвращает строку в очередь."""
    try:
        from services.sheets.sheets import _send_admin_alert

        await _send_admin_alert(_outbox_giveup_text(row_id, kind))
    except Exception as e:
        logger.error(f"miniapp_outbox: give-up alert for row {row_id} failed: {e}")


async def drain(bot) -> int:
    """Разбирает до `DRAIN_LIMIT` необработанных строк `miniapp_outbox`. Возвращает число
    строк, покинувших очередь в этом вызове (успех + сдача после `MAX_ATTEMPTS`).
    Пустая очередь -> 0, без единого вызова обработчиков. Уже обработанную строку,
    попавшую в снимок, не шлём и в счётчик не кладём."""
    rows = await list_unprocessed_miniapp_outbox(limit=DRAIN_LIMIT)
    done = 0

    for row in rows:
        row_id = row["id"]
        fresh = await get_miniapp_outbox_row(row_id)
        if fresh is None or fresh.get("processed_at"):
            continue
        kind = fresh.get("kind")
        try:
            await _handle_row(bot, kind, fresh.get("payload") or {}, outbox_id=row_id)
        except Exception as e:
            # T-19-57: только id и kind в логе, никогда payload (может нести ПД).
            logger.error(f"miniapp_outbox: row {row_id} (kind={kind}) failed: {e}")
            await mark_miniapp_outbox_failed(row_id, redact_secrets(e))
            attempts_now = (fresh.get("attempts") or 0) + 1
            if attempts_now >= MAX_ATTEMPTS:
                logger.error(
                    f"miniapp_outbox: row {row_id} (kind={kind}) exceeded {MAX_ATTEMPTS} "
                    "attempts — giving up, removing it from the queue"
                )
                await mark_miniapp_outbox_processed([row_id], _processed_stamp())
                await _notify_outbox_gave_up(row_id, kind)
                done += 1
            continue
        await mark_miniapp_outbox_processed([row_id], _processed_stamp())
        done += 1

    return done
