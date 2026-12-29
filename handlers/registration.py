import asyncio
import functools
import json
import logging
import html
from datetime import datetime, timedelta

from aiogram import Bot, F, Router, types
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
import os

from aiogram.types import FSInputFile, ReplyKeyboardRemove, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from aiogram.utils.keyboard import ReplyKeyboardBuilder

from config import config
from database.db import add_user, get_user, get_setting, set_setting, mark_reg_started, clear_reg_started, set_reg_step, set_user_subscribed, set_user_status, record_user_consent, get_user_consents, get_reg_started_track, get_reg_started_city, has_short_incomplete, _sheet_safe, get_incomplete_rows_with_city, reset_payment_for_new_season, record_reg_event, backfill_reg_event_city, claim_reg_draft, get_reg_draft, upsert_reg_draft, delete_reg_draft, touch_reg_draft_activity, settings_snapshot  # Phase 15 (STAT-03, D-06): funnel event log; backfill_reg_event_city дозаполняет город на шаге form_started; Phase 21 (21-08): claim_reg_draft/get_reg_draft feed finalize_registration's thin wrapper; Phase 21 (21-09): upsert/delete/touch feed the draft-sync points below; квик 260919: _csv_safe -> _sheet_safe (08-sheets-dashboard) — Sheets-строки больше не нейтрализуются, gspread пишет явным RAW
from domain.settings.schema import SETTINGS_SCHEMA, get_setting_typed  # REG-01/D-06 (06-04): REG_DEFAULTS derivation source; get_setting_typed (06-06 gate migration)
# Идея №5 бэклога чек-ина (приглашение волонтёров ссылкой): свой маленький импорт, не в общий
# список выше — тот уже стоит на потолке читаемости одной строки, а этот шов самодостаточен
# (используется ровно в одном месте, _handle_volunteer_invite ниже).
from database.db import claim_volunteer_invite, get_volunteer_invite
from domain.cities import CITIES, all_cities, normalize_city, is_default_city, city_tab_base, cities_module_on, is_city_registration_open, tab_suffix, get_setting_for_city, get_setting_typed_for_city, per_city_key  # Phase 07.1 (CITY-01/CITY-02/CITY-03): city registry — _city_tag_map() + city_row_tab + city fork below; tab_suffix added quick 260815-3hw (TABS-01/02/03, replaces the raw TAB_SUFFIX import); get_setting_for_city/get_setting_typed_for_city added Phase 09.2-04 (CITY-04): per-city text/mode resolver; all_cities added Phase 14 (CITY-07); per_city_key added Phase 25 (CITYQ-03): per-tab sheet_header_schema snapshot key; is_city_registration_open added квик 260923-p37 (CITY-REG-CLOSE); is_city_enabled/city_label/enabled_cities removed — _city_fork_kb теперь делегирует в reg_city_gate.open_city_kb
from handlers.states import Registration
from handlers.reg import msp_entry
from keyboards.builders import (
    get_main_menu_kb,
    get_cancel_kb,
    get_confirm_kb,
    get_skip_kb,
    get_phone_kb,
    get_local_committee_kb,
    get_position_kb,
    get_department_kb,
    get_aiesec_role_kb,
    get_english_level_kb,
    get_arrival_kb,
    get_housing_kb,
    get_attendance_format_kb,
    get_informal_day_kb,
    get_source_kb,
    get_education_status_kb,
    get_course_kb,
    get_yes_no_kb,
    ADMIN_REREG_BUTTON_TEXT,
)
from services.sheets.sheets import append_to_sheet, append_to_named_sheet
from services.registration.nextcloud import upload_resume, upload_text_resume
from services.infra.background import spawn as _spawn
# Phase 21 (21-08, FORM-SYNC-02/04, Pattern 4): common data+effects finale shared with the
# Mini App outbox job (services/infra/miniapp_outbox.py) — finalize_registration below is now a
# thin wrapper around these two.
from services.registration.reg_finalize import finalize_data, post_finalize, resolve_delegate_text
from services.registration import reg_edit_policy  # Квик 260911-w2m: гейт правки уже поданной анкеты
from services.infra.timeutil import msk_now  # Квик 260912-mcj: семья «сейчас» бота — московское время
# Phase 21 (21-01, FORM-SYNC-01): литеральные списки без своей клавиатуры в builders.py —
# domain/regform/options.py, та же точка правды, что читает reg_engine.step_spec() для Mini App.
from domain.regform.options import (
    ALUMNI_STATUS_OPTIONS,
    BED_SHARING_OPTIONS,
    TRANSPORT_OPTIONS,
    AMBASSADOR_OPTIONS,
    PARTY_TRACK_OPTIONS,  # gap closure фазы 21: подписи развилки формата — один список с вебом
)
from handlers.access.admin_caps import notify_by_capability  # D-13: fan out by capability, not bare ADMIN_IDS
# Идея №5 бэклога чек-ина: resolve_capabilities для _handle_volunteer_invite ниже.
from handlers.access.admin_caps import resolve_capabilities
# Phase 13 REFAC (13-02, REFAC-02): shared registration data registries + sheet-schema
# plumbing extracted to handlers/reg/reg_schema.py (router-free) so handlers/admin.py no longer
# reaches into this handler module. Re-imported here since registration.py's own step-flow,
# sheet builders and finalize/approve path still use every one of these names internally.
from handlers.reg.reg_schema import (
    REG_FLOW, _STEP_TO_SETTING, dropout_step_label, delegate_step_label,
    REG_DEFAULTS, REG_LABELS, REG_PRESETS, _PARTY_PRESET_OVERNIGHT_EXEMPT,
    _apply_party_preset, _apply_short_preset, REG_CATEGORIES,
    _is_party_track, SHORT_TRACK, _is_short_track,
    _sheet_details, STATUS_LABELS, _status_label,
    SHEET_COLUMNS, SHEET_HEADERS, _build_sheet_row, _sheet_value_map,
    _is_step_enabled, active_sheet_headers, set_sheet_schema,
    _sheet_kind, city_row_tab, incomplete_city_batches, sheet_city_code,
    DEFAULT_APPROVE_TEXT, _is_module_enabled, _approve_text_for,
    send_completion_and_bonus, approve_user, ARRIVED_CELL_KEY, with_arrived_cell, with_sheet_cells,
)
# Phase 27 (27-05, LANG-02): единственная воронка отправки вопросов (_safe_answer ниже) и
# сводка ответов (_build_summary) переводят через этот шов — верхнеуровневый импорт безопасен,
# handlers/i18n/reg_i18n.py НЕ импортирует handlers.registration на уровне модуля (только лениво
# внутри say(), которым пользуются остальные пять швов анкеты), цикла нет.
from handlers.i18n import reg_i18n

router = Router()
logger = logging.getLogger(__name__)

# Ночное ревью, находка #3: telegram_id, для которых finalize_registration прямо сейчас
# выполняется. Проверка `uid in ...` и `.add(uid)` в обёртке идут БЕЗ единого await между
# ними, поэтому в однопоточном asyncio они атомарны — пара get_data()/update_data() поверх
# FSM такой гарантии не дала бы. Персистентность не нужна и вредна: это гвард живого
# in-flight вызова, а не состояние; после рестарта ни одного вызова в полёте нет.
_FINALIZING_USERS: set[int] = set()

DEFAULT_START_TEXT = SETTINGS_SCHEMA["start_text"]["default"]

# UAT 17.08: вернувшемуся участнику нельзя показывать текст для новичков («заявка займёт
# 5-7 минут…») — тестировщики решили, что регистрация сбросилась. Настраивается ключом
# start_text_registered (/admin → Настройки → Событие/Медиа).
DEFAULT_START_REGISTERED_TEXT = SETTINGS_SCHEMA["start_text_registered"]["default"]

# Phase 07.3 (RET-02): a delegate whose row belongs to a PAST season (or who was rejected) is
# neither a newcomer nor a currently-registered delegate — cmd_start's already-registered
# branch below would otherwise dead-end them (rejected today falls through silently into a
# fresh registration; a past-season pending/approved row hits a hard `return`). `{season}` is
# substituted with the delegate's own past-season label via str.replace, never `.format()` —
# an admin-authored registry text may contain other braces that `.format()` would choke on.
DEFAULT_START_RETURNING_TEXT = SETTINGS_SCHEMA["start_text_returning"]["default"]

# Tatiana: «поздравляем» теперь приходит СРАЗУ после регистрации (раньше — только после
# одобрения). reg_complete_text = пост-регистрационный скрипт; approve_text = отдельный
# скрипт после одобрения заявки. Оба правятся в /admin → Настройки.
DEFAULT_REG_COMPLETE_TEXT = SETTINGS_SCHEMA["reg_complete_text"]["default"]
# DEFAULT_APPROVE_TEXT moved to handlers/reg/reg_schema.py (13-02, REFAC-02).

# --- Approval status decision (Phase 2, D-01..D-03) ---
# Phase 21 (21-06, Task 3): _decide_status moved to reg_engine.decide_status (aliased below,
# right after the reg_engine import block) — same signature, byte-for-byte body.


# --- Registration Flow Engine ---

# Phase 21 (21-01, FORM-SYNC-01): step-type/column maps, select/multi configs, enabled-step
# resolution, prompt/options resolution, the prior-answer (recall) rule and pre-flow gates
# moved to the root aiogram-free domain/regform/engine.py — the single engine bot AND Mini App call
# (D-03, FORM-SYNC-01). Old private names kept as aliases so every existing call site in this
# file and in handlers/reg/reg_flow.py, handlers/reg/reg_consent.py, tests/*.py keeps working unchanged.
# Квик 260923-p37 (CITY-REG-CLOSE): модульный импорт (не `from domain.regform.engine import city_gate`) —
# `_city_fork_then_continue` уже несёт свой keyword-параметр `city_gate`, бэйр-имя функции
# затенялось бы им внутри тела.
import domain.regform.engine as reg_engine
from domain.regform.consent_pdf import attachment as consent_attachment
from domain.regform.engine import (
    REG_STEP_TYPES, STEP_TO_COLUMN, SELECT_CONFIG, MULTI_CONFIG, RECALLABLE_STEPS,
    enabled_steps, option_list_for, is_step_enabled_for_track, prompt,
    options as engine_options,  # Phase 28: алиас — в _ask_step локальная `options` затеняла бы импорт
    is_returning_row, prior_answers_for, has_prior_resume, pre_flow,
    consent_entries, get_consent_steps, DEFAULT_CONSENTS,
    should_show_fork, should_show_city_fork,
    # Phase 21 (21-06, FORM-SYNC-01/03): второй половина движка — validate_answer/apply_answer
    # (одна проверка для чата и Mini App) + merge_answers/conflicts (пофилевый LWW, D-19).
    validate_answer, apply_answer, apply_answers, merge_answers, conflicts,
    parse_age, is_allowed_resume, resume_too_large, RESUME_MAX_BYTES,
    # Phase 30 (30-04, A2-05): «отображение прошлого ответа» (_recall_display ниже) для
    # repeatable-колонки (mini_portfolio) — та же пара, что у листа/карточки заявки.
    parse_repeatable, repeatable_display, step_type_v2,
    # Phase 30 (30-06, A2-01): диспетчер типов новой анкеты в _ask_step — единственная точка
    # делегирования lookup/composite/repeatable в handlers/reg_types_*.py (потолок агрегатора).
    degrade_kind, form_v2_flags,
    # Phase 21 (21-06, Task 3): дефолты финала / данные сводки / статус модерации / diff.
    with_defaults, summary_fields, decide_status, diff,
    # Gap closure фазы 21 (D-01): выбор трека/города — один код для тапа в боте и PATCH из веба.
    resolve_track, PARTY_TAG_MAP,
    # Quick 260904-3vm (D15): «анкета реально подана в этом сезоне» — не то же самое, что
    # «есть строка users» (см. докстринг функции).
    has_submitted_anketa,
    # Phase 28 (28-05, SU-04): режим приёма резюме — ветка «resume» ниже решает, показывать ли
    # развилку (шов reg_resume_fork) или прежний экран файл/текст (D-06 byte-for-byte).
    resume_mode,
    # Phase 28 (28-06, SU-05): шестой деп-линк-формат + проверка реферера (общая для обоих).
    extract_ambassador_ref as _extract_ambassador_ref, resolve_referrer,
    # Quick 260910-wb6: колонки-компаньоны шага (резюме файлом теряло свои две колонки, см.
    # докстринг функции) — единственная точка правды, _sync_draft_in/_sync_draft_out ниже её
    # используют вместо голого STEP_TO_COLUMN.get(step_key).
    columns_for_step,
    # Приёмка 17.09 (находка 3): подсказка «сколько нужно выбрать» на multi-шаге — та же
    # строка, что уходит в `spec.help` Mini App (`reg_engine.step_spec`), дописывается в
    # текст вопроса в чате той же функцией (единая точка правды, второго текста не заводим).
    multi_requirement_hint,
    help_text,
)
_get_enabled_steps = enabled_steps
_get_options = option_list_for
_is_step_enabled_for_track = is_step_enabled_for_track
_is_returning_row = is_returning_row
_consent_entries = consent_entries
_get_consent_steps = get_consent_steps
_should_show_fork = should_show_fork
_should_show_city_fork = should_show_city_fork
# Back-compat aliases (старые private-имена) — handlers/reg/reg_flow.py, handlers/reg/reg_steps.py и
# ~4 существующих тестовых файла (test_registration_phase1.py, test_review_b1b.py,
# test_block7_low.py) продолжают импортировать их отсюда без изменений.
_parse_age = parse_age
_is_allowed_resume = is_allowed_resume
_resume_too_large = resume_too_large
_RESUME_MAX_BYTES = RESUME_MAX_BYTES
# Back-compat alias (Task 3) — ~20 существующих тестов (test_registration_phase2/5,
# test_short_track_phase7, test_settings_consumers_phase6, test_registration_finalize_260816
# в т.ч. monkeypatch.setattr(reg, "_decide_status", ...)) зовут её отсюда бэрным именем;
# finalize_registration ниже вызывает ровно это же module-level имя, поэтому монkey-патч
# продолжает перехватывать вызов.
_decide_status = decide_status

async def _prompt(step_key: str, default: str, participant_type: str | None = None) -> str:
    """Back-compat 3-arg resolver (admin override reg_prompt_<step_key> else a
    CALLER-SUPPLIED default) — kept local because handlers/reg/reg_consent.py calls it for
    synthetic `consent_<key>` step keys, which are not part of REG_FLOW and therefore have no
    entry in reg_engine.PROMPT_DEFAULTS. `_ask_step` below uses the new 2-arg
    `reg_engine.prompt(step_key, participant_type)` (engine-computed default) for every real
    REG_FLOW step instead; this shim is the SAME override-resolution algorithm, just with the
    default passed in rather than computed internally — same reasoning as before Phase 21."""
    if _is_party_track(participant_type):
        override = await get_setting(f"reg_prompt_{step_key}__party")
        if override:
            return override
    return await get_setting(f"reg_prompt_{step_key}") or default


async def _payment_price_block(city_code: str | None = None, participant_type: str | None = None) -> str:
    """Price list prepended to the payment-date question so the user sees the cost(s)
    while picking a plan date (prices otherwise appear only post-approval, in
    handlers.payment). Empty when the payment module is off or no options are set.
    Informational only — tariff selection still happens after approval."""
    if await get_setting_typed_for_city("payment_enabled", city_code) != "on":
        return ""
    from handlers.payment import _parse_options, _as_lines  # local import avoids circular import
    options = _parse_options(_as_lines(await get_setting_typed_for_city("payment_options", city_code)))
    if participant_type is not None:
        options = [
            (label, price, tracks)
            for label, price, tracks in options
            if tracks is None or participant_type in tracks
        ]
    if not options:
        return ""
    lines = []
    for label, price, _tracks in options:
        price_txt = f"{price} ₽" if price > 0 else "бесплатно"
        lines.append(f"• {html.escape(label)} — {price_txt}")
    return "💳 <b>Стоимость участия:</b>\n" + "\n".join(lines) + "\n\n"


# Лимит текста одного сообщения в Telegram Bot API. Всё, что длиннее, отвергается
# с 400 — а раздутый summary регистрации (находка #1) как раз может его перебить.
_TG_TEXT_LIMIT = 4096
_TRUNC_SUFFIX = "\n\n… (сообщение сокращено)"


async def _safe_answer(message: types.Message, text: str, **kwargs):
    """Отправить текст так, чтобы отправка НИКОГДА не подняла исключение.

    Две причины существования (ночное ревью, находки #1 и #2):

    1. HTML-фолбэк. main.py ставит глобальный parse_mode=HTML, поэтому любой текст,
       собранный из введённых менеджером настроек (reg_prompt_*, event_name), может не
       пройти разбор entities. Повторяем ту же отправку без разметки: делегат увидит
       текст, пусть и без форматирования, — это лучше, чем не увидеть ничего.
    2. Код ПОСЛЕ отправки обязан выполниться. В _ask_step/_advance сразу за отправкой идёт
       state.set_state(...). Исключение из answer() прерывало функцию до перехода, а
       глобальный @dp.errors() (main.py) его молча глотал — делегат оставался заперт на
       прежнем шаге, без вопроса и без ошибки. Поэтому хелпер возвращает None вместо того,
       чтобы падать, и порядок «спросил → перешёл» сохраняется без перестановки строк.

    Слишком длинный текст режется ДО первой отправки: ретрай без разметки её не спас бы
    (лимит не про HTML), а усечённый summary + клавиатура подтверждения лучше вечного клина.

    Phase 27 (27-05, LANG-02): единственная точка врезки перевода делегатской анкеты чата —
    ниже, ДО обрезки/фолбэка (T-27-05-02: HTML-фолбэк обязан покрывать и переведённый текст,
    поэтому врезка идёт раньше него, не в обход). `lang == "ru"` (модуль выключен или делегат
    на русском) -> `reg_i18n.tr_text`/`tr_kb` отдают ТЕ ЖЕ объекты текста/разметки (`is`, не
    копия) — `test_registration_send_guard_260816.py` сверяет это напрямую, golden-снимки
    текстов бота эту фазу не видят вовсе.
    """
    lang, tr_map = await reg_i18n.ctx_for(message)
    text = reg_i18n.tr_text(text, lang, tr_map)
    if "reply_markup" in kwargs and kwargs["reply_markup"] is not None:
        kwargs["reply_markup"] = reg_i18n.tr_kb(kwargs["reply_markup"], lang, tr_map)
    if text is not None and len(text) > _TG_TEXT_LIMIT:
        logger.warning(
            f"Message to {getattr(getattr(message, 'chat', None), 'id', '?')} truncated: "
            f"{len(text)} > {_TG_TEXT_LIMIT}"
        )
        text = text[: _TG_TEXT_LIMIT - len(_TRUNC_SUFFIX)] + _TRUNC_SUFFIX
    try:
        return await message.answer(text, **kwargs)
    except Exception as e:
        logger.warning(
            f"answer() to {getattr(getattr(message, 'chat', None), 'id', '?')} failed "
            f"({e}) — retrying without parse_mode"
        )
    plain = dict(kwargs)
    plain["parse_mode"] = None
    try:
        return await message.answer(text, **plain)
    except Exception as e:
        logger.error(
            f"answer() to {getattr(getattr(message, 'chat', None), 'id', '?')} failed twice: {e}"
        )
        return None


