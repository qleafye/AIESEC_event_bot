"""Phase 13 (13-06, REFAC-01): moderation seam.

`admin.py` (contiguous slice, originally lines 2371-2977) moved byte-for-byte onto the SAME
shared `admin.router` (13-02..13-05 shared-router seam-import technique) — application
moderation (`appr_*`) and receipt moderation (`rcpt_*`), with their shared private helpers
(`_parse_appr`/`_parse_rcpt`, `_render_application_card`/`_render_receipt_card`,
`_appr_card_kb`/`_rcpt_card_kb`, `_show_current_card`/`_show_current_receipt_card`,
`_welcome_flipped`) moved together, internal order intact.

Phase 21 (21-07, FORM-SYNC-04, D-14/D-15): «✏️ Изменена»/«🔁 Повторная подача» card badges
and the «🕓 История» screen (`appr_history`, tail handler) read `users.edited_at`/
`edited_source` + `database.db.get_answer_history` — written by `update_user_answers`/
`record_answer_history`/`mark_user_edited` from plan 21-05, called by the edit-submit flow
plan 21-08 wires up next. This plan is read-only against that trail.

Phase 23 (23-02, APP-TINDER-01): the queue/card core (`_edit_badges_for`/`_format_edited_date`/
`_EDITED_SOURCE_LABELS`/track labels) and the bot-only tail (welcome + reject message + sheet
sync, formerly `_welcome_flipped`) moved to `services/applications/applications.py`/
`services/applications/application_effects.py` — aiogram-free ground floor the Mini App queue (`miniapp/`)
can call without pulling the bot in. Module-level aliases under the old private names keep this
file's handler bodies and order untouched (same technique as `domain/settings/ops.py`, Phase 22).
"""
import hashlib
import html as html_module
import logging

from aiogram import F, types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardRemove

from database.db import (
    get_user,
    get_setting,
    get_pending_users,
    get_pending_count,
    get_receipt_pending_users,
    get_receipt_pending_count,
    update_payment_status,
    get_answer_history,
    approval_notice_pending,
)
from services.applications.applications import (
    TRACK_LABELS,
    claim_approve,
    claim_approve_all_with_credits,
    claim_reject,
    record_decision,
    COLUMN_TO_LABEL as _COLUMN_TO_LABEL,
    EDITED_SOURCE_LABELS as _EDITED_SOURCE_LABELS,
    format_edited_date as _format_edited_date,
    edit_badges_for as _edit_badges_for,  # noqa: F401 — читает admin_modcard_render
    prev_reject_line as _prev_reject_line,  # noqa: F401 — читает admin_modcard_render
    rule_badge_lines as _rule_badge_lines,  # noqa: F401 — читает admin_modcard_render
    auto_reject_cleared_line as _auto_reject_cleared_line,  # noqa: F401 — читает admin_modcard_render
    score_badge_text as _score_badge_text,
    IT_3PLUS_BADGE_TEXT as _IT_3PLUS_BADGE_TEXT,
)
from services.applications.application_effects import apply_decision_effects
from services.applications.season_queue_notice import (
    approve_all_past_season_html,
    approve_all_past_season_lines,
)
from services.infra.background import spawn as _spawn
from services.registration.consent import consent_card_line  # noqa: F401 — читает admin_modcard_render
from handlers.states import Approval, ReceiptReview
from keyboards.builders import get_cancel_kb, get_main_menu_kb
import domain.regform.moderation_card as moderation_card
from domain.settings.schema import get_setting_typed
from domain.cities import city_label, admin_selected_city, city_scope, city_codes, normalize_city, ALL_CITIES, ALL_CITIES_LABEL, get_setting_typed_for_city
from handlers.applications.admin_modcard_render import build_card_text
from handlers.settings.admin_core import admin_keyboard_for, _admin_city_view, _card_out_of_scope, _OUT_OF_SCOPE_ALERT
from services.infra.ru_plural import ru_plural
from handlers.admin import router

logger = logging.getLogger(__name__)

# INVARIANT (13-01 cap-test, extended by 13-04 to scan every handlers/admin*.py file): every
# `@router.*` decorator below MUST fit on ONE line.


# Phase 23 (23-06, T-23-28): _COLUMN_TO_LABEL перенесён в services/applications/applications.py как
# COLUMN_TO_LABEL — та же формула через reg_engine.label_for (STEP_TO_COLUMN обратным ключом),
# но единственная точка правды: карточка веба (`services.applications.applications.card_payload`) теперь
# берёт подписи истории оттуда же, второй копии словаря больше нет.


# ── Phase 2: application review queue ("Заявки", tinder UI) ───────────────────

def _parse_appr(data: str) -> tuple[str, int | None]:
    """'appr_approve:123' -> ('appr_approve', 123); 'appr_all' -> ('appr_all', None)."""
    if ":" in data:
        prefix, tid = data.split(":", 1)
        try:
            return prefix, int(tid)
        except ValueError:
            return prefix, None
    return data, None


