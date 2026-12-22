"""Воронка и граф путей по одной цели. Кадр берётся из product_scope, без второго прохода по людям.

Порог малых групп здесь не применяется: у каждого узла, маршрута и версии есть число людей,
а интерфейс скрывает редкие клетки сам. Повторы транспорта и успех без старта не становятся попыткой.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from dashboard.product_scope import METHOD_VERSION, Frame, FrameRow, ReadScope, read_frame
from dashboard.timeutil import MOSCOW_TZ

_ROUTE_KEEP = 6
_MAX_STEPS = 12
_PARTICIPANT = frozenset({
    "registration", "receipt", "program_open", "chat_join", "task_submit", "checkin", "shop", "reward",
})
_ORGANIZER = frozenset({
    "participant_search", "application_view", "application_decision", "payment", "broadcast",
    "setting_change", "setting_save", "task_create", "task_assign", "export",
})
_SKIP = frozenset({
    "request_repeat", "message_delivery", "button_shown", "render", "hidden_screen",
    "background", "preview", "browser", "cookie", "membership",
})
_STEPS = frozenset({
    "start", "confirm", "program_menu", "render", "open", "cancel", "fail", "submit",
    "membership", "save", "search", "decision", "export",
})
_START_ENTRY = frozenset({"button", "command", "text_menu"})
_COLLAPSED = "collapsed"
_PRESS = frozenset({"button", "text_menu"})
_PRESS_BUTTONS = frozenset({
    "application_card", "approve", "back", "buttons_shown", "checkin_test", "export_open",
    "lookup", "menu_item", "miniapp_offer", "payment_confirm", "payment_skip", "receipt_file",
    "settings_direct", "settings_menu", "settings_search", "shop_open", "shop_take", "start",
    "task_audience", "task_submit", "vk_link", "vk_start", "nav_hub", "nav_program", "nav_tasks",
    "nav_shop", "nav_profile", "nav_form", "nav_settings", "nav_applications", "nav_review",
    "nav_admin_tasks", "nav_scanner", "nav_contacts", "nav_faq", "nav_coins", "save_setting",
    "submit_task", "open_program",
})
_TAP = timedelta(seconds=5)
SIGNAL_CODES = frozenset({"back", "double_tap", "refusal", "error", "expiry", "loop"})


def _window(goal: str) -> timedelta:
    if goal in _ORGANIZER:
        return timedelta(minutes=30)
    if goal in _PARTICIPANT:
        return timedelta(days=7)
    return timedelta(days=7)


def _when(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def _intent(row: FrameRow) -> bool:
    # accepted_step + started — доверенное намерение, в том числе шаг decision.
    if row.entry_type == "accepted_step" and row.outcome == "started":
        return True
    if row.outcome not in {"started", "stepped"}:
        return False
    if row.entry_type == "accepted_step":
        return row.step in {None, "start"}
    return row.entry_type in _START_ENTRY


def _is_success(row: FrameRow) -> bool:
    """Успех сервера и принятый шаг программы или VK с исходом succeeded."""
    if row.outcome != "succeeded":
        return False
    return row.entry_type in {"server_result", "accepted_step"}


def _action(row: FrameRow) -> str:
    if row.outcome == "unknown":
        return "gap"
    # Явная кнопка информативнее общего шага submit. Стабильные имена этапов сохраняются.
    if row.button and row.step in {None, "submit"}:
        return row.button
    if row.step and row.step not in _STEPS:
        return "unknown"
    return row.step or row.button or row.entry_type


def _clip(actions: tuple[str, ...], channels: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Срез только для показа. Успех остаётся последним кадром, длинный путь помечен collapsed."""
    if len(actions) <= _MAX_STEPS:
        return actions, channels
    head = _MAX_STEPS - 2
    return (
        actions[:head] + (_COLLAPSED,) + actions[-1:],
        channels[:head] + (channels[head],) + channels[-1:],
    )


@dataclass(frozen=True)
class Node:
    position: int
    channel: str
    action: str
    attempts: int
    people: int

    @property
    def key(self) -> str:
        return f"{self.position}|{self.channel}|{self.action}"


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    attempts: int
    people: int