async def _stamp_reg_step(step_key: str, message: types.Message, state: FSMContext, data: dict) -> None:
    """Dropout analytics + quick k4y: stamp the question about to be shown AND snapshot the
    already-answered fields (FSM data minus internal `_`-prefixed bookkeeping keys) so the
    «Незавершённые» sheet tab can show what the delegate has filled in so far. message.chat.id
    == the user's id in private chats (holds for both Message and callback.message). Fail-soft:
    any serialization error is logged and never blocks the question from being asked.

    Phase 07.3 (04): extracted verbatim from _ask_step's head so _ask_step_or_recall's recall
    screen can stamp the same way -- otherwise «Незавершённые» would lose track of where a
    returning delegate stopped.

    Phase 21 (21-09, D-21/Pattern 3): ALSO stamps the same step into the shared reg_drafts row
    (own try/except -- a reg_started failure must never skip the draft write or vice versa) and
    bumps the draft's activity heartbeat, so a delegate answering right now in the bot never
    looks abandoned to the dropout-nudge scan (mirrors what the Mini App side of D-21 does on
    every PATCH). `_draft_version` in FSM state is refreshed with the version THIS write
    produced -- otherwise the next _sync_draft_in would see the bot's own no-op step-stamp as a
    "foreign" change and (harmlessly, but wastefully) re-merge it."""
    try:
        snapshot = {k: v for k, v in data.items() if not k.startswith("_")}
        partial_json = json.dumps(snapshot, ensure_ascii=False, default=str)
        await set_reg_step(message.chat.id, step_key, partial_json)
    except Exception as e:
        logger.error(f"set_reg_step failed for {message.chat.id} @ {step_key}: {e}")
    try:
        kind = data.get("_draft_kind") or "new"
        ver = await upsert_reg_draft(
            message.chat.id, kind=kind, participant_type=data.get("participant_type"),
            event_city=data.get("event_city"), step=step_key, source="bot",
        )
        await touch_reg_draft_activity(message.chat.id)
        await state.update_data(_draft_version=ver)
    except Exception as e:
        logger.error(f"reg_draft step-stamp failed for {message.chat.id} @ {step_key}: {e}")


async def _recall_display(step_key: str, value, lang: str = "ru", tr_map: dict | None = None, city_code: str | None = None) -> str:
    """Human-readable rendering of a prior answer for the recall screen. Booleans (Python
    True/False, or SQLite's int 0/1 -- aiosqlite returns is_ambassador_candidate as an int,
    not a bool, since SQLite has no native boolean type) render as «Да»/«Нет»; everything else
    is str()'d. The result is HTML-escaped here (not by the caller) -- the value came out of
    the users row and is about to land inside an HTML message (T-073-04-02).

    UAT-фикс (стенд, lang=en): `lang`/`tr_map` — НЕОБЯЗАТЕЛЬНЫЕ (дефолт "ru" не меняет
    поведение). Bool/int-ветка — «Да»/«Нет» СИНТЕЗИРОВАНЫ кодом (не свободный ввод делегата,
    гарантия — сам isinstance-гейт), переводятся напрямую через tr_text (ярус A). Строковая
    ветка — канон закрытого варианта шага (`reg_i18n.display_value_for_step`, тот же контур,
    что у `_build_summary`); свободный ввод (шаг без опций) остаётся как есть."""
    if isinstance(value, bool) or (isinstance(value, int) and value in (0, 1)):
        text = "Да" if value else "Нет"
        return html.escape(reg_i18n.tr_text(text, lang, tr_map or {}))
    # Phase 30 (30-04, A2-05): repeatable-колонка (mini_portfolio) — прошлый ответ мог
    # сохраниться уже JSON-списком блоков (delegate использовал repeatable-контрол в прошлом
    # сезоне); показываем ТУ ЖЕ человекочитаемую строку, что лист/карточка заявки, а не сырой
    # `[{"title": ...}]` в экране «Прошлый ответ … Оставить/Изменить».
    if step_type_v2(step_key) == "repeatable":
        text = repeatable_display(parse_repeatable(value))
        return html.escape(text)
    text = await reg_i18n.display_value_for_step(step_key, str(value), lang, tr_map or {}, city_code)
    return html.escape(text)


async def _ask_step(step_key: str, message: types.Message, state: FSMContext, step: int, total: int):
    # Phase 5 (D-05): resolve the track once, same as _get_enabled_steps, and pass it to
    # every prompt() call below so party-track wording overrides resolve correctly.
    # Phase 21 (21-01, FORM-SYNC-01): текст вопроса теперь идёт из reg_engine.prompt() (общая
    # точка правды с Mini App) — эта функция оставляет себе только клавиатуру и set_state.
    data = await state.get_data()
    participant_type = data.get("participant_type") or "full"
    city_code = data.get("event_city")
    await _stamp_reg_step(step_key, message, state, data)
    p = await _progress(step, total)
    # Phase 30 (30-06, A2-01/03/04/05): диспетчер типов новой анкеты — деградация решает, вести
    # ли шаг через шов reg_types_*.py; сами ветки живут там (CHAT_PROJECTION), не здесь.
    v2_flags = await form_v2_flags(city_code)
    from handlers.reg import reg_types_composite  # ленивый шов (цикл импортов)
    if await reg_types_composite.maybe_show_recap(
        step_key, message, state, data, step, total, participant_type, city_code, v2_flags,
    ):
        return
    v2_kind = degrade_kind(step_type_v2(step_key), v2_flags)
    if v2_kind == "lookup":
        from handlers.reg import reg_types_lookup  # ленивый шов (цикл импортов)
        await reg_types_lookup.ask_step(step_key, message, state, p, participant_type, city_code, v2_flags)
        return
    if v2_kind == "repeatable":
        from handlers.reg import reg_types_repeatable  # ленивый шов (цикл импортов)
        await reg_types_repeatable.ask_step(step_key, message, state, p, participant_type, city_code)
        return
    if step_key == "age":
        await _safe_answer(message, f"{p}{await prompt('age', participant_type, city_code)}", reply_markup=get_cancel_kb())
        await state.set_state(Registration.age)
    elif step_key == "email":
        await _safe_answer(message, f"{p}{await prompt('email', participant_type, city_code)}", reply_markup=get_cancel_kb())
        await state.set_state(Registration.email)
    elif step_key == "phone":
        hint = await help_text("phone", participant_type, city_code, surface="chat")
        hint_line = f"\n\n{hint}" if hint else ""
        await _safe_answer(
            message, f"{p}{await prompt('phone', participant_type, city_code)}{hint_line}",
            reply_markup=get_phone_kb(),
        )
        await state.set_state(Registration.phone)
    elif step_key == "vk":
        await _safe_answer(message,
            f"{p}{await prompt('vk', participant_type, city_code)}",
            reply_markup=get_cancel_kb(),
        )
        await state.set_state(Registration.vk)
    elif step_key == "city":
        opt_key, default = SELECT_CONFIG["city"]
        options = await _get_options(opt_key, default, city_code)
        await _safe_answer(message,
            f"{p}{await prompt('city', participant_type, city_code)}",
            reply_markup=_reply_kb(options, add_other=True),
        )
        await state.set_state(Registration.city)
    elif step_key == "source":
        await _safe_answer(message, f"{p}{await prompt('source', participant_type, city_code)}", reply_markup=await get_source_kb(city_code))
        await state.set_state(Registration.source)
    elif step_key == "local_committee":
        await _safe_answer(message, f"{p}{await prompt('local_committee', participant_type, city_code)}", reply_markup=get_local_committee_kb(await engine_options("local_committee")))
        await state.set_state(Registration.local_committee)
    elif step_key == "position":
        await _safe_answer(message, f"{p}{await prompt('position', participant_type, city_code)}", reply_markup=get_position_kb(await engine_options("position")))
        await state.set_state(Registration.position)
    elif step_key == "education_status":  # Phase 28 (28-01, R-A3): реестровый список, пусто = прежние три (D-06)
        await _safe_answer(message, f"{p}{await prompt('education_status', participant_type, city_code)}", reply_markup=get_education_status_kb(await engine_options("education_status", city_code)))
        await state.set_state(Registration.education_status)
    elif step_key == "university":
        # Mode toggle (reg_university_mode): "list" = pick from база вузов, "text" = free input.
        mode = await get_setting_typed("reg_university_mode")  # REG-02: registry-backed
        if mode == "text":
            await _safe_answer(message, f"{p}{await prompt('university', participant_type, city_code)}", reply_markup=get_skip_kb())
        else:
            options = await engine_options("university", city_code)
            # Список не задан: чужие (питерские) вузы не подставляем — свободный ввод.
            kb = _reply_kb(options, add_other=True) if options else get_skip_kb()
            await _safe_answer(message, f"{p}{await prompt('university', participant_type, city_code)}", reply_markup=kb)
        await state.set_state(Registration.university)
    elif step_key == "course":
        await _safe_answer(message, f"{p}{await prompt('course', participant_type, city_code)}", reply_markup=get_course_kb())
        await state.set_state(Registration.course)
    elif step_key == "specialty":
        await _safe_answer(message, f"{p}{await prompt('specialty', participant_type, city_code)}", reply_markup=get_skip_kb())
        await state.set_state(Registration.specialty)
    elif step_key == "work_status":
        await _safe_answer(message, f"{p}{await prompt('work_status', participant_type, city_code)}", reply_markup=get_yes_no_kb())
        await state.set_state(Registration.work_status)
    elif step_key == "work_sphere":
        await _safe_answer(message, f"{p}{await prompt('work_sphere', participant_type, city_code)}", reply_markup=get_skip_kb())
        await state.set_state(Registration.work_sphere)
    elif step_key == "missing_skills":
        await _safe_answer(message, f"{p}{await prompt('missing_skills', participant_type, city_code)}", reply_markup=get_skip_kb())
        await state.set_state(Registration.missing_skills)
    elif step_key == "expectations":
        await _safe_answer(message,
            f"{p}{await prompt('expectations', participant_type, city_code)}",
            reply_markup=get_skip_kb(),
        )
        await state.set_state(Registration.expectations)
    elif step_key == "informal_day":
        await _safe_answer(message,
            f"{p}{await prompt('informal_day', participant_type, city_code)}",
            reply_markup=get_informal_day_kb(),
        )
        await state.set_state(Registration.informal_day)
    elif step_key == "attendance_format":
        await _safe_answer(message, f"{p}{await prompt('attendance_format', participant_type, city_code)}", reply_markup=get_attendance_format_kb())
        await state.set_state(Registration.attendance_format)
    elif step_key == "comments":
        await _safe_answer(message, f"{p}{await prompt('comments', participant_type, city_code)}", reply_markup=get_skip_kb())
        await state.set_state(Registration.comments)
    elif step_key == "department":
        await _safe_answer(message, f"{p}{await prompt('department', participant_type, city_code)}", reply_markup=get_department_kb(await engine_options("department")))
        await state.set_state(Registration.department)
    elif step_key == "aiesec_role":
        await _safe_answer(message, f"{p}{await prompt('aiesec_role', participant_type, city_code)}", reply_markup=get_aiesec_role_kb(await engine_options("aiesec_role")))
        await state.set_state(Registration.aiesec_role)
    elif step_key == "needs_certificate":
        await _safe_answer(message, f"{p}{await prompt('needs_certificate', participant_type, city_code)}", reply_markup=get_yes_no_kb())
        await state.set_state(Registration.needs_certificate)
    elif step_key == "alumni_status":
        await _safe_answer(message,
            f"{p}{await prompt('alumni_status', participant_type, city_code)}",
            reply_markup=_reply_kb(ALUMNI_STATUS_OPTIONS),
        )
        await state.set_state(Registration.alumni_status)
    elif step_key == "english_level":
        await _safe_answer(message, f"{p}{await prompt('english_level', participant_type, city_code)}", reply_markup=get_english_level_kb(await engine_options("english_level")))
        await state.set_state(Registration.english_level)
    elif step_key == "allergies":
        await _safe_answer(message, f"{p}{await prompt('allergies', participant_type, city_code)}", reply_markup=get_skip_kb())
        await state.set_state(Registration.allergies)
    elif step_key == "food_pref":
        await _safe_answer(message, f"{p}{await prompt('food_pref', participant_type, city_code)}", reply_markup=get_skip_kb())
        await state.set_state(Registration.food_pref)
    elif step_key == "arrival":
        await _safe_answer(message, f"{p}{await prompt('arrival', participant_type, city_code)}", reply_markup=get_arrival_kb())
        await state.set_state(Registration.arrival)
    elif step_key == "housing":
        await _safe_answer(message, f"{p}{await prompt('housing', participant_type, city_code)}", reply_markup=get_housing_kb(await engine_options("housing")))
        await state.set_state(Registration.housing)
    elif step_key == "bed_sharing":
        await _safe_answer(message,
            f"{p}{await prompt('bed_sharing', participant_type, city_code)}",
            reply_markup=_reply_kb(BED_SHARING_OPTIONS),
        )
        await state.set_state(Registration.bed_sharing)
    elif step_key == "bed_partner":
        await _safe_answer(message,
            f"{p}{await prompt('bed_partner', participant_type, city_code)}",
            reply_markup=get_skip_kb(),
        )
        await state.set_state(Registration.bed_partner)
    elif step_key == "transport":
        await _safe_answer(message,
            f"{p}{await prompt('transport', participant_type, city_code)}",
            reply_markup=_reply_kb(await engine_options("transport")),
        )
        await state.set_state(Registration.transport)
    elif step_key == "payment_plan_date":
        # Deadline is pulled live from the payment_deadline setting (stored «ДД.ММ.ГГГГ ЧЧ:ММ»,
        # show just the date) — reg_engine.prompt() computes the same {dl_note} text; {deadline}
        # substitution below is only for an admin override that embeds the literal placeholder.
        deadline = await get_setting_typed_for_city("payment_deadline", city_code)
        if hasattr(deadline, "strftime"):
            dl_date = deadline.strftime("%d.%m.%Y")
        elif deadline:
            dl_date = str(deadline).split()[0]
        else:
            dl_date = ""
        prompt_text = (await prompt('payment_plan_date', participant_type, city_code)).replace("{deadline}", dl_date)
        price_block = await _payment_price_block(city_code, participant_type or "full")  # show tariff prices before asking the date
        await _safe_answer(message, f"{p}{price_block}{prompt_text}", reply_markup=get_cancel_kb())
        await state.update_data(_current_date_step="payment_plan_date")
        await state.set_state(Registration.date_input)
    elif step_key == "cc_shop":
        await _safe_answer(message, f"{p}{await prompt('cc_shop', participant_type, city_code)}", reply_markup=get_skip_kb())
        await state.set_state(Registration.cc_shop)
    elif step_key == "exp_organizers":
        await _safe_answer(message, f"{p}{await prompt('exp_organizers', participant_type, city_code)}", reply_markup=get_skip_kb())
        await state.set_state(Registration.exp_organizers)
    elif step_key == "exp_content":
        await _safe_answer(message, f"{p}{await prompt('exp_content', participant_type, city_code)}", reply_markup=get_skip_kb())
        await state.set_state(Registration.exp_content)
    elif step_key == "volunteer":
        await _safe_answer(message, f"{p}{await prompt('volunteer', participant_type, city_code)}", reply_markup=get_yes_no_kb())
        await state.set_state(Registration.volunteer)
    elif step_key == "resume":
        if await resume_mode(city_code) == "fork":
            # Phase 28 (28-05, SU-04, A-03 CONTEXT): развилка резюме — экран решает шов
            # reg_resume_fork, лениво (тот же приём цикла импортов, что reg_extra_steps выше:
            # reg_resume_fork импортирует router/_advance/_safe_answer из ЭТОГО модуля, поэтому
            # top-level импорт здесь замкнул бы цикл до того, как эти имена определены).
            from handlers.reg import reg_resume_fork  # ленивый шов (цикл импортов)
            await reg_resume_fork.ask_fork(message, state, p, participant_type, city_code)
        else:
            # Резюме обязательно (Таня п.2): без «Пропустить». Убираем reply-клаву целиком —
            # ответ = файл (PDF/DOCX) или текст, иначе шаг переспрашивает.
            await _safe_answer(message,
                f"{p}{await prompt('resume', participant_type, city_code)}",
                reply_markup=ReplyKeyboardRemove(),
            )
            await state.set_state(Registration.resume)
    elif REG_STEP_TYPES.get(step_key) == "date":
        # Phase 4 (MOD-02): generic date-type step — one handler validates ДД.ММ.ГГГГ.
        await _safe_answer(message, f"{p}{await prompt(step_key, participant_type, city_code)}", reply_markup=get_cancel_kb())
        await state.update_data(_current_date_step=step_key)
        await state.set_state(Registration.date_input)
    elif REG_STEP_TYPES.get(step_key) == "select":
        # Configurable single-select (study_field etc.) — options from settings.
        opt_key, default = SELECT_CONFIG.get(step_key, (f"{step_key}_options", []))
        options = await _get_options(opt_key, default, city_code)
        await _safe_answer(message, f"{p}{await prompt(step_key, participant_type, city_code)}", reply_markup=_reply_kb(options, add_other=True))
        await state.update_data(_current_select_step=step_key)
        await state.set_state(Registration.select_input)
    elif REG_STEP_TYPES.get(step_key) == "multi":
        # Configurable multi-select via inline toggle keyboard.
        opt_key, default = MULTI_CONFIG.get(step_key, (f"{step_key}_options", []))
        options = await _get_options(opt_key, default, city_code)
        await state.update_data(_current_multi_step=step_key, **{f"_multi_{step_key}": []})
        # Приёмка 17.09 (находка 3): та же подсказка «сколько нужно выбрать», что видит
        # делегат в приложении (`step_spec()` дописывает её в `spec.help`) — до этой правки
        # чат не показывал минимум/максимум мультивыбора вовсе, узнать его можно было только
        # ошибкой после «Готово».
        hint = await multi_requirement_hint(step_key, city_code)
        hint_line = f"\n\n{hint}" if hint else ""
        await _safe_answer(message,
            f"{p}{await prompt(step_key, participant_type, city_code)}{hint_line}",
            reply_markup=_multi_kb(step_key, options, set()),
        )
        await state.set_state(Registration.multi_input)
    elif step_key == "ambassador":
        await _safe_answer(message,
            f"{p}{await prompt('ambassador', participant_type, city_code)}",
            reply_markup=_reply_kb(AMBASSADOR_OPTIONS),
        )
        await state.set_state(Registration.ambassador)
    elif step_key.startswith("consent:"):
        # Phase 4 (MOD-03, D-03/D-04): one consent per step, PDF attached if configured.
        consent_key = step_key.split(":", 1)[1]
        label = next(
            (lbl for lbl, k in await _consent_entries(city_code) if k == consent_key), consent_key
        )
        pdf_file_id, button_key = await consent_attachment(consent_key, city_code)
        # Ссылки на документы уже в приветственном сообщении — показываем короткий вопрос.
        # Квик 260917-en (живая проверка 17.09, находка «б»): caption по умолчанию (без
        # менеджерского override reg_prompt_consent_{key}) — НАЗВАНИЕ документа (label), не
        # юридический текст, стоит перевести. tr_map={} намеренно пустая: работает ТОЛЬКО
        # ярус A (точный рукописный литерал) — машинный перевод (легальный override) сюда не
        # подключается ни при каких условиях, LANG-09 не нарушается.
        prompt_text = await _prompt(f'consent_{consent_key}', label, participant_type)
        lang, _tr_map = await reg_i18n.ctx_for(message)
        caption = html.escape(reg_i18n.tr_text(prompt_text, lang, {}))
        btn_text = await get_setting_typed_for_city("consent_button_text", city_code) or "Согласен(-на)"
        # Квик 260917-en (приёмка 17.09): кнопка — не юридический текст согласия (caption/PDF
        # выше остаются НЕпереведёнными, LANG-09), переводим только её через reg_i18n (ярус A
        # содержит «Согласен(-на)» → «I agree»; ручная правка менеджера через «🌐 Английские
        # тексты» → «📄 Согласия» тоже сработает — tr_text проверяет tr_map после яруса A).
        btn_text = await reg_i18n.tr_for(message, btn_text)
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=btn_text, callback_data=f"consent_accept:{button_key}")
        ]])
        if pdf_file_id:
            try:
                await message.answer_document(pdf_file_id, caption=caption, reply_markup=kb, parse_mode="HTML")
            except Exception:
                await message.answer_document(pdf_file_id, caption=caption, reply_markup=kb, parse_mode=None)
        else:
            try:
                await message.answer(caption, reply_markup=kb, parse_mode="HTML")
            except Exception:
                await message.answer(caption, reply_markup=kb, parse_mode=None)
        await state.update_data(_consent_key=consent_key)
        await state.set_state(Registration.consent_pending)
    else:
        # Phase 28 (28-02, SU-01/SU-04): общий хвост — шаг без собственной ветки выше
        # (стек/опыт/готовность уже покрыты generic select/multi, остаются пять новых
        # шагов резюме-развилки и кейс-чемпионата) уходит в шов вместо того, чтобы молча
        # замереть без вопроса и без state.set_state(...).
        from handlers.reg import reg_extra_steps  # ленивый шов (цикл импортов), приём admin_sections
        await reg_extra_steps.ask_step(step_key, message, state, p, participant_type, city_code)


