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
import time

from aiogram import Bot, F, Router, types
from aiogram.filters import StateFilter
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from config import config
from database import free_notice
from database.db import (
    _connect, get_user, set_payment_due, settings_snapshot, submit_payment_receipt, update_payment_status,
)
from database.receipt_identity import ReceiptApplicationChanged, for_receipt_application, receipt_identity, receipt_order_required
from domain.cities import get_setting_typed_for_city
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
from handlers.payment_menu_entry import LOCKED, REOPEN, blocked_menu_notice, menu_payer, menu_receipt, receipt_storage_unavailable
from keyboards.builders import get_main_menu_kb
from keyboards.menu_dynamic import menu_key_for_text
from handlers.access.admin_caps import capability_holders, notify_by_capability  # D-13
# Квик 260917-en: экраны оплаты — group "pay" теперь в делегатском корпусе
# (services/i18n/i18n_sources.py); reg_i18n не импортирует handlers.registration на уровне модуля
# (лениво внутри say()), цикла нет. bot.send_message-вызовы этого файла не идут через
# say()/_safe_answer (нет message-объекта в start_payment_step) — контекст резолвим напрямую
# через services.i18n.i18n.context(telegram_id), tr_text/tr_kb/tr_fmt применяем вручную.
from handlers.i18n import reg_i18n
from handlers.payment_receipt_upload import (
    _RECEIPT_MAX_BYTES, _receipt_too_large, receipt_entry, receipt_file_error, receipt_outcome as _receipt_outcome,
)
from handlers.payment_receipts import (
    _explain_closed_upload, _receipt_cleanup, change_payment_form, confirm_saved_receipt,
    delivered_receipt_form, new_receipt_forms, notify_receipt, payment_form, previous_receipt_application,
    ReceiptStorageUnavailable, receipt_form_is_current,
)
from services.i18n import i18n as i18n_service
from services.payment_display import deadline_for_display

router = Router()
logger = logging.getLogger(__name__)
_FREE_DELIVERY_UNCONFIRMED = "Не удалось подтвердить доставку материалов. Обратись к организаторам."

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


def _deadline_line(deadline: str, lang: str, tr_map: dict, label: str = "📅 Дедлайн") -> str:
    shown = deadline_for_display(deadline, lang, tr_map)
    if not shown:
        return ""
    return f"{reg_i18n.tr_text(label, lang, tr_map)}: {html.escape(shown)}"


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
    if "@party" in by_lc:
        track = (user or {}).get("participant_type") or "full"
        lc = str((user or {}).get("local_committee") or "").strip().lower()
        role = "".join(ch for ch in str((user or {}).get("aiesec_role") or "").lower() if ch.isalnum())
        if role.startswith(("mcmanager", "мсменеджер", "mcменеджер", "мсmanager")):
            return None
        if lc in {"mc team", "mc", "мс", "мс команда"} and role in {"manager", "менеджер", "", "mgr"}:
            return None
        if track in {"party_noovernight", "party_overnight", "party_breakfast"}:
            return by_lc["@party"]
        if track == "full" and user.get("payment_option") == "Волонтёр":
            return by_lc.get("@volunteer")
        if track != "full" or lc.startswith("@"):
            return None
        return by_lc.get(lc)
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
    if user.get("payment_approval_id"):
        snapshot.append(user["payment_approval_id"])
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
    track = user.get("participant_type") or "full"
    # NatCo: only a separately assigned tariff qualifies, never an expression of interest.
    if track == "full" and user.get("payment_option") == "Волонтёр":
        track = "volunteer"
    return _visible_options(_parse_options(_as_lines(raw)), track)


def _eligible_payer(user):
    return bool(user and user.get("status") == "approved" and not user.get("delegation_answer_id")
                and (user.get("payment_status") or "not_paid") in ("not_paid", "overdue"))


async def _payment_open(user):
    if not _eligible_payer(user) or await get_setting_typed_for_city("payment_enabled", user.get("event_city")) != "on":
        return False
    return bool(await _resolve_requisites(user["telegram_id"], user=user))