@dataclass(frozen=True)
class Route:
    actions: tuple[str, ...]
    channels: tuple[str, ...]
    attempts: int
    people: int
    status: str = "unknown"


@dataclass(frozen=True)
class VersionCohort:
    version: str
    attempts: int
    people: int
    conversion_num: int | None
    conversion_den: int | None
    median_steps: float | None
    median_seconds: int | None
    eligible_people: int = 0
    converted_people: int = 0
    nonconverted_people: int = 0


@dataclass(frozen=True)
class Funnel:
    goal: str
    role: str
    period_days: int
    method_version: str
    attempts: int
    people: int
    succeeded: int
    open: int
    cancelled: int
    expired: int
    unknown: int
    late: int
    orphan_successes: int
    loops: int
    conversion_num: int | None
    conversion_den: int | None
    median_steps: float | None
    median_seconds: int | None
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]
    routes: tuple[Route, ...]
    other_attempts: int
    other_people: int
    expired_people: int
    loop_people: int
    gaps: tuple[str, ...]
    versions: tuple[VersionCohort, ...]
    eligible_people: int = 0
    converted_people: int = 0
    orphan_people: int = 0
    start_channel: str | None = None
    succeeded_people: int = 0
    open_people: int = 0
    cancelled_people: int = 0
    unknown_people: int = 0
    late_people: int = 0
    nonconverted_people: int = 0


@dataclass(frozen=True)
class _Scan:
    """Один проход _walk на группу. tries — все реальные попытки, включая незрелые.

    residue — строки периода без старта и без сиротского успеха. Их нет в воронке,
    но одиночный сбой в канале остаётся сигналом.
    """

    tries: tuple[_Try, ...]
    orphans: int
    orphan_people: int
    residue: tuple[tuple[FrameRow, ...], ...]


@dataclass
class _Try:
    person: int
    rows: list[FrameRow]
    status: str
    steps: int | None
    seconds: int | None
    version: str
    actions: tuple[str, ...]
    channels: tuple[str, ...]
    loop: bool
    mature: bool


def _loop(channels: list[str], actions: list[str]) -> bool:
    """Повтор того же шага — не цикл. Возврат к паре (канал, действие) после другого шага — цикл.

    Считаются только переходы между соседними разными парами, один проход.
    """
    seen: set[tuple[str, str]] = set()
    previous: tuple[str, str] | None = None
    for step in zip(channels, actions):
        if step == previous:
            continue
        if previous is not None:
            if step in seen:
                return True
            seen.add(previous)
        previous = step
    return False


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2


def _walk(group: list[FrameRow], cutoff: datetime, goal: str, gaps: tuple[str, ...]) -> _Try | None:
    first = next((index for index, row in enumerate(group) if _intent(row)), None)
    if first is None:
        return None
    rows: list[FrameRow] = []
    success = None
    for row in group[first:]:
        if row.entry_type in _SKIP or row.outcome == "already_processed":
            continue
        rows.append(row)
        if _action(row) == "gap":
            break
        if _is_success(row):
            success = row
            break
    if not rows:
        return None
    start = _when(rows[0].occurred_at)
    limit = start + _window(goal)
    mature = limit <= cutoff
    actions = []
    channels = []
    for row in rows:
        actions.append(_action(row))
        channels.append(row.channel)
        if _action(row) == "gap":
            break
    status = "expired"
    seconds = None
    step_count = None
    if any(_action(row) == "gap" or row.outcome == "unknown" for row in rows):
        status = "unknown"
    elif success is not None and _when(success.occurred_at) <= limit:
        status = "succeeded"
        seconds = int((_when(success.occurred_at) - start).total_seconds())
        step_count = rows.index(success) + 1
    elif success is not None:
        status = "late"
        seconds = int((_when(success.occurred_at) - start).total_seconds())
        step_count = rows.index(success) + 1
    elif any(row.outcome in {"cancelled", "denied"} for row in rows):
        status = "cancelled"
    elif not mature:
        status = "open"
    elif gaps:
        status = "unknown"
    loop = _loop(channels, actions)
    versions = {row.ui_version or "unknown" for row in rows}
    version = rows[0].ui_version or "unknown"
    if len(versions) > 1:
        version = "mixed"
    return _Try(
        rows[0].person, rows, status, step_count, seconds, version,
        tuple(actions), tuple(channels), loop, mature,
    )