def _cols_list(cols: str | list[str] | tuple | None) -> list[str]:
    """Quick 260910-wb6: `_sync_draft_in`/`_sync_draft_out` принимают либо одну колонку
    (совместимость с существующим вызовом `answered_col="full_name"`, строка 1586, ломать
    нельзя), либо набор колонок шага (`reg_engine.columns_for_step`, шаг «resume» -> три
    колонки сразу). Нормализация в одном месте, а не в обеих функциях по отдельности."""
    if not cols:
        return []
    if isinstance(cols, str):
        return [cols]
    return list(cols)


async def _sync_draft_in(state: FSMContext, telegram_id: int, message: types.Message,
                          just_answered: str | list[str] | None = None) -> dict:
    """Phase 21 (21-09, Pattern 3/D-19): перед выбором следующего шага — подмешать в FSM
    data чужие правки (Mini App), не теряя то, на что делегат ТОЛЬКО ЧТО ответил в чате
    (`just_answered` исключается из подмешивания; его собственная версия станет новее следующим
    _sync_draft_out). Fail-soft: сбой чтения черновика оставляет FSM data как есть — синхрон
    просто пропускается на этот шаг, вопрос всё равно будет задан вызывающим.

    Quick 260910-wb6: `just_answered` — строка ИЛИ набор колонок шага (`columns_for_step`).
    Пропустить нужно ВСЕ колонки шага, а не одну — иначе свежий `resume_file_id`, только что
    отданный в `_sync_draft_out` НИЖЕ по `_advance`, тут же был бы затёрт старым значением из
    черновика на следующем шаге (порядок вызовов в `_advance` — сперва этот хелпер).

    ПОРЯДОК ВЫЗОВА в _advance ниже — этот хелпер ПЕРЕД _sync_draft_out (не как в наброске
    RESEARCH Pattern 3): если сперва писать бот-ответ, `updated_by` в БД тут же станет 'bot' и
    эта функция никогда не увидит 'miniapp' — «подхватили из приложения» не сообщится НИ РАЗУ,
    даже когда подмешивание реально произошло. Сперва читаем/мержим (видим 'miniapp', если он
    там есть), потом бот пишет свой ответ поверх."""
    data = await state.get_data()
    skip_cols = set(_cols_list(just_answered))
    try:
        draft = await get_reg_draft(telegram_id)
    except Exception as e:
        logger.error(f"_sync_draft_in read failed for {telegram_id}: {e}")
        return data
    if draft and draft["version"] > data.get("_draft_version", -1):
        for col, val in draft["answers"].items():
            if col in skip_cols:
                continue
            data[col] = val
        data["_draft_version"] = draft["version"]
        await state.set_data(data)
        if draft["updated_by"] == "miniapp":
            try:
                await _safe_answer(message, await get_setting_typed("reg_sync_from_app_text"))
            except Exception as e:
                logger.error(f"reg_sync_from_app_text send failed for {telegram_id}: {e}")
    return data


async def _sync_draft_out(telegram_id: int, state: FSMContext, data: dict, step_key: str | None,
                           answered_col: str | list[str] | None = None) -> None:
    """Phase 21 (21-09, Pattern 3): пишет только что данный в чате ответ (и текущий шаг) в
    общий reg_drafts, чтобы Mini App видел прогресс бота в реальном времени. Fail-soft — тот же
    посыл, что и у _stamp_reg_step: любая ошибка логируется и НЕ блокирует переход к следующему
    вопросу.

    Quick 260910-wb6: `answered_col` — строка (совместимость с `_after_full_name`, строка 1586)
    ИЛИ набор колонок шага (`columns_for_step`) — прод-баг с 05.09: резюме файлом писало в
    черновик только `resume_text` (одну колонку шага), `resume_file_id`/`resume_file_name`
    терялись насовсем (жили только в FSM, финал читает черновик). Патч теперь собирается по
    ВСЕМ колонкам набора.

    Quick 260904-3vm (эстафета): сознательно НЕ передаёт `active_surface` — единственный путь
    бота к записи ответа теперь проходит через `handlers/reg/reg_handoff.py::RegHandoffGuard`
    (апдейт, дошедший до этой функции, уже прошёл гвард, т.е. владение и так у бота). Безусловный
    штамп 'bot' на КАЖДОМ ходе означал бы тихую кражу анкеты у приложения любым апдейтом,
    проскочившим мимо гварда — ровно ту беззвучную смену владельца, которую эстафета убирает."""
    try:
        kind = data.get("_draft_kind") or "new"
        cols = _cols_list(answered_col)
        patch = {col: data.get(col) for col in cols} if cols else None
        meta_patch = {}
        if data.get("referrer_id"):
            meta_patch["referrer_id"] = data.get("referrer_id")
        if data.get("source"):
            meta_patch["source"] = data.get("source")
        ver = await upsert_reg_draft(
            telegram_id, kind=kind, participant_type=data.get("participant_type"),
            event_city=data.get("event_city"), step=step_key, patch=patch,
            meta_patch=meta_patch or None, source="bot",
        )
        await state.update_data(_draft_version=ver)
    except Exception as e:
        logger.error(f"_sync_draft_out failed for {telegram_id} @ {step_key}: {e}")


from services.registration.reg_flow_emit import reg_flow_emit


async def _advance(after_step: str, message: types.Message, state: FSMContext, bot: Bot):
    # Perf (замер 260917): один ответ делегата в чате открывал 60-75 SQLite-соединений —
    # `_get_enabled_steps` (51 REG_FLOW-ключ) + `_ask_step_or_recall`/`_ask_step` (form_v2_flags,
    # prompt(), опции) читают bot_settings по одному ключу за раз. Ни один вызов ниже не
    # порождает asyncio.create_task/ensure_future (проверено грепом по всему подграфу
    # reg_flow/reg_steps/reg_extra_steps/reg_types_*/reg_resume_fork) — снимок безопасно
    # накрывает весь рендер следующего вопроса, включая сами Telegram-отправки внутри
    # `_ask_step` (снимок — просто ContextVar с dict, не блокировка и не соединение, держать
    # его открытым поперёк сетевого awaits настройками не рискует ничем, кроме их свежести на
    # доли секунды одного и того же рендера).
    async with settings_snapshot():
        return await _advance_impl(after_step, message, state, bot)


async def _advance_impl(after_step: str, message: types.Message, state: FSMContext, bot: Bot):
    # message.chat.id == the user's id in private chats — same idiom _stamp_reg_step uses
    # (and the ONLY attribute _advance's existing test doubles guarantee, see
    # tests/test_registration_send_guard_260816.py::_FakeMessage's docstring).
    telegram_id = message.chat.id
    # Quick 260910-wb6: колонки-компаньоны шага (резюме -> все три колонки резюме разом, не
    # только `STEP_TO_COLUMN[after_step]`) — см. докстринг `reg_engine.columns_for_step`.
    cols = columns_for_step(after_step)
    # Phase 21 (21-09): подмешать чужие правки ПЕРЕД тем, как посчитать enabled_steps (иначе
    # условные шаги посчитаются по устаревшим данным) и ПЕРЕД тем, как бот запишет свой
    # собственный ответ (см. докстринг _sync_draft_in — порядок load-bearing).
    data = await _sync_draft_in(state, telegram_id, message, just_answered=cols)
    enabled = await _get_enabled_steps(data)

    try:
        idx = enabled.index(after_step)
        next_idx = idx + 1
    except ValueError:
        # WR-01: the just-answered step is no longer in the enabled list (a question was
        # toggled off mid-flow, or a conditional removed it). Finalize instead of bouncing
        # the user back to step 0 — a silent restart is the wrong failure mode.
        next_idx = len(enabled)
    # Приёмка 09.10: на сводке черновик получает маркер «всё отвечено», как в приложении —
    # иначе «Продолжить» после /start переспрашивал последний шаг (резюме — заново файлом).
    done = next_idx >= len(enabled)
    await _sync_draft_out(telegram_id, state, data, reg_engine.STEP_DONE if done else after_step, answered_col=cols)
    if data.get("_draft_kind") != "edit":
        await reg_flow_emit(
            telegram_id, "stepped", channel="telegram",
            step="save", screen="registration", entry_type="accepted_step",
            city=data.get("event_city"),
        )

    if next_idx < len(enabled):
        # Номер шага — его позиция в актуальном списке, тот же счёт, что «Продолжить с шага N
        # из M» (reg_resume). Бегущий «+1 за ответ» врал после развилки резюме и «Исправить».
        step = next_idx + 1
        total = len(enabled)
        await state.update_data(_reg_step=step, _reg_total=total)
        await _ask_step_or_recall(enabled[next_idx], message, state, step, total)
    else:
        from handlers.reg.reg_summary import show_summary  # общая с «Продолжить» (reg_resume)
        await show_summary(message, state, data)


async def _ask_step_or_recall(step_key: str, message: types.Message, state: FSMContext, step: int, total: int):
    """Phase 07.3 (04, RET-02): the single seam in front of all 4 _ask_step call sites
    (RESEARCH Pattern 1). A returning delegate's non-empty prior answer for a recallable step
    is shown as a «Прошлый ответ ... Оставить/Изменить» screen instead of asking the question
    again; a newcomer (no _prior_answers), a step with no prior value, or an empty prior value
    all fall straight through to the real _ask_step, byte-for-byte unchanged.

    Phase 21 (21-01, FORM-SYNC-01): the "which steps are recallable, is this value empty" rule
    now lives ONLY in reg_engine.prior_answers_for/has_prior_resume — this handler no longer
    keeps its own copy of that membership + empty-value check."""
    data = await state.get_data()
    raw_prior = data.get("_prior_answers") or {}
    if raw_prior and step_key == "resume":
        # Task 2 / Pitfall 3: resume gets its OWN carve-out, checked before the generic
        # prior_answers_for lookup (resume is deliberately excluded from that dict) -- a raw
        # file_id/URL is meaningless to a human, so this screen never shows the prior value,
        # only the fact that one exists (T-073-04-02).
        if has_prior_resume(raw_prior):
            await _stamp_reg_step(step_key, message, state, data)
            p = await _progress(step, total)
            # Phase 17.1 (17.1-02): текст развилки — из реестра (recall_resume_prompt_text);
            # префикс прогресса по-прежнему приклеивает бот.
            text = f"{p}{await get_setting_typed('recall_resume_prompt_text')}"
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="📎 Оставить прошлое резюме", callback_data="recall_keep:resume"),
                InlineKeyboardButton(text="📤 Загрузить новое", callback_data="recall_change:resume"),
            ]])
            await _safe_answer(message, text, reply_markup=kb)
            await state.update_data(_recall_step=step_key, _reg_step=step, _reg_total=total)
            await state.set_state(Registration.recall_pending)
            return
    prior = prior_answers_for(raw_prior)
    if step_key in prior:
        await _show_recall_screen(step_key, prior[step_key], message, state, data, step, total)
        return
    await _ask_step(step_key, message, state, step, total)


async def _show_recall_screen(step_key: str, value, message: types.Message, state: FSMContext,
                              data: dict, step: int, total: int):
    """Экран «Прошлый ответ … ✅ Оставить / ✏️ Изменить» для одного шага. Вынесен из
    _ask_step_or_recall (UAT 19.08), чтобы тот же экран показывать и для ФИО, которое
    спрашивается вне движка шагов (_ask_full_name). step=0 -> без префикса прогресса.

    UAT-фикс (стенд, lang=en): `label`/`display` переводятся тем же контуром, что и сводка
    (`_build_summary`) — `label` (REG_LABELS, уже в корпусе) через `tr_text`, `display`
    (закрытый вариант шага) через `reg_i18n.display_value_for_step`. Сам шаблон
    `recall_generic_prompt_text` НЕ переводится (группа реестра "event" вне DELEGATE_GROUPS,
    27-CONTEXT.md «вне объёма v1») — намеренно частичный перевод экрана, не расширение границы."""
    await _stamp_reg_step(step_key, message, state, data)
    p = await _progress(step, total) if step else ""
    lang, tr_map = await reg_i18n.ctx_for(message)
    label = reg_i18n.tr_text(delegate_step_label(step_key), lang, tr_map)
    display = await _recall_display(step_key, value, lang, tr_map, data.get("event_city"))
    # Phase 17.1 (17.1-02): экран «прошлый ответ» — из реестра. Подстановка цепочкой
    # .replace, не .format: текст менеджера может содержать посторонние {}.
    tpl = await get_setting_typed_for_city("recall_generic_prompt_text", data.get("event_city"))
    text = p + tpl.replace("{label}", str(label)).replace("{display}", str(display))
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Оставить", callback_data=f"recall_keep:{step_key}"),
        InlineKeyboardButton(text="✏️ Изменить", callback_data=f"recall_change:{step_key}"),
    ]])
    await _safe_answer(message, text, reply_markup=kb, parse_mode="HTML")
    await state.update_data(_recall_step=step_key, _reg_step=step, _reg_total=total)
    await state.set_state(Registration.recall_pending)


