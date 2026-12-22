"""Phase 4 (PAY-02/03/05): user-facing payment flow.

Triggered from approve_user() in registration.py when payment_enabled=on. Flow:
option selection (if >1 paid option) → payment details (requisites/deadline/penalties)
→ receipt upload (PDF document OR photo). Receipt is stored as a Telegram file_id only
(never downloaded — D-11). All modules fail-safe OFF; when payment_enabled is off this
file's handlers never fire.
"""
import hashlib
import hmac
import html
import json
import logging
import sqlite3
import time
from functools import partial

from aiogram import Bot, F, Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from config import config
from database.db import (
    _connect, get_staff_city, get_user, set_payment_due, settings_snapshot, submit_payment_receipt, update_payment_status,
)
from database.fsm_storage import SqliteStorage
from domain.cities import cities_module_on, get_city, get_setting_typed_for_city, normalize_city
from domain.payment import (  # квик-фикс 260913: см. ниже
    payment_screen_source,
    set_screen_due_if_current,
    EXPIRED_LABEL,
    EXPIRED_NEXT_STEP,
    delegate_payment_expired,
    parse_options as _parse_options,
)
from domain.settings.schema import SETTINGS_SCHEMA
from domain.settings.ui_text_fields import ui_text
from handlers.states import Registration
from keyboards.builders import get_main_menu_kb
from handlers.access.admin_caps import capability_holders, notify_by_capability  # D-13
# Квик 260917-en: экраны оплаты — group "pay" теперь в делегатском корпусе
# (services/i18n/i18n_sources.py); reg_i18n не импортирует handlers.registration на уровне модуля
# (лениво внутри say()), цикла нет. bot.send_message-вызовы этого файла не идут через
# say()/_safe_answer (нет message-объекта в start_payment_step) — контекст резолвим напрямую
# через services.i18n.i18n.context(telegram_id), tr_text/tr_kb/tr_fmt применяем вручную.
from handlers.i18n import reg_i18n
from services.i18n import i18n as i18n_service

router = Router()
logger = logging.getLogger(__name__)

# Set once at startup (main.py → init_payment_module(dp.storage)). Lets start_payment_step
# build an out-of-handler FSMContext for the free/single-option path, where approve_user()
# has no FSMContext of its own.
_storage = None


def init_payment_module(storage):
    global _storage
    _storage = storage


def _as_lines(raw) -> str:
    """Список реестра — обратно в строки для парсеров, которые ждут текст."""
    if isinstance(raw, list):
        return "\n".join(str(item) for item in raw)
    return raw or ""


def _deadline_text(deadline) -> str:
    if hasattr(deadline, "strftime"):
        return deadline.strftime("%d.%m.%Y %H:%M")
    return str(deadline).strip() if deadline else ""


async def _expired_payment_banner(user, lang: str, tr_map: dict | None) -> str:
    """«Срок истёк» и следующий шаг. Пусто, пока срок не вышел: экран оплаты не меняется.
    Приём чека эта строка не закрывает — состояние загрузки ставится как раньше."""
    if not await delegate_payment_expired(user):
        return ""
    tr_map = tr_map or {}
    label = reg_i18n.tr_text(EXPIRED_LABEL, lang, tr_map)
    step = reg_i18n.tr_text(EXPIRED_NEXT_STEP, lang, tr_map)
    return f"⌛ <b>{html.escape(label)}</b>\n{html.escape(step)}\n\n"


def _parse_lc_requisites(raw: str) -> dict[str, str]:
    """Parse per-LC requisites ('ЛК | реквизиты' per line) → {lc_lower: requisites}.
    LC name is matched case-insensitively against the user's local_committee."""
    out: dict[str, str] = {}
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line or "|" not in line:
            continue
        lc, req = line.split("|", 1)
        lc = lc.strip().lower()
        req = req.strip()
        if lc and req:
            out[lc] = req
    return out


async def _resolve_requisites(telegram_id: int, *, user: dict | None = None) -> str | None:
    """Per-LC requisites for this user's local_committee, else the global payment_requisites.
    Each ЛК collects to its own card (payment_requisites_by_lc); missing/unmatched LC falls
    back to the single shared card. Both lists are the person's event city."""
    if user is None:
        user = await get_user(telegram_id)
    city = (user or {}).get("event_city")
    by_lc = _parse_lc_requisites(_as_lines(
        await get_setting_typed_for_city("payment_requisites_by_lc", city),
    ))
    if by_lc:
        lc = (user or {}).get("local_committee")
        if lc:
            hit = by_lc.get(str(lc).strip().lower())
            if hit:
                return hit
    return await get_setting_typed_for_city("payment_requisites", city)


def _format_requisites_block(requisites: str | None, lang: str = "ru", tr_map: dict | None = None, label: str | None = None) -> str:
    """WR-05: single source of truth for the requisites block — resolve/escape/format was
    duplicated across 3 call sites (picker, defer, details), risking CR-01-class drift.
    admin-entered requisites often contain & or < (e.g. "Сбербанк & Тинькофф"); without
    escaping, parse_mode=HTML rejects the whole message. Returns "" when there's nothing to pay.

    Квик 260917-en: `requisites` сам переводится ТОЛЬКО если это общий `payment_requisites`
    (одна строка, в делегатском корпусе) — построчный `payment_requisites_by_lc` исключён из
    корпуса (services/i18n/i18n_sources.py::_NON_LANGUAGE_PAY_KEYS, хеш подстроки не совпал бы с
    хешем целой строки «ЛК | реквизиты»), поэтому для него `tr_text` fail-soft отдаёт русский
    как есть — известное ограничение, не баг."""
    if not requisites or not requisites.strip():
        return ""
    tr_map = tr_map or {}
    # label — прочитанный вызывающим ключ реестра; None — его дефолт (функция синхронная).
    label = reg_i18n.tr_text(label or SETTINGS_SCHEMA["payment_requisites_label_text"]["default"], lang, tr_map)
    return f"📋 {label}:\n{html.escape(reg_i18n.tr_text(requisites, lang, tr_map))}"