def _rates(bucket: list[_Try], gaps: tuple[str, ...]) -> tuple[list[_Try], list[_Try], list[_Try]]:
    """Дыра наблюдения снимает всю конверсию. Статус и срок успеха не переписываются."""
    eligible = [
        item for item in bucket
        if item.mature and item.status not in {"open", "unknown"}
    ]
    successes = [item for item in bucket if item.mature and item.status == "succeeded"]
    if gaps:
        return [], [], successes
    return eligible, successes, successes


def _people_split(eligible: list[_Try], successes: list[_Try]) -> tuple[int, int, int]:
    eligible_ids = {item.person for item in eligible}
    converted_ids = {item.person for item in successes}
    return len(eligible_ids), len(converted_ids), len(eligible_ids - converted_ids)


def _cohorts(tries: list[_Try], gaps: tuple[str, ...]) -> tuple[VersionCohort, ...]:
    grouped: dict[str, list[_Try]] = defaultdict(list)
    for item in tries:
        grouped[item.version].append(item)
    out = []
    for version in sorted(grouped):
        bucket = grouped[version]
        eligible, successes, timed = _rates(bucket, gaps)
        den = len(eligible) or None
        eligible_people, converted_people, nonconverted_people = _people_split(eligible, successes)
        out.append(VersionCohort(
            version=version,
            attempts=len(bucket),
            people=len({item.person for item in bucket}),
            conversion_num=None if den is None else len(successes),
            conversion_den=den,
            median_steps=_median([item.steps for item in timed if item.steps is not None]),
            median_seconds=None if not timed else int(_median([item.seconds or 0 for item in timed]) or 0),
            eligible_people=eligible_people,
            converted_people=converted_people,
            nonconverted_people=nonconverted_people,
        ))
    return tuple(out)


def friction_flags(rows: list[FrameRow] | tuple[FrameRow, ...]) -> frozenset[str]:
    """Сигналы одной попытки или остатка. Канал строки не отсекает шаг после старта."""
    flags: set[str] = set()
    kept = sorted(
        (row for row in rows if row.entry_type in _PRESS and row.button in _PRESS_BUTTONS),
        key=lambda row: (row.occurred_at, row.seq),
    )
    for row in rows:
        if row.outcome in {"cancelled", "denied"}:
            flags.add("refusal")
        if row.button == "back" or row.step == "cancel":
            flags.add("back")
        if row.outcome == "failed":
            flags.add("error")
    for earlier, later in zip(kept, kept[1:]):
        if earlier.seq == later.seq or earlier.button != later.button:
            continue
        if earlier.entry_type == "request_repeat" or later.entry_type == "request_repeat":
            continue
        if earlier.outcome == "already_processed" or later.outcome == "already_processed":
            continue
        delta = _when(later.occurred_at) - _when(earlier.occurred_at)
        if timedelta(0) <= delta <= _TAP:
            flags.add("double_tap")
    return frozenset(flags)


def matches_signal(item: _Try, code: str) -> bool:
    """Попытка входит в срез сигнала. Чужой код не совпадает ни с чем."""
    if code not in SIGNAL_CODES:
        return False
    if code == "expiry":
        return item.status == "expired"
    if code == "loop":
        return item.loop
    return code in friction_flags(item.rows)