def _render_application_card(user: dict, position: int | None, total: int | None, city_label_text: str | None = None, consent_line: str | None = None, edited_line: str | None = None, resubmit_line: str | None = None, prev_reject_line: str | None = None, rule_lines: list[str] | None = None, cleared_line: str | None = None, fields: list[tuple[str, str]] | None = None, show_resume: bool = True, scoring_enabled: bool = False) -> str:
    """HTML card for one pending application; all free-text escaped. `city_label_text` (Phase
    07.2, CITY-02) appends «· 🏙 {label}» to the header when an admin city is selected; None
    keeps the header byte-identical to the pre-CITY-02 line (module off / no city chosen).
    `edited_line`/`resubmit_line` (Phase 21, 21-07, D-14/D-10) are pre-resolved by the caller
    (`_edit_badges_for`, registry template + human date/source already substituted) — this
    function only decides WHETHER to print them, same optional-line contract as `consent_line`.
    `prev_reject_line` (quick 260904-liz) — same contract: caller (`_prev_reject_line`,
    `escape_reason=True`) already resolved and HTML-escaped the string, printed right after
    `resubmit_line` and before `consent_line`. Default None keeps every other call byte-compatible.
    `rule_lines`/`cleared_line` (Phase 31, 31-09, D-20/D-23) — тот же контракт: вызывающий уже
    резолвил (`_rule_badge_lines`/`_auto_reject_cleared_line`) и `html.escape`-нул каждую строку.
    `rule_lines` печатается ПЕРЕД `edited_line` (причина попадания в очередь важнее пометки о
    правке); `cleared_line`, когда непуст, печатается ВМЕСТО `resubmit_line` — иначе менеджер
    увидел бы два противоречивых объяснения одного перехода `rejected -> pending`.
    Quick 260902-tzh: `fields` — `[(label, value)]` из `moderation_card.card_answers`, вопросы
    анкеты по выбору менеджера (реестр `modcard_fields`); `None` (все старые вызовы) печатает
    ни одной строки вопроса — карточка байт-совместима с версией до этой правки. Шесть
    захардкоженных полей (образование/город/лок.комитет/позиция/аламни/возраст) заменены этим
    циклом; резюме — отдельный блок ниже, гасится целиком только `show_resume=False`.
    Phase 28 (28-07, SU-08): `scoring_enabled` — пред-резолвлен вызывающим (`_show_current_card`,
    `get_setting_typed("reg_scoring_enabled")`), функция остаётся ЧИСТЫМ рендерером без похода
    в БД/реестр; при `False` (дефолт) строка балла не печатается вовсе — байт-в-байт прежняя
    карточка на событиях без включённого скоринга (D-06)."""
    def esc(v):
        return html_module.escape(str(v)) if v not in (None, "", "-") else None

    header = "📋 <b>Заявка</b>" if position is None or total is None else f"📋 <b>Заявка {position}/{total}</b>"
    if city_label_text is not None:
        header += f" · 🏙 {html_module.escape(str(city_label_text))}"
    lines = [header, ""]
    name = esc(user.get("full_name")) or "—"
    uname = esc(user.get("username"))
    lines.append(f"👤 {name}" + (f" ({uname})" if uname else ""))
    # Phase 5 (D-14): shared queue — one extra line for a non-full track, no second queue,
    # no track predicate anywhere in get_pending_users/get_pending_count. Unrecognised values
    # are HTML-escaped (T-05-03-03): the raw DB column value can never inject markup here.
    track = user.get("participant_type") or "full"
    if track != "full":
        # Phase 23 (23-02): подписи треков — services.applications.applications.TRACK_LABELS, тот же
        # словарь, что читает карточка Mini App (card_payload).
        track_label = TRACK_LABELS.get(track, f"🎉 Трек: {html_module.escape(str(track))}")
        lines.append(track_label)
    # Phase 07.3 (05, RET-03): prev_season — сырая строка из БД, пришедшая изначально из
    # текстовой настройки event_season (см. threat T-073-05-01) — обязана пройти то же
    # экранирование, что и неопознанный track выше. Служебный литерал "legacy" (плана 01/04,
    # означает «регистрация до эпохи сезонов») менеджеру не показываем текстом — CLAUDE.md
    # запрещает показывать коды человеку (T-073-05-02).
    prev_season_raw = (user.get("prev_season") or "").strip()
    if prev_season_raw:
        if prev_season_raw == "legacy":
            lines.append("🔁 Повторный: был(а) на прошлом событии")
        else:
            lines.append(f"🔁 Повторный: был(а) в {html_module.escape(prev_season_raw)}")
    # Phase 28 (28-07, SU-08): балл/IT 3+ — СРАЗУ после трека/повторного сезона, ДО построчных
    # ответов анкеты (28-UI-SPEC §7, тот же порядок приоритета, что в карточке Mini App).
    # Гейт — `scoring_enabled` (пред-резолвлен вызывающим) И непустой `score`; текст —
    # `score_badge_text`, та же константа-шаблон, что у карточки Mini App (D-09 паритет).
    if scoring_enabled:
        score = user.get("score")
        if score is not None:
            score_line = f"🧮 {_score_badge_text(score)}"
            if user.get("is_it_3plus"):
                score_line += f" · {_IT_3PLUS_BADGE_TEXT}"
            lines.append(score_line)
    # Quick 260902-tzh: ответы анкеты по выбору менеджера (реестр modcard_fields) — единая
    # схема (moderation_card.card_answers), не девять захардкоженных полей.
    for label, value in fields or []:
        lines.append(f"{label}: {html_module.escape(value)}")
    # Резюме: файлом, ссылкой, текстом, мини-профилем или нет — `moderation_card.resume_summary`
    # (единая точка правды с веб-карточкой, приёмка 19.09, review-260919 «Модерация» находки
    # №2/№3). Текст показываем прямо в карточке (Таня п.4), обрезая длинные — полный текст
    # доступен по кнопке «📎 Резюме». show_resume=False гасит блок целиком — шаг «resume»
    # выключен в наборе полей карточки.
    if show_resume:
        resume = moderation_card.resume_summary(user)
        if resume["kind"] == "file":
            lines.append("📎 Резюме: файлом (кнопка ниже)")
        elif resume["kind"] == "link":
            link = esc(user.get("resume_link")) or "?"
            lines.append(f"📎 Резюме (ссылка): {link}")
        elif resume["kind"] == "text":
            rt = str(user.get("resume_text"))
            preview = html_module.escape(rt[:300] + ("…" if len(rt) > 300 else ""))
            lines.append(f"📎 Резюме (текст): {preview}")
        elif resume["kind"] == "mini":
            lines.append("📎 Резюме: мини-профиль")
            for mini_label, mini_value in resume["mini_fields"]:
                lines.append(f"{mini_label}: {html_module.escape(mini_value)}")
        elif resume["warning"]:
            # `resume_type` задан (делегат прошёл развилку), но ни один карман не заполнен —
            # маркер потери данных, не тихое «нет» (приёмка 19.09, п.2 задания).
            lines.append("📎 Резюме: ⚠️ резюме не сохранилось")
        else:
            lines.append("📎 Резюме: нет")
    # Phase 31 (31-09, D-20): пометка правилом / автоотказ — ПЕРЕД строками правки (причина
    # попадания заявки в очередь важнее пометки о правке).
    for rule_line in rule_lines or []:
        lines.append(rule_line)
    # Phase 21 (21-07, D-14/D-10): «✏️ Изменена …» / «🔁 Повторная подача» — пометки для
    # менеджера о правке уже поданной анкеты, ПЕРЕД строкой согласия (та всегда идёт последней).
    if edited_line:
        lines.append(edited_line)
    # Phase 31 (31-09, D-23): «сменил ответ после автоотказа» — ВМЕСТО «🔁 Повторная подача»,
    # когда она непуста (Pitfall 2: два объяснения одного перехода одновременно не показываем).
    if cleared_line:
        lines.append(cleared_line)
    elif resubmit_line:
        lines.append(resubmit_line)
    # Quick 260904-liz: «🚫 Ранее отклонена: <причина>» — сразу после повторной подачи, перед
    # согласием (то всегда идёт последним).
    if prev_reject_line:
        lines.append(prev_reject_line)
    # Quick 260822: одна строка «Согласие: v…» (+ маркер старой редакции) — готовый текст
    # от services.registration.consent.consent_card_line; None = подписей нет (модуль выключен/legacy).
    if consent_line:
        lines.append(consent_line)
    return "\n".join(lines)


async def _appr_card_kb(tid: int, has_resume: bool, total: int, has_history: bool = False, show_flag_chip: bool = False, flagged_only: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="✅ Одобрить", callback_data=f"appr_approve:{tid}"),
            InlineKeyboardButton(text="❌ Отклонить", callback_data=f"appr_reject:{tid}"),
        ],
    ]
    third = []
    if has_resume:
        third.append(InlineKeyboardButton(text="📎 Резюме", callback_data=f"appr_resume:{tid}"))
    if has_history:
        # Phase 21 (21-07, D-15): подпись — из реестра (reg_edit_history_button_label), не
        # литерал в коде; кнопка видна только при непустой истории (get_answer_history limit=1).
        history_label = await get_setting("reg_edit_history_button_label") or "🕓 История"
        third.append(InlineKeyboardButton(text=history_label, callback_data=f"appr_history:{tid}"))
    if third:
        rows.append(third)
    rows.append([
        InlineKeyboardButton(text="📄 Полная анкета", callback_data=f"appr_full:{tid}"),
        InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"appr_skip:{tid}"),
    ])
    if show_flag_chip:
        # Phase 31 (31-11, D-20): чип «только помеченные правилами» — виден ТОЛЬКО когда модуль
        # автоотказа включён целиком (событие без правил выглядит прежним байт-в-байт).
        chip_icon = "✅" if flagged_only else "☐"
        rows.append([InlineKeyboardButton(
            text=f"{chip_icon} Только помеченные правилами",
            callback_data=f"appr_flag:{0 if flagged_only else 1}",
        )])
    rows.append([InlineKeyboardButton(text=f"✅ Одобрить все ({total})", callback_data="appr_all")])
    from handlers.applications.admin_waitlist import waitlist_row
    extra = await waitlist_row(tid)
    if extra:
        rows.insert(1, extra)
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _all_skipped_screen(target: types.Message, admin_id: int, n: int, reopen_cb: str):
    """Очередь не пуста, просто всё в ней пропущено «⏭» (набор живёт в сессии, D-07). «Нет
    заявок» тут неправда (UAT 09.10): говорим, сколько ждёт, и даём тот же вход в очередь —
    он сбрасывает набор пропущенных."""
    base = await admin_keyboard_for(admin_id)
    again = [InlineKeyboardButton(text=f"🔁 Показать пропущенные ({n})", callback_data=reopen_cb)]
    await target.answer(f"⏭ Пропущено: {n} — они всё ещё ждут решения.",
                        reply_markup=InlineKeyboardMarkup(inline_keyboard=[again, *base.inline_keyboard]))


