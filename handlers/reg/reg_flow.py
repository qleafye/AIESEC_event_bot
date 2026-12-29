"""Phase 13 REFAC (13-03, REFAC-02): registration entry/forks/consent/generic-input handlers.

Extracted from handlers/registration.py (party_pick through process_consent_ignore -- the
fork taps, cancel confirmation, confirm/resume steps, the generic date/select/multi-select
input handlers, ambassador and consent) to keep registration.py under the ~800-line
guideline (CONCERNS.md). Every handler here decorates the SAME shared `router` object
defined in handlers/registration.py -- imported below, not redefined -- so main.py (which
includes registration.router by object reference) never changes.

Import order matters (T-13-04): this module is imported from the bottom of
handlers/registration.py BEFORE `handlers.reg.reg_steps`, matching this block's original
position immediately after cmd_start/the FSM engine and immediately before the per-state
process_* step block.

Behavior is byte-for-byte unchanged from the pre-move code -- every handler body below is a
verbatim relocation, not a rewrite.
"""
import logging

from aiogram import Bot, F, types
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from config import config
from database.db import get_user, get_setting, record_user_consent, delete_reg_draft
from database.db import get_user_consent_versions
# Квик 260914-k74 (LEAK-01): набор колонок резюме для снимка process_confirm_edit — тот же
# источник правды, которым уже пользуется reg_engine.has_prior_resume, второй список не заводим.
from database.db import RESUME_RECALL_COLUMNS
from domain.settings.schema import get_setting_typed
from services.registration.consent import tapped_button_text
from domain.cities import (
    CITIES, current_consent_version, is_city_registration_open, get_setting_typed_for_city,
)
from handlers.states import Registration
from keyboards.builders import get_confirm_kb, get_main_menu_kb
from handlers.registration import (
    router,
    _PARTY_TAG_MAP, MULTI_CONFIG,
    _start_registration_flow, _is_returning_row,
    _city_fork_then_continue, _continue_after_city,
    _consent_key_matches, _ask_step_or_recall, _ask_full_name,
    finalize_registration, _advance, _get_options, _multi_kb,
    _is_allowed_resume, _resume_too_large, _err_kb,
)
# Phase 21 (21-06, FORM-SYNC-01): validate_answer — единая проверка для чата бота и Mini App.
from domain.regform.engine import validate_answer, validate_date_range as _validate_date_range
# Квик 260914-k74 (LEAK-01): карта step_key -> колонка users для снимка process_confirm_edit —
# тот же источник, что у reg_engine.prior_answers_for/recall_keep, второй литерал не заводим.
from domain.regform.engine import STEP_TO_COLUMN
# Квик 260919-u7e (находка #2): набор колонок шага резюме (включая `resume_file_name`, которой
# нет в `RESUME_RECALL_COLUMNS` — она никогда не жила в `users`, только в reg_drafts/FSM) для
# того же снимка -- см. докстринг ниже у `recall_columns`.
from domain.regform.engine import columns_for_step, get_consent_steps
from domain.regform.consent_pdf import attachment as consent_attachment
# Gap closure фазы 21: тексты ошибок тапа по развилке — из движка (те же, что получает PATCH
# из Mini App), не локальные литералы.
from domain.regform.engine import CITY_CHOICE_INVALID_TEXT, CITY_CLOSED_TEXT, PARTY_CLOSED_TEXT
# Phase 25 (CITYQ-02): режим приёма резюме («файл или текст» / «только текст») по городу
# делегата — общий резолвер движка, гейт на входе в шаг документа.
from domain.regform.engine import resume_mode
from domain.regform.engine import resume_formats_label
# Phase 28 (28-03, SU-02, A-06): лимит мультивыбора — читает движок, текст ошибки из реестра
# (не второй литерал рядом с reg_multi_limit_error_text).
from domain.regform.engine import multi_max
# Phase 27 (27-05, LANG-02/LANG-06/LANG-08): say()/tr_for() переводят делегатские отправки
# этого шва на отправке; служебные слова фильтров (CANCEL_WORDS/CONFIRM_WORDS/EDIT_WORDS) —
# ярус A i18n_ui_en, не второй список литералов.
from handlers.i18n import reg_i18n
from domain.i18n.ui_en import CANCEL_WORDS, CONFIRM_WORDS, EDIT_WORDS
from services.registration import reg_edit_policy  # Квик 260922-wrg: гейт повторной подачи после отказа

logger = logging.getLogger(__name__)


