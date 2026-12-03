"""Подтверждение рассылки по фильтру в личном чате.

Город, статус и текст читаются с сервера. Нажатие старой карточки не откатывает текст
и не шлёт второе письмо. Список получателей пересчитывается перед отправкой.
"""
from __future__ import annotations

import asyncio
import html
import secrets
import json
import logging

from aiogram.exceptions import TelegramAPIError

from services.widgets.api import (
    STATE_MAX_BYTES,
    AnswerWidgetQuery,
    EditMessageWidgetData,
    SendWidget,
    check_html,
    utf8_len,
)

logger = logging.getLogger(__name__)

ACTION_SEND = "u"
ACTION_EDIT = "e"
_STATUS = {
    "approved": "Одобрены",
    "pending": "На рассмотрении",
    "rejected": "Отклонены",
    "waitlist": "Лист ожидания",
}
_LOCKS: dict[int, asyncio.Lock] = {}

CARD_HTML = (
    "<p id=box></p><p>"
    "<button id=u type=button>Отправить сейчас</button> "
    "<button id=e type=button>Исправить текст</button></p>"
    "<script>var W=window.TelegramWidget;"
    "function esc(s){return String(s).replace(/[&<>]/g,function(c){"
    "return {'&':'&amp;','<':'&lt;','>':'&gt;'}[c]})}"
    "function parsed(){var raw=W&&W.chatData;if(!raw)return {};"
    "if(typeof raw==='object')return raw;try{return JSON.parse(raw)}catch(e){return {}}}"
    "function draw(){var d=parsed();"
    "document.getElementById('box').innerHTML='<p>'+esc(d.text||'')+'</p>'"
    "+'<p>'+esc(d.city||'')+'</p><p>'+esc(d.status||'')+'</p>'"
    "+'<p>Получателей: '+esc(d.n||0)+'</p>'}"
    "if(W&&W.onEvent)W.onEvent('chatDataChanged',draw);draw();"
    "function go(kind){if(!(W&&W.request))return;var d=parsed();"
    "if(d.g)W.request(kind+':'+d.g)}"
    "document.getElementById('u').addEventListener('click',function(){go('u')});"
    "document.getElementById('e').addEventListener('click',function(){go('e')});"
    "</script>"
)
check_html(CARD_HTML)


def broadcast_action(data: str | None):
    if not isinstance(data, str):
        return None
    raw = data[3:] if data.startswith("wb:") else data
    if raw == ACTION_EDIT:
        return ("edit", None)
    if raw == ACTION_SEND:
        return ("send", None)
    if raw.startswith(("u:", "e:")):
        try:
            return ("edit" if raw.startswith("e:") else "send", int(raw.split(":", 1)[1]))
        except ValueError:
            return None
    return None


def _lock(chat_id: int) -> asyncio.Lock:
    lock = _LOCKS.get(chat_id)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[chat_id] = lock
    return lock


async def _labels(filters: list) -> tuple[str, str]:
    from domain.cities import city_label

    city = ""
    status = ""
    for item in filters or []:
        if not isinstance(item, dict):
            continue
        if item.get("field") == "event_city" and not city:
            city = str(item.get("label") or "")
            if not city and item.get("value"):
                city = await city_label(str(item["value"]))
        if item.get("field") == "status" and not status:
            status = str(item.get("label") or _STATUS.get(item.get("value"), ""))
    return city, status


async def audience(actor_id: int, filters: list) -> list[int]:
    from database.db import count_and_list_filtered
    from services.comms.broadcast_scope import restrict_to_sender_city

    ids = await count_and_list_filtered(list(filters or []))
    ids = await restrict_to_sender_city(actor_id, ids)
    return sorted({int(item) for item in ids})


def pack_view(view: dict) -> str:
    body = {
        "g": view["g"],
        "n": view["n"],
        "city": view["city"],
        "status": view["status"],
        "text": view["text"],
    }
    payload = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    if utf8_len(payload) <= STATE_MAX_BYTES:
        return payload
    body["text"] = ""
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


async def _view(actor_id: int, text: str, filters: list, gen: int, ids: list[int] | None = None) -> dict:
    city, status = await _labels(filters)
    found = ids if ids is not None else await audience(actor_id, filters)
    return {
        "g": gen,
        "n": len(found),
        "city": city,
        "status": status,
        "text": text,
        "ids": found,
    }


