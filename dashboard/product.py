"""Страница аудитории Mini App: один серверный вход для 66-07 и 66-08.

Кадр читается один раз. В шаблон попадает только результат `redact`: порог 5 разных
людей, дополнения, остатки и соседние разности. Сырые события и `loss_rows` наружу
не выходят.
"""
from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from types import SimpleNamespace
from urllib.parse import urlencode

from dashboard.access import has_stats, resolve_capabilities, staff_access, viewer_scope
from dashboard.product_audience import Audience, audience, summarize
from dashboard.product_menu import build_menu
from dashboard.product_sankey import build_paths
from dashboard.product_scope import (
    DEFAULT_EVENT_CODE,
    KNOWN_CITIES,
    ScopeError,
    StoreHealth,
    make_scope,
    msk_day,
    read_frame,
    valid_city_code,
)
from dashboard.timeutil import msk_now
from shared.staff_access import ALL

THRESHOLD = 5
MAX_DAYS = 120
_ROLES = ("participant", "organizer")
_CITY_LABELS = {"msk": "Москва", "spb": "Санкт-Петербург"}
_VIEWS = frozenset({"audience", "paths", "menu"})
_CHANNELS = frozenset({"telegram", "miniapp", "vk"})
_LINK_KEYS = (
    "event", "city", "role", "season", "start", "end", "view", "goal", "channel", "signal", "menu", "left", "right",
)
_SIGNALS = frozenset({"back", "double_tap", "refusal", "error", "expiry", "loop"})
_VERSION = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
_MENUS = frozenset({
    "menu", "shop", "settings", "program", "tasks", "profile", "form", "applications",
    "hub", "payment", "checkin", "registration",
})
_PARTICIPANT_GOALS = (
    ("registration", "Регистрация"),
    ("receipt", "Чек"),
    ("program_open", "Программа"),
    ("chat_join", "Чат мероприятия"),
    ("task_submit", "Задание"),
    ("checkin", "Чек-ин"),
    ("shop", "Магазин"),
    ("reward", "Награда"),
)
_ORGANIZER_GOALS = (
    ("participant_search", "Поиск участника"),
    ("application_view", "Карточка заявки"),
    ("application_decision", "Решение по заявке"),
    ("payment", "Оплата"),
    ("broadcast", "Рассылка"),
    ("setting_change", "Изменение настройки"),
    ("setting_save", "Сохранение настройки"),
    ("task_create", "Создание задания"),
    ("task_assign", "Назначение задания"),
    ("export", "Выгрузка"),
)
_GOAL_SETS = {
    "participant": _PARTICIPANT_GOALS,
    "organizer": _ORGANIZER_GOALS,
}
_DEFAULT_GOAL = {"participant": "registration", "organizer": "setting_save"}
_CHANNEL_CHOICES = (
    ("", "Все"),
    ("telegram", "Чат"),
    ("miniapp", "Mini App"),
    ("vk", "ВК"),
)


class ProductDenied(Exception):
    """Нет stats на выбранном городе или город не из разрешённого списка."""


class ProductQueryError(Exception):
    """Период или роль не разбираются. Текст запроса в ответ не копируется."""