async def _show_current_card(target: types.Message, state: FSMContext):
    """Render the oldest non-skipped pending card (DB-driven, restart-safe). Phase 07.2
    (CITY-02): city-scoped through _admin_city_view (_admin_city_scope's single-read form) —
    the admin id comes from state.key.user_id because `target` may be the bot's own message
    (callback.message), whose from_user is the bot, not the admin."""
    admin_id = state.key.user_id
    # WR-05: ONE read — the rows shown and the city named in the header must agree.
    scope, label = await _admin_city_view(admin_id)
    data = await state.get_data()
    skipped = set(data.get("appr_skipped", []))
    # Phase 31 (31-11, D-20): чип «только помеченные правилами» — невидим и неактивен, пока
    # модуль автоотказа выключен целиком (событие без правил выглядит байт-в-байт как раньше).
    rules_on = bool(await get_setting_typed_for_city("reject_rules_enabled", None if scope is None else scope[0]))
    flagged_only = rules_on and bool(data.get("appr_flagged_only", False))
    total = await get_pending_count(city_scope=scope, flagged_only=flagged_only, messenger="telegram")
    # Phase 28 (28-08, SU-08): тумблер очереди читается ЗДЕСЬ (вызывающий), один раз на
    # рендер карточки — сама get_pending_users в реестр не ходит (T-23-04, SQL сортирует).
    order_by_score = await get_setting_typed("apps_queue_sort_by_score") == "on"
    offset = 0
    visible: list[dict] = []
    while not visible and offset < total:
        batch = await get_pending_users(
            limit=50, offset=offset, city_scope=scope, order_by_score=order_by_score,
            flagged_only=flagged_only, messenger="telegram",
        )
        if not batch:
            break
        visible = [u for u in batch if u["telegram_id"] not in skipped]
        offset += len(batch)
    if not visible and total:
        await _all_skipped_screen(target, admin_id, total, "admin_applications")
        return
    if not visible:
        # CR-01: admin-editable label + global HTML parse_mode → escape, or an «<» in the
        # setting makes Telegram reject the message and the empty-queue screen never opens.
        if flagged_only:
            empty_text = "⚠️ Помеченных правилами заявок нет — откройте «📋 Заявки» заново, чтобы снять фильтр."
        elif label is None:
            empty_text = "✅ Заявок нет."
        else:
            empty_text = f"✅ Заявок нет — «{html_module.escape(str(label))}»."
        await target.answer(empty_text, reply_markup=await admin_keyboard_for(admin_id))
        return
    current = visible[0]
    # M-02: position = how many the admin has already skipped + 1 (the shown card is the first
    # not-yet-skipped pending item). The old total - len(visible) + 1 returned e.g. 51/100 for
    # the first card whenever a full 50-row batch was unskipped. Cap at total for safety.
    position = min(len(skipped) + 1, total)
    # Phase 09.3 (09.3-02, CITY-08): in ALL_CITIES mode the queue holds every city at once — one
    # shared "🌍 Все города" header on every card would tell the manager nothing about WHICH
    # delegate they're approving. Resolve the CARD's own city instead of the header label, only
    # in this one mode; the normal city-selected/module-off cases pass `label` through unchanged.
    card_label = label
    if label == ALL_CITIES_LABEL:
        card_label = await city_label(normalize_city(current.get("event_city")))
    # Сборка карточки (бейджи, поля реестра, балл, согласие, лимит Telegram) — общая с экраном
    # кандидатов в амбассадоры: handlers/admin_modcard_render.build_card_text.
    card = await build_card_text(
        current, position=position, total=total, city_label_text=card_label,
    )
    await target.answer(
        card.text,
        parse_mode="HTML",
        reply_markup=await _appr_card_kb(
            current["telegram_id"],
            bool(current.get("resume_file_id") or current.get("resume_text")),
            total,
            has_history=card.has_history,
            show_flag_chip=rules_on,
            flagged_only=flagged_only,
        ),
    )


@router.callback_query(F.data == "admin_applications")
async def show_applications(callback: types.CallbackQuery, state: FSMContext):
    # session-only skip set (D-07) + фильтр «только помеченные» (31-11) — свежий заход в раздел
    # открывает очередь целиком, чип снова выключен.
    await state.update_data(appr_skipped=[], appr_flagged_only=False)
    await callback.answer()
    await _show_current_card(callback.message, state)


@router.callback_query(F.data.startswith("appr_flag:"))
async def appr_flag_toggle(callback: types.CallbackQuery, state: FSMContext):
    _, val = _parse_appr(callback.data)
    await state.update_data(appr_flagged_only=bool(val))
    await callback.answer()
    await _show_current_card(callback.message, state)


@router.callback_query(F.data.startswith("appr_skip:"))
async def appr_skip(callback: types.CallbackQuery, state: FSMContext):
    _, tid = _parse_appr(callback.data)
    data = await state.get_data()
    skipped = list(data.get("appr_skipped", []))
    if tid is not None and tid not in skipped:
        skipped.append(tid)
    await state.update_data(appr_skipped=skipped)
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.answer("Пропущено")
    await _show_current_card(callback.message, state)


@router.callback_query(F.data.startswith("appr_resume:"))
async def appr_resume(callback: types.CallbackQuery):
    _, tid = _parse_appr(callback.data)
    user = await get_user(tid) if tid is not None else None
    # Приёмка 19.09: `moderation_card.resume_summary` — та же классификация, что печатает
    # карточку (см. `_render_application_card` выше), кнопка видна только для file/text
    # (`has_resume` в `_show_current_card`) — ветки link/mini/none здесь на случай гонки
    # (карточка перерисовалась между показом кнопки и тапом).
    resume = moderation_card.resume_summary(user or {})
    if resume["kind"] == "file":
        try:
            await callback.message.answer_document(user["resume_file_id"])
        except Exception as e:
            logger.error(f"Failed to re-send resume for {tid}: {e}")
            await callback.message.answer("Не удалось открыть резюме.")
    elif resume["kind"] == "text":
        await callback.message.answer(
            f"📄 Резюме (текст):\n\n{html_module.escape(str(user['resume_text']))}",
            parse_mode="HTML",
        )
    elif resume["kind"] in ("link", "mini"):
        await callback.message.answer("Резюме уже показано в карточке целиком.")
    else:
        await callback.message.answer("Резюме не приложено.")
    await callback.answer()


