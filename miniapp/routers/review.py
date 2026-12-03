"""Phase 19 (D-04 волна 2, D-07, D-09): очередь проверки сдач из Mini App.

Единственное место фазы, где веб-процесс НАЧИСЛЯЕТ монеты. Порядок решения — строго как у
`handlers/game/admin_gamification.py::grev_approve` (импортировать нельзя — aiogram):

    проверка скоупа -> award_for (штраф за просрочку) -> claim_submission(...) -> ТОЛЬКО при won:
        add_coins(source="task", task_id=...) -> outbox submission_reviewed -> сообщение делегату

`claim_submission` — атомарный `UPDATE … WHERE status = 'pending'`, True ровно у одного
вызова (T-19-27). `add_coins` дописывает строку в журнал и сам по себе НЕ идемпотентен,
поэтому двойной тап / второй менеджер получают `{ok: false, reason: "already"}` без
монет и без сообщения. Отклонение `add_coins` не вызывает никогда.

Фикс фазы 32 (CR-01/CR-02): `add_coins` обязан нести `task_id` — рейтинг волны
(`database.db.sum_task_coins_for_wave`) джойнит `coins.task_id -> game_tasks.wave_id`, без
этой ссылки одобренная здесь сдача не попадала в зачёт волны вовсе. Штраф за просрочку
считает `services.game.game_award.award_for` — та же формула и тот же предикат просрочки, что у
бота (`handlers/game/admin_gamification.py::_award_for`), иначе одна и та же просроченная сдача
получала разные баллы в зависимости от того, где менеджер нажал «Одобрить».

Очередь — по одной карточке (D-07): `GET /review/next?offset=N`; «⏭ Пропустить» — чисто
клиентский `offset+1`, на сервере ничего не меняется (как `grev_skip` пишет только в FSM).

Городской скоуп (T-19-28) — зеркало `handlers/settings/admin_core.py::_submission_out_of_scope`:
сравнивается город ДЕЛЕГАТА (не задания) с привязкой менеджера `Principal.city`; модуль
городов выключен или привязки нет -> без фильтра.

Сбой отправки сообщения делегату начисление НЕ откатывает — только лог (паритет с ботом).
Sheets пересобирает бот по событию outbox (план 19-08, T-19-34).
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from domain.cities import cities_module_on, city_label, city_scope, get_setting_typed_for_city, normalize_city
from database.db import (
    add_coins,
    claim_submission,
    count_rejected_submissions,
    get_pending_submissions,
    get_pending_submissions_count,
    get_submission,
    get_submission_parts_or_legacy,
    get_task,
    get_user,
    task_title,
)
from domain.game.labels import category_label, penalized_coins, proof_types_label
from services.game.coins_notify import send_game_text
from services.game.game_award import award_for
from services.game.reject_step import submission_reject_step
from domain.settings.schema import get_setting_typed

from miniapp import telegram_api
from miniapp.deps import Principal, require_cap, require_section
from miniapp.outbox import enqueue
from miniapp.telegram_api import TelegramApiError
from miniapp.timeutil import now_msk_naive

logger = logging.getLogger(__name__)
router = APIRouter()

# T-19-30: сумма из тела запроса — целое в разумных границах; дефолт — из задания.
COINS_MIN = 1
COINS_MAX = 100_000
REASON_MAX = 500

# Те же слова, что алерт бота (_SUBMISSION_OUT_OF_SCOPE_ALERT) — менеджер видел их в боте.
OUT_OF_SCOPE_TEXT = "Эта сдача из другого города — переключите город."
REASON_REQUIRED_TEXT = "Напишите причину отклонения — делегат увидит её в сообщении."
BAD_COINS_TEXT = f"Сумма — целое число от {COINS_MIN} до {COINS_MAX}, например 15."


# ── скоуп ────────────────────────────────────────────────────────────────────────────────

async def manager_scope(p: Principal):
    """`city_scope` для SQL-очереди: модуль выключен или привязки нет -> None (всё)."""
    if not await cities_module_on() or p.city is None:
        return None
    return city_scope(normalize_city(p.city))


async def submission_out_of_scope(p: Principal, user_id: int) -> bool:
    """Зеркало `_submission_out_of_scope`: город ДЕЛЕГАТА vs привязка менеджера."""
    if not await cities_module_on() or p.city is None:
        return False
    user = await get_user(user_id)
    return normalize_city((user or {}).get("event_city")) != normalize_city(p.city)


async def _load_for_decision(p: Principal, sid: int) -> tuple[dict, dict]:
    submission = await get_submission(sid)
    task = await get_task(submission["task_id"]) if submission is not None else None
    if submission is None or task is None:
        raise HTTPException(404, {"reason": "not_found"})
    if await submission_out_of_scope(p, submission["user_id"]):
        raise HTTPException(403, {"reason": "out_of_scope", "text": OUT_OF_SCOPE_TEXT})
    return submission, task


# ── GET /app/api/review/next ─────────────────────────────────────────────────────────────

def _parse_offset(raw) -> int:
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


@router.get("/app/api/review/next")
async def review_next(
    offset: str | None = None,
    p: Principal = Depends(require_cap("moderate_game")),
    _: Principal = Depends(require_section("review")),
) -> dict:
    scope = await manager_scope(p)
    off = _parse_offset(offset)
    total = await get_pending_submissions_count(city_scope=scope)
    rows = await get_pending_submissions(limit=1, offset=off, city_scope=scope)
    if not rows:
        # Пустая очередь — remaining 0; все карточки пропущены — remaining = total,
        # фронт предлагает «начать сначала». Текст в обоих случаях — из реестра (D-18).
        empty_key = "miniapp_empty_review_skipped" if total else "miniapp_empty_review"
        empty_text = str(await get_setting_typed(empty_key) or "").replace("{count}", str(total))
        return {"empty": True, "remaining": total, "offset": off, "empty_text": empty_text}
    row = rows[0]
    parts = await get_submission_parts_or_legacy(row)

    attempt = None
    submitter_city = row.get("user_event_city")
    limit = await get_setting_typed_for_city("game_resubmit_limit", submitter_city)
    if limit:
        rejected = await count_rejected_submissions(row["task_id"], row["user_id"])
        attempt = {"k": rejected + 1, "n": limit}

    delegate_city = None
    if await cities_module_on():
        delegate_city = await city_label(normalize_city(row.get("user_event_city")))

    submitted_at, deadline_at = row.get("submitted_at"), row.get("task_deadline_at")
    after_deadline = bool(submitted_at and deadline_at and str(submitted_at) > str(deadline_at))

    # CR-02: менеджер должен видеть урезанную сумму ДО нажатия «Одобрить», не только после —
    # тот же штраф, что реально применит award_for в /approve (penalty_percent пуст/нулевой ->
    # penalized_coins = None, кнопка на экране показывает полную сумму, как раньше).
    penalty_percent = None
    penalized = None
    if after_deadline:
        percent = await get_setting_typed_for_city("game_late_penalty_percent", submitter_city)
        if percent:
            penalty_percent = percent
            penalized = penalized_coins(row.get("task_coins") or 0, percent)

    return {
        "submission": {
            "id": row["id"],
            "task_id": row["task_id"],
            "user_id": row["user_id"],
            "submitted_at": submitted_at,
        },
        "task": {
            "id": row["task_id"],
            "title": task_title({"title": row.get("task_title"), "text": row.get("task_text")}),
            "text": row.get("task_text"),
            "category": row.get("task_category"),
            "category_label": await category_label(row.get("task_category"), submitter_city),
            "coins": row.get("task_coins"),
            "penalized_coins": penalized,
            "penalty_percent": penalty_percent,
            "proof_label": await proof_types_label(row.get("task_proof_type"), submitter_city),
            "deadline_at": deadline_at,
        },
        "delegate": {
            "name": row.get("user_full_name"),
            "username": row.get("user_username"),
            "city": delegate_city,
        },
        "parts": [
            {"kind": part.get("kind"), "content": part.get("content"), "caption": part.get("caption")}
            for part in parts
        ],
        "attempt": attempt,
        "after_deadline": after_deadline,
        "archived_task": bool(row.get("task_archived_at")),
        "remaining": total,
        "offset": off,
        "position": off + 1,
    }


# ── POST /app/api/review/{sid}/approve ───────────────────────────────────────────────────

class ApproveIn(BaseModel):
    coins: int | None = None


class RejectIn(BaseModel):
    reason: str = ""


async def _notify_delegate(cfg, user_id: int, text: str, reply_markup: dict | None = None) -> None:
    """Как бот: ошибка уведомления — в лог, решение уже принято и не откатывается.

    Тихие часы и выключатель игры — в `send_game_text`: веб кладёт строку в ту же очередь,
    отправит её бот. Клавиатура едет вместе с текстом, в том числе утром.
    `parse_mode=None`: веб и раньше слал текст без разметки."""
    async def _sender():
        try:
            await telegram_api.send_message(cfg, user_id, text, reply_markup=reply_markup)
        except TelegramApiError as exc:
            logger.error("review: не удалось уведомить делегата %s (%s)", user_id, exc.reason)

    await send_game_text(
        user_id, text, _sender, parse_mode=None, now=now_msk_naive(), reply_markup=reply_markup,
    )


@router.post("/app/api/review/{sid}/approve")
async def review_approve(
    sid: int, request: Request, body: ApproveIn | None = None,
    p: Principal = Depends(require_cap("moderate_game")),
    _: Principal = Depends(require_section("review")),
) -> dict:
    submission, task = await _load_for_decision(p, sid)
    base_coins = body.coins if body is not None and body.coins is not None else task["coins"]
    if body is not None and body.coins is not None and not (COINS_MIN <= base_coins <= COINS_MAX):
        raise HTTPException(400, {"reason": "bad_coins", "text": BAD_COINS_TEXT})

    # CR-02: тот же штраф за просрочку, что у бота (`grev_approve`/`grev_approve_amount_step`)
    # — применяется и к дефолтной сумме, и к сумме, введённой менеджером вручную, ровно как в
    # боте (парность, не новое поведение).
    coins, late = await award_for(submission, task, base_coins)

    # T-19-27: та же переменная `coins` уходит и в claim_submission, и в add_coins.
    won = await claim_submission(sid, p.telegram_id, "approved", coins_awarded=coins)
    if not won:
        return {"ok": False, "reason": "already"}

    await add_coins(
        submission["user_id"], coins,
        reason=f"Задание: {task_title(task)[:60]}",
        changed_by=p.telegram_id,
        source="task",
        task_id=task["id"],  # CR-01: ссылка для рейтинга волны (sum_task_coins_for_wave)
    )
    await enqueue("submission_reviewed", {
        "submission_id": sid,
        "user_id": submission["user_id"],
        "status": "approved",
        "coins": coins,
    })
    text = f"✅ Задание «{task_title(task)}» одобрено! +{coins}🪙"
    if late and coins != base_coins:
        # Тот же хвост, что у бота (D-25/D-35) — делегат должен понимать, почему баллов меньше.
        text += " — сдано после дедлайна, начислено меньше обычного"
    await _notify_delegate(request.app.state.cfg, submission["user_id"], text)
    return {"ok": True, "status": "approved", "coins": coins}


# ── POST /app/api/review/{sid}/reject ────────────────────────────────────────────────────

@router.post("/app/api/review/{sid}/reject")
async def review_reject(
    sid: int, request: Request, body: RejectIn | None = None,
    p: Principal = Depends(require_cap("moderate_game")),
    _: Principal = Depends(require_section("review")),
) -> dict:
    reason = (body.reason if body is not None else "").strip()[:REASON_MAX]
    if not reason:
        raise HTTPException(400, {"reason": "reason_required", "text": REASON_REQUIRED_TEXT})
    submission, task = await _load_for_decision(p, sid)

    # Никакого add_coins в этой ветке — ни при каком исходе.
    won = await claim_submission(sid, p.telegram_id, "rejected", reject_reason=reason)
    if not won:
        return {"ok": False, "reason": "already"}

    await enqueue("submission_reviewed", {
        "submission_id": sid,
        "user_id": submission["user_id"],
        "status": "rejected",
        "coins": 0,
    })
    step, button = await submission_reject_step(task, submission["user_id"])
    text = (
        f"❌ Задание «{task_title(task)}» отклонено.\n\n"
        f"Причина: {reason}\n\n{step}"
    )
    markup = None
    if button is not None:
        markup = {"inline_keyboard": [[
            {"text": button["text"], "callback_data": button["callback_data"]},
        ]]}
    await _notify_delegate(request.app.state.cfg, submission["user_id"], text, markup)
    return {"ok": True, "status": "rejected"}
