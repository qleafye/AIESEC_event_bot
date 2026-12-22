"""Явный выбор аудитории МСП внутри обычного редактора рассылок Telegram."""
from uuid import uuid4

from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton

from database import db
from database.fsm_storage import FormState, SqliteStorage
from handlers.states import Broadcast
from keyboards.builders import get_cancel_kb
from services.comms import msp_broadcast as audience
from services.infra.timeutil import msk_now

LABEL = "Зарегистрированы на выборы МСП"
PICK = "filter_opt:msp:"
SEND = "filter_opt:msp_send:"
_CHANGED = "Анкета или доступ к рассылке изменились. Откройте «Рассылки» и выберите аудиторию заново."
_EMPTY = "Получателей для напоминания сейчас нет. Рассылка отменена."
_STALE = "Это подтверждение устарело. Откройте последнюю карточку рассылки."


async def audience_menu(kb, admin_id, state):
    if isinstance(state, FSMContext):
        if state.key.chat_id != admin_id:
            return kb
        if (await state.get_data()).get("target_type") == "msp":
            await state.clear()
    ctx = await audience.context(admin_id)
    if ctx:
        kb.inline_keyboard.insert(1, [InlineKeyboardButton(text=LABEL, callback_data=PICK + str(ctx["poll"]))])
    return kb


def option_state(callback, raw_state=None):
    """Выбор аудитории и подтверждение используют пространство кнопок фильтра рассылок."""
    if callback.data.startswith(PICK):
        return raw_state == Broadcast.target_selection.state
    if callback.data.startswith(SEND):
        return True  # Оставшееся на экране старое подтверждение получит ответ.
    return raw_state == Broadcast.filter_field.state


async def select(callback, state):
    uid = callback.from_user.id
    ctx = await audience.context(uid)
    if not ctx or callback.message.chat.id != uid or callback.data != PICK + str(ctx["poll"]):
        await callback.answer(_CHANGED, show_alert=True)
        return
    ids = sorted(await audience.recipients(ctx["poll"]))
    if not ids:
        await callback.answer(_EMPTY, show_alert=True)
        return
    await state.set_data({"target_type": "msp", "target_users": ids, "msp_context": ctx,
                          "msp_draft": uuid4().hex})
    await state.set_state(Broadcast.message)
    await callback.message.edit_text(f"{LABEL} · {len(ids)}")
    await callback.message.answer("Отправьте сообщение для предпросмотра рассылки.", reply_markup=get_cancel_kb())
    await callback.answer()


async def preview(state, data, chat_id, ids):
    ctx = await audience.context(chat_id)
    if not ctx or ctx != data.get("msp_context"):
        return None, _CHANGED, 0
    selected = set(ids) & set(data["target_users"]) & await audience.recipients(ctx["poll"])
    muted = set() if data.get("bc_important") else selected & await db.notice_blocked_ids("broadcasts", msk_now())
    count = len(selected - muted)
    if not count:
        return None, _EMPTY, 0
    key = SEND + uuid4().hex
    await state.update_data(msp_send=key, msp_allowed=sorted(selected - muted), bc_users=sorted(selected),
                            bc_msp_draft=data["msp_draft"])
    warning = f"{LABEL} · {len(selected)}\n"
    if muted:
        warning += f"Пропустят по настройкам уведомлений: {len(muted)}.\n"
    return key, warning, count


async def claim(callback, state, data, ids):
    """Однократно занимаем конкретную подтверждённую карточку, в том числе после перезапуска."""
    if not callback.data.startswith(SEND) or callback.data != data.get("msp_send"):
        await callback.answer(_STALE, show_alert=True)
        return False
    sqlite = isinstance(state.storage, SqliteStorage)
    form = await state.storage.get_form(state.key) if sqlite else None
    ctx = await audience.context(callback.from_user.id)
    reason = None
    if not ctx or ctx != data.get("msp_context") or callback.message.chat.id != callback.from_user.id:
        reason = _CHANGED
    elif not ids or not set(ids) <= (set(data["msp_allowed"]) & await audience.recipients(ctx["poll"])):
        reason = "Состав получателей изменился. Выберите аудиторию заново."
    if await state.get_state() != Broadcast.confirm.state or await state.get_data() != data:
        await callback.answer(_STALE, show_alert=True)
        return False
    if sqlite:
        used = FormState(None, data["msp_send"])
        if form.state != Broadcast.confirm.state or not await state.storage.compare_and_set_state(state.key, form, used):
            await callback.answer(_STALE, show_alert=True)
            return False
        spent = await state.storage.get_form(state.key)
        if spent.state is None and spent.binding == used.binding:
            await state.storage.clear_if_revision(state.key, None, spent.revision)
    else:
        await state.clear()
    if reason:
        await callback.answer(reason, show_alert=True)
        return False
    return True


async def album_current(state, draft):
    if draft is None:
        return True
    data = await state.get_data()
    return data.get("msp_draft") == draft and await state.get_state() == Broadcast.message.state