@router.callback_query(F.data.startswith("appr_approve:"))
async def appr_approve(callback: types.CallbackQuery, state: FSMContext):
    from services.product_chat import track

    _, tid = _parse_appr(callback.data)
    # WR-03: карточка могла быть отрисована для другого города (кнопки не истекают).
    if await _card_out_of_scope(callback.from_user.id, tid):
        await track(
            surface="organizer_application", channel="telegram", raw_id=callback.from_user.id,
            goal="application_decision", entry_type="button", outcome="denied",
            button="approve", screen="applications", step="decision",
            delivery_key=None if getattr(callback, "id", None) is None else str(callback.id),
        )
        await callback.answer(_OUT_OF_SCOPE_ALERT, show_alert=True)
        return
    won = await claim_approve(tid) if tid is not None else False
    if not won:
        await track(
            surface="organizer_application", channel="telegram", raw_id=callback.from_user.id,
            goal="application_decision", entry_type="button", outcome="already_processed",
            button="approve", screen="applications", step="decision",
            delivery_key=None if getattr(callback, "id", None) is None else str(callback.id),
        )
    if won:
        # Хвост (приветствие ровно один раз D-10 + автосинк статуса в таблицу, Таня п.5) —
        # services/applications/application_effects.py, fire-and-forget fail-soft. Сама проверка тихих
        # часов живёт ВНУТРИ apply_decision_effects — здесь только приписка менеджеру.
        _spawn(apply_decision_effects(callback.bot, tid, "approved"))
        logger.info(f"admin={callback.from_user.id} action=approve user={tid}")
        # Quick 260904-liz: журнал бот-пути — РАДИ ИСТОРИИ (last_rejection_reason читает эту же
        # таблицу), не ради доставки — приветствие уже ушло синхронно строкой выше.
        # effects_already_sent=True — иначе flush_due_decisions отправил бы его повторно
        # (см. докстринг services.applications.applications.record_decision). fail-soft: не записали историю
        # — менеджер и делегат уже получили своё, вторая попытка не нужна.
        from services.scheduler import _now_moscow_naive
        from services.applications.applications import bind_product_flow, product_emit, reset_product_flow
        delivery = None if getattr(callback, "id", None) is None else str(callback.id)
        flow = await track(
            surface="organizer_application", channel="telegram", raw_id=callback.from_user.id,
            goal="application_decision", entry_type="button", outcome="stepped",
            button="approve", screen="applications", step="decision",
            delivery_key=delivery,
        )
        token = bind_product_flow(flow)
        try:
            await record_decision(
                tid, "approved", None, callback.from_user.id, _now_moscow_naive(),
                effects_already_sent=True,
            )
        except Exception as e:
            await product_emit(
                callback.from_user.id, "application_decision", "failed",
                operation=f"app:{tid}", step="fail",
                flow_id=flow,
            )
            logger.error(f"admin={callback.from_user.id} action=approve user={tid}: не удалось записать журнал решения: {e}")
        finally:
            reset_product_flow(token)
        from services.comms import quiet_hours
        notice = await quiet_hours.manager_notice(_now_moscow_naive(), tid)
        await callback.answer(f"Одобрено · {notice}" if notice else "Одобрено")
    else:
        await callback.answer("Уже обработано")
    try:
        await callback.message.delete()
    except Exception:
        pass
    await _show_current_card(callback.message, state)


@router.callback_query(F.data.startswith("appr_reject:"))
async def appr_reject_start(callback: types.CallbackQuery, state: FSMContext):
    _, tid = _parse_appr(callback.data)
    # WR-03: проверяем ДО запроса причины — иначе менеджер напишет причину впустую.
    if await _card_out_of_scope(callback.from_user.id, tid):
        await callback.answer(_OUT_OF_SCOPE_ALERT, show_alert=True)
        return
    from services.applications.applications import new_product_flow, product_emit
    flow = await product_emit(
        callback.from_user.id, "application_decision", "started",
        operation=f"app:{tid}", step="decision", screen="applications",
        entry_type="button", flow_id=new_product_flow(),
    )
    await state.update_data(appr_reject_id=tid, appr_decision_flow=flow)
    # Phase 30 (30-05, задача 1, решение владельца №5): та же подсказка, что placeholder поля
    # причины в Mini App (`miniapp_applications_reject_hint_text`) — один ключ на обе
    # поверхности, менеджер правит формулировку один раз.
    hint = await get_setting_typed("miniapp_applications_reject_hint_text")
    prompt = "Укажи причину отклонения:" + (f"\n{hint}" if hint else "")
    await callback.message.answer(prompt, reply_markup=get_cancel_kb())
    await state.set_state(Approval.reason)
    await callback.answer()


# WR-03: admin.router is first, so appr_reject_reason (the Approval.reason catch-all below)
# would otherwise SWALLOW any /command typed mid-rejection as the rejection reason — the
# rejection fires with a garbage reason and the command never runs. Catch «Отмена» AND any
# «/...» command here first, aborting the rejection cleanly so the admin can re-issue it.
@router.message(Approval.reason, F.text.in_({"Отмена"}) | F.text.startswith("/"))
async def appr_reject_cancel(message: types.Message, state: FSMContext):
    data = await state.get_data()
    await state.set_state(None)
    tid = data.get("appr_reject_id")
    if tid is not None:
        from services.applications.applications import product_emit
        await product_emit(
            message.from_user.id, "application_decision", "cancelled",
            operation=f"app:{tid}", step="cancel", entry_type="button", button="back",
            flow_id=data.get("appr_decision_flow"),
        )
    text = (message.text or "").strip()
    if text not in ("Отмена", "/cancel"):
        note = "Отклонение отменено (введена команда). При необходимости повторите её."
    else:
        note = "Отклонение отменено."
    await message.answer(note, reply_markup=ReplyKeyboardRemove())
    await _show_current_card(message, state)


