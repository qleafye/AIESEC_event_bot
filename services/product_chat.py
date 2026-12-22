"""Запись действий Telegram и VK поверх журнала продукта.

Сырой идентификатор нужен только чтобы посчитать псевдоним. В событие попадают
отдельные непрозрачные session_id и flow_id. Роль берётся с поверхности
обработчика, город и сезон — с сервера. Сбой этой записи не мешает операции.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from collections import OrderedDict
from datetime import datetime, timezone

from services import product_analytics as pa

logger = logging.getLogger(__name__)

_SURFACES = {
    "participant_registration": "participant",
    "participant_payment": "participant",
    "participant_program": "participant",
    "participant_task": "participant",
    "participant_shop": "participant",
    "participant_reward": "participant",
    "participant_miniapp": "participant",
    "organizer_menu": "organizer",
    "organizer_lookup": "organizer",
    "organizer_application": "organizer",
    "organizer_payment": "organizer",
    "organizer_broadcast": "organizer",
    "organizer_settings": "organizer",
    "organizer_settings_search": "organizer",
    "organizer_task": "organizer",
    "organizer_export": "organizer",
    "vk_registration": "participant",
    "vk_link": "participant",
}
_CACHE_MAX = 1024
_SESSION_IDLE_S = 30 * 60
_SCOPE_TIMEOUT_S = 0.2
_SEEN: OrderedDict[str, None] = OrderedDict()
_FLOWS: OrderedDict[tuple[str, str, str], str] = OrderedDict()
_SESSIONS: OrderedDict[str, tuple[str, float]] = OrderedDict()


def reset_for_tests() -> None:
    _SEEN.clear()
    _FLOWS.clear()
    _SESSIONS.clear()


def role_for_surface(surface: str) -> str:
    """Роль экрана, а не набор прав человека."""
    if surface not in _SURFACES:
        raise pa.ContractError("surface")
    return _SURFACES[surface]


def _quiet_attr(obj, name: str):
    """Чтение поля синтетического update. actor_id и прочие свойства не роняют запись."""
    try:
        return getattr(obj, name, None)
    except Exception:
        return None


def telegram_transport(update) -> str | None:
    """Доставка Telegram: id колбэка, иначе message_id в чате актора.

    Объект без этих атрибутов даёт None и не роняет вызывающий код.
    """
    token = _quiet_attr(update, "id")
    if token not in (None, ""):
        return str(token)
    # Свойство actor_id на синтетическом update не должно ронять доставку.
    _quiet_attr(update, "actor_id")
    message_id = _quiet_attr(update, "message_id")
    if message_id is None:
        return None
    chat = _quiet_attr(update, "chat")
    return f"{_quiet_attr(chat, 'id')}:{message_id}"


def open_flow(
    channel: str,
    raw_id: str,
    goal: str | None,
    *,
    path: str,
    generation: int = 0,
    link_confirmed: bool = False,
    linked_telegram_id: str | None = None,
) -> str:
    """Стабильный flow_id попытки. План 04 вешает на него серверный исход.

    Один человек и одна цель дают разные потоки, если различается путь
    (меню, поиск, прямой переход) или поколение попытки.
    """
    key = _hmac_key()
    if not key:
        return ""
    material = "\n".join((
        channel,
        str(raw_id),
        goal or "",
        path,
        str(generation),
        "linked" if link_confirmed else "separate",
        str(linked_telegram_id or ""),
    ))
    flow = _opaque("f", material, key)
    alias = pa.actor_alias(
        channel,
        str(raw_id),
        key=key,
        linked_telegram_id=linked_telegram_id,
        link_confirmed=link_confirmed,
    )
    _remember(_FLOWS, (alias, goal or "", path), flow)
    return flow


def flow_for_alias(actor_alias: str, goal: str, path: str) -> str | None:
    """Связка, которую план 04 читает после открытого чат-шага."""
    return _FLOWS.get((actor_alias, goal, path))


def confirm_vk_link(vk_id: str | int, telegram_id: str | int, at: datetime | None = None) -> None:
    """Подтверждённая сервером склейка. До неё псевдонимы не смешиваются."""
    try:
        pa.bind_confirmed_link(
            vk_id=str(vk_id),
            telegram_id=str(telegram_id),
            at=at or datetime.now(timezone.utc),
        )
    except Exception:
        logger.warning("product chat link was not stored", exc_info=True)


async def track(
    *,
    surface: str,
    channel: str,
    raw_id: str | int,
    goal: str | None,
    entry_type: str,
    outcome: str,
    button: str | None = None,
    screen: str | None = None,
    step: str | None = None,
    path: str | None = None,
    generation: int = 0,
    delivery_key: str | None = None,
    link_confirmed: bool = False,
    linked_telegram_id: str | int | None = None,
    city: str | None = None,
    season: str | None = None,
    operation: str | None = None,
    flow_id: str | None = None,
) -> str | None:
    """Каноническая запись. Возвращает flow_id или None и не бросает исключение.

    operation связывает намерение и результат одной попытки. flow_id, если его
    передал сервер, не пересчитывается. Клиент эти поля не задаёт.
    """
    try:
        if not _recording_on():
            return None
        role = role_for_surface(surface)
        linked = None if linked_telegram_id is None else str(linked_telegram_id)
        route = path or button or entry_type
        key = _hmac_key()
        alias = pa.actor_alias(
            channel,
            str(raw_id),
            key=key,
            linked_telegram_id=linked,
            link_confirmed=link_confirmed,
        )
        if delivery_key:
            seen = _opaque(
                "d",
                "\n".join((alias, delivery_key, step or "", button or "", entry_type)),
                key,
            )
            if seen in _SEEN:
                if outcome == "succeeded":
                    outcome = "already_processed"
                elif outcome not in {"already_processed", "failed", "denied", "cancelled"}:
                    return flow_for_alias(alias, goal or "", route)
            else:
                _remember(_SEEN, seen, None)
            if outcome in {"started", "stepped", "succeeded"}:
                route = f"{route}:{_opaque('p', delivery_key, key)[:12]}"
        if flow_id:
            flow = str(flow_id)
            _remember(_FLOWS, (alias, goal or "", route), flow)
        elif operation is not None:
            from services.product_flows import resolve_flow

            flow = resolve_flow(
                actor=str(raw_id),
                channel=channel,
                goal=goal,
                operation=operation,
                restart=False,
            ) or ""
            if flow:
                _remember(_FLOWS, (alias, goal or "", route), flow)
        else:
            flow = open_flow(
                channel, str(raw_id), goal, path=route, generation=generation,
                link_confirmed=link_confirmed, linked_telegram_id=linked,
            )
        if not flow:
            return None
        event_id = _event_id(
            key, alias, delivery_key, step, outcome, button, entry_type, channel,
        )
        resolved_city, resolved_season = await _scope(
            channel, raw_id, city=city, season=season,
        )
        fields = {
            "role": role,
            "channel": channel,
            "entry_type": entry_type,
            "outcome": outcome,
            "goal": goal,
            "event_id": event_id,
            "session_id": _session_id(key, alias),
            "flow_id": flow,
            "occurred_at": _now(),
            "received_at": _now(),
            "method_version": pa.METHOD_VERSION,
            "ui_version": _env("PRODUCT_UI_VERSION", "unknown"),
            "event_code": _env("PRODUCT_ANALYTICS_EVENT", "default"),
        }
        if step:
            fields["step"] = step
        if screen:
            fields["screen"] = screen
        if button:
            fields["button"] = button
        if resolved_city:
            fields["city"] = resolved_city
        if resolved_season:
            fields["season"] = resolved_season
        pa.record_for_actor(
            fields,
            channel=channel,
            raw_id=str(raw_id),
            linked_telegram_id=linked,
            link_confirmed=link_confirmed,
        )
        return flow
    except Exception:
        logger.warning("product chat event dropped", exc_info=True)
        return None


def _recording_on() -> bool:
    state = getattr(pa, "_state", None)
    return bool(state is not None and state.enabled and state.key)


def _hmac_key() -> bytes | None:
    state = getattr(pa, "_state", None)
    key = getattr(state, "key", None) if state is not None else None
    if not key:
        return None
    return key


async def _scope(
    channel: str,
    raw_id: str | int,
    *,
    city: str | None,
    season: str | None,
) -> tuple[str | None, str | None]:
    if city and season:
        return _city(city), _season(season)
    fetched_city = None
    fetched_season = None
    try:
        fetched_city, fetched_season = await asyncio.wait_for(
            _scope_from_server(channel, raw_id),
            _SCOPE_TIMEOUT_S,
        )
    except Exception:
        logger.warning("product chat scope skipped", exc_info=True)
    return _city(city or fetched_city), _season(season or fetched_season)


async def _scope_from_server(channel: str, raw_id: str | int) -> tuple[str | None, str | None]:
    """Telegram, Mini App и VK: одна база журнала, users и reg_drafts, bot_settings."""
    return pa.read_server_scope(channel, raw_id)


def _city(value) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        if pa._known_city(value):
            return value
    except Exception:
        return None
    return None


def _season(value) -> str | None:
    return pa.season_code(value)


def _env(name: str, default: str) -> str:
    raw = os.environ.get(name, "").strip()
    return raw or default


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _opaque(prefix: str, material: str, key: bytes) -> str:
    digest = hmac.new(key, material.encode("utf-8"), hashlib.sha256).hexdigest()
    return prefix + digest[:40]


def _event_id(
    key: bytes,
    actor_alias: str,
    delivery: str | None,
    step: str | None,
    outcome: str,
    button: str | None,
    entry_type: str,
    channel: str,
) -> str:
    """Известная доставка даёт стабильный event_id в рамках канала.

    Пустая доставка не схлопывается: каждый такой тап получает свою энтропию.
    """
    intent = "\n".join((entry_type, button or ""))
    delivery_part = delivery if delivery else secrets.token_hex(16)
    material = "\n".join((actor_alias, delivery_part, step or "", intent, outcome))
    # Канал в хвосте id: HMAC известной доставки не меняется, каналы не смешиваются.
    # event_id: ^[A-Za-z][A-Za-z0-9_-]{7,63}$
    suffix = re.sub(r"[^A-Za-z0-9_-]", "", channel)[:22] or "x"
    return _opaque("e", material, key) + suffix


def _session_id(key: bytes, actor_alias: str) -> str:
    now = time.monotonic()
    current = _SESSIONS.get(actor_alias)
    if current is not None and now - current[1] < _SESSION_IDLE_S:
        session_id = current[0]
    else:
        session_id = _opaque("s", f"{actor_alias}\n{secrets.token_hex(16)}", key)
    _remember(_SESSIONS, actor_alias, (session_id, now))
    return session_id


def _remember(store: OrderedDict, key, value) -> None:
    store[key] = value
    store.move_to_end(key)
    while len(store) > _CACHE_MAX:
        store.popitem(last=False)
