"""Сводка анкеты в личном чате: подписи и ответы одной карточкой, правка только имени.

Состояние — черновик на сервере. Текст кнопки не содержит ответов: старая карточка
после правки имени не может вернуть прежнее имя. Новая сводка уходит следующим
сообщением, туда, где человек только что ответил.
"""
from __future__ import annotations

import json
import logging

from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from domain.regform.engine import summary_fields, validate_answer
from handlers.states import Registration
from services.widgets.api import (
    STATE_MAX_BYTES,
    AnswerWidgetQuery,
    SendWidget,
    check_html,
    utf8_len,
)
from services.widgets.probe import pilot_enabled

logger = logging.getLogger(__name__)

ACTION_NAME = "n"
ACTION_SEND = "s"
ACTION_ALL = "a"
SUMMARY_ACTIONS = frozenset({ACTION_NAME, ACTION_SEND, ACTION_ALL})

SUMMARY_HTML = (
    "<div id=box></div><p id=note></p>"
    "<button id=n type=button>Исправить имя</button>"
    "<button id=s type=button>Отправить заявку</button>"
    "<button id=a type=button>Проверить все ответы</button>"
    "<script>"
    "var W=window.TelegramWidget;"
    "function esc(s){return String(s).replace(/[&<>]/g,function(c){"
    "return {'&':'&amp;','<':'&lt;','>':'&gt;'}[c]})}"
    "function parsed(){var raw=W&&W.chatData;if(!raw)return {};"
    "if(typeof raw==='object')return raw;"
    "try{return JSON.parse(raw)}catch(e){return {}}}"
    "function draw(){var d=parsed();var rows=d.rows||[];var h='';"
    "for(var i=0;i<rows.length;i++){var r=rows[i];"
    "h+='<p><small>'+esc(r[0])+'</small><br><b>'+esc(r[1])+'</b></p>'}"
    "if(!h)h='<p>Ответы ещё не собраны.</p>';"
    "document.getElementById('box').innerHTML=h}"
    "if(W&&W.onEvent)W.onEvent('chatDataChanged',draw);draw();"
    "function go(code){if(!(W&&W.request))return;"
    "W.request(code).then(function(a){var r=a&&a.result;var t='';"
    "if(r==='ask')t='Напишите имя следующим сообщением.';"
    "else if(r==='hold')t='Анкета открыта в приложении. Кнопка возврата — под сообщением.';"
    "else if(r==='deny')t='Только личный чат.';"
    "else if(r==='sent'||r==='open')t='Дальше — сообщение внизу чата.';"
    "if(t)document.getElementById('note').textContent=t},"
    "function(){document.getElementById('note').textContent='Не удалось спросить бота.'})}"
    "['n','s','a'].forEach(function(id){"
    "document.getElementById(id).addEventListener('click',function(){go(id)})});"
    "</script>"
)
CAPTION = (
    "Проверь ответы. Если карточка не открылась, кнопки под сообщением делают то же самое. "
    "Анкета от этого сама не отправляется."
)
NAME_ASK = "Напиши свои ФИО (Фамилия Имя Отчество):"
ALREADY_SENT = "Заявка уже отправлена. Вторая не создаётся, имя не откатывается."

check_html(SUMMARY_HTML)


def summary_markup() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text="Исправить имя", callback_data="ws:n"))
    builder.row(InlineKeyboardButton(text="Отправить заявку", callback_data="ws:s"))
    builder.row(InlineKeyboardButton(text="Проверить все ответы", callback_data="ws:a"))
    return builder.as_markup()


def summary_action(data: str | None) -> str | None:
    if data in SUMMARY_ACTIONS:
        return data
    if isinstance(data, str) and data.startswith("ws:"):
        code = data[3:]
        if code in SUMMARY_ACTIONS:
            return code
    return None


