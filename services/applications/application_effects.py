"""Phase 23 (23-02, APP-TINDER-01) — хвост решения по заявке, которому физически нужен `bot`.

Перенесено из `handlers/applications/admin_moderation.py` (Phase 23, план 23-02): тело `appr_approve`'s
эффект-хвоста + `appr_reject_reason`'s эффект-хвост -> `apply_decision_effects`; `_welcome_flipped`
+ хвост `appr_all_yes` -> `mass_approve_effects`.

Зачем модуль отдельный от `services/applications/applications.py`: ядро отбора обязано остаться aiogram-free
(веб-процесс `miniapp/` не имеет права импортировать aiogram, `miniapp/deps.py`: «Модуль
aiogram-free»), а «отправить приветствие» и «отправить сообщение делегату» физически требуют
объекта бота — тот же разрез, что `services/registration/reg_finalize.py::finalize_data`/`post_finalize`.

Зовёт эти две функции и чат (боту, напрямую после решения — `_spawn(apply_decision_effects(...))`
в `handlers/applications/admin_moderation.py`), и (со следующего плана) джоба очереди событий веба, когда
истечёт окно отмены (D-06) — один и тот же журнал вызовов и текстов для обеих поверхностей.

Импорт `handlers.reg.reg_schema` — ЛОКАЛЬНЫЙ внутри функции (тот же приём, что
`services/registration/reg_finalize.py::post_finalize`): `handlers/applications/admin_moderation.py` импортирует ИЗ этого
модуля на своём верхнем уровне, обратный модульный импорт дал бы цикл при загрузке пакета
`handlers`.
"""
from __future__ import annotations

import asyncio
import logging

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from domain.regform.labels import STATUS_LABELS
from services.applications.applications import reject_message_text
from services.applications.decision_delivery import (
    ERROR_BLOCKED, ERROR_CHAT_NOT_FOUND, ERROR_DEACTIVATED, UNCERTAIN_OUTCOME,
)
from services.sheets.sheets import bulk_update_status_in_sheet, update_status_in_sheet
from services.infra.telegram_send import send_with_retry

logger = logging.getLogger(__name__)


# ── Координатор 25.09: учёт доставки решения ────────────────────────────────────────────────
#
# Человеческая причина сбоя — ТОЛЬКО для отчёта «Сверить с БД»/«📨 Переотправить решения»
# (services/sheets/sheet_reconcile.py, services/applications/decision_delivery.py), НЕ для решения «слать ли
# повторно» — та развилка (D-01, services/scheduler.py::_PERMANENT_SEND_ERRORS) намеренно
# классифицирует по ТИПУ исключения, не тексту («формулировка Telegram меняется без анонса»).
# Здесь текст читаем осознанно: при неузнанной формулировке функция просто падает в
# «ошибка отправки: <кратко>» — ничего не ломается, отчёт честно показывает исходную причину.
def _classify_decision_delivery_error(exc: Exception) -> str:
    msg = str(exc).lower()
    if isinstance(exc, TelegramForbiddenError):
        if "deactivated" in msg:
            return ERROR_DEACTIVATED
        return ERROR_BLOCKED
    if isinstance(exc, TelegramBadRequest) and "chat not found" in msg:
        return ERROR_CHAT_NOT_FOUND
    text = str(exc).strip()
    if len(text) > 160:
        text = text[:160] + "…"
    return f"ошибка отправки: {text}" if text else f"ошибка отправки: {type(exc).__name__}"


async def _record_delivery_fail_soft(telegram_id: int, decision: str, status: str,
                                      error: Exception | None = None) -> None:
    """Пишет `users.decision_delivery_*` (`database.db.record_decision_delivery`) — fail-soft:
    сбой УЧЁТА не должен ломать само решение (координатор 25.09, п.2), поэтому любое исключение
    здесь только логируется, никогда не поднимается наружу."""
    try:
        from database.db import record_decision_delivery
        error_text = _classify_decision_delivery_error(error) if error is not None else None
        await record_decision_delivery(telegram_id, decision, status, error_text)
    except Exception as e:
        logger.error(f"decision_delivery: не удалось записать учёт доставки для {telegram_id}: {e}")


_CLOSED_DELIVERY = ("delivered", "queued", "uncertain")