def collect_attempts(frame: Frame, scope: ReadScope, goal: str, start_channel: str | None = None) -> _Scan:
    """Те же попытки, что у воронки, одним _walk на группу."""
    if frame.health.blocked:
        return _Scan((), 0, 0, ())
    gaps = frame.health.gaps
    cutoff = datetime.combine(scope.period_end + timedelta(days=1), time.min, tzinfo=MOSCOW_TZ)
    grouped: dict[tuple[int, str], list[FrameRow]] = defaultdict(list)
    for row in frame.rows:
        if row.goal != goal or row.outside not in {None, "vk"}:
            continue
        group_key = (row.person, row.flow_id or f"#{row.seq}")
        if row.on > scope.period_end and group_key not in grouped:
            continue
        grouped[group_key].append(row)
    tries: list[_Try] = []
    orphans = 0
    orphan_people: set[int] = set()
    residue: list[tuple[FrameRow, ...]] = []
    for rows in grouped.values():
        # Старт в lookback — продолжающаяся когорта, не новая попытка этого периода.
        if any(_intent(row) and row.on < scope.period_start for row in rows):
            continue
        if rows[0].on < scope.period_start or rows[0].on > scope.period_end:
            if not any(_intent(row) and scope.period_start <= row.on <= scope.period_end for row in rows):
                continue
        walked = _walk(rows, cutoff, goal, gaps)
        if walked is None:
            period_rows = [row for row in rows if scope.period_start <= row.on <= scope.period_end]
            if any(_is_success(row) for row in period_rows):
                orphans += 1
                orphan_people.add(period_rows[0].person)
                continue
            kept = tuple(
                row for row in period_rows
                if start_channel is None or row.channel == start_channel
            )
            if kept:
                residue.append(kept)
            continue
        if start_channel is not None and walked.channels and walked.channels[0] != start_channel:
            continue
        if walked.rows[0].on < scope.period_start or walked.rows[0].on > scope.period_end:
            continue
        tries.append(walked)
    return _Scan(tuple(tries), orphans, len(orphan_people), tuple(residue))


def pack_attempts(
    frame: Frame,
    scope: ReadScope,
    goal: str,
    start_channel: str | None,
    tries: tuple[_Try, ...] | list[_Try],
    orphans: int,
    orphan_people: int,
) -> Funnel:
    """Собрать воронку из уже пройденных попыток. Второй раз кадр не читается."""
    days = (scope.period_end - scope.period_start).days + 1
    gaps = frame.health.gaps
    if frame.health.blocked:
        return _empty(goal, scope.role, days, gaps or ("missing_tables",), start_channel)
    return _pack(goal, scope.role, days, list(tries), orphans, orphan_people, gaps, start_channel)


def funnel_frame(frame: Frame, scope: ReadScope, goal: str, start_channel: str | None = None) -> Funnel:
    """Собрать попытки уже прочитанного кадра. Повторный вызов не читает базу."""
    days = (scope.period_end - scope.period_start).days + 1
    if frame.health.blocked:
        return _empty(goal, scope.role, days, frame.health.gaps or ("missing_tables",), start_channel)
    scan = collect_attempts(frame, scope, goal, start_channel)
    return pack_attempts(frame, scope, goal, start_channel, scan.tries, scan.orphans, scan.orphan_people)


def _empty(goal: str, role: str, days: int, gaps: tuple[str, ...], start_channel: str | None = None) -> Funnel:
    return Funnel(
        goal=goal, role=role, period_days=days, method_version=METHOD_VERSION,
        attempts=0, people=0, succeeded=0, open=0, cancelled=0, expired=0, unknown=0, late=0,
        orphan_successes=0, loops=0, conversion_num=None, conversion_den=None,
        median_steps=None, median_seconds=None, nodes=(), edges=(), routes=(),
        other_attempts=0, other_people=0, expired_people=0, loop_people=0,
        gaps=tuple(gaps), versions=(), start_channel=start_channel,
    )


def _people(tries: list[_Try], status: str) -> int:
    return len({item.person for item in tries if item.status == status})