@router.message(Approval.reason)
async def appr_reject_reason(message: types.Message, state: FSMContext):
    data = await state.get_data()
    tid = data.get("appr_reject_id")
    reason = message.text or "-"
    ok = await claim_reject(tid) if tid is not None else False
    if not ok and tid is not None:
        from services.applications.applications import product_emit
        await product_emit(
            message.from_user.id, "application_decision", "already_processed",
            operation=f"app:{tid}", step="decision",
        )
    if ok:
        # Хвост (сообщение делегату + автосинк статуса в таблицу, Таня п.5) —
        # services/applications/application_effects.py, fire-and-forget fail-soft. Сама проверка тихих
        # часов живёт ВНУТРИ apply_decision_effects — здесь только приписка менеджеру.
        _spawn(apply_decision_effects(message.bot, tid, "rejected", reason))
        # T-liz-01 (ПД): причина отказа сюда больше НЕ попадает — это свободный текст делегата
        # о делегате, в логах ему не место. Остальная телеметрия строки (admin/action/user)
        # сохранена без изменений.
        logger.info(f"admin={message.from_user.id} action=reject user={tid}")
        # Quick 260904-liz: журнал бот-пути ПОСЛЕ _spawn (доставка делегату не зависит от
        # записи истории) — effects_already_sent=True, иначе flush_due_decisions отправил бы
        # отказ делегату ВТОРОЙ раз (см. докстринг services.applications.applications.record_decision).
        # fail-soft: не записали историю — менеджер и делегат уже получили своё.
        from services.scheduler import _now_moscow_naive
        from services.applications.applications import bind_product_flow, product_emit, reset_product_flow
        token = bind_product_flow(data.get("appr_decision_flow"))
        try:
            await record_decision(
                tid, "rejected", reason, message.from_user.id, _now_moscow_naive(),
                effects_already_sent=True,
            )
        except Exception as e:
            await product_emit(
                message.from_user.id, "application_decision", "failed",
                operation=f"app:{tid}", step="fail",
                flow_id=data.get("appr_decision_flow"),
            )
            logger.error(f"admin={message.from_user.id} action=reject user={tid}: не удалось записать журнал решения: {e}")
        finally:
            reset_product_flow(token)
        from services.comms import quiet_hours
        notice = await quiet_hours.manager_notice(_now_moscow_naive(), tid)
        reject_text = f"Заявка отклонена. {notice}" if notice else "Заявка отклонена."
        await message.answer(reject_text, reply_markup=ReplyKeyboardRemove())
    else:
        await message.answer("Заявка уже обработана.", reply_markup=ReplyKeyboardRemove())
    await state.set_state(None)
    await _show_current_card(message, state)


def _applications_word(n: int) -> str:
    return ru_plural(n, "заявку", "заявки", "заявок")