async def _approval_already_handed(telegram_id: int) -> bool:
    """Письмо одобрения этому человеку уже ушло, ждёт тихих часов или оборвалось
    без подтверждения Telegram.

    «Принять всех» — одна строка очереди на всю пачку. Рестарт посередине
    разбирает её заново. Повторно слать тем, у кого доставка уже «доставлено»,
    «в очереди» или «исход неизвестен», нельзя. «Не доставлено» и пустой учёт
    сюда не входят — их ещё шлём.
    """
    try:
        from database.db import get_user
        user = await get_user(telegram_id) or {}
    except Exception as e:
        logger.error(f"decision_delivery: не прочитали учёт для {telegram_id}: {e}")
        return False
    return (
        user.get("decision_delivery_decision") == "approved"
        and user.get("decision_delivery_status") in _CLOSED_DELIVERY
    )


async def _record_uncertain(telegram_id: int, decision: str) -> None:
    try:
        from database.db import record_decision_delivery
        await record_decision_delivery(telegram_id, decision, "uncertain", UNCERTAIN_OUTCOME)
    except Exception as e:
        logger.error(f"decision_delivery: не записали неопределённый исход для {telegram_id}: {e}")


async def _automatic_send_closed(telegram_id: int, decision: str) -> bool:
    """Повтор той же очереди не шлёт, если исход этой передачи уже закрыт или неизвестен."""
    from database.db import get_user
    user = await get_user(telegram_id) or {}
    return (
        user.get("decision_delivery_decision") == decision
        and user.get("decision_delivery_status") in _CLOSED_DELIVERY
    )


async def _mirror_ledger_phase(outbox_id: int, telegram_id: int, decision: str) -> None:
    """Чужой claim: подтянуть на карточку то, что журнал уже знает. Отправку не начинать."""
    from database import db as _db
    phase = await _db.send_ledger_phase(outbox_id, telegram_id)
    if phase == "acked":
        await _record_delivery_fail_soft(telegram_id, decision, "delivered")
    elif phase == "queued":
        await _record_delivery_fail_soft(telegram_id, decision, "queued")
    elif phase == "failed":
        return
    else:
        await _record_uncertain(telegram_id, decision)


async def _catch_up_acked_card(outbox_id: int | None, telegram_id: int, decision: str) -> None:
    """Журнал уже подтвердил ответ Telegram, а карточка осталась «неизвестна» — дописать
    «доставлено» и не слать. Историческая строка без журнала не трогается."""
    if outbox_id is None:
        return
    from database import db as _db
    if await _db.send_ledger_phase(int(outbox_id), int(telegram_id)) == "acked":
        await _record_delivery_fail_soft(telegram_id, decision, "delivered")


async def _prepare_outbox_send(outbox_id: int, telegram_id: int, decision: str) -> bool:
    """True — этот вызов занял адресата и может звать Telegram. Учёт «неизвестен» уже лежит."""
    if await _automatic_send_closed(telegram_id, decision):
        await _catch_up_acked_card(outbox_id, telegram_id, decision)
        return False
    from database import db as _db
    won = await _db.claim_send_ledger(int(outbox_id), int(telegram_id), UNCERTAIN_OUTCOME)
    if not won:
        await _mirror_ledger_phase(int(outbox_id), int(telegram_id), decision)
        return False
    await _record_uncertain(int(telegram_id), decision)
    return True


def _call_was_refused(exc: Exception) -> bool:
    """Отказ, который Telegram уже назвал. Таймаут, обрыв сети и 5xx сюда не входят:
    запрос могли принять, а ответ потерять."""
    return isinstance(exc, (TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter))


async def _settle_outbox_send(outbox_id: int, telegram_id: int, decision: str,
                              send_err: Exception | None, *, during_call: bool) -> None:
    """Закрыть журнал ПОСЛЕ ответа Telegram, затем ту же фразу в учёт на карточке.

    Неподтверждённый исход внешнего вызова журнал не переводит в `failed`: фаза
    остаётся `uncertain` с момента занятия, и тот же ряд сам письмо не повторяет."""
    from database import db as _db
    if send_err is None:
        await _db.ack_send_ledger(int(outbox_id), int(telegram_id))
        await _record_delivery_fail_soft(telegram_id, decision, "delivered")
        return
    if during_call and not _call_was_refused(send_err):
        await _record_uncertain(telegram_id, decision)
        return
    await _db.fail_send_ledger(
        int(outbox_id), int(telegram_id), _classify_decision_delivery_error(send_err),
    )
    await _record_delivery_fail_soft(telegram_id, decision, "failed", send_err)