async def _save_offer(telegram_id: int, index: int, context: str, receipt=None) -> str | None:
    """Проверка и запись в одном интервале без конкурентной записи заявки или настроек."""
    async with _connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        user = await get_user(telegram_id)
        if not await _payment_open(user):
            return None
        visible = await _current_choices(user)
        if context != _offer_context(user, visible):
            return None
        for i, label, price in visible:
            if i == index:
                if receipt is not None and not await receipt_form_is_current(conn, receipt):
                    return None
                # Тариф не является переходом статуса. В частности, overdue сохраняется.
                await conn.execute("UPDATE users SET payment_option = ? WHERE telegram_id = ?", (label, telegram_id))
                result = await free_notice.reserve(conn, user) if price == 0 else "saved"
                await conn.commit()
                return result
        return None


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
    """Платёжный экран при одобрении или из меню. Одобрение допускает доставку
    приветствия при сбое. Меню возвращает ошибку для обычного сообщения о повторе."""
    lang, tr_map = await i18n_service.context(telegram_id)
    previous = menu_payer.get()
    receipt = menu_receipt.get()
    has_paid_option = False
    try:
        async with settings_snapshot():
            source = await payment_screen_source(telegram_id, "picker", render=True)
            payer, _ = source
            opened = await _payment_open(payer)
            visible = await _current_choices(payer) if opened else []
            if previous is not None:
                notice = await blocked_menu_notice(previous, payer, opened)
                if not notice and (not _has_paid_choice(payer, visible)
                        or not (await _resolve_requisites(telegram_id, user=payer) or "").strip()
                        or await payment_screen_source(telegram_id, "picker") != source):
                    notice = REOPEN
                if notice:
                    await bot.send_message(telegram_id, reg_i18n.tr_text(notice, lang, tr_map))
                    return None
            elif not opened:
                from handlers.registration import send_completion_and_bonus
                if payer and payer.get("status") == "approved":
                    return await send_completion_and_bonus(bot, telegram_id, participant_type=participant_type)
                return None
            pay_city = (payer or {}).get("event_city")
            participant_type = payer.get("participant_type") or "full"
            context = _offer_context(payer, visible)
            has_paid_option = any(price > 0 for _, _, price in visible)
            if len(visible) > 1 and has_paid_option:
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
                deadline = _deadline_text(await get_setting_typed_for_city("payment_deadline", pay_city))
                deadline_line = _deadline_line(deadline, lang, tr_map)
                if deadline_line:
                    text += f"\n\n{deadline_line}"
                text = await _expired_payment_banner(payer, lang, tr_map) + text
                text = await _render_chat_token(bot, telegram_id, text)
                if (await payment_screen_source(telegram_id, "picker") != source
                        or receipt is not None and await payment_form(receipt[0]) != receipt[1]):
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
        # A party-only tariff can occupy a non-zero index in the original list.
        _idx0, label, price = visible[0]
        key = StorageKey(bot_id=bot.id, chat_id=telegram_id, user_id=telegram_id)
        ctx = FSMContext(storage=_storage, key=key) if _storage is not None else None
        prior = await payment_form(ctx) if ctx is not None else None
        if (receipt is not None and prior != receipt[1]
                or prior is not None and prior.state not in (None, Registration.receipt_upload.state)):
            await bot.send_message(telegram_id, reg_i18n.tr_text(REOPEN, lang, tr_map))
            return None
        if ctx is not None and price > 0 and not await _save_offer(telegram_id, _idx0, context, (ctx, prior)):
            if previous is not None:
                await bot.send_message(telegram_id, reg_i18n.tr_text(REOPEN, lang, tr_map))
            return None
        # A free party tariff uses the track-specific welcome text.
        return await _show_payment_details(bot, telegram_id, ctx, label, price, participant_type=participant_type, context=context, prior=prior)
    except Exception as e:
        logger.error(f"Failed to start payment step for {telegram_id}: {e}")
        if isinstance(e, ReceiptStorageUnavailable) and has_paid_option:
            return await receipt_storage_unavailable(bot, telegram_id, lang, tr_map)
        try:
            if previous is not None:
                return e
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
    phrase = LOCKED.get((user or {}).get("payment_status"))
    if phrase:
        await callback.answer(reg_i18n.tr_text(phrase, lang, tr_map), show_alert=True)
        return
    visible = await _current_choices(user) if user else []
    context = _offer_context(user, visible) if user else ""
    if not await _payment_open(user) or proof != [_button_proof(context, str(idx))]:
        await callback.answer(reg_i18n.tr_text("Откройте оплату заново.", lang, tr_map), show_alert=True)
        return
    try:
        prior = await payment_form(state)
    except ReceiptStorageUnavailable:
        await callback.answer(reg_i18n.tr_text(REOPEN, lang, tr_map), show_alert=True)
        return
    if prior.state not in (None, Registration.receipt_upload.state):
        await callback.answer(reg_i18n.tr_text("Откройте оплату заново.", lang, tr_map), show_alert=True)
        return
    try:
        result = await _save_offer(callback.from_user.id, idx, context, (state, prior))
        if result is None:
            current = await get_user(callback.from_user.id)
            phrase = LOCKED.get((current or {}).get("payment_status"), REOPEN)
            return
        if price == 0:
            if prior.state == Registration.receipt_upload.state:
                await change_payment_form(state, prior, None)
            if result == free_notice.UNCONFIRMED:
                phrase = _FREE_DELIVERY_UNCONFIRMED
            elif result != free_notice.SENT:
                from handlers.registration import send_completion_and_bonus
                err = await send_completion_and_bonus(
                    callback.bot, callback.from_user.id, participant_type=current_track,
                    free_ticket=result, offer_city=user.get("event_city"),
                )
                if err is not None:
                    phrase = _FREE_DELIVERY_UNCONFIRMED
            return
        await _show_payment_details(
            callback.bot, callback.from_user.id, state, label, price, participant_type=current_track,
            context=context, prior=prior,
        )
    except ReceiptStorageUnavailable:
        phrase = REOPEN
    except Exception as e:
        logger.error(f"process_payment_option failed for {callback.from_user.id}: {e}")
        if price == 0:
            phrase = _FREE_DELIVERY_UNCONFIRMED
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
    active = await payment_form(state)
    if active.state not in (None, Registration.receipt_upload.state):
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
        if len(visible) == 1:
            _, label, amount = visible[0]
            price = f"{amount:,}".replace(",", " ")
            parts.append(f"<b>{html.escape(label)} · {price} ₽</b>")
        block = _format_requisites_block(await _resolve_requisites(callback.from_user.id, user=later_user), lang, tr_map, label=await ui_text("payment_requisites_label_text", later_city))
        if block:
            parts.append(block)
        deadline = _deadline_text(await get_setting_typed_for_city("payment_deadline", later_city))
        deadline_line = _deadline_line(deadline, lang, tr_map)
        if deadline_line:
            parts.append(deadline_line)
            expired_banner = await _expired_payment_banner(later_user, lang, tr_map)
            if expired_banner:
                parts.append(expired_banner.rstrip("\n"))
        parts.append(reg_i18n.tr_text(
            await get_setting_typed_for_city("payment_pay_later_menu_hint_text", later_city), lang, tr_map,
        ))
        menu = await get_main_menu_kb(telegram_id)
        if await payment_form(state) != active or await payment_screen_source(telegram_id, "defer") != source:
            stale = True
            return
        await callback.message.answer("\n\n".join(parts), parse_mode="HTML", reply_markup=menu)
        if await payment_form(state) != active or await payment_screen_source(telegram_id, "defer") != source:
            return
        if not await change_payment_form(state, active, None):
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
    bot: Bot, telegram_id: int, state: FSMContext | None, option_label: str, option_price: int,
    participant_type: str | None = None, *, context: str = "", prior=None,
):
    lang, tr_map = await i18n_service.context(telegram_id)
    if state is None and option_price > 0:
        return await receipt_storage_unavailable(bot, telegram_id, lang, tr_map)
    if prior is None and state is not None and (context or isinstance(state, FSMContext)):
        prior = await payment_form(state)
    source = await payment_screen_source(telegram_id, "details", render=True) if context else None
    payer = source[0] if source else await get_user(telegram_id)
    if context and (not await _payment_open(payer) or context != _offer_context(payer, await _current_choices(payer))):
        return
    pay_city = (payer or {}).get("event_city")
    requisites = await _resolve_requisites(telegram_id, user=payer)  # per-LC card, else shared
    if menu_payer.get() is not None and (not (requisites or "").strip()
            or prior is not None and prior.state not in (None, Registration.receipt_upload.state)):
        await bot.send_message(telegram_id, reg_i18n.tr_text(REOPEN, lang, tr_map))
        return
    deadline = _deadline_text(await get_setting_typed_for_city("payment_deadline", pay_city))
    penalties = _as_lines(await get_setting_typed_for_city("penalty_schedule", pay_city))

    if option_price == 0:
        from handlers.registration import send_completion_and_bonus
        # WR-01: thread participant_type so a free-tariff or free-option-among-many party
        # delegate gets approve_text__party instead of always falling back to the global text.
        result = await send_completion_and_bonus(bot, telegram_id, participant_type=participant_type)
        if prior is not None and context:
            await change_payment_form(state, prior, None)
        elif state is not None:
            await state.clear()
        return result

    # Phase 17.1 (17.1-02): каркас экрана — шаблон из реестра (payment_details_template_text);
    # условные блоки (реквизиты / дедлайн / штрафы) по-прежнему собирает бот и подставляет
    # в {requisites}/{deadline}/{penalties} УЖЕ с завершающей пустой строкой ("\n\n") — или
    # пустой строкой, если блока нет. Так дефолт шаблона рендерится байт-в-байт как прежний
    # "\n".join(parts). Подстановка цепочкой .replace, не .format (посторонние {} в тексте
    # менеджера не должны ронять экран оплаты).
    block = _format_requisites_block(requisites, lang, tr_map, label=await ui_text("payment_requisites_label_text", pay_city))  # WR-05: shared resolve/escape/format
    requisites_block = f"{block}\n\n" if block else ""
    deadline_label = await ui_text("payment_deadline_label_text", pay_city)
    deadline_line = _deadline_line(deadline, lang, tr_map, label=deadline_label)
    deadline_block = f"{deadline_line}\n\n" if deadline_line else ""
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
    if deadline_line and "{deadline}" not in tpl:
        text += f"\n\n{deadline_line}"
    text = await _expired_payment_banner(payer, lang, tr_map) + text

    text = await _render_chat_token(bot, telegram_id, text)
    later = _pay_later_btn(lang, tr_map, label=await ui_text("payment_pay_later_button_text", pay_city), context=context)
    if context and payer.get("payment_option") != option_label:
        await bot.send_message(telegram_id, reg_i18n.tr_text("Откройте оплату заново.", lang, tr_map))
        return
    pending, form = new_receipt_forms(payer)
    renewed = previous_receipt_application(prior, payer)
    if renewed:
        # Until the new screen arrives, even a concurrent file still sees the old binding.
        if await payment_form(state) != prior:
            await bot.send_message(telegram_id, reg_i18n.tr_text(REOPEN, lang, tr_map))
            return
    elif prior is not None:
        if not await change_payment_form(state, prior, pending):
            await bot.send_message(telegram_id, reg_i18n.tr_text("Откройте оплату заново.", lang, tr_map))
            return
    else:
        await state.set_state(Registration.receipt_upload)
    try:
        ordered = isinstance(state, FSMContext) and payer and await receipt_order_required(payer, option_price, requisites)
        if context:
            visible = await _current_choices(payer)
            bank = await _resolve_requisites(telegram_id, user=payer)
            due = await get_setting_typed_for_city("payment_deadline", pay_city)
            enabled = await get_setting_typed_for_city("payment_enabled", pay_city)
            # Recheck after the FSM write, immediately before sending the details.
            latest = await payment_screen_source(telegram_id, "details")
            current = latest[0]
            if (latest != source or not _eligible_payer(current) or enabled != "on"
                    or context != _offer_context(current, visible)
                    or current.get("payment_option") != option_label
                    or current.get("local_committee") != payer.get("local_committee")
                    or requisites != bank or deadline != _deadline_text(due)):
                if not renewed:
                    await change_payment_form(state, pending, None)
                await bot.send_message(telegram_id, reg_i18n.tr_text("Откройте оплату заново.", lang, tr_map))
                return
        sent = await bot.send_message(
            telegram_id, text, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[later]]),
        )
        if ordered or renewed:
            form = delivered_receipt_form(form, getattr(sent, "message_id", None))
    except Exception:
        if prior is not None and not renewed:
            await change_payment_form(state, pending, None)
        raise
    if renewed:
        current = await get_user(telegram_id)
        if not _eligible_payer(current) or receipt_identity(current) != receipt_identity(payer):
            await bot.send_message(telegram_id, reg_i18n.tr_text(REOPEN, lang, tr_map))
            return
    if prior is not None and not await change_payment_form(state, prior if renewed else pending, form):
        return
    # User now owes payment — schedule deadline reminders up front (not at receipt upload).
    if source is None:
        await _schedule_deadline_reminders(telegram_id)
    else:
        await _schedule_deadline_reminders(telegram_id, source=source, screen="details")


