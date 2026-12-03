"""Подтверждение выдачи роли в личном чате.

Человек, права и город читаются с сервера в момент подтверждения. Нажатие старой
карточки не выдаёт роль и не откатывает уже сохранённую. Пока руководитель не
нажал «Подтвердить», строка в доступах не появляется.
"""
from __future__ import annotations

import asyncio
import json
import logging

from aiogram.exceptions import TelegramAPIError

from services.widgets.api import (
    STATE_MAX_BYTES,
    AnswerWidgetQuery,
    SendWidget,
    check_html,
    utf8_len,
)

logger = logging.getLogger(__name__)

ACTION_GRANT = "r"
STALE_TEXT = "Это старая карточка. Роль не изменилась."
NO_RIGHT_TEXT = "Права выдавать роли больше нет. Ничего не изменилось."
CITY_TEXT = "Ваш город изменился. Роль не выдана."
SAVED_TEXT = "Роль сохранена."
ALREADY_TEXT = "Роль уже такая."
CITY_OWNER_TEXT = "Сменить город может суперадмин."
EMPTY_POWERS = "сейчас нет прав"
_LOCKS: dict[int, asyncio.Lock] = {}

CARD_HTML = (
    "<p id=box></p><p><button id=r type=button>Подтвердить</button></p>"
    "<script>var W=window.TelegramWidget;"
    "function esc(s){return String(s).replace(/[&<>]/g,function(c){"
    "return {'&':'&amp;','<':'&lt;','>':'&gt;'}[c]})}"
    "function parsed(){var raw=W&&W.chatData;if(!raw)return {};"
    "if(typeof raw==='object')return raw;try{return JSON.parse(raw)}catch(e){return {}}}"
    "function draw(){var d=parsed();"
    "document.getElementById('box').innerHTML='<p>'+esc(d.who||'')+'</p>'"
    "+'<p>'+esc(d.role||'')+'</p><p>'+esc(d.powers||'')+'</p>'"
    "+'<p>'+esc(d.city||'')+'</p>'}"
    "if(W&&W.onEvent)W.onEvent('chatDataChanged',draw);draw();"
    "document.getElementById('r').addEventListener('click',function(){"
    "if(!(W&&W.request))return;var d=parsed();W.request('r:'+(d.g||1))});"
    "</script>"
)
check_html(CARD_HTML)


def role_action(data: str | None):
    if not isinstance(data, str):
        return None
    raw = data[3:] if data.startswith("wr:") else data
    if raw == ACTION_GRANT:
        return ("grant", None)
    if raw.startswith(ACTION_GRANT + ":"):
        try:
            return ("grant", int(raw.split(":", 1)[1]))
        except ValueError:
            return None
    return None


def _lock(chat_id: int) -> asyncio.Lock:
    lock = _LOCKS.get(chat_id)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[chat_id] = lock
    return lock


def _stored_city(data: dict) -> str | None:
    raw = data.get("role_card_city")
    if raw is None or raw == "":
        return None
    return str(raw)


def pack_view(view: dict) -> str:
    body = {
        "g": view["g"],
        "who": view["who"],
        "role": view["role"],
        "powers": view["powers"],
        "city": view["city"],
    }
    payload = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    if utf8_len(payload) <= STATE_MAX_BYTES:
        return payload
    body["powers"] = body["powers"][:180] + "…"
    payload = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    if utf8_len(payload) <= STATE_MAX_BYTES:
        return payload
    body["powers"] = ""
    body["who"] = ""
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


async def _powers(role: str) -> str:
    from domain.settings.schema import get_setting_typed
    from handlers.access.admin_caps import CAP_LABELS, role_caps_key
    from handlers.access.admin_roles import _known_caps

    caps = _known_caps(await get_setting_typed(role_caps_key(role)))
    if not caps:
        return EMPTY_POWERS
    return ", ".join(CAP_LABELS.get(cap, cap) for cap in caps)


async def _view(tid: int, role: str, issuer_city: str | None, gen: int) -> dict:
    from domain.cities import city_label
    from handlers.access.admin_caps import ROLES
    from services.access.person_label import person_label

    city = await city_label(issuer_city) if issuer_city else "все города"
    return {
        "g": gen,
        "who": await person_label(tid),
        "role": ROLES[role]["label"],
        "powers": await _powers(role),
        "city": city,
    }


def card_markup(gen: int):
    from aiogram.types import InlineKeyboardButton
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text="Подтвердить", callback_data=f"wr:r:{gen}"))
    return builder.as_markup()


def card_text(view: dict) -> str:
    return (
        f"{view['who']}\n{view['role']}\n{view['powers']}\n{view['city']}\n\n"
        "Проверьте человека, права и город. Потом нажмите «Подтвердить»."
    )


async def _send_card(message, bot, view: dict) -> bool:
    markup = card_markup(view["g"])
    if bot is not None:
        try:
            await bot(SendWidget(
                chat_id=message.chat.id,
                html=CARD_HTML,
                caption="Проверьте человека, права роли и город. Потом нажмите «Подтвердить».",
                chat_data=pack_view(view),
                allow_queries=True,
                reply_markup=markup,
            ))
            return True
        except TelegramAPIError:
            logger.warning("sendWidget выдачи роли не принят, остаётся текст")
    try:
        await message.answer(card_text(view), reply_markup=markup)
        return True
    except TelegramAPIError:
        return False