@router.callback_query(F.data.startswith("party_pick:"))
async def party_pick(callback: types.CallbackQuery, state: FSMContext):
    """D-10 fork tap. The token is mapped through the SAME _PARTY_TAG_MAP the deep-link
    extractor uses (T-05-04-01: one closed token vocabulary, so no arbitrary track value can
    reach _start_registration_flow) — an unmapped token is rejected and answered, not routed
    anywhere. The party_enabled gate is re-checked here since the setting can flip between
    the fork being rendered and the user tapping it."""
    token = callback.data.split(":", 1)[1]
    if token == "full":
        chosen_track = None
    elif token in _PARTY_TAG_MAP:
        chosen_track = _PARTY_TAG_MAP[token]
    else:
        await callback.answer(await reg_i18n.tr_for(callback, CITY_CHOICE_INVALID_TEXT), show_alert=True)
        return

    if chosen_track and await get_setting_typed("party_enabled") != "on":  # REG-02: registry-backed
        # Render-then-flip window (T-05-04-01): the track closed between render and tap.
        await callback.answer(await reg_i18n.tr_for(callback, PARTY_CLOSED_TEXT), show_alert=True)
        return

    await callback.answer()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    # callback.message.from_user is the BOT — swap in the tapping user, same fix as
    # party_fallback_full (T-05-01 deviation), so mark_reg_started records the right id.
    tap_message = callback.message.model_copy(update={"from_user": callback.from_user})
    await _start_registration_flow(tap_message, state, participant_type=chosen_track)


@router.callback_query(F.data == "admin_rereg")
async def admin_rereg(callback: types.CallbackQuery, state: FSMContext):
    """quick-260817-4pj: admin-only re-registration entry point, replaces the old
    admin-rereg reply-keyboard FSM flow. registration.router is NOT covered by
    CapabilityMiddleware (it only sits on admin.router), so the ADMIN_IDS check below is the
    sole guard — anyone who guessed this callback_data could otherwise reset their own FSM and
    start a registration (T-4pj-01)."""
    if callback.from_user.id not in config.ADMIN_IDS:
        # Phase 27 (27-05): НЕ переводим — админский гейт (кто угодно с угаданным callback_data
        # получает отказ), не делегатская анкета (LANG-08 boundary: админка не переводится).
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    await callback.answer()
    await state.clear()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    # callback.message.from_user is the BOT — swap in the tapping admin, same fix as
    # party_fallback_full, so mark_reg_started records the tapping admin's id (T-4pj-02).
    tap_message = callback.message.model_copy(update={"from_user": callback.from_user})
    # UAT 19.08: раньше admin_rereg шёл сразу в _start_registration_flow, минуя форк города
    # (при включённых городах админ не мог выбрать город при переереге). Идём тем же путём,
    # что и rereg_start ниже: город → форк вечеринки → старт анкеты.
    data = await state.get_data()
    await _city_fork_then_continue(
        tap_message,
        state,
        data.get("event_city"),
        data.get("referrer_id"),
        data.get("source"),
        data.get("participant_type") if data.get("_track_from_link") else None,
        None,
    )


@router.callback_query(F.data == "rereg_start")
async def rereg_start(callback: types.CallbackQuery, state: FSMContext):
    """Phase 07.3 (RET-02/T-073-03-01): registration.router is NOT covered by
    CapabilityMiddleware (only admin.router is) — same posture as admin_rereg above. Anyone who
    guessed this callback_data could otherwise reset a returning delegate's own FSM without
    actually being a returning delegate, so this handler re-verifies the TAPPER (never anything
    from the callback payload) against `_is_returning_row` before doing anything else."""
    user = await get_user(callback.from_user.id)
    event_season = await get_setting("event_season")
    if not _is_returning_row(user, event_season):
        await callback.answer(
            await reg_i18n.tr_for(callback, "Ты уже зарегистрирован(а) на этот сезон"),
            show_alert=True,
        )
        return
    # Квик 260922-wrg (задача 1, T-wrg-01): resubmit_gate читает СНОВА ту же строку user,
    # уже загруженную ПО ТАПНУВШЕМУ выше — при запрете FSM не трогаем вовсе (не state.clear
    # ниже, не _prior_answers), делегат остаётся с прежним экраном и алертом закрытия.
    _rs_ok, _rs_text = await reg_edit_policy.resubmit_gate(user)
    if not _rs_ok:
        await callback.answer((_rs_text or "")[:200], show_alert=True)
        return
    await callback.answer()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    # T-073-03-02: the snapshot is taken ONLY from the tapping user's OWN row, fetched above by
    # callback.from_user.id — never from any callback/deep-link parameter, so a crafted
    # callback_data can never pull someone else's prior answers into this session.
    await state.update_data(_prior_answers=dict(user))
    # callback.message.from_user is the BOT, not the tapping delegate — same fix as admin_rereg
    # above (T-4pj-02), so mark_reg_started/attribution downstream records the tapper's own id.
    tap_message = callback.message.model_copy(update={"from_user": callback.from_user})
    data = await state.get_data()
    await _city_fork_then_continue(
        tap_message,
        state,
        data.get("event_city"),
        data.get("referrer_id"),
        data.get("source"),
        data.get("participant_type") if data.get("_track_from_link") else None,
        None,
    )


@router.callback_query(F.data == "party_fallback_full")
async def party_fallback_full(callback: types.CallbackQuery, state: FSMContext):
    """D-11a explicit opt-in: the ONLY way out of the "party closed" message. Starts the
    ordinary full flow (participant_type left at its default 'full') — never sets a party
    track, carries no user-supplied parameters (T-05-01-03)."""
    await callback.answer()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    # callback.message.from_user is the BOT (it authored that message) — swap in the actual
    # tapping user (callback.from_user) so mark_reg_started records the right telegram_id.
    # model_copy() preserves the bound _bot private attr, so .answer() still works.
    tap_message = callback.message.model_copy(update={"from_user": callback.from_user})
    await _start_registration_flow(tap_message, state)


