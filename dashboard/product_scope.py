"""Read-only окно продуктовой аналитики для сводки и путей (планы 66-05…66-08).

Код источника в реестре дашборда (`dashboard.registry.EventSource.code`) выбирает файл
базы. Колонка `interaction_events.event_code` — другое поле: в строке оно NULL или код,
а для расчёта NULL читается как `default`. Имя реестра сюда не подставляется.

Образ дашборда не импортирует `services` и `database`. Ожидаемая схема совпадает с
`_ANALYTICS_DDL` в `database/db.py` (версия 1), но константа продублирована здесь.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import NamedTuple


from dashboard.timeutil import MOSCOW_TZ

SCHEMA_VERSION = 1
METHOD_VERSION = "pa66.1"
DEFAULT_EVENT_CODE = "default"
KNOWN_CITIES = ("msk", "spb")
ROLES = frozenset({"participant", "organizer"})
_EVENT_CODE = re.compile(r"^[a-z0-9_-]{1,32}$")
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_REQUIRED = (
    "analytics_schema",
    "interaction_events",
    "analytics_loss",
    "analytics_observation",
)
_CHAT = frozenset({"command", "button", "text_menu", "accepted_step"})
_OPEN = "app_open"
_USEFUL_ENTRIES = frozenset({"accepted_step", "server_result"})
_USEFUL_OUTCOMES = frozenset({"started", "stepped", "succeeded"})
_STAFF_GOALS = frozenset({"checkin", "reward"})
_OUTSIDE = frozenset({"vk", "cookie"})

# Колонки совпадают с прежним кадром. `seq` — rowid, чтобы UNION ALL сливал
# тот же порядок occurred_at, rowid, что и индекс (event_code, city, season, role, time).
_EVENT_COLUMNS = (
    "rowid AS seq, actor_alias, channel, entry_type, screen, goal, outcome, "
    "session_id, occurred_at, ui_version, method_version, step, button, flow_id"
)
_RANGE_WHERE = (
    "WHERE event_code IS ? AND city = ? AND season IS ? AND role_code = ? "
    "AND occurred_at >= ? AND occurred_at < ?"
)
_RANGE_NULL_WHERE = (
    "WHERE event_code IS NULL AND city = ? AND season IS ? AND role_code = ? "
    "AND occurred_at >= ? AND occurred_at < ?"
)
# С 2014-10-25 22:00 UTC у Europe/Moscow постоянный UTC+3 (перевод 26.10.2014).
# Быстрый путь кадра переиспользует час только для отметок не раньше этой границы.
_PLUS3_FROM = "2014-10-25T22:00:00Z"


class ScopeError(ValueError):
    """Город, роль или окно не входят в вычисленный сервером доступ."""


@dataclass(frozen=True)
class ReadScope:
    role: str
    cities: tuple[str, ...]
    season: str | None
    event_code: str
    period_start: date
    period_end: date
    as_of: date
    registry_source: str | None = None


@dataclass(frozen=True)
class ObservationBound:
    """Полуинтервал [start, end) UTC, где полезный Mini App нельзя считать полным.

    None — граница не доказана: обрезка с неизвестного прошлого или открытый простой.
    """

    reason: str
    start: str | None
    end: str | None


@dataclass(frozen=True)
class StoreHealth:
    kind: str
    gaps: tuple[str, ...]
    loss_rows: int
    purged_before: str | None
    schema_version: int | None
    bounds: tuple[ObservationBound, ...] = ()

    @property
    def blocked(self) -> bool:
        return self.kind in {"missing", "schema"}


class FrameRow(NamedTuple):
    seq: int
    person: int
    visit: int
    channel: str
    entry_type: str
    screen: str | None
    goal: str | None
    outcome: str
    on: date
    ui_version: str | None
    chat: bool
    opened: bool
    useful: bool
    outside: str | None
    step: str | None
    button: str | None
    occurred_at: str
    flow_id: str | None
    method_version: str


@dataclass(frozen=True)
class Frame:
    rows: tuple[FrameRow, ...]
    health: StoreHealth
    scan_start: date
    scan_end: date


def make_scope(
    *,
    viewer_cities: tuple[str, ...],
    requested_city: str | None,
    role: str,
    season: str | None,
    period_start: date,
    period_end: date,
    as_of: date,
    event_code: str = DEFAULT_EVENT_CODE,
) -> ReadScope:
    """Городской наблюдатель видит только свой город. Чужой и неизвестный отсекаются до SQL."""
    allowed = tuple(dict.fromkeys(viewer_cities))
    if not allowed or any(city not in KNOWN_CITIES for city in allowed):
        raise ScopeError("city")
    if requested_city is None:
        if len(allowed) == 1:
            raise ScopeError("city")
        cities = allowed
    else:
        if requested_city not in KNOWN_CITIES or requested_city not in allowed:
            raise ScopeError("city")
        cities = (requested_city,)
    if role not in ROLES:
        raise ScopeError("role")
    if season is not None and (not isinstance(season, str) or not season or len(season) > 64):
        raise ScopeError("season")
    if not _EVENT_CODE.fullmatch(event_code):
        raise ScopeError("event_code")
    if period_start > period_end or period_end > as_of:
        raise ScopeError("period")
    return ReadScope(
        role=role,
        cities=cities,
        season=season,
        event_code=event_code,
        period_start=period_start,
        period_end=period_end,
        as_of=as_of,
        registry_source=None,
    )


def utc_bound(day: date) -> str:
    moment = datetime.combine(day, time.min, tzinfo=MOSCOW_TZ)
    return moment.astimezone(timezone.utc).strftime(_STAMP)


def msk_day(stamp: str) -> date | None:
    """Сутки Москвы для фиксированного ASCII `YYYY-MM-DDTHH:MM:SSZ`. Иначе None."""
    if (
        len(stamp) != 20
        or stamp[4] != "-"
        or stamp[7] != "-"
        or stamp[10] != "T"
        or stamp[13] != ":"
        or stamp[16] != ":"
        or stamp[19] != "Z"
        or not stamp[0:4].isdigit()
        or not stamp[5:7].isdigit()
        or not stamp[8:10].isdigit()
        or not stamp[11:13].isdigit()
        or not stamp[14:16].isdigit()
        or not stamp[17:19].isdigit()
    ):
        return None
    try:
        parsed = datetime.fromisoformat(f"{stamp[:19]}+00:00")
    except ValueError:
        return None
    try:
        return parsed.astimezone(MOSCOW_TZ).date()
    except (ValueError, OverflowError):
        return None


def inspect_store(conn: sqlite3.Connection, scope: ReadScope) -> StoreHealth:
    names = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    if any(name not in names for name in _REQUIRED):
        return StoreHealth("missing", ("missing_tables",), 0, None, None)
    found = conn.execute("SELECT version FROM analytics_schema WHERE id = 1").fetchone()
    version = None if found is None else found[0]
    if version != SCHEMA_VERSION:
        return StoreHealth("schema", ("schema_version",), 0, None, version)
    purged = conn.execute(
        "SELECT purged_before FROM analytics_observation WHERE id = 1"
    ).fetchone()
    purged_before = None if purged is None else purged[0]
    gaps: list[str] = []
    bounds: list[ObservationBound] = []
    loss_rows = 0
    if purged_before:
        purged_day = msk_day(purged_before)
        if purged_day is None or purged_day >= scope.period_start:
            gaps.append("truncated")
            # Неразобранная отметка режет любое окно. Иначе слепы только события до неё.
            if purged_day is None:
                bounds.append(ObservationBound("truncated", None, None))
            else:
                bounds.append(ObservationBound("truncated", None, purged_before))
    start = utc_bound(scope.period_start)
    end = utc_bound(scope.period_end + timedelta(days=1))
    enabled: dict[str, list[tuple[str, str | None]]] = {"bot": [], "miniapp": []}
    disabled = False
    for row in conn.execute(
        "SELECT rowid AS seq, source, reason, started_at, ended_at, rows_lost "
        "FROM analytics_loss ORDER BY started_at, seq"
    ):
        source = row[1]
        reason = row[2]
        started = row[3]
        ended = row[4]
        lost = int(row[5] or 0)
        if source not in enabled:
            continue
        overlaps = started < end and (ended is None or ended > start)
        if reason == "enabled":
            enabled[source].append((started, ended))
        elif reason == "disabled" and overlaps:
            disabled = True
            if source == "miniapp":
                bounds.append(ObservationBound("disabled", started, ended))
        elif reason in {"overflow", "write_failure"} and overlaps:
            loss_rows += lost
            if reason not in gaps:
                gaps.append(reason)
            if source == "miniapp":
                bounds.append(ObservationBound(reason, started, ended))
    if disabled:
        gaps.append("disabled")
    if (enabled["bot"] or enabled["miniapp"]) and not (
        _covers(enabled["bot"], start, end) and _covers(enabled["miniapp"], start, end)
    ):
        gaps.append("sources")
        for hole_start, hole_end in _holes(enabled["miniapp"], start, end):
            bounds.append(ObservationBound("sources", hole_start, hole_end))
    kind = "gaps" if gaps else "empty"
    return StoreHealth(kind, tuple(gaps), loss_rows, purged_before, version, tuple(bounds))


def _part_key(part: tuple[str, str | None]) -> tuple[str, bool, str]:
    began, finished = part
    # None и строка на одной секунде рестарта не сравниваются между собой.
    return (began, finished is None, "" if finished is None else finished)


def _covers(parts: list[tuple[str, str | None]], start: str, end: str) -> bool:
    """Интервалы [started, ended) из `_log_switch` покрывают окно целиком."""
    cursor = start
    for began, finished in sorted(parts, key=_part_key):
        if began > cursor:
            return False
        stop = end if finished is None else finished
        if stop > cursor:
            cursor = stop
        if cursor >= end:
            return True
    return False


def _holes(parts: list[tuple[str, str | None]], start: str, end: str) -> list[tuple[str, str]]:
    """Дыры покрытия Mini App внутри [start, end). Пустой список включений — дыра на всё окно."""
    if not parts:
        return [(start, end)]
    cursor = start
    holes: list[tuple[str, str]] = []
    for began, finished in sorted(parts, key=_part_key):
        if cursor >= end:
            break
        if began > cursor:
            hole_end = began if began < end else end
            if hole_end > cursor:
                holes.append((cursor, hole_end))
        stop = end if finished is None else finished
        if stop > cursor:
            cursor = stop
    if cursor < end:
        holes.append((cursor, end))
    return holes


def _tuple_cursor(conn: sqlite3.Connection) -> sqlite3.Cursor:
    """Кортежи вместо sqlite3.Row, если курсор умеет свой row_factory. Соединение не меняем."""
    cur = conn.cursor()
    if hasattr(cur, "row_factory"):
        cur.row_factory = None
    return cur


def _event_cursor(conn: sqlite3.Connection, scope: ReadScope, start: str, end: str):
    """Один индексный проход на пару город+код. SQLite сливает упорядоченные руки."""
    arms: list[str] = []
    params: list = []
    null_code = scope.event_code == DEFAULT_EVENT_CODE
    coded = f"SELECT {_EVENT_COLUMNS} FROM interaction_events {_RANGE_WHERE}"
    nulls = f"SELECT {_EVENT_COLUMNS} FROM interaction_events {_RANGE_NULL_WHERE}"
    for city in scope.cities:
        arms.append(coded)
        params.extend((scope.event_code, city, scope.season, scope.role, start, end))
        if null_code:
            arms.append(nulls)
            params.extend((city, scope.season, scope.role, start, end))
    if not arms:
        return None
    sql = arms[0] if len(arms) == 1 else " UNION ALL ".join(arms)
    sql += " ORDER BY occurred_at, seq"
    cur = _tuple_cursor(conn)
    cur.execute(sql, params)
    return cur


def read_frame(conn: sqlite3.Connection, scope: ReadScope) -> Frame:
    """Один индексный проход на город. Наружу человек и визит — номера выборки, не псевдонимы."""
    health = inspect_store(conn, scope)
    # Первый день тренда держит 7 суток назад, активные 30 — от выбранного конца, не от «сегодня».
    lookback = min(
        scope.period_start - timedelta(days=6),
        scope.period_end - timedelta(days=29),
    )
    scan_start = lookback - timedelta(days=1)
    scan_end = scope.period_end + timedelta(days=1)
    if health.blocked:
        return Frame((), health, scan_start, scan_end)
    start = utc_bound(scan_start)
    end = utc_bound(scan_end)
    people: dict[str, int] = {}
    open_at: dict[tuple[str, str], str] = {}
    visit_of: dict[tuple[str, str], int] = {}
    next_visit = 1
    rows = []
    append = rows.append
    make = FrameRow
    version = METHOD_VERSION
    seen_stamp = None
    seen_day: date | None = None
    hour_key = None
    hour_day: date | None = None
    prev_alias = None
    prev_person = 0
    prev_session = None
    prev_visit = 0
    prev_linked = False
    chat_entries = _CHAT
    staff = _STAFF_GOALS
    useful_entries = _USEFUL_ENTRIES
    useful_outcomes = _USEFUL_OUTCOMES
    cur = _event_cursor(conn, scope, start, end)
    try:
        for row in (() if cur is None else cur):
            (
                seq, alias, channel, entry, screen, goal, outcome, session,
                stamp, ui, method, step, button, flow,
            ) = row
            if method != version:
                continue
            if stamp == seen_stamp:
                day = seen_day
            elif (
                hour_key is not None
                and len(stamp) == 20
                and stamp.startswith(hour_key)
                and stamp[13] == ":"
                and stamp[16] == ":"
                and stamp[19] == "Z"
                and "0" <= stamp[14] <= "5"
                and "0" <= stamp[15] <= "9"
                and "0" <= stamp[17] <= "5"
                and "0" <= stamp[18] <= "9"
            ):
                day = hour_day
                seen_stamp = stamp
                seen_day = day
            else:
                day = msk_day(stamp)
                if day is not None and len(stamp) == 20 and stamp >= _PLUS3_FROM:
                    hour_key = stamp[:13]
                    hour_day = day
                else:
                    hour_key = None
                seen_stamp = stamp
                seen_day = day
            if day is None:
                continue
            if alias == prev_alias:
                person = prev_person
            else:
                person = people.get(alias)
                if person is None:
                    person = len(people) + 1
                    people[alias] = person
                prev_person = person
            opened = channel == "miniapp" and entry == _OPEN and outcome == "opened" and bool(session)
            linked = False
            if session:
                if alias == prev_alias and session == prev_session:
                    if prev_linked:
                        visit = prev_visit
                        linked = True
                    elif opened:
                        visit = next_visit
                        next_visit += 1
                        key = (alias, session)
                        visit_of[key] = visit
                        open_at[key] = stamp
                        linked = True
                        prev_linked = True
                        prev_visit = visit
                    else:
                        visit = next_visit
                        next_visit += 1
                        prev_visit = visit
                else:
                    key = (alias, session)
                    if opened:
                        visit = visit_of.get(key)
                        if visit is None:
                            visit = next_visit
                            next_visit += 1
                            visit_of[key] = visit
                            open_at[key] = stamp
                        linked = True
                    else:
                        opened_at = open_at.get(key)
                        if opened_at is not None and opened_at <= stamp:
                            linked = True
                            visit = visit_of[key]
                        else:
                            visit = next_visit
                            next_visit += 1
                    prev_alias = alias
                    prev_session = session
                    prev_visit = visit
                    prev_linked = linked
            else:
                visit = next_visit
                next_visit += 1
                prev_alias = None
            if channel == "vk":
                outside = "vk"
                opened = False
            elif entry == "cookie":
                outside = "cookie"
                opened = False
            else:
                outside = None
            chat = outside is None and channel == "telegram" and entry in chat_entries
            if linked and channel == "miniapp" and goal not in staff and entry in useful_entries:
                if entry == "server_result":
                    useful = outcome == "succeeded"
                else:
                    useful = outcome in useful_outcomes
            else:
                useful = False
            append(make(
                seq, person, visit, channel, entry, screen, goal, outcome, day, ui,
                chat, opened, useful, outside, step, button, stamp, flow, method,
            ))
    finally:
        if cur is not None:
            cur.close()
    if rows and health.kind == "empty":
        health = StoreHealth(
            "ready", health.gaps, health.loss_rows, health.purged_before,
            health.schema_version, health.bounds,
        )
    return Frame(tuple(rows), health, scan_start, scan_end)
