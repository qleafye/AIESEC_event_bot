"""Слушатель сообщества ВК. Сеть не держит цикл aiogram."""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
import weakref

from vk_api.bot_longpoll import VkBotEventType, VkBotLongPoll

from keyboards.vk_builders import vk_main_menu_keyboard
from services.infra.background import spawn
from services.vk.vk_api_client import send_vk_message, vk_session

logger = logging.getLogger(__name__)

_user_locks: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()
_incoming_delivery: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "vk_incoming_delivery", default=None,
)

_RETRY_SECONDS = 30


_LINK_PREFIX = "link_"
_LINK_DEAD = "Ссылка недействительна или истекла. Попросите новую командой /link_vk в Telegram."
_LINK_NO_CARD = (
    "Карточка в Telegram не найдена. Пройдите регистрацию там и запросите новую ссылку командой /link_vk."
)
_LINK_TAKEN = "Этот Telegram уже связан с ВК. Вторая анкета не начинается."
_LINK_VK_EXISTS = "В этом ВК уже есть анкета. Вторая не начинается, и карточки сами не склеиваются."
_LINK_FAILED = "Связать аккаунты не получилось. Запросите новую ссылку командой /link_vk в Telegram."
_LINK_DONE = "Аккаунты связаны. Анкета уже есть, вторая не начинается."
_LINK_OPEN = "Аккаунты связаны. Допишите анкету там, где начали. Вторая не начинается."
_WRITE_HERE = "пиши сюда"
_WRITE_HERE_DONE = "Теперь письма будут приходить сюда."
_WRITE_HERE_UNLINKED = (
    "Аккаунты ещё не связаны. Откройте ссылку из Telegram командой /link_vk."
)


_LINK_URL_REF = re.compile(r"[?&]ref=(link_[A-Za-z0-9_-]+)")


def _link_secret(ref: str | None) -> str | None:
    text = (ref or "").strip()
    if not text.startswith(_LINK_PREFIX):
        return None
    secret = text[len(_LINK_PREFIX):].strip()
    return secret or None


def _link_secret_from_text(text: str) -> str | None:
    """Слово из /link_vk или вставленная ссылка. Фраза с этим словом внутри не считается."""
    body = (text or "").strip()
    if not body or any(ch.isspace() for ch in body):
        return None
    direct = _link_secret(body)
    if direct:
        return direct
    if body.startswith("http://") or body.startswith("https://"):
        found = _LINK_URL_REF.search(body)
        if found:
            return _link_secret(found.group(1))
    return None


async def _handle_link_secret(vk_id: int, secret: str) -> None:
    """Секрет пишет номер ВК на карточку Telegram. Чужую карточку ВК не трогает."""
    from database.db import consume_link_secret, get_user, get_vk_user, link_vk_account

    telegram_id = await consume_link_secret(secret)
    if not telegram_id:
        from services.product_chat import track

        await track(
            surface="vk_link", channel="vk", raw_id=vk_id,
            goal="link", entry_type="button", outcome="denied",
            button="vk_link", screen="vk_link", step="fail",
        )
        await send_vk_message(vk_id, _LINK_DEAD)
        return
    tg_user = await get_user(telegram_id)
    if tg_user is None:
        await send_vk_message(vk_id, _LINK_NO_CARD)
        return
    if tg_user.get("vk_id"):
        await send_vk_message(vk_id, _LINK_TAKEN)
        return
    vk_user = await get_vk_user(vk_id)
    if vk_user is not None:
        await send_vk_message(vk_id, _LINK_VK_EXISTS)
        return
    before = dict(tg_user)
    try:
        await link_vk_account(telegram_id, vk_id)
    except ValueError:
        await send_vk_message(vk_id, _LINK_FAILED)
        return
    linked = await get_user(telegram_id)
    if linked is None or linked.get("vk_id") != int(vk_id):
        await send_vk_message(vk_id, _LINK_FAILED)
        return
    # Склейка — только номер ВК. Остальные поля, включая будущую ленту, не двигаются.
    rest = dict(linked)
    rest["vk_id"] = before.get("vk_id")
    if rest != before:
        logger.error("VK link changed extra fields for telegram %s", telegram_id)
    await _confirm_platform_link(vk_id, telegram_id)
    if before.get("status") in ("approved", "pending"):
        await send_vk_message(vk_id, _LINK_DONE)
        return
    await send_vk_message(vk_id, _LINK_OPEN)


async def _switch_feed_to_vk(vk_id: int) -> None:
    """«Пиши сюда» переносит ленту на карточку Telegram, с которой связан этот ВК.
    Без склейки колонка не меняется и вторая анкета не начинается."""
    from database.db import get_vk_user, set_active_messenger

    user = await get_vk_user(vk_id)
    telegram_id = user.get("telegram_id") if user else None
    if not telegram_id:
        await send_vk_message(vk_id, _WRITE_HERE_UNLINKED)
        return
    before = dict(user)
    if not await set_active_messenger(int(telegram_id), "vk"):
        await send_vk_message(vk_id, _WRITE_HERE_UNLINKED)
        return
    after = await get_vk_user(vk_id)
    if after is None:
        await send_vk_message(vk_id, _WRITE_HERE_UNLINKED)
        return
    rest = dict(after)
    rest["active_messenger"] = before.get("active_messenger")
    if rest != before:
        logger.error("VK feed switch changed extra fields for telegram %s", telegram_id)
    await send_vk_message(vk_id, _WRITE_HERE_DONE)


async def _confirm_platform_link(vk_id: int, telegram_id: int) -> None:
    """Подтверждение склейки не держит цикл: выключенная запись пропускается, замок SQLite ограничен."""
    from services.product_chat import _recording_on, confirm_vk_link

    if not _recording_on():
        return
    try:
        await asyncio.wait_for(
            asyncio.to_thread(confirm_vk_link, vk_id, telegram_id),
            timeout=0.2,
        )
    except Exception:
        logger.warning("VK analytics link confirm skipped")