def pack_rows(pairs: list[tuple[str, object]]) -> str:
    """Подпись и ответ в одну строку карточки. Длинное режется, пустое не показывается."""
    rows: list[list[str]] = []
    for label, value in pairs:
        text = " ".join(str(value).split())
        if not text:
            continue
        rows.append([str(label), text])

    def dump(items: list[list[str]]) -> str:
        return json.dumps({"rows": items}, ensure_ascii=False, separators=(",", ":"))

    guard = 0
    while utf8_len(dump(rows)) > STATE_MAX_BYTES and rows and guard < 80:
        guard += 1
        idx = max(range(len(rows)), key=lambda i: len(rows[i][1]))
        if len(rows[idx][1]) > 8:
            keep = max(4, len(rows[idx][1]) // 2)
            rows[idx][1] = rows[idx][1][:keep].rstrip() + "…"
        else:
            rows.pop()
    payload = dump(rows)
    if utf8_len(payload) > STATE_MAX_BYTES:
        return dump([])
    return payload


class Outbound:
    """Сообщение для финала, когда апдейт — widget_query, а не Message."""

    def __init__(self, bot, chat_id: int, user_id: int, username: str | None = None):
        self.bot = bot
        self.chat = type("Chat", (), {"id": chat_id, "type": "private"})()
        self.from_user = type("User", (), {"id": user_id, "username": username})()

    async def answer(self, text=None, **kwargs):
        return await self.bot.send_message(self.chat.id, text, **kwargs)


def _private_actor(chat_id, actor_id, chat_type) -> bool:
    return chat_type == "private" and chat_id is not None and actor_id == chat_id


async def _pairs(message, data: dict) -> list[tuple[str, object]]:
    from handlers import registration
    from handlers.i18n import reg_i18n
    from handlers.reg.reg_city_gate import summary_data

    lang, tr_map = await reg_i18n.ctx_for(message)
    value_maps = await reg_i18n.summary_value_maps(lang, tr_map, data.get("event_city"))
    enriched = await summary_data(data)
    pairs = []
    for label, value in summary_fields(enriched):
        display = reg_i18n.display_summary_value(label, value, lang, tr_map, value_maps)
        pairs.append((reg_i18n.tr_text(label, lang, tr_map), display))
    return pairs


async def _held_by_app(telegram_id: int) -> bool:
    from database.db import get_reg_draft
    from services.registration.reg_handoff import SURFACE_APP, draft_holder

    draft = await get_reg_draft(telegram_id)
    return draft_holder(draft) == SURFACE_APP


async def _already_submitted(telegram_id: int) -> bool:
    """Черновика уже нет, заявка этого сезона лежит в базе — карточку назад не откатываем."""
    from database.db import get_reg_draft, get_user
    from domain.regform.engine import has_submitted_anketa
    from domain.settings.schema import get_setting_typed

    if await get_reg_draft(telegram_id) is not None:
        return False
    user = await get_user(telegram_id)
    season = await get_setting_typed("event_season") or None
    return has_submitted_anketa(user, season)


async def _refuse_app(message) -> None:
    from handlers.reg.reg_handoff import handoff_plate

    await handoff_plate(message)


async def send_summary_card(message, state: FSMContext, data: dict) -> None:
    """Карточка вниз чата. Выключенный пилот оставляет обычную сводку с «Всё верно»."""
    if getattr(getattr(message, "chat", None), "type", None) != "private" or not await pilot_enabled():
        from handlers.reg.reg_summary import show_text_summary

        await show_text_summary(message, state, data)
        return
    pairs = await _pairs(message, data)
    chat_data = pack_rows(pairs)
    markup = summary_markup()
    bot = message.bot
    try:
        await bot(SendWidget(
            chat_id=message.chat.id,
            html=SUMMARY_HTML,
            caption=CAPTION,
            chat_data=chat_data,
            allow_queries=True,
            reply_markup=markup,
        ))
    except TelegramAPIError:
        logger.warning("sendWidget сводки не принят, остаётся текст и те же кнопки")
        from handlers import registration
        from handlers.i18n import reg_i18n
        from handlers.reg.reg_city_gate import summary_data

        lang, tr_map = await reg_i18n.ctx_for(message)
        value_maps = await reg_i18n.summary_value_maps(lang, tr_map, data.get("event_city"))
        text = registration._build_summary(await summary_data(data), lang, tr_map, value_maps)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")
    await state.set_state(Registration.confirm)


async def start_name_edit(message, state: FSMContext) -> str:
    if not _private_actor(
        getattr(getattr(message, "chat", None), "id", None),
        getattr(getattr(message, "from_user", None), "id", None),
        getattr(getattr(message, "chat", None), "type", None),
    ):
        await message.answer("Это действие доступно только в личном чате.")
        return "deny"
    if await _held_by_app(message.from_user.id):
        await _refuse_app(message)
        return "hold"
    if await _already_submitted(message.from_user.id):
        await message.answer(ALREADY_SENT)
        return "sent"
    await state.set_state(Registration.summary_name)
    await message.answer(NAME_ASK)
    return "ask"


async def apply_name_text(message, state: FSMContext) -> bool:
    """Меняет только ФИО. Ошибка валидации оставляет тот же шаг."""
    from handlers.registration import _sync_draft_out

    if await _held_by_app(message.from_user.id):
        await _refuse_app(message)
        return False
    if await _already_submitted(message.from_user.id):
        await message.answer(ALREADY_SENT)
        await state.set_state(Registration.confirm)
        return False
    value, error = validate_answer("full_name", message.text)
    if error:
        await message.answer(error)
        return False
    await state.update_data(full_name=value)
    data = await state.get_data()
    await _sync_draft_out(
        message.from_user.id, state, data, "confirm", answered_col="full_name",
    )
    data = await state.get_data()
    await state.set_state(Registration.confirm)
    await send_summary_card(message, state, data)
    return True


async def apply_submit(message, state: FSMContext, bot) -> str:
    """Штатный финал. Повтор и старая карточка не создают вторую заявку и не пишут старое имя."""
    from database.db import get_reg_draft, get_user
    from domain.regform.engine import has_submitted_anketa
    from domain.settings.schema import get_setting_typed
    from handlers.registration import finalize_registration

    if not _private_actor(
        getattr(getattr(message, "chat", None), "id", None),
        getattr(getattr(message, "from_user", None), "id", None),
        getattr(getattr(message, "chat", None), "type", None),
    ):
        await message.answer("Это действие доступно только в личном чате.")
        return "deny"
    uid = message.from_user.id
    if await _held_by_app(uid):
        await _refuse_app(message)
        return "hold"
    user = await get_user(uid)
    season = await get_setting_typed("event_season") or None
    draft = await get_reg_draft(uid)
    data = await state.get_data()
    if draft is None and (has_submitted_anketa(user, season) or not data.get("full_name")):
        await message.answer(ALREADY_SENT)
        return "sent"
    await finalize_registration(message, state, bot)
    return "sent"


async def apply_review(message, state: FSMContext) -> str:
    if not _private_actor(
        getattr(getattr(message, "chat", None), "id", None),
        getattr(getattr(message, "from_user", None), "id", None),
        getattr(getattr(message, "chat", None), "type", None),
    ):
        await message.answer("Это действие доступно только в личном чате.")
        return "deny"
    if await _held_by_app(message.from_user.id):
        await _refuse_app(message)
        return "hold"
    from handlers.reg.reg_summary import show_text_summary

    data = await state.get_data()
    await show_text_summary(message, state, data)
    return "open"


async def perform(action: str, message, state: FSMContext, bot) -> str:
    if action == ACTION_NAME:
        return await start_name_edit(message, state)
    if action == ACTION_SEND:
        return await apply_submit(message, state, bot)
    if action == ACTION_ALL:
        return await apply_review(message, state)
    return "bad"


def _as_int(value) -> int | None:
    return value if isinstance(value, int) else None


def _as_str(value) -> str | None:
    return value if isinstance(value, str) else None


async def handle_summary_query(bot, raw: dict) -> None:
    from services.widgets.adapter import fsm_context

    user = raw.get("from") if isinstance(raw.get("from"), dict) else {}
    chat = raw.get("chat") if isinstance(raw.get("chat"), dict) else {}
    actor_id = _as_int(user.get("id"))
    chat_id = _as_int(chat.get("id"))
    action = summary_action(_as_str(raw.get("data")))
    code = "bad"
    if action and _private_actor(chat_id, actor_id, _as_str(chat.get("type"))):
        state = fsm_context(bot, chat_id, actor_id)
        if state is None:
            code = "bad"
        else:
            message = Outbound(bot, chat_id, actor_id, _as_str(user.get("username")))
            code = await perform(action, message, state, bot)
    elif action:
        code = "deny"
    query_id = raw.get("id") if isinstance(raw.get("id"), str) else ""
    if query_id:
        try:
            await bot(AnswerWidgetQuery(widget_query_id=query_id, data=code))
        except TelegramAPIError:
            logger.warning("answerWidgetQuery сводки не принят")
    logger.info("widget summary %s", code)