@dataclass(frozen=True)
class PublicRatio:
    num: int | None
    den: int | None

    @property
    def percent(self) -> int | None:
        if self.num is None or self.den is None or self.den == 0:
            return None
        return (self.num * 100 + self.den // 2) // self.den


@dataclass(frozen=True)
class PublicTrend:
    day: date
    active: int | None
    sliding_7: int | None


@dataclass(frozen=True)
class PublicSection:
    screen: str
    visitors: int | None
    acted: int | None
    reached: int | None


@dataclass(frozen=True)
class PublicAudience:
    base: int | None
    reach: PublicRatio
    action_of_base: PublicRatio
    action_of_openers: PublicRatio
    chat_only: int | None
    app_only: int | None
    both: int | None
    open_without_action: int | None
    returns: PublicRatio
    return_immature: int | None
    repeat_opens: int | None
    repeat_open_people: int | None
    new_opens: int | None
    goal_people: int | None
    active_1: int | None
    active_7: int | None
    active_30: int | None
    trend: tuple[PublicTrend, ...]
    sections: tuple[PublicSection, ...]
    vk_people: int | None
    cookie_people: int | None
    show_vk: bool
    show_cookie: bool
    small: bool


@dataclass(frozen=True)
class ProductPage:
    """Один кадр и уже очищенная сводка. 66-08 берёт `frame` и `query`, не второй проход."""

    scope_role: str
    scope_cities: tuple[str, ...]
    scope_season: str | None
    scope_event: str
    period_start: date
    period_end: date
    frame: object
    health: StoreHealth
    raw: Audience
    public: PublicAudience
    query: dict
    cities: tuple[dict, ...]
    seasons: tuple[str, ...]
    current_season: str | None
    collected_from: date | None
    registry_event: str | None
    bound_city: str | None
    scope: object


def _public(count: int) -> int | None:
    if count == 0 or count >= THRESHOLD:
        return count
    return None


def _ratio(num: int, den: int | None) -> PublicRatio:
    if den is None or _public(den) is None or _public(num) is None or _public(den - num) is None:
        return PublicRatio(None, None)
    return PublicRatio(num, den)


def _partition(*parts: int) -> tuple[int | None, ...]:
    if any(_public(part) is None for part in parts):
        return tuple(None for _ in parts)
    return parts


def _series(values: list[int], anchors: list[int] | None = None) -> list[int | None]:
    """Соседний день и уже показанное окно. Последняя точка не возвращает скрытую вложенность."""
    held = list(anchors or [])
    published: list[int | None] = []
    last: int | None = None
    for value in values:
        if (
            _public(value) is None
            or any(_public(abs(value - earlier)) is None for earlier in held)
            or (last is not None and _public(abs(value - last)) is None)
        ):
            published.append(None)
            continue
        published.append(value)
        last = value
    return published


def _nested(values: list[int]) -> list[int | None]:
    """Большее окно публикуется раньше. Разница с уже показанным окном тоже не меньше порога."""
    shown: list[int] = []
    result: list[int | None] = []
    for value in values:
        if _public(value) is None or any(_public(abs(value - earlier)) is None for earlier in shown):
            result.append(None)
            continue
        shown.append(value)
        result.append(value)
    return result


def _fits(value: int, anchors: list[int], banned: list[int]) -> bool:
    if _public(value) is None or value in banned:
        return False
    return all(_public(abs(value - earlier)) is not None for earlier in anchors)


def _section(
    visitors: int,
    acted: int,
    reached: int,
    anchors: list[int],
    banned: list[int],
) -> tuple[int | None, int | None, int | None] | None:
    if not _fits(visitors, anchors, banned):
        return None
    local = anchors + [visitors]
    if not _fits(acted, local, banned) or not _fits(visitors - acted, local, banned):
        return visitors, None, None
    local = local + [acted]
    if not _fits(reached, local, banned) or not _fits(acted - reached, local, banned):
        return visitors, acted, None
    return visitors, acted, reached


def _outside(report: Audience, name: str) -> tuple[int | None, bool]:
    for row in report.channels:
        if row.channel == name:
            count = _public(row.people)
            return (count if count else None), count is not None and count > 0
    return None, False


def redact(report: Audience) -> PublicAudience:
    """Скрыть клетку, если по ней или по её дополнению видно меньше пяти человек.

    Малая база (1…4) гасит всю сводку: остаток от большого соседнего числа не публикуется.
    Ноль остаётся нулём. Нулевой знаменатель — пустая дробь, не ноль людей.
    """
    small = 0 < report.base < THRESHOLD
    if small or report.base == 0:
        empty_ratio = PublicRatio(None, None)
        trend = tuple(
            PublicTrend(point.day, None, None) for point in report.trend
        ) if small else tuple(
            PublicTrend(point.day, 0, 0) for point in report.trend
        )
        vk, show_vk = (None, False) if small else _outside(report, "vk")
        cookie, show_cookie = (None, False) if small else _outside(report, "cookie")
        return PublicAudience(
            base=None if small else 0,
            reach=empty_ratio,
            action_of_base=empty_ratio,
            action_of_openers=empty_ratio,
            chat_only=None, app_only=None, both=None,
            open_without_action=None,
            returns=empty_ratio,
            return_immature=None if small else _public(report.return_immature),
            repeat_opens=None, repeat_open_people=None, new_opens=None, goal_people=None,
            active_1=None, active_7=None, active_30=None,
            trend=trend,
            sections=(),
            vk_people=vk, cookie_people=cookie, show_vk=show_vk, show_cookie=show_cookie,
            small=small,
        )
    anchors: list[int] = []
    banned: list[int] = []

    def take(value: int) -> int | None:
        if not _fits(value, anchors, banned):
            if _public(value) is not None:
                banned.append(value)
            return None
        anchors.append(value)
        return value

    base_out = take(report.base)
    reach_n = take(report.reach.num)
    action_n = take(report.action_of_base.num)
    goal_out = take(report.goal_people)
    reach = _ratio(reach_n, base_out) if reach_n is not None and base_out is not None else PublicRatio(None, None)
    action_base = (
        _ratio(action_n, base_out) if action_n is not None and base_out is not None else PublicRatio(None, None)
    )
    action_open = (
        _ratio(action_n, reach_n) if action_n is not None and reach_n is not None else PublicRatio(None, None)
    )
    open_without_out = None if reach_n is None or action_n is None else reach_n - action_n
    chat_only, both, app_only = _partition(report.chat_only, report.both, report.app_only)
    if reach_n is None:
        chat_only, both, app_only = None, None, None
    returns = PublicRatio(None, None)
    immature_out = None
    if report.returns.den is not None:
        den = report.returns.den if _fits(report.returns.den, anchors, banned) else None
        if den is None and _public(report.returns.den) is not None:
            banned.append(report.returns.den)
        num = report.returns.num if den is not None and _fits(report.returns.num, anchors + [den], banned) else None
        complement = None if den is None or num is None else den - num
        if complement is not None and not _fits(complement, anchors + [den, num], banned):
            den, num = None, None
        if den is not None and num is not None and action_n is not None and _public(action_n - den) is None:
            den, num = None, None
        if den is not None and num is not None:
            returns = PublicRatio(num, den)
            rest_anchors = anchors + [den, num]
            if _fits(report.return_immature, rest_anchors, banned):
                leftover = None if action_n is None else action_n - den - report.return_immature
                if leftover is None or _public(leftover) is not None:
                    immature_out = report.return_immature
    else:
        if _fits(report.return_immature, anchors, banned):
            immature_out = report.return_immature
    repeat_people = report.repeat_open_people
    repeat_gap = report.visit_people - repeat_people
    if (
        not _fits(repeat_people, anchors, banned)
        or _public(repeat_gap) is None
        or repeat_gap in banned
    ):
        repeat_people = None
    if repeat_people is None:
        repeat_opens_out = None
        new_opens_out = None
    else:
        repeat_opens_out = report.repeat_opens
        new_opens_out = report.new_opens if _public(report.visit_people) is not None else None
    active_30, active_7, active_1 = _nested(
        [report.active_30, report.active_7, report.active_1],
    )
    window_anchors = [value for value in (active_30, active_7, active_1) if value is not None]
    active_series = _series([point.active for point in report.trend], window_anchors)
    sliding_series = _series([point.sliding_7 for point in report.trend], window_anchors)
    sections: list[PublicSection] = []
    section_anchors = list(anchors)
    pending = sorted(report.sections, key=lambda row: row.visitors, reverse=True)
    kept_rows: dict[str, tuple[int | None, int | None, int | None]] = {}
    for row in pending:
        kept = _section(row.visitors, row.acted, row.reached, section_anchors, banned)
        if kept is None:
            if _public(row.visitors) is not None:
                banned.append(row.visitors)
            continue
        kept_rows[row.screen] = kept
        for piece in kept:
            if piece is not None and piece not in section_anchors:
                section_anchors.append(piece)
    for row in report.sections:
        kept = kept_rows.get(row.screen)
        if kept is None:
            continue
        sections.append(PublicSection(row.screen, kept[0], kept[1], kept[2]))
    vk, show_vk = _outside(report, "vk")
    cookie, show_cookie = _outside(report, "cookie")
    return PublicAudience(
        base=report.base,
        reach=reach,
        action_of_base=action_base,
        action_of_openers=action_open,
        chat_only=chat_only,
        app_only=app_only,
        both=both,
        open_without_action=open_without_out,
        returns=returns,
        return_immature=immature_out,
        repeat_opens=repeat_opens_out,
        repeat_open_people=repeat_people,
        new_opens=new_opens_out,
        goal_people=goal_out,
        active_1=active_1,
        active_7=active_7,
        active_30=active_30,
        trend=tuple(
            PublicTrend(point.day, active_series[index], sliding_series[index])
            for index, point in enumerate(report.trend)
        ),
        sections=tuple(sections),
        vk_people=vk,
        cookie_people=cookie,
        show_vk=show_vk,
        show_cookie=show_cookie,
        small=False,
    )


def _setting(conn, key: str) -> str | None:
    try:
        row = conn.execute(
            "SELECT value FROM bot_settings WHERE key = ?", (key,),
        ).fetchone()
    except sqlite3.Error:
        return None
    if row is None or row[0] is None:
        return None
    value = str(row[0]).strip()
    return value or None


def _event_token(raw: str | None) -> str | None:
    if not raw:
        return None
    if len(raw) > 32 or not raw.isascii():
        return None
    if not raw.replace("-", "").replace("_", "").isalnum():
        return None
    if raw.lower() != raw or not any(char.isdigit() or char.isalpha() for char in raw):
        return None
    return raw


def analytics_event_code(conn) -> str:
    """Код журнала пишут из окружения. Настройка — запасной источник, не код реестра."""
    env_raw = os.environ.get("PRODUCT_ANALYTICS_EVENT")
    if env_raw is not None and env_raw.strip():
        trusted = _event_token(env_raw.strip())
        if trusted:
            return trusted
    saved = _event_token(_setting(conn, "PRODUCT_ANALYTICS_EVENT"))
    if saved:
        return saved
    return DEFAULT_EVENT_CODE


def _tables(conn) -> set[str]:
    try:
        return {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    except sqlite3.Error:
        return set()


def _enabled_cities(conn) -> tuple[str, ...]:
    if "cities" not in _tables(conn):
        return KNOWN_CITIES
    try:
        rows = conn.execute(
            "SELECT code, enabled FROM cities ORDER BY sort_order, code",
        ).fetchall()
    except sqlite3.Error:
        return ()
    if not rows:
        return KNOWN_CITIES
    return tuple(row[0] for row in rows if valid_city_code(row[0]) and row[1] == 1)


def _city_label(conn, code: str) -> str:
    try:
        label = conn.execute("SELECT label FROM cities WHERE code = ?", (code,)).fetchone()
    except sqlite3.Error:
        label = None
    return str(label[0]) if label and label[0] else _CITY_LABELS.get(code, code)


def _single_site(conn, chosen: tuple[str, ...]) -> bool:
    # Не объединяем городские данные при отключении второго города.
    if len(chosen) != 1 or _setting(conn, "event_city_enabled") != "off":
        return False
    try:
        rows = conn.execute("SELECT code, enabled FROM cities LIMIT 2").fetchall()
    except sqlite3.Error:
        return False
    return len(rows) == 1 and rows[0][0] == chosen[0] and rows[0][1] == 1


def _city_filter(cities: tuple[str, ...], include_unassigned: bool) -> str:
    marks = ", ".join("?" for _ in cities)
    extra = " OR city IS NULL" if include_unassigned else ""
    return f"(city IN ({marks}){extra})"


def _allowed_cities(conn, telegram_id: int, admin_ids) -> tuple[str, ...]:
    enabled = _enabled_cities(conn)
    access = staff_access(conn, telegram_id, admin_ids)
    if access.superadmin or "stats" in resolve_capabilities(conn, telegram_id, admin_ids, city=ALL):
        return enabled
    return tuple(
        city for city in enabled
        if "stats" in resolve_capabilities(conn, telegram_id, admin_ids, city=city)
    )


def _seasons(conn, cities: tuple[str, ...], event_code: str, role: str, *, include_unassigned=False) -> tuple[str | None, tuple[str, ...]]:
    current = _setting(conn, "event_season")
    if current is not None and len(current) > 64:
        current = None
    found: list[str] = []
    if cities and "interaction_events" in _tables(conn):
        city_sql = _city_filter(cities, include_unassigned)
        if event_code == DEFAULT_EVENT_CODE:
            code_sql = "(event_code IS NULL OR event_code = ?)"
        else:
            code_sql = "event_code = ?"
        try:
            rows = conn.execute(
                f"SELECT DISTINCT season FROM interaction_events WHERE {code_sql} "
                f"AND {city_sql} AND role_code = ? "
                "AND season IS NOT NULL AND TRIM(season) != ''",
                (event_code, *cities, role),
            ).fetchall()
        except sqlite3.Error:
            rows = []
        found = sorted({str(row[0]) for row in rows if row[0] and len(str(row[0])) <= 64})
    options: list[str] = []
    if current:
        options.append(current)
    for season in found:
        if season not in options:
            options.append(season)
    return current, tuple(options)


def _collected_from(conn, health: StoreHealth) -> date | None:
    if health.kind in {"missing", "schema"} or "analytics_loss" not in _tables(conn):
        return None
    try:
        row = conn.execute(
            "SELECT MIN(started_at) FROM analytics_loss WHERE reason = 'enabled'",
        ).fetchone()
    except sqlite3.Error:
        return None
    if row is None or not row[0]:
        return None
    return msk_day(str(row[0]))


def _parse_day(raw: str | None) -> date | None:
    if raw is None or raw == "":
        return None
    if len(raw) != 10 or raw[4] != "-" or raw[7] != "-" or not raw.replace("-", "").isdigit():
        raise ProductQueryError("period")
    try:
        year = int(raw[:4])
        if year < 2000:
            raise ProductQueryError("period")
        return date(year, int(raw[5:7]), int(raw[8:10]))
    except (OverflowError, ValueError):
        raise ProductQueryError("period") from None


def _blank_city(city: str | None) -> str | None:
    if city is None:
        return None
    text = city.strip()
    return text or None


def _any_events(conn, event_code: str, cities: tuple[str, ...], *, include_unassigned=False) -> bool:
    if not cities or "interaction_events" not in _tables(conn):
        return False
    city_sql = _city_filter(cities, include_unassigned)
    if event_code == DEFAULT_EVENT_CODE:
        code_sql = "(event_code IS NULL OR event_code = ?)"
    else:
        code_sql = "event_code = ?"
    try:
        row = conn.execute(
            f"SELECT 1 FROM interaction_events WHERE {code_sql} AND {city_sql} LIMIT 1",
            (event_code, *cities),
        ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def _href(query: dict) -> str:
    items = [(key, query[key]) for key in _LINK_KEYS if query.get(key)]
    return "/product" + ("?" + urlencode(items) if items else "")


def _goals(role: str) -> tuple[tuple[str, str], ...]:
    return _GOAL_SETS.get(role, _PARTICIPANT_GOALS)


def _goal_codes(role: str) -> frozenset[str]:
    return frozenset(code for code, _label in _goals(role))


def _one(params, key: str) -> str:
    if params is None:
        return ""
    raw = params.get(key)
    if raw is None:
        return ""
    return raw if isinstance(raw, str) else ""


def _public_filters(role: str, params) -> dict[str, str]:
    """Оставляет в URL только известные коды. Чужой текст цели, меню и версии не возвращается."""
    view = _one(params, "view")
    view = view if view in _VIEWS else "audience"
    channel = _one(params, "channel")
    if channel in {"", "all"} or channel not in _CHANNELS:
        channel = ""
    requested = _one(params, "goal")
    codes = _goal_codes(role)
    if requested in codes:
        goal = requested
    elif view == "audience":
        goal = ""
    else:
        goal = _DEFAULT_GOAL.get(role, "registration")
    menu = _one(params, "menu")
    menu = menu if menu in _MENUS else ""
    signal = _one(params, "signal")
    signal = signal if signal in _SIGNALS else ""
    picked = {
        "view": "" if view == "audience" else view,
        "goal": goal,
        "channel": channel,
        "menu": menu,
        "signal": signal,
    }
    return {key: value for key, value in picked.items() if value}


def _requested_version(params, key: str) -> str:
    """Сырой кандидат. В ссылки попадает только активный выбор меню, не эта строка."""
    raw = _one(params, key)
    if _VERSION.fullmatch(raw) and raw not in {"unknown", "mixed"}:
        return raw
    return ""


def _active_version(choices) -> str:
    for item in choices or ():
        value = getattr(item, "value", "") or ""
        if getattr(item, "active", False) and value:
            return value
    return ""


def _without_role_filters(query: dict, role: str) -> dict:
    """Смена роли сбрасывает цель чужой роли и пару версий. Город, сезон и даты остаются."""
    kept = {
        key: query[key]
        for key in ("event", "city", "season", "start", "end", "view", "channel")
        if query.get(key)
    }
    kept["role"] = role
    goal = query.get("goal") or ""
    if goal in _goal_codes(role):
        kept["goal"] = goal
    elif kept.get("view") in {"paths", "menu"}:
        kept["goal"] = _DEFAULT_GOAL.get(role, "registration")
    return kept


def open_product(
    conn,
    *,
    telegram_id: int,
    admin_ids,
    role: str | None,
    city: str | None,
    season: str | None,
    start: str | None,
    end: str | None,
    registry_event: str | None = None,
) -> ProductPage:
    """Проверить stats и team на том городе, который реально откроется, затем прочитать кадр."""
    city = _blank_city(city)
    if city is not None and not valid_city_code(city):
        raise ProductDenied()
    if not has_stats(conn, telegram_id, admin_ids):
        raise ProductDenied()
    try:
        unlocked = viewer_scope(conn, telegram_id, admin_ids, None)
        viewed = viewer_scope(conn, telegram_id, admin_ids, city)
    except PermissionError:
        raise ProductDenied() from None
    if city and viewed.city not in (None, city):
        raise ProductDenied()
    allowed = _allowed_cities(conn, telegram_id, admin_ids)
    if unlocked.city is not None:
        allowed = tuple(code for code in allowed if code == unlocked.city)
    if not allowed:
        raise ProductDenied()
    if city is None and unlocked.city is None:
        chosen = allowed if len(allowed) > 1 else allowed
        requested = None if len(allowed) > 1 else allowed[0]
    else:
        picked_city = city or unlocked.city or viewed.city
        if picked_city not in allowed:
            raise ProductDenied()
        chosen = (picked_city,)
        requested = picked_city
    check = ALL if len(chosen) != 1 else chosen[0]
    rights = resolve_capabilities(conn, telegram_id, admin_ids, city=check)
    if "stats" not in rights:
        raise ProductDenied()
    if role not in (None, "", *_ROLES):
        raise ProductQueryError("role")
    team = "team" in rights
    selected_role = "organizer" if role == "organizer" and team else "participant"
    event_code = analytics_event_code(conn)
    # При единственной площадке без выбора города участник не заполняет city.
    # Такие строки видит только зритель со статистикой по всему событию.
    include_unassigned = (
        unlocked.city is None and _single_site(conn, chosen)
        and "stats" in resolve_capabilities(conn, telegram_id, admin_ids, city=ALL)
        and (selected_role != "organizer" or "team" in resolve_capabilities(
            conn, telegram_id, admin_ids, city=ALL,
        ))
    )
    current, seasons = _seasons(
        conn, chosen, event_code, selected_role, include_unassigned=include_unassigned,
    )
    if season is None or season == "":
        picked = current if current else (seasons[0] if seasons else None)
    elif season not in seasons:
        raise ProductDenied()
    else:
        picked = season
    as_of = msk_now().date()
    period_end = _parse_day(end) or as_of
    period_start = _parse_day(start) or (period_end - timedelta(days=29))
    try:
        if period_start > period_end or period_end > as_of or (period_end - period_start).days >= MAX_DAYS:
            raise ProductQueryError("period")
    except OverflowError:
        raise ProductQueryError("period") from None
    try:
        scope = make_scope(
            viewer_cities=chosen,
            requested_city=requested if len(chosen) == 1 else requested,
            role=selected_role,
            season=picked,
            period_start=period_start,
            period_end=period_end,
            as_of=as_of,
            event_code=event_code,
            include_unassigned=include_unassigned,
        )
    except ScopeError:
        raise ProductDenied() from None
    frame = read_frame(conn, scope)
    report = summarize(frame, scope)
    access = staff_access(conn, telegram_id, ())
    bound = None
    if access.scoped and not access.superadmin:
        current_scope = access.current()
        bound = None if current_scope == ALL else current_scope
    query = {
        "role": selected_role,
        "city": scope.cities[0] if len(scope.cities) == 1 else "",
        "season": scope.season or "",
        "start": scope.period_start.isoformat(),
        "end": scope.period_end.isoformat(),
        "event": registry_event or "",
        "organizer": "1" if team else "",
        "collecting": "1" if (_collected_from(conn, frame.health) or _any_events(
            conn, event_code, chosen, include_unassigned=include_unassigned,
        )) else "",
    }
    city_rows = tuple(
        {"code": code, "label": _city_label(conn, code), "href": _href({**query, "city": code})}
        for code in allowed
    )
    return ProductPage(
        scope_role=scope.role,
        scope_cities=scope.cities,
        scope_season=scope.season,
        scope_event=scope.event_code,
        period_start=scope.period_start,
        period_end=scope.period_end,
        frame=frame,
        health=frame.health,
        raw=report,
        public=redact(report),
        query=query,
        cities=city_rows,
        seasons=seasons,
        current_season=current,
        collected_from=_collected_from(conn, frame.health),
        registry_event=registry_event,
        bound_city=bound if bound in scope.cities else None,
        scope=scope,
    )


def template_context(page: ProductPage, flags: dict, events: tuple[str, ...] = (), params=None) -> dict:
    query = {
        key: page.query.get(key) or ""
        for key in ("role", "city", "season", "start", "end", "event")
    }
    query.update(_public_filters(page.scope_role, params))
    incomplete = page.health.kind == "schema" or bool(page.health.gaps and page.health.kind != "missing")
    quiet = page.raw.empty or page.public.base == 0
    if page.health.kind == "missing" or "missing_tables" in page.health.gaps:
        state = "not_started"
    elif page.public.small:
        state = "small"
    elif incomplete:
        state = "incomplete"
    elif quiet and not page.query.get("collecting"):
        state = "not_started"
    elif quiet:
        state = "empty"
    else:
        state = "ready"
    analysis = dict(query)
    if analysis.get("view") in {"paths", "menu"} and not analysis.get("goal"):
        analysis["goal"] = _DEFAULT_GOAL.get(page.scope_role, "registration")
    view_name = query.get("view") or "audience"
    goal = query.get("goal") or (
        _DEFAULT_GOAL.get(page.scope_role, "registration") if view_name in {"paths", "menu"} else ""
    )
    channel = query.get("channel") or None
    helper_query = {key: query[key] for key in _LINK_KEYS if query.get(key)}
    if view_name in {"paths", "menu"}:
        helper_query["view"] = view_name
        helper_query["goal"] = goal
    paths = build_paths(page.frame, page.scope, goal, channel, helper_query) if view_name == "paths" else None
    menu_query = dict(helper_query)
    if view_name == "menu":
        menu_query["view"] = "menu"
        menu_query["goal"] = goal
        for slot in ("left", "right"):
            candidate = _requested_version(params, slot)
            if candidate:
                menu_query[slot] = candidate
            else:
                menu_query.pop(slot, None)
        menu_report = build_menu(page.frame, page.scope, goal, channel, menu_query)
        pair = {
            "left": _active_version(menu_report.left_choices),
            "right": _active_version(menu_report.right_choices),
        }
    else:
        menu_report = None
        pair = {"left": "", "right": ""}
    staying = {**query, **{key: value for key, value in pair.items() if value}}
    links = {
        "self": _href(staying if view_name == "menu" else query),
        "home": "/" + (f"?event={query['event']}" if query.get("event") else ""),
        "participant": _href(_without_role_filters(query, "participant")),
        "organizer": _href(_without_role_filters(query, "organizer")) if page.query.get("organizer") else "",
        "audience": _href({key: value for key, value in query.items() if key != "view"}),
        "paths": _href({key: value for key, value in {**analysis, "view": "paths"}.items() if key != "signal"}),
        "menu": _href({**analysis, "view": "menu", **{key: value for key, value in pair.items() if value}}),
        "all_cities": _href({**(staying if view_name == "menu" else query), "city": ""}),
    }
    season_links = tuple(
        {
            "value": season,
            "href": _href({**(staying if view_name == "menu" else query), "season": season}),
            "active": season == page.scope_season,
        }
        for season in page.seasons
    )
    current = page.registry_event or ""
    event_links = tuple(
        {"code": code, "label": code, "href": "/product?event=" + code, "active": code == current}
        for code in events
        if code and code == _event_token(code)
    )
    city_query = staying if view_name == "menu" else query
    cities = tuple(
        {**city, "href": _href({**city_query, "city": city["code"]})}
        for city in page.cities
    )
    goal_choices = tuple(
        {
            "code": code,
            "label": label,
            "href": _href({**analysis, "view": view_name if view_name != "audience" else "paths", "goal": code}),
            "active": code == goal,
        }
        for code, label in _goals(page.scope_role)
    )
    channel_choices = tuple(
        {
            "code": code,
            "label": label,
            "href": _href({**analysis, "view": view_name, "channel": code}),
            "active": (code == "" and channel is None) or code == channel,
        }
        for code, label in _CHANNEL_CHOICES
    )
    hidden_query = staying if view_name == "menu" else query
    hidden = tuple(
        (key, hidden_query[key])
        for key in ("event", "city", "role", "season", "view", "goal", "channel", "menu", "left", "right")
        if hidden_query.get(key)
    )
    view = SimpleNamespace(
        period_start=page.period_start,
        period_end=page.period_end,
        scope_role=page.scope_role,
        collected_from=page.collected_from,
        cities=cities,
        bound_city=page.bound_city,
    )
    return {
        "event_name": flags.get("event_name"),
        "event_code": page.registry_event,
        "page": view,
        "audience": page.public,
        "state": state,
        "incomplete": incomplete and state != "not_started",
        "links": links,
        "season_links": season_links,
        "event_links": event_links,
        "query": query,
        "hidden": hidden,
        "show_city_switcher": len(cities) > 1 and page.bound_city is None,
        "show_organizer": bool(page.query.get("organizer")),
        "method_version": page.raw.method_version,
        "view": view_name,
        "goal": goal,
        "channel": channel,
        "goal_choices": goal_choices,
        "channel_choices": channel_choices,
        "paths": paths,
        "menu_report": menu_report,
    }


def report_audience(conn, scope) -> Audience:
    """Совместимый прямой вызов. Страница идёт через `open_product`, не через эту обёртку."""
    return audience(conn, scope)