@router.callback_query(F.data.startswith("recall_keep:"), Registration.recall_pending)
async def recall_keep(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    """T-073-04-01/Pitfall 2: add_user overwrites every non-COALESCE column unconditionally --
    "Оставить" MUST write the old value back into FSM data, or the delegate's confirmed answer
    is silently lost.

    Квик 260919-u7e (находка #2, регресс продолженного 14.09 фикса «Изменить», 33 подтверждённых
    потери резюме с 15.09): резюме раньше было ИСКЛЮЧЕНИЕМ из правила выше — комментарий
    объяснял это COALESCE в `add_user` (database/db.py), которое якобы подставляет старое
    значение само. Это верно ТОЛЬКО для возвращенца с уже существующей строкой `users`. У
    новичка, пришедшего сюда со сводки анкеты («Изменить»), строки `users` ещё нет вообще —
    COALESCE(NULL, NULL) остаётся NULL. А реальный источник финала — не FSM, а `reg_drafts`
    (`finalize_registration`/`claim_reg_draft`): `_advance` ниже зовёт `_sync_draft_out(
    answered_col=columns_for_step("resume"))`, чей патч собирается из `data.get(col)` — оставляя
    `data` пустой, "no-op" писал `{resume_file_id: None, resume_file_name: None, resume_text:
    None}` поверх уже сохранённого в черновике файла (`upsert_reg_draft`, `answers.update(
    clean_patch)`) — безвозвратно. Теперь резюме восстанавливается из `_prior_answers` тем же
    приёмом, что и любой другой шаг, просто по НАБОРУ колонок (`columns_for_step("resume")`),
    а не по одной. Возвращенца это не портит — если прежнего значения в `_prior_answers` нет
    под каким-то из ключей (например, `resume_file_name` никогда не жил в `users`), `data`
    остаётся как раньше по этому ключу, а `add_user`'s COALESCE по-прежнему подстрахует
    настоящего возвращенца."""
    step_key = callback.data.split(":", 1)[1]
    data = await state.get_data()
    # T-073-04-04: stale tap on a scrolled-up recall card -- same guard shape
    # process_consent_accept uses for the analogous consent-card problem.
    if not _consent_key_matches(step_key, data.get("_recall_step")):
        await callback.answer()
        return
    # Квик 260917-en (найдено tools/i18n_delegate_chat_audit.py): алерт «оставили прошлый
    # ответ» на экране «Прошлый ответ» уходил мимо перевода — той же кнопке «✅ Оставить»
    # уже сопоставлен перевод в i18n_ui_en.UI_EN, «Оставили» — отдельная словоформа.
    await callback.answer(await reg_i18n.tr_for(callback, "✅ Оставили"))
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    if step_key != "resume":
        column = STEP_TO_COLUMN[step_key]
        prior = data.get("_prior_answers") or {}
        value = prior.get(column)
        await state.update_data(**{column: value})
    else:
        prior = data.get("_prior_answers") or {}
        # Только ключи, реально присутствующие в снимке (не .get(col) с дефолтом None) --
        # так отсутствие, скажем, resume_file_name у ВОЗВРАЩЕНЦА (его нет в users вовсе) не
        # затирает то, что уже могло лежать в `data` этим же ключом.
        resume_updates = {col: prior[col] for col in columns_for_step("resume") if col in prior}
        if resume_updates:
            await state.update_data(**resume_updates)
    tap_message = callback.message.model_copy(update={"from_user": callback.from_user})
    if step_key == "full_name":
        # ФИО стоит ДО движка шагов: продолжаем так же, как process_full_name после ввода.
        await _after_full_name(tap_message, state, bot)
        return
    await _advance(step_key, tap_message, state, bot)


@router.callback_query(F.data.startswith("recall_change:"), Registration.recall_pending)
async def recall_change(callback: types.CallbackQuery, state: FSMContext):
    step_key = callback.data.split(":", 1)[1]
    data = await state.get_data()
    if not _consent_key_matches(step_key, data.get("_recall_step")):
        await callback.answer()
        return
    await callback.answer()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    tap_message = callback.message.model_copy(update={"from_user": callback.from_user})
    if step_key == "full_name":
        await _ask_full_name_plain(tap_message, state)  # прямой вопрос, без recall-экрана
        return
    # Direct call to the REAL _ask_step, never the wrapper -- routing this through
    # _ask_step_or_recall would show the recall screen again for the very step the delegate
    # just chose to change, looping forever.
    numbered = await _step_number(step_key, data)
    step_no, total = numbered if numbered else (data.get("_reg_step", 1), data.get("_reg_total", 1))
    await _ask_step(step_key, tap_message, state, step_no, total)


@router.message(Registration.recall_pending, ~F.text.startswith("/"), ~F.text.in_({"Отмена", "Cancel"}))
async def process_recall_ignore(message: types.Message):
    # Same shape as process_consent_ignore -- the recall screen is only advanced by a tap.
    await _safe_answer(message, "Нажми «✅ Оставить» или «✏️ Изменить».")  # Quick 260906: ярус A


# --- Helpers ---

def _extract_referrer_id(command_args: str | None, current_user_id: int) -> int | None:
    if not command_args:
        return None
    arg = command_args.strip()
    # CR-8: str.isdigit() accepts Unicode digits — some (²/①) crash int() with an unhandled
    # ValueError, others (fullwidth １２３) parse to a surprising value. Require plain ASCII
    # digits so only a normal Telegram id is accepted; anything else yields None, never a crash.
    if not (arg.isascii() and arg.isdigit()):
        return None
    referrer_id = int(arg)
    if referrer_id == current_user_id:
        return None
    return referrer_id


# Phase 21 (21-06): _parse_age moved to reg_engine.parse_age (aliased above, right after the
# reg_engine import block) — единая точка правды для validate_answer("age", ...) тоже.


def _consent_key_matches(tapped: str | None, active: str | None) -> bool:
    """CR-7: a consent tap is valid only for the currently-active consent step. A stale re-tap
    of an earlier card (scrolled up) has a key that no longer matches _consent_key → rejected."""
    return bool(active) and tapped == active


def _extract_source_tag(command_args: str | None) -> str | None:
    if not command_args:
        return None
    arg = command_args.strip()
    if arg.startswith("src_") and len(arg) > 4:
        return arg[4:]
    return None


# _is_party_track, SHORT_TRACK, _is_short_track moved to handlers/reg/reg_schema.py
# (13-02, REFAC-02); imported above. Deep-link parsing below is unaffected.


# Phase 7 `_resolve_track` (три шага: party-трек авторитетен -> глобальный/per-city
# `registration_mode == short` -> кандидат или "full") и закрытый словарь `_PARTY_TAG_MAP`
# переехали в domain/regform/engine.py (gap closure фазы 21) — тот же код обслуживает PATCH из Mini App.
# Старые имена сохранены: их зовут ~20 тестов и код ниже.
_resolve_track = resolve_track
_PARTY_TAG_MAP = PARTY_TAG_MAP


def _extract_party_track(command_args: str | None) -> str | None:
    """D-10: matches ONLY the two literal party tokens, so a numeric arg still falls through
    to _extract_referrer_id and a "src_"-prefixed arg still falls through to
    _extract_source_tag — the three extractors are mutually exclusive by construction."""
    if not command_args:
        return None
    return _PARTY_TAG_MAP.get(command_args.strip())


# Phase 07.1 (CITY-01): fixed exact-match map, same construction as _PARTY_TAG_MAP — no
# startswith/regex, so a crafted deep-link payload can never select a city outside the
# codes currently known to the registry. Keys are "city_{code}"; these tokens do not
# overlap with the "src_" prefix, ASCII-digit referrer ids, or _PARTY_TAG_MAP's two
# literal tokens (proven by the mutual-exclusivity test matrix).
#
# Phase 14 (CITY-07, Pitfall 1): this used to be a module dict computed ONCE at import time
# from `CITIES` — a city added later from the bot got a deep-link token that never resolved,
# because the dict was never rebuilt on `reload_cities()`. It is now a function, recomputed
# from `all_cities()` on every call. `/start` happens far less often than the dict would be
# read, so paying the tiny recompute cost here removes the whole staleness class instead of
# wiring a callback from domain/cities.py back into this module.
def _city_tag_map() -> dict[str, str]:
    return {f"city_{c['code']}": c["code"] for c in all_cities()}


def _extract_event_city(command_args: str | None) -> str | None:
    """Exact-match only — mirrors _extract_party_track's structure and mutual-exclusivity
    guarantee with _extract_referrer_id / _extract_source_tag / _extract_party_track."""
    if not command_args:
        return None
    return _city_tag_map().get(command_args.strip())


# Phase 21 (21-09, D-18/T-21-25): two more exact-match literals in the SAME closed token
# vocabulary as _PARTY_TAG_MAP/_city_tag_map above — "continue"/"edit" do not overlap with a
# numeric referrer id, "src_"-prefixed source tag, the two party tokens, or "city_"-prefixed
# city tokens, so this extractor is mutually exclusive with all four by construction (same
# proof shape as _extract_event_city's docstring; test matrix extended in
# tests/test_cities_phase71.py).
def _extract_resume_arg(command_args: str | None) -> str | None:
    if not command_args:
        return None
    v = command_args.strip()
    return v if v in ("continue", "edit") else None


# Идея №5 бэклога чек-ина: `vol_<код>` -- deep-link токен приглашения волонтёров
# (handlers/forum/admin_volunteer_invite.py). Префикс "vol_" не пересекается ни с одним из
# остальных форматов выше (_extract_referrer_id требует чистые ASCII-цифры,
# _extract_source_tag смотрит "src_", _extract_party_track/_extract_event_city/
# _extract_resume_arg -- фиксированные литералы/"city_"-префикс) -- extractor мутуально
# исключителен с ними по построению, тот же приём, что и у остальных.
def _extract_volunteer_invite_code(command_args: str | None) -> str | None:
    if not command_args:
        return None
    arg = command_args.strip()
    return arg[4:] if arg.startswith("vol_") and len(arg) > 4 else None


async def _handle_volunteer_invite(message: types.Message, bot: Bot, code: str) -> bool:
    """Приём `?start=vol_<код>`. True — /start останавливается (роль выдана или человек уже
    в команде). False — мёртвая ссылка, /start идёт обычным путём."""
    user_id = message.from_user.id
    _dead_text = "volunteer_invite_link_expired_text"

    invite = await get_volunteer_invite(code)
    if invite is None:
        await reg_i18n.say(message, await get_setting_typed_for_city(_dead_text, None))
        return False
    # Тумблер `volunteer_invite_enabled` (per_city, дефолт off): «выключен -> кнопки нет и
    # СТАРЫЕ ссылки не срабатывают» -- проверка ДО claim_volunteer_invite, чтобы выключенный
    # тумблер никогда не сжигал слот уже созданной ссылки (не "исчерпана", а как будто
    # никогда не работала).
    if await get_setting_typed_for_city("volunteer_invite_enabled", invite.get("city")) != "on":
        await reg_i18n.say(message, await get_setting_typed_for_city(_dead_text, invite.get("city")))
        return False

    had_any_capability = False

    async def city_for_grant(invite_city):
        nonlocal had_any_capability
        had_any_capability = bool(await resolve_capabilities(user_id))
        if invite_city and not had_any_capability and await cities_module_on():
            return invite_city
        return None  # существующие права сохраняют привязку самого человека

    outcome = await claim_volunteer_invite(code, user_id, city_for_grant=city_for_grant)
    if outcome in ("not_found", "revoked", "link_expired", "exhausted"):
        await reg_i18n.say(message, await get_setting_typed_for_city(_dead_text, invite.get("city")))
        return False
    from handlers.forum.admin_volunteer_invite import fill_volunteer_city, notify_invite_creator, remember_invited_person
    if outcome == "already_used":
        joined = await get_setting_typed("volunteer_invite_already_joined_text")
        await reg_i18n.say(message, await fill_volunteer_city(joined, invite))
        await remember_invited_person(message)
        return True

    invite = await get_volunteer_invite(code)
    from handlers.settings.admin_miniapp import refresh_staff_menu_button
    await refresh_staff_menu_button(bot, user_id)

    if had_any_capability:
        raw = await get_setting_typed("volunteer_invite_already_has_access_text")
    else:
        raw = await get_setting_typed("volunteer_invite_welcome_text")
    await reg_i18n.say(message, await fill_volunteer_city(raw, invite))
    await remember_invited_person(message)

    # Шпаргалка волонтёра — тем же путём, что при ручной выдаче права checkin: greet_new_holder
    # сам решает «сейчас / уже отправлена накануне форума» и не шлёт её дважды. Уже державшему
    # право (had_any_capability) новая шпаргалка не нужна.
    if not had_any_capability:
        from services.checkin_volunteer_broadcast import greet_new_holder
        await greet_new_holder(bot, user_id)

    await notify_invite_creator(bot, message, invite)
    return True


def _draft_is_fresh(draft: dict, ttl_hours: int) -> bool:
    """Phase 21 (21-09, D-20): TTL applies ONLY to kind='new' drafts (a delegate mid a fresh
    registration) — a kind='edit' draft (правка одобренной анкеты) is offered regardless of
    age, the caller never calls this for one. `created_at` (start of THIS draft, not the last
    keystroke) is the same "started_at" analog reg_started.get_reg_started_track/_city already
    use for their own TTL window — a sane parse failure degrades to "fresh" (never traps a
    delegate behind a screen that can't resolve)."""
    if not ttl_hours:
        return True
    created = draft.get("created_at")
    if not created:
        return True
    try:
        created_dt = datetime.strptime(created, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return True
    return msk_now() - created_dt < timedelta(hours=ttl_hours)


async def _resumable_draft_for(telegram_id: int) -> dict | None:
    """Квик 260919-u7e (находка #3): «жив ли черновик анкеты» для случаев ВНЕ /start — сейчас
    единственный вызывающий — `handlers/reg/reg_silence_fallback.py` (делегат пишет боту/жмёт
    старую кнопку анкеты БЕЗ живого FSM-состояния после рестарта контейнера, MemoryStorage
    пуст, reg_drafts — нет). Тот же предикат, что первые две ветки `cmd_start` уже применяют
    для экрана «Продолжить/Заново» (D-18): kind='new' — TTL-свежий (`reg_resume_ttl_hours`,
    `_draft_is_fresh`, ровно тот же дефолт реестра) и нет уже поданной незаброшенной заявки
    этого сезона; kind='edit' — без TTL-гейта (правка не протухает), но только если сезон
    заявки совпадает с текущим (иначе это прошлый сезон — свой путь через `rereg_start`, не
    этот). Копия НЕ вызывает `cmd_start` напрямую (та функция сплетена с deep-link/языковым/
    pre-selection гейтами вокруг — трогать её ради этого рискованно), но использует ТЕ ЖЕ
    примитивы (`_draft_is_fresh`, `get_setting_typed("reg_resume_ttl_hours")`, дефолт
    `SETTINGS_SCHEMA`) — при изменении семантики TTL/kind в cmd_start эту копию нужно
    обновить синхронно (тесты обеих сторон это ловят).

    `?start=continue`/`?start=edit` (deep-link обход TTL, только у /start) сюда намеренно не
    перенесены — у catch-all нет deep-link аргумента вовсе."""
    try:
        draft = await get_reg_draft(telegram_id)
    except Exception as e:
        logger.error(f"_resumable_draft_for: draft lookup failed for {telegram_id}: {e}")
        return None
    if not draft:
        return None
    kind = draft.get("kind") or "new"
    if kind == "new":
        try:
            user = await get_user(telegram_id)
        except Exception as e:
            logger.error(f"_resumable_draft_for: user lookup failed for {telegram_id}: {e}")
            user = None
        not_registered_or_rejected = (not user) or ((user.get("status") or "approved") == "rejected")
        if not not_registered_or_rejected:
            return None
        try:
            ttl_hours = await get_setting_typed("reg_resume_ttl_hours")
        except Exception as e:
            logger.error(f"_resumable_draft_for: reg_resume_ttl_hours resolve failed for {telegram_id}: {e}")
            ttl_hours = SETTINGS_SCHEMA["reg_resume_ttl_hours"]["default"]
        return draft if _draft_is_fresh(draft, ttl_hours) else None
    if kind == "edit":
        try:
            user = await get_user(telegram_id)
            cur_season = await get_setting_typed("event_season") or None
        except Exception as e:
            logger.error(f"_resumable_draft_for: edit-kind checks failed for {telegram_id}: {e}")
            return None
        if not user or (user.get("status") or "approved") == "rejected":
            return None
        if (user.get("season") or None) != cur_season:
            return None
        return draft
    return None


async def _reg_form_cta_kb(message: types.Message) -> InlineKeyboardMarkup | None:
    """Phase 21 (21-09, D-01): the ONE entry point into the Mini App from the registration
    flow — attached to the newcomer welcome message (`cmd_start`'s tail), never under any
    individual question. Returns None (no button at all) unless the delegate-facing section
    is on, the Mini App master toggle is on, AND a public URL is actually configured — same
    three-way gate `handlers/user_actions.py::open_miniapp_button` already uses, so a
    half-configured Mini App never renders a dead button.

    Квик 260917-en (найдено при живой проверке 17.09): раньше подпись кнопки шла в
    InlineKeyboardButton прямо из реестра, а `_send_welcome` переводит только caption — кнопка
    оставалась русской при lang=en, хотя корпус (`reg_form_cta_text` — группа `reg`) уже
    переведён. Переводим здесь же, тем же ярусом A/tr_map, что и остальной чат."""
    try:
        if await get_setting_typed("miniapp_section_form") != "on":
            return None
        from services.access.miniapp_access import miniapp_open_to_delegates
        if not await miniapp_open_to_delegates():  # выключено или «только менеджерам»
            return None
        url = config.DASHBOARD_PUBLIC_URL
        if not url:
            return None
        lang, tr_map = await reg_i18n.ctx_for(message)
        cta_text = reg_i18n.tr_text(await get_setting_typed("reg_form_cta_text"), lang, tr_map)
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text=cta_text,
                web_app=WebAppInfo(url=url.rstrip("/") + "/app"),
            ),
        ]])
    except Exception as e:
        logger.error(f"reg_form_cta button build failed: {e}")
        return None


# Phase 17.1 (17.1-03): дефолт живёт в реестре (party_fork_text, группа «🎉 Party»); константа
# оставлена для тестов/читателей и указывает на единственный источник правды.
DEFAULT_PARTY_FORK_TEXT = SETTINGS_SCHEMA["party_fork_text"]["default"]


def _party_fork_kb(labels: dict | None = None) -> InlineKeyboardMarkup:
    """D-10/D-09: pre-flow inline keyboard, not a REG_FLOW step. Кнопки строятся из
    `reg_options.PARTY_TRACK_OPTIONS` — того же списка, что отдаёт пикеру веба
    `reg_engine.party_track_options()`; токен callback — обратная карта `_PARTY_TAG_MAP`
    (единый словарь токенов с deep-link), `full` остаётся `full`. `labels` — код -> подпись из
    реестра (`reg_engine.party_track_options()`); None — дефолты реестра (они же прежние подписи)."""
    token_by_track = {track: token for token, track in _PARTY_TAG_MAP.items()}
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=(labels or {}).get(code) or SETTINGS_SCHEMA[reg_engine.PARTY_TRACK_LABEL_KEYS[code]]["default"], callback_data=f"party_pick:{token_by_track.get(code, code)}")]
        for code, _ in PARTY_TRACK_OPTIONS
    ])


# _should_show_fork moved to domain/regform/engine.py (Phase 21, 21-01) as should_show_fork; imported +
# aliased above.


# Phase 07.1 (CITY-03): second pre-flow screen, modelled on _party_fork_kb /
# DEFAULT_PARTY_FORK_TEXT above. Order with the party fork is fixed and explicit in
# cmd_start (07.1-CONTEXT.md): party-closed gate -> welcome -> CITY -> party fork -> start.
# Phase 17.1 (17.1-03): дефолт живёт в реестре (city_fork_text, группа «📝 Регистрация»).
DEFAULT_CITY_FORK_TEXT = SETTINGS_SCHEMA["city_fork_text"]["default"]


async def _city_fork_kb() -> InlineKeyboardMarkup:
    """One button per OPEN city (enabled AND not closed by date, quick 260923-p37) — delegates
    to handlers.reg.reg_city_gate.open_city_kb (lazy import: that module doesn't import this one,
    but keeping the same "no module-level cross-seam import" idiom as reg_lang below)."""
    from handlers.reg.reg_city_gate import open_city_kb
    return await open_city_kb()


# Phase 09.2-04 (CITY-04): проверено RESEARCH Pitfall 2 — гейт не зависит от
# registration_mode и не должен; заметка P2 «при краткой форме нет выбора города»
# воспроизводится только конфигурацией (event_city_enabled=off или <2 включённых городов),
# не кодовой зависимостью от режима формы. Поведение закреплено регрессионным тестом
# test_city_fork_shown_for_short_mode (tests/test_content_percity_consumers.py).
# _should_show_city_fork moved to domain/regform/engine.py (Phase 21, 21-01) as should_show_city_fork;
# imported + aliased above.


async def _step_number(step_key: str, data: dict) -> tuple[int, int] | None:
    """(номер, всего) шага по его позиции в актуальном списке шагов; None — шага в списке нет."""
    enabled = await _get_enabled_steps(data)
    if step_key not in enabled:
        return None
    return enabled.index(step_key) + 1, len(enabled)


async def _progress(step: int, total: int) -> str:
    """Optional «(3/9) » numbering prefix. Off by default (Tatiana: убрать нумерацию);
    organizers can switch it back on with reg_show_progress=on. Returns a trailing space
    so prompts read «{p}{question}» with no stray gap when disabled."""
    if await get_setting_typed("reg_show_progress") == "on":  # REG-02: registry-backed
        return f"({step}/{total}) "
    return ""


# Phase 21 (21-06, FORM-SYNC-01): reg_engine.validate_answer() возвращает голый текст ошибки/
# «Другое»-подсказки — движок не знает про aiogram (T-21-03), поэтому какую клавиатуру приложить
# к ответу решает хендлер, по тому же raw-тексту, что был передан движку. Дословное поведение
# бота ДО переноса: «Другое» просит свободный текст с клавиатурой «Отмена» (get_cancel_kb),
# обычная ошибка ввода — без клавиатуры (reply_markup не передавался вовсе).
def _err_kb(raw: str | None):
    return get_cancel_kb() if (raw or "").strip() == "Другое" else None


def _reply_kb(options: list[str], add_other: bool = False, add_skip: bool = False):
    """Build a one-time reply keyboard from a dynamic option list (no hardcoded buttons)."""
    kb = ReplyKeyboardBuilder()
    for opt in options:
        kb.button(text=opt)
    if add_other:
        kb.button(text="Другое")
    if add_skip:
        kb.button(text="Пропустить")
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)


