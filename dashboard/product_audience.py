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
    vk = buckets["vk"]
    cookie_bucket = buckets["cookie"]
    telegram = buckets["telegram"]
    miniapp = buckets["miniapp"]

    def note(screen, person, acted: bool, reached: bool) -> None:
        if not screen:
            return
        groups = sections.get(screen)
        if groups is None:
            groups = (set(), set(), set())
            sections[screen] = groups
        groups[0].add(person)
        if acted:
            groups[1].add(person)
        if reached:
            groups[2].add(person)

    for row in frame.rows:
        # Индексы FrameRow: без атрибутов на горячем проходе.
        on = row[8]
        person = row[1]
        in_period = start <= on <= end
        useful_row = row[12]
        if useful_row and on < start:
            # Полезное действие до периода нужно скользящим окнам и возврату, не базе периода.
            prior = useful_days.get(person)
            if prior is None:
                useful_days[person] = [(on, row[2], row[0])]
            else:
                prior.append((on, row[2], row[0]))
        outside = row[13]
        if outside == "vk" and in_period:
            vk.add(person)
            continue
        if outside == "cookie" and in_period:
            cookie_bucket.add(person)
            continue
        if outside:
            continue
        if row[10] and in_period:
            chat.add(person)
            telegram.add(person)
        if row[11] and in_period:
            visit = row[2]
            if visit in seen_opens:
                continue
            seen_opens.add(visit)
            opened.add(person)
            miniapp.add(person)
            open_counts[person] = open_counts.get(person, 0) + 1
            new_opens += 1
            visits.add(visit)
            visit_people.add(person)
            note(row[5], person, False, False)
        elif useful_row and in_period:
            visit = row[2]
            useful.add(person)
            opened.add(person)
            miniapp.add(person)
            visits.add(visit)
            visit_people.add(person)
            recorded = useful_days.get(person)
            if recorded is None:
                useful_days[person] = [(on, visit, row[0])]
            else:
                recorded.append((on, visit, row[0]))
            reached = row[7] == "succeeded"
            if reached:
                goal_people.add(person)
            note(row[5], person, True, reached)
        elif (
            in_period
            and not useful_row
            and row[3] == "miniapp"
            and row[6] not in _STAFF_GOALS
            and (
                (row[4] == "server_result" and row[7] == "succeeded")
                or (row[4] == "accepted_step" and row[7] in _LOST_ACCEPT)
            )
        ):
            lost.add(person)
        elif in_period and row[3] == "miniapp" and row[4] in {"render", "button"}:
            note(row[5], person, False, False)

    base = chat | opened
    repeat_opens = sum(count - 1 for count in open_counts.values() if count > 1)
    repeat_open_people = sum(1 for count in open_counts.values() if count > 1)
    returns_num, returns_den, immature = _returns(
        useful_days, start, end, as_of, frame.health.bounds,
    )
    window_1 = (as_of, as_of)
    window_7 = (as_of - timedelta(days=6), as_of)
    window_30 = (as_of - timedelta(days=29), as_of)
    daily, sliding, by_day = _activity(useful_days, start, end)
    trend = tuple(
        TrendPoint(day=day, active=daily[day], sliding_7=sliding[day])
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
        active_1=daily[as_of],
        active_7=sliding[as_of],
        active_30=_span(by_day, *window_30),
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


def _days(start: date, end: date):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


def _activity(useful_days, start: date, end: date):
    """День -> люди. Скользящие 7 суток — один проход счётчиком, не люди×дни."""
    by_day: dict[date, set[int]] = {}
    for person, items in useful_days.items():
        for day, _visit, _seq in items:
            found = by_day.get(day)
            if found is None:
                by_day[day] = {person}
            else:
                found.add(person)
    counts: dict[int, int] = {}
    active_n = 0
    daily: dict[date, int] = {}
    sliding: dict[date, int] = {}
    day = start - timedelta(days=6)
    week = timedelta(days=7)
    step = timedelta(days=1)
    while day <= end:
        people = by_day.get(day)
        if people:
            for person in people:
                previous = counts.get(person, 0) + 1
                counts[person] = previous
                if previous == 1:
                    active_n += 1
        # Прогрев с start-6. День выпадает из окна только если его уже прибавили:
        # это day > start (тогда day-7 >= start-6). Нельзя снимать через .get:
        # тот же человек может быть в окне более поздним днём и в старом дне,
        # который в окно не входил.
        if day > start:
            expired = by_day.get(day - week)
            if expired:
                for person in expired:
                    previous = counts[person] - 1
                    if previous == 0:
                        del counts[person]
                        active_n -= 1
                    else:
                        counts[person] = previous
        if day >= start:
            daily[day] = 0 if people is None else len(people)
            sliding[day] = active_n
        day += step
    return daily, sliding, by_day


def _span(by_day: dict[date, set[int]], start: date, end: date) -> int:
    if start > end:
        return 0
    acc: set[int] = set()
    day = start
    step = timedelta(days=1)
    while day <= end:
        people = by_day.get(day)
        if people:
            acc.update(people)
        day += step
    return len(acc)


def _bound_overlaps(bound, start: str, end: str) -> bool:
    if bound.end is not None and bound.end <= start:
        return False
    if bound.start is not None and bound.start >= end:
        return False
    return True


def _follow_up_dirty(bounds, first_day: date) -> bool:
    """Семь суток после первого полезного дня. Сам день якоря уже наблюдался."""
    if not bounds:
        return False
    follow_start = utc_bound(first_day + timedelta(days=1))
    follow_end = utc_bound(first_day + timedelta(days=8))
    return any(_bound_overlaps(bound, follow_start, follow_end) for bound in bounds)


def _returns(useful_days, start: date, end: date, as_of: date, bounds) -> tuple[int, int, int]:
    numerator = 0
    denominator = 0
    immature = 0
    # Один и тот же день когорты делит ответ о дыре. Пустые границы не смотрим вовсе.
    dirty_of: dict[date, bool] = {}
    check_bounds = bool(bounds)
    week = timedelta(days=7)
    for items in useful_days.values():
        first_day = None
        first_visit = 0
        first_seq = 0
        for day, visit, seq in items:
            if start <= day <= end and (
                first_day is None or (day, seq) < (first_day, first_seq)
            ):
                first_day = day
                first_visit = visit
                first_seq = seq
        if first_day is None:
            continue
        came_back = False
        for day, visit, _seq in items:
            if (
                day <= as_of
                and visit != first_visit
                and 1 <= (day - first_day).days <= 7
            ):
                came_back = True
                break
        if first_day + week > as_of:
            immature += 1
            continue
        if check_bounds:
            dirty = dirty_of.get(first_day)
            if dirty is None:
                dirty = _follow_up_dirty(bounds, first_day)
                dirty_of[first_day] = dirty
            if dirty:
                continue
        denominator += 1
        if came_back:
            numerator += 1
    return numerator, denominator, immature