async def handle_vk_message(
    vk_id: int, text: str, payload: dict | None = None, ref: str | None = None,
    *, delivery_key: str | None = None,
) -> None:
    """Личное входящее. Ссылка склейки важнее анкеты, текст ссылки в лог не пишется.

    Само сообщение не считается показом анкеты. Журнал пишет уже шаг анкеты.
    """
    logger.info("VK message from %s", vk_id)
    body = (text or "").strip()
    secret = _link_secret(ref) or _link_secret_from_text(body)
    if secret:
        await _handle_link_secret(vk_id, secret)
        return
    from handlers.vk.vk_registration import process_vk_registration_step, start_vk_registration

    if body.casefold() == _WRITE_HERE:
        await _switch_feed_to_vk(vk_id)
        return
    bound = {"delivery_key": delivery_key} if delivery_key else {}
    if (payload or {}).get("command") == "start" or body == "/start" or body.startswith("/start "):
        await start_vk_registration(vk_id, **bound)
        return
    await process_vk_registration_step(vk_id, body, payload, **bound)


def _delivery_key(message: dict) -> str | None:
    message_id = message.get("id")
    if isinstance(message_id, int) and message_id > 0:
        return str(message_id)
    return None


def _incoming_user(event) -> tuple[int, str, dict | None, str | None] | None:
    if getattr(event, "type", None) != VkBotEventType.MESSAGE_NEW:
        return None
    if not getattr(event, "from_user", False):
        return None
    message = getattr(event, "message", None) or {}
    if message.get("out"):
        return None
    user_id = message.get("from_id")
    if not isinstance(user_id, int) or user_id <= 0:
        return None
    text = message.get("text") or ""
    if not isinstance(text, str):
        text = str(text)
    ref = message.get("ref")
    if not isinstance(ref, str) or not ref.strip():
        ref = None
    else:
        ref = ref.strip()
    payload = message.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = None
    return user_id, text, payload if isinstance(payload, dict) else None, ref


def _community_number(raw) -> int | None:
    text = str(raw or "").strip()
    if text.startswith("-"):
        text = text[1:]
    if not text.isdigit() or int(text) == 0:
        return None
    return int(text)


async def _listener_config() -> tuple[str, int] | None:
    from domain.settings.schema import get_setting_typed

    enabled = await get_setting_typed("vk_enabled")
    token = str(await get_setting_typed("vk_community_token") or "").strip()
    group_id = _community_number(await get_setting_typed("vk_community_id"))
    if enabled != "on" or not token or group_id is None:
        return None
    return token, group_id


def _open_longpoll(token: str, group_id: int) -> VkBotLongPoll:
    return VkBotLongPoll(vk_session(token), group_id)


async def _safe_handle(
    vk_id: int, text: str, payload: dict | None, ref: str | None,
    delivery_key: str | None = None,
) -> None:
    try:
        lock = _user_locks.setdefault(vk_id, asyncio.Lock())
        key = delivery_key if delivery_key else _incoming_delivery.get()
        bound = {"delivery_key": key} if key else {}
        async with lock:
            await handle_vk_message(vk_id, text, payload, ref=ref, **bound)
    except Exception as exc:
        logger.error("VK message handling failed for %s: %s", vk_id, type(exc).__name__)


async def run_vk_listener(max_checks: int | None = None) -> int:
    """Слушать сообщество. max_checks ограничивает тест; в боте его нет.

    listen() не отпускает поток. Один check() уходит в поток, событие
    обрабатывается уже в цикле aiogram. Выключенный слушатель засыпает и
    перечитывает настройки, чтобы включение обошлось без перезапуска.
    """
    scheduled = 0
    checks = 0
    longpoll = None
    opened_for: tuple[str, int] | None = None
    waiting_logged = False
    while max_checks is None or checks < max_checks:
        ready = await _listener_config()
        if ready is None:
            longpoll = None
            opened_for = None
            if not waiting_logged:
                logger.info(
                    "VK listener disabled (switch off, no key, or no community number)",
                )
                waiting_logged = True
            if max_checks is not None:
                return scheduled
            await asyncio.sleep(_RETRY_SECONDS)
            continue
        waiting_logged = False
        if longpoll is None or opened_for != ready:
            try:
                longpoll = await asyncio.to_thread(_open_longpoll, ready[0], ready[1])
                opened_for = ready
            except Exception as exc:
                logger.error(
                    "VK listener: не удалось включить прослушивание (%s)",
                    type(exc).__name__,
                )
                longpoll = None
                opened_for = None
                if max_checks is not None:
                    return scheduled
                await asyncio.sleep(_RETRY_SECONDS)
                continue
        try:
            events = await asyncio.to_thread(longpoll.check)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("VK listener: сбой чтения (%s)", type(exc).__name__)
            longpoll = None
            opened_for = None
            if max_checks is not None:
                return scheduled
            await asyncio.sleep(_RETRY_SECONDS)
            continue
        checks += 1
        for event in events or ():
            incoming = _incoming_user(event)
            if incoming is None:
                continue
            message = getattr(event, "message", None) or {}
            delivery = _delivery_key(message) if isinstance(message, dict) else None
            if delivery:
                token = _incoming_delivery.set(delivery)
                try:
                    spawn(_safe_handle(*incoming))
                finally:
                    _incoming_delivery.reset(token)
            else:
                spawn(_safe_handle(*incoming))
            scheduled += 1
    return scheduled


def start_vk_listener() -> None:
    """Фоновая задача до поллинга Telegram."""
    spawn(run_vk_listener())