_RECEIPT_MIN_INTERVAL_SEC = 3
_last_receipt_upload: dict[int, float] = {}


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
    *, document: bool,
):
    error = receipt_file_error(media, document=document)
    await receipt_entry(message, allowed_type=error != "payment_receipt_bad_type_text")
    if not error and _receipt_rate_limited(message.from_user.id):
        error = "payment_receipt_rate_limited_text"
    if error:
        if error != "payment_receipt_bad_type_text":
            await _receipt_outcome(message.from_user.id, "failed")
        await reg_i18n.say(message, await ui_text(error))
        return
    await _finalize_receipt(message, state, media.file_id)


@router.message(Registration.receipt_upload, F.document)
async def process_receipt_document(message: types.Message, state: FSMContext):
    await _receive_receipt(message, state, message.document, document=True)


@router.message(Registration.receipt_upload, F.photo)
async def process_receipt_photo(message: types.Message, state: FSMContext):  # IN-03: bot param was unused
    photo = message.photo[-1] if message.photo else None
    await _receive_receipt(message, state, photo, document=False)


# ~F.text.startswith("/") lets commands (/start, /cancel) fall THROUGH this catch-all.
# payment.router is included before registration.router, so without this exclusion the
# catch-all swallowed /start and stranded the user in the payment window with no escape.
@router.message(Registration.receipt_upload, ~F.text.startswith("/"))
async def process_receipt_invalid(message: types.Message, state: FSMContext):
    if (message.text and message.chat.type == "private" and message.from_user
            and state.key.chat_id == state.key.user_id == message.from_user.id == message.chat.id
            and await menu_key_for_text(message.text, message) == "menu_payment"):
        from handlers.user_actions import upload_receipt_entry
        await upload_receipt_entry(message, message.bot, receipt_state=state)
        return
    await reg_i18n.say(message, await ui_text("payment_receipt_invalid_text"))


