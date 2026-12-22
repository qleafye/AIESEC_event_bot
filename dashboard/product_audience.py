"""Сводка охвата Mini App по кадру `product_scope.read_frame`.

Планы 66-06 и 66-07 берут тот же `read_frame`: порядок `occurred_at`, затем `seq`,
человек и визит — целые номера этой выборки. Идентификаторы в сводку не попадают.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from dashboard.product_scope import METHOD_VERSION, Frame, ReadScope, read_frame, utc_bound


@dataclass(frozen=True)
class Ratio:
    num: int
    den: int | None


@dataclass(frozen=True)
class TrendPoint:
    day: date
    active: int
    sliding_7: int


@dataclass(frozen=True)
class ChannelCount:
    channel: str
    people: int
    in_base: bool


@dataclass(frozen=True)
class SectionCount:
    screen: str
    visitors: int
    acted: int
    reached: int


@dataclass(frozen=True)
class Audience:
    base: int
    reach: Ratio
    action_of_base: Ratio
    action_of_openers: Ratio
    visits: int
    visit_people: int
    chat_only: int
    app_only: int
    both: int
    open_without_action: int
    returns: Ratio
    return_immature: int
    repeat_opens: int
    new_opens: int
    lost_opens: int
    active_1: int
    active_7: int
    active_30: int
    window_1: tuple[date, date]
    window_7: tuple[date, date]
    window_30: tuple[date, date]
    trend: tuple[TrendPoint, ...]
    channels: tuple[ChannelCount, ...]
    sections: tuple[SectionCount, ...]
    method_version: str
    complete: bool
    gaps: tuple[str, ...]
    empty: bool
    repeat_open_people: int = 0
    goal_people: int = 0


def audience(conn, scope: ReadScope) -> Audience:
    frame = read_frame(conn, scope)
    return summarize(frame, scope)


_STAFF_GOALS = frozenset({"checkin", "reward"})
_LOST_ACCEPT = frozenset({"started", "stepped", "succeeded"})


def _lost_action(row) -> bool:
    if row.channel != "miniapp" or row.useful or row.goal in _STAFF_GOALS:
        return False
    if row.entry_type == "server_result":
        return row.outcome == "succeeded"
    return row.entry_type == "accepted_step" and row.outcome in _LOST_ACCEPT


def summarize(frame: Frame, scope: ReadScope) -> Audience:
    # Окна метрик стоят на выбранном конце периода, а не на более позднем «сегодня».
    start, end = scope.period_start, scope.period_end
    as_of = end
    chat: set[int] = set()
    opened: set[int] = set()
    useful: set[int] = set()
    lost: set[int] = set()
    open_counts: dict[int, int] = {}
    goal_people: set[int] = set()
    seen_opens: set[int] = set()
    new_opens = 0
    visits: set[int] = set()
    visit_people: set[int] = set()
    useful_days: dict[int, list[tuple[date, int, int]]] = {}
    sections: dict[str, tuple[set[int], set[int], set[int]]] = {}
    buckets = {name: set() for name in ("telegram", "miniapp", "vk", "cookie")}

    for row in frame.rows:
        in_period = start <= row.on <= end
        if row.outside == "vk" and in_period:
            buckets["vk"].add(row.person)
            continue
        if row.outside == "cookie" and in_period:
            buckets["cookie"].add(row.person)
            continue
        if row.outside:
            continue
        if row.chat and in_period:
            chat.add(row.person)
            buckets["telegram"].add(row.person)
        if row.opened and in_period:
            if row.visit in seen_opens:
                continue
            seen_opens.add(row.visit)
            opened.add(row.person)
            buckets["miniapp"].add(row.person)
            open_counts[row.person] = open_counts.get(row.person, 0) + 1
            new_opens += 1
            visits.add(row.visit)
            visit_people.add(row.person)
            _section(sections, row.screen, row.person, acted=False, reached=False)
        elif row.useful and in_period:
            useful.add(row.person)
            opened.add(row.person)
            buckets["miniapp"].add(row.person)
            visits.add(row.visit)
            visit_people.add(row.person)
            useful_days.setdefault(row.person, []).append((row.on, row.visit, row.seq))
            reached = row.outcome == "succeeded"
            if reached:
                goal_people.add(row.person)
            _section(sections, row.screen, row.person, acted=True, reached=reached)
        elif in_period and _lost_action(row):
            lost.add(row.person)
        elif row.channel == "miniapp" and row.entry_type in {"render", "button"} and in_period:
            _section(sections, row.screen, row.person, acted=False, reached=False)

    # Полезное действие до периода нужно скользящим окнам и возврату, не базе периода.
    extra: dict[int, list[tuple[date, int, int]]] = {}
    for row in frame.rows:
        if row.useful and row.on < start:
            extra.setdefault(row.person, []).append((row.on, row.visit, row.seq))
    for person, items in extra.items():
        useful_days.setdefault(person, []).extend(items)

    base = chat | opened
    repeat_opens = sum(count - 1 for count in open_counts.values() if count > 1)
    repeat_open_people = sum(1 for count in open_counts.values() if count > 1)
    returns_num, returns_den, immature = _returns(
        useful_days, start, end, as_of, frame.health.bounds,
    )
    window_1 = (as_of, as_of)
    window_7 = (as_of - timedelta(days=6), as_of)
    window_30 = (as_of - timedelta(days=29), as_of)
    active = _active_lookup(useful_days)
    trend = tuple(
        TrendPoint(
            day=day,
            active=active(day, day),
            sliding_7=active(day - timedelta(days=6), day),
        )
        for day in _days(start, end)
    )
    empty = frame.health.kind in {"missing", "empty"} or not base
    den = None if not base or frame.health.kind == "missing" else len(base)
    opener_den = None if not opened or frame.health.kind == "missing" else len(opened)
    return_den = None if returns_den == 0 or frame.health.kind == "missing" else returns_den
    return Audience(
        base=0 if den is None else len(base),
        reach=Ratio(0 if den is None else len(opened), den),
        action_of_base=Ratio(0 if den is None else len(useful), den),
        action_of_openers=Ratio(0 if opener_den is None else len(useful), opener_den),
        visits=len(visits),
        visit_people=len(visit_people),
        chat_only=len(chat - opened),
        app_only=len(opened - chat),
        both=len(chat & opened),
        open_without_action=len(opened - useful),
        returns=Ratio(0 if return_den is None else returns_num, return_den),
        return_immature=immature,
        repeat_opens=repeat_opens,
        new_opens=new_opens,
        lost_opens=len(lost),
        active_1=active(*window_1),
        active_7=active(*window_7),
        active_30=active(*window_30),
        window_1=window_1,
        window_7=window_7,
        window_30=window_30,
        trend=trend,
        channels=tuple(
            ChannelCount(name, len(people), name in {"telegram", "miniapp"})
            for name, people in buckets.items()
        ),
        sections=tuple(
            SectionCount(screen, len(groups[0]), len(groups[1]), len(groups[2]))
            for screen, groups in sorted(sections.items())
        ),
        method_version=METHOD_VERSION,
        complete=not frame.health.gaps and frame.health.kind != "missing",
        gaps=frame.health.gaps,
        empty=empty and frame.health.kind != "ready",
        repeat_open_people=repeat_open_people,
        goal_people=len(goal_people),
    )


def _section(store, screen, person, *, acted: bool, reached: bool) -> None:
    if not screen:
        return
    visitors, actors, goals = store.setdefault(screen, (set(), set(), set()))
    visitors.add(person)
    if acted:
        actors.add(person)
    if reached:
        goals.add(person)


def _days(start: date, end: date):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


def _active_lookup(useful_days):
    by_person = {person: {item[0] for item in items} for person, items in useful_days.items()}

    def active(start: date, end: date) -> int:
        return sum(1 for days in by_person.values() if any(start <= day <= end for day in days))

    return active


def _bound_overlaps(bound, start: str, end: str) -> bool:
    if bound.end is not None and bound.end <= start:
        return False
    if bound.start is not None and bound.start >= end:
        return False
    return True


def _follow_up_dirty(bounds, first_day: date) -> bool:
    """Семь суток после первого полезного дня. Сам день якоря уже наблюдался."""
    follow_start = utc_bound(first_day + timedelta(days=1))
    follow_end = utc_bound(first_day + timedelta(days=8))
    return any(_bound_overlaps(bound, follow_start, follow_end) for bound in bounds)


def _returns(useful_days, start: date, end: date, as_of: date, bounds) -> tuple[int, int, int]:
    numerator = 0
    denominator = 0
    immature = 0
    for items in useful_days.values():
        ordered = sorted(items, key=lambda item: (item[0], item[2]))
        in_period = [item for item in ordered if start <= item[0] <= end]
        if not in_period:
            continue
        first_day, first_visit, _seq = in_period[0]
        came_back = any(
            visit != first_visit and 1 <= (day - first_day).days <= 7
            for day, visit, _seq in ordered
            if day <= as_of
        )
        if first_day + timedelta(days=7) > as_of:
            immature += 1
            continue
        # Календарная зрелость не доказывает семь чистых суток наблюдения.
        if _follow_up_dirty(bounds, first_day):
            continue
        denominator += 1
        if came_back:
            numerator += 1
    return numerator, denominator, immature
