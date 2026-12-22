"""Публичная воронка и Sankey. Наружу только клетки от 5 разных людей.

Дополнение к опубликованному итогу тоже не меньше порога: иначе редкая ветка
восстанавливается вычитанием. Попытки пишутся лишь вместе с уже показанными людьми.
Сырые псевдонимы, потоки и длинные строки в модель не входят.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import urlencode

from dashboard.product_diagnostics import diagnose_frame
from dashboard.product_paths import (
    SIGNAL_CODES, Funnel, _clip, collect_attempts, matches_signal, pack_attempts,
)
from dashboard.product_scope import Frame, ReadScope

THRESHOLD = 5
_NODE_W = 128.0
_COL = 210.0
_PAD_X = 12.0
_PAD_Y = 28.0
_GAP_Y = 12.0
_MIN_H = 40.0

_GOALS = {
    "registration": "Регистрация",
    "receipt": "Чек",
    "program_open": "Программа",
    "chat_join": "Чат мероприятия",
    "task_submit": "Задание",
    "checkin": "Чек-ин",
    "shop": "Магазин",
    "reward": "Награда",
    "participant_search": "Поиск участника",
    "application_view": "Карточка заявки",
    "application_decision": "Решение по заявке",
    "payment": "Оплата",
    "broadcast": "Рассылка",
    "setting_change": "Изменение настройки",
    "setting_save": "Сохранение настройки",
    "task_create": "Создание задания",
    "task_assign": "Назначение задания",
    "export": "Выгрузка",
}
_ACTIONS = {
    "start": "Старт",
    "confirm": "Подтверждение",
    "submit": "Отправка",
    "cancel": "Отмена",
    "program_menu": "Меню программы",
    "open": "Открытие",
    "fail": "Сбой",
    "save": "Сохранение",
    "search": "Поиск",
    "decision": "Решение",
    "export": "Выгрузка",
    "collapsed": "Дальше по пути",
    "gap": "Пробел",
    "back": "Назад",
    "unknown": "Неизвестный шаг",
    "shop_open": "Открыть магазин",
    "shop_take": "Забрать награду",
    "receipt_file": "Файл чека",
    "payment_confirm": "Подтвердить оплату",
    "payment_skip": "Пропустить оплату",
    "task_submit": "Сдать задание",
    "menu_item": "Пункт меню",
}
_CHANNELS = {"telegram": "Чат", "miniapp": "Mini App", "vk": "ВК"}
_STATUS = {
    "succeeded": "Завершена",
    "open": "Открыта",
    "cancelled": "Отменена",
    "expired": "Истекла",
    "unknown": "Неизвестно",
    "late": "Поздно",
    "mixed": "Разные итоги",
}
_SIGNALS = {
    "back": "Возврат",
    "double_tap": "Повторный тап",
    "refusal": "Отказ",
    "error": "Ошибка",
    "expiry": "Истечение окна",
    "loop": "Возврат к прежнему шагу",
}
_QUERY_KEYS = ("event", "city", "role", "season", "start", "end", "view", "goal", "channel", "signal", "menu", "left", "right")


@dataclass(frozen=True)
class PublicNode:
    key: str
    position: int
    channel_label: str
    action_label: str
    attempts: int | None
    people: int | None
    x: float
    y: float
    w: float
    h: float


@dataclass(frozen=True)
class PublicEdge:
    key: str
    source: str
    target: str
    attempts: int | None
    people: int | None
    source_label: str
    target_label: str
    d: str
    width: float
    source_attempts: int | None = None
    source_people: int | None = None


@dataclass(frozen=True)
class PublicRoute:
    edge_keys: tuple[str, ...]
    sequence: str
    channels: str
    attempts: int | None
    people: int | None
    status_label: str | None


@dataclass(frozen=True)
class PublicStatus:
    code: str
    label: str
    attempts: int | None
    people: int | None


@dataclass(frozen=True)
class PublicSignal:
    label: str
    attempts: int | None
    people: int | None


@dataclass(frozen=True)
class PublicStep:
    label: str
    attempts: int
    people: int
    width: int
    drop_label: str | None
    note: str | None


@dataclass(frozen=True)
class PathsView:
    goal_label: str
    channel_label: str
    state: str
    incomplete: bool
    attempts: int | None
    people: int | None
    conversion_num: int | None
    conversion_den: int | None
    median_steps_label: str | None
    median_time_label: str | None
    statuses: tuple[PublicStatus, ...]
    nodes: tuple[PublicNode, ...]
    edges: tuple[PublicEdge, ...]
    routes: tuple[PublicRoute, ...]
    other_attempts: int | None
    other_people: int | None
    signals: tuple[PublicSignal, ...]
    steps: tuple[PublicStep, ...]
    svg_width: float
    svg_height: float
    share_label: str
    conversion_people_num: int | None = None
    conversion_people_den: int | None = None


def _safe(value: int) -> bool:
    return value == 0 or value >= THRESHOLD


def _show(part: int, total: int) -> int | None:
    """Часть видна, только если и она, и остаток до опубликованного итога не редкие."""
    if not _safe(total) or not _safe(part) or not _safe(abs(total - part)):
        return None
    return part


def _with_people(people: int | None, attempts: int) -> int | None:
    if people is None:
        return None
    return attempts


def _code(value: str, allowed: dict[str, str]) -> str | None:
    if value in allowed:
        return value
    return None


def _duration(seconds: int | None) -> str | None:
    if seconds is None:
        return None
    if seconds < 60:
        return f"{seconds} с"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} мин" if sec == 0 else f"{minutes} мин {sec} с"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} ч {minutes} мин"


def _steps_label(value: float | None) -> str | None:
    if value is None:
        return None
    text = f"{value:.1f}".rstrip("0").rstrip(".")
    return f"{text} шагов"


def _curve(x1: float, y1: float, x2: float, y2: float) -> str:
    span = max(36.0, (x2 - x1) * 0.5)
    return f"M {x1:.1f} {y1:.1f} C {x1 + span:.1f} {y1:.1f}, {x2 - span:.1f} {y2:.1f}, {x2:.1f} {y2:.1f}"


def _layout(report: Funnel, shown_nodes: dict[str, tuple[int | None, int | None]], shown_edges: dict[str, tuple[int | None, int | None]]):
    columns: dict[int, list] = {}
    for node in report.nodes:
        people, attempts = shown_nodes.get(node.key, (None, None))
        if people is None:
            continue
        columns.setdefault(node.position, []).append(node)
    if not columns:
        return (), (), 320.0, 180.0
    positions = sorted(columns)
    heights: dict[str, float] = {}
    for position in positions:
        group = columns[position]
        total = sum(node.attempts for node in group) or 1
        for node in group:
            heights[node.key] = max(_MIN_H, 220.0 * node.attempts / total)
    column_height = {
        position: sum(heights[node.key] for node in columns[position]) + _GAP_Y * (len(columns[position]) - 1)
        for position in positions
    }
    svg_height = max(column_height.values()) + _PAD_Y * 2
    placed: dict[str, PublicNode] = {}
    for index, position in enumerate(positions):
        cursor = _PAD_Y + (svg_height - _PAD_Y * 2 - column_height[position]) / 2
        x = _PAD_X + index * _COL
        for node in sorted(columns[position], key=lambda item: (-item.attempts, item.key)):
            people, attempts = shown_nodes[node.key]
            placed[node.key] = PublicNode(
                key=node.key,
                position=node.position,
                channel_label=_CHANNELS.get(node.channel, "Канал"),
                action_label=_ACTIONS.get(node.action, "Шаг"),
                attempts=attempts,
                people=people,
                x=x,
                y=cursor,
                w=_NODE_W,
                h=heights[node.key],
            )
            cursor += heights[node.key] + _GAP_Y
    outgoing: dict[str, list[str]] = {}
    incoming: dict[str, list[str]] = {}
    usable = []
    for edge in report.edges:
        people, attempts = shown_edges.get(edge.source + ">" + edge.target, (None, None))
        if people is None or edge.source not in placed or edge.target not in placed:
            continue
        usable.append((edge, people, attempts))
        outgoing.setdefault(edge.source, []).append(edge.source + ">" + edge.target)
        incoming.setdefault(edge.target, []).append(edge.source + ">" + edge.target)
    out_band = _bands(placed, outgoing, usable, source=True)
    in_band = _bands(placed, incoming, usable, source=False)
    public_edges = []
    if not usable:
        nodes = tuple(placed[key] for key in sorted(placed, key=lambda item: (placed[item].position, placed[item].y)))
        return nodes, (), _PAD_X * 2 + _NODE_W + _COL * (len(positions) - 1), svg_height
    widest = max((attempts or 0) for _, _, attempts in usable) or 1
    for edge, people, attempts in usable:
        key = edge.source + ">" + edge.target
        y1 = out_band[key]
        y2 = in_band[key]
        source = placed[edge.source]
        target = placed[edge.target]
        width = max(4.0, min(source.h * 0.7, 26.0 * (attempts or 0) / widest))
        public_edges.append(PublicEdge(
            key=key,
            source=edge.source,
            target=edge.target,
            attempts=attempts,
            people=people,
            source_label=f"{source.action_label}, {source.channel_label}",
            target_label=f"{target.action_label}, {target.channel_label}",
            d=_curve(source.x + source.w, y1, target.x, y2),
            width=round(width, 2),
            source_attempts=source.attempts,
            source_people=source.people,
        ))
    svg_width = _PAD_X * 2 + _NODE_W + _COL * (len(positions) - 1)
    return tuple(placed[key] for key in sorted(placed, key=lambda item: (placed[item].position, placed[item].y))), tuple(public_edges), svg_width, svg_height


def _bands(placed, groups, usable, source: bool) -> dict[str, float]:
    weights = {edge.source + ">" + edge.target: edge.attempts for edge, _, _ in usable}
    centers = {}
    for node_key, keys in groups.items():
        node = placed[node_key]
        ordered = sorted(keys, key=lambda item: (placed[item.split(">")[1 if source else 0]].y, item))
        total = sum(weights[key] for key in ordered) or 1
        cursor = node.y
        for key in ordered:
            span = node.h * weights[key] / total
            centers[key] = cursor + span / 2
            cursor += span
    return centers


def _statuses(report: Funnel, people: int | None) -> tuple[PublicStatus, ...]:
    rows = (
        ("succeeded", report.succeeded, report.succeeded_people),
        ("open", report.open, report.open_people),
        ("cancelled", report.cancelled, report.cancelled_people),
        ("expired", report.expired, report.expired_people),
        ("late", report.late, report.late_people),
        ("unknown", report.unknown, report.unknown_people),
    )
    if people is None:
        return tuple(PublicStatus(code, _STATUS[code], None, None) for code, _, _ in rows if _ > 0)
    published = []
    for code, attempts, count in rows:
        shown = _show(count, people)
        if count == 0:
            continue
        published.append(PublicStatus(code, _STATUS[code], _with_people(shown, attempts), shown))
    hidden = [row for row in published if row.people is None]
    if len(hidden) == 1:
        return tuple(PublicStatus(row.code, row.label, None, None) if row.people is not None else row for row in published)
    return tuple(published)


def _routes(report: Funnel, people: int | None) -> tuple[tuple[PublicRoute, ...], int | None, int | None]:
    built = []
    for route in report.routes:
        actions, channels = route.actions, route.channels
        keys = []
        previous = None
        for position, (channel, action) in enumerate(zip(channels, actions)):
            current = f"{position}|{channel}|{action}"
            if previous is not None and action != "gap":
                keys.append(previous + ">" + current)
            previous = None if action == "gap" else current
        sequence = " → ".join(_ACTIONS.get(action, "Шаг") for action in actions)
        channel_text = " → ".join(_CHANNELS.get(channel, "Канал") for channel in channels)
        shown = None if people is None else _show(route.people, people)
        status = _STATUS.get(route.status) if shown is not None else None
        built.append(PublicRoute(tuple(keys), sequence, channel_text, _with_people(shown, route.attempts), shown, status))
    other_people = None if people is None else _show(report.other_people, people)
    other_attempts = _with_people(other_people, report.other_attempts)
    return _hold_back_single_residual(built, other_attempts, other_people, people, report)


def _hold_back_single_residual(built, other_attempts, other_people, people, report: Funnel):
    """Один скрытый маршрут не оставлять единственным неизвестным: 5+5+1 при итоге 11 читается как 1.

    Прячем ещё самый маленький опубликованный маршрут. Две неизвестные клетки уже не вычитаются.
    Если остаток не положительный, люди маршрутов пересекаются и дополнение не равно скрытой клетке.
    """
    if people is None:
        return tuple(built), other_attempts, other_people
    visible = [(index, row.people) for index, row in enumerate(built) if row.people is not None]
    hidden_routes = sum(row.people is None and route.people > 0 for row, route in zip(built, report.routes))
    if other_people is None and report.other_people:
        hidden_routes += 1
    published = sum(count for _, count in visible) + (other_people or 0)
    residual = people - published
    if hidden_routes != 1 or residual <= 0 or not (visible or other_people):
        return tuple(built), other_attempts, other_people
    candidates = [(count, index) for index, count in visible]
    if other_people:
        candidates.append((other_people, None))
    _count, index = min(candidates, key=lambda item: (item[0], -1 if item[1] is None else item[1]))
    if index is None:
        return tuple(built), None, None
    redacted = [
        PublicRoute((), "", "", None, None, None) if position == index else row
        for position, row in enumerate(built)
    ]
    return tuple(redacted), other_attempts, other_people


def _signals(diagnosis_signals, people: int | None) -> tuple[PublicSignal, ...]:
    if people is None:
        return ()
    rows = []
    for signal in diagnosis_signals:
        shown = _show(signal.people, people)
        if shown is None or shown == 0:
            continue
        label = _SIGNALS.get(signal.code)
        if label is None:
            continue
        rows.append(PublicSignal(label, _with_people(shown, signal.attempts), shown))
    if len([row for row in rows]) != len(rows):
        return ()
    hidden = [signal for signal in diagnosis_signals if signal.people and _show(signal.people, people) is None]
    if len(hidden) == 1 and rows:
        return tuple(PublicSignal(row.label, None, None) for row in rows)
    return tuple(rows)


def _share(num: int | None, den: int | None) -> str:
    if num is None or den is None or den == 0:
        return "—"
    return f"{round(100 * num / den)}%"


def _query_link(query: dict, **extra: str) -> str:
    merged = {key: str(query.get(key) or "") for key in _QUERY_KEYS}
    merged.update(extra)
    pairs = []
    for key in _QUERY_KEYS:
        value = merged.get(key) or ""
        if not value or len(value) > 40:
            continue
        if any(ord(char) < 32 or char in "<>&\"'" for char in value):
            continue
        pairs.append((key, value))
    return "/product" + ("?" + urlencode(pairs) if pairs else "")


def _conversion(report: Funnel, cohort: int | None):
    """Доля зрелых попыток. Наружу только после порога по разным людям и остаткам."""
    if cohort is None or report.conversion_num is None or report.conversion_den is None:
        return None, None, None, None
    eligible = report.eligible_people
    converted = report.converted_people
    other = report.nonconverted_people
    if _show(eligible, cohort) is None or _show(converted, eligible) is None or _show(other, eligible) is None:
        return None, None, None, None
    return report.conversion_num, report.conversion_den, converted, eligible


def _depth_from_tries(tries) -> tuple[dict[int, int], dict[int, int]]:
    """Глубина из тех же попыток, что уже собраны для воронки."""
    attempts: dict[int, int] = defaultdict(int)
    people: dict[int, set[int]] = defaultdict(set)
    for walked in tries:
        actions, _channels = _clip(walked.actions, walked.channels)
        for position, _action in enumerate(actions):
            attempts[position] += 1
            people[position].add(walked.person)
    return attempts, {position: len(ids) for position, ids in people.items()}


def _steps(report: Funnel, cohort: int | None, tries) -> tuple[PublicStep, ...]:
    """Полосы по наблюдаемой глубине. Пропуск между номерами не заполняется."""
    if cohort is None:
        return ()
    grouped: dict[int, list] = defaultdict(list)
    for node in report.nodes:
        if node.people:
            grouped[node.position].append(node)
    if not grouped:
        return ()
    multi = any(len(nodes) > 1 for nodes in grouped.values())
    walked_attempts, walked_people = _depth_from_tries(tries) if multi else ({}, {})
    drafts = []
    for position in sorted(grouped):
        nodes = grouped[position]
        attempts = sum(node.attempts for node in nodes)
        if multi:
            if walked_attempts.get(position) != attempts:
                continue
            depth_people = walked_people.get(position)
        else:
            depth_people = nodes[0].people
        if depth_people is None or _show(depth_people, cohort) is None:
            continue
        hidden = [node for node in nodes if _show(node.people, depth_people) is None]
        names: list[str] = []
        rare = bool(hidden)
        if not hidden:
            names = _depth_names(nodes)
        notes = []
        if rare:
            notes.append("Редкая ветка на этой глубине не подписана.")
        if any(node.action == "collapsed" for node in nodes):
            notes.append("Середина длинного пути собрана в один шаг. Отдельно остаются начало и последний шаг.")
        drafts.append((position, attempts, depth_people, names, " ".join(notes) or None))
    kept = []
    for position, attempts, depth_people, names, note in drafts:
        if kept and _show(depth_people, kept[-1][2]) is None:
            continue
        kept.append((position, attempts, depth_people, names, note))
    if not kept:
        return ()
    widest = max(item[1] for item in kept) or 1
    previous = None
    steps = []
    for index, (_position, attempts, depth_people, names, note) in enumerate(kept, start=1):
        drop = None
        if previous is not None and _show(depth_people, previous) is not None:
            lost = round(100 * (previous - depth_people) / previous)
            drop = f"От прошлого шага не дошли {lost}% людей"
        title = " · ".join(names) if names else "Шаг"
        width = max(1, round(100 * attempts / widest)) if attempts else 0
        steps.append(PublicStep(f"{index}. {title}", attempts, depth_people, width, drop, note))
        previous = depth_people
    return tuple(steps)


def _depth_names(nodes) -> list[str]:
    """Одинаковое действие в разных каналах не склеивается в «Сохранение · Сохранение»."""
    ordered = sorted(nodes, key=lambda item: (-item.attempts, item.channel, item.action))
    actions = [_ACTIONS.get(node.action, "Шаг") for node in ordered]
    repeated = len(actions) != len(set(actions))
    labels = []
    for node, action in zip(ordered, actions):
        label = f"{action}, {_CHANNELS.get(node.channel, 'Канал')}" if repeated else action
        if label not in labels:
            labels.append(label)
    return labels


def _selected_signal(query: dict) -> str | None:
    raw = query.get("signal") if isinstance(query, dict) else None
    if isinstance(raw, str) and raw in SIGNAL_CODES:
        return raw
    return None


def build_paths(frame: Frame, scope: ReadScope, goal: str, channel: str | None, query: dict) -> PathsView:
    """Собрать вид путей. `query` уже проверен вызывающим кодом и здесь только для ссылок."""
    goal_code = _code(goal, _GOALS)
    channel_code = channel if channel in _CHANNELS else None
    signal_code = _selected_signal(query)
    scan = collect_attempts(frame, scope, goal_code or goal, channel_code)
    tries = scan.tries
    orphans, orphan_people = scan.orphans, scan.orphan_people
    if signal_code:
        tries = tuple(item for item in tries if matches_signal(item, signal_code))
        orphans, orphan_people = 0, 0
    report = pack_attempts(
        frame, scope, goal_code or goal, channel_code, tries, orphans, orphan_people,
    )
    blocked = frame.health.kind == "missing" or "missing_tables" in frame.health.gaps
    incomplete = bool(report.gaps) and not blocked
    people = report.people if _safe(report.people) else None
    attempts = _with_people(people, report.attempts)
    if blocked:
        state = "not_started"
    elif people is None and report.people:
        state = "small"
    elif incomplete and report.attempts == 0:
        state = "incomplete"
    elif report.attempts == 0:
        state = "empty"
    elif incomplete:
        state = "incomplete"
    else:
        state = "ready"
    if state in {"not_started", "small", "empty"}:
        people = None if state != "empty" else 0 if report.people == 0 else people
        if state == "empty":
            people = 0
            attempts = 0
        else:
            attempts = None
            people = None
    conv_num, conv_den_out, conv_people_num, conv_people_den = _conversion(report, people)
    median_ok = conv_people_num is not None and conv_people_num >= THRESHOLD
    shown_nodes: dict[str, tuple[int | None, int | None]] = {}
    if people is not None and state not in {"not_started", "small"}:
        for node in report.nodes:
            shown = _show(node.people, people)
            shown_nodes[node.key] = (shown, _with_people(shown, node.attempts))
        # Ребро прячем вместе с узлом, если остаток людей узла выдаёт редкую ветку.
        shown_edges = {}
        for edge in report.edges:
            source_people = next((node.people for node in report.nodes if node.key == edge.source), None)
            total = source_people if source_people is not None else people
            shown = _show(edge.people, total)
            if shown is not None and _show(edge.people, people) is None:
                shown = None
            shown_edges[edge.source + ">" + edge.target] = (shown, _with_people(shown, edge.attempts))
        by_source: dict[str, list[str]] = {}
        for edge in report.edges:
            by_source.setdefault(edge.source, []).append(edge.source + ">" + edge.target)
        for source, keys in by_source.items():
            _hold_back_source_edges(shown_edges, shown_nodes, report, source, keys, people)
        nodes, edges, width, height = _layout(report, shown_nodes, shown_edges)
        routes, other_attempts, other_people = _routes(report, people)
        # Маршрут, чьё ребро скрыто, не остаётся в таблице: иначе редкая ветка читается списком.
        hidden_edge = {key for key, (count, _) in shown_edges.items() if count is None}
        if hidden_edge:
            routes = tuple(
                route if route.people is None or not any(key in hidden_edge for key in route.edge_keys)
                else PublicRoute((), route.sequence, route.channels, None, None, None)
                for route in routes
            )
        statuses = _statuses(report, people)
        diagnosis = diagnose_frame(
            frame, scope, goal_code or goal, channel_code, report, tries, scan=scan,
        )
        signals = _signals(diagnosis.signals, people) if state == "ready" else ()
        steps = _steps(report, people, tries)
    else:
        nodes, edges, width, height = (), (), 320.0, 160.0
        routes, other_attempts, other_people = (), None, None
        statuses = ()
        signals = ()
        steps = ()
        conv_num = None
        conv_den_out = None
        conv_people_num = None
        conv_people_den = None
        median_ok = False
    goal_label = _GOALS.get(goal_code or "", "Цель")
    if signal_code:
        goal_label = f"{goal_label} · {_SIGNALS[signal_code]}"
    return PathsView(
        goal_label=goal_label,
        channel_label="Все каналы старта" if channel_code is None else _CHANNELS[channel_code],
        state=state,
        incomplete=incomplete and state != "not_started",
        attempts=attempts,
        people=people if state != "small" else None,
        conversion_num=conv_num,
        conversion_den=conv_den_out,
        median_steps_label=_steps_label(report.median_steps) if median_ok else None,
        median_time_label=_duration(report.median_seconds) if median_ok else None,
        statuses=statuses,
        nodes=nodes,
        edges=edges,
        routes=routes,
        other_attempts=other_attempts,
        other_people=other_people,
        signals=signals,
        steps=steps,
        svg_width=width,
        svg_height=height,
        share_label=_share(conv_num, conv_den_out),
        conversion_people_num=conv_people_num,
        conversion_people_den=conv_people_den,
    )


def _hold_back_source_edges(shown_edges, shown_nodes, report: Funnel, source: str, keys: list[str], people: int) -> None:
    """Ребро редкой ветки не восстанавливается вычитанием из попыток источника. Узел источника остаётся."""
    hidden = [
        key for key in keys
        if shown_edges[key][0] is None and any(
            edge.source + ">" + edge.target == key and edge.people for edge in report.edges
        )
    ]
    visible = [key for key in keys if shown_edges[key][0] is not None]
    if len(hidden) != 1 or not visible:
        return
    source_people = shown_nodes.get(source, (None, None))[0]
    base = source_people if source_people is not None else people
    published = sum(shown_edges[key][0] or 0 for key in visible)
    if base - published <= 0:
        return
    smallest = min(visible, key=lambda key: (shown_edges[key][0] or 0, key))
    shown_edges[smallest] = (None, None)


def paths_href(query: dict) -> str:
    """Ссылка вкладки «Пути». Сбрасывает сигнал и отбрасывает чужие ключи."""
    merged = dict(query)
    merged.pop("signal", None)
    return _query_link(merged, view="paths")
