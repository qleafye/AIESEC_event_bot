"""Уведомление делегата о ручном начислении/списании монет — ОДНА формулировка на все пути.

Переезд из `handlers/admin.py::_notify_manual_coins` (16.09). Причина переезда — находка
ревизии: ручные монеты, начисленные из Mini App (`miniapp/routers/coins_admin.py`), делегату
не приходили ВООБЩЕ. Веб пишет событие `coins_manual` в `miniapp_outbox`, а разборщик
(`services/infra/miniapp_outbox.py`) до этого дня только просил пересборку вкладок геймы — про
уведомление там не было ни строки, тогда как путь из чата (мастер «🪙 Монеты» и `/coins`)
уведомлял через `services.comms.quiet_hours`. Класть копию текста в разборщик значило бы завести
второй источник формулировки; поэтому функция живёт здесь, а оба пути её зовут.

`handlers/admin.py` реэкспортирует её под прежним именем `_notify_manual_coins` — все
существующие вызовы (`coinsman_confirm` в admin_gamification.py, `/coins`) и тесты
(`tests/test_coins_manual_260818.py`, `tests/test_quiet_hours_260904.py`) продолжают работать
без правок.

Модуль aiogram-free по импортам (бот приходит параметром, как в `services/comms/polls.py`), но
СТОРОНА БОТА по вызову: `services.scheduler._now_moscow_naive` импортируется лениво, внутри
функции, и веб-процесс её не зовёт — он ставит событие в outbox, а разбирает его бот.
"""
from __future__ import annotations

import html as html_module
import logging

from services.infra.ru_plural import agree_placeholder
from domain.settings.schema import SETTINGS_SCHEMA

logger = logging.getLogger(__name__)


def _game_quiet_args(parse_mode, reply_markup) -> dict:
    # parse_mode="HTML" не передаём: так звали очередь раньше, и подмены в тестах
    # принимают ровно эти аргументы. None и прочие значения — явно.
    extra = {}
    if reply_markup is not None:
        extra["reply_markup"] = reply_markup
    if parse_mode != "HTML":
        extra["parse_mode"] = parse_mode
    return extra


async def _now_for_game(now):
    if now is not None:
        return now
    from services.scheduler import _now_moscow_naive
    return _now_moscow_naive()


async def send_game_text(user_id: int, text: str, sender, *, parse_mode: str | None = "HTML",
                         now=None, reply_markup=None) -> bool:
    """Письмо об игре или баллах. True — ушло сейчас или делегат его выключил.
    False — лежит до конца тихих часов. Выключение не ошибка: баллы уже записаны.
    Сбой отправки пробрасывается вызывающему."""
    from database.db import notice_blocked_ids
    from services.comms import quiet_hours

    now = await _now_for_game(now)
    if int(user_id) in await notice_blocked_ids("game", now):
        logger.info("игра: делегат %s выключил письма, не шлём", user_id)
        return True
    return await quiet_hours.send_or_queue_text(
        now, user_id, text, sender=sender, **_game_quiet_args(parse_mode, reply_markup),
    )


async def send_game_decision(user_id: int, text: str, sender, *, parse_mode: str | None = "HTML",
                             now=None, reply_markup=None) -> bool:
    """Одобрение или отказ сдачи. Обычная заглушка рассылок письмо не глотает.

    Жёсткие ограничения те же, что у игры: постоянный выключатель игры, срок
    «до завтра» и тихие часы (очередь, а не ночная отправка)."""
    from database.db import game_hard_blocked_ids
    from services.comms import quiet_hours

    now = await _now_for_game(now)
    if int(user_id) in await game_hard_blocked_ids(now):
        logger.info("игра: делегат %s не получает решение по сдаче", user_id)
        return True
    return await quiet_hours.send_or_queue_text(
        now, user_id, text, sender=sender, **_game_quiet_args(parse_mode, reply_markup),
    )


# Phase 14 (GAME-09): shared by the button wizard (coinsman_confirm), /coins and the Mini App
# outbox -- one place builds the delegate-facing notification text, so the paths can never
# drift on wording. `.replace` per placeholder (not `.format`): a manager-edited template may
# carry a stray `{`/`}` and `.format` would raise on that, breaking the notification entirely.
# `{delta}` always carries an explicit sign (f"{delta:+d}") since the same template covers both
# credit and debit (CONTEXT.md B). `{reason}` (free text from a human) is HTML-escaped -- the
# bot sends with parse_mode="HTML".
async def notify_manual_coins(bot, user_id: int, delta: int, reason: str, balance: int) -> bool:
    """Returns True on successful delivery OR on being queued for the end of quiet hours
    (Quick 260904-dq1: for the caller this counts as success — the delegate WILL get the
    notification, just not right now), False on any failure (delegate blocked the bot,
    etc.) -- logged, never raised. The ledger write already happened before this is called
    (T-14-20): a failed notification must never be the reason an operation looks undone.
    Выключенная игра тоже True: письмо не ошибка доставки, журнал уже записан."""
    # Текст города получателя, {chat} — ссылка на его чат (services/game/city_texts.py).
    from services.game import city_texts
    template, city = await city_texts.city_template("coins_manual_notify_text", user_id)
    if not template:
        template = SETTINGS_SCHEMA["coins_manual_notify_text"]["default"]
    template = await city_texts.fill_chat(template, city)
    # «{delta} баллов» согласуется с числом: «+1 балл», «−3 балла».
    text = (
        agree_placeholder(str(template), "delta", delta)
        .replace("{delta}", f"{delta:+d}")
        .replace("{reason}", html_module.escape(str(reason)))
        .replace("{balance}", str(balance))
    )
    try:
        from services.scheduler import _now_moscow_naive
        sent_now = await send_game_text(
            user_id, text,
            lambda: bot.send_message(user_id, text, parse_mode="HTML"),
            now=_now_moscow_naive(),
        )
        if not sent_now:
            logger.info(f"Manual coins notification for user {user_id} deferred to end of quiet hours")
        return True
    except Exception as e:
        logger.warning(f"Failed to notify user {user_id} of manual coins change: {e}", exc_info=True)
        return False