async def _finish_notify(outbox_id: int | None, telegram_id: int, decision: str,
                         send_err: Exception | None, *, tracked: bool,
                         during_call: bool = True) -> None:
    if tracked:
        await _settle_outbox_send(
            int(outbox_id), int(telegram_id), decision, send_err, during_call=during_call,
        )
        return
    if send_err is None:
        await _record_delivery_fail_soft(telegram_id, decision, "delivered")
        return
    if during_call and not _call_was_refused(send_err):
        await _record_uncertain(telegram_id, decision)
        return
    await _record_delivery_fail_soft(telegram_id, decision, "failed", send_err)


def _quiet_decision_payload(status: str, reason, outbox_id: int | None) -> dict:
    payload = {"status": status, "reason": reason}
    if outbox_id is not None:
        payload["outbox_id"] = int(outbox_id)
    return payload


async def open_morning_send(user_id: int, decision: str, payload: dict) -> tuple[str, int | None]:
    """До внешнего вызова утром: устойчивая пара (outbox, человек) и фаза `uncertain`.

    `send` — этот разбор занял `queued` и уже записал карточку. `plain` — старая
    отложенная строка без журнала, её шлём как раньше. Остальное — не слать."""
    raw = payload.get("outbox_id") if isinstance(payload, dict) else None
    try:
        outbox_id = int(raw) if raw is not None else None
    except (TypeError, ValueError):
        outbox_id = None
    if outbox_id is None:
        from database.db import quiet_handoff_outbox
        outbox_id = await quiet_handoff_outbox(int(user_id))
    if outbox_id is None:
        return "plain", None
    from database import db as _db
    mode = await _db.claim_queued_send(outbox_id, int(user_id), UNCERTAIN_OUTCOME)
    if mode == "send":
        await _record_uncertain(int(user_id), decision)
        return "send", outbox_id
    if mode == "absent":
        return "plain", None
    if mode == "acked":
        await _record_delivery_fail_soft(int(user_id), decision, "delivered")
    elif mode == "uncertain":
        from database.db import get_user
        fresh = await get_user(int(user_id)) or {}
        if fresh.get("decision_delivery_status") == "delivered":
            await _db.ack_send_ledger(outbox_id, int(user_id))
        else:
            await _record_uncertain(int(user_id), decision)
    return mode, outbox_id


async def settle_morning_send(outbox_id: int, user_id: int) -> None:
    """После утреннего вызова без outbox_id: карточка уже знает исход, журнал догоняет её."""
    from database import db as _db
    from database.db import get_user
    fresh = await get_user(int(user_id)) or {}
    status = fresh.get("decision_delivery_status")
    if status == "delivered":
        await _db.ack_send_ledger(int(outbox_id), int(user_id))
    elif status == "failed":
        await _db.fail_send_ledger(
            int(outbox_id), int(user_id), fresh.get("decision_delivery_error") or "не доставлено",
        )
    elif status == "queued":
        await _db.requeue_uncertain_send(int(outbox_id), int(user_id))


