"""Тепловая карта меню и сравнение двух версий одного канала.

В шаблон попадают только подписи из реестра и числа, которые нельзя вычесть
до группы меньше пяти разных людей. Сырые экраны, версии и параметры запроса
не копируются.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

from dashboard.product_diagnostics import compare_versions, diagnose_frame
from dashboard.product_paths import SIGNAL_CODES, collect_attempts, pack_attempts
from dashboard.product_scope import Frame, FrameRow, ReadScope

THRESHOLD = 5

# accepted_step — правка на сервере, не нажатие. В набор не входит.
_PRESS = frozenset({"button", "text_menu"}) - {"accepted_step"}
_CHANNELS = {"telegram": "Чат Telegram", "miniapp": "Mini App", "vk": "ВК"}
_VIEWS = frozenset({"audience", "paths", "menu"})
_ROLES = frozenset({"participant", "organizer"})
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TOKEN = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
_VERSION = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
_SEASON = re.compile(r"^[0-9A-Za-zА-Яа-яЁё .'_-]{1,40}$")
_KEYS = ("event", "city", "role", "season", "start", "end", "view", "goal", "channel", "signal", "menu", "left", "right")

_GOALS = {
    "registration": "Регистрация",
    "receipt": "Чек",
    "program_open": "Программа",
    "chat_join": "Чат",
    "task_submit": "Сдача задания",
    "checkin": "Отметка",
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
    "export": "Экспорт",
}

_SCREENS = {
    "menu": "Главное меню",
    "shop": "Магазин",
    "settings": "Настройки",
    "program": "Программа",
    "tasks": "Задания",
    "profile": "Профиль",
    "form": "Анкета",
    "applications": "Заявки",
    "hub": "Раздел",
    "payment": "Оплата",
    "checkin": "Отметка",
    "registration": "Регистрация",
}

_BUTTONS = {
    "application_card": "Карточка заявки",
    "approve": "Одобрить",
    "back": "Назад",
    "buttons_shown": "Набор кнопок",
    "checkin_test": "Проверка отметки",
    "export_open": "Открыть экспорт",
    "lookup": "Найти",
    "menu_item": "Пункт меню",
    "miniapp_offer": "Открыть Mini App",
    "payment_confirm": "Подтвердить оплату",
    "payment_skip": "Пропустить оплату",
    "receipt_file": "Файл чека",
    "settings_direct": "Настройка напрямую",
    "settings_menu": "Меню настроек",
    "settings_search": "Поиск настройки",
    "shop_open": "Открыть магазин",
    "shop_take": "Забрать в магазине",
    "start": "Начать",
    "task_audience": "Аудитория задания",
    "task_submit": "Сдать задание",
    "vk_link": "Ссылка ВК",
    "vk_start": "Старт ВК",
    "nav_hub": "В раздел",
    "nav_program": "К программе",
    "nav_tasks": "К заданиям",
    "nav_shop": "В магазин",
    "nav_profile": "В профиль",
    "nav_form": "К анкете",
    "nav_settings": "К настройкам",
    "nav_applications": "К заявкам",
    "nav_review": "К проверке",
    "nav_admin_tasks": "К заданиям команды",
    "nav_scanner": "К сканеру",
    "nav_contacts": "К контактам",
    "nav_faq": "К вопросам",
    "nav_coins": "К баллам",
    "save_setting": "Сохранить настройку",
    "submit_task": "Отправить задание",
    "open_program": "Открыть программу",
}

_SIGNALS = {
    "back": "Возврат назад",
    "double_tap": "Повторный тап",
    "refusal": "Отказ",
    "error": "Ошибка",
    "expiry": "Истекла попытка",
    "loop": "Петля",
}

_REASONS = {
    "channel": "Сравнение доступно только внутри одного выбранного канала.",
    "mixed": "В одной из версий смешаны разные витрины. Сравнивать их нельзя.",
    "unknown": "Версия витрины неизвестна. Такая пара не сравнивается.",
    "missing": "У одной из версий нет завершённой базы для конверсии.",
    "incomplete": "Есть незакрытые попытки или окно наблюдения ещё не полное.",
    "goal": "Цели двух срезов не совпадают.",
    "role": "Роли двух срезов не совпадают.",
    "period": "Длина периодов не совпадает.",
    "method": "Методика подсчёта не совпадает.",
}


@dataclass(frozen=True)
class MenuCell:
    code: str
    label: str
    version: str
    state: str
    presses: int | None
    shown: int | None
    people: int | None
    level: int


@dataclass(frozen=True)
class MenuGroup:
    code: str
    label: str
    cells: tuple[MenuCell, ...]


@dataclass(frozen=True)
class SignalRow:
    code: str
    label: str
    attempts: int | None
    people: int | None
    base: int | None
    href: str


@dataclass(frozen=True)
class VersionSide:
    version: str
    label: str
    people: int | None
    attempts: int | None
    eligible: int | None
    converted: int | None
    numerator: int | None
    denominator: int | None
    percent: str
    median_steps: str
    period: str


@dataclass(frozen=True)
class VersionCompare:
    ready: bool
    reason: str | None
    points: str | None
    left: VersionSide | None
    right: VersionSide | None


@dataclass(frozen=True)
class Choice:
    value: str
    label: str
    href: str
    active: bool


@dataclass(frozen=True)
class MenuReport:
    goal_label: str
    channel_label: str
    need_channel: bool
    groups: tuple[MenuGroup, ...]
    signals: tuple[SignalRow, ...]
    comparison: VersionCompare
    menus: tuple[Choice, ...]
    left_choices: tuple[Choice, ...]
    right_choices: tuple[Choice, ...]
    channel_choices: tuple[Choice, ...]
    hidden: tuple[tuple[str, str], ...]
    paths_href: str
    empty: bool


def _keep(value: int) -> int | None:
    if value == 0 or value >= THRESHOLD:
        return value
    return None


def _mask_partition(parts: list[int]) -> list[int | None]:
    """Прячет малую долю и любую клетку, из которой эта доля вычитается."""
    if any(0 < part < THRESHOLD for part in parts):
        return [None if part else 0 for part in parts]
    for index, left in enumerate(parts):
        for right in parts[index + 1:]:
            if left and right and 0 < abs(left - right) < THRESHOLD:
                return [None if part else 0 for part in parts]
    return list(parts)


def _mask_pair(left: int, right: int) -> tuple[int | None, int | None]:
    masked = _mask_partition([left, right])
    return masked[0], masked[1]


def _level(presses: int, shown: int) -> int:
    if shown <= 0:
        return 3 if presses else 0
    if presses <= 0:
        return 1
    rate = presses / shown
    if rate < 0.25:
        return 2
    if rate < 0.6:
        return 3
    return 4


def _screen(raw: str | None) -> str:
    if raw in _SCREENS:
        return raw
    return "other"


def _in_period(row: FrameRow, scope: ReadScope) -> bool:
    return row.outside is None and scope.period_start <= row.on <= scope.period_end


def _clean_query(query: dict, cities: tuple[str, ...]) -> dict[str, str]:
    clean: dict[str, str] = {}
    for key in _KEYS:
        raw = query.get(key)
        if not isinstance(raw, str) or raw == "":
            continue
        if key == "channel" and raw in _CHANNELS:
            clean[key] = raw
        elif key == "view" and raw in _VIEWS:
            clean[key] = raw
        elif key == "role" and raw in _ROLES:
            clean[key] = raw
        elif key == "goal" and raw in _GOALS:
            clean[key] = raw
        elif key == "signal" and raw in SIGNAL_CODES:
            clean[key] = raw
        elif key == "menu" and raw in _SCREENS:
            clean[key] = raw
        elif key == "city" and raw in cities:
            clean[key] = raw
        elif key in {"left", "right"} and _VERSION.fullmatch(raw):
            clean[key] = raw
        elif key in {"event"} and _TOKEN.fullmatch(raw):
            clean[key] = raw
        elif key in {"start", "end"} and _DATE.fullmatch(raw):
            clean[key] = raw
        elif key == "season" and _SEASON.fullmatch(raw) and "<" not in raw:
            clean[key] = raw
    return clean


def _href(params: dict[str, str]) -> str:
    items = [(key, params[key]) for key in _KEYS if params.get(key)]
    return "/product" + ("?" + urlencode(items) if items else "")


def _with(params: dict[str, str], **overrides: str) -> dict[str, str]:
    merged = dict(params)
    for key, value in overrides.items():
        if value:
            merged[key] = value
        else:
            merged.pop(key, None)
    return merged


def _format_period(days: list[date]) -> str:
    if not days:
        return "—"
    start, end = min(days), max(days)
    if start == end:
        return start.strftime("%d.%m.%Y")
    return f"{start.strftime('%d.%m.%Y')}–{end.strftime('%d.%m.%Y')}"


def _percent(num: int | None, den: int | None) -> str:
    if num is None or den is None or den == 0:
        return "—"
    return f"{(num * 1000 + den // 2) // den / 10:.1f}".replace(".", ",") + "%"


def _steps(value: float | None, people: int | None) -> str:
    if value is None or people is None:
        return "—"
    text = f"{value:.1f}".replace(".", ",")
    if text.endswith(",0"):
        text = text[:-2]
    return text


def _cells_for(bucket: dict, versions: set[str]) -> tuple[MenuCell, ...]:
    """bucket[(button, version)] = presses, press_people, shown, shown_people."""
    cells: list[MenuCell] = []
    for code, version in sorted(bucket):
        if version not in versions and versions:
            continue
        presses, press_people, shown, shown_people = bucket[(code, version)]
        people = press_people if presses else shown_people
        if 0 < people < THRESHOLD or 0 < shown_people < THRESHOLD or 0 < press_people < THRESHOLD:
            cells.append(MenuCell(code, _BUTTONS[code], "", "hidden", None, None, None, 0))
            continue
        if shown == 0 and presses == 0:
            continue
        if shown == 0 and presses > 0:
            state = "unknown"
        elif presses == 0:
            state = "zero"
        else:
            state = "value"
        cells.append(MenuCell(
            code, _BUTTONS[code], version, state, presses, shown if shown else None, people, _level(presses, shown),
        ))
    hidden = [cell for cell in cells if cell.state == "hidden"]
    if len(hidden) == 1:
        published = [cell for cell in cells if cell.state in {"value", "zero"} and cell.people]
        if len(published) == 1:
            cells = [
                MenuCell(cell.code, cell.label, "", "hidden", None, None, None, 0)
                if cell is published[0] else cell
                for cell in cells
            ]
    return tuple(cells)


def _accumulate(frame: Frame, scope: ReadScope, goal: str, channel: str | None):
    bucket: dict[tuple[str, str, str], list] = {}
    people_by_screen: dict[str, set[int]] = {}
    people_by_version: dict[str, set[int]] = {}
    days_by_version: dict[str, list[date]] = {}

    def slot(screen: str, button: str, version: str):
        key = (screen, button, version)
        if key not in bucket:
            bucket[key] = [0, set(), 0, set()]
        return bucket[key]

    for row in frame.rows:
        if not _in_period(row, scope) or (channel is not None and row.channel != channel):
            continue
        if row.button not in _BUTTONS:
            continue
        version = row.ui_version if row.ui_version and _VERSION.fullmatch(row.ui_version) else ""
        if not version:
            continue
        screen = _screen(row.screen)
        people_by_version.setdefault(version, set()).add(row.person)
        if row.entry_type == "button_shown" and row.goal in (None, "", goal):
            item = slot(screen, row.button, version)
            item[2] += 1
            item[3].add(row.person)
            people_by_screen.setdefault(screen, set()).add(row.person)
        elif row.goal == goal and row.entry_type in _PRESS:
            item = slot(screen, row.button, version)
            item[0] += 1
            item[1].add(row.person)
            people_by_screen.setdefault(screen, set()).add(row.person)
            days_by_version.setdefault(version, []).append(row.on)
    packed = {
        key: (presses, len(press_people), shown, len(shown_people))
        for key, (presses, press_people, shown, shown_people) in bucket.items()
    }
    return packed, people_by_screen, people_by_version, days_by_version


def _person_groups(cohort) -> tuple[int, ...]:
    return (
        cohort.people,
        cohort.eligible_people,
        cohort.converted_people,
        cohort.nonconverted_people,
    )


def _small_people(cohort) -> bool:
    """Любая малая группа людей, включая дополнение «не дошли»."""
    return any(0 < value < THRESHOLD for value in _person_groups(cohort))


def _window(days: list[date]) -> tuple[date, date] | None:
    if not days:
        return None
    return min(days), max(days)


def _same_window(left: list[date], right: list[date]) -> bool:
    one, two = _window(left), _window(right)
    if one is None or two is None:
        return False
    return (one[1] - one[0]) == (two[1] - two[0])


def _side(cohort, days: list[date], people: int | None, attempts: int | None, parts: list[int | None]) -> VersionSide:
    """Числитель — люди, которые дошли, не число успешных попыток одного человека.

    Если мала любая группа людей или маска уже спрятала долю, попытки, медиана,
    конверсия и дополнение не публикуются: из разницы их нельзя восстановить.
    """
    eligible, converted = parts[0], parts[1]
    complement = parts[2] if len(parts) > 2 else None
    leaked = (
        _small_people(cohort)
        or eligible is None
        or converted is None
        or complement is None
        or people is None
        or attempts is None
    )
    period = _format_period(days)
    if leaked:
        return VersionSide(
            version=cohort.version,
            label=cohort.version,
            people=None if people is None or 0 < cohort.people < THRESHOLD else people,
            attempts=None,
            eligible=None,
            converted=None,
            numerator=None,
            denominator=None,
            percent="—",
            median_steps="—",
            period=period,
        )
    gap = eligible - converted
    if gap != 0 and gap < THRESHOLD:
        return VersionSide(
            version=cohort.version,
            label=cohort.version,
            people=people,
            attempts=None,
            eligible=None,
            converted=None,
            numerator=None,
            denominator=None,
            percent="—",
            median_steps="—",
            period=period,
        )
    return VersionSide(
        version=cohort.version,
        label=cohort.version,
        people=people,
        attempts=attempts,
        eligible=eligible,
        converted=converted,
        numerator=converted,
        denominator=eligible,
        percent=_percent(converted, eligible),
        median_steps=_steps(cohort.median_steps, people),
        period=period,
    )


def build_menu(frame: Frame, scope: ReadScope, goal: str, channel: str | None, query: dict) -> MenuReport:
    """Публичная модель меню. `channel` пустой — сравнение версий не считается."""
    safe_goal = goal if goal in _GOALS else ""
    safe_channel = channel if channel in _CHANNELS else None
    params = _clean_query(query if isinstance(query, dict) else {}, scope.cities)
    if safe_goal:
        params["goal"] = safe_goal
    else:
        params.pop("goal", None)
    if safe_channel:
        params["channel"] = safe_channel
    else:
        params.pop("channel", None)
    params["view"] = "menu"
    selected_menu = params.get("menu")
    # Сигнал живёт на строке «Показать пути», а не на всей тепловой карте.
    params.pop("signal", None)
    scan = collect_attempts(frame, scope, safe_goal or goal, safe_channel)
    report = pack_attempts(
        frame, scope, safe_goal or goal, safe_channel, scan.tries, scan.orphans, scan.orphan_people,
    )
    packed, people_by_screen, people_by_version, days_by_version = _accumulate(
        frame, scope, safe_goal or goal, safe_channel,
    )
    public_versions = {
        version for version, people in people_by_version.items() if len(people) >= THRESHOLD
    }

    by_screen: dict[str, dict] = {}
    for (screen, button, version), counts in packed.items():
        by_screen.setdefault(screen, {})[(button, version)] = counts
    groups: list[MenuGroup] = []
    for screen in sorted(by_screen, key=lambda code: (code == "other", _SCREENS.get(code, "Другое"))):
        distinct = len(people_by_screen.get(screen, ()))
        if 0 < distinct < THRESHOLD:
            continue
        if selected_menu and screen != selected_menu:
            continue
        cells = _cells_for(by_screen[screen], public_versions)
        if not cells:
            continue
        label = _SCREENS.get(screen, "Другое")
        groups.append(MenuGroup(screen if screen in _SCREENS else "other", label, cells))

    versions = tuple(
        item.version for item in report.versions
        if item.version in public_versions
        and _VERSION.fullmatch(item.version or "")
        and item.version not in {"unknown", "mixed"}
    )
    left = params.get("left", "")
    right = params.get("right", "")
    if left not in versions:
        left = ""
        params.pop("left", None)
    if right not in versions:
        right = ""
        params.pop("right", None)
    diagnosis = diagnose_frame(
        frame, scope, safe_goal or goal, safe_channel, report, scan.tries, scan=scan,
    )
    cohort_people = _keep(diagnosis.people) if diagnosis.people else 0
    signals: list[SignalRow] = []
    for item in diagnosis.signals:
        # Порог по людям закрывает и случаи, и базу. База — попытки цели (item.base), не люди.
        people = _keep(item.people) if item.people else 0
        attempts = _keep(item.attempts) if people is not None else None
        base = _keep(item.base) if people is not None else None
        if attempts is not None and base is not None and 0 < abs(base - attempts) < THRESHOLD:
            attempts = None
            base = None
        if people is not None and cohort_people is not None and 0 < abs(cohort_people - people) < THRESHOLD:
            people = None
            attempts = None
            base = None
        if people is None:
            attempts = None
            base = None
        signals.append(SignalRow(
            item.code,
            _SIGNALS.get(item.code, "Сигнал"),
            attempts,
            people,
            base,
            _href(_with(params, view="paths", signal=item.code if item.code in SIGNAL_CODES else "")),
        ))

    need_channel = safe_channel is None
    if need_channel or not left or not right or left == right:
        if need_channel:
            reason = _REASONS["channel"]
        elif len(versions) < 2:
            reason = "В этом канале меньше двух версий. Сравнивать нечего."
        else:
            reason = "Выберите две разные версии одного канала."
        comparison = VersionCompare(False, reason, None, None, None)
    else:
        delta = compare_versions(report, left, right)
        found = {item.version: item for item in report.versions}
        one, two = found[left], found[right]
        left_days = days_by_version.get(left, [])
        right_days = days_by_version.get(right, [])
        left_people, right_people = _mask_pair(one.people, two.people)
        left_parts = _mask_partition([one.eligible_people, one.converted_people, one.nonconverted_people])
        right_parts = _mask_partition([two.eligible_people, two.converted_people, two.nonconverted_people])
        # Пара одинаковых долей между версиями тоже не должна вычитаться.
        for index in range(3):
            pair = _mask_pair(left_parts[index] or 0, right_parts[index] or 0)
            if (left_parts[index] or 0) and pair[0] is None:
                left_parts = [None if part else 0 for part in (one.eligible_people, one.converted_people, one.nonconverted_people)]
            if (right_parts[index] or 0) and pair[1] is None:
                right_parts = [None if part else 0 for part in (two.eligible_people, two.converted_people, two.nonconverted_people)]
        left_attempts, right_attempts = _mask_pair(one.attempts, two.attempts)
        if left_people is None or _small_people(one):
            left_attempts = None
        if right_people is None or _small_people(two):
            right_attempts = None
        left_side = _side(one, left_days, left_people, left_attempts, left_parts)
        right_side = _side(two, right_days, right_people, right_attempts, right_parts)
        same_shape = (
            bool(safe_channel)
            and report.start_channel == safe_channel
            and bool(report.method_version)
            and one.conversion_den is not None
            and two.conversion_den is not None
            and _same_window(left_days, right_days)
            and left_side.period != "—"
            and right_side.period != "—"
        )
        points = None
        ready = bool(
            same_shape
            and delta.compatible
            and not _small_people(one)
            and not _small_people(two)
            and left_side.percent != "—"
            and right_side.percent != "—"
            and left_side.attempts is not None
            and right_side.attempts is not None
            and left_side.median_steps != "—"
        )
        if ready and delta.points is not None and left_people is not None and right_people is not None:
            points = f"{delta.points:+.1f}".replace(".", ",")
        if not same_shape and not _same_window(left_days, right_days):
            reason = _REASONS["period"]
        elif not same_shape and report.start_channel != safe_channel:
            reason = _REASONS["channel"]
        elif not same_shape and not report.method_version:
            reason = _REASONS["method"]
        else:
            reason = None if ready else _REASONS.get(delta.reason or "", _REASONS["missing"])
        if ready:
            reason = "Разница показывает расхождение конверсии, а не причину изменения."
        comparison = VersionCompare(ready, reason, points, left_side, right_side)

    menu_base = _with(params, menu="")
    menus = [Choice("", "Все меню", _href(menu_base), selected_menu is None)]
    for code, label in _SCREENS.items():
        if code not in by_screen or 0 < len(people_by_screen.get(code, ())) < THRESHOLD:
            continue
        menus.append(Choice(code, label, _href(_with(params, menu=code)), code == selected_menu))

    def version_choices(slot: str, current: str) -> tuple[Choice, ...]:
        rows = [Choice("", "Не выбрана", _href(_with(params, **{slot: ""})), current == "")]
        for version in versions:
            rows.append(Choice(version, version, _href(_with(params, **{slot: version})), version == current))
        return tuple(rows)

    channels = tuple(
        Choice(code, label, _href(_with(params, channel=code, view="menu")), code == safe_channel)
        for code, label in _CHANNELS.items()
    )
    hidden = tuple((key, params[key]) for key in _KEYS if key not in {"menu", "left", "right"} and params.get(key))
    return MenuReport(
        goal_label=_GOALS.get(safe_goal, "Цель"),
        channel_label=_CHANNELS.get(safe_channel or "", "Канал не выбран"),
        need_channel=need_channel,
        groups=tuple(groups),
        signals=tuple(signals),
        comparison=comparison,
        menus=tuple(menus),
        left_choices=version_choices("left", left),
        right_choices=version_choices("right", right),
        channel_choices=channels,
        hidden=hidden,
        paths_href=_href(_with(params, view="paths")),
        empty=not groups and report.people == 0,
    )