async def _notify_receipt(bot, user: dict | None, telegram_id: int) -> None:
    await notify_receipt(
        bot, user, telegram_id,
        capability_holders=capability_holders, notify_by_capability=notify_by_capability,
    )


async def _confirm_saved_receipt(message: types.Message, telegram_id: int, city: str | None) -> None:
    await confirm_saved_receipt(
        message, telegram_id, city,
        get_setting_typed_for_city=get_setting_typed_for_city, get_main_menu_kb=get_main_menu_kb,
    )


async def _finalize_receipt(message: types.Message, state: FSMContext, file_id: str):
    if not isinstance(file_id, str) or not file_id.strip():
        await reg_i18n.say(message, await ui_text("payment_receipt_invalid_text"))
        return
    telegram_id = message.from_user.id
    # Telegram message numbers are ordered within one chat. Only compare the payer's own chat.
    private_chat = getattr(getattr(message, "chat", None), "id", None) == telegram_id
    message_id = getattr(message, "message_id", None) if private_chat else None
    try:
        if isinstance(state, FSMContext) and state.key.user_id != telegram_id:
            raise ReceiptApplicationChanged
        shown, clear_form = await _receipt_cleanup(state, message_id)
        user = await get_user(telegram_id)
        current = receipt_identity(user)
        if shown is not None and shown != current:
            raise ReceiptApplicationChanged
        with for_receipt_application(current):
            accepted = await submit_payment_receipt(telegram_id, file_id, message_id)
        if not accepted:
            await _explain_closed_upload(message, clear_form, message_id)
            return
    except ReceiptApplicationChanged:
        await _receipt_outcome(telegram_id, "failed")
        await reg_i18n.say(message, "Заявка или тариф изменились. Откройте оплату заново через /start.")
        return
    except Exception:
        logger.exception("Could not save receipt for user=%s", telegram_id)
        await _receipt_outcome(telegram_id, "failed")
        await reg_i18n.say(message, "Не удалось сохранить чек. Попробуй отправить его чуть позже.")
        return
    await _after_receipt_saved(message, user, clear_form)