async def apply_decision_effects(bot, telegram_id: int, status: str, reason: str | None = None, *,
                                 notify: bool = True, sheet: bool = True, resend: bool = False,
                                 outbox_id: int | None = None) -> None:
    """Хвост одного решения по заявке. `approved`: приветствие (`approve_user`, ровно один раз
    — D-10) затем лист. `rejected`: сообщение делегату (`reject_message_text`, `parse_mode=HTML`)
    затем лист; сбой отправки — только в лог, решение НЕ откатывается (паритет с ботом).

    Quick 260904-dq1: `notify=False`/`sheet=False` — обратно совместимые kwargs. Лист
    обновляется НЕЗАВИСИМО от тихих часов (рабочий инструмент менеджера, автосинк, морозить
    до утра нельзя); уведомление делегату — единственное, что откладывается. Если `notify`
    попал в окно тишины делегата, решение кладётся в очередь `services.comms.quiet_hours` с
    due_at = конец окна, а немедленной отправки НЕ происходит (`quiet_hours.flush_due`
    перечитывает `users.status` на разборе и доставляет — Task 3 260904-dq1-PLAN.md).

    Координатор 25.09 (учёт доставки решения, память auto-approve-incident-260906): каждая
    попытка отправить письмо о решении фиксируется в `users.decision_delivery_*`
    (`_record_delivery_fail_soft`) — «в очереди» при уходе в тихие часы (этот же вызов, когда
    его позовёт `services.comms.quiet_hours._flush_application_decision_row`, перезапишет статус на
    «доставлено»/«не доставлено»), «доставлено»/«не доставлено» при немедленной попытке.
    `notify=False` — эффект без попытки отправки (например, узкий пересчёт листа) — учёт НЕ
    трогается вовсе, писать «не доставлено» о письме, которое и не пытались слать, было бы
    ложью.

    Координатор 25.09 («📨 Переотправить решения»): `resend=True` — для `approved` шлёт
    `handlers.reg.reg_schema.resend_approve_text` (только текст решения) ВМЕСТО `approve_user` —
    шаг оплаты не открывается и FSM делегата не трогается, даже если `payment_enabled=on`
    (решение координатора: обычная переотправка через `approve_user` заново рисовала бы пикер
    тарифов уже одобренному делегату). Для `rejected` разницы нет — там шага оплаты никогда не
    было."""
    notify_now = notify
    if notify:
        from services.comms import quiet_hours
        from services.scheduler import _now_moscow_naive
        now = _now_moscow_naive()
        due = await quiet_hours.defer_until(now, telegram_id)
        if due is not None:
            await quiet_hours.enqueue(
                telegram_id, quiet_hours.KIND_APPLICATION_DECISION,
                _quiet_decision_payload(status, reason, outbox_id), due, now,
            )
            if outbox_id is not None:
                from database import db as _db
                await _db.queue_send_ledger(int(outbox_id), int(telegram_id))
            notify_now = False
            await _record_delivery_fail_soft(telegram_id, status, "queued")

    if status == "approved":
        if notify_now:
            tracked = outbox_id is None or await _prepare_outbox_send(
                int(outbox_id), int(telegram_id), "approved",
            )
            if tracked:
                if resend:
                    from handlers.reg.reg_schema import resend_approve_text  # локальный импорт против цикла
                    send_err = await resend_approve_text(bot, telegram_id)  # текст решения, без шага оплаты
                else:
                    from handlers.reg.reg_schema import approve_user  # локальный импорт против цикла
                    send_err = await approve_user(bot, telegram_id)  # welcome exactly once (D-10)
                await _finish_notify(
                    outbox_id, int(telegram_id), "approved", send_err,
                    tracked=outbox_id is not None,
                )
        if sheet:
            await update_status_in_sheet(telegram_id, STATUS_LABELS["approved"])
    elif status == "rejected":
        if notify_now:
            # Квик 260917-en (приёмка 17.09, п.4): «reject_text» — group "reg", уже в
            # делегатском корпусе — не хватало только точки перевода на отправке (тот же
            # класс дыры, что у approve_text в handlers/reg/reg_schema.py).
            # Текст собирается ДО claim: ошибка здесь известна и ещё не заняла передачу.
            from services.i18n.i18n import context as _i18n_context
            lang, tr_map = await _i18n_context(telegram_id)
            from database.db import get_user
            person = await get_user(telegram_id)
            text = await reject_message_text(
                reason, lang, tr_map, city_code=(person or {}).get("event_city"),
            )
            tracked = outbox_id is None or await _prepare_outbox_send(
                int(outbox_id), int(telegram_id), "rejected",
            )
            if tracked:
                send_err = await send_with_retry(
                    lambda: bot.send_message(telegram_id, text, parse_mode="HTML"),
                )
                if send_err is not None:
                    logger.error(f"Failed to notify rejected user {telegram_id}: {send_err}")
                await _finish_notify(
                    outbox_id, int(telegram_id), "rejected", send_err,
                    tracked=outbox_id is not None,
                )
        if sheet:
            await update_status_in_sheet(telegram_id, STATUS_LABELS["rejected"])
    elif status == "waitlist":
        if notify_now:
            from services.i18n.i18n import context as _i18n_context
            from services.i18n.i18n import tr_setting
            lang, tr_map = await _i18n_context(telegram_id)
            text = await tr_setting("waitlist_delegate_text", lang, tr_map)
            if text:
                tracked = outbox_id is None or await _prepare_outbox_send(
                    int(outbox_id), int(telegram_id), "waitlist",
                )
                if tracked:
                    send_err = await send_with_retry(
                        lambda: bot.send_message(telegram_id, text, parse_mode="HTML"),
                    )
                    if send_err is not None:
                        logger.error(f"Failed to notify waitlisted user {telegram_id}: {send_err}")
                    await _finish_notify(
                        outbox_id, int(telegram_id), "waitlist", send_err,
                        tracked=outbox_id is not None,
                    )
        if sheet:
            await update_status_in_sheet(telegram_id, STATUS_LABELS["waitlist"])