async def offer_role_card(callback, state, tid: int, role: str, issuer_city: str | None) -> bool:
    """Показать карточку и ничего не записывать. False — пусть кнопка сохранит роль как раньше."""
    message = callback.message
    if message is None:
        return False
    data = await state.get_data()
    gen = int(data.get("role_card_gen") or 0) + 1
    view = await _view(tid, role, issuer_city, gen)
    bot = getattr(callback, "bot", None) or getattr(message, "bot", None)
    if not await _send_card(message, bot, view):
        return False
    await state.update_data(
        role_card_gen=gen,
        role_card_tid=tid,
        role_card_role=role,
        role_card_city=issuer_city or "",
    )
    return True


def _private(message, actor_id: int) -> bool:
    chat = getattr(message, "chat", None)
    return getattr(chat, "type", None) == "private" and getattr(chat, "id", None) == actor_id


async def _assignment(tid: int, role: str) -> str:
    from domain.cities import city_label
    from database.db import get_staff_city
    from handlers.access.admin_caps import ROLES
    from services.access.person_label import person_label

    saved = await get_staff_city(tid)
    city = await city_label(saved) if saved else "все города"
    return (
        f"{await person_label(tid)} — {ROLES[role]['label']}.\n"
        f"Права: {await _powers(role)}.\n"
        f"Город: {city}.\n"
        f"{CITY_OWNER_TEXT}"
    )


async def perform_grant(message, state, bot, gen: int | None) -> str:
    actor = getattr(getattr(message, "from_user", None), "id", None)
    if not isinstance(actor, int) or not _private(message, actor):
        await message.answer("Это действие доступно только в личном чате.")
        return "deny"
    async with _lock(actor):
        data = await state.get_data()
        current = int(data.get("role_card_gen") or 0)
        wanted = current if gen is None else gen
        if wanted != current or current == 0:
            await message.answer(STALE_TEXT)
            return "stale"
        tid = data.get("role_card_tid")
        role = data.get("role_card_role")
        from handlers.access.admin_caps import ROLES, has_capability
        from handlers.access.admin_roles import (
            ROLES_ALL_CITIES_TARGET_TEXT,
            ROLES_OTHER_CITY_TARGET_TEXT,
            _foreign_person_denied,
            _issuer_city,
            commit_role_grant,
        )
        from database.db import get_staff_roles

        if not isinstance(tid, int) or role not in ROLES:
            await message.answer(STALE_TEXT)
            return "stale"
        if data.get("role_card_done_gen") == current:
            await message.answer(f"{ALREADY_TEXT}\n{await _assignment(tid, role)}")
            return "done"
        if not await has_capability(actor, "settings"):
            await message.answer(NO_RIGHT_TEXT)
            return "deny"
        issuer_city = await _issuer_city(message)
        if issuer_city != _stored_city(data):
            await message.answer(CITY_TEXT)
            return "city"
        previous = await get_staff_roles(tid)
        if previous and await _foreign_person_denied(
            message, issuer_city, tid, ROLES_ALL_CITIES_TARGET_TEXT, ROLES_OTHER_CITY_TARGET_TEXT,
        ):
            return "foreign"
        await state.update_data(role_card_done_gen=current)
        created = await commit_role_grant(actor, bot, tid, role, issuer_city)
    prefix = SAVED_TEXT if created else ALREADY_TEXT
    await message.answer(f"{prefix}\n{await _assignment(tid, role)}")
    return "ok" if created else "done"


def _as_int(value):
    return value if isinstance(value, int) else None


def _as_str(value):
    return value if isinstance(value, str) else None


async def handle_role_query(bot, raw: dict) -> None:
    from services.widgets.adapter import fsm_context
    from services.widgets.summary import Outbound

    user = raw.get("from") if isinstance(raw.get("from"), dict) else {}
    chat = raw.get("chat") if isinstance(raw.get("chat"), dict) else {}
    actor_id = _as_int(user.get("id"))
    chat_id = _as_int(chat.get("id"))
    parsed = role_action(_as_str(raw.get("data")))
    code = "bad"
    if parsed and chat_id is not None and actor_id == chat_id and chat.get("type") == "private":
        state = fsm_context(bot, chat_id, actor_id)
        message = Outbound(bot, chat_id, actor_id, _as_str(user.get("username")))
        message.message_id = _as_int(raw.get("message_id"))
        if state is None:
            code = "bad"
        else:
            code = await perform_grant(message, state, bot, parsed[1])
    elif parsed:
        code = "deny"
    query_id = raw.get("id") if isinstance(raw.get("id"), str) else ""
    if query_id:
        try:
            await bot(AnswerWidgetQuery(widget_query_id=query_id, data=code))
        except TelegramAPIError:
            logger.warning("answerWidgetQuery выдачи роли не принят")
    logger.info("widget role %s", code)