async def _after_receipt_saved(message, user, clear_form):
    telegram_id = message.from_user.id
    await _receipt_outcome(telegram_id, "succeeded")
    logger.info(f"user={telegram_id} action=receipt_uploaded")

    # Ping admins so the receipt doesn't sit unseen in the «🧾 Чеки» queue. Fail-soft:
    # a notify error must never break the user's receipt confirmation below.
    try:
        await _notify_receipt(message.bot, user, telegram_id)
    except Exception as e:
        logger.error(f"Receipt admin-notify failed for {telegram_id}: {e}")

    # PAY-06: deadline reminders (T-3/T-1) are scheduled at payment ENTRY now
    # (_show_payment_details / process_pay_later), not here — by the time a receipt
    # is uploaded the status is 'receipt_sent' and send_payment_reminder self-guards
    # would suppress them anyway. cancel_payment_reminders runs when admin marks paid.

    if clear_form is not None:
        try:
            await clear_form()
        except Exception:
            logger.exception("Could not close the saved receipt form for user=%s", telegram_id)
    await _confirm_saved_receipt(message, telegram_id, (user or {}).get("event_city"))


async def _direct_offer(message, uid):
    """Match the user's own message and one current, payable tariff."""
    if (not isinstance(message, types.Message) or message.chat.type != "private"
            or message.chat.id != uid or not message.from_user or message.from_user.id != uid):
        return None
    media = message.document or (message.photo[-1] if message.photo else None)
    if receipt_file_error(media, document=bool(message.document)):
        return None
    source = await payment_screen_source(uid, "details", render=True)
    payer = source[0]
    if not await _payment_open(payer):
        return None
    choices = await _current_choices(payer)
    if len(choices) != 1 or choices[0][2] <= 0:
        return None
    _, label, amount = choices[0]
    if payer.get("payment_option") not in (None, "", label):
        return None
    bank = await _resolve_requisites(uid, user=payer)
    screen = [receipt_identity(payer), amount, label, bank, message.message_id, media.file_unique_id]
    context = hashlib.sha256(json.dumps(screen).encode()).hexdigest()
    return source, label, amount, media, _button_proof(context, "receipt")