def card_markup(gen: int):
    from aiogram.types import InlineKeyboardButton
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text="Отправить сейчас", callback_data=f"wb:u:{gen}"))
    builder.row(InlineKeyboardButton(text="Исправить текст", callback_data=f"wb:e:{gen}"))
    return builder.as_markup()


def card_text(view: dict) -> str:
    return (
        f"{view['text']}\n\n"
        f"{view['city']}\n{view['status']}\n"
        f"Получателей: {view['n']}\n\n"
        "Проверьте текст и нажмите «Отправить сейчас»."
    )


async def _send_card(message, view: dict) -> bool:
    markup = card_markup(view["g"])
    payload = pack_view(view)
    template = CARD_HTML
    if not json.loads(payload)["text"]:
        template = "<p>" + html.escape(view["text"]).replace("\n", "<br>") + "</p>" + template
    try:
        check_html(template)
        await message.bot(SendWidget(
            chat_id=message.chat.id,
            html=template,
            caption="Проверьте текст, город, статус и число людей. Потом нажмите «Отправить сейчас».",
            chat_data=payload,
            allow_queries=True,
            reply_markup=markup,
        ))
        return True
    except (ValueError, TelegramAPIError):
        logger.warning("sendWidget рассылки не принят, остаётся текст")
        try:
            text = card_text(view)
            if len(text.encode("utf-16-le")) // 2 > 4096:
                await message.answer(view["text"], parse_mode=None)
                text = card_text({**view, "text": ""}).lstrip()
            await message.answer(text, reply_markup=markup, parse_mode=None)
            return True
        except TelegramAPIError:
            return False


async def offer_filter_card(message, state, text: str, filters: list) -> bool:
    from handlers.states import Broadcast

    gen = secrets.randbits(51) + 1
    view = await _view(message.from_user.id, text, filters, gen)
    if not await _send_card(message, view):
        return False
    await state.update_data(
        bc_card_text=text,
        bc_card_filters=list(filters),
        bc_card_gen=gen,
        bc_card_ids=view["ids"],
        bc_card_sent_gen=None,
    )
    await state.set_state(Broadcast.confirm)
    return True


def _private(message, actor_id: int) -> bool:
    chat = getattr(message, "chat", None)
    return getattr(chat, "type", None) == "private" and getattr(chat, "id", None) == actor_id


async def start_text_edit(message, state, gen: int | None) -> str:
    from handlers.states import Broadcast

    actor = getattr(getattr(message, "from_user", None), "id", None)
    if not isinstance(actor, int) or not _private(message, actor):
        await message.answer("Это действие доступно только в личном чате.")
        return "deny"
    data = await state.get_data()
    if not gen or gen != data.get("bc_card_gen"):
        return "stale"
    if data.get("bc_card_sent_gen"):
        await message.answer("Письмо уже ушло. Текст не меняется.")
        return "sent"
    await state.set_state(Broadcast.card_text)
    await message.answer("Пришлите новый текст обычным сообщением. Город и статус останутся теми же.")
    return "ask"


async def apply_card_text(message, state) -> bool:
    from handlers.states import Broadcast

    actor = message.from_user.id
    data = await state.get_data()
    if data.get("bc_card_sent_gen"):
        await message.answer("Письмо уже ушло. Текст не меняется.")
        await state.set_state(Broadcast.confirm)
        return False
    text = (message.text or "").strip()
    filters = data.get("bc_card_filters") or []
    gen = int(data.get("bc_card_gen") or 1) + 1
    view = await _view(actor, text, filters, gen)
    if not await _send_card(message, view):
        await message.answer("Не удалось показать карточку. Пришлите текст ещё раз.")
        return False
    await state.update_data(bc_card_text=text, bc_card_gen=gen, bc_card_ids=view["ids"])
    await state.set_state(Broadcast.confirm)
    return True


