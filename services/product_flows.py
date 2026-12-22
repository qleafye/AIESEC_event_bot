"""Сквозная попытка: один flow_id на актёра, цель и операцию.

Идентификатор человека остаётся в памяти процесса. В базу попадает только HMAC
поколения и самой попытки. Регистрация Telegram и Mini App делится владельцем.
VK не смешивается. Выключенный журнал не открывает базу.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from services import product_analytics as pa

logger = logging.getLogger(__name__)

# Один короткий повтор на обычный SQLITE_BUSY. Долгий замок после него отпускаем сразу.
_BUSY_RETRY_MS = 10
_WORKER_RETRY_MS = 50
_LOCAL: dict[str, int] = {}


def reset_for_tests() -> None:
    _LOCAL.clear()


def _on() -> bool:
    state = pa._state
    return bool(state.enabled and state.key)


def _digest(key: bytes, material: str) -> str:
    return hmac.new(key, material.encode("utf-8"), hashlib.sha256).hexdigest()


def _family(channel: str, goal: str | None) -> str:
    if channel == "vk":
        return "vk"
    if goal == "registration" and channel in {"telegram", "miniapp"}:
        return "tg"
    return channel


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _connect(path: str, wait_ms: int = 0):
    if not path:
        return None
    conn = sqlite3.connect(path, timeout=wait_ms / 1000)
    conn.execute(f"PRAGMA busy_timeout={wait_ms}")
    return conn


def _operation_key(goal: str | None, operation: str | None) -> str:
    """Регистрация одна на владельца: «registration» и пустая операция — один ключ."""
    if goal == "registration":
        return ""
    if operation is None:
        return ""
    return str(operation)


def _gen_material(
    family: str,
    actor: str,
    goal: str | None,
    operation: str,
    season: str | None,
) -> str:
    """Сезон регистрации пишется в событие и не делит владельца между поверхностями."""
    goal_text = goal or ""
    if goal == "registration":
        return f"{family}\n{actor}\n{goal_text}"
    return f"{family}\n{actor}\n{goal_text}\n{operation}"


def _ids(key: bytes, gen_key: str, operation: str, generation: int) -> tuple[str, str]:
    material = f"{gen_key}\n{operation}\n{generation}"
    digest = _digest(key, material)
    return "f" + digest[:40], digest


def _retain() -> str:
    return _stamp(_now() + timedelta(days=pa.RETENTION_DAYS))


def _locked(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def _retry_busy(run, wait_ms: int = _BUSY_RETRY_MS):
    """Первая попытка без ожидания. Один ограниченный повтор только для занятой базы."""
    try:
        return run(0)
    except sqlite3.OperationalError as exc:
        if not _locked(exc):
            raise
    return run(wait_ms)


def _local_generation(gen_key: str, restart: bool) -> int:
    """Без файла базы попытка живёт только в этом процессе."""
    current = _LOCAL.get(gen_key, 0)
    if not restart:
        return current
    current += 1
    _LOCAL[gen_key] = current
    return current


def _map(conn: sqlite3.Connection, map_key: str, flow: str, goal: str, generation: int) -> None:
    created = _stamp(_now())
    conn.execute(
        "INSERT OR IGNORE INTO analytics_attempt_map "
        "(map_key, flow_id, goal, generation, created_at, retain_until) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (map_key, flow, goal, generation, created, _retain()),
    )


def _open(path: str, wait_ms: int = 0):
    """Соединение или None. Ошибка открытия не выходит к вызывающему."""
    try:
        return _connect(path, wait_ms)
    except sqlite3.Error:
        logger.warning("product flow connect skipped", exc_info=True)
        return None


def _read_generation(gen_key: str, path: str) -> int | None:
    def attempt(wait_ms: int) -> int | None:
        conn = _open(path, wait_ms)
        if conn is None:
            return None
        try:
            row = conn.execute(
                "SELECT generation FROM analytics_attempt_gen WHERE gen_key = ?",
                (gen_key,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return int(row[0])

    return _retry_busy(attempt)


def _insert_generation(
    gen_key: str, goal: str, key: bytes, operation: str, path: str, retry_ms: int,
) -> str | None:
    """Первый наблюдатель ставит 0. Конфликт не затирает уже увеличенный номер."""
    def attempt(wait_ms: int) -> str | None:
        conn = _open(path, wait_ms)
        if conn is None:
            return None
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "INSERT INTO analytics_attempt_gen (gen_key, generation, retain_until) "
                "VALUES (?, 0, ?) ON CONFLICT(gen_key) DO UPDATE SET "
                "retain_until = analytics_attempt_gen.retain_until "
                "RETURNING generation",
                (gen_key, _retain()),
            ).fetchone()
            generation = int(row[0])
            flow, map_key = _ids(key, gen_key, operation, generation)
            _map(conn, map_key, flow, goal, generation)
            conn.commit()
            return flow
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()

    try:
        return _retry_busy(attempt, retry_ms)
    except Exception:
        logger.warning("product flow generation skipped", exc_info=True)
        return None


def _bump_generation(
    gen_key: str, goal: str, key: bytes, operation: str, path: str, retry_ms: int,
) -> str | None:
    """Явный перезапуск: один UPSERT, номер берётся из RETURNING, не из памяти."""
    def attempt(wait_ms: int) -> str | None:
        conn = _open(path, wait_ms)
        if conn is None:
            return None
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "INSERT INTO analytics_attempt_gen (gen_key, generation, retain_until) "
                "VALUES (?, 1, ?) ON CONFLICT(gen_key) DO UPDATE SET "
                "generation = generation + 1, retain_until = excluded.retain_until "
                "RETURNING generation",
                (gen_key, _retain()),
            ).fetchone()
            generation = int(row[0])
            flow, map_key = _ids(key, gen_key, operation, generation)
            _map(conn, map_key, flow, goal, generation)
            conn.commit()
            return flow
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()

    try:
        return _retry_busy(attempt, retry_ms)
    except Exception:
        logger.warning("product flow restart skipped", exc_info=True)
        return None


def resolve_flow(
    *,
    actor: str | int,
    channel: str,
    goal: str | None,
    operation: str | None,
    restart: bool = False,
    season: str | None = None,
    _worker_job: pa._Job | None = None,
) -> str | None:
    """Детерминированный flow_id. Сбой базы не держит вызывающего и не пишет старый номер."""
    if not _on():
        return None
    if channel not in pa.CHANNELS:
        return None
    key = pa._state.key
    path = pa._state.db_path
    if _worker_job is not None and (_worker_job is not pa._state.job or _worker_job.retired):
        return None
    retry_ms = _WORKER_RETRY_MS if _worker_job is not None else _BUSY_RETRY_MS
    if not key:
        return None
    family = _family(channel, goal)
    op = _operation_key(goal, operation)
    gen_key = _digest(key, _gen_material(family, str(actor), goal, op, season))
    if not path:
        generation = _local_generation(gen_key, restart)
        flow, _map_key = _ids(key, gen_key, op, generation)
        return flow
    # Стабильная операция вне регистрации — сам HMAC, без строки поколения.
    # Явный перезапуск по-прежнему берёт номер из базы.
    if goal != "registration" and not restart:
        flow, _map_key = _ids(key, gen_key, op, 0)
        return flow
    if restart:
        return _bump_generation(gen_key, goal or "", key, op, path, retry_ms)
    try:
        stored = _read_generation(gen_key, path)
    except Exception as exc:
        logger.warning("product flow read skipped", exc_info=not _locked(exc))
        return None
    if stored is None:
        created = _insert_generation(gen_key, goal or "", key, op, path, retry_ms)
        if created is not None:
            return created
        # Строки ещё нет, запись не прошла: номер 0 совпадает с первой попыткой и не пишется.
        # После рестарта чтение не доходит сюда, поэтому старый номер не подставляется.
        flow, _map_key = _ids(key, gen_key, op, 0)
        return flow
    flow, _map_key = _ids(key, gen_key, op, stored)
    return flow


def _session(actor, role: str, via: str | None) -> str | None:
    try:
        from miniapp.interaction import session_id_for

        via_key = "cookie" if via == "cookie" else "initdata"
        return session_id_for(int(actor), role, via_key)
    except Exception:
        return None


def _env(name: str, default: str) -> str:
    raw = os.environ.get(name, "").strip()
    return raw or default


async def emit(
    actor,
    goal,
    outcome,
    *,
    channel: str = "telegram",
    role: str = "participant",
    operation: str | None = None,
    city: str | None = None,
    season: str | None = None,
    session_id: str | None = None,
    step: str | None = None,
    screen: str | None = None,
    button: str | None = None,
    entry_type: str = "server_result",
    restart: bool = False,
    flow_id: str | None = None,
    via: str | None = None,
) -> str | None:
    """Серверная попытка. None, если журнал выключен или контракт не сошёлся."""
    try:
        if not _on():
            return None
        if channel not in pa.CHANNELS or role not in pa.ROLES or outcome not in pa.OUTCOMES:
            return None
        if goal not in pa.PARTICIPANT_GOALS | pa.ORGANIZER_GOALS:
            return None
        expected = "participant" if goal in pa.PARTICIPANT_GOALS else "organizer"
        if role != expected:
            return None
        job = pa._state.job
        if flow_id:
            flow = str(flow_id)
        else:
            attempt = dict(
                actor=actor,
                channel=channel,
                goal=goal,
                operation=operation,
                restart=restart,
                season=season,
            )
            if job and job.db_path and (restart or goal == "registration"):
                # Писатель журнала и счётчик попыток делят один WAL. Повтор
                # записи ждёт короткую транзакцию вне цикла обработки бота.
                flow = await asyncio.to_thread(
                    resolve_flow, **attempt, _worker_job=job,
                )
                if job is not pa._state.job or job.retired or not _on():
                    return None
                if not flow:
                    pa._note_loss(job, "write_failure", 1)
            else:
                flow = resolve_flow(**attempt)
        if not flow:
            return None
        if via == "cookie":
            entry_type = "cookie"
            button = None
        if session_id is None and channel == "miniapp":
            session_id = _session(actor, role, via)
        resolved_city, resolved_season = city, season
        if not resolved_city or not resolved_season:
            try:
                from services.product_chat import _scope

                fetched_city, fetched_season = await _scope(
                    channel, actor, city=city, season=season,
                )
                resolved_city = resolved_city or fetched_city
                resolved_season = resolved_season or fetched_season
            except Exception:
                logger.warning("product flow scope skipped", exc_info=True)
        # Пока запрашивали город или сезон, журнал могли выключить либо заменить.
        if not _on() or job is not pa._state.job or (job is not None and job.retired):
            return None
        moment = _stamp(_now())
        event_code = _env("PRODUCT_ANALYTICS_EVENT", "default")
        entropy = f"{event_code}\n{flow}\n{operation or ''}\n{outcome}"
        if outcome != "succeeded":
            entropy = f"{entropy}\n{secrets.token_hex(8)}"
        event_id = "e" + _digest(pa._state.key, entropy)[:40]
        fields = {
            "role": role,
            "channel": channel,
            "entry_type": entry_type,
            "outcome": outcome,
            "goal": goal,
            "event_id": event_id,
            "flow_id": flow,
            "occurred_at": moment,
            "received_at": moment,
            "method_version": pa.METHOD_VERSION,
            "ui_version": _env("PRODUCT_UI_VERSION", "unknown"),
            "event_code": event_code,
        }
        if session_id:
            fields["session_id"] = session_id
        if step in pa.STEP_CODES:
            fields["step"] = step
        if screen in pa._SCREENS:
            fields["screen"] = screen
        if button in pa._BUTTONS:
            fields["button"] = button
        if resolved_city:
            fields["city"] = resolved_city
        if resolved_season:
            fields["season"] = resolved_season
        pa.record_for_actor(fields, channel=channel, raw_id=str(actor))
        return flow
    except Exception:
        logger.warning("product flow event dropped", exc_info=True)
        return None