@router.callback_query(F.data.startswith("city_pick:"))
async def city_pick(callback: types.CallbackQuery, state: FSMContext, bot: Bot | None = None):
    """CITY-03 city-screen tap. The code is checked against the CLOSED CITIES vocabulary
    (T-071-09: no crafted callback payload can select a city outside the registry) before any
    action; is_city_registration_open is re-checked AFTER render (T-071-10, render-then-flip
    window — same pattern as party_pick's party_enabled re-check; квик 260923-p37 (T-p37-02)
    widened this re-check from is_city_enabled to also catch a date-close that landed between
    the screen being drawn and this tap). Continues through the SAME _continue_after_city tail
    cmd_start uses, so the party fork still fires if applicable and referrer/source attribution
    (persisted into FSM by cmd_start before showing this screen) is picked back up there, not
    passed again here."""
    code = callback.data.split(":", 1)[1]
    if code not in {c["code"] for c in CITIES}:
        await callback.answer(await reg_i18n.tr_for(callback, CITY_CHOICE_INVALID_TEXT), show_alert=True)
        return

    if not await is_city_registration_open(code):
        await callback.answer(await reg_i18n.tr_for(callback, CITY_CLOSED_TEXT), show_alert=True)
        return
    # Приёмка 09.10 (C12): язык спрашивается раньше города — тап до выбора языка его не обходит.
    from handlers.reg.reg_lang import lang_first_gate
    if await lang_first_gate(callback, state):
        return

    await callback.answer()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    # callback.message.from_user is the BOT — swap in the tapping user, same fix as party_pick.
    from handlers.reg.reg_city_gate import confirm_city_choice
    await confirm_city_choice(callback.message, code)
    tap_message = callback.message.model_copy(update={"from_user": callback.from_user})
    data = await state.get_data()
    if data.get("_resume_after_city"):
        # Квик 27.09: город спрашивали посреди продолжения черновика (`resume_from_draft`) —
        # пишем выбранный город в ЭТОТ черновик и продолжаем его, а не начинаем анкету заново.
        from database.db import get_reg_draft, upsert_reg_draft
        from handlers.reg.reg_resume import resume_from_draft
        draft = await get_reg_draft(callback.from_user.id)
        if draft:
            await upsert_reg_draft(
                callback.from_user.id, kind=draft.get("kind") or "new", event_city=code, source="bot",
            )
            await resume_from_draft(
                tap_message, state, bot or getattr(callback, "bot", None),
                await get_reg_draft(callback.from_user.id),
            )
            return
    pending_track = data.get("participant_type")
    await _continue_after_city(tap_message, state, code, None, None, pending_track, None)


_CANCEL_CONFIRM_KB = InlineKeyboardMarkup(inline_keyboard=[[
    InlineKeyboardButton(text="Да, отменить", callback_data="reg_cancel_yes"),
    InlineKeyboardButton(text="Нет, продолжить", callback_data="reg_cancel_no"),
]])

_CANCEL_KEEP_TEXT = "Изменения отменены — анкета осталась прежней."
_CANCEL_WIPE_TEXT = "Регистрация отменена. Чтобы начать заново, отправь /start."


async def _cancel_keeps_application(state: FSMContext, user_id: int) -> bool:
    data = await state.get_data()
    if data.get("_draft_kind") == "edit":
        return True
    try:
        from domain.regform.engine import has_submitted_anketa
        user = await get_user(user_id)
        season = await get_setting_typed("event_season") or None
        return has_submitted_anketa(user, season)
    except Exception as e:
        logger.error(f"cancel keep-check failed for {user_id}: {e}")
        return False


async def opening_consent_steps(message, *, editing: bool, referrer_id, city, new_steps):
    """Opening line, then the consent steps this pass still asks."""
    from handlers.registration import _safe_answer
    if editing:
        text = (
            "Обновляем анкету. Заявка останется прежней, пока ты не отправишь изменения."
            if not referrer_id
            else "Обновляем анкету по приглашению друга. Заявка останется прежней, пока ты не отправишь изменения."
        )
        await _safe_answer(message, text)
        return await edit_consent_steps(message.from_user.id, city)
    text = (
        "Отлично, начинаем регистрацию."
        if not referrer_id
        else "Отлично, ты пришёл по приглашению друга. Начинаем регистрацию."
    )
    await _safe_answer(message, text)
    return await new_steps(city)


class ConsentLookupError(Exception):
    """Current consent steps could not be loaded. The caller must not open the form."""


async def edit_consent_steps(user_id: int, city_code: str | None) -> list[str]:
    """Consent steps still outstanding at the current version.

    A version or signature read failure still asks every current step. If the
    step list itself cannot be loaded, raise ConsentLookupError.
    """
    try:
        version = await current_consent_version(city_code)
        signed = {key for key, ver in await get_user_consent_versions(user_id) if ver == version}
    except Exception as e:
        logger.error(f"edit consent filter failed for {user_id}: {e}")
        signed = set()
    try:
        steps = await get_consent_steps(city_code)
    except Exception as e:
        logger.error(f"edit consent steps failed for {user_id}: {e}")
        raise ConsentLookupError from e
    return [step for step in steps if step.split(":", 1)[1] not in signed]