def _multi_kb(step_key: str, options: list[str], selected: set[int]):
    """Inline toggle keyboard for a multi-select step. Each option toggles via
    regmulti:<step_key>:<idx>; «Готово» finalizes via regmulti_done:<step_key>."""
    rows = []
    for i, opt in enumerate(options):
        mark = "✅ " if i in selected else "▫️ "
        rows.append([InlineKeyboardButton(text=f"{mark}{opt}", callback_data=f"regmulti:{step_key}:{i}")])
    rows.append([InlineKeyboardButton(text="Готово", callback_data=f"regmulti_done:{step_key}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# _sheet_details, STATUS_LABELS, _status_label, SHEET_COLUMNS, SHEET_HEADERS,
# _build_sheet_row, _sheet_value_map, active_sheet_headers, set_sheet_schema moved to
# handlers/reg/reg_schema.py (13-02, REFAC-02); imported above.


def _parse_sheet_schema_snapshot(raw: str | None) -> list[str] | None:
    """Shared JSON-parse for both the global and the per-city frozen snapshot — Phase 25
    (CITYQ-03): one parsing rule for both branches of get_sheet_schema, so a malformed value
    in either key degrades the same way (falls through, never raises)."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list) and parsed:
            return [str(h) for h in parsed]
    except Exception:
        pass
    return None


async def get_sheet_schema(city_code: str | None = None) -> list[str]:
    """Frozen header snapshot (set at header write / rebuild). Falls back to the live
    active_sheet_headers() when no snapshot exists or it is malformed — zero migration risk
    for deployments that predate the snapshot.

    Phase 25 (CITYQ-03): resolution order for a non-`None` city_code is per-city snapshot ->
    live active_sheet_headers(city_code). The per-city branch is gated on
    `cities_module_on()` explicitly (not just on city_code being non-None) so that with the
    module OFF this function is byte-identical to city_code=None AND never even reads the
    `sheet_header_schema__city__*` key — required by the module-off parity guarantee."""
    if city_code is not None and await cities_module_on():
        composed = per_city_key("sheet_header_schema", city_code)
        if composed is not None:
            parsed = _parse_sheet_schema_snapshot(await get_setting(composed))
            if parsed is not None:
                return parsed
            return await active_sheet_headers(city_code)
    parsed = _parse_sheet_schema_snapshot(await get_setting("sheet_header_schema"))
    if parsed is not None:
        return parsed
    return await active_sheet_headers(city_code)


async def active_sheet_row(data: dict, city_code: str | None = None) -> list:
    """Row projected onto the FROZEN sheet schema (CR-9), aligned to the header actually on the
    sheet. Name-based projection; falls back to live headers when no snapshot is set.

    Phase 25 (CITYQ-03): `city_code` (default `None` = main tab, byte-identical) selects WHICH
    frozen snapshot the row is projected onto — a city's own snapshot for a named tab, so a
    delegate's row is always built by the SAME rule that decided the tab's own header (see
    `handlers.reg.reg_schema.sheet_city_code`'s docstring for the shared invariant).

    Квик 260919 (08-sheets-dashboard): раньше здесь стоял database.db._csv_safe — сейчас
    database.db._sheet_safe (функция-тождество). services/sheets/sheets.py пишет каждый gspread-вызов
    явным value_input_option=RAW, а RAW-ячейку Google никогда не интерпретирует как формулу —
    приписанный апостроф был не защитой, а порчей данных (`'+79991234567`, `'@username` не
    находятся фильтром/ВПР)."""
    headers = await get_sheet_schema(city_code)
    values = _sheet_value_map(await with_sheet_cells(data))
    return [_sheet_safe(values.get(h, "-")) for h in headers]


# Quick k4y: base identity/dropout columns for the «Незавершённые» tab, plus the set of
# system columns (from SHEET_COLUMNS) that make no sense for a not-yet-registered user
# (no registration date/status/referral details yet) and must be excluded when reusing
# active_sheet_headers().
INCOMPLETE_BASE_HEADERS = ["ID Telegram", "Username", "Начал регистрацию", "Остановился на"]
# «В чате» — только про одобренных (вкладка переписывается целиком, строки не сдвигаются).
_INCOMPLETE_EXCLUDED_HEADERS = {"ID Telegram", "Username", "Дата регистрации", "Статус", "Детали", "В чате"}


async def incomplete_sheet_headers(city_code: str | None = None) -> list[str]:
    """Headers for the «Незавершённые» tab: base dropout columns + ФИО + every currently
    enabled question column. Width follows the active preset, same as the main sheet
    (active_sheet_headers) — reuses it instead of duplicating the column list. Headers are
    computed ONCE per export/sync call PER CITY, not per row (Google Sheets quota) — Phase 25
    (CITYQ-03): `city_code` (default `None` = main tab, byte-identical) threads the city layer
    into both gate checks below, same as active_sheet_headers.

    Phase 7 (07-04, SHORT-06): during the promo window (or while an abandoned promo
    registration is still sitting in reg_started) a question can be enabled ONLY in the
    `__short` namespace while its global toggle stays off — active_sheet_headers() alone would
    then omit that column and a manager would see "-" instead of the delegate's actual answer.
    The merge branch below unions the global set with the __short set from SHEET_COLUMNS
    directly (order preserved, no duplicates).

    The gate is deliberately `registration_mode == "short" OR has_short_incomplete()`, NOT the
    live registration_mode alone: if only the live mode were checked, reverting the toggle to
    "full" on 2026-08-11 would make the very next 2h auto-sync (services/scheduler.py
    sync_incomplete_sheet_job) rewrite the tab with the narrow (non-merged) header set —
    sync_named_worksheet does a full clear+rewrite (services/sheets/sheets.py), so already-answered
    promo fields (Город, ВК, ...) would collapse to "-" even though reg_started.partial_data
    still holds them. has_short_incomplete() ties the merge to whether a live abandoned promo
    row still exists, not to a setting that has already been flipped back — once the last
    abandoned promo delegate finishes or is cleared (clear_reg_started), the tab narrows back
    on its own.

    Safe to widen/narrow on every call because sync_named_worksheet fully rewrites the tab
    (clear + write) rather than appending — unlike the main sheet, there are no previously
    written rows that could be misaligned by a header-width change.
    """
    if await get_setting_typed_for_city("registration_mode", city_code) == SHORT_TRACK or await has_short_incomplete():
        out = []
        for header, gate, _fn in SHEET_COLUMNS:
            if (
                gate is None
                or await is_step_enabled_for_track(gate, None, city_code)
                or await is_step_enabled_for_track(gate, SHORT_TRACK, city_code)
            ):
                out.append(header)
        rest = [h for h in out if h not in _INCOMPLETE_EXCLUDED_HEADERS]
        return INCOMPLETE_BASE_HEADERS + rest
    active = await active_sheet_headers(city_code)
    rest = [h for h in active if h not in _INCOMPLETE_EXCLUDED_HEADERS]
    return INCOMPLETE_BASE_HEADERS + rest


def incomplete_sheet_row(
    telegram_id, username, started_at, last_step, partial_json, headers: list[str]
) -> list:
    """Row for the «Незавершённые» tab, projected onto `headers` (from
    incomplete_sheet_headers). Synchronous — every gate is already resolved in `headers`.
    `partial_json` is the FSM snapshot persisted by _ask_step; missing/None/malformed JSON
    degrades to an empty snapshot so every question cell renders "-" instead of raising."""
    try:
        parsed = json.loads(partial_json) if partial_json else {}
        if not isinstance(parsed, dict):
            parsed = {}
    except Exception:
        parsed = {}
    values = _sheet_value_map(parsed)
    values["ID Telegram"] = telegram_id
    values["Username"] = username or "-"
    values["Начал регистрацию"] = started_at or "-"
    values["Остановился на"] = dropout_step_label(last_step)
    return [_sheet_safe(values.get(h, "-")) for h in headers]


# --- Phase 5 (D-11/D-12, TRACK-06): party worksheet tab -------------------------------------
# A deliberately curated column set, NOT a filtered copy of SHEET_COLUMNS: a party guest never
# has a university/course/study_field/resume, so those columns are omitted entirely rather than
# always appearing empty (the whole point of the separate tab).
PARTY_SHEET_COLUMNS = [
    ("ID Telegram", None, lambda d: d.get("telegram_id") or "-"),
    ("Username", None, lambda d: d.get("username") or "-"),
    ("Дата регистрации", None, lambda d: d.get("registration_date") or "-"),
    ("Статус", None, _status_label),
    ("ФИО", None, lambda d: d.get("full_name") or "-"),
    ("Трек", None, lambda d: {
        "party_overnight": "Патики с ночёвкой", "party_noovernight": "Патики",
        "party_breakfast": "Патики с ночёвкой и завтраком", "elections": "MCP-выборы",
    }.get(d.get("participant_type"), "-")),
    ("Телефон", "reg_q_phone", lambda d: d.get("phone") or "-"),
    ("ВК", "reg_q_vk", lambda d: d.get("vk_username") or "-"),
    ("Аламни/айсекер", "reg_q_alumni_status", lambda d: d.get("alumni_status") or "-"),
    ("Аллергии", "reg_q_allergies", lambda d: d.get("allergies") or "-"),
    ("Питание", "reg_q_food", lambda d: d.get("food_pref") or "-"),
    ("Проживание", "reg_q_housing", lambda d: d.get("housing") or "-"),
    ("Общая кровать", "reg_q_bed_sharing", lambda d: d.get("bed_sharing") or "-"),
    ("Сосед по кровати", "reg_q_bed_partner", lambda d: d.get("bed_partner") or "-"),
    ("Пришёл", None, lambda d: d.get(ARRIVED_CELL_KEY) or "-"),  # из базы — см. SHEET_COLUMNS
    *(column for column in SHEET_COLUMNS if (column[1] or "").startswith("reg_q_activity_")),
]


async def party_sheet_headers(city_code: str | None = None) -> list[str]:
    """Mirror active_sheet_headers, but every gate is resolved through the tri-state
    __party override namespace (via the overnight sub-track) rather than the plain global
    gate — D-03 makes __party a single namespace shared by both sub-tracks, so resolving
    against "party_overnight" is correct; housing/bed columns simply stay empty for a
    no-overnight guest's row.

    Phase 25 (CITYQ-03): `city_code` (default `None`, byte-identical) threads the city layer
    into the same `is_step_enabled_for_track` call — resolution order (city+party -> party ->
    global) is entirely reg_engine's, unchanged here."""
    out = []
    for header, gate, _fn in PARTY_SHEET_COLUMNS:
        if gate is None or await is_step_enabled_for_track(gate, "party_overnight", city_code):
            out.append(header)
    return out


async def party_sheet_row(data: dict, city_code: str | None = None) -> list:
    """The party tab uses its own live headers.

    Квик 260919 (08-sheets-dashboard): раньше каждая ячейка шла через database.db._csv_safe
    (T-05-06-01, 260713-jgi) — теперь через database.db._sheet_safe (функция-тождество).
    services/sheets/sheets.py пишет явным value_input_option=RAW, и Google Sheets никогда не
    интерпретирует RAW-ячейку как формулу, так что приписанный апостроф защищал от несуществующей
    угрозы ценой порчи телефонов/юзернеймов на листе (see database.db._sheet_safe docstring).

    Phase 25 (CITYQ-03): `city_code` (default `None`) shares the SAME signature shape as
    active_sheet_row/short_sheet_row so `_sheet_dispatch` stays a plain (row_fn, append_fn)
    resolver."""
    headers = await party_sheet_headers(city_code)
    data = await with_arrived_cell(data)
    values = {h: _sheet_safe(fn(data)) for h, _g, fn in PARTY_SHEET_COLUMNS}
    return [values.get(h, "-") for h in headers]


PARTY_SHEET_TAB_DEFAULT = "Party"


async def append_to_party_sheet(data: list, city_code: str | None = None):
    """D-11: tab name resolved from the admin-configurable party_sheet_tab setting (added in
    plan 05-03) with a hardcoded fallback — same idiom as services/access/allowlist.py's DEFAULT_TAB.

    Квик 260914-k74 (T2): заголовки вычисляются здесь (не в reg_finalize) и передаются в
    append_to_named_sheet, чтобы вкладка, созданная первым аппендом, получила строку заголовков
    ДО первой строки данных — иначе _status_col_index не находит колонку «Статус» и статусы
    одобренных не проставляются (инцидент 13.09, «СПб Акция»). Дефолт `city_code=None`
    корректен: append_to_party_sheet достижим только по ветке `append_fn(row)` в reg_finalize,
    которая берётся ровно тогда, когда city_row_tab вернул None — а по инварианту докстринга
    sheet_city_code в этих же трёх случаях город тоже None."""
    tab = await get_setting("party_sheet_tab") or PARTY_SHEET_TAB_DEFAULT
    try:
        headers = await party_sheet_headers(city_code)
    except Exception as e:
        logger.warning(f"append_to_party_sheet: header calc failed (appending without headers): {e}")
        headers = None
    await append_to_named_sheet(tab, data, headers)


# --- Phase 7 (SHORT-02, plan 07-02): short-track worksheet tab ------------------------------
# Deliberate divergence from RESEARCH.md's own recommendation ("courier columns, not a filter"):
# for party a curated list is mandatory because __party INHERITS the global question set — a
# plain filter over SHEET_COLUMNS would produce a ~30-column tab, half of it always empty. The
# short track (after 07-01) resolves an absent __short key to "not asked" (never inherits the
# global toggle), so filtering SHEET_COLUMNS by the short gate structurally yields EXACTLY the
# columns the short form can collect — nothing more. This is also the only way to keep the
# "configurable track" promise: a manager turns on a 7th `reg_q_*__short` question and the
# column appears on its own, no code change required.
SHORT_SHEET_SYSTEM_HEADERS = ["ID Telegram", "Username", "Дата регистрации", "Статус", "ФИО", "Пришёл", "В чате"]
# «Детали» (referrer) is intentionally excluded — the promo form never collects it.


async def short_sheet_headers(city_code: str | None = None) -> list[str]:
    """Filter over SHEET_COLUMNS (not a curated list, see module-level docstring above):
    system columns from SHORT_SHEET_SYSTEM_HEADERS always included, question columns included
    only when their `__short` gate resolves to enabled for SHORT_TRACK. Order follows
    SHEET_COLUMNS (== question order in the form) — never re-sorted.

    Phase 25 (CITYQ-03): `city_code` (default `None`, byte-identical) threads the city layer
    into the same `is_step_enabled_for_track` call."""
    out = []
    for header, gate, _fn in SHEET_COLUMNS:
        if gate is None:
            if header in SHORT_SHEET_SYSTEM_HEADERS:
                out.append(header)
        elif await is_step_enabled_for_track(gate, SHORT_TRACK, city_code):
            out.append(header)
    return out


async def short_sheet_row(data: dict, city_code: str | None = None) -> list:
    """Mirror party_sheet_row: live headers (no frozen sheet_header_schema snapshot — promo
    volume is small, same deliberate scope choice as party). Квик 260919: cells pass through
    database.db._sheet_safe (identity) now, not _csv_safe (T-07-04) — see _sheet_safe's
    docstring for why Sheets+RAW needs no formula-injection prefix.

    Phase 25 (CITYQ-03): `city_code` (default `None`) shares the SAME signature shape as
    active_sheet_row/party_sheet_row so `_sheet_dispatch` stays a plain (row_fn, append_fn)
    resolver."""
    headers = await short_sheet_headers(city_code)
    values = _sheet_value_map(await with_sheet_cells(data))
    return [_sheet_safe(values.get(h, "-")) for h in headers]


SHORT_SHEET_TAB_DEFAULT = "Краткая"


async def append_to_short_sheet(data: list, city_code: str | None = None):
    """Same idiom as append_to_party_sheet: tab name resolved from the admin-configurable
    short_sheet_tab setting with a hardcoded fallback; headers passed through для того же
    манёвра с заголовком при первом аппенде (см. докстринг append_to_party_sheet). Дефолт
    `city_code=None` корректен по той же причине — достижим только когда city_row_tab вернул
    None."""
    tab = await get_setting("short_sheet_tab") or SHORT_SHEET_TAB_DEFAULT
    try:
        headers = await short_sheet_headers(city_code)
    except Exception as e:
        logger.warning(f"append_to_short_sheet: header calc failed (appending without headers): {e}")
        headers = None
    await append_to_named_sheet(tab, data, headers)


def _sheet_dispatch(participant_type: str | None) -> tuple:
    """(row_builder, appender) for the given track. Pure and synchronous on purpose — it
    resolves module-level functions by name at call time, which is what makes it testable
    without running the whole finalize_registration (Nextcloud upload, consent re-check,
    subscription persist, admin notify all live there and must NOT be dragged into this test).

    Exclusivity is a property of the function, not an optimization: exactly one (row, append)
    pair comes back for every input — there is nothing to combine, so a delegate's row can
    never land in more than one tab. Order of checks is load-bearing: party, then short, then
    the main sheet as the default. A double-write to the main tab would reproduce the exact
    header-mismatch problem (CONTEXT.md) this whole phase exists to remove."""
    if _is_party_track(participant_type):
        return party_sheet_row, append_to_party_sheet
    if _is_short_track(participant_type):
        return short_sheet_row, append_to_short_sheet
    return active_sheet_row, append_to_sheet


def _sheet_headers_fn(participant_type: str | None):
    """Резолвер функции заголовков для того же трека, что и _sheet_dispatch — ТЕМ ЖЕ порядком
    проверок (party -> short -> main): порядок load-bearing, второй раз правило не дублируем,
    см. докстринг _sheet_dispatch. Нужен reg_finalize, чтобы заголовки для именованной вкладки
    вычислялись один раз на путь (квик 260914-k74, T2)."""
    if _is_party_track(participant_type):
        return party_sheet_headers
    if _is_short_track(participant_type):
        return short_sheet_headers
    return active_sheet_headers


# --- Phase 07.1 (CITY-02, plan 07.1-02): city selects the TAB, track selects the COLUMNS ----
# _sheet_dispatch above stays the sole source of ROW BUILDER + exclusivity. _sheet_kind and
# city_row_tab (TAB NAME resolvers) moved to handlers/reg/reg_schema.py (13-02, REFAC-02); imported
# above. city_incomplete_tab below is the third such helper and stays here (registration-flow
# internal, wired into incomplete_sheet_headers's _is_step_enabled_for_track dependency).


async def city_incomplete_tab(event_city: str | None) -> str:
    """Always returns a tab name (never None) — the «Незавершённые» tab always has an
    address, unlike city_row_tab's legacy-appender escape hatch.

    Quick 260815-3hw: default tab name resolved from the registry (incomplete_sheet_tab,
    admin screen «📄 Вкладки таблицы»), same default "Незавершённые" as before."""
    default_tab = await get_setting_typed("incomplete_sheet_tab")
    if not await cities_module_on():
        return default_tab
    code = normalize_city(event_city)
    if is_default_city(code):
        return default_tab
    base = await city_tab_base(code)
    if not base:
        return default_tab
    return f"{base}{await tab_suffix('incomplete')}"


# incomplete_city_batches moved to handlers/reg/reg_schema.py (13-02, REFAC-02); imported above.
# It local-imports incomplete_sheet_headers/city_incomplete_tab/incomplete_sheet_row from
# this module at call time (same function-body-local-import pattern approve_user already
# used) since those three stay here, wired into the per-track FSM gate.


def _esc(value) -> str:
    """Null-coalesce to '-' and HTML-escape free text for the summary message."""
    text = value if (value is not None and str(value) != "") else "-"
    return html.escape(str(text))


def _build_summary(data: dict, lang: str = "ru", tr_map: dict | None = None,
                    value_maps: dict | None = None) -> str:
    """QW-01 pre-finalize summary of the full-form answers (HTML, escaped). Phase 21 (21-06,
    Task 3): голые (label, value) теперь считает reg_engine.summary_fields (T-21-03: движок не
    собирает HTML) — эта функция осталась тонкой обёрткой, которая склеивает их в HTML своим
    существующим _esc, байт-в-байт то же самое, что делал прежний инлайн-цикл.

    Phase 27 (27-05, LANG-02): `lang`/`tr_map` — НЕОБЯЗАТЕЛЬНЫЕ, дефолт `lang="ru"` не меняет
    поведение (существующие вызовы/тесты без правок). Составная строка (шапка + подписи +
    значения) не найдётся в карте переводов как единое целое (27-CONTEXT.md, A-03) — переводим
    АДРЕСНО здесь: шапку и подписи REG_LABELS через `reg_i18n.tr_text`/`services.i18n.i18n.tr`.

    UAT-фикс (стенд, lang=en): `value_maps` (`reg_i18n.summary_value_maps`, посчитана
    вызывающим — `_advance` ниже, ОДИН поход в БД на весь рендер, не по полю) переводит значения
    closed-option шагов (город/образование/цель участия/...) канон -> подпись; свободный ввод и
    даты остаются как есть (`reg_i18n.display_summary_value`, тот же контур, что LANG-06 уже
    закрыла на ВВОДЕ). Функция остаётся синхронной — сам перевод значений (сетевые/БД чтения)
    уже выполнен вызывающим ДО этого вызова, здесь только словарные обращения."""
    tr_map = tr_map or {}
    header = reg_i18n.tr_text("Проверь свои ответы:", lang, tr_map)
    lines = [f"<b>{header}</b>", ""]
    for label, value in summary_fields(data):
        display = reg_i18n.display_summary_value(label, value, lang, tr_map, value_maps)
        label = reg_i18n.tr_text(label, lang, tr_map)
        lines.append(f"<b>{label}:</b> {_esc(display)}")
    return "\n".join(lines)


# Phase 21 (21-06): _is_allowed_resume/_resume_too_large/_RESUME_MAX_BYTES moved to
# reg_engine.is_allowed_resume/resume_too_large/RESUME_MAX_BYTES (aliased above, right after
# the reg_engine import block).


# --- /start ---

async def _start_registration_flow(message: types.Message, state: FSMContext, referrer_id: int | None = None, source_tag: str | None = None, participant_type: str | None = None, event_city: str | None = None, *, analytics_restart: bool = False):
    existing_data = await state.get_data()
    # Phase 07.1 (CITY-03): same inherit-from-FSM idiom as saved_track below, deliberately
    # WITHOUT a normalize_city fallback — a delegate whose city was never chosen must stay
    # NULL in reg_started (07.1-CONTEXT.md: "Обратная совместимость"). Moscow is substituted
    # only on READ, in cities.normalize_city — never written here.
    # Phase 09.2-04 (CITY-04/RESEARCH Pitfall 3): computed BEFORE saved_track (moved up from
    # its original position below) so it can be passed into _resolve_track as a parameter —
    # the delegate's city is always already known by this point (07.1 fixes the screen order
    # welcome -> CITY -> track fork -> start), so re-deriving it a second time inside
    # _resolve_track would risk the two resolutions disagreeing.
    pending = await get_reg_draft(message.from_user.id)
    if pending and pending["meta"].get("natco_second") and not existing_data.get("_natco_second"):
        await dual.offer(message, message.from_user.id)
        return
    saved_city = event_city or existing_data.get("event_city")
    if not saved_city:  # квик 27.09: обходные входы («Заново», старые кнопки) не стартуют без города
        from handlers.reg.reg_city_gate import form_city_or_ask
        _go, saved_city = await form_city_or_ask(message, state, referrer_id=referrer_id, source_tag=source_tag, participant_type=participant_type)
        if not _go:
            return
    # Phase 5 (D-02): resolve the effective track BEFORE the mark_reg_started write — a fresh
    # deep-link arg wins; otherwise inherit whatever was already recorded in this FSM session
    # (mirrors saved_referrer_id / saved_source_tag one line below).
    # Phase 7: routed through _resolve_track so a global `registration_mode == "short"`
    # promo window can override an inherited "full"/None candidate (see _resolve_track
    # docstring). Note: `.get("participant_type")` has NO "full" default here on purpose —
    # _resolve_track's step 3 must see a real None to apply its own "full" fallback,
    # otherwise step 2 (the global short override) would never fire for a fresh session.
    saved_track = await _resolve_track(participant_type or existing_data.get("participant_type"), saved_city)

    # SCHED-02: record the dropout row at flow start (fail-soft — never block registration).
    try:
        await mark_reg_started(message.from_user.id, message.from_user.username, saved_track, saved_city)
    except Exception as e:
        logger.error(f"Failed to mark reg_started for {message.from_user.id}: {e}")

    saved_referrer_id = referrer_id or existing_data.get("referrer_id")
    saved_source_tag = source_tag or existing_data.get("source")
    # A src_ deep-link tag is authoritative: skip the «Источник» question so the delegate's
    # answer can't overwrite the campaign tag. Organic users (no tag) still get asked.
    source_from_tag = bool(source_tag) or existing_data.get("_source_from_tag", False)

    # Phase 15 (STAT-03, D-06): funnel log -- same city as mark_reg_started above, own
    # try/except (fail-soft, order-independent from the write above). Квик 260905-qqg:
    # `source_tag=` только когда метка пришла из deep-link (`source_from_tag`) — иначе в
    # блок «Метки кампаний» полезли бы человеческие ответы вроде «ВК» вперемешку со слагами
    # кампаний, потому что `existing_data["source"]`/`saved_source_tag` хранит и то, и другое.
    try:
        _season = await get_setting_typed("event_season") or None
        await record_reg_event(
            message.from_user.id,
            "form_started",
            event_city=saved_city,
            season=_season,
            source_tag=saved_source_tag if source_from_tag else None,
        )
    except Exception as e:
        logger.warning(f"record_reg_event(form_started) failed for {message.from_user.id}: {e}")

    # Phase 15 continuation (D-06): backfill the city on this delegate's earlier "start" row
    # if it landed with event_city NULL (no city-tagged deep-link at /start time). Own
    # try/except, order relative to the record_reg_event(form_started) call above is
    # irrelevant -- there's no hidden dependency between the two, both are independently
    # fail-soft against a flaky write.
    try:
        await backfill_reg_event_city(message.from_user.id, saved_city)
    except Exception as e:
        logger.warning(f"backfill_reg_event_city failed for {message.from_user.id}: {e}")

    # Phase 5 (D-10, forward-compat only): mirror the _source_from_tag marker above. A fresh
    # `participant_type` arg means the track came from an authoritative source (deep link or
    # the reg_started recovery in cmd_start) this call. NOT consumed by any REG_FLOW step in
    # THIS phase — D-09 forbids adding one — recorded only so a later phase that does add a
    # fork REG_FLOW step key can express "skip it, the track is already authoritative" the
    # same way the existing source skip rule does.
    track_from_link = bool(participant_type) or existing_data.get("_track_from_link", False)
    # Phase 07.3 (RET-02): rereg_start snapshots the tapping delegate's OWN prior row into FSM
    # BEFORE calling this function (never inside it — T-073-03-02 keeps the row lookup pinned to
    # the tapper's own id). Same preserve-through-clear idiom as saved_referrer_id/saved_city
    # above/below — this is the only mechanism in this file for carrying a value across
    # state.clear(), no second one is invented.
    saved_prior = existing_data.get("_prior_answers")

    await state.clear()
    if saved_referrer_id:
        await state.update_data(referrer_id=saved_referrer_id)
        logger.info(f"Saved referrer_id={saved_referrer_id} for user {message.from_user.id}")
    if saved_source_tag:
        await state.update_data(source=saved_source_tag)
        logger.info(f"Saved source_tag={saved_source_tag} for user {message.from_user.id}")
        if source_from_tag:
            await state.update_data(_source_from_tag=True)
    # Phase 5 (D-02): persist the resolved track into FSM state so _get_enabled_steps and the
    # ask-step path can read it from data.
    await state.update_data(participant_type=saved_track)
    if track_from_link:
        await state.update_data(_track_from_link=True)
    # Phase 07.1 (CITY-03): only write event_city into FSM when one is actually known — an
    # unconditional write would invent a default in a session where no city was ever chosen.
    if saved_city:
        await state.update_data(event_city=saved_city)
    # Phase 07.3 (RET-02): re-apply the prior-answers snapshot AFTER clear, same position as
    # the other saved_x blocks above. T-073-03-03: the leading `_` keeps this key OUT of
    # _ask_step's «Незавершённые» snapshot (which filters `not k.startswith("_")`) — a past
    # season's personal data must never ride along into the incomplete-registrations sheet.
    if saved_prior:
        await state.update_data(_prior_answers=saved_prior)

    # Phase 21 (21-09, Pattern 3/D-19): create/refresh the shared draft row as the flow ACTUALLY
    # starts. kind='edit' only when the delegate already has a non-rejected `users` row for the
    # CURRENT season — the only caller that reaches THAT case today is cmd_start's new
    # `?start=edit` fallback (D-18); every other caller (newcomer, a rejected delegate's
    # ordinary resubmission, a past-season "Обновить анкету" via rereg_start) gets kind='new',
    # matching add_user's existing ON-CONFLICT-DO-UPDATE ('new') semantics in
    # services.registration.reg_finalize.finalize_data — no behavior change for those paths. Fail-soft: a
    # draft-write hiccup here must never block the flow from starting.
    draft_kind = "new"
    try:
        existing_user = await get_user(message.from_user.id)
        cur_season = await get_setting_typed("event_season") or None
        # Quick 260904-3vm (D15): «подана анкета» = непустой registration_date, не факт
        # наличия строки users / статус ≠ rejected — иначе делегат без единого ответа (строка
        # завелась как артефакт импорта) видел бы экран «Изменение анкеты» вместо мастера.
        if not existing_data.get("_natco_second") and has_submitted_anketa(existing_user, cur_season):
            draft_kind = "edit"
    except Exception as e:
        logger.error(f"draft-kind resolve failed for {message.from_user.id}: {e}")
    await state.update_data(_draft_kind=draft_kind)
    if existing_data.get("_natco_second"):
        await state.update_data(_natco_second=existing_data["_natco_second"])
    try:
        meta_patch = {}
        if saved_referrer_id:
            meta_patch["referrer_id"] = saved_referrer_id
        if saved_source_tag:
            meta_patch["source"] = saved_source_tag
            # Quick 260904-aup (D5, «Источник»): персистентный признак для профиля Mini App —
            # ТОЛЬКО когда источник пришёл из деп-линка (source_from_tag выше), не просто
            # потому что значение source вообще есть (оно есть и у делегата, ответившего
            # вопрос «Источник» сам). finalize_data подхватит его из draft["meta"] и запишет
            # в users.source_from_tag узким UPDATE (services/registration/reg_finalize.py).
            if source_from_tag:
                meta_patch["source_from_tag"] = True
        ver = await upsert_reg_draft(
            message.from_user.id, kind=draft_kind, participant_type=saved_track,
            event_city=saved_city, source="bot", meta_patch=meta_patch or None,
            # Quick 260904-3vm (эстафета): старт анкеты в чате ВСЕГДА забирает владение —
            # неважно, был ли черновик до этого пуст или держался приложением.
            active_surface="bot",
        )
        await state.update_data(_draft_version=ver)
    except Exception as e:
        logger.error(f"draft create/refresh failed for {message.from_user.id}: {e}")
    if draft_kind == "new":
        await reg_flow_emit(
            message.from_user.id, "started", channel="telegram",
            restart=analytics_restart, step="start", screen="registration",
            entry_type="command", city=saved_city,
        )
    if (saved_prior or {}).get("_from_confirm"):  # приёмка 09.10: «Изменить» на сводке — правка, не новая анкета
        from handlers.reg.reg_flow import start_confirm_edit
        return await start_confirm_edit(message, state)

    from handlers.reg.reg_flow import ConsentLookupError, opening_consent_steps
    try:
        consent_steps = await opening_consent_steps(
            message, editing=draft_kind == "edit", referrer_id=saved_referrer_id,
            city=saved_city, new_steps=(
                (lambda city: reg_flow.edit_consent_steps(message.from_user.id, city))
                if existing_data.get("_natco_second") else _get_consent_steps
            ),
        )
    except ConsentLookupError:
        await _safe_answer(
            message,
            "Не удалось проверить согласия. Черновик сохранён — нажми /start, чтобы продолжить.",
        )
        return
    if consent_steps:
        await state.update_data(_consent_queue=consent_steps, _consent_i=0)
        await _ask_step_or_recall(consent_steps[0], message, state, 1, len(consent_steps))
    else:
        await _ask_full_name(message, state)


async def _ask_full_name(message: types.Message, state: FSMContext):
    """UAT 19.08: у вернувшегося делегата с сохранённым ФИО — экран «Прошлый ответ …
    Оставить/Изменить», как у остальных полей (решение владельца: «ФИО — оставить»).
    Новичок / пустое прошлое ФИО — сразу вопрос."""
    data = await state.get_data()
    prior = data.get("_prior_answers") or {}
    value = prior.get("full_name") if prior else None
    if value not in (None, "", "-"):
        await _show_recall_screen("full_name", value, message, state, data, 0, 0)
        return
    await _ask_full_name_plain(message, state)


async def _ask_full_name_plain(message: types.Message, state: FSMContext):
    try:
        await set_reg_step(message.chat.id, "full_name")  # dropout analytics
    except Exception as e:
        logger.error(f"set_reg_step failed for {message.chat.id} @ full_name: {e}")
    await _safe_answer(message, await _prompt("full_name", "Напиши свои ФИО (Фамилия Имя Отчество):"), reply_markup=get_cancel_kb())  # Quick 260906
    await state.set_state(Registration.full_name)


async def _after_full_name(message: types.Message, state: FSMContext, bot: Bot):
    """Продолжение после ФИО (введённого или оставленного прошлого): список включённых
    шагов трека -> первый вопрос, либо сразу финализация. Общий хвост для
    reg_steps.process_full_name и recall_keep:full_name.

    UAT round 2 (21-12): ФИО стоит ДО движка REG_FLOW-шагов (Phase 21, план 21-09) — единственное
    место, которое пишет ответ в общий `reg_drafts` (`_advance`/`_sync_draft_out`), никогда его
    не видит. `_start_registration_flow` уже завела строку `reg_drafts` к этому моменту (без
    ответов), так что `finalize_registration`'s `claim_reg_draft` находит именно её — без
    fallback на живой FSM dict, где full_name как раз есть. Итог для совсем новой регистрации
    (нет строки `users`, чтобы `finalize_data`'s edit-merge подставил старое значение) —
    `add_user(data.get('full_name', ''))` пишет пустую строку. Синхрон здесь — тем же приёмом
    `_sync_draft_in`/`_sync_draft_out`, что использует `_advance` для остальных шагов — общая
    точка для ОБОИХ вызывающих (набранный текст и «Оставить» прошлого ФИО)."""
    telegram_id = message.chat.id
    data = await _sync_draft_in(state, telegram_id, message, just_answered="full_name")
    await _sync_draft_out(telegram_id, state, data, "full_name", answered_col="full_name")
    if data.get("_draft_kind") != "edit":
        await reg_flow_emit(
            telegram_id, "stepped", channel="telegram",
            step="save", screen="registration", entry_type="accepted_step",
            city=data.get("event_city"),
        )
    enabled = await _get_enabled_steps(data)

    if not enabled:
        await finalize_registration(message, state, bot)
        return

    total = len(enabled)
    await state.update_data(_reg_step=1, _reg_total=total)
    await _ask_step_or_recall(enabled[0], message, state, 1, total)


async def _send_welcome(message: types.Message, text: str, photo_file_id: str | None, kb, user_id: int):
    # Quick 260906: answer_photo — свой метод, не _safe_answer -> переводим здесь, ДО short_text.
    lang, tr_map = await reg_i18n.ctx_for(message)
    text = reg_i18n.tr_text(text, lang, tr_map)
    short_text = len(text) <= 1024
    photo_sent = False

    photos_to_try = []
    if photo_file_id:
        photos_to_try.append(("DB", photo_file_id))
    if os.path.exists("resources/start.jpg"):
        photos_to_try.append(("file", FSInputFile("resources/start.jpg")))

    for src, photo in photos_to_try:
        if photo_sent:
            break
        if short_text:
            try:
                await message.answer_photo(photo, caption=text, reply_markup=kb, parse_mode="HTML")
                logger.info(f"Welcome: {src} photo + caption for {user_id}")
                return
            except Exception as e:
                logger.warning(f"Welcome: {src} photo+caption failed: {e}")
        try:
            await message.answer_photo(photo)
            photo_sent = True
            logger.info(f"Welcome: {src} photo (no caption) for {user_id}")
        except Exception as e:
            logger.warning(f"Welcome: {src} photo failed: {e}")

    try:
        await message.answer(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        await message.answer(text, reply_markup=kb)
    logger.info(f"Welcome: text sent for {user_id}")


# --- QW-02 subscription check (observe-only, fail-open) ---

def _membership_status_to_bool(status: str) -> bool:
    """Map a Telegram chat-member status to subscribed/not. Restricted counts as not."""
    return status in ("creator", "administrator", "member")


def _normalize_channel_ref(raw: str | None) -> str | int | None:
    """HG-02: contact_tg is stored/displayed as a channel *link* (e.g. https://t.me/foo), but
    get_chat_member accepts only @username or a numeric chat id. Convert at check time WITHOUT
    mutating the stored value (it doubles as the user-facing contact link). Returns None for
    anything not resolvable by username (private invite links, joinchat/+hash, t.me/c/ paths,
    empty) so the caller skips the check and stays fail-open (D-07)."""
    if not raw:
        return None
    s = raw.strip()
    if s.lstrip("-").isdigit():  # numeric chat id like -1001234567890
        return int(s)
    for pref in ("https://", "http://"):
        if s.startswith(pref):
            s = s[len(pref):]
            break
    if s.startswith("t.me/"):
        s = s[len("t.me/"):]
    elif s.startswith("telegram.me/"):
        s = s[len("telegram.me/"):]
    s = s.split("?", 1)[0]  # drop any ?start=... query tail
    # Private invite links and multi-segment paths cannot be resolved to a public @username.
    if s.startswith("+") or "/" in s:
        return None
    s = s.lstrip("@")
    return ("@" + s) if s else None


async def is_subscribed(bot: Bot, channel, user_id: int) -> bool | None:
    """True/False membership; None on any error (bot not admin / unknown channel) — fail-open (D-07)."""
    try:
        member = await bot.get_chat_member(channel, user_id)
        return _membership_status_to_bool(member.status)
    except Exception as e:
        logger.warning(f"Subscription check failed for {user_id} on {channel!r}: {e}")
        return None


# _is_returning_row moved to domain/regform/engine.py (Phase 21, 21-01) as is_returning_row; imported +
# aliased above.


@router.message(Command("start"), StateFilter("*"))
async def cmd_start(message: types.Message, state: FSMContext, bot: Bot, command: CommandObject | None = None):
    from services.bot.bot_commands import retry_private_menu
    retry_private_menu(bot, message)
    try:
        from services.product_chat import telegram_transport, track
        await track(
            surface="participant_registration", channel="telegram", raw_id=message.from_user.id,
            goal=None, entry_type="command", outcome="stepped",
            button="start", screen="registration", step="start", delivery_key=telegram_transport(message),
        )
    except Exception:
        logger.warning("Start entry metric unavailable")
    # Один снимок настроек на весь вход, включая выбор регистрации.
    async with settings_snapshot():
        user_id = message.from_user.id
        logger.info(f"User {user_id} requested /start")
        args = command.args if command else None
        from handlers.reg.start_payload import UNKNOWN_START_TEXT, known_start_payload, refresh_start_state
        if await msp_entry.try_start(message, state, bot, args):
            return
        if args == msp_entry.CONFERENCE_LINK:
            args = "continue"
        started_in_registration = await refresh_start_state(args, state)
        if not known_start_payload(args):
            name = await get_setting("event_name")
            text = f"{UNKNOWN_START_TEXT}\nСейчас в боте — {name}." if name else UNKNOWN_START_TEXT
            await message.answer(text, parse_mode=None)
            return
        # Текущее письмо об одобрении или отказе, если оно упёрлось в блокировку. Не рассылка.
        from handlers.reg.decision_on_start import deliver_pending_personal_decision
        await deliver_pending_personal_decision(message, bot)
        if (await state.get_state() or "").startswith("BotAvatar:"):  # /start снимает ожидание аватара
            await state.clear()

        # Идея №5 бэклога чек-ина: `?start=vol_<код>` -- полностью отдельный от анкеты делегата
        # путь (выдача роли, не регистрация), интерцептится ПЕРЕД любым другим ветвлением cmd_start
        # (вопросом о языке, funnel-логом, предотбором) -- ни один из них не должен сработать для
        # человека, который вообще не собирается подавать анкету. Мёртвая ссылка -> False,
        # /start продолжается. Повторный переход -> True: уже в команде, анкета не начинается.
        vol_code = _extract_volunteer_invite_code(args)
        if vol_code is not None and await _handle_volunteer_invite(message, bot, vol_code):
            return
        from handlers.chat.chat_open import try_chat_deeplink
        if await try_chat_deeplink(message, args):
            return
        dl_event_city = _extract_event_city(args)          # Phase 07.1 (CITY-03)
        # Квик 260905-qqg: поднято сюда, чтобы запись `start` уже несла метку кампании; функция
        # чистая — ни await, ни БД, поднять её раньше безопасно.
        source_tag = _extract_source_tag(args)

        # Phase 27 (27-04, LANG-01, D-06): вопрос о языке — РАНЬШЕ party-closed/приветствия/города/
        # вилки трека ниже (единственные четыре гейта, чей порядок этот план обязан сохранить);
        # funnel-лог сразу ниже не в счёт — это запись в БД, не делегатский текст. `offer_language`
        # сам решает, показывать ли экран (module off / ask_on_start off / язык уже resolved ->
        # `False`, поток не меняется ни на шаг); показанный экран стоит между /start и первым же
        # делегатским текстом, поэтому `args` передаётся сырым — `lang_pick_choose` реинвокнёт
        # `cmd_start` с той же атрибуцией кампании, как если бы вопроса о языке не было.
        from handlers.reg.reg_lang import offer_language
        if await offer_language(message, state, args):
            return
        # D-41: `?start=walkin_<город>` — короткая анкета на месте: после вопроса о языке (как у
        # обычного /start), до funnel-лога и предотбора. Выбор языка реинвокнет /start с теми же args.
        from handlers.reg.onsite_reg import try_walkin_start
        if await try_walkin_start(message, state, args):
            return
        # `?start=sessions` и другие форумные deep-link'и; не обработан — идёт обычный /start.
        from handlers.forum.forum_deeplinks import try_forum_deeplink
        if await try_forum_deeplink(message, state, args):
            return

        # Phase 15 (STAT-03, D-06): funnel log -- top of the funnel, BEFORE every other gate
        # below (subscription check, pre-selection) so a Nextcloud/subscription/allowlist hiccup
        # can never suppress it. Own try/except, fail-soft -- a log write must never block /start.
        # City comes from the deep-link (dl_event_city) when the delegate used a city-tagged
        # /start; a delegate without one has no city yet at this point and is backfilled later,
        # on the form_started step below, once mark_reg_started/_resolve_track have settled saved_city.
        try:
            _season = await get_setting_typed("event_season") or None
            await record_reg_event(
                user_id, "start", event_city=dl_event_city, season=_season, source_tag=source_tag
            )
        except Exception as e:
            logger.warning(f"record_reg_event(start) failed for {user_id}: {e}")

        # Делегации вузов: человек из формы, нажавший /start раньше синка, — одобряем сразу,
        # после funnel-лога и до гейтов подписки/предотбора. Вся логика — в services/delegations/delegations.py; форма «Регистрация» — ext_forms_registration.
        from services.delegations.delegations import try_delegate_start
        if await try_delegate_start(message, state, bot):
            return
        from services.ext_forms.ext_forms_registration import try_registration_start
        if await try_registration_start(message, state, bot):
            return

        # QW-02: observe-only subscription check — never blocks the user (D-04), never crashes /start (D-07).
        # HG-02: normalize the stored contact_tg link (t.me/foo) to a @username get_chat_member accepts.
        # HG-01: set_user_subscribed only persists for an EXISTING row; a first-touch registrant has no
        # row yet here, so finalize_registration re-runs this persist after add_user.
        try:
            channel = _normalize_channel_ref(await get_setting("contact_tg"))
            if channel is not None:
                result = await is_subscribed(bot, channel, user_id)
                if result is not None:
                    await set_user_subscribed(user_id, result)
        except Exception as e:
            logger.warning(f"Subscription check skipped for {user_id}: {e}")

        # ME-05: an already-registered (non-rejected) user must always reach their normal
        # welcome/menu — the pre-selection gate below is an INTAKE filter for NEW registrants only.
        # Fetch the user row up front so toggling pre-selection ON can never lock an existing
        # approved delegate out of their own menu (e.g. they lost their @username, or the allowlist
        # was rebuilt without them). A rejected user still falls through to re-register (D-05a).
        user = await get_user(user_id)
        _already_registered = bool(user) and (user.get("status") or "approved") != "rejected"

        # VERIF-01/02: pre-selection gate (D-13, default off → live flow untouched).
        # Fail-soft like the subscription check above: a glitch never crashes /start.
        try:
            # Phase 17.1 (17.1-03): ключи предотбора — в реестре; get_setting_typed даёт тот же
            # результат, что прежний `get_setting(k) or <литерал>` (enum: falsy -> "off"; text:
            # None -> дефолт).
            if not _already_registered and await get_setting_typed("preselect_enabled") == "on":
                from services.access.allowlist import is_allowed, preselect_fail_open, _parse_manual_ids
                if await preselect_fail_open():
                    # Fail-open only when no snapshot exists yet. A saved list, including
                    # an honest empty tab, must not admit everyone after a restart.
                    logger.warning(f"Pre-selection ON but allowlist empty — fail-open admit for {user_id}")
                else:
                    manual_ids = _parse_manual_ids(await get_setting("preselect_manual_ids"))
                    uname = message.from_user.username
                    if uname is None and user_id not in manual_ids:
                        prompt = await get_setting_typed_for_city(
                            "preselect_no_username_text", dl_event_city,
                        )
                        await message.answer(html.escape(await reg_i18n.tr_for(message, prompt)))  # Quick 260906
                        return
                    if uname is not None and not is_allowed(uname) and user_id not in manual_ids:
                        fail = await get_setting_typed_for_city(
                            "preselect_fail_text", dl_event_city,
                        )
                        link = await get_setting_typed_for_city(
                            "preselect_link", dl_event_city,
                        )  # ссылка — не переводим
                        text = html.escape(await reg_i18n.tr_for(message, fail))
                        if link:
                            text += "\n" + html.escape(link)
                        await message.answer(text)
                        return
        except Exception as e:
            logger.warning(f"Pre-selection gate skipped for {user_id}: {e}")

        # user already fetched above (ME-05 gate bypass); do not re-query.
        # args/dl_event_city/source_tag already resolved above (hoisted for the "start" funnel write).
        # amb_<id> — второй, именованный формат того же referrer_id; взаимоисключим с пятью
        # остальными деп-линк-форматами по построению (см. docstring extract_ambassador_ref).
        # Решение владельца (17.09): один разбор для ОБОИХ форматов — числовой `?start=<id>`
        # (уже разосланные ссылки на проде) проходит ту же проверку `resolve_referrer`
        # (существование в `users` + опциональный гейт «только амбассадоры»), что и новый
        # amb_-формат; отдельной необлегчённой ветки для числового больше нет.
        raw_referrer_id = _extract_referrer_id(args, user_id) or _extract_ambassador_ref(args, user_id)
        referrer_id = await resolve_referrer(raw_referrer_id)
        party_track = _extract_party_track(args)          # Phase 5 (D-10)
        dl_party_track = party_track  # preserved for the fork-suppression check below (D-10)
        if referrer_id:
            logger.info(f"Deep-link referrer_id={referrer_id} for user {user_id}")
        resume_arg = _extract_resume_arg(args)  # Phase 21 (21-09, D-18): "continue" | "edit" | None

        # Phase 21 (21-09, D-18): branch (a) — a fresh in-flight kind='new' draft (no `users` row
        # yet, or a current-season rejected one) takes priority over EVERY other /start branch
        # below, including the returning-delegate banner just below — a delegate mid-registration
        # must see «Продолжить/Заново», not a fresh welcome or a past-season banner. Fail-soft: a
        # draft-lookup glitch degrades to "no draft", never crashes /start.
        try:
            _draft_probe = await get_reg_draft(user_id)
        except Exception as e:
            logger.error(f"reg_resume draft lookup failed for {user_id}: {e}")
            _draft_probe = None
        _not_registered_or_rejected = (not user) or ((user.get("status") or "approved") == "rejected")
        # Квик 260922-wrg (задача 1): черновик первичной подачи отклонённого делегата предлагаем
        # «Продолжить/Заново» только если ему вообще можно подать заново в этом сезоне — при
        # запрете поток обязан дойти до ветки возвращенца ниже и увидеть текст закрытия, а не
        # экран восстановления черновика, который всё равно упрётся в finalize_registration.
        # Для незарегистрированного (user is None) resubmit_gate не наш гейт вовсе (True, None).
        _draft_resume_allowed = True
        if user and (user.get("status") or "approved") == "rejected":
            _draft_resume_allowed, _ = await reg_edit_policy.resubmit_gate(user)
        if (_draft_probe and _draft_probe["meta"].get("natco_second") and resume_arg == "edit"):
            await dual.offer(message, user_id)
            return
        if _draft_probe and _draft_probe.get("kind") == "new" and _not_registered_or_rejected and _draft_resume_allowed:
            try:
                _resume_ttl_hours = await get_setting_typed("reg_resume_ttl_hours")
            except Exception as e:
                logger.error(f"reg_resume_ttl_hours resolve failed for {user_id}: {e}")
                _resume_ttl_hours = SETTINGS_SCHEMA["reg_resume_ttl_hours"]["default"]
            if resume_arg in ("continue", "edit") or _draft_is_fresh(_draft_probe, _resume_ttl_hours):
                from handlers.reg.reg_resume import offer_resume
                await offer_resume(message, _draft_probe, referrer_id=referrer_id)
                return

        start_text = await get_setting("start_text") or DEFAULT_START_TEXT
        start_photo = await get_setting("start_photo_file_id")
        logger.info(f"Settings: start_text={start_text[:80]!r}, start_photo={start_photo!r}")

        # Phase 07.3 (RET-02): a "прошлый делегат" (rejected, or a PAST season's pending/approved
        # row) must never dead-end at /start — hand them the returning banner + rereg_start button
        # instead of falling into the already-registered branch below (which return()s without a
        # path forward) or silently dropping into a fresh registration (rejected's old behaviour).
        # Placed BEFORE the already-registered branch so it intercepts BOTH cases (CONTEXT B).
        # Fail-soft like every other lookup in this function: a resolve glitch degrades to "not
        # returning", never crashes /start (T-073-03-04).
        try:
            event_season = await get_setting("event_season")
            is_returning = _is_returning_row(user, event_season)
        except Exception as e:
            logger.error(f"returning-delegate predicate failed for {user_id}: {e}")
            is_returning = False
        if is_returning:
            # Приёмка 09.10 (D3): прошлый сезон — баннер возвращенца, отклонённый в этом — свой экран.
            from handlers.reg.reg_returning import offer_returning
            await offer_returning(message, state, user, event_season, start_text, start_photo,
                                  referrer_id=referrer_id, source_tag=source_tag,
                                  party_track=party_track, dl_event_city=dl_event_city)
            return

        # Phase 21 (21-09, D-18): branch (b) — a delegate already registered THIS season (not
        # rejected, not is_returning — that branch already returned above) either (1) already has
        # a kind='edit' draft (started editing in Mini App, D-26) → same «Продолжить/Заново» screen
        # as branch (a), or (2) came with `?start=edit` and has NO draft yet → the bot-side fallback
        # entry point (D-18: "мастер правки — в приложении", this is only the fallback), which
        # reuses the SAME recall-per-step engine rereg_start already uses for a past-season row
        # (T-073-03-02 idiom: snapshot the TAPPER's own row, never anything from the callback/
        # deep-link payload) — _start_registration_flow resolves kind='edit' itself for this exact
        # case (see its own docstring), no separate flag needs to travel through the city/party
        # fork chain.
        if user and (user.get("status") or "approved") != "rejected":
            try:
                _cur_season = await get_setting_typed("event_season") or None
            except Exception as e:
                logger.error(f"event_season resolve failed for {user_id}: {e}")
                _cur_season = None
            if (user.get("season") or None) == _cur_season:
                _edit_draft = _draft_probe if (_draft_probe and _draft_probe.get("kind") == "edit") else None
                if _edit_draft or resume_arg == "edit":
                    # Квик 260911-w2m (Р-4 #1, #2): гейт СТОИТ ТОЛЬКО когда делегат реально идёт
                    # в правку — обычный /start зарегистрированного не платит лишним чтением
                    # реестра и не теряет свой обычный экран (ветка ниже, вне этого if).
                    _edit_can, _edit_text = await reg_edit_policy.edit_gate(user)
                    if not _edit_can:
                        await reg_i18n.say(message, _edit_text, reply_markup=await get_main_menu_kb(user_id))
                        return
                if _edit_draft:
                    from handlers.reg.reg_participation import offer_submitted_edit_resume
                    await offer_submitted_edit_resume(message, user, _edit_draft)
                    return
                if resume_arg == "edit":
                    await state.update_data(_prior_answers=dict(user))
                    if referrer_id:
                        await state.update_data(referrer_id=referrer_id)
                    if source_tag:
                        await state.update_data(source=source_tag, _source_from_tag=True)
                    await _city_fork_then_continue(
                        message, state, user.get("event_city"), referrer_id, source_tag, None, None,
                        # Квик 260923-p37 (D-07): правка уже поданной анкеты — город уже
                        # зафиксирован в users, закрытие регистрации на город её не гейтит.
                        city_gate=False,
                    )
                    return

        if user and (user.get("status") or "approved") != "rejected":
            # D-05a: a rejected user falls through to re-register; others see the welcome menu.
            # UAT 17.08: a returning delegate gets its OWN text, never the newcomer's start_text
            # (which reads "заявка займёт 5-7 минут…" and made testers think registration reset).
            logger.info(f"User {user_id} already registered")
            # Phase 09.2-04 (CITY-04/CONTEXT B): registered delegate's welcome-back text resolves
            # by their own event_city — reuse the `user` row already fetched above (ME-05), no
            # second get_user call. Each step is its own try/except: a city-resolve glitch must
            # never cost the delegate their welcome-back message (falls back to the global text).
            _registered_city = None
            try:
                if await cities_module_on():
                    _registered_city = normalize_city(user.get("event_city"))
            except Exception as e:
                logger.error(f"per-city city resolve for start_text_registered failed for {user_id}: {e}")
                _registered_city = None
            try:
                registered_text = await get_setting_for_city("start_text_registered", _registered_city) or DEFAULT_START_REGISTERED_TEXT
            except Exception as e:
                logger.error(f"per-city start_text_registered resolve failed for {user_id}: {e}")
                registered_text = await get_setting("start_text_registered") or DEFAULT_START_REGISTERED_TEXT
            await _send_welcome(message, registered_text, start_photo, await get_main_menu_kb(user_id), user_id)
            await maybe_offer_consent_recollect(message, user_id)  # quick 260822: гейт пересогласия (дефолт off)
            from handlers.reg.reg_participation import offer_participation_withdraw
            await offer_participation_withdraw(message, user)
            await dual.offer(message, user_id)

            if user_id in config.ADMIN_IDS:
                # quick-260817-4pj: inline button, NOT a second reply-keyboard + FSM state — a
                # second ReplyKeyboardMarkup here would overwrite the main menu just sent above,
                # and the old admin-rereg FSM state swallowed the admin's first tap on ANY menu button.
                kb = InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text=ADMIN_REREG_BUTTON_TEXT, callback_data="admin_rereg")
                ]])
                await message.answer(  # Quick 260906: НЕ переводим — адресовано админу (см. guard allowlist)
                    "Вы админ — можете пройти регистрацию заново для теста.",
                    reply_markup=kb,
                )
            return

        if user and (user.get("status") or "") == "rejected":
            _tail_ok, _tail_text = await reg_edit_policy.resubmit_gate(user)
            if not _tail_ok:
                await reg_i18n.say(message, _tail_text, reply_markup=await get_main_menu_kb(user_id))
                return

        # Ночь 09.10: чистый /start менеджера — подсказка про /admin вместо анкеты делегата
        # (reg_started не пишется, пока он сам не нажмёт «Всё-таки заполнить анкету»).
        from handlers.reg.reg_manager_start import offer_manager_hint
        if not started_in_registration and await offer_manager_hint(message, state, user, args):
            return

        # Phase 5 (D-11a): master toggle. Placed AFTER the already-registered branch above so it
        # fires ONLY for a user with no existing non-rejected users row — an already-registered
        # delegate tapping a stale/shared party link still gets their normal welcome + main menu
        # above, never this closed message. Same fail-soft posture as the pre-selection gate: a
        # gate bug must never crash /start.
        try:
            if party_track and await get_setting_typed("party_enabled") != "on":  # REG-02: registry-backed
                closed_text = await get_setting("party_closed_text") or (
                    "Регистрация на вечеринку сейчас закрыта."
                )
                kb = InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="Перейти к полной регистрации", callback_data="party_fallback_full")
                ]])
                await reg_i18n.say(message, closed_text, reply_markup=kb)  # Quick 260906: "party" в корпусе
                return  # D-11a: NEVER silently reroute — user must tap the button to opt into `full`
        except Exception as e:
            logger.error(f"party_enabled gate failed for {user_id}: {e}")
            party_track = None  # fail-soft: never into a party track, never into a dead end

        # Phase 5 (D-02): a bare repeat /start (no deep-link arg) recovers the track from the
        # still-open reg_started row written by the first /start — only for a user who has no
        # users row yet (an already-registered user returned above and never reaches this line).
        # Quick 260820-rms: окно восстановления. «Тот же самый /start посреди анкеты» и «человек
        # вернулся через две недели» — разные ситуации, а строка reg_started у них одна и та же:
        # она живёт до конца регистрации и никем не чистится. Без окна вторая ситуация молча
        # наследовала прежний город, и `_should_show_city_fork` больше НИКОГДА не показывал экран
        # выбора города (выход на непустом `effective_city`). Читается той же fail-soft лесенкой,
        # что и всё остальное в /start: сбой резолва настройки не должен стоить делегату входа.
        try:
            resume_ttl_hours = await get_setting_typed("reg_resume_ttl_hours")
        except Exception as e:
            logger.error(f"reg_resume_ttl_hours resolve failed for {user_id}: {e}")
            resume_ttl_hours = SETTINGS_SCHEMA["reg_resume_ttl_hours"]["default"]

        recovered_track = None
        try:
            if not party_track and not user:
                recovered_track = await get_reg_started_track(user_id, resume_ttl_hours) or None
                party_track = recovered_track
        except Exception as e:
            logger.error(f"get_reg_started_track failed for {user_id}: {e}")

        # Phase 07.1 (CITY-03): same fail-soft recovery pattern as the track above — a bare
        # repeat /start (no city deep-link) recovers the city already chosen in this in-flight
        # registration, so the city screen is not shown twice.
        recovered_city = None
        try:
            if not dl_event_city and not user:
                recovered_city = await get_reg_started_city(user_id, resume_ttl_hours) or None
        except Exception as e:
            logger.error(f"get_reg_started_city failed for {user_id}: {e}")
        effective_city = dl_event_city or recovered_city

        # Phase 09.2-04 (CITY-04/CONTEXT A/B): before the city screen, an unknown city correctly
        # keeps the global start_text (that IS the right answer — CONTEXT A). Once the city is
        # already known (deep-link or recovered from an in-flight reg_started row), the newcomer
        # should see their own city's welcome text before ever reaching the city-fork screen.
        # Квик 260923-p37 (D-05): пропускаем per-city подмену для города, закрытого по дате/
        # выключенного — иначе делегат сначала видит приветствие закрытого города, а СЛЕДОМ экран
        # «регистрация закрыта» (send_city_closed ниже, в _city_fork_then_continue). Глобальный
        # start_text в этой ветке — верное поведение, не деградация (CONTEXT A).
        if effective_city:
            try:
                if await is_city_registration_open(effective_city):
                    start_text = await get_setting_for_city("start_text", effective_city) or DEFAULT_START_TEXT
            except Exception as e:
                logger.error(f"per-city start_text resolve failed for {user_id}: {e}")

        logger.info(f"User {user_id} not registered, showing welcome then registration")
        cta_kb = await _reg_form_cta_kb(message)  # Phase 21 (21-09, D-01): ОДИН раз, рядом с приветствием
        await _send_welcome(message, start_text, start_photo, cta_kb, user_id)

        await _city_fork_then_continue(message, state, effective_city, referrer_id, source_tag, dl_party_track, recovered_track)