async def auto_approve_effects(bot, telegram_id: int) -> None:
    """Приветствие заявке, одобренной без модерации (автоодобрение анкеты, форма «Регистрация»
    с тумблером «сразу одобрять»): «заявка принята», при включённой оплате — шаг оплаты; учёт
    доставки — как у остальных решений."""
    from handlers.reg.reg_schema import approve_user  # локальный импорт против цикла
    send_err = await approve_user(bot, telegram_id, auto_approved=True)
    await _record_delivery_fail_soft(
        telegram_id, "approved", "failed" if send_err else "delivered", send_err,
    )


async def mass_approve_effects(bot, ids: list, *, outbox_id: int | None = None) -> None:
    """Перенесённый `_welcome_flipped` (обработка `TelegramRetryAfter`, пауза 0.05 между
    отправками) + один `bulk_update_status_in_sheet`. Пустой список — выход без единого вызова.

    Quick 260904-dq1: та же проверка окна на КАЖДОГО делегата — попал в тихие часы, строка в
    очередь, приветствие не шлётся. `bulk_update_status_in_sheet` — для ВСЕХ id одним вызовом,
    как раньше (лист не ждёт тихих часов).

    Координатор 25.09 (учёт доставки решения): каждый `tid` получает свою запись
    `users.decision_delivery_*` — «в очереди»/«доставлено»/«не доставлено», тем же приёмом, что
    `apply_decision_effects`. `approve_user` (после правки того же коммита) сама ретраит один
    раз на 429 и возвращает исключение вместо того, чтобы поднимать его — внешний
    `except TelegramRetryAfter` ниже оставлен как защита на случай сбоя ДО входа в неё (например,
    чтения `defer_until`), а не как основной путь ретрая."""
    if not ids:
        return
    from services.comms import quiet_hours
    from services.scheduler import _now_moscow_naive

    for tid in ids:
        tracked = False
        settling = False
        try:
            if await _approval_already_handed(tid):
                if outbox_id is not None:
                    await _catch_up_acked_card(int(outbox_id), int(tid), "approved")
                continue
            now = _now_moscow_naive()
            due = await quiet_hours.defer_until(now, tid)
            if due is not None:
                await quiet_hours.enqueue(
                    tid, quiet_hours.KIND_APPLICATION_DECISION,
                    _quiet_decision_payload("approved", None, outbox_id), due, now,
                )
                if outbox_id is not None:
                    from database import db as _db
                    await _db.queue_send_ledger(int(outbox_id), int(tid))
                await _record_delivery_fail_soft(tid, "approved", "queued")
                await asyncio.sleep(0.05)
                continue
            if outbox_id is not None:
                tracked = await _prepare_outbox_send(int(outbox_id), int(tid), "approved")
                if not tracked:
                    await asyncio.sleep(0.05)
                    continue
            from handlers.reg.reg_schema import approve_user  # локальный импорт против цикла
            send_err = await approve_user(bot, tid)
            settling = True
            await _finish_notify(
                outbox_id, int(tid), "approved", send_err, tracked=tracked,
            )
        except TelegramRetryAfter as e:
            if settling:
                logger.error(f"Mass-approve settle failed for {tid}: {e}")
                await _finish_notify(
                    outbox_id, int(tid), "approved", e, tracked=tracked, during_call=True,
                )
                await asyncio.sleep(0.05)
                continue
            await asyncio.sleep(e.retry_after + 1)
            try:
                if outbox_id is not None and not tracked:
                    tracked = await _prepare_outbox_send(int(outbox_id), int(tid), "approved")
                    if not tracked:
                        await asyncio.sleep(0.05)
                        continue
                from handlers.reg.reg_schema import approve_user  # локальный импорт против цикла
                send_err = await approve_user(bot, tid)
                await _finish_notify(
                    outbox_id, int(tid), "approved", send_err, tracked=tracked,
                )
            except Exception as e2:
                logger.error(f"Mass-approve welcome retry failed for {tid}: {e2}")
                await _finish_notify(
                    outbox_id, int(tid), "approved", e2, tracked=tracked, during_call=True,
                )
        except Exception as e:
            if settling:
                logger.error(f"Mass-approve settle failed for {tid}: {e}")
                if tracked:
                    await _record_uncertain(int(tid), "approved")
                await asyncio.sleep(0.05)
                continue
            logger.error(f"Mass-approve welcome failed for {tid}: {e}")
            await _finish_notify(
                outbox_id, int(tid), "approved", e, tracked=tracked, during_call=tracked,
            )
        await asyncio.sleep(0.05)
    await bulk_update_status_in_sheet({str(t): STATUS_LABELS["approved"] for t in ids})
