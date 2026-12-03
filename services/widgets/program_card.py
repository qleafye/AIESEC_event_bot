"""Карточка «Сейчас / Дальше» в личном чате. Город и сессии — те же, что у полной программы.

Переключатель меняет данные того же сообщения. Дата форума не сдвигается: учебные
часы живут отдельной настройкой и подписаны на карточке.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime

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

ACTION_NOW = "c"
ACTION_NEXT = "d"
ACTION_ALL = "p"
PROGRAM_ACTIONS = frozenset({ACTION_NOW, ACTION_NEXT, ACTION_ALL})
DEMO_KEY = "widget_demo_clock"

PROGRAM_HTML = (
    "<style>button.tab{background:transparent;color:inherit;border:1px solid currentColor}"
    "button.on{background:var(--tg-theme-button-color);color:var(--tg-theme-button-text-color)}"
    "</style><p id=demo></p><p>"
    "<button id=c class=tab type=button>Сейчас</button> "
    "<button id=d class=tab type=button>Дальше</button></p><div id=box></div>"
    "<script>var W=window.TelegramWidget;"
    "var WORDS={before:'Сейчас сессий нет. Первая ещё впереди.',"
    "break:'Сейчас перерыв.',after:'На сегодня сессии закончились.',"
    "empty:'Опубликованных сессий нет.',off:'Программа выключена.'};"
    "function esc(s){return String(s).replace(/[&<>]/g,function(c){"
    "return {'&':'&amp;','<':'&lt;','>':'&gt;'}[c]})}"
    "function parsed(){var raw=W&&W.chatData;if(!raw)return {};"
    "if(typeof raw==='object')return raw;try{return JSON.parse(raw)}catch(e){return {}}}"
    "function draw(){var d=parsed();"
    "document.getElementById('c').className='tab'+(d.mode==='d'?'':' on');"
    "document.getElementById('d').className='tab'+(d.mode==='d'?' on':'');"
    "document.getElementById('demo').textContent=d.demo||'';"
    "var h=WORDS[d.status]?'<p>'+esc(WORDS[d.status])+'</p>':'';"
    "(d.rows||[]).forEach(function(r){h+='<p><b>'+esc(r[0])+'</b><br>'+esc(r[1])"
    "+'<br><small>Зал: '+esc(r[2]||'—')+'</small></p>'});"
    "document.getElementById('box').innerHTML=h}"
    "if(W&&W.onEvent)W.onEvent('chatDataChanged',draw);draw();"
    "function go(code){if(!(W&&W.request))return;W.request(code)}"
    "document.getElementById('c').addEventListener('click',function(){go('c')});"
    "document.getElementById('d').addEventListener('click',function(){go('d')});"
    "</script>"
)
check_html(PROGRAM_HTML)


def program_action(data: str | None) -> str | None:
    if data in PROGRAM_ACTIONS:
        return data
    if isinstance(data, str) and data.startswith("wg:"):
        code = data[3:]
        if code in PROGRAM_ACTIONS:
            return code
    return None


def parse_demo_clock(raw) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%d.%m.%Y %H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def focus_from_days(days: list, today: str, now_hhmm: str, mode: str, demo: str) -> dict:
    """Что показать: идущие сессии, ближайшие (включая два зала) или пустое состояние."""
    items = []
    for day in days or []:
        for slot in day.get("slots") or []:
            for session in slot.get("sessions") or []:
                items.append({
                    "day": day["day"],
                    "start": session["start_time"],
                    "end": session["end_time"],
                    "title": session.get("title") or "",
                    "hall": session.get("hall_name") or "—",
                })
    now_rows = [
        s for s in items
        if s["day"] == today and s["start"] <= now_hhmm < s["end"]
    ]
    upcoming = [s for s in items if (s["day"], s["start"]) > (today, now_hhmm)]
    nxt = []
    if upcoming:
        first = min((s["day"], s["start"]) for s in upcoming)
        nxt = [s for s in upcoming if (s["day"], s["start"]) == first]
    past = [s for s in items if (s["day"], s["end"]) <= (today, now_hhmm)]
    chosen = ACTION_NEXT if mode == ACTION_NEXT else ACTION_NOW
    if chosen == ACTION_NEXT:
        shown = nxt
        status = "next" if shown else ("after" if items else "empty")
    elif now_rows:
        shown = now_rows
        status = "now"
    elif nxt and past:
        shown = []
        status = "break"
    elif nxt:
        shown = []
        status = "before"
    else:
        shown = []
        status = "after" if items else "empty"
    rows = [[f"{s['start']}–{s['end']}", s["title"], s["hall"]] for s in shown]
    return {"mode": chosen, "status": status, "demo": demo, "rows": rows}


def pack_focus(view: dict) -> str:
    payload = json.dumps(view, ensure_ascii=False, separators=(",", ":"))
    if utf8_len(payload) <= STATE_MAX_BYTES:
        return payload
    slim = dict(view)
    slim["rows"] = [
        [row[0], (row[1][:40] + "…") if len(row[1]) > 40 else row[1], row[2]]
        for row in view.get("rows") or []
    ]
    payload = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
    if utf8_len(payload) <= STATE_MAX_BYTES:
        return payload
    slim["rows"] = []
    return json.dumps(slim, ensure_ascii=False, separators=(",", ":"))


def focus_text(view: dict) -> str:
    lines = ["<b>Программа</b>"]
    if view.get("demo"):
        lines.append(view["demo"])
    words = {
        "before": "Сейчас сессий нет. Первая ещё впереди.",
        "break": "Сейчас перерыв.",
        "after": "На сегодня сессии закончились.",
        "empty": "Опубликованных сессий нет.",
        "off": "Программа выключена.",
    }
    if view.get("status") in words:
        lines.append(words[view["status"]])
    for start, title, hall in view.get("rows") or []:
        lines.append(f"{start} — {title}")
        lines.append(f"Зал: {hall}")
    which = "Дальше" if view.get("mode") == ACTION_NEXT else "Сейчас"
    lines.append(f"Показано: {which}")
    return "\n".join(lines)


def program_markup():
    from aiogram.types import InlineKeyboardButton
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="Сейчас", callback_data="wg:c"),
        InlineKeyboardButton(text="Дальше", callback_data="wg:d"),
    )
    builder.row(InlineKeyboardButton(text="Вся программа", callback_data="wg:p"))
    return builder.as_markup()


async def load_focus(telegram_id: int, mode: str) -> dict:
    from domain.cities import get_setting_typed_for_city
    from domain.settings.schema import get_setting_typed
    from handlers.forum.program import _resolve_delegate_city
    from services.forum.program import build_delegate_program
    from services.infra.timeutil import city_now

    city = await _resolve_delegate_city(telegram_id)
    if await get_setting_typed_for_city("menu_program", city) != "on":
        return {"mode": ACTION_NOW, "status": "off", "demo": "", "rows": []}
    clock = parse_demo_clock(await get_setting_typed(DEMO_KEY))
    if clock is not None:
        at = clock
        demo = f"Учебное время: {clock.strftime('%d.%m.%Y %H:%M')}"
    else:
        at = await city_now(city)
        demo = ""
    days = await build_delegate_program(city, at)
    return focus_from_days(days, at.strftime("%Y-%m-%d"), at.strftime("%H:%M"), mode, demo)


async def send_program_card(message) -> None:
    view = await load_focus(message.from_user.id, ACTION_NOW)
    markup = program_markup()
    try:
        await message.bot(SendWidget(
            chat_id=message.chat.id,
            html=PROGRAM_HTML,
            caption="Сейчас и дальше в программе. Если карточка не открылась, кнопки под сообщением.",
            chat_data=pack_focus(view),
            allow_queries=True,
            reply_markup=markup,
        ))
    except TelegramAPIError:
        logger.warning("sendWidget программы не принят, остаётся текст")
        await message.answer(focus_text(view), reply_markup=markup)


async def open_full_program(message) -> None:
    from handlers.forum.program import send_program_schedule_text
    from handlers.user_actions import show_program_rest

    if await send_program_schedule_text(message):
        return
    await show_program_rest(message)


async def _edit_same(bot, chat_id: int, message_id: int, view: dict, message=None) -> None:
    try:
        await bot(EditMessageWidgetData(
            chat_id=chat_id, message_id=message_id, chat_data=pack_focus(view),
        ))
        return
    except TelegramAPIError:
        logger.warning("editMessageWidgetData программы не принят")
    text = focus_text(view)
    markup = program_markup()
    if message is not None and hasattr(message, "edit_text"):
        try:
            await message.edit_text(text, reply_markup=markup)
            return
        except TelegramAPIError:
            pass
    try:
        await bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, reply_markup=markup)
    except TelegramAPIError:
        logger.warning("текст программы в том же сообщении не обновился")


async def perform_program(action: str, *, bot, chat_id, actor_id, message_id, message) -> str:
    if message.chat.type != "private" or actor_id != chat_id:
        await message.answer("Это действие доступно только в личном чате.")
        return "deny"
    if action == ACTION_ALL:
        await open_full_program(message)
        return "open"
    view = await load_focus(actor_id, action)
    if message_id is not None:
        await _edit_same(bot, chat_id, message_id, view, message)
    return "ok"


def _as_int(value):
    return value if isinstance(value, int) else None


def _as_str(value):
    return value if isinstance(value, str) else None


async def handle_program_query(bot, raw: dict) -> None:
    from services.widgets.summary import Outbound

    user = raw.get("from") if isinstance(raw.get("from"), dict) else {}
    chat = raw.get("chat") if isinstance(raw.get("chat"), dict) else {}
    actor_id = _as_int(user.get("id"))
    chat_id = _as_int(chat.get("id"))
    action = program_action(_as_str(raw.get("data")))
    code = "bad"
    if action and chat_id is not None and actor_id == chat_id and chat.get("type") == "private":
        message = Outbound(bot, chat_id, actor_id, _as_str(user.get("username")))
        code = await perform_program(
            action, bot=bot, chat_id=chat_id, actor_id=actor_id,
            message_id=_as_int(raw.get("message_id")), message=message,
        )
    elif action:
        code = "deny"
    query_id = raw.get("id") if isinstance(raw.get("id"), str) else ""
    if query_id:
        try:
            await bot(AnswerWidgetQuery(widget_query_id=query_id, data=code))
        except TelegramAPIError:
            logger.warning("answerWidgetQuery программы не принят")
    logger.info("widget program %s", code)