async def _persist_fork_attribution(
    state: FSMContext,
    referrer_id: int | None,
    source_tag: str | None,
    dl_party_track: str | None,
    recovered_track: str | None,
) -> None:
    """CR-01/HIGH-01 preserve idiom, extracted квик 260923-p37: persist attribution (and any
    track already known via deep-link/recovery) BEFORE an early return to a screen that waits
    for a tap, so a later `_continue_after_city` call (city_pick, or a tap on an open city from
    the "город закрыт" screen) can round-trip it through FSM. Shared by BOTH early-return
    screens (fork and "закрыт") — a tap from either one must not lose the referrer/campaign tag."""
    _existing = await state.get_data()
    await state.update_data(
        referrer_id=referrer_id or _existing.get("referrer_id"),
        source=source_tag or _existing.get("source"),
        _source_from_tag=bool(source_tag) or bool(_existing.get("_source_from_tag")),
        participant_type=(dl_party_track or recovered_track) or _existing.get("participant_type"),
    )
    if dl_party_track:
        await state.update_data(_track_from_link=True)


async def _city_fork_then_continue(
    message: types.Message,
    state: FSMContext,
    effective_city: str | None,
    referrer_id: int | None,
    source_tag: str | None,
    dl_party_track: str | None,
    recovered_track: str | None,
    city_gate: bool = True,
):
    """Phase 07.3 (RET-02): the former tail of cmd_start (city-fork screen or straight to
    _continue_after_city), extracted the same way 07.1 extracted _continue_after_city — so both
    a bare cmd_start AND rereg_start (a returning delegate's tap on "Обновить анкету") reach the
    SAME city/track-fork logic. `is_registered` stays hardcoded False in the _should_show_city_fork
    call below: a returning delegate is asked for city and track exactly like a newcomer
    (CONTEXT B: "переспрашиваем всегда"), never skipped just because they used to have one.

    `dl_party_track or recovered_track` below is algebraically the same value cmd_start's own
    local `party_track` held at this point pre-extraction (dl_party_track only ever diverges
    from party_track via the party-gate's fail-soft except-branch, which returns before reaching
    this tail) — kept as an expression rather than a third parameter so this function's
    signature stays exactly what plan 04 is told to expect.

    Квик 260923-p37 (D-05/D-06/D-07): `city_gate` — True for every NEW submission entry point
    (bare /start, deep-link, admin_rereg, rereg_start). The ONE caller that must NOT gate is the
    already-registered-delegate "?start=edit" branch above in cmd_start — правка уже поданной
    анкеты не должна ни спрашивать закрытый город заново, ни подставлять единственный открытый
    город вместо реального города делегата (D-07) — it passes `city_gate=False`.
    """
    user_id = message.from_user.id
    if city_gate:
        try:
            gate_kind, gate_code = await reg_engine.city_gate(effective_city)
        except Exception as e:
            logger.error(f"city gate check failed for {user_id}: {e}")
            gate_kind, gate_code = "go", effective_city
        if gate_kind in ("closed", "all_closed"):
            await _persist_fork_attribution(state, referrer_id, source_tag, dl_party_track, recovered_track)
            await state.update_data(event_city=None)  # закрытый город не наследуется дальше по цепочке
            from handlers.reg.reg_city_gate import send_city_closed
            await send_city_closed(message, gate_code)
            return
        effective_city = gate_code  # "go": то же значение, либо единственный открытый город (D-06)

    # Phase 07.1 (CITY-03): pre-flow city screen. Fixed order with the party fork
    # (07.1-CONTEXT.md): party-closed gate -> welcome -> CITY -> party fork -> start. We
    # reach this point only when there is no existing non-rejected users row (the
    # early-return above already handled that case), so `is_registered` is always False here.
    try:
        show_city = await _should_show_city_fork(effective_city, False)
    except Exception as e:
        logger.error(f"city fork gate check failed for {user_id}: {e}")
        show_city = False
    if show_city:
        await _persist_fork_attribution(state, referrer_id, source_tag, dl_party_track, recovered_track)
        city_fork_text = await get_setting_typed("city_fork_text")  # Phase 17.1 (17.1-03): реестр
        # Квик 260917-en: приёмка 17.09 — владелец явно попросил переводить и кнопки городов
        # («Москва, 30-31 октября»); прежнее решение (Quick 260906, «данные v1, не UI-текст»)
        # снято этой правкой. Названия городов теперь в делегатском корпусе
        # (`services/i18n/i18n_sources.py::city_texts`), lang/tr_map — один общий контекст на вопрос
        # и клавиатуру, тот же приём, что и везде в reg_i18n.say().
        lang, tr_map = await reg_i18n.ctx_for(message)
        await message.answer(
            reg_i18n.tr_text(city_fork_text, lang, tr_map),
            reply_markup=reg_i18n.tr_kb(await _city_fork_kb(), lang, tr_map),
        )
        return  # wait for the tap; city_pick continues the chain with the chosen city

    await _continue_after_city(message, state, effective_city, referrer_id, source_tag, dl_party_track, recovered_track)