def _pay_later_btn(lang: str = "ru", tr_map: dict | None = None, label: str | None = None,
                   *, context: str = "") -> InlineKeyboardButton:
    """Кнопка «Оплачу позже» под выбором варианта и реквизитами. `label` — прочитанный
    вызывающим `payment_pay_later_button_text`; None — его дефолт из реестра. Перевод на лету
    через `reg_i18n.tr_text`."""
    text = label or SETTINGS_SCHEMA["payment_pay_later_button_text"]["default"]
    callback_data = "pay_later:" + _button_proof(context, "later") if context else "pay_later"
    return InlineKeyboardButton(text=reg_i18n.tr_text(text, lang, tr_map or {}), callback_data=callback_data)


async def should_offer_receipt_upload(telegram_id: int) -> bool:
    """True when the user still owes a receipt: payment module on, status in
    {not_paid, overdue}, and there are real requisites to pay to. Drives the
    persistent '💳 Оплата' menu button so upload works any time — gated on
    the DB status, not the MemoryStorage FSM, so it survives a bot restart. Free /
    no-requisites participants (nothing to pay) never trip it."""
    user = await get_user(telegram_id)
    if not await _payment_open(user):
        return False
    visible = await _current_choices(user)
    if not _has_paid_choice(user, visible):
        return False
    requisites = await _resolve_requisites(telegram_id)
    return bool(requisites and requisites.strip())


# _parse_options: см. импорт `from domain.payment import parse_options as _parse_options`
# в шапке файла. Сам парсер переехал в корневой `domain/payment.py` (без aiogram-зависимости) —
# Mini App (`miniapp/routers/hub.py`) импортировал его отсюда и тянул за собой весь `handlers/`
# пакет бота в образ Mini App. Реэкспорт под старым именем — существующие
# `from handlers.payment import _parse_options` и монкейпатчи `handlers.payment._parse_options`
# продолжают работать байт-в-байт.


def _visible_options(
    options: list[tuple[str, int, set[str] | None]], participant_type: str
) -> list[tuple[int, str, int]]:
    """D-17 safeguard: a pure, directly-unit-testable index-preservation helper.

    Enumerates the FULL, unfiltered `options` list and emits (i, label, price) for every
    entry whose track set is None (offered to all tracks) or contains `participant_type`.
    The emitted `i` is the enumerate() index into the ORIGINAL list — filtering never
    renumbers. A tariff sitting at index 1 of the full list keeps callback_data
    "pay_option:1" whether or not it is visible to a given track.
    """
    return [
        (i, label, price)
        for i, (label, price, tracks) in enumerate(options)
        if tracks is None or participant_type in tracks
    ]


def _offer_context(user, visible):
    """Версия заявки и показанного списка. Влезает в 64 байта callback_data."""
    snapshot = [
        user.get("telegram_id"), user.get("registration_date"), user.get("season"),
        user.get("event_city"), user.get("participant_type") or "full", visible,
    ]
    return hashlib.sha256(json.dumps(snapshot, ensure_ascii=False).encode()).hexdigest()[:24]


def _button_proof(context: str, action: str) -> str:
    payload = f"payment-offer-v1:{context}:{action}".encode("ascii")
    key = config.BOT_TOKEN.get_secret_value().encode()
    return hmac.digest(key, payload, "sha256").hex()[:24]


def _has_paid_choice(user, visible):
    selected_prices = {price for _, label, price in visible if label == user.get("payment_option")}
    return selected_prices != {0} and any(price > 0 for _, _, price in visible)


async def _current_choices(user):
    raw = await get_setting_typed_for_city("payment_options", user.get("event_city"))
    return _visible_options(_parse_options(_as_lines(raw)), user.get("participant_type") or "full")


def _eligible_payer(user):
    return bool(user and user.get("status") == "approved" and not user.get("delegation_answer_id")
                and (user.get("payment_status") or "not_paid") in ("not_paid", "overdue"))


async def _change_payment_state(state: FSMContext, expected, target) -> bool:
    storage = getattr(state, "storage", None)
    if isinstance(storage, SqliteStorage):
        return await storage.compare_and_set_state(state.key, expected, target)
    # MemoryStorage's two methods do not yield between reading and writing the record.
    if await state.get_state() != expected:
        return False
    await state.set_state(target)
    return True


async def _payment_open(user):
    return _eligible_payer(user) and await get_setting_typed_for_city("payment_enabled", user.get("event_city")) == "on"