@router.callback_query(F.data == "appr_all")
async def appr_all_confirm(callback: types.CallbackQuery, state: FSMContext):
    # T-072-07 (Repudiation): the confirmation text must name BOTH the city and the count —
    # this is an irreversible mass operation, and a global-looking button at 3 cities means
    # one tap flips a city the admin never chose.
    code = await admin_selected_city(callback.from_user.id)  # None = модуль выключен
    scope = city_scope(code)
    label = None if code is None else await city_label(code)
    total = await get_pending_count(city_scope=scope, messenger="telegram")
    if total == 0:
        await callback.answer("Заявок нет")
        await _show_current_card(callback.message, state)
        return
    # CR-02: «Да» обязана подтверждать ИМЕННО тот город, который назван в тексте выше.
    # Код города едет в callback_data, и appr_all_yes сверяет его с текущим выбором —
    # иначе переключение города в соседнем сообщении (выбор живёт в bot_settings и
    # переживает перезапуск, кнопки не истекают) необратимо одобряет чужую очередь.
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Да", callback_data=f"appr_all_yes:{code or ''}"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="appr_all_no"),
    ]])
    # CR-01: escape the admin-editable label — this screen is the LAST thing shown before an
    # irreversible mass approval; a broken parse here means it cannot be opened at all.
    # Phase 09.3 (CITY-08, T-093-10): THREE branches now, not two — `label` is non-None both
    # for a real city AND for ALL_CITIES mode (city_label("*") -> ALL_CITIES_LABEL, plan 01),
    # so a plain `label is None` ternary would silently print the per-city phrasing on a
    # cross-city mass approval. The ALL_CITIES branch must honestly say "по всем городам" —
    # this IS the irreversible-scope disclosure T-093-10/T-093-11 rely on.
    if label is None:
        text = f"Одобрить все {total} {_applications_word(total)}?"
    elif label == ALL_CITIES_LABEL:
        text = (
            f"Одобрить все {total} {_applications_word(total)} по всем городам? "
            "Будут затронуты заявки всех городов."
        )
    else:
        text = (
            f"Одобрить все {total} {_applications_word(total)} в городе «{html_module.escape(str(label))}»? "
            "Заявки других городов не будут затронуты."
        )
    # Тот же скоуп и messenger="telegram", что appr_all_yes передаёт в claim_approve_all.
    # Чипы очереди сюда не входят: чатовое «Принять всех» их не применяет.
    past = approve_all_past_season_html(await approve_all_past_season_lines(
        city_scope=scope, messenger="telegram",
    ))
    if past:
        text = f"{text}\n{past}"
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "appr_all_no")
async def appr_all_no(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer("Отменено")
    await _show_current_card(callback.message, state)


@router.callback_query(F.data.startswith("appr_all_yes"))
async def appr_all_yes(callback: types.CallbackQuery, state: FSMContext):
    # CR-02: массовое одобрение необратимо, поэтому оно fail-closed. Город берётся из
    # callback_data (тот, что назван в тексте подтверждения), а не из текущего выбора
    # админа, и должен ему СОВПАДАТЬ. Если админ переключил город после показа диалога —
    # отказываем и просим подтвердить заново, а не одобряем «то, что выбрано сейчас».
    # Старая (до CR-02) кнопка без двоеточия даёт confirmed=None: при включённом модуле
    # это гарантированно не совпадёт с выбранным городом и будет отвергнуто; при
    # выключенном модуле current тоже None — это и есть путь module-off (скоуп None).
    raw = callback.data.split(":", 1)[1].strip() if ":" in callback.data else ""
    confirmed = raw or None
    current = await admin_selected_city(callback.from_user.id)
    if confirmed != current:
        await callback.answer("Город админки изменился — подтвердите заново.", show_alert=True)
        await _show_current_card(callback.message, state)
        return
    # Phase 09.3 (CITY-08, Pitfall 1 / T-093-10): "*" is the ALL_CITIES marker, not a member
    # of the closed city registry — without this exception every confirmed ALL_CITIES mass
    # approval would hit "Неизвестный город" here even though the roundtrip check above just
    # passed. `city_scope(confirmed)` below already resolves "*" to None (no filter, plan 01);
    # only THIS membership guard needed the extra branch.
    if confirmed is not None and confirmed != ALL_CITIES and confirmed not in city_codes():
        await callback.answer("Неизвестный город", show_alert=True)
        return
    # T-072-03/T-072-07: city condition lives in the WHERE of this SAME atomic
    # UPDATE ... RETURNING — structurally cannot flip another city's rows.
    # Quick 260904-liz: массовое одобрение журнал решений НЕ пишет — «Принять всех» без причин,
    # отдельный хвост mass_approve_effects (не apply_decision_effects), последнее решение по
    # делегату из этой ветки last_rejection_reason/prev_reject_line просто не увидят (нет
    # причины отказа тут в принципе, только approve).
    # Phase 32 (32-05, D-20/D-22): бот больше не зовёт approve_all_pending напрямую — общий шов
    # с веб-обёрткой claim_approve_all, чтобы начисление рефералки не могло разъехаться между
    # путями (та же атомарная UPDATE ... RETURNING первым делом, credit_summary — вторым шагом).
    ids, credit_summary = await claim_approve_all_with_credits(
        city_scope(confirmed), messenger="telegram",
    )  # atomic flip first (D-11); карточка только из ВК этим путём не решается
    # WR-04: a stale confirm dialog re-clicked (buttons never expire) hits approve_all_pending
    # again — atomic, so it returns [] the second time. Don't run the drain or claim a count;
    # tell the admin it's already done and refresh the card.
    from services.applications.applications import product_emit
    if not ids:
        await product_emit(
            callback.from_user.id, "application_decision", "already_processed",
            operation="app:batch", step="decision",
        )
        try:
            await callback.message.edit_text("Заявки уже обработаны.", reply_markup=await admin_keyboard_for(callback.from_user.id))
        except Exception:
            pass
        await callback.answer("Уже обработано")
        await _show_current_card(callback.message, state)
        return
    # WR-01: пачка в outbox до хрупкого edit_text. Сообщение старше 48 часов Telegram не
    # правит, карточку могли удалить. _spawn(mass_approve_effects) рестарт отменял, и
    # одобренные оставались без приветствия (D-11). Та же очередь, что у веба: drain сам
    # зовёт mass_approve_effects один раз, отсюда второй запуск не нужен.
    from miniapp import outbox
    await outbox.enqueue("application_mass_approved", {"ids": ids})
    for approved_id in ids:
        await product_emit(
            callback.from_user.id, "application_decision", "succeeded",
            operation=f"app:{approved_id}", step="decision",
        )
    # Приписка о тихих часах — по ПЕРВОМУ делегату списка, тем же текстом реестра, что и
    # одиночное одобрение (второй ключ ради формулировки во множественном числе не заводим —
    # план явно это оговаривает).
    from services.comms import quiet_hours
    from services.scheduler import _now_moscow_naive
    notice = await quiet_hours.manager_notice(_now_moscow_naive(), ids[0])
    confirm_text = f"✅ Одобрено: {len(ids)}. Рассылаю приветствия…"
    # D-20/D-22: массовый побочный эффект не имеет права быть молчаливым — строка только
    # когда начисления реально были (инцидент 06.09 — тихое массовое действие без следа).
    if credit_summary["credited"]:
        confirm_text += (
            f"\n🤝 Баллы за приглашённых: начислено {credit_summary['coins']} "
            f"амбассадорам ({credit_summary['ambassadors']})"
        )
    if notice:
        confirm_text += f"\n{notice}"
    try:
        await callback.message.edit_text(
            confirm_text,
            reply_markup=await admin_keyboard_for(callback.from_user.id),
        )
    except Exception as e:
        logger.warning(f"appr_all_yes: confirm edit failed (welcome drain already scheduled): {e}")
    await callback.answer()


# ── Phase 4: receipt verification queue ("Чеки", tinder UI, D-12) ─────────────

# Callback Telegram — 64 байта, полный file_id туда не кладётся. 12 hex хватает,
# чтобы старая карточка не совпала с новым чеком.
_STALE_RECEIPT_ALERT = "Это старая карточка: чек уже другой. Откройте очередь «Чеки» заново."


def _receipt_token(file_id) -> str:
    """Первые 12 hex sha256 от receipt_file_id. Пустой файл — пустой токен, он оплату не меняет."""
    if file_id is None:
        return ""
    text = str(file_id)
    if not text:
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _parse_rcpt(data: str) -> tuple[str, int | None]:
    """'rcpt_confirm:123:ab12cd34ef56' -> ('rcpt_confirm', 123). Токен после второго двоеточия не часть id."""
    if ":" in data:
        prefix, rest = data.split(":", 1)
        uid_text = rest.split(":", 1)[0]
        try:
            return prefix, int(uid_text)
        except ValueError:
            return prefix, None
    return data, None


def _parse_rcpt_token(data: str) -> str:
    """Старая кнопка `rcpt_confirm:123` токена не несёт — это пустая строка, не хеш."""
    parts = (data or "").split(":")
    if len(parts) < 3:
        return ""
    return parts[2]


async def _receipt_bind(uid: int | None, token: str) -> tuple[str, str | None]:
    """'ok' — токен от текущего файла и статус ещё receipt_sent.
    'done' — файл тот же, но чек уже не в очереди. 'stale' — токен пустой или чужой."""
    if uid is None or not token:
        return "stale", None
    user = await get_user(uid)
    file_id = (user or {}).get("receipt_file_id")
    if not file_id or token != _receipt_token(file_id):
        return "stale", None
    if user.get("payment_status") != "receipt_sent":
        return "done", str(file_id)
    return "ok", str(file_id)


async def _answer_receipt_miss(callback: types.CallbackQuery, state: FSMContext, bind: str) -> None:
    if bind == "done":
        await callback.answer("Чек уже обработан.")
        await _show_current_receipt_card(callback.message, state)
        return
    await callback.answer(_STALE_RECEIPT_ALERT, show_alert=True)


def _render_receipt_card(user: dict, position: int, total: int, city_label_text: str | None = None) -> str:
    """Phase 07.2 (CITY-02): same header-suffix convention as _render_application_card —
    `city_label_text` appends «· 🏙 {label}» only when an admin city is selected; None keeps
    the header byte-identical to the pre-CITY-02 line."""
    header = f"🧾 <b>Чек {position}/{total}</b>"
    if city_label_text is not None:
        header += f" · 🏙 {html_module.escape(str(city_label_text))}"
    lines = [header, ""]
    lines.append(f"👤 {html_module.escape(str(user.get('full_name') or '—'))}")
    lines.append(f"💳 Вариант: {html_module.escape(str(user.get('payment_option') or '—'))}")
    lines.append(f"📎 Чек: {'загружен' if user.get('receipt_file_id') else 'нет'}")
    return "\n".join(lines)


def _rcpt_card_kb(uid: int, receipt_file_id, total: int) -> InlineKeyboardMarkup:
    token = _receipt_token(receipt_file_id)
    rows = [[
        InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"rcpt_confirm:{uid}:{token}"),
        InlineKeyboardButton(text="❌ Отклонить", callback_data=f"rcpt_reject:{uid}:{token}"),
    ]]
    third = []
    if receipt_file_id:
        third.append(InlineKeyboardButton(text="🧾 Чек", callback_data=f"rcpt_view:{uid}"))
    third.append(InlineKeyboardButton(text="⏭ Следующий", callback_data=f"rcpt_skip:{uid}"))
    rows.append(third)
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_current_receipt_card(target: types.Message, state: FSMContext):
    """Phase 07.2 (CITY-02): the SECOND moderation queue — reads the selected city through the
    same _admin_city_view / _admin_city_scope resolver as _show_current_card. If a third queue
    is ever added it plugs in here too (see the comment anchor next to _admin_city_view)."""
    admin_id = state.key.user_id
    # WR-05: ONE read — the rows shown and the city named in the header must agree.
    scope, label = await _admin_city_view(admin_id)
    skipped = set((await state.get_data()).get("rcpt_skipped", []))
    total = await get_receipt_pending_count(city_scope=scope)
    offset = 0
    visible: list[dict] = []
    while not visible and offset < total:
        batch = await get_receipt_pending_users(limit=50, offset=offset, city_scope=scope)
        if not batch:
            break
        visible = [u for u in batch if u["telegram_id"] not in skipped]
        offset += len(batch)
    if not visible and total:
        await _all_skipped_screen(target, admin_id, total, "admin_receipts")
        return
    if not visible:
        # CR-01: same escaping as the applications queue above.
        empty_text = (
            "✅ Чеков на проверке нет." if label is None
            else f"✅ Чеков на проверке нет — «{html_module.escape(str(label))}»."
        )
        await target.answer(empty_text, reply_markup=await admin_keyboard_for(admin_id))
        return
    current = visible[0]
    # M-02: position = skipped-so-far + 1 (the shown card is the first not-yet-skipped receipt).
    # The old total - len(visible) + 1 returned e.g. 51/100 for the first card on a >50 queue.
    position = min(len(skipped) + 1, total)
    # Phase 09.3 (09.3-02, CITY-08): same per-card resolve as the applications queue above — in
    # ALL_CITIES mode the shared header label would misname every card but its own delegate.
    card_label = label
    if label == ALL_CITIES_LABEL:
        card_label = await city_label(normalize_city(current.get("event_city")))
    await target.answer(
        _render_receipt_card(current, position, total, city_label_text=card_label),
        parse_mode="HTML",
        reply_markup=_rcpt_card_kb(current["telegram_id"], current.get("receipt_file_id"), total),
    )