@router.message(StateFilter(None), F.chat.type == "private", F.photo | F.document)
@settings_snapshot()
async def offer_direct_receipt(message: types.Message, state: FSMContext):
    uid = message.from_user.id
    if not await _payment_open(await get_user(uid)):
        raise SkipHandler
    media = message.document or message.photo[-1]
    error = receipt_file_error(media, document=bool(message.document))
    if error:
        await message.answer("Если это чек, пришли его как фото или PDF до 10 МБ.")
        return
    offer = await _direct_offer(message, uid)
    if not offer or await state.get_state() is not None:
        raise SkipHandler
    _, label, amount, _, proof = offer
    price = f"{amount:,}".replace(",", " ")
    await message.reply(
        f"Отправить этот файл организаторам как чек за участие в NatCo’27?\n"
        f"<b>{html.escape(label)} · {price} ₽</b>",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Отправить чек на проверку", callback_data="nc_check:" + proof)],
            [InlineKeyboardButton(text="Не отправлять", callback_data="nc_cancel")],
        ]),
    )


@router.callback_query(F.data == "nc_cancel", F.message.chat.type == "private")
async def dismiss_direct_receipt(callback: types.CallbackQuery):
    await callback.answer()
    await callback.message.edit_text("Файл не отправлен на проверку.")


@router.callback_query(F.data.startswith("nc_check:"), F.message.chat.type == "private")
@settings_snapshot()
async def confirm_direct_receipt(callback: types.CallbackQuery, state: FSMContext):
    from domain.payment import _screen_source
    uid = callback.from_user.id
    original = getattr(callback.message, "reply_to_message", None)
    offer = await _direct_offer(original, uid)
    if not offer or callback.data != "nc_check:" + offer[-1]:
        user = await get_user(uid)
        notice = LOCKED.get((user or {}).get("payment_status"))
        await callback.answer(notice or "Не удалось сверить файл и тариф. Пришли чек ещё раз.", show_alert=True)
        return
    source, label, _, media, _ = offer
    active = await payment_form(state)
    if active.state is not None:
        await callback.answer("Заверши текущий шаг и пришли чек ещё раз.", show_alert=True)
        return
    if _receipt_rate_limited(uid):
        await callback.answer("Подожди несколько секунд и попробуй ещё раз.", show_alert=True)
        return

    async def verify(conn):
        return (await _screen_source(conn, uid, "details") == source
                and await receipt_form_is_current(conn, (state, active)))

    user = await get_user(uid)
    await receipt_entry(original, allowed_type=True)
    try:
        with for_receipt_application(receipt_identity(source[0])):
            saved = await submit_payment_receipt(uid, media.file_id, original.message_id,
                                                 direct=(label, verify))
    except ReceiptApplicationChanged:
        saved = False
    except Exception:
        logger.exception("Could not save an explicitly confirmed receipt")
        await _receipt_outcome(uid, "failed")
        await callback.answer("Не удалось сохранить чек. Попробуй ещё раз.", show_alert=True)
        return
    if not saved:
        await _receipt_outcome(uid, "failed")
        await callback.answer("Условия изменились или чек уже получен. Проверь статус через /start.", show_alert=True)
        return
    try:
        await callback.answer("Чек принят")
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        logger.warning("Could not remove receipt confirmation buttons")
    await _after_receipt_saved(original, user, None)