async def _save_offer(telegram_id: int, index: int, context: str) -> bool:
    """Проверка и запись в одном интервале без конкурентной записи заявки или настроек."""
    async with _connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        user = await get_user(telegram_id)
        if not await _payment_open(user):
            return False
        visible = await _current_choices(user)
        if context != _offer_context(user, visible):
            return False
        for i, label, _price in visible:
            if i == index:
                # Тариф не является переходом статуса. В частности, overdue сохраняется.
                await conn.execute("UPDATE users SET payment_option = ? WHERE telegram_id = ?", (label, telegram_id))
                await conn.commit()
                return True
        return False


async def _schedule_deadline_reminders(telegram_id: int, *, source=None, screen="details"):
    """Schedule the T-3 / T-1 payment-deadline reminders for a user who OWES payment.
    Called at payment entry (option picked / defer), NOT at receipt upload — a user who
    tapped «Оплачу позже» (status not_paid) is exactly who must be reminded. Idempotent:
    scheduler.schedule_payment_reminder uses replace_existing, and send_payment_reminder
    self-guards on paid/receipt_sent so a user who pays before it fires is never pinged."""
    user = source[0] if source is not None else await get_user(telegram_id)
    deadline = await get_setting_typed_for_city("payment_deadline", (user or {}).get("event_city"))
    deadline_str = _deadline_text(deadline)
    if not deadline_str:
        return
    try:
        from datetime import datetime, timedelta
        from services.scheduler import schedule_payment_reminder, _now_moscow_naive
        if not hasattr(deadline, "strftime"):
            deadline = datetime.strptime(deadline_str, "%d.%m.%Y %H:%M")
        # WR-03: persist payment_due so a user who defers straight from the multi-option picker
        # (never picking an option → payment_option stays NULL) is still caught by the overdue
        # sweep, which gates on (payment_option IS NOT NULL OR payment_due IS NOT NULL).
        try:
            if source is None:
                await set_payment_due(telegram_id, deadline_str)
            elif not await set_screen_due_if_current(telegram_id, deadline_str, source, screen):
                return
        except Exception as e:
            logger.error(f"Failed to persist payment_due for {telegram_id}: {e}")
            if source is not None:
                return
        # TZFIX-260817 (A-9): payment_deadline приходит от менеджера в московских часах, а
        # часы контейнера — UTC; на 3-часовой разнице напоминание уезжало в прошлое, и
        # misfire_grace_time стрелял им немедленно (см. остальные точки TZFIX-260816).
        now = _now_moscow_naive()
        # Сроки — из настроек города; id джоб «minus3d»/«minus1d» не меняем, в БД уже есть такие.
        city = (user or {}).get("event_city")
        try:
            first_days = int(await get_setting_typed_for_city("payment_reminder_first_days", city))
            second_days = int(await get_setting_typed_for_city("payment_reminder_second_days", city))
        except Exception as e:
            logger.error(f"Failed to read payment reminder days, using 3/1: {e}")
            first_days, second_days = 3, 1
        if first_days > 0:
            minus3d = deadline - timedelta(days=first_days)
            if minus3d > now:
                schedule_payment_reminder(telegram_id, minus3d, "minus3d")
        if second_days > 0:
            minus1d = deadline - timedelta(days=second_days)
            if minus1d > now:
                schedule_payment_reminder(telegram_id, minus1d, "minus1d")
    except Exception as e:
        logger.error(f"Failed to schedule payment reminders for {telegram_id}: {e}")


async def _render_chat_token(bot, telegram_id: int, text: str) -> str:
    """Токен {chat} в тексте менеджера становится ссылкой прямо перед отправкой.
    Письмо одобрения эту строку само не получает."""
    if not isinstance(text, str) or "{chat}" not in text:
        return text
    from handlers.chat.city_chat_api import client_from_bot, notify_if_bot_ready
    from services.city_chat_link import render_for_delegate

    return await render_for_delegate(
        text, telegram_id, client_from_bot(bot), notify=notify_if_bot_ready,
    )


