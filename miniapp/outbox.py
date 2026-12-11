"""Phase 19 (D-01): постановка побочных эффектов Mini App в `miniapp_outbox`.

Веб-процесс пишет в БД только то, что делегат/менеджер сделал; всё, что требует бота
(уведомление менеджерам о сдаче, уведомление делегату о проверке, дайджест, Sheets-ребилд),
ставится сюда и подбирается джобой бота at-least-once (план 19-08).

Контракт видов событий (payload — JSON-словарь; сторожевой тест сверяет этот список):

    submission_created   {submission_id, user_id, task_id, task_text, task_title, submitter_name}
    submission_reviewed  {submission_id, user_id, status, coins}
    task_changed         {task_id}
    coins_manual         {user_id, delta}
    reg_finalized        {telegram_id}
    reg_edited           {telegram_id}
    reg_resume_upload    {telegram_id, file_id, filename}
    reg_fsm_reset        {telegram_id, reason}
    application_decided        {telegram_id, status, reason}
    application_mass_approved  {ids}
    checkin_first_entry        {user_id, city, day, source, by_staff_id, scanned_at, approx, session_id?}
    onsite_approved            {telegram_id}
    amb_tier_reached           {telegram_id, tier, left}
    bot_profile_changed        {}
    settings_changed           {keys, by, prev_bot_name, approval_turned_auto?}
    reject_rules_recheck       {keys}
    reserve_invite             {admin_id, mode, selected}
    survey_nudge               {admin_id, poll_id}
    personal_letter            {admin_id, telegram_id, text}
    participation_withdraw     {telegram_id, question_id}

`reg_fsm_reset` (quick 260904-3vm, эстафета) — `reason` ∈ {takeover, submitted}: разбирающий
код (`services/infra/miniapp_outbox.py`) сбрасывает FSM бота в `dp.storage` — MemoryStorage бота
никто извне не сбрасывает, это единственный путь веб-процесса туда. При `reason="takeover"`
делегату дополнительно уходит уведомление «анкета открыта в приложении»; при
`reason="submitted"` — молча (приложение уже показало экран «Заявка принята»).

Монеты через outbox НЕ ходят никогда: их начисляет сам `miniapp` в связке
`claim_submission -> add_coins` (план 19-05); `coins_manual` — только уведомление делегату.

Phase 23 (23-04, APP-TINDER-02, D-06/D-07): `application_decided`/`application_mass_approved`
— хвост решения по заявке отбора (`services/applications/applications.py`, план 23-02). Веб-процесс НЕ
шлёт приветствие/отказ делегату сам: `approve_user` (welcome + меню + реквизиты) — aiogram-
путь бота, должен остаться единственным местом, где оно отправляется РОВНО один раз (D-10).
`application_decided` ставится не сразу — `flush_application_decisions` ниже переносит его
из журнала `application_decisions` в эту очередь, только когда истекло окно отмены (D-06,
менеджер уже не может нажать «Отменить»). `application_mass_approved` — исключение: у
массового одобрения нет отмены (D-07), эффект ставится сразу вызывающим кодом
(`miniapp/routers/applications.py`), не через flush.

Phase 21 (21-08, FORM-SYNC-02/04/07, D-05/D-06): `reg_finalized`/`reg_edited` — Mini App
поставила `finalize_data` (данные уже записаны узким UPDATE/add_user); бот разбирает их
`services.registration.reg_finalize.post_finalize` — тем же путём, что и прямой вызов из чата (Sheets/
уведомления менеджерам). Payload сознательно несёт только `telegram_id` — ответы анкеты (ПД)
в очередь не попадают (T-21-08), бот перечитывает текущее состояние из `users` сам.
`reg_resume_upload` — резюме, загруженное в Mini App (D-05): бот кладёт файл в Nextcloud и
шлёт копию в чат, `miniapp` сама с Telegram Bot API/Nextcloud не говорит (D-01).

`checkin_first_entry` (24.09) — первая отметка входа делегата со сканера/поиска Mini App
(`miniapp/routers/checkin.py`); бот зовёт `services.forum.checkin.fire_first_entry(bot, **payload)`
— слушателей `register_first_entry_listener`, которые есть только в процессе бота.

`onsite_approved` (27.09, D-41) — волонтёр одобрил человека у стойки в сканере Mini App; бот
зовёт `services.forum.onsite_reg.after_onsite_approved` (строка листа, сообщение и QR человеку).

`amb_tier_reached` (29.09, ступени амбассадоров СкиллАп) — ставит `services.amb.amb_tiers.
check_tiers` и в бот-процессе, и в веб-процессе (одобрение в Mini App после окна отмены)
голым `database.db.enqueue_miniapp_outbox` — services в miniapp не ходят; доставляет только
бот (`services.amb.amb_tiers_notify`). Payload — только id, номер ступени и сколько осталось до
разбора резюме, без данных приглашённых.

`reject_rules_recheck` — ставит веб после `settings/batch`, если в пакете есть ключ вопроса
анкеты или списка вариантов. Payload — только ключи настроек, без персональных данных и без
значений ответов. Бот пересчитывает паузы правил автоотказа и шлёт то же сообщение о паузе,
что при выключении вопроса в чате. Повторная доставка того же события второго сообщения не шлёт.

Fail-soft: таблицу создаёт `database.db.init_db` (схемой владеет ТОЛЬКО бот, здесь
миграций нет и быть не может). Если бот ещё старой версии и таблицы нет — `enqueue`
логирует предупреждение и возвращает None: сама сдача уже сохранена, уведомление догонит
после обновления бота.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

import aiosqlite

from database.db import enqueue_miniapp_outbox
from miniapp.timeutil import now_msk_naive

logger = logging.getLogger(__name__)

OUTBOX_KINDS = frozenset({
    "submission_created",
    "submission_reviewed",
    "task_changed",
    "coins_manual",
    "reg_finalized",
    "reg_edited",
    "reg_resume_upload",
    "reg_fsm_reset",
    "application_decided",
    "application_mass_approved",
    "checkin_first_entry",
    "onsite_approved",
    "amb_tier_reached",
    "bot_profile_changed",
    "settings_changed",
    "reject_rules_recheck",
    "reserve_invite",
    "survey_nudge",
    "personal_letter",
    "participation_withdraw",
})


async def enqueue(kind: str, payload: dict) -> int | None:
    """`id` новой строки или None (таблицы нет / БД недоступна — залогировано)."""
    if kind not in OUTBOX_KINDS:
        raise ValueError(f"unknown miniapp outbox kind: {kind!r}")
    created_at = now_msk_naive().strftime("%Y-%m-%d %H:%M:%S")
    try:
        return await enqueue_miniapp_outbox(kind, dict(payload), created_at)
    except aiosqlite.Error as exc:
        logger.error("miniapp outbox: событие %s не поставлено (%s) — бот на него не отреагирует", kind, exc)
        return None


async def flush_application_decisions(now: datetime) -> int:
    """D-06: подметает просроченные решения по заявкам (`services.applications.applications.
    flush_due_decisions`, план 23-02) и ставит их эффект в очередь как `application_decided`.

    `flush_due_decisions` зовёт свой колбэк СИНХРОННО и без await (его тестовый двойник в
    `tests/test_applications_service.py` — обычная функция, не корутина) — переданная сюда
    `enqueue` асинхронна, поэтому колбэк только СОБИРАЕТ созданные ею корутины, а не
    исполняет их сам; `asyncio.gather` ниже реально их исполняет, ПОСЛЕ того как обход
    завершился. Ни одна корутина не остаётся неисполненной висящим объектом.

    `kind`, который получает колбэк, — это `application_decisions.decision` ('approved' |
    'rejected'), А НЕ вид outbox: этот адаптер и есть перевод одного в другое —
    `services/applications/applications.py` намеренно ничего не знает про имя `application_decided`
    (докстринг `flush_due_decisions`: модуль остаётся свободен от `miniapp.outbox`).

    Бот (`services/scheduler.py::miniapp_outbox_drain_job`) НЕ импортирует этот модуль —
    зависимость `miniapp -> services/database` однонаправленная — и держит маленький
    дубль этого же адаптера на голых `database.db.enqueue_miniapp_outbox` (see его докстринг)."""
    from services.applications.applications import flush_due_decisions  # локально: applications.py не
    # знает про miniapp вовсе, здесь достаточно узнать про него ОДНОЙ функции при вызове.

    pending: list = []

    def _collect(decision: str, row: dict) -> None:
        pending.append(enqueue("application_decided", {
            "telegram_id": row["telegram_id"],
            "status": row.get("decision", decision),
            "reason": row.get("reason"),
        }))

    count = await flush_due_decisions(now, _collect)
    if pending:
        await asyncio.gather(*pending)
    return count


__all__ = ["OUTBOX_KINDS", "enqueue", "flush_application_decisions"]