async def _continue_after_city(
    message: types.Message,
    state: FSMContext,
    event_city: str | None,
    referrer_id: int | None,
    source_tag: str | None,
    dl_party_track: str | None,
    recovered_track: str | None,
):
    """Phase 07.1 (CITY-03): the former tail of cmd_start (party fork gate + flow start),
    extracted so both a bare cmd_start (city screen skipped/already resolved) and city_pick
    (after a tap) reach the SAME party-fork-then-start logic. Body is byte-identical to the
    pre-07.1-03 tail except for the two event_city additions marked below — city travels
    through party_pick the same way participant_type already does, by round-tripping through
    FSM state before any early return."""
    user_id = message.from_user.id
    party_track = dl_party_track or recovered_track

    # Phase 5 (D-10): optional pre-flow fork question, behind party_fork_question (default
    # off). We reach this point only when there is no existing non-rejected users row (the
    # early-return above already handled that case), so `is_registered` is always False here.
    try:
        show_fork = await _should_show_fork(dl_party_track, recovered_track, False)
    except Exception as e:
        logger.error(f"fork gate check failed for {user_id}: {e}")
        show_fork = False
    if show_fork:
        # CR-01 fix: persist the deep-link attribution BEFORE the fork gate returns, using the
        # exact same FSM keys _start_registration_flow reads back via existing_data.get(...)
        # (referrer_id / source / _source_from_tag). Without this, party_pick and
        # party_fallback_full call _start_registration_flow with an empty FSM state (this is
        # the first call for the session) and referrer_id/source_tag are silently dropped for
        # EVERY user who lands on the fork screen — including one who picks "full".
        # HIGH-01: preserve prior attribution. A referred user re-sending a BARE /start
        # (referrer_id=None) while the fork keyboard is shown must not clobber the referrer
        # saved by their first (deep-linked) /start. Same preserve idiom _start_registration_flow
        # uses: fall back to whatever is already in FSM state.
        _existing = await state.get_data()
        await state.update_data(
            referrer_id=referrer_id or _existing.get("referrer_id"),
            source=source_tag or _existing.get("source"),
            _source_from_tag=bool(source_tag) or bool(_existing.get("_source_from_tag")),
            # Phase 07.1 (CITY-03): carry the already-resolved city through the party fork too
            # — party_pick calls _start_registration_flow WITHOUT a city, so it must be able to
            # read it back from FSM the same way it already does for participant_type. Mirror
            # the same preserve idiom for participant_type itself (this is a no-op whenever
            # dl_party_track/recovered_track are set, since _should_show_fork already returns
            # False in that case — kept for symmetry so a future caller of this branch can't
            # silently drop an already-known track the way pre-fix referrer_id/source did).
            event_city=event_city,
            participant_type=dl_party_track or recovered_track or _existing.get("participant_type"),
        )
        fork_text = await get_setting_typed("party_fork_text")
        if await dual.enabled() and fork_text.endswith("Выбери один формат."):
            fork_text = ("С чего начнём? На NatCo’27 и MCP-выборы можно зарегистрироваться в любом порядке. "
                         "Вторая анкета появится после первой и по команде /start.")  # Phase 17.1 (17.1-03): реестр
        await reg_i18n.say(message, fork_text, reply_markup=_party_fork_kb({o["code"]: o["label"] for o in await reg_engine.party_track_options(event_city)}))  # Quick 260906
        return  # wait for the tap; the party_pick handler starts the flow with the chosen track

    await _start_registration_flow(
        message, state, referrer_id=referrer_id, source_tag=source_tag,
        participant_type=party_track, event_city=event_city,
    )