def _pack(
    goal: str,
    role: str,
    days: int,
    tries: list[_Try],
    orphans: int,
    orphan_people: int,
    gaps: tuple[str, ...],
    start_channel: str | None,
) -> Funnel:
    node_attempts: dict[tuple[int, str, str], int] = defaultdict(int)
    node_people: dict[tuple[int, str, str], set[int]] = defaultdict(set)
    edge_attempts: dict[tuple[str, str], int] = defaultdict(int)
    edge_people: dict[tuple[str, str], set[int]] = defaultdict(set)
    route_attempts: dict[tuple[tuple[str, ...], tuple[str, ...]], int] = defaultdict(int)
    route_people: dict[tuple[tuple[str, ...], tuple[str, ...]], set[int]] = defaultdict(set)
    route_status: dict[tuple[tuple[str, ...], tuple[str, ...]], set[str]] = defaultdict(set)
    missing = bool(gaps)
    for item in tries:
        actions, channels = _clip(item.actions, item.channels)
        previous = None
        for position, (channel, action) in enumerate(zip(channels, actions)):
            key = (position, channel, action)
            node_attempts[key] += 1
            node_people[key].add(item.person)
            current = f"{position}|{channel}|{action}"
            # Пробел и неполное хранилище не соединяют соседние кадры ложным ребром.
            if previous is not None and action != "gap" and not missing:
                edge_attempts[(previous, current)] += 1
                edge_people[(previous, current)].add(item.person)
            previous = None if action == "gap" or missing else current
        signature = (actions, channels)
        route_attempts[signature] += 1
        route_people[signature].add(item.person)
        route_status[signature].add(item.status)
    ranked = sorted(route_attempts, key=lambda item: (-route_attempts[item], item[0], item[1]))
    kept, folded = ranked[:_ROUTE_KEEP], ranked[_ROUTE_KEEP:]
    routes = tuple(
        Route(
            actions, channels, route_attempts[(actions, channels)], len(route_people[(actions, channels)]),
            status=next(iter(route_status[(actions, channels)]))
            if len(route_status[(actions, channels)]) == 1 else "mixed",
        )
        for actions, channels in kept
    )
    other_people: set[int] = set()
    other_attempts = 0
    for key in folded:
        other_attempts += route_attempts[key]
        other_people |= route_people[key]
    nodes = tuple(
        Node(position, channel, action, node_attempts[key], len(node_people[key]))
        for key in sorted(node_attempts)
        for position, channel, action in (key,)
    )
    edges = tuple(
        Edge(source, target, edge_attempts[key], len(edge_people[key]))
        for key in sorted(edge_attempts)
        for source, target in (key,)
    )
    # Незрелое окно и любая дыра наблюдения не входят в конверсию.
    # Успех и отмена остаются в своих статусах; знаменатель при дыре — неизвестен.
    eligible, successes, timed = _rates(tries, gaps)
    den = len(eligible) or None
    eligible_people, converted_people, nonconverted_people = _people_split(eligible, successes)
    return Funnel(
        goal=goal,
        role=role,
        period_days=days,
        method_version=METHOD_VERSION,
        attempts=len(tries),
        people=len({item.person for item in tries}),
        succeeded=sum(item.status == "succeeded" for item in tries),
        open=sum(item.status == "open" for item in tries),
        cancelled=sum(item.status == "cancelled" for item in tries),
        expired=sum(item.status == "expired" for item in tries),
        unknown=sum(item.status == "unknown" for item in tries),
        late=sum(item.status == "late" for item in tries),
        orphan_successes=orphans,
        loops=sum(item.loop for item in tries),
        conversion_num=None if den is None else len(successes),
        conversion_den=den,
        median_steps=_median([item.steps for item in timed if item.steps is not None]),
        median_seconds=None if not timed else int(_median([float(item.seconds or 0) for item in timed]) or 0),
        nodes=nodes,
        edges=edges,
        routes=routes,
        other_attempts=other_attempts,
        other_people=len(other_people),
        expired_people=len({item.person for item in tries if item.status == "expired"}),
        loop_people=len({item.person for item in tries if item.loop}),
        gaps=tuple(gaps),
        versions=_cohorts(tries, gaps),
        eligible_people=eligible_people,
        converted_people=converted_people,
        orphan_people=orphan_people,
        start_channel=start_channel,
        succeeded_people=_people(tries, "succeeded"),
        open_people=_people(tries, "open"),
        cancelled_people=_people(tries, "cancelled"),
        unknown_people=_people(tries, "unknown"),
        late_people=_people(tries, "late"),
        nonconverted_people=nonconverted_people,
    )


def funnel(conn, scope: ReadScope, goal: str, start_channel: str | None = None) -> Funnel:
    return funnel_frame(read_frame(conn, scope), scope, goal, start_channel)