async def start_payment_step(bot: Bot, telegram_id: int, participant_type: str = "full") -> Exception | None:
    """Entry point called from approve_user() when payment_enabled=on. Fail-soft.

    Кнопки сохраняют индекс строки и версию предложений этой заявки.

    Координатор 25.09 (учёт доставки решения): возврат — `None` при успехе ЛЮБОЙ из веток
    (пикер тарифов / фоллбэк на бесплатный путь / реквизиты одного тарифа), иначе — исключение
    (после фоллбэка на приветственный текст тоже упавшего). Остаётся fail-soft: наружу
    исключение не поднимается, только классифицируется для учёта доставки решения в
    `services/applications/application_effects.py`.
    """
    lang, tr_map = await i18n_service.context(telegram_id)
    receipt_ctx = None
    try:
        async with settings_snapshot():
            source = await payment_screen_source(telegram_id, "picker", render=True)
            payer, _ = source
            if not await _payment_open(payer):
                from handlers.registration import send_completion_and_bonus
                if payer and payer.get("status") == "approved":
                    return await send_completion_and_bonus(bot, telegram_id, participant_type=participant_type)
                return None
            pay_city = (payer or {}).get("event_city")
            participant_type = payer.get("participant_type") or "full"
            visible = await _current_choices(payer)
            context = _offer_context(payer, visible)
            paid = [v for v in visible if v[2] > 0]
            if len(visible) > 1 and paid:
                # Multi-option path: let the user pick. State is set later by _show_payment_details.
                kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(
                        text=f"{reg_i18n.tr_text(label, lang, tr_map)} — {price} ₽",
                        callback_data=f"pay_option:{i}:{_button_proof(context, str(i))}",
                    )]
                    for i, label, price in visible
                ] + [[_pay_later_btn(lang, tr_map, label=await ui_text("payment_pay_later_button_text", pay_city), context=context)]])
                # Phase 17.1 (17.1-02): заголовок — из реестра; блок реквизитов клеит бот.
                text = reg_i18n.tr_text(
                    await get_setting_typed_for_city("payment_option_picker_header_text", pay_city), lang, tr_map,
                )
                block = _format_requisites_block(await _resolve_requisites(telegram_id, user=payer), lang, tr_map, label=await ui_text("payment_requisites_label_text", pay_city))
                if block:
                    text += f"\n\n{block}"
                text = await _expired_payment_banner(payer, lang, tr_map) + text
                text = await _render_chat_token(bot, telegram_id, text)
                if await payment_screen_source(telegram_id, "picker") != source:
                    await bot.send_message(telegram_id, reg_i18n.tr_text("Откройте оплату заново.", lang, tr_map))
                    return None
                await bot.send_message(telegram_id, text, parse_mode="HTML", reply_markup=kb)
                return None
        if not visible:
            # D-18: no tariff matches this track — treat as free, same outcome as
            # payment_enabled=off. Never strand an approved user on a screen with no
            # actionable button (mirrors the free-path branch in _show_payment_details).
            from handlers.registration import send_completion_and_bonus
            return await send_completion_and_bonus(bot, telegram_id, participant_type=participant_type)
        # Single / free path: skip selection, go straight to details. Read from the
        # VISIBLE list — never the unfiltered list's first entry (T-05-05-07): a party-only
        # tariff sitting at a non-zero index of the full list must be the one shown and charged.
        _idx0, label, price = visible[0]
        if price > 0 and not await _save_offer(telegram_id, _idx0, context):
            return None
        key = StorageKey(bot_id=bot.id, chat_id=telegram_id, user_id=telegram_id)
        ctx = FSMContext(storage=_storage, key=key)
        if price > 0:
            receipt_ctx = ctx
        # WR-01: thread the already-resolved track through so a free/single-tariff party
        # delegate gets approve_text__party, not the global approve_text.
        await _show_payment_details(bot, telegram_id, ctx, label, price, participant_type=participant_type, context=context)
        return None
    except Exception as e:
        logger.error(f"Failed to start payment step for {telegram_id}: {e}")
        # CR-01: never strand an approved user. If details failed to send (e.g. a
        # transient Telegram error), clear any half-set receipt_upload state and deliver
        # the completion text + menu so they land on the main menu, not a dead end.
        try:
            if receipt_ctx is not None:
                await _change_payment_state(receipt_ctx, Registration.receipt_upload.state, None)
            from handlers.registration import send_completion_and_bonus
            return await send_completion_and_bonus(bot, telegram_id)
        except Exception as e2:
            logger.error(f"Failed fallback completion for {telegram_id}: {e2}")
            return e2


@router.callback_query(F.data.startswith("pay_option:"))
async def process_payment_option(callback: types.CallbackQuery, state: FSMContext):
    # NO Registration.payment_option state filter — start_payment_step runs without an
    # FSMContext, so that state is never set; a filter here would silently swallow the tap.
    lang, tr_map = await reg_i18n.ctx_for(callback)
    try:
        user = await get_user(callback.from_user.id)
    except Exception as e:
        logger.error(f"process_payment_option: get_user failed for {callback.from_user.id}: {e}")
        user = None
    options = _parse_options(_as_lines(
        await get_setting_typed_for_city("payment_options", (user or {}).get("event_city")),
    ))
    _, supplied_index, *proof = callback.data.split(":")
    try:
        idx = int(supplied_index)
    except ValueError:
        await callback.answer(reg_i18n.tr_text(await ui_text("payment_option_invalid_text", (user or {}).get("event_city")), lang, tr_map), show_alert=True)
        return
    if not (0 <= idx < len(options)):
        await callback.answer(reg_i18n.tr_text(await ui_text("payment_option_gone_text", (user or {}).get("event_city")), lang, tr_map), show_alert=True)
        return
    label, price, tracks = options[idx]
    # T-05-05-03: re-check eligibility server-side. Filtering only the rendered keyboard
    # (D-17) is not enough on its own — a stale keyboard from another track, or one built
    # before a settings edit, could still tap a `pay_option:{i}` that is not currently
    # offered to the caller's CURRENT track. Resolve the track fresh via get_user (never
    # trust anything client-supplied) and reject before any charge/side-effect runs.
    # WR-01: resolved unconditionally (not only when `tracks is not None`) so the value is
    # always available to pass into _show_payment_details below — a party delegate picking an
    # UNTRACKED ("offered to all") free option must still get approve_text__party.
    current_track = (user or {}).get("participant_type") or "full"
    if tracks is not None and current_track not in tracks:
        await callback.answer(reg_i18n.tr_text(await ui_text("payment_option_wrong_track_text", (user or {}).get("event_city")), lang, tr_map), show_alert=True)
        return
    # Старая кнопка тарифа живёт в чате. Повторное нажатие не должно вернуть оплатившего
    # или человека с чеком на проверке в «не оплачено» и заново попросить чек.
    # Фильтр FSM сюда не вешаем: этот шаг состояния не ставит, фильтр проглотит нажатие.
    locked_messages = {
        "paid": "Оплата уже подтверждена.",
        "receipt_sent": "Чек уже на проверке.",
    }
    phrase = locked_messages.get((user or {}).get("payment_status"))
    if phrase:
        await callback.answer(reg_i18n.tr_text(phrase, lang, tr_map), show_alert=True)
        return
    visible = _visible_options(options, current_track)
    context = _offer_context(user, visible) if user else ""
    if not await _payment_open(user) or proof != [_button_proof(context, str(idx))]:
        await callback.answer(reg_i18n.tr_text("Откройте оплату заново.", lang, tr_map), show_alert=True)
        return
    if await state.get_state() not in (None, Registration.receipt_upload.state):
        await callback.answer(reg_i18n.tr_text("Откройте оплату заново.", lang, tr_map), show_alert=True)
        return
    # WR-01: fail-soft like start_payment_step, and guarantee callback.answer() via finally so
    # a mid-flow error never leaves the tapped button spinning.
    try:
        if not await _save_offer(callback.from_user.id, idx, context):
            current = await get_user(callback.from_user.id)
            phrase = locked_messages.get((current or {}).get("payment_status"), "Откройте оплату заново.")
            return
        await _show_payment_details(
            callback.bot, callback.from_user.id, state, label, price, participant_type=current_track, context=context,
        )
    except Exception as e:
        logger.error(f"process_payment_option failed for {callback.from_user.id}: {e}")
    finally:
        if phrase:
            await callback.answer(reg_i18n.tr_text(phrase, lang, tr_map), show_alert=True)
        else:
            await callback.answer()