@router.callback_query(F.data == "admin_receipts")
async def show_receipts(callback: types.CallbackQuery, state: FSMContext):
    await state.update_data(rcpt_skipped=[])
    await callback.answer()
    await _show_current_receipt_card(callback.message, state)


@router.callback_query(F.data.startswith("rcpt_confirm:"))
async def rcpt_confirm(callback: types.CallbackQuery, state: FSMContext):
    from services.product_chat import track

    _, uid = _parse_rcpt(callback.data)
    # WR-03: та же проверка, что и в очереди заявок — карточка чека тоже не истекает.
    if await _card_out_of_scope(callback.from_user.id, uid):
        await track(
            surface="organizer_payment", channel="telegram", raw_id=callback.from_user.id,
            goal="payment", entry_type="button", outcome="denied",
            button="payment_confirm", screen="payment", step="confirm",
            delivery_key=None if getattr(callback, "id", None) is None else str(callback.id),
        )
        await callback.answer(_OUT_OF_SCOPE_ALERT, show_alert=True)
        return
    await track(
        surface="organizer_payment", channel="telegram", raw_id=callback.from_user.id,
        goal="payment", entry_type="button", outcome="stepped",
        button="payment_confirm", screen="payment", step="confirm",
        operation=f"pay:{uid}",
        delivery_key=None if getattr(callback, "id", None) is None else str(callback.id),
    )
    token = _parse_rcpt_token(callback.data)
    bind, file_id = await _receipt_bind(uid, token)
    if bind != "ok" or not file_id:
        await _answer_receipt_miss(callback, state, bind)
        return
    rows = await update_payment_status(
        uid, "paid", require_status="receipt_sent", require_receipt_file_id=file_id,
    )
    from services.applications.applications import product_emit
    if rows == 0:
        await product_emit(
            callback.from_user.id, "payment", "already_processed",
            operation=f"pay:{uid}", step="confirm", screen="payment", button="payment_confirm",
        )
        # Гонка: между сверкой и UPDATE чек заменили или уже подтвердили.
        bind_now, _ = await _receipt_bind(uid, token)
        await _answer_receipt_miss(callback, state, "stale" if bind_now == "stale" else "done")
        return
    # H-01: disable this card's buttons now that it's confirmed, so scrolling back and
    # tapping ❌ Отклонить on it can't fire a stale reject (the db guard also blocks it).
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await product_emit(
        callback.from_user.id, "payment", "succeeded",
        operation=f"pay:{uid}", step="confirm", screen="payment", button="payment_confirm",
        entry_type="server_result",
    )
    from services.scheduler import cancel_payment_reminders
    cancel_payment_reminders(uid)  # cancel BEFORE notifying — no reminder after paid
    # 16.09: подтверждение оплаты — такое же уведомление делегату, как решение по заявке, и
    # ночью будить им нельзя. Клавиатуру главного меню несёт САМА строка очереди (kind
    # text_html, поле reply_markup) — иначе утром приехал бы текст без меню.
    from services.comms import quiet_hours
    from services.scheduler import _now_moscow_naive
    quiet_now = _now_moscow_naive()
    paid_text = "✅ <b>Оплата подтверждена!</b>\n\nСпасибо, ваш взнос получен."
    paid_kb = await get_main_menu_kb(uid)  # first menu after the payment journey
    try:
        await quiet_hours.send_or_queue_text(
            quiet_now, uid, paid_text,
            sender=lambda: callback.bot.send_message(
                uid, paid_text, parse_mode="HTML", reply_markup=paid_kb,
            ),
            reply_markup=paid_kb,
        )
        # Письмо об одобрении и forum.ics уходят один раз на текущий approved_at.
        # Первое подтверждение чека — штатная отдача, если при одобрении был только
        # выбор тарифа. Исправленный чек после уже ушедшего письма её не повторяет.
        # Явная переотправка координатора этот флаг не смотрит.
        if await approval_notice_pending(uid):
            # WR-04: payment-confirm must mirror the non-payment approval path — deliver the
            # configured completion text + registration bonus. Menu already sent above.
            # WR-01: resolve the track before calling send_completion_and_bonus, mirroring the
            # pattern in approve_user (registration.py) — this is the primary PAID party path, so
            # without this a paying party delegate always got the full-track approve_text.
            from handlers.registration import send_completion_and_bonus
            try:
                user_row = await get_user(uid)
                participant_type = (user_row or {}).get("participant_type") or "full"
            except Exception as e2:
                logger.error(f"rcpt_confirm: failed to resolve participant_type for {uid}, defaulting to 'full': {e2}")
                participant_type = "full"
            await send_completion_and_bonus(
                callback.bot, uid, with_menu=False, participant_type=participant_type,
                respect_quiet_hours=True,
            )
    except Exception as e:
        logger.error(f"Failed to notify user {uid} of payment confirmation: {e}")
    # Приписка менеджеру — та же, что у решения по заявке (`appr_*`/`rej_*` выше): он должен
    # знать, что делегат прочитает это утром, а не решить, что уведомление потерялось.
    notice = await quiet_hours.manager_notice(quiet_now, uid)
    await callback.answer(f"Оплата подтверждена · {notice}" if notice else "Оплата подтверждена")
    await _show_current_receipt_card(callback.message, state)


@router.callback_query(F.data.startswith("rcpt_reject:"))
async def rcpt_reject_start(callback: types.CallbackQuery, state: FSMContext):
    _, uid = _parse_rcpt(callback.data)
    # WR-03: проверяем ДО запроса причины.
    if await _card_out_of_scope(callback.from_user.id, uid):
        await callback.answer(_OUT_OF_SCOPE_ALERT, show_alert=True)
        return
    token = _parse_rcpt_token(callback.data)
    bind, _file_id = await _receipt_bind(uid, token)
    if bind != "ok":
        await _answer_receipt_miss(callback, state, bind)
        return
    await state.update_data(rcpt_reject_uid=uid, rcpt_reject_token=token)
    await state.set_state(ReceiptReview.reject_reason)
    await callback.message.answer("Укажи причину отклонения (или «-» без объяснений):", reply_markup=get_cancel_kb())
    await callback.answer()


@router.message(ReceiptReview.reject_reason, F.text.in_({"Отмена", "/cancel"}))
async def rcpt_reject_cancel(message: types.Message, state: FSMContext):
    await state.set_state(None)
    await message.answer("Отклонение отменено.", reply_markup=ReplyKeyboardRemove())
    await _show_current_receipt_card(message, state)