# Phase 27 (27-05, LANG-06): CANCEL_WORDS = {"Отмена", "Cancel", "/cancel"} — тот же набор,
# выведенный из UI_EN (ярус A), а не второй список литералов рядом с ним.
@router.message(StateFilter(Registration), F.text.in_(CANCEL_WORDS))
async def cancel_registration(message: types.Message, state: FSMContext):
    # Confirm before wiping the form — one accidental tap on the «Отмена» reply
    # button used to drop the whole registration with no undo. State is left intact
    # so «Нет, продолжить» resumes exactly where the user was.
    if await _cancel_keeps_application(state, message.from_user.id):
        prompt = "Точно отменить изменения? Заявка останется прежней."
    else:
        prompt = "Точно отменить регистрацию? Все введённые ответы сотрутся."
    await reg_i18n.say(message, prompt, reply_markup=_CANCEL_CONFIRM_KB)


@router.callback_query(F.data == "reg_cancel_yes", StateFilter(Registration))
async def cancel_registration_confirm(callback: types.CallbackQuery, state: FSMContext):
    # WR-05: state-scoped so a stale "Точно отменить?" button can only clear an active
    # registration — never wipe unrelated FSM state (e.g. an admin mid-broadcast/settings).
    keeps = await _cancel_keeps_application(state, callback.from_user.id)
    if not keeps:
        from handlers.registration import reg_flow_emit
        await reg_flow_emit(
            callback.from_user.id, "cancelled", channel="telegram",
            step="cancel", screen="registration", button="reg_cancel_yes",
            entry_type="button",
        )
    await state.clear()
    # Phase 21 (21-09, Pattern 3): an abandoned draft must not linger and be offered back via
    # a later /start — fail-soft, an idempotent no-op if the row is already gone.
    try:
        await delete_reg_draft(callback.from_user.id)
    except Exception as e:
        logger.error(f"delete_reg_draft failed on cancel for {callback.from_user.id}: {e}")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    # UAT 19.08: при отмене повторной регистрации (rereg) у делегата есть строка в БД и
    # главное меню ему положено; новичку меню тоже не мешает — кнопки упираются в
    # ensure_registered («сначала /start»). Раньше ReplyKeyboardRemove оставлял без меню.
    await reg_i18n.say(
        callback.message,
        _CANCEL_KEEP_TEXT if keeps else _CANCEL_WIPE_TEXT,
        reply_markup=await get_main_menu_kb(callback.from_user.id),
    )
    await callback.answer()


@router.callback_query(F.data == "reg_cancel_no", StateFilter(Registration))
async def cancel_registration_dismiss(callback: types.CallbackQuery):
    # Keep the FSM state untouched — the current step's question is still above, so
    # the user just carries on answering it.
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.answer(await reg_i18n.tr_for(callback, "Продолжаем 👍"))


# --- QW-01 confirmation step ---

# Phase 27 (27-05, LANG-06): CONFIRM_WORDS/EDIT_WORDS = {"Всё верно"/"Looks good"} и
# {"Изменить"/"Edit"} — выведены из UI_EN, не второй список литералов.
@router.message(Registration.confirm, F.text.in_(CONFIRM_WORDS))
async def process_confirm_ok(message: types.Message, state: FSMContext, bot: Bot):
    await finalize_registration(message, state, bot)


@router.message(Registration.confirm, F.text.in_(EDIT_WORDS))
async def process_confirm_edit(message: types.Message, state: FSMContext):
    # Квик 260914-k74 (LEAK-01): «Изменить» на сводке больше НЕ рестарт всей анкеты — прод
    # 05-14.09 насчитал 175 таких рестартов, 19 делегатов бросили анкету на полпути, увидев
    # снова пустой первый вопрос. Полный сброс по-прежнему доступен другим путём («Отмена» на
    # клавиатуре подтверждения + повторный /start) — эта кнопка его не заменяет и не трогает.
    # «Изменить» теперь ведёт тем же recall-механизмом, каким уже проходит возвращенец
    # (rereg_start, reg_flow.py:129) — снимок текущих (ещё не сохранённых в БД) ответов кладётся
    # в `_prior_answers`, и _start_registration_flow переносит его через state.clear() штатным
    # приёмом saved_prior (handlers/registration.py ~1525/~1549).
    data = await state.get_data()
    # Набор колонок — тот же, что использует prior_answers_for/has_prior_resume: шаги движка
    # (STEP_TO_COLUMN) плюс колонки резюме (RESUME_RECALL_COLUMNS). Второй список литералов не
    # заводим. Служебные `_`-ключи и `season` в снимок не попадают — их нет ни в одном из наборов.
    # Квик 260919-u7e (находка #2): плюс `columns_for_step("resume")` -- `RESUME_RECALL_COLUMNS`
    # само по себе не содержит `resume_file_name` (её нет в `users`, только в reg_drafts/FSM),
    # а `handlers/registration.py::recall_keep` теперь восстанавливает резюме именно по этому
    # набору колонок из `_prior_answers` -- без неё «Оставить прошлое резюме» после файлового
    # ответа терял бы расширение файла (Nextcloud-загрузка резюме без имени/расширения).
    recall_columns = set(STEP_TO_COLUMN.values()) | set(RESUME_RECALL_COLUMNS) | set(columns_for_step("resume"))
    # Приёмка 09.10: пропущенный ответ («-») тоже в снимке — на правке он показывается
    # «Прошлый ответ: не указан / Оставить», а не новым вопросом (`prior_answers_for`).
    snapshot = {
        column: data[column]
        for column in recall_columns
        if data.get(column) not in (None, "")
    }
    # Маркер живёт ВНУТРИ снимка (не отдельным FSM-ключом): так он бесплатно переживает
    # state.clear() вместе с остальным `_prior_answers` и не требует своего saved_x-блока в
    # _start_registration_flow. reg_finalize.py проверяет его, чтобы НЕ выставлять prev_season —
    # это текущие ответы этой же анкеты, а не прошлый сезон (T-k74-02: маркер только сужает
    # права, подделать его снаружи нельзя — `_prior_answers` не пишется в reg_drafts и не
    # приходит из Mini App).
    snapshot["_from_confirm"] = True
    await state.update_data(_prior_answers=snapshot)
    await _start_registration_flow(message, state)