@router.callback_query(F.data.startswith("pay_later"))
@settings_snapshot()
async def process_pay_later(callback: types.CallbackQuery, state: FSMContext):
    """Defer payment: clear the receipt-upload state, land on the main menu. The
    '💳 Оплата' menu button (gated on DB status) lets the user upload later."""
    # WR-01: fail-soft + guaranteed callback.answer() (finally) — any DB/Telegram hiccup here
    # must not leave the button spinning with the user stranded off the menu.
    lang, tr_map = await reg_i18n.ctx_for(callback)
    telegram_id = callback.from_user.id
    source = await payment_screen_source(telegram_id, "defer", render=True)
    later_user, _ = source
    visible = await _current_choices(later_user) if later_user else []
    if (not await _payment_open(later_user) or not _has_paid_choice(later_user, visible)
            or callback.data != "pay_later:" + _button_proof(_offer_context(later_user, visible), "later")):
        await callback.answer(reg_i18n.tr_text("Откройте оплату заново.", lang, tr_map), show_alert=True)
        return
    active = await state.get_state()
    if active not in (None, Registration.receipt_upload.state):
        await callback.answer(reg_i18n.tr_text("Откройте оплату заново.", lang, tr_map), show_alert=True)
        return
    stale = False
    try:
        # Phase 17.1 (17.1-02): обе реплики — из реестра; блок реквизитов между ними по-прежнему
        # собирает бот, склейка через "\n\n" прежняя.
        later_city = (later_user or {}).get("event_city")
        parts = [reg_i18n.tr_text(
            await get_setting_typed_for_city("payment_pay_later_text", later_city), lang, tr_map,
        )]
        block = _format_requisites_block(await _resolve_requisites(callback.from_user.id, user=later_user), lang, tr_map, label=await ui_text("payment_requisites_label_text", later_city))
        if block:
            parts.append(block)
        parts.append(reg_i18n.tr_text(
            await get_setting_typed_for_city("payment_pay_later_menu_hint_text", later_city), lang, tr_map,
        ))
        menu = await get_main_menu_kb(telegram_id)
        if await state.get_state() != active or await payment_screen_source(telegram_id, "defer") != source:
            stale = True
            return
        await callback.message.answer("\n\n".join(parts), parse_mode="HTML", reply_markup=menu)
        if await state.get_state() != active or await payment_screen_source(telegram_id, "defer") != source:
            return
        if not await _change_payment_state(state, active, None):
            return
        await _schedule_deadline_reminders(telegram_id, source=source, screen="defer")
    except Exception as e:
        logger.error(f"process_pay_later failed for {callback.from_user.id}: {e}")
    finally:
        if stale:
            await callback.answer(reg_i18n.tr_text("Откройте оплату заново.", lang, tr_map), show_alert=True)
        else:
            await callback.answer()


