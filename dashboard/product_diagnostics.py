"""Кнопки, показы, сигналы трения и разница версий одной стартовой витрины.

Физическое нажатие — только `button` и `text_menu` внутри выбранного периода.
`accepted_step`, доставка и повтор сети не нажатия. Показ (`button_shown`) — отдельный
знаменатель, в том числе без цели. Ноль показов пишется, когда витрина уже доказана
событием показа. Порог k остаётся на границе интерфейса: здесь только числа людей.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

from dashboard.product_paths import Funnel, VersionCohort, _when, funnel_frame
from dashboard.product_scope import Frame, FrameRow, ReadScope, read_frame

_BUTTONS = frozenset({
    "application_card", "approve", "back", "buttons_shown", "checkin_test", "export_open",
    "lookup", "menu_item", "miniapp_offer", "payment_confirm", "payment_skip", "receipt_file",
    "settings_direct", "settings_menu", "settings_search", "shop_open", "shop_take", "start",
    "task_audience", "task_submit", "vk_link", "vk_start", "nav_hub", "nav_program", "nav_tasks",
    "nav_shop", "nav_profile", "nav_form", "nav_settings", "nav_applications", "nav_review",
    "nav_admin_tasks", "nav_scanner", "nav_contacts", "nav_faq", "nav_coins", "save_setting",
    "submit_task", "open_program",
})
_PRESS = frozenset({"button", "text_menu"})
_TAP = timedelta(seconds=5)
_BROKEN_VERSION = frozenset({"unknown", "mixed"})


@dataclass(frozen=True)
class ButtonUse:
    code: str
    version: str
    presses: int
    people: int


@dataclass(frozen=True)
class Exposure:
    """Показы одной кнопки на экране, канале и версии. people — разные люди для порога k."""

    code: str
    screen: str
    channel: str
    version: str
    shown: int
    people: int


@dataclass(frozen=True)
class Signal:
    code: str
    attempts: int
    base: int
    people: int


@dataclass(frozen=True)
class Diagnosis:
    goal: str
    role: str
    period_days: int
    method_version: str
    attempts: int
    people: int
    buttons: tuple[ButtonUse, ...]
    signals: tuple[Signal, ...]
    parallel_cards: int
    parallel_people: int
    gaps: tuple[str, ...]
    exposures: tuple[Exposure, ...] = ()
    channel: str | None = None

    def button(self, code: str, version: str | None = None) -> ButtonUse | None:
        hits = [item for item in self.buttons if item.code == code and (version is None or item.version == version)]
        if not hits:
            return None
        return ButtonUse(
            code,
            version or hits[0].version,
            sum(item.presses for item in hits),
            sum(item.people for item in hits),
        )

    def exposure(self, code: str, screen: str | None = None, channel: str | None = None, version: str | None = None) -> Exposure | None:
        hits = [
            item for item in self.exposures
            if item.code == code
            and (screen is None or item.screen == screen)
            and (channel is None or item.channel == channel)
            and (version is None or item.version == version)
        ]
        if not hits:
            return None
        # Зерно k — экран, канал и версия. Сумма по нескольким срезам не склеивает людей.
        if len(hits) == 1:
            shown_people = hits[0].people
        else:
            shown_people = sum(item.people for item in hits)
        return Exposure(
            code,
            screen if screen is not None else hits[0].screen,
            channel if channel is not None else hits[0].channel,
            version if version is not None else hits[0].version,
            sum(item.shown for item in hits),
            shown_people,
        )


@dataclass(frozen=True)
class VersionDelta:
    compatible: bool
    reason: str | None
    points: float | None
    steps: float | None
    seconds: int | None
    left_num: int | None
    left_den: int | None
    left_people: int
    right_num: int | None
    right_den: int | None
    right_people: int


def _in_period(row: FrameRow, scope: ReadScope) -> bool:
    return row.outside is None and scope.period_start <= row.on <= scope.period_end


def _channel_ok(row: FrameRow, channel: str | None) -> bool:
    return channel is None or row.channel == channel


def _version(row: FrameRow) -> str:
    return row.ui_version or "unknown"


def _presses(rows: tuple[FrameRow, ...], scope: ReadScope, goal: str, channel: str | None) -> tuple[ButtonUse, ...]:
    counts: dict[tuple[str, str], int] = defaultdict(int)
    people: dict[tuple[str, str], set[int]] = defaultdict(set)
    for row in rows:
        if row.goal != goal or not _in_period(row, scope) or not _channel_ok(row, channel):
            continue
        if row.entry_type not in _PRESS or row.button not in _BUTTONS:
            continue
        key = (row.button, _version(row))
        counts[key] += 1
        people[key].add(row.person)
    return tuple(
        ButtonUse(code, version, counts[(code, version)], len(people[(code, version)]))
        for code, version in sorted(counts)
    )


def _exposures(
    rows: tuple[FrameRow, ...],
    scope: ReadScope,
    goal: str,
    channel: str | None,
) -> tuple[Exposure, ...]:
    """Показы кнопки. Цель пустая тоже входит. Ноль — только на витрине, где показ уже доказан."""
    counts: dict[tuple[str, str, str, str], int] = defaultdict(int)
    people: dict[tuple[str, str, str, str], set[int]] = defaultdict(set)
    proven: set[tuple[str, str, str]] = set()
    for row in rows:
        if row.entry_type != "button_shown" or row.button not in _BUTTONS:
            continue
        if not _in_period(row, scope) or not _channel_ok(row, channel):
            continue
        if row.goal not in (None, "", goal):
            continue
        surface = (row.screen or "", row.channel, _version(row))
        key = (row.button, *surface)
        counts[key] += 1
        people[key].add(row.person)
        proven.add(surface)
    for row in rows:
        if row.goal != goal or row.entry_type not in _PRESS or row.button not in _BUTTONS:
            continue
        if not _in_period(row, scope) or not _channel_ok(row, channel):
            continue
        surface = (row.screen or "", row.channel, _version(row))
        if surface not in proven:
            continue
        key = (row.button, *surface)
        counts.setdefault(key, 0)
        people.setdefault(key, set())
    return tuple(
        Exposure(code, screen, surface_channel, version, counts[key], len(people[key]))
        for key in sorted(counts)
        for code, screen, surface_channel, version in (key,)
    )


def _with_proven_zeros(pressed: tuple[ButtonUse, ...], exposures: tuple[Exposure, ...]) -> tuple[ButtonUse, ...]:
    seen = {(item.code, item.version) for item in pressed}
    extra = [
        ButtonUse(item.code, item.version, 0, 0)
        for item in exposures
        if item.shown > 0 and (item.code, item.version) not in seen
    ]
    # Один ноль на кнопку и версию, даже если её показали на нескольких экранах.
    unique: dict[tuple[str, str], ButtonUse] = {}
    for item in extra:
        unique[(item.code, item.version)] = item
    return tuple(sorted([*pressed, *unique.values()], key=lambda item: (item.code, item.version)))


def _signals(
    report: Funnel,
    rows: tuple[FrameRow, ...],
    scope: ReadScope,
    goal: str,
    channel: str | None,
) -> tuple[tuple[Signal, ...], int, int]:
    by_flow: dict[tuple[int, str], list[FrameRow]] = defaultdict(list)
    for row in rows:
        if row.goal != goal or not _in_period(row, scope) or not _channel_ok(row, channel):
            continue
        by_flow[(row.person, row.flow_id or f"#{row.seq}")].append(row)
    back_flows: set[tuple[int, str]] = set()
    back_people: set[int] = set()
    tap_flows: set[tuple[int, str]] = set()
    tap_people: set[int] = set()
    refusal_flows: set[tuple[int, str]] = set()
    refusal_people: set[int] = set()
    error_flows: set[tuple[int, str]] = set()
    error_people: set[int] = set()
    cards: dict[int, set[str]] = defaultdict(set)
    for key, group in by_flow.items():
        person, flow = key
        if goal == "application_decision" and flow and not str(flow).startswith("#"):
            cards[person].add(flow)
        kept = sorted(
            (row for row in group if row.entry_type in _PRESS and row.button in _BUTTONS),
            key=lambda row: (row.occurred_at, row.seq),
        )
        for row in group:
            if row.outcome in {"cancelled", "denied"}:
                refusal_flows.add(key)
                refusal_people.add(person)
            if row.button == "back" or row.step == "cancel":
                back_flows.add(key)
                back_people.add(person)
            if row.outcome == "failed":
                error_flows.add(key)
                error_people.add(person)
        for earlier, later in zip(kept, kept[1:]):
            if earlier.seq == later.seq or earlier.button != later.button:
                continue
            if earlier.entry_type == "request_repeat" or later.entry_type == "request_repeat":
                continue
            if earlier.outcome == "already_processed" or later.outcome == "already_processed":
                continue
            delta = _when(later.occurred_at) - _when(earlier.occurred_at)
            if timedelta(0) <= delta <= _TAP:
                tap_flows.add(key)
                tap_people.add(person)
    base = report.attempts
    ranked = (
        ("back", len(back_flows), len(back_people)),
        ("double_tap", len(tap_flows), len(tap_people)),
        ("refusal", len(refusal_flows), len(refusal_people)),
        ("error", len(error_flows), len(error_people)),
        ("expiry", report.expired, report.expired_people),
        ("loop", report.loops, report.loop_people),
    )
    signals = tuple(
        Signal(code, attempts, base, people)
        for code, attempts, people in sorted(ranked, key=lambda item: (-(item[1] / base if base else 0), item[0]))
    )
    parallel_people = sum(len(flows) > 1 for flows in cards.values())
    parallel_cards = sum(len(flows) for flows in cards.values() if len(flows) > 1)
    return signals, parallel_cards, parallel_people


def diagnose_frame(frame: Frame, scope: ReadScope, goal: str, channel: str | None = None) -> Diagnosis:
    report = funnel_frame(frame, scope, goal, channel)
    signals, cards, card_people = _signals(report, frame.rows, scope, goal, channel)
    exposures = _exposures(frame.rows, scope, goal, channel)
    return Diagnosis(
        goal=goal,
        role=scope.role,
        period_days=report.period_days,
        method_version=report.method_version,
        attempts=report.attempts,
        people=report.people,
        buttons=_with_proven_zeros(_presses(frame.rows, scope, goal, channel), exposures),
        signals=signals,
        parallel_cards=cards,
        parallel_people=card_people,
        gaps=report.gaps,
        exposures=exposures,
        channel=channel,
    )


def diagnose(conn, scope: ReadScope, goal: str, channel: str | None = None) -> Diagnosis:
    return diagnose_frame(read_frame(conn, scope), scope, goal, channel)


def _version_issue(report: Funnel) -> str | None:
    if len(report.versions) != 1:
        return "mixed"
    name = report.versions[0].version
    if name in _BROKEN_VERSION:
        return name
    return None


def _rate(num: int | None, den: int | None) -> float | None:
    if num is None or not den:
        return None
    return num / den


def _delta_from(
    left_num: int | None,
    left_den: int | None,
    left_steps: float | None,
    left_seconds: int | None,
    left_people: int,
    right_num: int | None,
    right_den: int | None,
    right_steps: float | None,
    right_seconds: int | None,
    right_people: int,
    reason: str | None,
) -> VersionDelta:
    points = steps = seconds = None
    if reason is None:
        left_rate = _rate(left_num, left_den)
        right_rate = _rate(right_num, right_den)
        if left_rate is None or right_rate is None:
            reason = "missing"
        else:
            points = (right_rate - left_rate) * 100
            if left_steps is not None and right_steps is not None:
                steps = right_steps - left_steps
            if left_seconds is not None and right_seconds is not None:
                seconds = int(right_seconds - left_seconds)
    return VersionDelta(
        compatible=reason is None,
        reason=reason,
        points=points,
        steps=steps,
        seconds=seconds,
        left_num=left_num,
        left_den=left_den,
        left_people=left_people,
        right_num=right_num,
        right_den=right_den,
        right_people=right_people,
    )


def _shape_reason(
    left: Funnel,
    right: Funnel,
    left_channel: str | None,
    right_channel: str | None,
) -> str | None:
    if left.goal != right.goal:
        return "goal"
    if left.role != right.role:
        return "role"
    # Канал берётся из выбранного среза воронки. None с None — не один канал.
    selected_left = left.start_channel if left_channel is None else left_channel
    selected_right = right.start_channel if right_channel is None else right_channel
    if (
        not selected_left
        or selected_left != selected_right
        or left.start_channel != right.start_channel
        or not left.start_channel
        or (left_channel is not None and left_channel != left.start_channel)
        or (right_channel is not None and right_channel != right.start_channel)
    ):
        return "channel"
    if left.period_days != right.period_days:
        return "period"
    if left.method_version != right.method_version:
        return "method"
    return None


def _coverage_reason(left: Funnel, right: Funnel) -> str | None:
    """Пустой знаменатель — missing. Незакрытое окно или смесь версий не сравниваются."""
    if left.conversion_den is None or right.conversion_den is None:
        unfinished = (
            (left.attempts > 0 and left.conversion_den is None)
            or (right.attempts > 0 and right.conversion_den is None)
            or left.open or right.open
        )
        return "incomplete" if unfinished else "missing"
    issue = _version_issue(left) or _version_issue(right)
    if issue:
        return issue
    if left.open or right.open:
        return "incomplete"
    return None


def version_delta(
    left: Funnel,
    right: Funnel,
    *,
    left_channel: str | None = None,
    right_channel: str | None = None,
) -> VersionDelta:
    """Скрыть сравнение, если цель, роль, канал, длина, методика или срез версии не совпали.

    Обе воронки должны быть собраны с одним непустым start_channel. Явный канал в вызове
    обязан совпасть с этим срезом. Смешанная или неизвестная версия не склеивается.
    Незакрытый период — incomplete.
    """
    reason = _shape_reason(left, right, left_channel, right_channel) or _coverage_reason(left, right)
    if reason is None:
        one, two = left.versions[0], right.versions[0]
        return _delta_from(
            one.conversion_num, one.conversion_den, one.median_steps, one.median_seconds, one.people,
            two.conversion_num, two.conversion_den, two.median_steps, two.median_seconds, two.people,
            None,
        )
    return _delta_from(
        left.conversion_num, left.conversion_den, left.median_steps, left.median_seconds, left.people,
        right.conversion_num, right.conversion_den, right.median_steps, right.median_seconds, right.people,
        reason,
    )


def compare_versions(report: Funnel, left_version: str, right_version: str) -> VersionDelta:
    """Две версии одной воронки. Воронку собирают с одним start_channel, иначе попытки смешаются.

    unknown и mixed не являются когортами. Нет выбранного канала — channel.
    Нет знаменателя — missing. Есть открытые попытки — incomplete.
    """
    if left_version == "unknown" or right_version == "unknown":
        reason: str | None = "unknown"
    elif left_version == "mixed" or right_version == "mixed":
        reason = "mixed"
    elif not report.start_channel:
        reason = "channel"
    elif report.open:
        reason = "incomplete"
    else:
        reason = None
    found = {item.version: item for item in report.versions}
    left = found.get(left_version)
    right = found.get(right_version)
    if reason is None and (left is None or right is None):
        reason = "missing"
    if reason is None and left is not None and right is not None:
        if left.conversion_den is None or right.conversion_den is None:
            # Успех внутри цели ещё не знаменатель, пока окно наблюдения короче 7 суток.
            reason = "incomplete" if report.attempts or report.open else "missing"
        return _delta_from(
            left.conversion_num, left.conversion_den, left.median_steps, left.median_seconds, left.people,
            right.conversion_num, right.conversion_den, right.median_steps, right.median_seconds, right.people,
            reason,
        )
    empty = VersionCohort("missing", 0, 0, None, None, None, None)
    one = left or empty
    two = right or empty
    return _delta_from(
        one.conversion_num, one.conversion_den, one.median_steps, one.median_seconds, one.people,
        two.conversion_num, two.conversion_den, two.median_steps, two.median_seconds, two.people,
        reason,
    )