@router.message(Registration.confirm)
async def process_confirm_other(message: types.Message, state: FSMContext):
    """Приёмка 09.10 (C10b): всё, кроме «Всё верно»/«Изменить», на сводке раньше уходило в
    тишину. Подсказка и та же клавиатура; состояние и ответы не трогаем."""
    await reg_i18n.say(
        message, "Нажми «Всё верно», чтобы отправить анкету, или «Изменить», чтобы поправить ответы.",
        reply_markup=get_confirm_kb(),
    )


async def start_confirm_edit(message: types.Message, state: FSMContext) -> None:
    """Приёмка 09.10: «Изменить» на сводке выглядел как перезапуск анкеты — «Отлично, начинаем
    регистрацию.» и снова согласие на обработку ПД; на проде из-за такого вида бросали анкету
    (14.09). Зовётся из `_start_registration_flow` (маркер `_from_confirm` в снимке) ПОСЛЕ того,
    как он перенёс ответы через state.clear() и обновил черновик, — сохранность ответов та же.
    Согласие спрашивается снова, только если его подписи текущей редакции в базе нет. Сбой
    чтения — сразу ФИО: согласие уже дано при первой подаче, а прогон по всем согласиям заново
    выглядел бы тем самым перезапуском (и исключение не должно оставить делегата без ответа)."""
    await reg_i18n.say(message, "Давай поправим ответы — пройдём по ним по очереди.")
    try:
        edit_user = await get_user(message.from_user.id)
        edit_city = (edit_user or {}).get("event_city")
        version = await current_consent_version(edit_city)
        signed = {key for key, ver in await get_user_consent_versions(message.from_user.id) if ver == version}
        pending = [s for s in await get_consent_steps(edit_city) if s.split(":", 1)[1] not in signed]
    except Exception as e:
        logger.error(f"start_confirm_edit: consent read failed for {message.from_user.id}: {e}")
        pending = []
    if pending:
        await state.update_data(_consent_queue=pending, _consent_i=0)
        await _ask_step_or_recall(pending[0], message, state, 1, len(pending))
    else:
        await _ask_full_name(message, state)


# --- QW-03 resume upload step ---

async def _skip_retired_resume(message, state, data):
    """Old Telegram prompts remain clickable after the SPb question is retired."""
    if (data.get("event_city") != "spb" or data.get("_draft_kind") != "new"
            or data.get("_draft_version") is None or data.get("participant_type") != "full"
            or await get_setting("event_season") != "YouLead 2027"):
        return False
    from domain.regform.engine import enabled_steps, step_on_enabled_list, STEP_DONE
    enabled = await enabled_steps(data)
    target = step_on_enabled_list("resume", enabled)
    if target in ("resume", None):
        return False
    await reg_i18n.say(message, "Резюме больше не требуется. Продолжим анкету.")
    if target == STEP_DONE:
        from handlers.reg.reg_summary import show_summary
        await show_summary(message, state, data)
    else:
        position = enabled.index(target) + 1
        await state.update_data(_reg_step=position, _reg_total=len(enabled))
        await _ask_step_or_recall(target, message, state, position, len(enabled))
    return True


