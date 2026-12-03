"""Методы Bot API виджетов и лимиты исходника.

aiogram 3.24 этих методов не содержит (они появились в Bot API 10.4). Вызов идёт
через тот же `bot(method)`, что и остальные методы: сессия бота сериализует поля сама.
"""
from __future__ import annotations

import zlib

from aiogram.methods.base import TelegramMethod
from aiogram.types import InlineKeyboardMarkup, Message

HTML_MAX_BYTES = 32768
HTML_ZLIB_MAX_BYTES = 4096
ACTION_MAX_BYTES = 64
STATE_MAX_BYTES = 1024

# Код кнопки виджета. 1 байт: запрос виджета — 1–64 байта, лишнего в нём нет.
PROBE_ACTION = "t"
# Обычная кнопка под сообщением для клиента без виджетов. Тот же серверный шаг.
FALLBACK_DATA = "wp:t"

PROBE_HTML = (
    "<p id=s>Нажмите кнопку. Бот обновит эту карточку.</p>"
    "<button id=b type=button>Проверить</button>"
    "<script>"
    "var W=window.TelegramWidget;"
    "function show(t){document.getElementById('s').textContent=t}"
    "function draw(){var n=0;try{var d=JSON.parse(W.chatData||'null');if(d&&d.n)n=d.n}catch(e){}"
    "show(n?('Нажатий: '+n):'Нажмите кнопку. Бот обновит эту карточку.')}"
    "if(W&&W.onEvent)W.onEvent('chatDataChanged',draw);draw();"
    "document.getElementById('b').addEventListener('click',function(){"
    "if(!(W&&W.request))return;"
    "W.request('t').then(function(a){var r=a&&a.result;"
    "if(r==='off')show('Виджеты выключены. Анкета не изменилась.');"
    "else if(r==='deny')show('Только личный чат.');"
    "else if(r==='miss')show('Отправьте /widget ещё раз.');"
    "else if(r==='bad')show('Нажмите кнопку на карточке.');"
    "else if(r&&/^[0-9]+$/.test(r))show('Нажатий: '+r)"
    "},function(){show('Не удалось спросить бота.')})});"
    "</script>"
)

CAPTION = (
    "Проверка виджета. Если карточка не открылась, нажмите кнопку под сообщением. "
    "Анкета от этого не меняется."
)


def utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def html_sizes(html: str) -> tuple[int, int]:
    raw = html.encode("utf-8")
    if b"\x00" in raw:
        raise ValueError("В исходнике виджета есть NUL — Telegram его отклонит.")
    return len(raw), len(zlib.compress(raw, 9))


def check_html(html: str) -> None:
    raw, packed = html_sizes(html)
    if not raw or raw > HTML_MAX_BYTES or packed > HTML_ZLIB_MAX_BYTES:
        raise ValueError(f"Виджет не проходит лимит: {raw} байт, zlib {packed}.")


def check_action(code: str) -> None:
    size = utf8_len(code)
    if not 1 <= size <= ACTION_MAX_BYTES:
        raise ValueError(f"Код действия {size} байт, нужен диапазон 1–{ACTION_MAX_BYTES}.")


check_html(PROBE_HTML)
check_action(PROBE_ACTION)


class SendWidget(TelegramMethod[Message]):
    """https://core.telegram.org/bots/api#sendwidget"""

    __returning__ = Message
    __api_method__ = "sendWidget"

    chat_id: int | str
    html: str
    message_thread_id: int | None = None
    width: int | None = None
    height: int | None = None
    public_data: str | None = None
    chat_data: str | None = None
    caption: str | None = None
    allow_queries: bool | None = None
    is_shared: bool | None = None
    disable_notification: bool | None = None
    protect_content: bool | None = None
    reply_markup: InlineKeyboardMarkup | None = None


class AnswerWidgetQuery(TelegramMethod[bool]):
    """https://core.telegram.org/bots/api#answerwidgetquery"""

    __returning__ = bool
    __api_method__ = "answerWidgetQuery"

    widget_query_id: str
    data: str | None = None


class EditMessageWidgetData(TelegramMethod[bool]):
    """https://core.telegram.org/bots/api#editmessagewidgetdata"""

    __returning__ = bool
    __api_method__ = "editMessageWidgetData"

    chat_id: int | str | None = None
    message_id: int | None = None
    inline_message_id: str | None = None
    public_data: str | None = None
    chat_data: str | None = None
