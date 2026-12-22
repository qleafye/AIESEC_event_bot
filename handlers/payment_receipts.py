"""Notifications and form handling after a payment receipt is submitted."""
import html
import logging
from functools import partial

from aiogram import types
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext

from config import config
from database.db import get_staff_city, get_user
from database.fsm_storage import SqliteStorage
from domain.cities import cities_module_on, get_city, normalize_city
from domain.settings.schema import SETTINGS_SCHEMA
from handlers.i18n import reg_i18n
from handlers.states import Registration

logger = logging.getLogger("handlers.payment")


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


async def notify_receipt(
    bot, user: dict | None, telegram_id: int, *, capability_holders, notify_by_capability,
) -> None:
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


async def confirm_saved_receipt(
    message: types.Message, telegram_id: int, city: str | None, *,
    get_setting_typed_for_city, get_main_menu_kb,
) -> None:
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