@router.message(Registration.resume, F.document)
async def process_resume(message: types.Message, state: FSMContext, bot: Bot):
    # Файл резюме — своя форма входа (имя файла/размер, не «сырой текст»), поэтому не через
    # validate_answer: is_allowed_resume/resume_too_large — прямой перенос в domain/regform/engine.py.
    # Phase 25 (CITYQ-02): режим «только текст» по городу делегата — гейт ДО проверок формата
    # и размера, файл не принимается вовсе, resume_file_id в FSM не пишется, шаг остаётся на
    # месте — делегат отвечает текстом, его ловит process_resume_text ниже.
    data = await state.get_data()
    if await _skip_retired_resume(message, state, data):
        return
    if await resume_mode(data.get("event_city")) == "text_only":
        await reg_i18n.say(message, await get_setting_typed_for_city("reg_form_resume_text_only_text", data.get("event_city")))
        return
    if not _is_allowed_resume(message.document.file_name):
        # Тот же ключ реестра, что у Mini App; `{formats}` — после перевода (tr_fmt), say()
        # повторно переводит уже готовую строку — она вернётся как есть.
        lang, tr_map = await reg_i18n.ctx_for(message)
        text = reg_i18n.tr_fmt_keyed(
            "reg_form_resume_wrong_type_text",
            await get_setting_typed_for_city("reg_form_resume_wrong_type_text", data.get("event_city")) or "",
            lang, tr_map,
            formats=resume_formats_label(),
        )
        await reg_i18n.say(message, text)
        return
    if _resume_too_large(message.document.file_size):
        await reg_i18n.say(message, "❌ Файл слишком большой (максимум 10 МБ). Прикрепи резюме меньшего размера.")
        return
    # file_id only, no download (D-10). Keep the original file name in FSM (non-persisted,
    # no DB/sheet column) so the Nextcloud upload preserves the real .pdf/.docx extension.
    await state.update_data(
        resume_file_id=message.document.file_id,
        resume_file_name=message.document.file_name,
    )
    await _advance("resume", message, state, bot)


@router.message(Registration.resume, F.text)
async def process_resume_text(message: types.Message, state: FSMContext, bot: Bot):
    # Tatiana: резюме можно либо файлом, либо текстом. Обязательно (без «Пропустить»).
    # Phase 28 (28-05, SU-04, T-28-05-03): в режиме fork свободный текст мимо кнопок развилки
    # БОЛЬШЕ НЕ становится резюме молча — иначе делегат, приславший текст вместо тапа по
    # кнопке, записывался бы способом, которого не выбирал (`resume_type` в FSM не проставлен
    # вовсе). Гейт ПЕРЕД `validate_answer` — тот же порядок, что у `text_only` ниже (гейт режима
    # первым, обычная валидация — только если режим её не перехватил).
    # Владелец 17.09 (четвёртая ветка «Написать текстом»): ИСКЛЮЧЕНИЕ из этого гейта — делегат
    # уже тапнул «✍️ Написать текстом» (`resume_type == "text"`, `reg_resume_fork.py::
    # _ask_text_branch` поставила это ДО показа вопроса) и теперь отвечает именно текстом на
    # ОЖИДАЕМЫЙ вопрос — здесь текст обязан пройти в validate_answer, а не словить «выбери
    # кнопкой».
    data = await state.get_data()
    if await _skip_retired_resume(message, state, data):
        return
    if await resume_mode(data.get("event_city")) == "fork" and data.get("resume_type") != "text":
        await reg_i18n.say(message, await get_setting_typed_for_city("reg_resume_fork_pick_hint_text", data.get("event_city")))
        return
    value, err = validate_answer("resume", message.text, saved=data.get("resume_text"))
    if err:
        await reg_i18n.say(message, err)
        return
    await state.update_data(resume_text=value)
    await _advance("resume", message, state, bot)


@router.message(Registration.resume)
async def process_resume_invalid(message: types.Message, state: FSMContext):
    # Neither a document nor text (sticker/photo/etc.) — re-prompt, never crash (D-10).
    # Phase 25 (CITYQ-02): режим «только текст» — тот же реестровый текст, что и у гейта
    # документа (один источник формулировки на всё событие), не отдельный литерал про файл.
    data = await state.get_data()
    if await _skip_retired_resume(message, state, data):
        return
    if await resume_mode(data.get("event_city")) == "text_only":
        await reg_i18n.say(message, await get_setting_typed_for_city("reg_form_resume_text_only_text", data.get("event_city")))
        return
    # Phase 28 (28-05, SU-04): fork-режим — та же подсказка «выбери кнопкой», что и у
    # свободного текста в process_resume_text (стикер/фото мимо кнопок — тот же промах).
    # Владелец 17.09: на ветке «Написать текстом» (`resume_type == "text"`) промах — не «мимо
    # кнопок» (кнопка уже нажата), а стикер/фото вместо текста — своя формулировка.
    if await resume_mode(data.get("event_city")) == "fork":
        if data.get("resume_type") == "text":
            await reg_i18n.say(message, await get_setting_typed_for_city("reg_resume_fork_text_invalid_text", data.get("event_city")))
            return
        await reg_i18n.say(message, await get_setting_typed_for_city("reg_resume_fork_pick_hint_text", data.get("event_city")))
        return
    await reg_i18n.say(message, "Пришли резюме текстом или прикрепи файл (PDF или DOCX).")


# --- Phase 4: date-type step (MOD-02) ---
# _validate_date_range — перенесена в reg_engine.validate_date_range (алиас в блоке импортов
# выше, для обратной совместимости с существующими вызывающими/тестами); process_date_input
# ниже зовёт общий validate_answer (формат + диапазон — обе проверки внутри одной функции).