@settings_snapshot()
async def _show_payment_details(
    bot: Bot, telegram_id: int, state: FSMContext, option_label: str, option_price: int,
    participant_type: str | None = None, *, context: str = "",
):
    lang, tr_map = await i18n_service.context(telegram_id)
    source = await payment_screen_source(telegram_id, "details", render=True) if context else None
    payer = source[0] if source else await get_user(telegram_id)
    prior = await state.get_state() if context else None
    if context and (not await _payment_open(payer) or context != _offer_context(payer, await _current_choices(payer))):
        return
    pay_city = (payer or {}).get("event_city")
    requisites = await _resolve_requisites(telegram_id, user=payer)  # per-LC card, else shared
    deadline = _deadline_text(await get_setting_typed_for_city("payment_deadline", pay_city))
    penalties = _as_lines(await get_setting_typed_for_city("penalty_schedule", pay_city))

    # WR-05: free participation must not be forced
    # through a receipt-upload gate. Land the user on the completion text + menu instead.
    if option_price == 0:
        from handlers.registration import send_completion_and_bonus
        # WR-01: thread participant_type so a free-tariff or free-option-among-many party
        # delegate gets approve_text__party instead of always falling back to the global text.
        await send_completion_and_bonus(bot, telegram_id, participant_type=participant_type)
        if context:
            await _change_payment_state(state, prior, None)
        else:
            await state.clear()
        return

    # Phase 17.1 (17.1-02): каркас экрана — шаблон из реестра (payment_details_template_text);
    # условные блоки (реквизиты / дедлайн / штрафы) по-прежнему собирает бот и подставляет
    # в {requisites}/{deadline}/{penalties} УЖЕ с завершающей пустой строкой ("\n\n") — или
    # пустой строкой, если блока нет. Так дефолт шаблона рендерится байт-в-байт как прежний
    # "\n".join(parts). Подстановка цепочкой .replace, не .format (посторонние {} в тексте
    # менеджера не должны ронять экран оплаты).
    block = _format_requisites_block(requisites, lang, tr_map, label=await ui_text("payment_requisites_label_text", pay_city))  # WR-05: shared resolve/escape/format
    requisites_block = f"{block}\n\n" if block else ""
    deadline_label = reg_i18n.tr_text(await ui_text("payment_deadline_label_text", pay_city), lang, tr_map)
    deadline_block = f"{deadline_label}: {html.escape(deadline)}\n\n" if deadline else ""
    penalties_block = ""
    if penalties and penalties.strip():
        # Квик 260917-en: `penalty_schedule` — данные (дата|сумма), не язык (см.
        # services/i18n/i18n_sources.py::_NON_LANGUAGE_PAY_KEYS) — переводим только обёртку.
        until_word = reg_i18n.tr_text("до", lang, tr_map)
        remaining_word = reg_i18n.tr_text("остаток", lang, tr_map)
        lines = []
        for line in penalties.strip().splitlines():
            if "|" in line:
                date_part, amount = line.split("|", 1)
                # CR-01: escape the admin-entered penalty fields too.
                lines.append(f"• {until_word} {html.escape(date_part.strip())} — {remaining_word} {html.escape(amount.strip())} ₽")
        if lines:
            penalties_label = reg_i18n.tr_text(await ui_text("payment_penalties_label_text", pay_city), lang, tr_map)
            penalties_block = f"⚠️ {penalties_label}:\n" + "\n".join(lines) + "\n\n"
    tpl = await get_setting_typed_for_city("payment_details_template_text", pay_city)
    # Квик 260917-en: перевод ШАБЛОНА до подстановки — тот же порядок, что reg_i18n.tr_fmt
    # (LANG-02, UAT-фикс 27-05): src_hash подставленной строки иначе никогда не совпал бы с
    # хешем исходного шаблона в tr_map. Своя ручная подстановка (не tr_fmt) — блоки уже
    # собраны с эмбеддед HTML/переводом выше, .format-подобной подстановки одной строкой мало.
    tpl = reg_i18n.tr_text(tpl, lang, tr_map)
    text = (
        tpl.replace("{option}", html.escape(reg_i18n.tr_text(option_label, lang, tr_map)))
        .replace("{amount}", str(option_price))
        .replace("{requisites}", requisites_block)
        .replace("{deadline}", deadline_block)
        .replace("{penalties}", penalties_block)
    )
    text = await _expired_payment_banner(payer, lang, tr_map) + text

    # CR-01: set state BEFORE the send so a transient send failure does not leave the
    # user approved-but-stateless. start_payment_step's except still delivers a fallback
    # menu for the single/free path; the multi-option path re-raises to the callback.
    text = await _render_chat_token(bot, telegram_id, text)
    later = _pay_later_btn(lang, tr_map, label=await ui_text("payment_pay_later_button_text", pay_city), context=context)
    if context:
        if not await _change_payment_state(state, prior, Registration.receipt_upload):
            await bot.send_message(telegram_id, reg_i18n.tr_text("Откройте оплату заново.", lang, tr_map))
            return
    else:
        await state.set_state(Registration.receipt_upload)
    if context:
        visible = await _current_choices(payer)
        bank = await _resolve_requisites(telegram_id, user=payer)
        due = await get_setting_typed_for_city("payment_deadline", pay_city)
        enabled = await get_setting_typed_for_city("payment_enabled", pay_city)
        # Последнее чтение перед send_message: во время рендера или чтения настроек
        # заявка могла сменить город, трек или ЛК, а чек мог попасть на проверку.
        latest = await payment_screen_source(telegram_id, "details")
        current = latest[0]
        if (latest != source or not _eligible_payer(current) or enabled != "on"
                or context != _offer_context(current, visible)
                or current.get("payment_option") != option_label
                or current.get("local_committee") != payer.get("local_committee")
                or requisites != bank or deadline != _deadline_text(due)):
            await _change_payment_state(state, Registration.receipt_upload.state, None)
            await bot.send_message(telegram_id, reg_i18n.tr_text("Откройте оплату заново.", lang, tr_map))
            return
    await bot.send_message(
        telegram_id, text, parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[later]]),
    )
    # User now owes payment — schedule deadline reminders up front (not at receipt upload).
    if source is None:
        await _schedule_deadline_reminders(telegram_id)
    else:
        await _schedule_deadline_reminders(telegram_id, source=source, screen="details")