async def _edit_same(bot, chat_id: int, message_id: int, view: dict) -> None:
    try:
        await bot(EditMessageWidgetData(
            chat_id=chat_id, message_id=message_id, chat_data=pack_view(view),
        ))
    except TelegramAPIError:
        text = card_text(view)
        if len(text.encode("utf-16-le")) // 2 > 4096:
            text = card_text({**view, "text": ""}).lstrip()
        await bot.edit_message_text(
            text, chat_id=chat_id, message_id=message_id,
            reply_markup=card_markup(view["g"]), parse_mode=None,
        )


async def perform_send(message, state, bot, gen: int | None) -> str:
    actor = getattr(getattr(message, "from_user", None), "id", None)
    if not isinstance(actor, int) or not _private(message, actor):
        await message.answer("Это действие доступно только в личном чате.")
        return "deny"
    data = await state.get_data()
    current = int(data.get("bc_card_gen") or 0)
    if not gen or gen != current or not data.get("bc_card_filters"):
        await message.answer("Это старая карточка. Письмо не ушло, текст не откатился.")
        return "stale"
    if data.get("bc_card_sent_gen") == current:
        await message.answer("Письмо уже ушло. Второе не отправляется.")
        return "sent"
    from handlers.access.admin_caps import has_capability

    if not await has_capability(actor, "broadcast"):
        await message.answer("Права на рассылку больше нет. Письмо не ушло.")
        return "deny"
    filters = data.get("bc_card_filters") or []
    live = await audience(actor, filters)
    shown = sorted(int(item) for item in (data.get("bc_card_ids") or []))
    if live != shown:
        view = await _view(actor, data.get("bc_card_text") or "", filters, current, live)
        await state.update_data(bc_card_ids=live)
        message_id = getattr(message, "message_id", None)
        if isinstance(message_id, int):
            await _edit_same(bot, message.chat.id, message_id, view)
        await message.answer(
            "Список получателей изменился. На карточке новое число. "
            "Нажмите «Отправить сейчас» ещё раз, если всё верно."
        )
        return "refresh"
    if not live:
        await message.answer("Сейчас по этому фильтру никого нет. Письмо не ушло.")
        return "empty"
    text = data.get("bc_card_text") or ""
    async with _lock(actor):
        data = await state.get_data()
        if data.get("bc_card_gen") != gen:
            return "stale"
        if data.get("bc_card_sent_gen") == current:
            await message.answer("Письмо уже ушло. Второе не отправляется.")
            return "sent"
        await state.update_data(bc_card_sent_gen=current)
        failed = 0
        for tid in live:
            try:
                await bot.send_message(tid, text, parse_mode=None)
            except TelegramAPIError:
                failed += 1
        if failed:
            await message.answer(f"Доставлено: {len(live) - failed}. Ошибок отправки: {failed}.")
            return "partial"
    await message.answer(f"Письмо ушло {len(live)} людям.")
    return "ok"


def _as_int(value):
    return value if isinstance(value, int) else None


def _as_str(value):
    return value if isinstance(value, str) else None


async def handle_broadcast_query(bot, raw: dict) -> None:
    from services.widgets.adapter import fsm_context
    from services.widgets.summary import Outbound

    user = raw.get("from") if isinstance(raw.get("from"), dict) else {}
    chat = raw.get("chat") if isinstance(raw.get("chat"), dict) else {}
    actor_id = _as_int(user.get("id"))
    chat_id = _as_int(chat.get("id"))
    parsed = broadcast_action(_as_str(raw.get("data")))
    code = "bad"
    if parsed and chat_id is not None and actor_id == chat_id and chat.get("type") == "private":
        state = fsm_context(bot, chat_id, actor_id)
        message = Outbound(bot, chat_id, actor_id, _as_str(user.get("username")))
        message.message_id = _as_int(raw.get("message_id"))
        if state is None:
            code = "bad"
        elif parsed[0] == "edit":
            code = await start_text_edit(message, state, parsed[1])
        else:
            code = await perform_send(message, state, bot, parsed[1])
    elif parsed:
        code = "deny"
    query_id = raw.get("id") if isinstance(raw.get("id"), str) else ""
    if query_id:
        try:
            await bot(AnswerWidgetQuery(widget_query_id=query_id, data=code))
        except TelegramAPIError:
            logger.warning("answerWidgetQuery рассылки не принят")
    logger.info("widget broadcast %s", code)