# --- Finalize ---

# DEFAULT_APPROVE_TEXT, _is_module_enabled, _approve_text_for, send_completion_and_bonus,
# approve_user moved to handlers/reg/reg_schema.py (13-02, REFAC-02); imported above.


def _resume_file_stem(data, now: datetime | None = None, mode: str = "full") -> str:
    """Unique resume filename stem.

    `mode="full"` (default, byte-identical to pre-28-09 behaviour):
    "<ФИО>_<username>_<telegram_id>_<YYYYMMDD-HHMMSS>" (username is "@name" or "-" in
    finalize; "@" stripped, "-"/empty dropped so the id is never doubled). Kept RAW here
    (cyrillic preserved) — sanitised later by _safe_name.

    `mode="id"` (Phase 28, 28-09, SU-10): "<telegram_id>_<YYYYMMDD-HHMMSS>" — no ФИО, no
    username. Менеджер выбирает режим тумблером реестра (`resume_filename_short_mode`);
    ЭТА функция остаётся чистой sync (Pitfall 4) и в реестр не ходит — режим читает
    async-вызывающий (`services/registration/reg_finalize.py`) и передаёт параметром.

    Nextcloud WebDAV PUT overwrites silently. Two delegates with the same display name — or
    one delegate re-submitting — used to replace each other's file while the stored link
    kept looking valid (pointing at someone else's CV). telegram_id + timestamp make every
    upload land in its own file; sanitisation is still done by services.registration.nextcloud._safe_name
    (keeps [\\w.-], so digits/underscores/hyphen survive).
    """
    tid = str(data.get("telegram_id"))
    ts = (now or msk_now()).strftime("%Y%m%d-%H%M%S")
    if mode == "id":
        return f"{tid}_{ts}"
    name = (data.get("full_name") or "").strip()
    uname = (data.get("username") or "").strip().lstrip("@")
    parts = [name]
    if uname and uname != "-" and uname != tid:
        parts.append(uname)
    parts += [tid, ts]
    return "_".join(parts)


def _single_flight(func):
    """Re-entrancy guard: не пускать второй параллельный вызов для того же telegram_id.

    Ночное ревью, находка #3. Состояние Registration.confirm живёт до ~20 секунд — внутри
    финализации идёт загрузка резюме в Nextcloud под asyncio.wait_for(timeout=20), а
    reply-клавиатура «Всё верно» всё это время у делегата на экране. Второй тап запускал
    ВТОРОЙ параллельный finalize: две строки в users и два append'а в Google-таблицу.

    Дубликат ничего не пишет делегату (первый вызов сам отправит сообщение о завершении,
    второе «подождите» было бы шумом) и молча выходит; освобождение — в finally, иначе
    любое исключение заперло бы делегата навсегда.

    Сделано декоратором, а не try/finally внутри функции, намеренно: тело
    finalize_registration остаётся нетронутым — ни строки переиндентации, диff читаемый,
    публичные имя и сигнатура сохранены (functools.wraps), поэтому оба существующих вызова
    и любой будущий третий проходят через гвард автоматически.
    """

    @functools.wraps(func)
    async def wrapper(message: types.Message, state: FSMContext, bot: Bot):
        uid = message.from_user.id
        # claim: между проверкой и добавлением нет await → атомарно в однопоточном asyncio
        if uid in _FINALIZING_USERS:
            logger.warning(f"Duplicate finalize ignored for {uid} (already in flight)")
            return None
        _FINALIZING_USERS.add(uid)
        try:
            return await func(message, state, bot)
        finally:
            _FINALIZING_USERS.discard(uid)

    return wrapper


@_single_flight
async def finalize_registration(message: types.Message, state: FSMContext, bot: Bot):
    """Тонкая обёртка (Phase 21, 21-08, Pattern 4): данные и статус считает
    `services.registration.reg_finalize.finalize_data`, эффекты (Nextcloud/Sheets/уведомления
    менеджерам/приветствие при auto-approve) — `services.registration.reg_finalize.post_finalize` — тот же
    путь, который зовёт джоба очереди для отправок из Mini App
    (`services/infra/miniapp_outbox.py::_handle_row`, kind `reg_finalized`/`reg_edited`).

    Здесь остаётся то, что не может жить в общем (веб-совместимом) модуле: живой `message`
    (текст-подтверждение делегату уходит в ТОТ ЖЕ чат, откуда пришёл тап «Всё верно» —
    `message.answer`, а не `bot.send_message`, иначе `post_finalize`, вызванный из очереди,
    задвоил бы сообщение при прямом вызове ботом) и retry-friendly обработка сбоя
    `finalize_data` (ночное ревью, находка #4: делегат должен увидеть «нажми ещё раз», а не
    тишину; FSM/`reg_started` остаются нетронутыми для повторного тапа).

    `_single_flight` остаётся как есть — он защищает от двойного тапа ВНУТРИ процесса
    (0.05с окно между проверкой и `add_user`), `claim_reg_draft` ниже — от гонки МЕЖДУ
    поверхностями (чат vs Mini App); они не мешают друг другу."""
    data = await state.get_data()
    uid = message.from_user.id
    username = f"@{message.from_user.username}" if message.from_user.username else "-"

    # Квик 260922-wrg (задача 1, T-wrg-01): страховка на случай обхода /start и rereg_start —
    # если строка пользователя УЖЕ отклонена и resubmit_gate её запрещает, ничего не пишем.
    # Fail-soft читается: сбой get_user деградирует к «нет строки», как и остальные чтения
    # в этой функции — не блокирует легитимную первичную подачу.
    try:
        _existing_user = await get_user(uid)
    except Exception as e:
        logger.error(f"finalize_registration: get_user failed for {uid}: {e}")
        _existing_user = None
    if _existing_user and (_existing_user.get("status") or "approved") == "rejected":
        _rs_ok, _rs_text = await reg_edit_policy.resubmit_gate(_existing_user)
        if not _rs_ok:
            await state.clear()
            await _safe_answer(message, _rs_text, reply_markup=await get_main_menu_kb(uid))
            return

    # Закрытие регистрации на город проверялось только на старте анкеты: кто начал до
    # закрытия, досдавал после (02.10, Питер/Тюмень). Новая подача (строки нет или она
    # отклонена) в закрытый город не сохраняется; правка уже поданной анкеты не гейтится.
    _city = data.get("event_city")
    if _city and (_existing_user is None or (_existing_user.get("status") or "approved") == "rejected"):
        try:
            _city_open = await is_city_registration_open(_city)
        except Exception as e:  # fail-open: сбой чтения настроек не блокирует подачу
            logger.error(f"finalize_registration: city gate failed for {uid}: {e}")
            _city_open = True
        if not _city_open:
            logger.info(f"user={uid} action=registration_blocked_city_closed city={_city}")
            await state.clear()
            from handlers.reg.reg_city_gate import send_city_closed
            await send_city_closed(message, _city)
            return

    # Phase 21 (21-09, T-21-02): бот теперь САМ ведёт reg_drafts (_start_registration_flow +
    # _sync_draft_out/_stamp_reg_step, план 21-09) — claim_reg_draft обычно находит и забирает
    # ту самую строку. Псевдо-черновик из FSM-данных остаётся fallback'ом на случай, если
    # запись когда-то не удалась (fail-soft путь синхронизации) или делегат стартовал совсем
    # без единого ответа. Если строка ЕСТЬ, но занята другим финалом (гонка бота с Mini App) —
    # не пишем поверх, просто выходим (тот же принцип, что и у _single_flight выше).
    flow_id = None
    if (data.get("_draft_kind") or "new") != "edit":
        flow_id = await reg_flow_emit(
            uid, "stepped", channel="telegram", step="submit",
            screen="registration", entry_type="accepted_step", city=_city,
        )
    draft = await claim_reg_draft(uid)
    if draft is None:
        existing = await get_reg_draft(uid)
        if existing is not None:
            logger.warning(f"finalize_registration: draft for {uid} is already submitting elsewhere")
            return
        if data.get("_draft_version") is not None:  # черновик был и исчез: подан другой поверхностью
            from handlers.reg.reg_resume import reply_already_submitted
            return await reply_already_submitted(message, state)
        draft = {"telegram_id": uid, "kind": "new", "answers": dict(data), "updated_by": "bot"}
    if flow_id:
        meta = dict((draft or {}).get("meta") or {})
        meta["analytics_flow_id"] = flow_id
        meta["analytics_channel"] = "telegram"
        draft = {**draft, "meta": meta}

    try:
        second = (draft.get("meta") or {}).get("natco_second")
        if second or data.get("_natco_second"):
            from database.db import release_reg_draft
            from handlers.reg.reg_flow import edit_consent_steps
            try:
                if (not second or second != data.get("_natco_second")
                        or draft.get("kind") != "new" or second != draft.get("participant_type")
                        or second != data.get("participant_type")
                        or not await dual.available(second) or second != await dual.get_target(_existing_user)
                        or draft.get("step") != reg_engine.STEP_DONE
                        or not draft["answers"].get("full_name")
                        or await edit_consent_steps(uid, data.get("event_city"))):
                    await release_reg_draft(uid)
                    await message.answer("Анкета или условия регистрации изменились. Нажми /start.")
                    return
                if second == "elections":
                    return await dual.finish_election(message, state, draft, username)
            except Exception:
                await release_reg_draft(uid)
                raise
        result = await finalize_data(uid, username, draft)
    except Exception as e:
        # Ночное ревью, находка #4: падение НЕ должно быть тихим — заявка не сохранена,
        # делегат обязан увидеть, что нажать ещё раз, а не решить, что зарегистрировался.
        # FSM остаётся в Registration.confirm (state.clear() ниже не выполняется), reg_started
        # не тронут — регистрация действительно не завершена, догонялка должна продолжать
        # работать. Клавиатуру прикладываем заново: one-time клава уже сложилась.
        logger.error(f"finalize_data failed for {uid}: {e}")
        await _safe_answer(
            message,
            "Не получилось сохранить заявку — техническая ошибка на нашей стороне. "
            "Ответы не потерялись: подождите минуту и нажмите «Всё верно» ещё раз. "
            "Если не выйдет и со второго раза — напишите организаторам.",
            reply_markup=get_confirm_kb(),
        )
        return

    if result.get("resubmit_denied"):
        await state.clear()
        await _safe_answer(message, (await reg_edit_policy.resubmit_gate(_existing_user))[1] or "", reply_markup=await get_main_menu_kb(uid))
        return

    # Заявка сохранена. Закрываем анкету до автоодобрения, которое при одном
    # тарифе переводит этот же FSM в ожидание чека.
    await state.clear()
    await post_finalize(
        bot, uid, result["mode"],
        changed_columns=result.get("changed_columns"),
        remoderated=result.get("remoderated", False),
        resubmitted=result.get("resubmitted", False),
        resume_file_id=result.get("resume_file_id"),
        resume_file_name=result.get("resume_file_name"),
        resume_text=data.get("resume_text"),
    )

    logger.info(
        f"user={uid} action=registration_complete "
        f"mode={await get_setting('registration_mode') or 'short'} name={data.get('full_name')!r}"
    )

    # Правило автоотказа уже отклонило заявку и прислало делегату текст отказа (эффекты
    # финала). «Поздравляем, заявка принята» и оффер реф-ссылки поверх отказа противоречат ему.
    if result.get("auto_rejected"):
        return
    if result["mode"] == "new":
        try:
            submitted = await get_setting_for_city("reg_complete_text", data.get("event_city")) or DEFAULT_REG_COMPLETE_TEXT
        except Exception as e:
            logger.error(f"get_setting_for_city(reg_complete_text) failed for {uid}: {e}")
            submitted = await get_setting("reg_complete_text") or DEFAULT_REG_COMPLETE_TEXT
        if result.get("status") == "approved" and submitted == DEFAULT_REG_COMPLETE_TEXT:
            submitted = "✅ Заявка одобрена!"
    else:
        # Phase 21 (21-08, D-10/D-12): правка одобренной/pending/rejected анкеты — сегодня
        # только гипотетический путь для чата (сам мастер правки живёт в Mini App, D-26), но
        # обёртка обязана вести себя корректно, если черновик правки когда-нибудь придёт сюда.
        submitted = await resolve_delegate_text(
            result["mode"], remoderated=result.get("remoderated", False),
            resubmitted=result.get("resubmitted", False), event_city=data.get("event_city"),
        ) or DEFAULT_REG_COMPLETE_TEXT
    if result.get("status") == "pending":
        from services.registration.reg_finalize import ensure_pending_review
        lang, tr_map = await reg_i18n.ctx_for(message)
        submitted = reg_i18n.tr_text(submitted, lang, tr_map)
        submitted = ensure_pending_review(submitted, lang=lang, tr_map=tr_map)
    menu_kb = await get_main_menu_kb(uid)
    await _safe_answer(message, await msp_entry.conference_outro(submitted), reply_markup=menu_kb, parse_mode="HTML")
    await dual.offer(message, uid)
    if result["mode"] == "new":
        from handlers.reg.reg_channel import offer_channel_cta
        await offer_channel_cta(message, data.get("event_city"))
        try:
            from handlers.reg import reg_ambassador  # ленивый импорт шва (SU-07)
            await reg_ambassador.offer_ref_link(message, uid, data.get("event_city"))
        except Exception as e:
            logger.error(f"offer_ref_link failed for {uid}: {e}")


# Phase 13 REFAC (13-03, REFAC-02): seam imports trigger decoration of the moved handler
# blocks on THIS module's shared `router` object. Order is load-bearing (T-13-04): reg_flow
# (entry/forks/consent/generic-input, originally right after cmd_start) MUST import before
# reg_steps (the per-state process_* block, originally last in the file) to reproduce the
# exact original handler registration order.
from handlers.reg import dual  # noqa: E402
from handlers.reg import reg_flow  # noqa: E402
from handlers.reg import reg_steps  # noqa: E402
from handlers.reg.reg_consent import maybe_offer_consent_recollect  # noqa: E402  -- quick 260822: пересогласие новой редакции

# Phase 27 (27-04, LANG-01): imported right after reg_consent, BEFORE reg_resume/reg_handoff —
# its message handler (menu_lang_open) lands LAST among registration.router's message handlers
# (reg_flow/reg_steps already registered theirs above), its callback (lang_pick_choose) lands
# right after consent_renew_accept and before reg_resume's callbacks (golden snapshot order).
from handlers.reg import reg_lang  # noqa: E402, F401

# Phase 21 (21-09): imported LAST — its callback_query handlers (reg_resume:*) register at the
# very TAIL of registration.router (after consent_renew_accept), so the golden order+filter
# snapshot only ever gets APPENDED to, never reordered.
from handlers.reg import reg_resume  # noqa: E402

# Quick 260904-3vm (эстафета): imported LAST OF ALL — registers RegHandoffGuard as OUTER
# middleware on registration.router (message + callback_query) and the reg_handoff:to_bot
# callback at the very TAIL, same seam pattern as reg_resume just above.
from handlers.reg import reg_handoff  # noqa: E402

# Phase 28 (28-02, SU-01/SU-04): imported AFTER reg_handoff — its four message handlers
# (mini_projects/mini_portfolio/mini_direction/case_optin; resume_link is show-only in this
# plan) land at the very TAIL of registration.router, so the golden order+filter snapshot
# (tests/test_refac_snapshot_260816.py) only gets APPENDED to, never reordered.
from handlers.reg import reg_extra_steps  # noqa: E402, F401

# Phase 28 (28-05, SU-04): imported AFTER reg_extra_steps — regfork:*/Registration.resume_link
# handlers land at the very TAIL of registration.router (after mini_projects/mini_portfolio/
# mini_direction/case_optin above), golden order+filter snapshot only gets APPENDED to.
from handlers.reg import reg_resume_fork  # noqa: E402, F401

# Phase 28 (28-06, SU-07): imported LAST — regamb:want/regamb:later handlers land at the very
# TAIL of registration.router, golden order+filter snapshot only gets APPENDED to.
from handlers.reg import reg_ambassador  # noqa: E402, F401

# Phase 30 (30-06, A2-01/03/04/05): imported AFTER reg_ambassador — reglookup:*/regedu:*/
# regrepeat:* handlers land at the very TAIL of registration.router, golden order+filter
# snapshot only gets APPENDED to. `_ask_step` above calls into these three lazily (dispatcher),
# the import here only registers their message/callback_query handlers on the shared router.
from handlers.reg import reg_types_lookup  # noqa: E402, F401
from handlers.reg import reg_types_composite  # noqa: E402, F401
from handlers.reg import reg_types_repeatable  # noqa: E402, F401

# Ночь 09.10: «Всё-таки заполнить анкету» менеджера — callback в самом хвосте router.
from handlers.reg import reg_manager_start  # noqa: E402, F401