# LOW (receipt hardening). The bot never downloads or parses a receipt — it stores the
# Telegram file_id and forwards it to the admin queue — so a spoofed MIME is bounded. Still,
# accept only an explicit allowlist for documents, cap the size, and rate-limit uploads so a
# user can't flood the «🧾 Чеки» queue. Telegram's own bot download cap is ~20 MB; a receipt
# is a scan/screenshot, so 10 MB is comfortably generous.
_RECEIPT_DOC_MIME_ALLOWLIST = ("application/pdf",)
_RECEIPT_MAX_BYTES = 10 * 1024 * 1024
_RECEIPT_MIN_INTERVAL_SEC = 3
_last_receipt_upload: dict[int, float] = {}


def _receipt_too_large(file_size) -> bool:
    return bool(file_size) and file_size > _RECEIPT_MAX_BYTES


def _receipt_rate_limited(user_id: int) -> bool:
    """True if this user uploaded a (valid) receipt < _RECEIPT_MIN_INTERVAL_SEC ago. Records the
    timestamp only when NOT limited, so the window runs from the last accepted attempt."""
    now = time.monotonic()
    last = _last_receipt_upload.get(user_id)
    if last is not None and (now - last) < _RECEIPT_MIN_INTERVAL_SEC:
        return True
    _last_receipt_upload[user_id] = now
    return False


async def _receive_receipt(
    message: types.Message, state: FSMContext, media: types.Document | types.PhotoSize | None,
    size_error_key: str,
):
    if (
        media is None
        or not (media.file_id or "").strip()
        or (media.file_size is not None and media.file_size <= 0)
    ):
        await reg_i18n.say(message, await ui_text("payment_receipt_invalid_text"))
        return
    if _receipt_too_large(media.file_size):
        await reg_i18n.say(message, await ui_text(size_error_key))
        return
    if _receipt_rate_limited(message.from_user.id):
        await reg_i18n.say(message, await ui_text("payment_receipt_rate_limited_text"))
        return
    await _finalize_receipt(message, state, media.file_id)


@router.message(Registration.receipt_upload, F.document)
async def process_receipt_document(message: types.Message, state: FSMContext):
    if message.document.mime_type not in _RECEIPT_DOC_MIME_ALLOWLIST:
        await reg_i18n.say(message, await ui_text("payment_receipt_bad_type_text"))
        return
    await _receive_receipt(message, state, message.document, "payment_receipt_doc_too_large_text")


@router.message(Registration.receipt_upload, F.photo)
async def process_receipt_photo(message: types.Message, state: FSMContext):  # IN-03: bot param was unused
    photo = message.photo[-1] if message.photo else None
    await _receive_receipt(message, state, photo, "payment_receipt_photo_too_large_text")


# ~F.text.startswith("/") lets commands (/start, /cancel) fall THROUGH this catch-all.
# payment.router is included before registration.router, so without this exclusion the
# catch-all swallowed /start and stranded the user in the payment window with no escape.
@router.message(Registration.receipt_upload, ~F.text.startswith("/"))
async def process_receipt_invalid(message: types.Message, state: FSMContext):
    await reg_i18n.say(message, await ui_text("payment_receipt_invalid_text"))


_RECEIPT_CAP = "moderate_receipts"


def _receipt_note(payer_html: str | None, *, can_review: bool = True) -> str:
    who = f" от {payer_html}" if payer_html else ""
    heading = f"🧾 <b>Новый чек оплаты</b>{who}."
    if not can_review:
        return heading
    return (
        f"{heading}\n/admin → «Оплата» → «Чеки» в панели разделов.\n"
        "На рабочем столе выбери «Проверить чеки». В коротком /admin выбери «Чеки»."
    )


def _owner_ids() -> list[int]:
    seen: set[int] = set()
    out: list[int] = []
    for uid in config.ADMIN_IDS:
        if uid not in seen:
            seen.add(uid)
            out.append(uid)
    return out


async def _bound_to_other_city(uid: int, payer_city: str) -> bool:
    if uid in config.ADMIN_IDS:
        return False
    bound = await get_staff_city(uid)
    if not bound:
        return False
    return normalize_city(bound) != normalize_city(payer_city)


async def _send_receipt_once(bot, deliveries: list[tuple[int, str]]) -> None:
    """Один адресат — одно сообщение. Сбой одного не останавливает остальных."""
    seen: set[int] = set()
    for uid, text in deliveries:
        if uid in seen:
            continue
        seen.add(uid)
        try:
            await bot.send_message(uid, text, parse_mode="HTML")
        except Exception as e:
            logger.error("Receipt admin-notify failed for recipient=%s: %s", uid, e)


async def _notify_receipt(bot, user: dict | None, telegram_id: int) -> None:
    """Города выключены — прежняя рассылка с именем. Известный город — адресация
    capability_holders этого города. Неизвестный город при включённом модуле нельзя
    передавать в capability_holders: normalize_city свернёт его в город по умолчанию,
    а пустой фильтр снова отдаст заметку всем держателям."""
    raw = (user or {}).get("event_city")
    payer = html.escape(str((user or {}).get("full_name") or telegram_id))
    named = _receipt_note(payer)
    plain = _receipt_note(None)

    if not await cities_module_on():
        await notify_by_capability(bot, _RECEIPT_CAP, named, parse_mode="HTML")
        return

    if get_city(raw) is None:
        await _send_receipt_once(bot, [(uid, plain) for uid in _owner_ids()])
        return

    recipients = await capability_holders(_RECEIPT_CAP, city=raw)
    if not recipients:
        await notify_by_capability(bot, _RECEIPT_CAP, plain, parse_mode="HTML")
        return

    foreign = [uid for uid in recipients if await _bound_to_other_city(uid, raw)]
    if not foreign:
        await notify_by_capability(bot, _RECEIPT_CAP, named, parse_mode="HTML", city=raw)
        return

    # Пустой городской фильтр внутри capability_holders возвращает всех держателей.
    # Им уходит факт чека без имени и номера, своему городу и владельцу — полная заметка.
    skipped = set(foreign)
    safe = [(uid, named) for uid in recipients if uid not in skipped]
    hidden = [(uid, _receipt_note(None, can_review=False)) for uid in foreign]
    await _send_receipt_once(bot, safe + hidden)


