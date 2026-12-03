"""Пробная карточка: один код действия, состояние на сервере, черновик анкеты не трогаем."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from domain.settings.schema import get_setting_typed
from services.widgets.api import (
    PROBE_ACTION,
    PROBE_HTML,
    CAPTION,
    AnswerWidgetQuery,
    EditMessageWidgetData,
    SendWidget,
    check_action,
)
from services.widgets.cards import create_card, public_state, read_state, write_state

logger = logging.getLogger(__name__)

PILOT_KEY = "widget_pilot"

OFF_TEXT = (
    "Виджеты в личном чате выключены. Анкета и программа работают как раньше. "
    "Включить: настройки, раздел «Система», пункт «Виджеты в личном чате»."
)
GROUP_TEXT = "Карточка открывается в личном чате с ботом. Напишите /widget туда."

_ANSWER = {
    "off": "Виджеты выключены. Анкета не изменилась.",
    "deny": "Это действие доступно только в личном чате.",
    "miss": "Эта карточка уже не действует. Отправьте /widget ещё раз.",
    "bad": "Не понял действие. Нажмите кнопку на карточке.",
}


@dataclass(frozen=True)
class ProbeOutcome:
    code: str
    n: int | None = None
    chat_id: int | None = None
    message_id: int | None = None

    @property
    def chat_data(self) -> str | None:
        if self.code != "ok" or self.n is None:
            return None
        return public_state(self.n)

    @property
    def answer_data(self) -> str:
        if self.code == "ok" and self.n is not None:
            return str(self.n)
        return self.code

    @property
    def alert(self) -> str:
        if self.code == "ok" and self.n is not None:
            return f"Нажатий: {self.n}"
        return _ANSWER.get(self.code, _ANSWER["bad"])


async def pilot_enabled() -> bool:
    return await get_setting_typed(PILOT_KEY) == "on"


async def draft_answers(telegram_id: int):
    """Ответы черновика. Карточка виджета их не меняет — тест сверяет это до и после."""
    from database.db import get_reg_draft

    draft = await get_reg_draft(telegram_id)
    if not draft:
        return None
    return draft.get("answers")


def fallback_markup() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text="Проверить без виджета", callback_data="wp:t"))
    return builder.as_markup()


async def apply_probe(
    *,
    chat_id: int | None,
    message_id: int | None,
    actor_id: int | None,
    chat_type: str | None,
    action: str,
    event_token: str,
) -> ProbeOutcome:
    """Один шаг карточки. Повтор того же event_token не увеличивает счётчик.

    `actor_id` и `chat_type` приходят из апдейта Telegram, не из текста кнопки.
    """
    if (
        chat_type != "private"
        or chat_id is None
        or actor_id is None
        or actor_id != chat_id
        or message_id is None
    ):
        return ProbeOutcome("deny")
    try:
        check_action(action)
    except ValueError:
        return ProbeOutcome("bad", chat_id=chat_id, message_id=message_id)
    if action != PROBE_ACTION:
        return ProbeOutcome("bad", chat_id=chat_id, message_id=message_id)
    if not await pilot_enabled():
        return ProbeOutcome("off", chat_id=chat_id, message_id=message_id)
    state = await read_state(chat_id, message_id)
    if state is None:
        return ProbeOutcome("miss", chat_id=chat_id, message_id=message_id)
    current = int(state.get("n") or 0)
    if event_token and state.get("q") == event_token:
        return ProbeOutcome("ok", n=current, chat_id=chat_id, message_id=message_id)
    n = current + 1
    state["n"] = n
    if event_token:
        state["q"] = event_token
    await write_state(chat_id, message_id, state)
    return ProbeOutcome("ok", n=n, chat_id=chat_id, message_id=message_id)


def _as_int(value) -> int | None:
    return value if isinstance(value, int) else None


def _as_str(value) -> str | None:
    return value if isinstance(value, str) else None


async def decide_widget_query(raw: dict) -> ProbeOutcome:
    query_type = raw.get("type") if isinstance(raw.get("type"), dict) else {}
    if query_type.get("type") != "data":
        return ProbeOutcome("bad")
    user = raw.get("from") if isinstance(raw.get("from"), dict) else {}
    chat = raw.get("chat") if isinstance(raw.get("chat"), dict) else {}
    query_id = _as_str(raw.get("id")) or ""
    return await apply_probe(
        chat_id=_as_int(chat.get("id")),
        message_id=_as_int(raw.get("message_id")),
        actor_id=_as_int(user.get("id")),
        chat_type=_as_str(chat.get("type")),
        action=_as_str(raw.get("data")) or "",
        event_token=f"w:{query_id}" if query_id else "",
    )


async def handle_widget_query(bot, raw: dict) -> ProbeOutcome:
    outcome = await decide_widget_query(raw)
    query_id = raw.get("id") if isinstance(raw.get("id"), str) else ""
    if query_id:
        try:
            await bot(AnswerWidgetQuery(widget_query_id=query_id, data=outcome.answer_data))
        except TelegramAPIError:
            logger.warning("answerWidgetQuery не принят")
    if outcome.chat_data is not None and outcome.chat_id is not None and outcome.message_id is not None:
        try:
            await bot(EditMessageWidgetData(
                chat_id=outcome.chat_id,
                message_id=outcome.message_id,
                chat_data=outcome.chat_data,
            ))
        except TelegramAPIError:
            logger.warning("editMessageWidgetData не принят")
    logger.info("widget probe %s", outcome.code)
    return outcome


async def send_probe(bot, chat_id: int):
    """Виджет в личный чат. Если Bot API карточку не принял — то же действие обычным сообщением."""
    markup = fallback_markup()
    try:
        sent = await bot(SendWidget(
            chat_id=chat_id,
            html=PROBE_HTML,
            caption=CAPTION,
            chat_data=public_state(0),
            allow_queries=True,
            reply_markup=markup,
        ))
    except TelegramAPIError:
        logger.warning("sendWidget не принят, остаётся обычная кнопка")
        sent = await bot.send_message(chat_id, CAPTION, reply_markup=markup)
    await create_card(chat_id, sent.message_id)
    return sent
