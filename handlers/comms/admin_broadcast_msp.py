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
EVERYONE = "Напомнить всем"
PICK = "filter_opt:msp:"
ALL_PICK = PICK + "everyone:"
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
    rows = []
    for everyone in (False, True):
        group = await audience.load(admin_id, everyone=everyone)
        if group:
            rows.append([InlineKeyboardButton(text=EVERYONE if everyone else LABEL, callback_data=_pick(group))])
    kb.inline_keyboard[1:1] = rows
    return kb


def _pick(group):
    ctx = group.context
    if "poll_status" in ctx:
        return f"{ALL_PICK}{ctx['poll_status']}:{ctx['poll']}"
    return PICK + str(ctx["poll"])


def _summary(group, ids):
    if "poll_status" not in group.context:
        return f"{LABEL} · {len(ids)}"
    closed = " · анкета закрыта" if group.context["poll_status"] == "closed" else ""
    return (
        f"{EVERYONE}{closed}\n"
        f"Подтверждённые участники конференции: {len(group.conference & ids)}\n"
        f"{LABEL}: {len(group.election & ids)}\n"
        f"В обеих группах: {len(group.conference & group.election & ids)}\n"
        f"Всего без повторов: {len(ids)}"
    )


def option_state(callback, raw_state=None):
    """Выбор аудитории и подтверждение используют пространство кнопок фильтра рассылок."""
    if callback.data.startswith(PICK):
        return raw_state == Broadcast.target_selection.state
    if callback.data.startswith(SEND):
        return True  # Оставшееся на экране старое подтверждение получит ответ.
    return raw_state == Broadcast.filter_field.state


async def select(callback, state):
    uid = callback.from_user.id
    if callback.message.chat.id != uid:
        await callback.answer(_CHANGED, show_alert=True)
        return
    group = await audience.load(uid, everyone=callback.data.startswith(ALL_PICK), members=True)
    if not group or callback.data != _pick(group):
        await callback.answer(_CHANGED, show_alert=True)
        return
    ids = group.ids
    if not ids:
        await callback.answer(_EMPTY, show_alert=True)
        return
    await state.set_data({"target_type": "msp", "target_users": sorted(ids), "msp_context": group.context,
                          "msp_draft": uuid4().hex})
    await state.set_state(Broadcast.message)
    await callback.message.edit_text(_summary(group, ids))
    await callback.message.answer("Отправьте сообщение для предпросмотра рассылки.", reply_markup=get_cancel_kb())
    await callback.answer()


async def preview(state, data, chat_id, ids):
    ctx = data.get("msp_context") or {}
    group = await audience.load(chat_id, everyone="poll_status" in ctx, members=True)
    if not group or group.context != ctx:
        return None, _CHANGED, 0
    selected = set(ids) & set(data["target_users"]) & group.ids
    muted = set() if data.get("bc_important") else selected & await db.notice_blocked_ids("broadcasts", msk_now())
    count = len(selected - muted)
    if not count:
        return None, _EMPTY, 0
    key = SEND + uuid4().hex
    await state.update_data(msp_send=key, msp_allowed=sorted(selected - muted), bc_users=sorted(selected),
                            bc_msp_draft=data["msp_draft"])
    warning = _summary(group, selected) + "\n"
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
    ctx = data.get("msp_context") or {}
    everyone = "poll_status" in ctx
    group = await audience.load(callback.from_user.id, everyone=everyone, members=True)
    reason = None
    if not group or group.context != ctx or callback.message.chat.id != callback.from_user.id:
        reason = _CHANGED
    elif not ids or not set(ids) <= (set(data["msp_allowed"]) & group.ids):
        reason = "Состав получателей изменился. Выберите аудиторию заново."
    elif everyone:
        # Большая выборка могла читаться во время закрытия анкеты или смены прав.
        latest = await audience.load(callback.from_user.id, everyone=True)
        if not latest or latest.context != ctx:
            reason = _CHANGED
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
