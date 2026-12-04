"""Общий антифлуд на пользователя: сообщения и нажатия кнопок.

Больше 25 таких обновлений одного user_id за 10 секунд не доходят до хендлера.
Счётчик в памяти процесса. Нет from_user — обновление не считается. ADMIN_IDS
не ограничиваются. Точечные лимиты чека и регистрации на месте этот слой не
заменяет и не читает.

Сброшенное нажатие получает короткий ответ на callback не чаще раза в 5 секунд.
Сброшенное сообщение — не чаще одного письма за 5 секунд: иначе ответы сами
становятся потоком.
"""
from __future__ import annotations

import inspect
import logging
import time
from collections import deque

from aiogram import BaseMiddleware

from config import config

logger = logging.getLogger(__name__)

_WINDOW_S = 10.0
_LIMIT = 25
_NOTICE_S = 5.0
_NOTICE = "Слишком часто. Подожди пару секунд."

_hits: dict[int, deque] = {}
_notice_at: dict[tuple[int, str], float] = {}


def _now() -> float:
    return time.monotonic()


def reset_state() -> None:
    """Для тестов: забыть окна и отметки ответов."""
    _hits.clear()
    _notice_at.clear()


def _user_id(event, data) -> int | None:
    user = data.get("event_from_user") if isinstance(data, dict) else None
    if user is None:
        for attr in ("callback_query", "message"):
            obj = getattr(event, attr, None)
            user = getattr(obj, "from_user", None)
            if user is not None:
                break
    uid = getattr(user, "id", None)
    if isinstance(uid, bool) or not isinstance(uid, int):
        return None
    return uid


def _kind(event) -> str | None:
    if getattr(event, "callback_query", None) is not None:
        return "callback"
    if getattr(event, "message", None) is not None:
        return "message"
    return None


def _allow(uid: int, now: float) -> bool:
    hits = _hits.setdefault(uid, deque())
    while hits and now - hits[0] >= _WINDOW_S:
        hits.popleft()
    if len(hits) >= _LIMIT:
        return False
    hits.append(now)
    return True


def _claim_notice(uid: int, kind: str, now: float) -> bool:
    key = (uid, kind)
    last = _notice_at.get(key)
    if last is not None and now - last < _NOTICE_S:
        return False
    _notice_at[key] = now
    return True


async def _notify(event, kind: str) -> None:
    target = event.callback_query if kind == "callback" else event.message
    send = getattr(target, "answer", None)
    if send is None:
        return
    try:
        result = send(_NOTICE)
        if inspect.isawaitable(result):
            await result
    except Exception as e:
        logger.debug("user_flood: не удалось ответить на сброшенное обновление: %s", e)


class UserFloodMiddleware(BaseMiddleware):
    """Outer-middleware на `dp.update`, сразу после `StaffReachMiddleware`.

    Считает только сообщения и нажатия. Остальные обновления идут в хендлер
    и окно не тратят.
    """

    async def __call__(self, handler, event, data):
        kind = _kind(event)
        if kind is None:
            return await handler(event, data)
        uid = _user_id(event, data)
        if uid is None or uid in config.ADMIN_IDS:
            return await handler(event, data)
        now = _now()
        if _allow(uid, now):
            return await handler(event, data)
        if _claim_notice(uid, kind, now):
            await _notify(event, kind)
        return None