async def _receipt_cleanup(state: FSMContext):
    """Capture the upload form before the database write or any notification can yield."""
    if not isinstance(state, FSMContext):
        return state.clear
    expected = Registration.receipt_upload
    if isinstance(state.storage, SqliteStorage):
        revision = await state.storage.get_state_revision(state.key, expected)
        return partial(state.storage.clear_if_revision, state.key, expected, revision)

    # MemoryStorage's operations complete without yielding to another handler.
    waiting = await state.get_state() == expected.state
    data = await state.get_data()

    async def clear_memory_form():
        if waiting and await state.get_state() == expected.state and await state.get_data() == data:
            await state.clear()

    return clear_memory_form


async def _explain_closed_upload(message: types.Message, clear_form, message_id: int | None):
    user = await get_user(message.from_user.id)
    last_message = (user or {}).get("receipt_message_id")
    if message_id is not None and last_message is not None and message_id <= last_message:
        return
    if not user:
        text = "Заявка не найдена. Нажми /start, чтобы открыть регистрацию."
    elif user.get("payment_status") == "paid":
        text = "Оплата уже подтверждена. Нажми /start, чтобы вернуться в меню."
    elif (
        user.get("payment_status") == "receipt_sent"
        and (user.get("status") or "approved") == "approved"
        and not user.get("delegation_answer_id")
    ):
        text = "Чек уже на проверке. Нажми /start, чтобы вернуться в меню."
    else:
        text = "Приём чеков для этой заявки сейчас недоступен. Нажми /start, чтобы проверить статус."
    await clear_form()
    await reg_i18n.say(message, text)


async def _confirm_saved_receipt(message: types.Message, telegram_id: int, city: str | None) -> None:
    key = "payment_receipt_received_text"
    default_text = SETTINGS_SCHEMA[key]["default"]
    try:
        text = await get_setting_typed_for_city(key, city) or default_text
    except Exception:
        logger.exception("Could not read receipt confirmation for user=%s", telegram_id)
        text = default_text

    try:
        menu = await get_main_menu_kb(telegram_id)
    except Exception:
        logger.exception("Could not build menu after receipt for user=%s", telegram_id)
        menu = types.ReplyKeyboardRemove()

    lang, tr_map = await reg_i18n.ctx_for(message)
    text = reg_i18n.tr_text(text, lang, tr_map)
    if len(text) > 4096:
        text = text[:4095] + "…"
    menu = reg_i18n.tr_kb(menu, lang, tr_map)
    try:
        try:
            await message.answer(text, parse_mode="HTML", reply_markup=menu)
        except TelegramBadRequest as exc:
            if "can't parse entities" not in exc.message.lower():
                raise
            await message.answer(text, parse_mode=None, reply_markup=menu)
    except Exception:
        logger.exception("Could not send receipt confirmation for user=%s", telegram_id)


async def _finalize_receipt(message: types.Message, state: FSMContext, file_id: str):
    if not isinstance(file_id, str) or not file_id.strip():
        await reg_i18n.say(message, await ui_text("payment_receipt_invalid_text"))
        return
    telegram_id = message.from_user.id
    # Telegram message numbers are ordered within one chat. Only compare the payer's own chat.
    private_chat = getattr(getattr(message, "chat", None), "id", None) == telegram_id
    message_id = getattr(message, "message_id", None) if private_chat else None
    try:
        clear_form = await _receipt_cleanup(state)
        accepted = await submit_payment_receipt(telegram_id, file_id, message_id)
        if not accepted:
            await _explain_closed_upload(message, clear_form, message_id)
            return
    except sqlite3.Error:
        logger.exception("Could not save receipt for user=%s", telegram_id)
        await reg_i18n.say(message, "Не удалось сохранить чек. Попробуй отправить его чуть позже.")
        return
    logger.info(f"user={telegram_id} action=receipt_uploaded")

    # Ping admins so the receipt doesn't sit unseen in the «🧾 Чеки» queue. Fail-soft:
    # a notify error must never break the user's receipt confirmation below.
    user = None
    try:
        user = await get_user(telegram_id)
        await _notify_receipt(message.bot, user, telegram_id)
    except Exception as e:
        logger.error(f"Receipt admin-notify failed for {telegram_id}: {e}")

    # PAY-06: deadline reminders (T-3/T-1) are scheduled at payment ENTRY now
    # (_show_payment_details / process_pay_later), not here — by the time a receipt
    # is uploaded the status is 'receipt_sent' and send_payment_reminder self-guards
    # would suppress them anyway. cancel_payment_reminders runs when admin marks paid.

    await clear_form()
    await _confirm_saved_receipt(message, telegram_id, (user or {}).get("event_city"))