@router.message(ReceiptReview.reject_reason)
async def rcpt_reject_reason(message: types.Message, state: FSMContext):
    data = await state.get_data()
    uid = data.get("rcpt_reject_uid")
    token = data.get("rcpt_reject_token") or ""
    if uid is not None:
        # H-01: guard the reset — a stale/already-confirmed card tapped ❌ must NOT flip a
        # 'paid' user back to 'not_paid'. Only the file this card was minted for, still in
        # 'receipt_sent', is rejectable.
        bind, file_id = await _receipt_bind(uid, token)
        if bind != "ok" or not file_id:
            await state.set_state(None)
            text = (
                "Чек уже обработан (оплата подтверждена или чек не в очереди) — отклонение пропущено."
                if bind == "done"
                else _STALE_RECEIPT_ALERT
            )
            await message.answer(text, reply_markup=ReplyKeyboardRemove())
            await _show_current_receipt_card(message, state)
            return
        rows = await update_payment_status(
            uid, "not_paid", require_status="receipt_sent", require_receipt_file_id=file_id,
        )
        if rows == 0:
            await state.set_state(None)
            bind_now, _ = await _receipt_bind(uid, token)
            text = (
                _STALE_RECEIPT_ALERT
                if bind_now == "stale"
                else "Чек уже обработан (оплата подтверждена или чек не в очереди) — отклонение пропущено."
            )
            await message.answer(text, reply_markup=ReplyKeyboardRemove())
            await _show_current_receipt_card(message, state)
            return
        from handlers.applications.receipt_reject_notice import notify_receipt_rejected
        from services.comms import quiet_hours
        quiet_now = await notify_receipt_rejected(
            message.bot, uid, (message.text or "").strip(),
        )
        notice = await quiet_hours.manager_notice(quiet_now, uid)
        done_text = f"Готово. {notice}" if notice else "Готово."
    else:
        done_text = "Готово."
    await state.set_state(None)
    await message.answer(done_text, reply_markup=ReplyKeyboardRemove())
    await _show_current_receipt_card(message, state)


@router.callback_query(F.data.startswith("rcpt_skip:"))
async def rcpt_skip(callback: types.CallbackQuery, state: FSMContext):
    from services.product_chat import track

    _, uid = _parse_rcpt(callback.data)
    await track(
        surface="organizer_payment", channel="telegram", raw_id=callback.from_user.id,
        goal="payment", entry_type="button", outcome="cancelled",
        button="payment_skip", screen="payment", step="cancel",
        delivery_key=None if getattr(callback, "id", None) is None else str(callback.id),
    )
    data = await state.get_data()
    skipped = list(data.get("rcpt_skipped", []))
    if uid is not None and uid not in skipped:
        skipped.append(uid)
    await state.update_data(rcpt_skipped=skipped)
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.answer()
    await _show_current_receipt_card(callback.message, state)


@router.callback_query(F.data.startswith("rcpt_view:"))
async def rcpt_view(callback: types.CallbackQuery):
    _, uid = _parse_rcpt(callback.data)
    user = await get_user(uid) if uid is not None else None
    if user and user.get("receipt_file_id"):
        file_id = user["receipt_file_id"]
        try:
            await callback.message.answer_document(file_id, caption=f"Чек пользователя {uid}")
        except Exception:
            # receipt may be a photo file_id, not a document — fall back to photo send
            try:
                await callback.message.answer_photo(file_id, caption=f"Чек пользователя {uid}")
            except Exception as e:
                logger.error(f"Failed to show receipt for {uid}: {e}")
                await callback.answer("Не удалось открыть чек.", show_alert=True)
                return
        await callback.answer()
    else:
        await callback.answer("Чек не найден.", show_alert=True)


# ── Phase 21 (21-07, FORM-SYNC-04, D-15): «🕓 История» — правки анкеты для менеджера ──────────

@router.callback_query(F.data.startswith("appr_history:"))
async def appr_history(callback: types.CallbackQuery):
    """Человекочитаемый список «было → стало» по reg_answer_history — без похода в БД и без
    разработчика. T-21-22 (Info Disclosure): в лог идёт только telegram_id и число записей,
    сами значения changes не логируются."""
    _, tid = _parse_appr(callback.data)
    if tid is None:
        await callback.answer()
        return
    rows = await get_answer_history(tid, limit=5)
    logger.info(f"admin={callback.from_user.id} action=view_edit_history user={tid} count={len(rows)}")
    if not rows:
        await callback.message.answer("🕓 Правок пока нет.")
        await callback.answer()
        return
    lines = ["🕓 <b>История правок</b>", ""]
    for row in rows:
        when = _format_edited_date(row.get("changed_at"), stored_utc=True)
        src = _EDITED_SOURCE_LABELS.get(row.get("source"), html_module.escape(str(row.get("source") or "")))
        for ch in row.get("changes") or []:
            column = ch.get("column")
            if column == "status":
                # маркер повторной подачи (D-10) — уже показан отдельной строкой в карточке,
                # это не поле анкеты, в списке «было → стало» не дублируем.
                continue
            label = html_module.escape(str(_COLUMN_TO_LABEL.get(column, column)))
            old = html_module.escape(str(ch.get("old"))) if ch.get("old") not in (None, "") else "—"
            new = html_module.escape(str(ch.get("new"))) if ch.get("new") not in (None, "") else "—"
            lines.append(f"{label}: {old} → {new} ({when}, {src})")
    await callback.message.answer("\n".join(lines), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("appr_full:"))
async def appr_full(callback: types.CallbackQuery):
    """Все заполненные ответы по запросу модератора, с повторной проверкой города."""
    from services.product_chat import track
    from services.registration.reg_finalize import full_application_messages

    _, tid = _parse_appr(callback.data)
    if tid is None:
        await callback.answer()
        return
    if await _card_out_of_scope(callback.from_user.id, tid):
        await track(
            surface="organizer_application", channel="telegram", raw_id=callback.from_user.id,
            goal="application_view", entry_type="button", outcome="denied",
            button="application_card", screen="applications", step="open",
            delivery_key=None if getattr(callback, "id", None) is None else str(callback.id),
        )
        await callback.answer(_OUT_OF_SCOPE_ALERT, show_alert=True)
        return
    await track(
        surface="organizer_application", channel="telegram", raw_id=callback.from_user.id,
        goal="application_view", entry_type="button", outcome="stepped",
        button="application_card", screen="applications", step="open",
        delivery_key=None if getattr(callback, "id", None) is None else str(callback.id),
    )
    user = await get_user(tid)
    if not user:
        await callback.answer("Заявка не найдена.", show_alert=True)
        return
    logger.info(f"admin={callback.from_user.id} action=view_full_card user={tid}")
    await callback.answer()
    if user.get("event_city"):
        user = {**user, "event_city": await city_label(user["event_city"])}
    for chunk in full_application_messages(user, detail=True):
        await callback.message.answer(chunk, parse_mode="HTML")


# Quick 260902-tzh: handlers/applications/admin_modcard.py (экран «🧾 Поля карточки заявки» — тумблеры
# вопросов + пресеты лимита) decorates the same admin.router. Imported LAST, right after
# every handler above, so its handlers land right after this module at any import order —
# same seam-import technique as admin_gamification/admin_polls at the tail of admin.py.
# Golden snapshot: tests/test_refac_snapshot_260816.py.
from handlers.applications import admin_modcard  # noqa: E402,F401

# Phase 28 (28-08, SU-08): handlers/regform/admin_reg_scoring.py (экран «🧮 Правила балла» — чекбокс-
# пикеры скоринговых множеств) decorates the same admin.router. Imported right after
# admin_modcard above — same seam-import technique, its handlers land right after modcard's
# in the golden snapshot. Golden snapshot: tests/test_refac_snapshot_260816.py.
from handlers.regform import admin_reg_scoring  # noqa: E402,F401