@router.message(Registration.date_input)
async def process_date_input(message: types.Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    step_key = data.get("_current_date_step", "arrival_date")
    # Phase 27 (27-05 Deviation 4 fix, LANG-06): дата-шаги (arrival_date/birth_date/
    # payment_plan_date) конфигурируются пресет-кнопками (option_pairs может вернуть непустой
    # список для date-типа с preset-вариантами) — та же канонизация ДО validate_answer, что и
    # у _thin_step/_store_choice; у шагов без вариантов option_pairs вернёт [], no-op.
    canon_text = await reg_i18n.canonicalize(message, step_key, message.text, data.get("event_city"))
    value, err = validate_answer(step_key, canon_text, saved=data.get(step_key))
    if err:
        await reg_i18n.say(message, err)
        return
    await state.update_data(**{step_key: value})
    await _advance(step_key, message, state, bot)


# --- YL'26: configurable single-select step ---

@router.message(Registration.select_input)
async def process_select_input(message: types.Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    step_key = data.get("_current_select_step", "study_field")
    # Phase 27 (27-05 Deviation 4 fix, LANG-06): select-шаги (study_field/goal и т.п.) несут
    # вариант-кнопки ровно как _CHOICE_STEPS/_BESPOKE_CHOICE — без канонизации английская
    # подпись («IT and technology») ложится в базу/таблицу молча (UAT 27-05 нашёл именно это
    # на study_field). `_err_kb` смотрит на canon_text — английское «Other» уже канонизировано
    # в «Другое», та же клавиатура «Отмена», что у русского делегата.
    canon_text = await reg_i18n.canonicalize(message, step_key, message.text, data.get("event_city"))
    value, err = validate_answer(step_key, canon_text, saved=data.get(step_key))
    if err:
        await reg_i18n.say(message, err, reply_markup=_err_kb(canon_text))
        return
    await state.update_data(**{step_key: value})
    await _advance(step_key, message, state, bot)


# --- YL'26: configurable multi-select step (inline toggles) ---

async def _multi_options(step_key: str, city_code: str | None = None) -> list[str]:
    opt_key, default = MULTI_CONFIG.get(step_key, (f"{step_key}_options", []))
    return await _get_options(opt_key, default, city_code)


@router.callback_query(F.data.startswith("regmulti:"), Registration.multi_input)
async def process_multi_toggle(callback: types.CallbackQuery, state: FSMContext):
    _, step_key, idx_raw = callback.data.split(":", 2)
    try:
        idx = int(idx_raw)
    except ValueError:
        await callback.answer()
        return
    data = await state.get_data()
    selected = set(data.get(f"_multi_{step_key}", []))
    if idx in selected:
        selected.discard(idx)
    else:
        # Phase 28 (28-03, SU-02, A-06): лимит проверяется ТОЛЬКО на добавление — снять уже
        # выбранный вариант можно всегда (28-UI-SPEC §4). Тап сверх лимита игнорируется
        # СРАЗУ (выбор не мутируется, клавиатура не перерисовывается), а не откатывается
        # после сохранения — лишнего round-trip настройки не делаем.
        limit = await multi_max(step_key)
        if limit is not None and len(selected) >= limit:
            limit_text = await get_setting_typed_for_city("reg_multi_limit_error_text", data.get("event_city"))
            await callback.answer(
                await reg_i18n.tr_for(callback, limit_text.replace("{max}", str(limit))),
                show_alert=True,
            )
            return
        selected.add(idx)
    await state.update_data(**{f"_multi_{step_key}": sorted(selected)})
    options = await _multi_options(step_key, data.get("event_city"))
    # Phase 27 (27-05, Rule 1): edit_reply_markup — не message.answer, say() тут не подходит,
    # но перевод обязателен: без него первичный рендер (_ask_step -> _safe_answer, задача 1)
    # уходит по-английски, а любой тап по чекбоксу тут же откатывает клавиатуру на русский.
    lang, tr_map = await reg_i18n.ctx_for(callback)
    try:
        await callback.message.edit_reply_markup(
            reply_markup=reg_i18n.tr_kb(_multi_kb(step_key, options, selected), lang, tr_map)
        )
    except Exception:
        pass
    await callback.answer()


@router.callback_query(F.data.startswith("regmulti_done:"), Registration.multi_input)
async def process_multi_done(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    step_key = callback.data.split(":", 1)[1]
    data = await state.get_data()
    selected = sorted(set(data.get(f"_multi_{step_key}", [])))
    options = await _multi_options(step_key, data.get("event_city"))
    # Index -> label resolution is UI-specific (depends on the rendered options order) and
    # stays here; validate_answer takes the resolved label list (empty-check + join — same
    # rule as before, now shared with any future multi-typed step, not just goal/formats).
    chosen = [options[i] for i in selected if 0 <= i < len(options)]
    # Phase 28 (28-03, SU-02): второй барьер — на случай, если клавиатура рассинхронизировалась
    # с настройкой лимита, изменённой посреди анкеты (клавиатура строилась раньше, чем
    # менеджер поднял/снял лимит между тапами).
    limit = await multi_max(step_key)
    limit_text = await get_setting_typed_for_city("reg_multi_limit_error_text", data.get("event_city")) if limit is not None else None
    value, err = validate_answer(step_key, chosen, max_select=limit, limit_error_text=limit_text)
    if err:
        await callback.answer(await reg_i18n.tr_for(callback, err), show_alert=True)
        return
    await state.update_data(**{step_key: value})
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.answer(await reg_i18n.tr_for(callback, "Сохранено"))
    await reg_i18n.echo_choice(callback.message, chosen)  # приёмка 09.10: выбор виден в чате
    await _advance(step_key, callback.message, state, bot)


@router.message(Registration.multi_input)
async def process_multi_ignore(message: types.Message):
    await reg_i18n.say(message, "Отмечай варианты кнопками выше и нажми «Готово».")


# --- YL'26: ambassador yes/no ---

@router.message(Registration.ambassador)
async def process_ambassador(message: types.Message, state: FSMContext, bot: Bot):
    # Phase 27 (27-05, Задача 3, LANG-06): пятая и последняя точка канонизации — «Да!»/«Пока
    # нет» это _validate_answer_core-ветка без записи в _CHOICE_STEPS/_BESPOKE_CHOICE, но с
    # тем же риском молчаливой английской записи в is_ambassador_candidate.
    canon_text = await reg_i18n.canonicalize(message, "ambassador", message.text, (await state.get_data()).get("event_city"))
    value, err = validate_answer("ambassador", canon_text)
    if err:
        await reg_i18n.say(message, err)
        return
    await state.update_data(is_ambassador_candidate=value)
    await _advance("ambassador", message, state, bot)


# --- Phase 4: consent steps (MOD-03, CONS-02) ---

@router.callback_query(F.data.startswith("consent_accept:"), Registration.consent_pending)
async def process_consent_accept(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    tapped = callback.data.split(":", 1)[1]
    data = await state.get_data()
    # CR-7: only the currently-active consent may advance the flow. A stale re-tap of an
    # earlier consent card (user scrolled up) carries an old key → ignore silently, record
    # nothing, do not advance. This guarantees every required consent is accepted in order.
    consent_key = data.get("_consent_key")
    consent_city = data.get("event_city")
    if not consent_key:
        await callback.answer()
        return
    _, button_key = await consent_attachment(consent_key, consent_city)
    if not _consent_key_matches(tapped, button_key):
        if tapped.startswith("@") or tapped == consent_key:
            await callback.answer("Документ изменился. Проверь актуальное согласие.", show_alert=True)
            await _ask_step_or_recall(
                f"consent:{consent_key}", callback.message, state,
                data.get("_consent_i", 0) + 1, len(data.get("_consent_queue") or [consent_key]),
            )
            return
        await callback.answer()
        return
    # Quick 260907-4ai: снимок текста НАЖАТОЙ кнопки — читаем markup ДО edit_reply_markup
    # ниже (после него разметки уже нет). Фолбэк — тот же литерал/настройка, что и в
    # _send_renew_card/process_consent_ignore, третьего варианта дефолта не заводим.
    raw_button = tapped_button_text(callback) or await get_setting_typed_for_city("consent_button_text", consent_city) or "Согласен(-на)"
    version = await current_consent_version(consent_city)
    await record_user_consent(
        callback.from_user.id, consent_key, consent_version=version,
        raw_button=raw_button, city_code=consent_city,
    )
    # "✅ Принято" — обвязка экрана согласия (кнопка сработала), не сам текст согласия
    # (LANG-09 запрещает переводить ТОЛЬКО текст/PDF согласия, не UI вокруг него).
    await callback.answer(await reg_i18n.tr_for(callback, "✅ Принято"))
    # Defense-in-depth: disable the tapped card's button so it can't be re-used.
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    # Consents run before ФИО: walk the consent queue, then ask ФИО.
    queue = data.get("_consent_queue", [])
    i = data.get("_consent_i", 0) + 1
    if i < len(queue):
        await state.update_data(_consent_i=i)
        await _ask_step_or_recall(queue[i], callback.message, state, i + 1, len(queue))
    else:
        await _ask_full_name(callback.message, state)


@router.message(Registration.consent_pending)
async def process_consent_ignore(message: types.Message):
    # SC#2: consent cannot be skipped via text — only the consent button advances.
    # Quick 260906 (UAT-фикс 27-05): btn_text (LANG-09, группа "consent") остаётся русским
    # всегда — переводим ТОЛЬКО обёртку вокруг него, через шаблон с {btn} в ярусе A
    # (i18n_ui_en.UI_EN), не машинным переводом всей склеенной строки (btn_text — переменная
    # настройка, статичный словарь не смог бы её матчить целиком).
    ignore_user = await get_user(message.from_user.id)
    btn_text = await get_setting_typed_for_city("consent_button_text", (ignore_user or {}).get("event_city")) or "Согласен(-на)"
    # Квик 260917-en: {btn} должен совпадать с тем, что реально на кнопке у ЭТОГО делегата —
    # если ему уже показали переведённую карточку согласия (registration.py::_ask_step),
    # подсказка должна цитировать ТУ ЖЕ подпись, не русский оригинал.
    btn_text = await reg_i18n.tr_for(message, btn_text)
    template = await reg_i18n.tr_for(message, "Нажми кнопку «{btn}» для продолжения.")
    await message.answer(template.format(btn=btn_text))
