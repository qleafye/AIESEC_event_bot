"""Phase 15 Plan 03 (STAT-01/STAT-04): все агрегаты дашборда — read-only, без ПД (D-17),
без кэша (D-16), считаются на лету на каждый запрос.

Каждая публичная функция — `f(conn, *, scope) -> dict|list`, где `conn` — открытое
`dashboard.db.read_conn(...)` подключение (`sqlite3.Connection`, `row_factory=sqlite3.Row`),
а `scope` — `Scope(city, season)`. Значения в SQL — ТОЛЬКО через `?`-параметры; имя колонки
для `breakdown()` — только из белого списка `ALLOWED_BREAKDOWNS` (T-15-03-02).

Этот модуль сознательно НЕ импортирует `domain/cities.py`/`database.db`/`domain/settings/schema.py` —
все они тянут `aiosqlite`/`aiogram`-адъянсентные модули бота, а дашборд — отдельный процесс
с отдельным (синхронным, read-only) подключением. Резолв города по умолчанию и дефолты
настроек поэтому продублированы здесь, по СЫРОЙ таблице `cities`/`bot_settings`, а не через
импорт registry-модулей бота (см. 15-CONTEXT.md `<interfaces>`). Дрейф дефолтов от
`settings_schema.SETTINGS_SCHEMA` ловит тест (`tests/test_dashboard_queries.py`), сам этот
файл `settings_schema` не импортирует.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

import shared.arrival_stats as arrival_stats
import shared.enroll_stats as enroll_stats
from dashboard.amb_tiers_block import amb_tiers_block as _amb_tiers_block
from dashboard.timeutil import msk_now


@dataclass(frozen=True)
class Scope:
    """city=None -> все города; season=None -> текущий сезон (D-13)."""
    city: str | None = None
    season: str | None = None


# Дефолты продублированы из settings_schema.SETTINGS_SCHEMA — дашборд не может импортировать
# тот модуль (тянет aiosqlite через database.db). Дрейф ловит
# test_dashboard_flags_defaults_match_settings_schema.
_SETTING_DEFAULTS = {
    "dashboard_block_funnel": "on",
    "dashboard_block_dynamics": "on",
    "dashboard_block_universities": "on",
    "dashboard_block_sources": "on",
    "dashboard_block_courses": "on",
    "dashboard_block_study_fields": "on",
    "dashboard_block_dropout": "on",
    "dashboard_block_utm": "on",
    "dashboard_block_months": "on",
    "dashboard_block_game": "off",
    "dashboard_block_referrals": "on",
    "dashboard_block_delegations": "off",
    "dashboard_block_it3plus": "off",
    "dashboard_block_case_optin": "off",
    "dashboard_block_polls": "on",
    # Phase 32 (32-09, D-33/D-34): срез амбассадоров и волн — по умолчанию выключен, как и
    # dashboard_block_game, чтобы прод любого события, ещё не дошедшего до этой фазы, не
    # менялся ни на бит.
    "dashboard_block_ambassadors": "off",
    "payment_enabled": "off",
    "event_city_enabled": "off",
    "event_name": None,
    "event_season": None,
    # Phase 31 (31-03, D-15): общий рубильник модуля правил автоотказа — по умолчанию
    # выключен, ступень воронки/разбивка по правилам (31-07, D-27) гейтятся ИМЕННО этим
    # флагом, та же дисциплина, что у payment_enabled/ступени «Оплатили».
    "reject_rules_enabled": "off",
}


def _where(parts: list[str]) -> str:
    """`parts` — уже готовые условия (без AND/WHERE) — просто склеивает их."""
    return f" WHERE {' AND '.join(parts)}" if parts else ""


def _scalar(conn, sql: str, params=()):
    row = conn.execute(sql, params).fetchone()
    return row[0] if row is not None else None


# ── bot_settings / дефолты блоков ────────────────────────────────────────────────────────

def dashboard_flags(conn) -> dict:
    """`dashboard_block_*`/`payment_enabled`/`event_city_enabled`/`event_name`/`event_season`
    из `bot_settings`, с дефолтами `_SETTING_DEFAULTS` для отсутствующих ключей."""
    keys = tuple(_SETTING_DEFAULTS)
    placeholders = ", ".join("?" for _ in keys)
    rows = conn.execute(
        f"SELECT key, value FROM bot_settings WHERE key IN ({placeholders})", keys
    ).fetchall()
    values = {row["key"]: row["value"] for row in rows}
    return {key: values.get(key, _SETTING_DEFAULTS[key]) for key in keys}


def payment_on(conn, scope: Scope, flags: dict) -> bool:
    """Городской флаг оплаты поверх общего значения в срезе одного города."""
    general = flags.get("payment_enabled")
    city = scope.city
    if not city or city == "*" or flags.get("event_city_enabled") != "on":
        return general == "on"
    local = _scalar(
        conn,
        "SELECT value FROM bot_settings WHERE key = ? "
        "AND EXISTS (SELECT 1 FROM cities WHERE code = ?)",
        (f"payment_enabled__city__{city}", city),
    )
    return (local or general) == "on"


# Блоки, у которых город страницы уже есть в чтении. «Источники» и «UTM» сюда не входят:
# сравнение событий города не держит. Образ дашборда без пакета `domain` смотрит этот набор;
# если реестр импортируется, правда — флаг `per_city`.
_PAGE_CITY_BLOCKS = frozenset({
    "dashboard_block_ambassadors",
    "dashboard_block_case_optin",
    "dashboard_block_courses",
    "dashboard_block_delegations",
    "dashboard_block_dropout",
    "dashboard_block_dynamics",
    "dashboard_block_funnel",
    "dashboard_block_game",
    "dashboard_block_it3plus",
    "dashboard_block_months",
    "dashboard_block_polls",
    "dashboard_block_referrals",
    "dashboard_block_study_fields",
    "dashboard_block_universities",
})


def _block_is_per_city(key: str) -> bool:
    try:
        import importlib
        schema = importlib.import_module("domain.settings.schema").SETTINGS_SCHEMA
    except ImportError:
        return key in _PAGE_CITY_BLOCKS
    return bool(schema.get(key, {}).get("per_city"))


def dashboard_block_on(conn, key: str, city, general) -> bool:
    """Тумблер блока страницы. Пустой город, «*», выключенный модуль и пустое поле
    города — общее значение. Ключ без `per_city` город не читает."""
    shared = "off" if general is None or not str(general).strip() else str(general).strip()
    if not _block_is_per_city(key):
        return shared == "on"
    if not city or city == "*":
        return shared == "on"
    enabled = conn.execute(
        "SELECT value FROM bot_settings WHERE key = 'event_city_enabled'"
    ).fetchone()
    if enabled is None or str(enabled["value"] or "").strip() != "on":
        return shared == "on"
    row = conn.execute(
        "SELECT value FROM bot_settings WHERE key = ?",
        (f"{key}__city__{city}",),
    ).fetchone()
    if row is None or row["value"] is None:
        return shared == "on"
    raw = str(row["value"]).strip()
    if not raw or raw == "*":
        return shared == "on"
    return raw == "on"


_REJECT_CITY_SEP = "__city__"
_REJECT_ALL = "*"


def _reject_master_raw(conn, city, general=None) -> str:
    """Сырая строка мастера. Один город: непустое поле, иначе общая строка.
    Без города и «*» — общая. Пустая строка города общим значением не считается выключением."""
    if general is None:
        general = dashboard_flags(conn).get("reject_rules_enabled")
    shared = "off" if general is None or not str(general).strip() else str(general)
    if not city or city == _REJECT_ALL:
        return shared
    row = conn.execute(
        "SELECT value FROM bot_settings WHERE key = ?",
        (f"reject_rules_enabled{_REJECT_CITY_SEP}{city}",),
    ).fetchone()
    if row is None or row["value"] is None:
        return shared
    raw = str(row["value"]).strip()
    if not raw or raw == _REJECT_ALL:
        return shared
    return raw


def _on_cities_sql(conn, codes, on_codes) -> tuple[str, tuple]:
    """Условие «заявка этого города». Город по умолчанию забирает пустой event_city."""
    default = _default_city_code(conn)
    clauses: list[str] = []
    params: list = []
    if default in on_codes:
        others = [code for code in codes if code != default]
        if others:
            marks = ", ".join("?" for _ in others)
            clauses.append(f"(event_city IS NULL OR event_city NOT IN ({marks}))")
            params.extend(others)
        else:
            clauses.append("1")
    named = [code for code in on_codes if code != default]
    if named:
        marks = ", ".join("?" for _ in named)
        clauses.append(f"event_city IN ({marks})")
        params.extend(named)
    if not clauses:
        return "0", ()
    return "(" + " OR ".join(clauses) + ")", tuple(params)


def _reject_city_limit(conn):
    """Страница всех городов. None — городов нет, читается общая строка.
    True — мастер включён у каждого города, сужать выборку не нужно.
    False — ни у одного. Кортеж — только города со своим включённым мастером.
    Пустое поле города берёт общую строку. Сосед со своим «вкл» чужой город не зажигает."""
    codes = _known_city_codes(conn)
    if not codes:
        return None
    general = dashboard_flags(conn).get("reject_rules_enabled")
    on_codes = [code for code in codes if _reject_master_raw(conn, code, general) == "on"]
    if not on_codes:
        return False
    if len(on_codes) == len(codes):
        return True
    return _on_cities_sql(conn, codes, on_codes)


def reject_master_on(conn, city) -> bool:
    """Мастер страницы. Город страницы уже в scope: пустое поле = общая строка."""
    general = dashboard_flags(conn).get("reject_rules_enabled")
    if city:
        return _reject_master_raw(conn, city, general) == "on"
    limit = _reject_city_limit(conn)
    if limit is None:
        return _reject_master_raw(conn, None, general) == "on"
    return bool(limit)


def _current_event_season(conn) -> str | None:
    row = conn.execute(
        "SELECT value FROM bot_settings WHERE key = 'event_season'"
    ).fetchone()
    return row["value"] if row is not None else None


def season_options(conn) -> list[dict]:
    """Текущий сезон (из `event_season`, если задан) первым и помечен `current=True`, затем
    прочие непустые `users.season`, отсортированные по значению."""
    current = _current_event_season(conn)
    rows = conn.execute(
        "SELECT DISTINCT season FROM users "
        "WHERE season IS NOT NULL AND TRIM(season) != '' ORDER BY season"
    ).fetchall()
    seen: set[str] = set()
    options: list[dict] = []
    if current:
        options.append({"value": current, "label": current, "current": True})
        seen.add(current)
    for row in rows:
        season = row["season"]
        if season in seen:
            continue
        options.append({"value": season, "label": season, "current": False})
        seen.add(season)
    return options


def city_options(conn) -> list[dict]:
    """Включённые города из `cities`, по `sort_order` — пусто, если `event_city_enabled`
    выключен (D-19 не заводит отдельного тумблера свитчера — читаем сам master-флаг)."""
    flags = dashboard_flags(conn)
    if flags.get("event_city_enabled") != "on":
        return []
    rows = conn.execute(
        "SELECT code, label FROM cities WHERE enabled = 1 ORDER BY sort_order ASC, code ASC"
    ).fetchall()
    return [{"code": row["code"], "label": row["label"]} for row in rows]


# ── резолв города по умолчанию (повторяет cities.default_city_code/normalize_city, но по
# сырой таблице — этот модуль не импортирует domain/cities.py, см. модульный докстринг) ──────────

def _default_city_code(conn) -> str:
    configured = os.environ.get("EVENT_CITY_DEFAULT", "msk")
    row = conn.execute("SELECT code FROM cities WHERE code = ?", (configured,)).fetchone()
    if row is not None:
        return configured
    row = conn.execute(
        "SELECT code FROM cities ORDER BY sort_order ASC, code ASC LIMIT 1"
    ).fetchone()
    if row is not None:
        return row["code"]
    return "msk"


def _known_city_codes(conn) -> list[str]:
    rows = conn.execute("SELECT code FROM cities ORDER BY sort_order ASC, code ASC").fetchall()
    return [row["code"] for row in rows]


def _city_fragment(conn, code: str) -> tuple[str, list]:
    """Параметризованный фрагмент для ОДНОГО конкретного города (не для `city=None` —
    это ветвит `_city_sql`). Город по умолчанию описан ИСКЛЮЧЕНИЕМ прочих известных кодов
    (ловит `event_city IS NULL` и любой мусорный/незнакомый код), любой другой город —
    равенством — ровно ветка `exclude` в `database.db._city_clause`."""
    default_code = _default_city_code(conn)
    if code == default_code:
        others = [c for c in _known_city_codes(conn) if c != default_code]
        if not others:
            return "event_city = ?", [code]
        placeholders = ", ".join("?" for _ in others)
        return f"(event_city IS NULL OR event_city NOT IN ({placeholders}))", others
    return "event_city = ?", [code]


def _city_sql(conn, city: str | None) -> tuple[str, list]:
    if city is None:
        return "", []
    return _city_fragment(conn, city)


def _season_sql(conn, season: str | None) -> tuple[str, list]:
    """`season=None` -> текущий сезон (D-13): `season IS NULL OR season = <event_season>`.
    Именованный сезон -> равенство."""
    if season is None:
        current = _current_event_season(conn)
        return "(season IS NULL OR season = ?)", [current]
    return "season = ?", [season]


def _scope_sql(conn, scope: Scope) -> tuple[list[str], tuple]:
    """Общий помощник для `users`/`reg_events` — обе таблицы называют колонки одинаково
    (`event_city`, `season`), поэтому один и тот же фрагмент годится для обеих."""
    city_frag, city_params = _city_sql(conn, scope.city)
    season_frag, season_params = _season_sql(conn, scope.season)
    parts = [p for p in (city_frag, season_frag) if p]
    params = tuple(city_params) + tuple(season_params)
    return parts, params


def _event_scope_sql(conn, scope: Scope) -> tuple[list[str], tuple]:
    """Вариант `_scope_sql` для верха воронки в `reg_events` (квик 260914-tj3): `/start`
    ещё не знает города — он выбирается позже, внутри анкеты, — поэтому у события `start`
    `event_city` всегда `NULL`. Обычный `_city_sql` в скоупе НЕ города по умолчанию
    (`event_city = ?`) отсекал бы такие строки целиком: на проде это роняло `starts` метки
    website_2 с честных 179 до 51 в скоупе конкретного города — событие есть, просто оно
    ещё не приписано ни одному городу.

    Единственное отличие от `_scope_sql` — городская часть смягчена: `event_city IS NULL`
    считается «в скоупе» для ЛЮБОГО города, не только для города по умолчанию (у которого
    `event_city IS NULL` и так входит в исключающую ветку `_city_fragment`, оборачивать
    нечего — проверка `"IS NULL" not in city_frag` это и ловит). Сезонная часть не меняется:
    сезон в deep-link уже есть на старте (`_season_sql` применяется как обычно).

    Используется ТОЛЬКО в `utm_table` для `starts`/`form_started` — не путать со
    `_scope_sql`, который используют `funnel()`/`kpi_row()`/остальные функции модуля;
    их поведение (и поведение `_scope_sql` для других вызовов внутри `utm_table`,
    т.е. подсчёт заявок по `users`) этот хелпер не меняет."""
    city_frag, city_params = _city_sql(conn, scope.city)
    if city_frag and "IS NULL" not in city_frag:
        city_frag = f"({city_frag} OR event_city IS NULL)"
    season_frag, season_params = _season_sql(conn, scope.season)
    parts = [p for p in (city_frag, season_frag) if p]
    params = tuple(city_params) + tuple(season_params)
    return parts, params


# ── KPI-строка (D-06/D-14/D-16) ──────────────────────────────────────────────────────────

def format_processing_time(minutes: float | None) -> str:
    """Человеческая подпись для «среднего времени обработки заявки».

    Подписи — для человека, не для машины: единицы сокращены (`мин`/`ч`/`д`) и склонений
    не требуют. `"—"` означает ОДНОВРЕМЕННО «решений ещё нет» (minutes is None) И «данные
    битые» (отрицательное значение) — менеджеру эти два случая различать незачем, оба
    читаются как «метрику показать нечем»."""
    if minutes is None or minutes < 0:
        return "—"
    if minutes < 1:
        return "меньше минуты"
    # Форма (минуты/часы/дни) выбирается по СЫРОМУ значению, число внутри — по округлённому
    # (`total`): иначе, например, 59.6 (< 60 сырых минут) после округления до 60 попало бы в
    # форму «1 ч» вместо ожидаемой «60 мин» — округление меняет число, но не форму подписи.
    total = round(minutes)
    if minutes < 60:
        return f"{total} мин"
    if minutes < 1440:
        hours, mins = divmod(total, 60)
        return f"{hours} ч" if mins == 0 else f"{hours} ч {mins} мин"
    days, hours = divmod(total, 1440)
    hours = hours // 60
    return f"{days} д" if hours == 0 else f"{days} д {hours} ч"


def _avg_processing_minutes(conn, parts: list[str], params: tuple) -> float | None:
    """Среднее число минут от `users.registration_date` до последнего НЕ отменённого решения
    в `application_decisions` (в скоупе `parts`/`params`, уже посчитанном `_scope_sql` —
    вызывать `_scope_sql` здесь повторно не нужно, `kpi_row` считает его один раз).

    Почему запрос устроен именно так:
    - `MAX(decided_at)` по строковым датам формата `YYYY-MM-DD HH:MM:SS` — лексикографический
      порядок совпадает с хронологическим, отдельный парсинг не нужен;
    - фильтр `undone_at IS NULL` стоит ВНУТРИ подзапроса, а не снаружи: снаружи он выбирал бы
      максимум по ВСЕМ решениям и потом отбрасывал строку целиком — делегат с отменённым
      ПОЗДНИМ решением молча выпал бы из среднего вместо того, чтобы учесть более раннее
      не-отменённое;
    - `julianday(d.decided_at) >= julianday(users.registration_date)` — повторная регистрация
      делегата (новый сезон) переписывает `users.registration_date`/`season` НА МЕСТЕ
      (`database/db.py`, `registration_date=excluded.registration_date` в UPSERT), но старые
      строки `application_decisions` остаются как были. Без этого условия делегат, ещё не
      получивший решения в НОВОМ сезоне, подхватывал бы своё решение из ПРОШЛОГО — разница
      дат уходила бы в минус и молча тянула среднее вниз. Решения раньше текущей регистрации
      исключаются целиком, а не только из финального агрегата;
    - фрагменты `parts` не квалифицированы именем таблицы — в этом JOIN `event_city`/
      `season`/`registration_date` есть только у `users`, `telegram_id` квалифицирован явно;
    - `julianday()` вернёт NULL на битой дате, `AVG` такие строки пропускает — одна кривая
      строка не роняет метрику (тот же fail-soft, что у `_month_label`);
    - `AVG` по пустому множеству даёт NULL — это и есть «решений нет».
    """
    date_parts = parts + [
        "registration_date IS NOT NULL",
        "TRIM(registration_date) != ''",
        "julianday(d.decided_at) >= julianday(users.registration_date)",
    ]
    sql = (
        "SELECT AVG((julianday(d.decided_at) - julianday(users.registration_date)) * 1440.0) "
        "FROM users JOIN (SELECT telegram_id, MAX(decided_at) AS decided_at "
        "FROM application_decisions WHERE undone_at IS NULL "
        "GROUP BY telegram_id) d ON d.telegram_id = users.telegram_id"
        f"{_where(date_parts)}"
    )
    value = _scalar(conn, sql, params)
    return round(value, 1) if value is not None else None


def _avg_game_review_minutes(conn, parts: list[str], params: tuple) -> float | None:
    """Среднее число минут от `game_submissions.submitted_at` до `reviewed_at` (решение
    менеджера по сдаче задания), в скоупе `parts`/`params`, уже посчитанном `_scope_sql`
    (вызывать `_scope_sql` здесь повторно не нужно, `kpi_row` считает его один раз).

    Почему запрос устроен именно так:
    - решение сдачи = непустой `reviewed_at`, а не `status IN ('approved', 'rejected')`:
      статус может смениться и без штампа времени в старых строках, а без штампа считать
      нечего — фильтр по `reviewed_at` и есть определение «решение принято»;
    - скоуп берётся JOIN'ом на `users`, потому что у `game_submissions` нет ни `event_city`,
      ни `season`; фрагменты `parts` не квалифицированы — эти колонки есть только у `users`,
      а `telegram_id`/`user_id` квалифицированы явно;
    - `julianday(s.reviewed_at) >= julianday(s.submitted_at)` отсекает отрицательные разницы
      (перерешённая/перенесённая строка) — иначе они молча тянули бы среднее вниз, тот же
      приём, что в `_avg_processing_minutes`;
    - `AVG` по пустому множеству даёт NULL — это и есть «решений нет».
    """
    review_parts = parts + [
        "s.reviewed_at IS NOT NULL",
        "TRIM(s.reviewed_at) != ''",
        "julianday(s.reviewed_at) >= julianday(s.submitted_at)",
    ]
    sql = (
        "SELECT AVG((julianday(s.reviewed_at) - julianday(s.submitted_at)) * 1440.0) "
        "FROM game_submissions s JOIN users ON users.telegram_id = s.user_id"
        f"{_where(review_parts)}"
    )
    value = _scalar(conn, sql, params)
    return round(value, 1) if value is not None else None


def _not_walkin_sql(conn) -> str | None:
    """D-41: walk-in без решения (короткая анкета у стойки) — не очередь менеджера. Колонку
    читаем через PRAGMA: дашборд, поднятый раньше бота, не падает на старой схеме."""
    if any(r["name"] == "onsite_kind" for r in conn.execute("PRAGMA table_info(users)")):
        return "COALESCE(onsite_kind, '') != 'walkin'"
    return None


def _pending_parts(conn, parts: list[str]) -> list[str]:
    """`status = ?` («pending») + «не walk-in» — «На модерации» = очередь менеджера."""
    not_walkin = _not_walkin_sql(conn)
    return parts + ["status = ?"] + ([not_walkin] if not_walkin else [])


def past_season_block(conn, scope: Scope) -> dict | None:
    """Плитка «Были в прошлом сезоне»: одобренные делегаты прошлых сезонов, которые ещё не
    подали анкету на текущий (`not_returned`), и сколько уже вернулись (`returned`).

    `None` — плитки нет: сезон мероприятия не задан, выбран не текущий сезон, либо прошлых
    сезонов в базе нет. Повторная регистрация перезаписывает `season` текущим, а прошлый
    уходит в `prev_season` — по нему считаем вернувшихся (как `get_returning_count` в боте).

    Город: у импортированных делегатов `event_city` обычно NULL, а `city` — текст анкеты
    («Москва и МО»). Поэтому строка относится к городу, если `event_city` равен коду города
    либо `event_city` пуст, а текст `city` начинается с названия города из `cities`."""
    current = _current_event_season(conn)
    if not current:
        return None
    if scope.season is not None and scope.season != current:
        return None

    city_parts: list[str] = []
    city_params: list = []
    if scope.city is not None:
        row = conn.execute("SELECT label FROM cities WHERE code = ?", (scope.city,)).fetchone()
        label = (row["label"] or "").strip() if row is not None else ""
        # В label на проде бывает дата: «Москва, 30-31 октября» — берём базовое имя города.
        label = re.split(r",| \(| —", label, maxsplit=1)[0].strip()
        if label:
            escaped = label.replace("!", "!!").replace("%", "!%").replace("_", "!_")
            city_parts.append(
                "(event_city = ? OR (event_city IS NULL AND TRIM(city) LIKE ? ESCAPE '!'))"
            )
            city_params = [scope.city, escaped + "%"]
        else:
            city_parts.append("event_city = ?")
            city_params = [scope.city]

    not_returned = _scalar(
        conn,
        "SELECT COUNT(*) FROM users"
        + _where(["season IS NOT NULL", "season != ?", "status = ?"] + city_parts),
        tuple([current, "approved"] + city_params),
    ) or 0
    returned = _scalar(
        conn,
        "SELECT COUNT(*) FROM users"
        + _where(
            ["season = ?", "prev_season IS NOT NULL", "TRIM(prev_season) != ''", "prev_season != ?"]
            + city_parts
        ),
        tuple([current, current] + city_params),
    ) or 0
    if not_returned == 0 and returned == 0:
        return None
    past = conn.execute(
        "SELECT season FROM users WHERE season IS NOT NULL AND season != ? "
        "GROUP BY season ORDER BY COUNT(*) DESC LIMIT 1",
        (current,),
    ).fetchone()
    return {
        "not_returned": int(not_returned),
        "returned": int(returned),
        "past_season": past["season"] if past is not None else None,
    }


def kpi_row(conn, scope: Scope, *, include_statuses: bool = False) -> dict:
    parts, params = _scope_sql(conn, scope)

    not_walkin = _not_walkin_sql(conn)
    walkin_case = (
        f"WHEN status = 'pending' AND NOT ({not_walkin}) THEN 'pending_walkin' "
        if not_walkin else ""
    )
    # Итог и его состав читаются одним запросом, даже когда менеджер меняет статусы.
    rows = conn.execute(
        "SELECT CASE "
        + walkin_case
        + "WHEN status IN ('pending', 'approved', 'rejected', 'waitlist') THEN status "
        + "ELSE 'other' END AS bucket, COUNT(*) AS count "
        + f"FROM users{_where(parts)} GROUP BY bucket",
        params,
    )
    statuses = dict(rows)
    total = sum(statuses.values())

    now = msk_now()
    today = now.strftime("%Y-%m-%d")
    week_start = (now - timedelta(days=6)).strftime("%Y-%m-%d")
    prev_week_start = (now - timedelta(days=13)).strftime("%Y-%m-%d")
    prev_week_end = (now - timedelta(days=7)).strftime("%Y-%m-%d")

    today_count = _scalar(
        conn,
        f"SELECT COUNT(*) FROM users{_where(parts + ['substr(registration_date, 1, 10) = ?'])}",
        params + (today,),
    ) or 0
    week_count = _scalar(
        conn,
        f"SELECT COUNT(*) FROM users{_where(parts + ['substr(registration_date, 1, 10) >= ?'])}",
        params + (week_start,),
    ) or 0
    prev_week_count = _scalar(
        conn,
        f"SELECT COUNT(*) FROM users"
        f"{_where(parts + ['substr(registration_date, 1, 10) >= ?', 'substr(registration_date, 1, 10) <= ?'])}",
        params + (prev_week_start, prev_week_end),
    ) or 0

    # Одобрение снимает `auto_reject_rule_ids` с заявки, строка в `auto_reject_log` остаётся.
    # Считать по текущему status='rejected' нельзя: после массового одобрения на плитке
    # остаются единицы, хотя журнал хранит всех, кого правило когда-либо отклонило.
    has_log = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'auto_reject_log'"
    ).fetchone()
    if has_log is None:
        auto_rejects = 0
    else:
        auto_rejects = _scalar(
            conn,
            "SELECT COUNT(*) FROM users"
            f"{_where(parts + ['telegram_id IN (SELECT telegram_id FROM auto_reject_log)'])}",
            params,
        ) or 0

    tracking_since = _scalar(conn, f"SELECT MIN(ts) FROM reg_events{_where(parts)}", params)
    starts = _scalar(
        conn, f"SELECT COUNT(DISTINCT telegram_id) FROM reg_events{_where(parts + ['event = ?'])}",
        params + ("start",),
    ) or 0
    completed = _scalar(
        conn, f"SELECT COUNT(DISTINCT telegram_id) FROM reg_events{_where(parts + ['event = ?'])}",
        params + ("form_completed",),
    ) or 0
    conversion = round(completed / starts * 100, 1) if starts else None

    processing = _avg_processing_minutes(conn, parts, params)
    # `game_review`/`question_answer` считаются ВСЕГДА (один дешёвый запрос каждый) — гашение
    # соответствующей плитки («Модерация заданий»/«Ответ на вопрос») в шаблоне по наличию
    # `game`/`questions` (не по отдельному чтению тумблера здесь): шаблон показывает плитку,
    # только когда показывается сам блок. Следующему читателю: не «чините» отсутствие проверки
    # `dashboard_block_game`/данных по вопросам в этом запросе.
    game_review = _avg_game_review_minutes(conn, parts, params)
    question_answer = _avg_question_answer_minutes(conn, parts, params)

    # Плитка «На модерации» раздела «Сейчас» (решение владельца 23.09,
    # DASHBOARD-IA-PROPOSAL-260923): сколько заявок ждёт решения менеджера прямо сейчас и
    # сколько ждёт самая старая из них. `ORDER BY julianday(...) ASC LIMIT 1`, а не `MIN`, —
    # та же причина, что у `questions_block`/`game_block`: смешанные форматы дат в
    # `registration_date` сравнивать побайтово нельзя.
    pending_oldest_raw = _scalar(
        conn,
        "SELECT registration_date FROM users"
        f"{_where(_pending_parts(conn, parts))} ORDER BY julianday(registration_date) ASC LIMIT 1",
        params + ("pending",),
    )
    pending_oldest_minutes = None
    if pending_oldest_raw:
        try:
            registered = datetime.fromisoformat(pending_oldest_raw)
        except (ValueError, TypeError):
            # Битый штамп -- не роняем страницу, просто нечем посчитать возраст (тот же
            # fail-soft, что у questions_block/game_block).
            registered = None
        if registered is not None:
            age = (msk_now() - registered).total_seconds() / 60.0
            if age >= 0:
                pending_oldest_minutes = round(age, 1)

    result = {
        "total": total,
        "today": today_count,
        "week": week_count,
        "week_delta": week_count - prev_week_count,
        "auto_rejects": auto_rejects,
        "reg_minus_auto": total - auto_rejects,
        "conversion": conversion,
        "tracking_since": tracking_since,
        "processing_avg_minutes": processing,
        "processing_avg_label": format_processing_time(processing),
        "game_review_avg_minutes": game_review,
        "game_review_avg_label": format_processing_time(game_review),
        "question_answer_avg_minutes": question_answer,
        "question_answer_avg_label": format_processing_time(question_answer),
        "pending": statuses.get("pending", 0),
        # D-41: короткая анкета у стойки без решения — отдельной строкой «ждут на стойке».
        "pending_walkin": statuses.get("pending_walkin", 0),
        "pending_oldest_minutes": pending_oldest_minutes,
        "pending_oldest_label": format_processing_time(pending_oldest_minutes),
    }
    if include_statuses:
        result["statuses"] = statuses
    return result


def funnel_tracking_since(conn) -> str | None:
    """С какого момента `reg_events` вообще ведутся -- НЕ со скоупом (в отличие от
    `kpi_row`'s own `tracking_since`, у которого другая семантика: подпись «Отслеживаем с»
    ДЛЯ ЭТОГО экрана/города, её мы не трогаем). `funnel()` использует это значение, чтобы
    отсечь статусные ступени («На модерации»/«Одобрено»/«Оплатили») по общему началу трекинга
    событий: если сузить отсечку скоупом города, а первое событие в этом городе случилось
    позже общего начала трекинга, статусные ступени резались бы СИЛЬНЕЕ, чем событийные
    (`start`/`form_started`/`form_completed`, которые и так живут только внутри окна
    трекинга) -- воронка снова начала бы врать, только в другую сторону: заниженные статусы
    относительно честных событий. Вопрос здесь один и тот же для всех городов: «с какого
    момента бот вообще ведёт события», а не «когда в этом городе случился первый вход»."""
    return _scalar(conn, "SELECT MIN(ts) FROM reg_events")


# ── супердашборд (Phase 26.1 Plan 01, SD-03): сезонный старт регистрации + статусы ──────────

def registration_start(conn, scope: Scope) -> str | None:
    """`MIN(ts) FROM reg_events`, суженный СЕЗОНОМ ровно так же, как `_season_sql` сужает
    всё остальное. Городская ось намеренно НЕ применяется — ось «день N» общая для события,
    а не для отдельного города (сравниваем сезоны событий, а не города внутри события).

    НЕ путать с соседним `funnel_tracking_since`: тот отвечает «с какого момента бот в этой
    базе ВООБЩЕ ведёт события» и сознательно глобален (его переиспользование сломало бы
    отсечку статусных ступеней воронки — см. его собственный докстринг). Эта функция отвечает
    на другой вопрос — «когда открылось окно регистрации ЭТОГО сезона». В базе, прожившей
    два сезона (возвратные делегаты, Phase 07.3), это разные даты: `funnel_tracking_since`
    держится за самый первый когда-либо отслеженный сезон, а `registration_start` — за
    сезон, выбранный в `scope`. Подмена одной функции другой сдвинула бы всю ось сравнения
    супердашборда на разницу между сезонами. `funnel_tracking_since` НЕ параметризуется
    скоупом умышленно — от его глобальности зависит поведение уже существующей воронки."""
    season_frag, season_params = _season_sql(conn, scope.season)
    parts = [season_frag] if season_frag else []
    return _scalar(conn, f"SELECT MIN(ts) FROM reg_events{_where(parts)}", tuple(season_params))


def status_totals(conn, scope: Scope) -> dict:
    """Итоги `users.status` по скоупу (город+сезон) — один `GROUP BY`, гарантированные ключи
    `pending`/`approved`/`rejected` (отсутствующий статус = 0, а не пропущенный ключ).

    Здесь НЕТ отсечки по `funnel_tracking_since` и не должно быть: эта функция отвечает на
    вопрос «сколько всего заявок в каждом статусе в базе», а не «сколько прошло через
    воронку отслеживаемых событий» — `funnel()` режет ступень «Одобрено» по началу трекинга,
    эта функция — нет, и числа МОГУТ законно разойтись. Это не баг и не расхождение при
    приёмке, а разная семантика двух функций."""
    parts, params = _scope_sql(conn, scope)
    totals = {"pending": 0, "approved": 0, "rejected": 0}
    not_walkin = _not_walkin_sql(conn)
    if not_walkin:
        # D-41: «pending» = очередь менеджера, walk-in без решения ждут у стойки.
        parts = parts + [f"(status != 'pending' OR {not_walkin})"]
    rows = conn.execute(
        f"SELECT status, COUNT(*) AS cnt FROM users{_where(parts)} GROUP BY status", params
    ).fetchall()
    waitlist_n = 0
    seen_waitlist = False
    for row in rows:
        if row["status"] in totals:
            totals[row["status"]] = row["cnt"]
        elif row["status"] == "waitlist":
            seen_waitlist = True
            waitlist_n = row["cnt"]
    # Ключ есть, только если менеджер включил режим или такие заявки уже лежат в скоупе.
    # Иначе словарь остаётся из трёх старых ключей.
    setting = conn.execute(
        "SELECT value FROM bot_settings WHERE key = ?",
        ("apps_waitlist_enabled",),
    ).fetchone()
    if (setting is not None and setting["value"] == "on") or seen_waitlist:
        totals["waitlist"] = waitlist_n
    return totals


# ── воронка (D-07/D-08) ──────────────────────────────────────────────────────────────────

def funnel(conn, scope: Scope) -> list[tuple[str, int]]:
    flags = dashboard_flags(conn)
    parts, params = _scope_sql(conn, scope)
    tracking_since = funnel_tracking_since(conn)

    def _distinct_event_count(event: str) -> int:
        event_parts = parts + ["event = ?"]
        return _scalar(
            conn,
            f"SELECT COUNT(DISTINCT telegram_id) FROM reg_events{_where(event_parts)}",
            params + (event,),
        ) or 0

    def _status_count(status: str) -> int:
        status_parts = _pending_parts(conn, parts) if status == "pending" else parts + ["status = ?"]
        status_params = params + (status,)
        # Отсечка по началу трекинга событий (см. funnel_tracking_since) -- только когда
        # reg_events не пуста. Заявки с пустым registration_date под отсечку НЕ проходят:
        # это верно, такая строка заведомо старше трекинга (иначе registration_date был бы
        # заполнен). Пустая reg_events -> веток отсечки нет вовсе, поведение прежнее.
        if tracking_since is not None:
            status_parts = status_parts + ["registration_date >= ?"]
            status_params = status_params + (tracking_since,)
        return _scalar(
            conn, f"SELECT COUNT(*) FROM users{_where(status_parts)}", status_params
        ) or 0

    stages = [
        ("Зашли", _distinct_event_count("start")),
        ("Начали анкету", _distinct_event_count("form_started")),
        ("Дошли до конца", _distinct_event_count("form_completed")),
        ("На модерации", _status_count("pending")),
    ]
    # Phase 31 (31-07, D-27): ступень «🤖 Автоотказ» ПОСЛЕ «На модерации» и ПЕРЕД «Одобрено»
    # (воронка читается как путь заявки: сначала на модерации, дальше — либо автоотказ, либо
    # ручное решение). Гейт — `reject_rules_enabled`, та же дисциплина, что у ступени
    # «Оплатили» под `payment_enabled`: пока модуль выключен, дашборд ЛЮБОГО другого
    # мероприятия не меняется ни на бит. Тот же состав фрагментов, что у `_status_count`
    # (`_scope_sql` + собственное условие + та же отсечка `funnel_tracking_since`) — без
    # отсечки ступень считала бы импортированных делегатов вне трекинга, и воронка перестала
    # бы сходиться с соседними ступенями.
    if scope.city:
        show_auto = _reject_master_raw(conn, scope.city, flags.get("reject_rules_enabled")) == "on"
        city_limit = None
    else:
        city_limit = _reject_city_limit(conn)
        show_auto = (
            _reject_master_raw(conn, None, flags.get("reject_rules_enabled")) == "on"
            if city_limit is None else bool(city_limit)
        )
    if show_auto:
        auto_reject_parts = parts + [
            "(auto_reject_rule_ids IS NOT NULL AND TRIM(auto_reject_rule_ids) NOT IN ('', '[]'))"
        ]
        auto_reject_params = params
        if isinstance(city_limit, tuple):
            auto_reject_parts.append(city_limit[0])
            auto_reject_params = auto_reject_params + city_limit[1]
        if tracking_since is not None:
            auto_reject_parts = auto_reject_parts + ["registration_date >= ?"]
            auto_reject_params = auto_reject_params + (tracking_since,)
        auto_rejected = _scalar(
            conn, f"SELECT COUNT(*) FROM users{_where(auto_reject_parts)}", auto_reject_params
        ) or 0
        stages.append(("🤖 Автоотказ", auto_rejected))
    stages.append(("Одобрено", _status_count("approved")))
    if payment_on(conn, scope, flags):
        payment_parts = parts + ["payment_status = ?"]
        payment_params = params + ("paid",)
        if tracking_since is not None:
            payment_parts = payment_parts + ["registration_date >= ?"]
            payment_params = payment_params + (tracking_since,)
        paid = _scalar(
            conn, f"SELECT COUNT(*) FROM users{_where(payment_parts)}", payment_params
        ) or 0
        stages.append(("Оплатили", paid))
    return stages


def _reject_rule_labels(conn) -> dict[int, str]:
    """`{id: человеческое имя}` для всех правил автоотказа — id правила менеджеру НЕ
    показываем: имя правила, если менеджер его задал, иначе первые слова текста отказа,
    иначе «Правило без названия»."""
    labels: dict[int, str] = {}
    rows = conn.execute("SELECT id, name, reject_text FROM reject_rules").fetchall()
    for row in rows:
        name = (row["name"] or "").strip()
        if name:
            labels[row["id"]] = name
            continue
        text = (row["reject_text"] or "").strip()
        if text:
            labels[row["id"]] = " ".join(text.split()[:6])
            continue
        labels[row["id"]] = "Правило без названия"
    return labels


def _live_auto_reject_rows(conn, scope: Scope):
    """Строки `auto_reject_log`, которые считаются ЖИВЫМИ для отчётности (D-H, квик 260923):
    не возвращены на модерацию И делегат всё ещё `status='rejected'` — сам поправивший анкету
    делегат (статус успел смениться, а строка журнала ещё не отмечена возвратом) больше не
    считается. Общий шов для `auto_reject_breakdown`/`auto_reject_people_count` — счётчик и
    разбивка обязаны ходить по ОДНОМУ набору условий, иначе «сумма правил» разойдётся с «числом
    людей» не по смыслу (несколько правил на человека), а по рассинхрону выборок."""
    parts, params = _scope_sql(conn, scope)
    if scope.city is None:
        city_limit = _reject_city_limit(conn)
        if city_limit is False:
            return []
        if isinstance(city_limit, tuple):
            parts = parts + [city_limit[0]]
            params = params + city_limit[1]
    where_parts = parts + ["l.returned_to_moderation_at IS NULL", "u.status = 'rejected'"]
    where = _where(where_parts)
    return conn.execute(
        "SELECT l.telegram_id, l.rule_ids FROM auto_reject_log l "
        f"JOIN users u ON u.telegram_id = l.telegram_id{where}",
        params,
    ).fetchall()


def auto_reject_people_count(conn, scope: Scope) -> int:
    """D-H: число РАЗНЫХ людей за живыми строками (см. `_live_auto_reject_rows`) — один человек
    может попасть под несколько правил разом, поэтому сумма `auto_reject_breakdown` может быть
    БОЛЬШЕ этого числа; дашборд подписывает разницу отдельной строкой, когда это так."""
    rows = _live_auto_reject_rows(conn, scope)
    return len({row["telegram_id"] for row in rows})


def auto_reject_breakdown(conn, scope: Scope) -> list[tuple[str, int]]:
    """Разбивка «какое правило сколько отсеяло» — по ЖИВЫМ (не возвращённым на модерацию,
    делегат всё ещё `status='rejected'` — D-H) строкам `auto_reject_log`, под тем же
    `_scope_sql`, что и `funnel()`. `rule_ids` — это JSON-список id правил ОДНОЙ колонкой:
    SQLite не умеет группировать список внутри ячейки, а объём журнала измеряется сотнями
    строк — Counter в Python дешевле второй таблицы связей. Битая строка JSON пропускается с
    продолжением: одна кривая запись не имеет права уронить дашборд. Отсортировано по убыванию —
    самое широкое (проблемное) правило видно первым."""
    import json
    from collections import Counter

    rows = _live_auto_reject_rows(conn, scope)
    labels = _reject_rule_labels(conn)
    counter: Counter[str] = Counter()
    for row in rows:
        try:
            rule_ids = json.loads(row["rule_ids"])
        except (TypeError, ValueError):
            continue
        if not isinstance(rule_ids, list):
            continue
        for rule_id in rule_ids:
            try:
                rule_id = int(rule_id)
            except (TypeError, ValueError):
                continue
            counter[labels.get(rule_id, "Правило без названия")] += 1
    return counter.most_common()


def _reserve_screen_day(day: str | None) -> str:
    """Выбранный день экрана, если он уже есть. Иначе то же «сегодня», что у KPI."""
    chosen = (day or "").strip()
    if chosen:
        return chosen
    return msk_now().strftime("%Y-%m-%d")


def _reserve_invited(conn, scope: Scope, day: str) -> int:
    """Строки `reserve_invites` за день. Город строки — пустой или город скоупа.

    «Все города» город строки не режут. Человек остаётся в том же скоупе, что
    разбивка правил: город шапки и сезон через `_scope_sql`. Одобрение строку
    приглашения не стирает — «позвали» считает и того, кого потом одобрили.
    """
    if not _table_exists(conn, "reserve_invites"):
        return 0
    parts, params = _scope_sql(conn, scope)
    where_parts = [*parts, "ri.day = ?"]
    where_params = params + (day,)
    if scope.city:
        where_parts.append("(ri.city IS NULL OR TRIM(ri.city) = '' OR ri.city = ?)")
        where_params = where_params + (scope.city,)
    sql = (
        "SELECT COUNT(DISTINCT ri.telegram_id) FROM reserve_invites ri "
        "JOIN users ON users.telegram_id = ri.telegram_id"
        f"{_where(where_parts)}"
    )
    return int(_scalar(conn, sql, where_params) or 0)


def _reserve_arrived(conn, scope: Scope, day: str) -> int:
    """Вход за день среди живого автоотказа. Приглашение без входа сюда не входит.

    Набор людей — `_live_auto_reject_rows`: одобренный и возвращённый на модерацию
    уже не резерв. Чанки — из-за лимита переменных SQLite (999 на старых сборках).
    """
    if not _table_exists(conn, "checkins") or not _table_exists(conn, "auto_reject_log"):
        return 0
    live = list(dict.fromkeys(row["telegram_id"] for row in _live_auto_reject_rows(conn, scope)))
    if not live:
        return 0
    total = 0
    step = 500
    for start in range(0, len(live), step):
        chunk = live[start:start + step]
        marks = ", ".join("?" for _ in chunk)
        total += int(_scalar(
            conn,
            "SELECT COUNT(DISTINCT telegram_id) FROM checkins "
            f"WHERE point = 'entry' AND day = ? AND telegram_id IN ({marks})",
            (day, *chunk),
        ) or 0)
    return total


def reserve_counts(conn, scope: Scope, day: str | None = None) -> dict:
    """«Позвали сегодня» и «пришли как резерв» в скоупе правил автоотказа.

    Смысл живого ведра не меняется: приглашение в `reserve_invites` человека из
    `_live_auto_reject_rows` не выкидывает. Ноль — честный срез, не «данных нет».
    """
    chosen = _reserve_screen_day(day)
    return {
        "day": chosen,
        "invited": _reserve_invited(conn, scope, chosen),
        "arrived": _reserve_arrived(conn, scope, chosen),
    }


# ── динамика по дням (D-14) ──────────────────────────────────────────────────────────────

def daily_registrations(conn, scope: Scope) -> list[tuple[str, int]]:
    """Плотный календарь: от первого дня с заявкой до последнего из (последний день с
    заявкой, сегодня) — дни без заявок отдаются нулями. Без этого линия графика
    «перепрыгивает» дыры и врёт о темпе (dataviz #7). Пусто — пустой список."""
    parts, params = _scope_sql(conn, scope)
    date_parts = parts + ["registration_date IS NOT NULL", "TRIM(registration_date) != ''"]
    rows = conn.execute(
        "SELECT substr(registration_date, 1, 10) AS day, COUNT(*) AS cnt FROM users"
        f"{_where(date_parts)} GROUP BY day ORDER BY day ASC",
        params,
    ).fetchall()
    sparse = [(row["day"], row["cnt"]) for row in rows]
    return _fill_missing_days(sparse)


def _fill_missing_days(sparse: list[tuple[str, int]]) -> list[tuple[str, int]]:
    if not sparse:
        return []
    counts: dict[str, int] = {}
    for day, cnt in sparse:
        try:
            datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            # Битая дата в строке users — не роняем весь график, просто не ставим её на ось.
            continue
        counts[day] = counts.get(day, 0) + cnt
    if not counts:
        return sparse
    first = datetime.strptime(min(counts), "%Y-%m-%d").date()
    last = max(datetime.strptime(max(counts), "%Y-%m-%d").date(), msk_now().date())
    result: list[tuple[str, int]] = []
    cursor = first
    while cursor <= last:
        key = cursor.strftime("%Y-%m-%d")
        result.append((key, counts.get(key, 0)))
        cursor += timedelta(days=1)
    return result


# ── «где бросают» (D-07) ─────────────────────────────────────────────────────────────────
# `reg_started` не хранит `season` (только `event_city`) — сезонное сужение здесь
# принципиально невозможно, применяется только сужение по городу.

_INCOMPLETE_NOT_REGISTERED = (
    "NOT EXISTS (SELECT 1 FROM users u WHERE u.telegram_id = reg_started.telegram_id "
    "AND (u.status IS NULL OR u.status != 'rejected'))"
)

# Дублирует handlers/reg/reg_schema.py::REG_FLOW + REG_LABELS (step_key -> человеческий вопрос).
# Импортировать reg_schema.py нельзя — он тянет `aiogram`. Покрытие пунктов сверяет
# test_dropout_labels_cover_flow_steps на актуальном REG_FLOW бота.
_STEP_LABELS = {
    "age": "Возраст",
    "phone": "Телефон",
    "alumni_status": "Аламни/айсекер",
    "vk": "ВК",
    "city": "Город",
    "education_status": "Образование",
    "course": "Курс",
    "university": "ВУЗ",
    "study_field": "Направление обучения",
    "goal": "Цель участия",
    "formats": "Форматы форума",
    "expectations": "Ожидания (общие)",
    "source": "Источник",
    "ambassador": "Амбассадор",
    "resume": "Резюме",
    "email": "Email",
    "local_committee": "Лок. комитет",
    "position": "Позиция",
    "specialty": "Специальность",
    "work_status": "Работа",
    "work_sphere": "Сфера работы",
    "missing_skills": "Навыки",
    "attendance_format": "Формат",
    "informal_day": "Неформальный день",
    "comments": "Доп. комментарии",
    "department": "Департамент",
    "aiesec_role": "Позиция в АЙСЕК",
    "needs_certificate": "Справка в ВУЗ",
    "english_level": "Англ. язык",
    "allergies": "Аллергии",
    "food_pref": "Питание",
    "arrival": "Приезд",
    "housing": "Проживание",
    "bed_sharing": "Общая кровать",
    "bed_partner": "Сосед по кровати",
    "transport": "Трансфер",
    "cc_shop": "CC-shop",
    "exp_organizers": "Ожидания: организация",
    "exp_content": "Ожидания: контент",
    "volunteer": "Волонтёр",
    "arrival_date": "Дата приезда",
    "birth_date": "Дата рождения",
    "payment_plan_date": "Дата оплаты",
}


def _step_label(step_key: str | None) -> str:
    if not step_key:
        return "до первого вопроса"
    if step_key == "full_name":
        return "ФИО"
    if step_key.startswith("consent:"):
        return "Согласие"
    return _STEP_LABELS.get(step_key, step_key)


def dropout_steps(conn, scope: Scope) -> list[tuple[str, int]]:
    city_frag, city_params = _city_sql(conn, scope.city)
    parts = [_INCOMPLETE_NOT_REGISTERED]
    if city_frag:
        parts.append(city_frag)
    rows = conn.execute(
        f"SELECT last_step, COUNT(*) AS cnt FROM reg_started WHERE {' AND '.join(parts)} "
        "GROUP BY last_step ORDER BY cnt DESC",
        tuple(city_params),
    ).fetchall()
    return [(_step_label(row["last_step"]), row["cnt"]) for row in rows]


# ── разрезы (D-14) ───────────────────────────────────────────────────────────────────────
# Имя колонки НИКОГДА не приходит из запроса пользователя невалидированным (T-15-03-02):
# `column` попадает в f-строку SQL только после проверки `in ALLOWED_BREAKDOWNS` — тот же
# паттерн белого списка идентификаторов, что `database.db._assert_identifier` использует
# для DDL-миграций. Значения (город/сезон/лимит) — всегда `?`-параметры.
ALLOWED_BREAKDOWNS = (
    "event_city", "source", "university", "course", "study_field",
    "participant_type", "payment_option",
)


def breakdown(
    conn, column: str, *, scope: Scope, limit: int | None = None, approved_only: bool = False,
) -> list[tuple[str, int]]:
    """`approved_only` — разрез только по одобренным (запрос DXP 08.10: «разбивка среди
    отобранных»), иначе по всем заявкам в скоупе."""
    if column not in ALLOWED_BREAKDOWNS:
        raise ValueError(f"Unknown breakdown column: {column!r}")

    flags = dashboard_flags(conn)
    if column == "payment_option" and not payment_on(conn, scope, flags):
        return []
    if column == "event_city" and flags.get("event_city_enabled") != "on":
        return []

    parts, params = _scope_sql(conn, scope)
    if approved_only:
        parts = parts + ["status = 'approved'"]
    parts = parts + [f"{column} IS NOT NULL", f"TRIM({column}) != ''", f"{column} != '-'"]
    sql = (
        f"SELECT {column} AS value, COUNT(*) AS cnt FROM users"
        f"{_where(parts)} GROUP BY {column} ORDER BY cnt DESC"
    )
    if limit:
        sql += " LIMIT ?"
        params = params + (limit,)
    rows = conn.execute(sql, params).fetchall()
    return [(row["value"], row["cnt"]) for row in rows]


# Корзины возраста: (верхняя граница включительно | None, подпись). Порядок — по возрасту,
# а не по числу: разрез читается как шкала.
AGE_BUCKETS: tuple[tuple["int | None", str], ...] = (
    (17, "до 18"),
    (20, "18–20"),
    (23, "21–23"),
    (26, "24–26"),
    (None, "27+"),
)


def _parse_age(age_raw, birth_raw, today) -> "int | None":
    """Возраст из ответа «Возраст» (свободный текст: «19», «19 лет»), а если его нет —
    из «Даты рождения» (ДД.ММ.ГГГГ) на сегодня. Неразборчивое и неправдоподобное — None."""
    match = re.search(r"\d+", str(age_raw)) if age_raw else None
    if match:
        value = int(match.group())
        return value if 10 <= value <= 99 else None
    if birth_raw:
        try:
            born = datetime.strptime(str(birth_raw).strip(), "%d.%m.%Y").date()
        except ValueError:
            return None
        value = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
        return value if 10 <= value <= 99 else None
    return None


def age_breakdown(conn, *, scope: Scope, approved_only: bool = False) -> list[tuple[str, int]]:
    """Разрез «Возраст» корзинами `AGE_BUCKETS`. Пустые корзины и неразборчивые ответы не
    показываются. На старой схеме без `birth_date` считается только по `age`."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "age" not in cols:
        return []
    birth_col = "birth_date" if "birth_date" in cols else "NULL"
    parts, params = _scope_sql(conn, scope)
    if approved_only:
        parts = parts + ["status = 'approved'"]
    rows = conn.execute(
        f"SELECT age, {birth_col} AS birth_date FROM users{_where(parts)}", params,
    ).fetchall()
    today = msk_now().date()
    counts = {label: 0 for _limit, label in AGE_BUCKETS}
    for row in rows:
        age = _parse_age(row["age"], row["birth_date"], today)
        if age is None:
            continue
        for limit, label in AGE_BUCKETS:
            if limit is None or age <= limit:
                counts[label] += 1
                break
    return [(label, counts[label]) for _limit, label in AGE_BUCKETS if counts[label]]


def approved_count(conn, scope: Scope) -> int:
    parts, params = _scope_sql(conn, scope)
    return _scalar(
        conn, f"SELECT COUNT(*) FROM users{_where(parts + ['status = ?'])}", params + ("approved",),
    ) or 0


# ── сравнение городов (D-10/D-15) ────────────────────────────────────────────────────────

def city_comparison(conn, scope: Scope) -> list[dict]:
    """Строка на КАЖДЫЙ известный город — режим «все города». `scope.city` игнорируется
    (сравнение по определению не сужено на один город); `scope.season` применяется. NULL и
    незнакомые коды сворачиваются в город по умолчанию (та же логика, что и
    `render_stats_text`, но здесь — на уровне Python, не SQL, чтобы не плодить одну и ту же
    ветку исключения для каждой строки таблицы)."""
    season_frag, season_params = _season_sql(conn, scope.season)
    season_parts = [season_frag] if season_frag else []

    rows = conn.execute(
        "SELECT code, label FROM cities ORDER BY sort_order ASC, code ASC"
    ).fetchall()

    result: list[dict] = []
    for row in rows:
        code = row["code"]
        city_frag, city_params = _city_fragment(conn, code)
        parts = season_parts + [city_frag]
        params = tuple(season_params) + tuple(city_params)
        total = _scalar(conn, f"SELECT COUNT(*) FROM users{_where(parts)}", params) or 0
        pending = _scalar(
            conn, f"SELECT COUNT(*) FROM users{_where(_pending_parts(conn, parts))}",
            params + ("pending",),
        ) or 0
        approved = _scalar(
            conn, f"SELECT COUNT(*) FROM users{_where(parts + ['status = ?'])}",
            params + ("approved",),
        ) or 0
        result.append({
            "code": code, "label": row["label"],
            "total": total, "pending": pending, "approved": approved,
        })
    return result


# ── метки кампаний (квик 260905-qqg, правка квик 260906-dmq) ─────────────────────────────

_UTM_LIMIT = 30

# Условие «это метка кампании, а не ручной ответ человека» (квик 260906-dmq, задача 1):
# Telegram разрешает в start-параметре deep-link только латиницу, цифры, `_` и `-`
# (https://core.telegram.org/bots/features#deep-linking) — поэтому slug-подобное значение
# `users.source` считаем меткой, а свободный текст (в т.ч. кириллический ручной ответ на
# вопрос «Источник», например «ВК») — нет. `source_from_tag = 1` (флаг живёт с 04.09:
# deep-link дошёл до конца анкеты без перезаписи ручным ответом) перекрывает эвристику там,
# где он явно проставлен — даже кириллический `source` в этом случае метка. Хвостовой `-`
# внутри класса GLOB `[^...]` — литерал, а не начало диапазона; переставлять его нельзя.
# Предикат константный, значений в него не подставляется — в f-строку попадает как есть.
_UTM_TAG_PREDICATE = [
    "source IS NOT NULL",
    "TRIM(source) != ''",
    "source != '-'",
    "(source_from_tag = 1 OR source NOT GLOB '*[^a-zA-Z0-9_-]*')",
]


def utm_table(conn, scope: Scope) -> list[dict]:
    """Мини-воронка по меткам кампаний (deep-link `/start src_<метка>`).

    Множество меток собирается из ДВУХ источников: `reg_events.source_tag` (верх воронки —
    `starts`/`form_started`) И `users.source` (низ воронки — `completed`/`approved`), а не
    только из первого. Причина: `source_tag` заполняется только с 05.09 22:57 UTC — у меток
    старше этой даты верх воронки честно нулевой (это ГРАНИЦА ТРЕКИНГА, а не баг), но заявки
    по ним уже есть в `users.source`; если бы множество меток бралось только из `source_tag`,
    такая метка выпала бы из таблицы целиком, хотя `users` ясно говорит, что заявки были.

    Верх воронки (`starts`/`form_started`) считается через `_event_scope_sql`, а не
    `_scope_sql` (квик 260914-tj3): `/start` ещё не знает города (тот выбирается позже, в
    анкете) — обычный городской скоуп отсекал бы почти все старты. Подробности — в докстринге
    `_event_scope_sql`. Заявки (`completed`/`approved`) по-прежнему в обычном `_scope_sql`:
    у `users` город к моменту завершения анкеты уже известен.

    Заявки считаются ДВАЖДЫ: `completed`/`approved` — все, без отсечки по началу трекинга
    событий (`funnel_tracking_since`), и `completed_tracked`/`approved_tracked` — только те,
    чей `registration_date` не раньше этой отсечки. Обе пары нужны по разным причинам:
    - `completed`/`approved` без отсечки — прежняя отсечка обнуляла НЕ ТОЛЬКО верх воронки
      (что честно), но и низ (что нет): строка по старой метке оставалась пустой во всех
      колонках вместо того, чтобы показать хотя бы «Заявки». `funnel()`/`kpi_row()` эту
      отсечку не теряют — она их устройства не касается, снята только здесь;
    - `completed_tracked` — потому что `conversion` делится на `starts`, а `starts` живёт
      ТОЛЬКО внутри окна трекинга событий (без событий делить не на что). Деление
      all-time `completed` на `starts`, урезанный окном трекинга, давало на проде >100%
      (website_2: 114 заявок за всё время / 51 старт внутри окна = 223.5%) — у метки,
      прожившей на проде дольше трекинга событий, часть заявок физически не могла оставить
      след в `reg_events`. `conversion` теперь делит tracked-заявки на tracked-старты —
      те же ворота, что и в `funnel()`. Когда `funnel_tracking_since` пуст (в базе ещё нет
      ни одного `reg_events`), `completed_tracked`/`approved_tracked` равны `completed`/
      `approved` — отсекать не от чего.

    Риск подмешивания ручного ответа на вопрос «Источник», дословно совпавшего со слагом
    кампании, сохраняется и принят (T-QQG-06, `accept`) — но `_UTM_TAG_PREDICATE` сужает его:
    попасть в `completed` теперь может только slug-подобный (латиница/цифры/`_`/`-`) ручной
    ответ, кириллический текст (например «ВК») предикат уже не пропускает.

    Строка на каждую метку из объединения обоих множеств, отсортированную по `completed` по
    убыванию, затем по `starts` по убыванию, затем по метке — не более `_UTM_LIMIT` строк.
    Отсутствующая в одном из источников метка получает нули по его колонкам (`conversion`
    считается уже после объединения, только если `starts > 0`).

    Значения — только `?`-параметры (T-QQG-01/T-DMQ-01): ни метка, ни лимит, ни город/сезон
    не попадают в f-строку; `_UTM_TAG_PREDICATE` — константные фрагменты без подстановок.
    """
    event_parts, event_params = _event_scope_sql(conn, scope)
    parts, params = _scope_sql(conn, scope)
    tracking_since = funnel_tracking_since(conn)

    tag_parts = event_parts + ["source_tag IS NOT NULL", "TRIM(source_tag) != ''"]
    events_sql = (
        "SELECT source_tag AS tag, "
        "COUNT(DISTINCT CASE WHEN event = 'start' THEN telegram_id END) AS starts, "
        "COUNT(DISTINCT CASE WHEN event = 'form_started' THEN telegram_id END) AS form_started "
        "FROM reg_events"
        f"{_where(tag_parts)} GROUP BY source_tag"
    )
    events_rows = conn.execute(events_sql, event_params).fetchall()

    user_parts = parts + _UTM_TAG_PREDICATE
    if tracking_since is not None:
        users_sql = (
            "SELECT source AS tag, COUNT(*) AS completed, "
            "SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) AS approved, "
            "SUM(CASE WHEN registration_date >= ? THEN 1 ELSE 0 END) AS completed_tracked, "
            "SUM(CASE WHEN registration_date >= ? AND status = 'approved' THEN 1 ELSE 0 END) "
            "AS approved_tracked "
            "FROM users"
            f"{_where(user_parts)} GROUP BY source"
        )
        users_rows = conn.execute(
            users_sql, (tracking_since, tracking_since) + params
        ).fetchall()
    else:
        users_sql = (
            "SELECT source AS tag, COUNT(*) AS completed, "
            "SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) AS approved "
            "FROM users"
            f"{_where(user_parts)} GROUP BY source"
        )
        users_rows = conn.execute(users_sql, params).fetchall()

    events_by_tag = {row["tag"]: row for row in events_rows}
    users_by_tag = {row["tag"]: row for row in users_rows}

    result: list[dict] = []
    for tag in set(events_by_tag) | set(users_by_tag):
        event_row = events_by_tag.get(tag)
        user_row = users_by_tag.get(tag)
        starts = event_row["starts"] if event_row is not None else 0
        form_started = event_row["form_started"] if event_row is not None else 0
        completed = user_row["completed"] if user_row is not None else 0
        approved = (user_row["approved"] or 0) if user_row is not None else 0
        if tracking_since is not None:
            completed_tracked = (user_row["completed_tracked"] or 0) if user_row is not None else 0
            approved_tracked = (user_row["approved_tracked"] or 0) if user_row is not None else 0
        else:
            completed_tracked = completed
            approved_tracked = approved
        conversion = round(completed_tracked / starts * 100, 1) if starts else None
        result.append({
            "tag": tag,
            "starts": starts,
            "form_started": form_started,
            "completed": completed,
            "approved": approved,
            "completed_tracked": completed_tracked,
            "approved_tracked": approved_tracked,
            "conversion": conversion,
        })
    result.sort(key=lambda row: (-row["completed"], -row["starts"], row["tag"]))
    return result[:_UTM_LIMIT]


# ── по месяцам (квик 260906-dmq, задача 2) ────────────────────────────────────────────────

# Подписи месяцев собираются в Python из этого кортежа, а НЕ через `locale` -- он не
# гарантирован в slim-образе дашборда (модульный докстринг файла).
_MONTH_NAMES = (
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
)

_MONTHLY_LIMIT = 12
_MONTHLY_TOP_LIMIT = 3


def _month_label(ym: str) -> str:
    """`"2026-09"` -> `"Сентябрь 2026"`. Битый `ym` (не парсится в год-месяц) отдаётся как
    есть -- тот же fail-soft, что и в `_fill_missing_days`: одна кривая строка не должна
    ронять всю страницу."""
    try:
        year_str, month_str = ym.split("-")
        month_idx = int(month_str)
        if not (1 <= month_idx <= 12):
            raise ValueError(month_idx)
    except (ValueError, AttributeError):
        return ym
    return f"{_MONTH_NAMES[month_idx - 1]} {year_str}"


def monthly_table(conn, scope: Scope) -> list[dict]:
    """Заявки и одобренные помесячно + топ-3 каналов и топ-3 меток внутри месяца.

    Месяц определяется по `users.registration_date` (`substr(…, 1, 7)`), а НЕ по
    `reg_events.ts` -- иначе в одной строке смешались бы два разных определения месяца
    (заявка попадает в разбивку по дате регистрации, а не по дате первого события).
    `top_tags` поэтому тоже считается по `users.source` (тем же предикатом
    `_UTM_TAG_PREDICATE`, что и `utm_table`), а не по `reg_events.source_tag`.

    Не более `_MONTHLY_LIMIT` месяцев, свежий месяц первым (`ORDER BY ym DESC`). Заявки с
    пустым/`NULL` `registration_date` строк не создают вовсе (тот же фильтр, что у
    `daily_registrations`); заявка с непустым, но кривым `registration_date` строку создаёт --
    подпись месяца в этом случае просто не парсится и отдаётся как есть (`_month_label`),
    страница не падает. `top_sources`/`top_tags` -- списки пар (значение, число), не более
    трёх, по убыванию числа; мусорные значения (`NULL`/пустая строка/`-`) исключены тем же
    правилом, что `breakdown()`. Пусто на пустой БД -- пустой список.
    """
    parts, params = _scope_sql(conn, scope)
    date_parts = parts + ["registration_date IS NOT NULL", "TRIM(registration_date) != ''"]
    rows = conn.execute(
        "SELECT substr(registration_date, 1, 7) AS ym, COUNT(*) AS total, "
        "SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) AS approved FROM users"
        f"{_where(date_parts)} GROUP BY ym ORDER BY ym DESC LIMIT ?",
        params + (_MONTHLY_LIMIT,),
    ).fetchall()

    result: list[dict] = []
    for row in rows:
        ym = row["ym"]
        month_parts = date_parts + ["substr(registration_date, 1, 7) = ?"]
        month_params = params + (ym,)

        source_parts = month_parts + ["source IS NOT NULL", "TRIM(source) != ''", "source != '-'"]
        source_rows = conn.execute(
            f"SELECT source AS value, COUNT(*) AS cnt FROM users{_where(source_parts)} "
            "GROUP BY source ORDER BY cnt DESC, source ASC LIMIT ?",
            month_params + (_MONTHLY_TOP_LIMIT,),
        ).fetchall()

        tag_parts = month_parts + _UTM_TAG_PREDICATE
        tag_rows = conn.execute(
            f"SELECT source AS value, COUNT(*) AS cnt FROM users{_where(tag_parts)} "
            "GROUP BY source ORDER BY cnt DESC, source ASC LIMIT ?",
            month_params + (_MONTHLY_TOP_LIMIT,),
        ).fetchall()

        result.append({
            "month": _month_label(ym),
            "month_key": ym,
            "total": row["total"],
            "approved": row["approved"] or 0,
            "top_sources": [(r["value"], r["cnt"]) for r in source_rows],
            "top_tags": [(r["value"], r["cnt"]) for r in tag_rows],
        })
    return result


# ── гейма (D-12) ─────────────────────────────────────────────────────────────────────────

_GAME_TOP_TASKS_LIMIT = 5


def _task_title(title, text) -> str:
    """Приватная копия правила `database.db.task_title` — тем модулем и владеет (импортировать
    нельзя, он тянет aiosqlite, см. модульный докстринг файла). Дрейф между двумя копиями
    ловит `test_task_title_matches_bot_db_task_title`, тот же приём, что у `_SETTING_DEFAULTS`
    / `_STEP_LABELS`."""
    title = str(title or "").strip()
    if title:
        return title
    text = str(text or "")
    first_line = text.splitlines()[0] if text else ""
    if len(first_line) > 40:
        return first_line[:40] + "…"
    return first_line


def _user_scoped_parts(parts: list[str]) -> list[str]:
    """`_scope_sql` фрагменты не квалифицированы (`event_city`/`season`) — этого достаточно,
    когда `users` — единственная таблица в запросе с такими колонками. Но `game_tasks` ТОЖЕ
    хранит `event_city` (задания по городу) — любой запрос, джойнящий и `users`, и
    `game_tasks`, должен квалифицировать имя, иначе SQLite падает на «ambiguous column
    name». Фрагменты `_city_fragment`/`_season_sql` содержат `event_city`/`season` только как
    имена колонок (не как часть другого идентификатора или строки), поэтому текстовая замена
    безопасна."""
    return [p.replace("event_city", "users.event_city").replace("season", "users.season") for p in parts]


def game_block(conn, scope: Scope) -> dict | None:
    """`None`, если тумблер `dashboard_block_game` выключен ИЛИ в скоупе страницы (город +
    сезон) нет ни одной сдачи (D-12: «включён» = тумблер + наличие данных В СКОУПЕ).

    ВАЖНОЕ ИЗМЕНЕНИЕ СЕМАНТИКИ (квик 260910-qgn): раньше блок считался ПО ВСЕЙ базе
    (зеркалило `database.db.get_game_stats`), теперь — по скоупу страницы, через
    `JOIN users ON users.telegram_id = s.user_id` + `parts` из `_scope_sql`. Причина: при
    включённом модуле городов менеджер, привязанный к своему городу, видел в этом блоке чужие
    города — остальной дашборд так не делает («чужой город не виден вообще»), и по
    городу/сезону блок расходился со всеми соседними числами на той же странице. Каждый
    играющий — одобренный делегат, у него всегда есть строка в `users`, поэтому JOIN никого
    не теряет; сезон `NULL` попадает в текущий сезон обычной веткой `_season_sql`.
    """
    flags = dashboard_flags(conn)
    if not dashboard_block_on(
        conn, "dashboard_block_game", scope.city, flags.get("dashboard_block_game"),
    ):
        return None

    parts, params = _scope_sql(conn, scope)

    participants_sql = (
        "SELECT COUNT(DISTINCT s.user_id) FROM game_submissions s "
        "JOIN users ON users.telegram_id = s.user_id"
        f"{_where(parts)}"
    )
    participants = _scalar(conn, participants_sql, params) or 0
    if participants == 0:
        return None

    stats = {"participants": participants, "pending": 0, "approved": 0, "rejected": 0}
    status_sql = (
        "SELECT s.status AS status, COUNT(*) AS cnt FROM game_submissions s "
        "JOIN users ON users.telegram_id = s.user_id"
        f"{_where(parts)} GROUP BY s.status"
    )
    for row in conn.execute(status_sql, params).fetchall():
        if row["status"] in stats:
            stats[row["status"]] = row["cnt"]
    submissions_total = stats["pending"] + stats["approved"] + stats["rejected"]
    stats["submissions_total"] = submissions_total
    stats["approved_share"] = (
        round(stats["approved"] / submissions_total * 100, 1) if submissions_total else None
    )

    approved_delegates = _scalar(
        conn, f"SELECT COUNT(*) FROM users{_where(parts + ['status = ?'])}",
        params + ("approved",),
    ) or 0
    stats["participants_share"] = (
        round(participants / approved_delegates * 100, 1) if approved_delegates else None
    )

    # `c.delta > 0` — вопрос менеджера «сколько НАЧИСЛЕНО», а не «каков баланс»: журнал
    # append-only, списания в магазине не должны уменьшать начисленное. `coins_legacy`
    # отдельным ключом НЕ заводится — `coins_total` не равен сумме `coins_task + coins_manual`
    # ровно на легаси-строки с `source IS NULL` (записи из прошлого/системные) — это ожидаемое
    # расхождение, а не баг.
    coins_sql = (
        "SELECT SUM(c.delta), "
        "SUM(CASE WHEN c.source = 'task' THEN c.delta ELSE 0 END), "
        "SUM(CASE WHEN c.source = 'manual' THEN c.delta ELSE 0 END) "
        "FROM coins c JOIN users ON users.telegram_id = c.user_id"
        f"{_where(parts + ['c.delta > 0'])}"
    )
    coins_row = conn.execute(coins_sql, params).fetchone()
    coins_total = coins_row[0] or 0
    stats["coins_total"] = coins_total
    stats["coins_task"] = coins_row[1] or 0
    stats["coins_manual"] = coins_row[2] or 0
    stats["coins_per_participant"] = round(coins_total / participants, 1)

    top_sql = (
        "SELECT t.id AS id, t.title AS title, t.text AS text, COUNT(*) AS submissions, "
        "SUM(CASE WHEN s.status = 'approved' THEN 1 ELSE 0 END) AS approved "
        "FROM game_submissions s JOIN users ON users.telegram_id = s.user_id "
        "JOIN game_tasks t ON t.id = s.task_id"
        f"{_where(_user_scoped_parts(parts))} GROUP BY t.id ORDER BY submissions DESC, t.id ASC LIMIT ?"
    )
    top_rows = conn.execute(top_sql, params + (_GAME_TOP_TASKS_LIMIT,)).fetchall()
    stats["top_tasks"] = [
        {
            "title": _task_title(row["title"], row["text"]),
            "submissions": row["submissions"],
            "approved": row["approved"],
        }
        for row in top_rows
    ]

    pending_oldest_raw = _scalar(
        conn,
        "SELECT MIN(s.submitted_at) FROM game_submissions s "
        "JOIN users ON users.telegram_id = s.user_id"
        f"{_where(parts + ['s.status = ?'])}",
        params + ("pending",),
    )
    pending_oldest_minutes = None
    if pending_oldest_raw:
        try:
            submitted = datetime.strptime(pending_oldest_raw, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            # Битая дата в submitted_at -- не роняем страницу, просто нечем посчитать
            # возраст (тот же fail-soft, что _month_label/_fill_missing_days).
            submitted = None
        if submitted is not None:
            pending_oldest_minutes = round((msk_now() - submitted).total_seconds() / 60.0, 1)
    stats["pending_oldest_minutes"] = pending_oldest_minutes
    stats["pending_oldest_label"] = format_processing_time(pending_oldest_minutes)

    by_category: dict[str, int] = {}
    category_sql = (
        "SELECT t.category AS category, COUNT(*) AS cnt FROM game_submissions s "
        "JOIN users ON users.telegram_id = s.user_id "
        "JOIN game_tasks t ON t.id = s.task_id"
        f"{_where(_user_scoped_parts(parts) + ['s.status = ?'])} GROUP BY t.category"
    )
    for row in conn.execute(category_sql, params + ("approved",)).fetchall():
        by_category[row["category"]] = row["cnt"]
    stats["by_category"] = by_category

    return stats


# ── вопросы делегатов (квик 260910-tt5) ──────────────────────────────────────────────────

_QUESTIONS_TOP_MANAGERS_LIMIT = 3

# Зеркало `services/comms/questions.py::question_status` — ТРИ состояния, порядок веток ФИКСИРОВАН
# (сначала `delivered_at`, потом `answered_by`): легаси-строка, которой каким-то образом
# проставили доставку без захвата, обязана читаться как «отвечен», а не «в работе». Копия, а
# не импорт — по D-3 (`dashboard/Dockerfile` копирует только `dashboard/`, `shared/web_theme.py`,
# `shared/tg_media.py`; импорт `services.comms.questions` дал бы `ModuleNotFoundError` на старте
# контейнера, тот же класс аварии, что был с `tg_media` 10.09). Паритет с оригиналом закрыт
# `test_question_status_case_matches_services_question_status`. В отличие от трёх независимых
# предикатов (см. `database.db._QUESTION_STATUS_SQL`), ветки CASE взаимоисключающие — три
# счётчика из `questions_block` гарантированно дают в сумме `total`.
_QUESTION_STATUS_CASE = (
    "CASE WHEN q.delivered_at IS NOT NULL THEN 'answered' "
    "WHEN q.answered_by IS NOT NULL THEN 'in_work' "
    "ELSE 'new' END"
)


def _avg_question_answer_minutes(conn, parts: list[str], params: tuple) -> float | None:
    """Среднее число минут от `delegate_questions.asked_at` (вопрос задан) до `delivered_at`
    (ответ ДОШЁЛ до делегата), в скоупе `parts`/`params`, уже посчитанном `_scope_sql`.

    D-1: считаем ИМЕННО `delivered_at`, а не `answered_at`. `answered_at` в этой схеме ставит
    `claim_question` — момент, когда менеджер ВЗЯЛ вопрос, а не когда на него ОТВЕТИЛ. Плитка
    «Ответ на вопрос», посчитанная по `answered_at`, показывала бы время РЕАКЦИИ и
    систематически занижала бы реальное ожидание делегата (вопрос, взятый за минуту и
    доставленный только через сутки, дал бы «1 мин»). Единственный штамп «делегат получил
    ответ» — `delivered_at` (`set_question_answer` ставит его ТОЛЬКО после успешной отправки).

    Скоуп берётся JOIN'ом на `users`, потому что у `delegate_questions` нет ни `event_city`,
    ни `season`; фрагменты `parts` не квалифицированы именем таблицы — этих колонок нет у
    второй таблицы в запросе, поэтому `_user_scoped_parts` здесь не нужен (в отличие от
    `game_block`, где `game_tasks` тоже хранит `event_city`).

    `julianday()` разбирает ОБА формата, что реально пишутся в БД: ISO с «T» и микросекундами
    (`datetime.utcnow().isoformat()`, текущий формат `create_question`/`set_question_answer`)
    и легаси-строку с пробелом (`%Y-%m-%d %H:%M:%S`) — обе лексикографически сортируемые формы
    SQLite понимает без предварительного парсинга. `julianday(q.delivered_at) >=
    julianday(q.asked_at)` отсекает отрицательные разницы (битая/перепутанная строка) — тот же
    приём, что в `_avg_processing_minutes`/`_avg_game_review_minutes`; `AVG` по пустому
    множеству даёт NULL — это и есть «отвеченных вопросов нет».
    """
    answer_parts = parts + [
        "q.delivered_at IS NOT NULL",
        "TRIM(q.delivered_at) != ''",
        "julianday(q.delivered_at) >= julianday(q.asked_at)",
    ]
    sql = (
        "SELECT AVG((julianday(q.delivered_at) - julianday(q.asked_at)) * 1440.0) "
        "FROM delegate_questions q JOIN users ON users.telegram_id = q.user_id"
        f"{_where(answer_parts)}"
    )
    value = _scalar(conn, sql, params)
    return round(value, 1) if value is not None else None


def delegations_block(conn, scope: Scope) -> dict | None:
    """Блок «Делегации»: по вузам — ЦА в форме / в боте / пришли.

    `None`, пока таблицы `delegation_answers` нет или она пуста (гейт по данным, как у
    `arrival_block`). Город/сезон сужают «в боте» и «пришли» через `users` делегата; «ЦА в
    форме» — это ответы формы, у них города нет, поэтому скоуп их не трогает. «Пришли» —
    есть отметка входа (`checkins.point = 'entry'`)."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'delegation_answers'"
    ).fetchone()
    if has_table is None or not _scalar(conn, "SELECT EXISTS(SELECT 1 FROM delegation_answers)"):
        return None
    parts, params = _scope_sql(conn, scope)
    in_scope = " AND ".join(parts) if parts else "1"
    has_checkins = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'checkins'"
    ).fetchone()
    arrived_expr = (
        "EXISTS(SELECT 1 FROM checkins c WHERE c.telegram_id = d.linked_telegram_id "
        "AND c.point = 'entry')" if has_checkins else "0"
    )
    sql = (
        "SELECT COALESCE(NULLIF(TRIM(d.university), ''), 'Без вуза') AS university, "
        "COALESCE(SUM(d.ta_status = 'ok'), 0) AS ta, "
        f"COALESCE(SUM(d.linked_telegram_id IS NOT NULL AND u.telegram_id IS NOT NULL AND {in_scope}), 0) AS in_bot, "
        f"COALESCE(SUM(d.linked_telegram_id IS NOT NULL AND u.telegram_id IS NOT NULL AND {in_scope} AND {arrived_expr}), 0) AS arrived "
        "FROM delegation_answers d LEFT JOIN users u ON u.telegram_id = d.linked_telegram_id "
        "GROUP BY 1"
    )
    rows = [
        {"university": r["university"], "ta": r["ta"], "in_bot": r["in_bot"], "arrived": r["arrived"]}
        for r in conn.execute(sql, tuple(params) + tuple(params)).fetchall()
    ]
    rows.sort(key=lambda r: (-r["ta"], r["university"]))
    return {
        "rows": rows,
        "total_ta": sum(r["ta"] for r in rows),
        "total_in_bot": sum(r["in_bot"] for r in rows),
        "total_arrived": sum(r["arrived"] for r in rows),
        "summary": _delegations_summary(conn, scope, parts, params),
    }


def _norm_needle(value) -> str:
    """Ник для сравнения: нижний регистр, без пробелов и ведущих «@»."""
    return (value or "").strip().lstrip("@").strip().lower()


def _delegations_summary(conn, scope: Scope, parts: list[str], params: tuple) -> dict:
    """Сводка «регистрации вместе с делегациями»: одобрено в боте (в скоупе, как KPI), из них
    из делегаций, и ЦА, которые есть только в форме (ещё не подали анкету в боте).

    «Только в форме» — уникальные по нормализованному нику ответы без связи с анкетой
    (`linked_telegram_id` пуст, `link_how != 'duplicate'`), чей ник не совпал с `users.username`
    сезона. Ответ без ника считается отдельным человеком (ник неизвестен). Если один ник
    встречается в нескольких статусах — берём лучший (ok > check > no).

    Города у формы делегаций нет (`external_forms` города не хранит), поэтому форма
    относится ко всем городам: в скоупе города эти числа не сужаются."""
    approved_parts = parts + ["status = 'approved'"]
    approved = _scalar(conn, f"SELECT COUNT(*) FROM users{_where(approved_parts)}", params) or 0
    from_deleg = _scalar(
        conn,
        f"SELECT COUNT(*) FROM users{_where(approved_parts)} AND (COALESCE(TRIM(delegation), '') != '' "
        "OR telegram_id IN (SELECT linked_telegram_id FROM delegation_answers "
        "WHERE linked_telegram_id IS NOT NULL))",
        params,
    ) or 0
    season_frag, season_params = _season_sql(conn, scope.season)
    season_where = f" WHERE {season_frag}" if season_frag else ""
    known = {
        _norm_needle(r[0]) for r in conn.execute(
            f"SELECT username FROM users{season_where}", tuple(season_params)
        ).fetchall()
    }
    known.discard("")
    rank = {"ok": 0, "check": 1, "no": 2}
    best: dict[str, str] = {}
    anon = {"ok": 0, "check": 0, "no": 0}
    for r in conn.execute(
        "SELECT ta_status, username_needle FROM delegation_answers "
        "WHERE linked_telegram_id IS NULL AND COALESCE(link_how, '') != 'duplicate'"
    ).fetchall():
        status = r["ta_status"]
        if status not in rank:
            continue
        needle = _norm_needle(r["username_needle"])
        if not needle:
            anon[status] += 1
        elif needle not in known:
            if needle not in best or rank[status] < rank[best[needle]]:
                best[needle] = status
    only = {k: anon[k] + sum(1 for v in best.values() if v == k) for k in rank}
    return {
        "approved": approved,
        "from_delegations": from_deleg,
        "only_ok": only["ok"],
        "only_check": only["check"],
        "only_no": only["no"],
        "total": approved + only["ok"],
        "total_with_check": approved + only["ok"] + only["check"],
    }


def delegation_daily(conn, scope: Scope, days: int = 14) -> dict | None:
    """Регистрации через форму делегаций (UR REGS) по дням рядом с реальными из бота.

    `None`, пока в `delegation_answers` нет ни одной строки. День — первые 10 символов
    `answered_at` (МСК; нет — `created_at`). Считаем ЦА (`ta_status = 'ok'`), без повторов
    (`link_how = 'duplicate'`) и один раз на человека (по анкете или нику). «Форма» —
    все такие люди; «добавка» — те, кого нет среди анкет бота (не связаны и ник не найден
    в `users` сезона): только они прибавляются к реальным, чтобы не считать дважды.
    У формы нет города — числа формы не сужаются по скоупу, реальные — сужаются."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'delegation_answers'"
    ).fetchone()
    if has_table is None or not _scalar(conn, "SELECT EXISTS(SELECT 1 FROM delegation_answers)"):
        return None
    parts, params = _scope_sql(conn, scope)
    season_frag, season_params = _season_sql(conn, scope.season)
    season_where = f" WHERE {season_frag}" if season_frag else ""
    known = {
        _norm_needle(r[0]) for r in conn.execute(
            f"SELECT username FROM users{season_where}", tuple(season_params)
        ).fetchall()
    }
    known.discard("")
    form: dict[str, int] = {}
    extra: dict[str, int] = {}
    seen: set = set()
    for i, r in enumerate(conn.execute(
        "SELECT username_needle, linked_telegram_id, answered_at, created_at "
        "FROM delegation_answers WHERE ta_status = 'ok' AND COALESCE(link_how, '') != 'duplicate' "
        "ORDER BY COALESCE(NULLIF(answered_at, ''), created_at), id"
    ).fetchall()):
        needle = _norm_needle(r["username_needle"])
        linked = r["linked_telegram_id"] is not None
        key = ("t", r["linked_telegram_id"]) if linked else (("n", needle) if needle else ("i", i))
        if key in seen:
            continue
        seen.add(key)
        day = (r["answered_at"] or r["created_at"] or "")[:10]
        if len(day) != 10:
            continue
        form[day] = form.get(day, 0) + 1
        if not linked and needle not in known:
            extra[day] = extra.get(day, 0) + 1
    no_auto_reject = "(auto_reject_rule_ids IS NULL OR TRIM(auto_reject_rule_ids) IN ('', '[]'))"
    real_rows = conn.execute(
        "SELECT substr(registration_date, 1, 10) AS day, COUNT(*) AS cnt FROM users"
        f"{_where(parts + [no_auto_reject, 'registration_date IS NOT NULL'])} GROUP BY day",
        params,
    ).fetchall()
    real = {r["day"]: r["cnt"] for r in real_rows}
    now = msk_now()
    today = now.strftime("%Y-%m-%d")
    week_start = (now - timedelta(days=6)).strftime("%Y-%m-%d")
    rows = []
    for back in range(days - 1, -1, -1):
        d = (now - timedelta(days=back)).strftime("%Y-%m-%d")
        rows.append({
            "day": d, "real": real.get(d, 0), "form": form.get(d, 0),
            "total": real.get(d, 0) + extra.get(d, 0),
        })
    return {
        "form_today": form.get(today, 0),
        "form_week": sum(v for d, v in form.items() if week_start <= d <= today),
        "form_total": sum(form.values()),
        "total_today": real.get(today, 0) + extra.get(today, 0),
        "total_all": sum(real.values()) + sum(extra.values()),
        "rows": rows,
    }


def entry_days(conn, scope: Scope) -> list[str]:
    """Дни, в которые в этом городе и сезоне уже был вход. Статус заявки не важен.

    Кнопки «Итога дня» зовут сюда: резерв остаётся «отклонён», и его вход не
    попадает в `arrival_block`. Счётчик «Приход» этот список не использует.
    """
    if not _table_exists(conn, "checkins"):
        return []
    city_frag, city_params = _city_sql(conn, scope.city)
    season_frag, season_params = _season_sql(conn, scope.season)
    user_parts = [p for p in (city_frag, season_frag) if p]
    user_where = " AND ".join(user_parts) if user_parts else "1"
    rows = conn.execute(
        "SELECT DISTINCT substr(c.scanned_at, 1, 10) AS day FROM checkins c "
        "WHERE c.point = ? AND c.telegram_id IN "
        f"(SELECT telegram_id FROM users WHERE {user_where}) "
        "AND c.scanned_at IS NOT NULL AND length(c.scanned_at) >= 10 "
        "ORDER BY day",
        [arrival_stats.ENTRY_POINT, *city_params, *season_params],
    ).fetchall()
    return [row["day"] for row in rows if row["day"]]


def arrival_block(conn, scope: Scope) -> dict | None:
    """Блок «Приход» (бэклог чек-ина п.10): одобрено / пришли / не пришли, по дням, по
    сессиям. SQL и сборка отчёта — общий корневой `shared/arrival_stats.py`, те же запросы исполняет
    бот (экран «📊 Статистика прихода»); здесь только городской/сезонный фрагмент дашборда.

    `None`, пока на форуме нет ни одной отметки (как `questions_block`: гейт по данным, без
    тумблера) — до дня форума раздела на странице нет вовсе. Таблицы `checkins` может не быть
    в старой базе — тоже `None`."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'checkins'"
    ).fetchone()
    if has_table is None or not _scalar(conn, "SELECT EXISTS(SELECT 1 FROM checkins)"):
        return None
    city_frag, city_params = _city_sql(conn, scope.city)
    season_frag, season_params = _season_sql(conn, scope.season)
    where, params = arrival_stats.approved_users_where(
        [city_frag, season_frag], [*city_params, *season_params],
    )
    queries = arrival_stats.arrival_queries(where, params, scope.city)
    report = arrival_stats.build_report(
        _scalar(conn, *queries["approved"]),
        conn.execute(*queries["arrived"]).fetchone(),
        conn.execute(*queries["days"]).fetchall(),
        conn.execute(*queries["sessions"]).fetchall(),
    )
    labels = {row["code"]: row["label"] for row in conn.execute("SELECT code, label FROM cities").fetchall()}
    for s in report["sessions"]:
        s["city_label"] = labels.get(s["city"], s["city"])
    return report


def _enroll_common_cities(conn) -> list[str]:
    """Города, где включена запись на общие сессии (`session_enroll_common_optional`). Читает
    сырую `bot_settings`; коды — города, в которых есть сессии программы."""
    rows = conn.execute(
        "SELECT key, value FROM bot_settings WHERE key LIKE 'session_enroll_common_optional%'"
    ).fetchall()
    settings = {r["key"]: r["value"] for r in rows}
    if not settings:
        return []
    cities_on = (conn.execute(
        "SELECT value FROM bot_settings WHERE key = 'event_city_enabled'"
    ).fetchone() or {"value": None})["value"] == "on"
    codes = [r[0] for r in conn.execute(
        "SELECT DISTINCT city FROM program_sessions WHERE city IS NOT NULL"
    ).fetchall()]
    return enroll_stats.common_cities(settings, codes, cities_on=cities_on)


def enroll_block(conn, scope: Scope) -> dict | None:
    """Раздел «Запись на сессии» страницы «Форум»: по каждой сессии с треком — записано, мест,
    свободно, пришли; плюс «записались хотя бы на одну сессию: N из M одобренных». SQL — общий
    корневой `shared/enroll_stats.py`, те же запросы исполняет бот (вкладка Google-таблицы).
    Общие сессии городов с включённой записью на них идут в списке наравне с трековыми.
    Без ПД — только счётчики и названия сессий. Срез по `scope.city` (привязанный менеджер
    получает свой город принудительно, см. `viewer_scope`).

    `None`, если таблиц записи нет (старая база) или в срезе нет сессий с треком (и общих сессий
    с включённой записью)."""
    def has(name: str) -> bool:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone() is not None

    if not (has("session_enrollments") and has("program_tracks") and has("program_sessions")):
        return None
    cols = {r[1] for r in conn.execute("PRAGMA table_info(program_sessions)").fetchall()}
    if "track_id" not in cols or "enroll_limit" not in cols:
        return None
    common = _enroll_common_cities(conn)
    sql, params = enroll_stats.sessions_query(scope.city, with_checkins=has("checkins"), common=common)
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    if not rows:
        return None
    labels = {r["code"]: r["label"] for r in conn.execute("SELECT code, label FROM cities").fetchall()} if has("cities") else {}
    sessions = enroll_stats.session_summary(rows)
    for s in sessions:
        s["city_label"] = labels.get(s["city"], s["city"])
        s["day_label"] = arrival_stats.day_short(s["day"]) if s.get("day") else "—"
    city_frag, city_params = _city_sql(conn, scope.city)
    season_frag, season_params = _season_sql(conn, scope.season)
    where, uparams = arrival_stats.approved_users_where(
        [city_frag, season_frag], [*city_params, *season_params],
    )
    approved = _scalar(conn, f"SELECT COUNT(*) FROM users WHERE {where}", uparams) or 0
    enrolled = _scalar(conn, *enroll_stats.enrolled_among_query(where, uparams, scope.city, common=common)) or 0
    pct = round(enrolled * 100 / approved) if approved else None
    return {
        "sessions": sessions, "enrolled": enrolled, "approved": approved, "pct": pct,
        "has_arrived": has("checkins"),
    }


def _floor_rows(conn, scope: Scope, city: str | None, day: str, now: datetime) -> dict:
    """Один городской (или без города) отчёт `arrival_stats.build_floor` за день `day`."""
    city_frag, city_params = _city_sql(conn, city)
    season_frag, season_params = _season_sql(conn, scope.season)
    where, params = arrival_stats.approved_users_where(
        [city_frag, season_frag], [*city_params, *season_params],
    )
    is_today = day == now.strftime("%Y-%m-%d")
    # «Идут сейчас» и «за 15 мин» имеют смысл только для сегодняшнего дня; для прошлого дня —
    # окно после конца суток (ноль) и время, в которое ничего не идёт.
    since = (now - timedelta(minutes=arrival_stats.RECENT_MINUTES)).strftime("%Y-%m-%d %H:%M:%S")         if is_today else f"{day} 99"
    now_hm = now.strftime("%H:%M") if is_today else "99:99"
    q = arrival_stats.floor_queries(where, params, day, since, now_hm, city)
    return arrival_stats.build_floor(
        _scalar(conn, *q["approved"]), _scalar(conn, *q["present"]), _scalar(conn, *q["recent"]),
        conn.execute(*q["sessions"]).fetchall(), conn.execute(*q["stands"]).fetchall(),
        conn.execute(*q["buckets"]).fetchall(), now=now if is_today else None,
    )


def arrival_floor(conn, scope: Scope, days: list[dict], day: str | None) -> dict | None:
    """«Сейчас на площадке» на дашборде (бэклог чек-ина №12) за выбранный день: вход по
    15 минут (плотная ось), одобрено, срез по городам и по точкам (вход / сессии дня),
    стойки. `days` — дни с входами из отчёта `arrival_block`; `day` — выбор из ссылки
    (`?arrival_day=`), по умолчанию сегодня, если сегодня уже входили, иначе последний день."""
    if not days:
        return None
    now = msk_now()
    known = [d["day"] for d in days]
    today = now.strftime("%Y-%m-%d")
    if day not in known:
        day = today if today in known else known[-1]
    floor = _floor_rows(conn, scope, scope.city, day, now)
    buckets = arrival_stats.fill_buckets(
        floor["buckets"], now.strftime("%H:%M") if day == today else None,
    )
    running = 0
    cumulative = []
    for _slot, cnt in buckets:
        running += cnt
        cumulative.append(running)
    labels = {row["code"]: row["label"] for row in conn.execute("SELECT code, label FROM cities").fetchall()}
    city_rows = []
    # Срез «По городам» — все известные города, не только включённые. Иначе выключенный
    # город сидит в шапке «Пришли N из M» и пропадает из таблицы, и сумма строк не сходится.
    if scope.city is None and dashboard_flags(conn).get("event_city_enabled") == "on":
        catalog = conn.execute(
            "SELECT code, label FROM cities ORDER BY sort_order ASC, code ASC"
        ).fetchall()
        for c in catalog:
            rep = _floor_rows(conn, scope, c["code"], day, now)
            if rep["approved"] or rep["present"]:
                city_rows.append({"label": c["label"], "present": rep["present"],
                                  "approved": rep["approved"], "pct": rep["pct"]})
    points = [{"label": "🚪 Вход", "count": floor["present"], "capacity": None, "fill_pct": None,
               "live": False}]
    for s in floor["sessions"]:
        hall = f" · {s['hall']}" if s["hall"] else ""
        city = f"{labels.get(s['city'], s['city'])} · " if scope.city is None else ""
        points.append({"label": f"{city}{s['start']}–{s['end']}{hall} · {s['title']}",
                       "count": s["count"], "capacity": s["capacity"], "fill_pct": s["fill_pct"],
                       "live": s["live"]})
    return {
        "day": day,
        "day_label": arrival_stats.day_short(day),
        "is_today": day == today,
        "days": [{"day": d["day"], "label": d["label"]} for d in days],
        "approved": floor["approved"], "present": floor["present"], "pct": floor["pct"],
        "recent": floor["recent"],
        # NB: ключ НЕ "values" — та же ловушка Jinja2/bound-метода, что у daily_chart.
        "chart": {"labels": [slot for slot, _ in buckets], "counts": [cnt for _, cnt in buckets],
                  "cumulative": cumulative} if buckets else None,
        "cities": city_rows,
        "points": points,
        "stands": [{**st, "gap_text": arrival_stats.gap_text(st["median_gap_sec"])}
                   for st in floor["stands"]],
        "idle_minutes": arrival_stats.IDLE_MINUTES,
    }


def arrival_for_day(conn, scope: Scope, day: str) -> dict | None:
    """Одобрено, пришли и процент ровно за день, в который уже были входы.

    `arrival_floor` сюда не годится: дня нет в списке — она подставляет другой.
    Пустой срез — `None`, не нули. У `_floor_rows` «одобрено» считается за сезон,
    и на дне без отметок это выглядит как чужой приход. Таблицы `checkins` нет,
    блок прихода пуст или дня нет среди дней с входами — `_floor_rows` не звать.
    """
    block = arrival_block(conn, scope)
    if not block:
        return None
    known = {row["day"] for row in block.get("days") or [] if row.get("day")}
    if day not in known:
        return None
    floor = _floor_rows(conn, scope, scope.city, day, msk_now())
    return {
        "approved": floor["approved"],
        "present": floor["present"],
        "pct": floor["pct"],
    }


def questions_block(conn, scope: Scope) -> dict | None:
    """`None`, если в скоупе страницы (город + сезон) нет ни одного вопроса делегата.

    D-2: тумблера `dashboard_block_questions` НЕТ и заводить его не нужно — в отличие от
    геймы (отключаемый модуль, дефолт «off», может быть выключен при живых данных), вопрос
    задать может любой делегат, это базовая функция бота, а не модуль. Единственный
    осмысленный гейт — наличие данных в скоупе, ровно как у `city_cut` в
    `build_page_context` (тумблера тоже нет, экран появляется по условию). Заводить настройку
    ради «выключить блок, который и так не показывается без данных» — против правила проекта
    «менеджер настраивает нужное, а не всё подряд».

    JOIN на `users` — внутренний (как и у `game_block`): вопрос делегата, чья строка в `users`
    уже удалена, в блок не попадёт — это цена скоупа по городу/сезону. Журнал вопросов в боте
    (`list_questions_page`) делегата по-прежнему показывает — там LEFT JOIN, другая семантика.
    """
    parts, params = _scope_sql(conn, scope)

    total = _scalar(
        conn,
        "SELECT COUNT(*) FROM delegate_questions q "
        f"JOIN users ON users.telegram_id = q.user_id{_where(parts)}",
        params,
    ) or 0
    if total == 0:
        return None

    counts = {"new": 0, "in_work": 0, "answered": 0}
    status_sql = (
        f"SELECT {_QUESTION_STATUS_CASE} AS status, COUNT(*) AS cnt "
        "FROM delegate_questions q JOIN users ON users.telegram_id = q.user_id"
        f"{_where(parts)} GROUP BY 1"
    )
    for row in conn.execute(status_sql, params).fetchall():
        if row["status"] in counts:
            counts[row["status"]] = row["cnt"]

    answered = counts["answered"]
    answered_share = round(answered / total * 100, 1) if total else None
    waiting_now = counts["new"] + counts["in_work"]

    avg_answer_minutes = _avg_question_answer_minutes(conn, parts, params)

    # `ORDER BY julianday(q.asked_at) ASC LIMIT 1`, а НЕ `MIN(q.asked_at)`: `MIN` на TEXT-колонке
    # сравнивает строки побайтово, а формат разделителя даты/времени в проекте не один и тот же
    # (ISO «T» у текущего кода, легаси-строка с пробелом у старых записей) — при СОВПАДАЮЩЕЙ дате
    # пробел (0x20) лексикографически МЕНЬШЕ «T» (0x54), и `MIN` мог бы выбрать более новую
    # легаси-строку вместо реально самой старой ISO-строки того же дня. `julianday()` сравнивает
    # РАЗОБРАННОЕ время, а не байты, поэтому не подвержен этой ловушке (тот же приём уже
    # используется для отсечки в `_avg_question_answer_minutes`/`_avg_processing_minutes`).
    oldest_waiting_raw = _scalar(
        conn,
        "SELECT q.asked_at FROM delegate_questions q "
        f"JOIN users ON users.telegram_id = q.user_id{_where(parts + ['q.delivered_at IS NULL'])} "
        "ORDER BY julianday(q.asked_at) ASC LIMIT 1",
        params,
    )
    oldest_waiting_minutes = None
    if oldest_waiting_raw:
        try:
            asked = datetime.fromisoformat(oldest_waiting_raw)
        except (ValueError, TypeError):
            # Битый штамп -- не роняем страницу, просто нечем посчитать возраст (тот же
            # fail-soft, что _month_label/game_block.pending_oldest_minutes).
            asked = None
        if asked is not None:
            # D-4: возраст самого старого считаем от datetime.utcnow(), а НЕ msk_now(),
            # как соседний game_block. Квик 260912-mcj перевёл game_submissions.submitted_at
            # на московский msk_now() (handlers/user_actions.py) -- у game_block это по-прежнему
            # верно (обе стороны сравнения теперь на одних часах). У вопросов штампы остаются
            # UTC (create_question/claim_question/set_question_answer пишут
            # datetime.utcnow().isoformat()) -- разница с московским "сейчас" завысила бы
            # ожидание на смещение таймзоны (+3 ч). Копировать msk_now() у game_block здесь
            # НЕЛЬЗЯ -- это разные семьи меток времени.
            oldest_waiting_minutes = round(
                (datetime.utcnow() - asked).total_seconds() / 60.0, 1
            )

    top_sql = (
        "SELECT COALESCE(NULLIF(TRIM(q.answered_by_name), ''), '') AS name, "
        "COUNT(*) AS answered "
        "FROM delegate_questions q JOIN users ON users.telegram_id = q.user_id"
        f"{_where(parts + ['q.delivered_at IS NOT NULL'])} "
        "GROUP BY name ORDER BY answered DESC, name ASC LIMIT ?"
    )
    top_rows = conn.execute(top_sql, params + (_QUESTIONS_TOP_MANAGERS_LIMIT,)).fetchall()
    top_managers = [
        {"name": row["name"] or "без имени", "answered": row["answered"]}
        for row in top_rows
    ]

    return {
        "total": total,
        "new": counts["new"],
        "in_work": counts["in_work"],
        "answered": answered,
        "answered_share": answered_share,
        "waiting_now": waiting_now,
        "avg_answer_minutes": avg_answer_minutes,
        "avg_answer_label": format_processing_time(avg_answer_minutes),
        "oldest_waiting_minutes": oldest_waiting_minutes,
        "oldest_waiting_label": format_processing_time(oldest_waiting_minutes),
        "top_managers": top_managers,
    }


# ── Квик 260914-rgr (RGR-01..07): страница «Чат» ─────────────────────────────────────────
#
# Повтор `database.db.CHAT_PRESENT_STATUSES` — этот модуль ничего из `database/db.py` не
# импортирует (см. докстринг наверху файла, D-17: read-only периметр, отдельный процесс).
# Дрейф между копиями ловит `tests/test_dashboard_chat_260914.py`.
_CHAT_PRESENT_STATUSES = ("creator", "administrator", "member")
_CHAT_PER_CITY_SEP = "__city__"


def chat_bindings(conn) -> list[dict]:
    """Список привязанных чатов: `{"city": код|None, "label": подпись города/«Общий чат»,
    "chat_id": int, "title": название чата из группы}`. Мусорное/неразбираемое значение
    (не целое число) пропускается — тот же приём, что у `services.chat_tracking.bound_chats`
    на стороне бота (независимая копия — read-only процесс своей БД не пишет)."""
    rows = conn.execute(
        "SELECT key, value FROM bot_settings WHERE key LIKE 'delegate_chat_id%'"
    ).fetchall()
    out: list[dict] = []
    prefix = f"delegate_chat_id{_CHAT_PER_CITY_SEP}"
    for row in rows:
        key, value = row["key"], row["value"]
        if not value:
            continue
        try:
            chat_id = int(value)
        except (TypeError, ValueError):
            continue
        if key == "delegate_chat_id":
            code = None
        elif key.startswith(prefix):
            code = key[len(prefix):]
            if not code:
                continue
        else:
            continue  # чужой ключ, случайно попавший под LIKE (не должно бывать, но не наш)
        title_key = "delegate_chat_title" if code is None else f"delegate_chat_title{_CHAT_PER_CITY_SEP}{code}"
        title_row = conn.execute(
            "SELECT value FROM bot_settings WHERE key = ?", (title_key,)
        ).fetchone()
        title = title_row["value"] if title_row is not None and title_row["value"] else None
        if code is None:
            label = "Общий чат"
        else:
            city_row = conn.execute("SELECT label, sort_order FROM cities WHERE code = ?", (code,)).fetchone()
            label = city_row["label"] if city_row is not None else code
        order = -1 if code is None else (city_row["sort_order"] if city_row is not None and city_row["sort_order"] is not None else 10**6)
        out.append({"city": code, "label": label, "chat_id": chat_id, "title": title or label, "_order": order})
    # Порядок — как города в боте (sort_order), общий чат первым; вкладки «Чат:» на странице чата
    # и «первый по умолчанию» опираются на него, а не на порядок ключей в bot_settings.
    out.sort(key=lambda c: (c["_order"], c["label"]))
    for c in out:
        del c["_order"]
    return out


def chat_last_sync_at(conn, chat_id: int) -> str | None:
    """Дата последней сверки/события по этому чату — MAX(`updated_at`) по `chat_members`.
    Независимая read-only копия `database.db.chat_last_sync_at` (тот же приём, что у
    `_CHAT_PRESENT_STATUSES` выше в этом файле) — модуль не импортирует `database/db.py`
    (D-17: read-only периметр, отдельный процесс)."""
    row = conn.execute(
        "SELECT MAX(updated_at) AS last_sync FROM chat_members WHERE chat_id = ?", (chat_id,),
    ).fetchone()
    return row["last_sync"] if row is not None else None


def _chat_scope_ok(scope: Scope, chat: dict) -> bool:
    """Менеджер, привязанный к городу (`scope.city` задан), не должен получить числа чужого
    чата — даже если что-то вызовет эту функцию мимо уже отфильтрованного списка чатов."""
    return scope.city is None or chat["city"] == scope.city


def _user_season_sql(conn, season: str | None) -> tuple[str, list]:
    """`_season_sql` с префиксом `u.`, чтобы колонка не путалась в JOIN с участниками чата."""
    frag, params = _season_sql(conn, season)
    if not frag:
        return "", []
    return frag.replace("season", "u.season"), list(params)


def _approved_population_sql(conn, scope: Scope, chat: dict) -> tuple[str, list]:
    """Город чата и сезон страницы. Другой именованный сезон в текущий знаменатель не входит.
    `season IS NULL` при выбранном «текущем» сезоне считается этим сезоном, как на главной."""
    frags: list[str] = []
    params: list = []
    if chat["city"] is not None:
        frag, city_params = _city_fragment(conn, chat["city"])
        frags.append(frag)
        params.extend(city_params)
    season_frag, season_params = _user_season_sql(conn, scope.season)
    if season_frag:
        frags.append(season_frag)
        params.extend(season_params)
    return "".join(f" AND {frag}" for frag in frags), params


def chat_overview(conn, scope: Scope, chat: dict) -> dict:
    """Одобрено / в чате / не в чате / в чате, но не зарегистрированы — для ОДНОГО чата.
    Город — город чата. Сезон — сезон страницы (`_season_sql`), тот же, что у «одобрено» на главной.
    Люди другого сезона в три числа не входят. «В чате без заявки» сезону не принадлежит."""
    if not _chat_scope_ok(scope, chat):
        return {"approved": 0, "in_chat": 0, "not_in_chat": 0, "unknown_members": 0}
    where_people, people_params = _approved_population_sql(conn, scope, chat)
    present_ph = ",".join("?" for _ in _CHAT_PRESENT_STATUSES)

    approved = _scalar(
        conn, f"SELECT COUNT(*) FROM users u WHERE u.status = 'approved'{where_people}", people_params,
    ) or 0
    in_chat = _scalar(
        conn,
        f"SELECT COUNT(*) FROM users u WHERE u.status = 'approved'{where_people} AND EXISTS "
        "(SELECT 1 FROM chat_members cm WHERE cm.telegram_id = u.telegram_id AND "
        f"cm.chat_id = ? AND cm.status IN ({present_ph}))",
        (*people_params, chat["chat_id"], *_CHAT_PRESENT_STATUSES),
    ) or 0
    unknown_members = _scalar(
        conn,
        f"SELECT COUNT(*) FROM chat_members cm WHERE cm.chat_id = ? AND cm.status IN "
        f"({present_ph}) AND NOT EXISTS (SELECT 1 FROM users u WHERE u.telegram_id = cm.telegram_id)",
        (chat["chat_id"], *_CHAT_PRESENT_STATUSES),
    ) or 0
    return {
        "approved": approved, "in_chat": in_chat,
        "not_in_chat": approved - in_chat, "unknown_members": unknown_members,
    }


def _has_column(conn, table: str, column: str) -> bool:
    """Есть ли колонка в таблице: read-only процесс может смотреть на БД, где бот ещё не
    перезапущен с новой миграцией."""
    return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})").fetchall())


_CHAT_WHO_KEYS = (
    "approved_here", "approved_other", "rejected", "pending", "other_status",
    "delegation", "started", "chat_admin", "unidentified",
)


def _chat_who_labels(chat: dict) -> dict:
    here = "Одобрены, этот город" if chat["city"] is not None else "Одобрены"
    return {
        "approved_here": (
            here,
            "заявка одобрена в выбранный сезон"
            + (", город заявки совпадает с чатом" if chat["city"] is not None else ""),
        ),
        "approved_other": ("Одобрены, но другой город или сезон",
                           "заявка одобрена не в этот город или не в выбранный сезон"),
        "rejected": ("Отклонены, но остались в чате", "заявку отклонили, из чата не вышли"),
        "pending": ("Заявка ещё на модерации", ""),
        "other_status": ("Заявка в другом статусе", ""),
        "delegation": ("Делегации из внешней формы",
                       "заявки в боте нет, но @ник совпал с ответом во внешней форме "
                       "(Яндекс Форма делегаций)"),
        "started": ("Начали анкету и не отправили", ""),
        "chat_admin": ("Админы чата", "команда чата, заявка им не нужна"),
        "unidentified": ("Не опознаны",
                         "ни заявки, ни ответа в форме; часто это люди без @ника — бот "
                         "узнаёт ники при сверке состава чата"),
    }


def chat_who_breakdown(conn, scope: Scope, chat: dict) -> dict:
    """Кто сейчас в чате: ОДИН агрегатный запрос, каждый присутствующий попадает ровно в одну
    категорию (порядок веток CASE = приоритет), сумма строк = число присутствующих. Ник
    сравнивается только внутри EXISTS — колонки ника и имени не выбираются."""
    labels = _chat_who_labels(chat)
    counts = {key: 0 for key in _CHAT_WHO_KEYS}
    if _chat_scope_ok(scope, chat):
        present_ph = ",".join("?" for _ in _CHAT_PRESENT_STATUSES)
        if chat["city"] is None:
            here_sql, here_params = "u.status = 'approved'", []
        else:
            frag, here_params = _city_fragment(conn, chat["city"])
            here_sql = f"u.status = 'approved' AND {frag}"
            here_params = list(here_params)
        season_frag, season_params = _user_season_sql(conn, scope.season)
        if season_frag:
            here_sql = f"{here_sql} AND {season_frag}"
            here_params = [*here_params, *season_params]
        delegation = ""
        if _has_column(conn, "external_form_answers", "username_needle"):
            delegation = (
                "WHEN EXISTS (SELECT 1 FROM chat_usernames cu JOIN external_form_answers a "
                "ON a.username_needle = LOWER(LTRIM(cu.username, '@')) WHERE cu.telegram_id = cm.telegram_id "
                "AND cu.username IS NOT NULL AND a.username_needle != '') THEN 'delegation' "
            )
        rows = conn.execute(
            f"SELECT CASE WHEN {here_sql} THEN 'approved_here' "
            "WHEN u.status = 'approved' THEN 'approved_other' "
            "WHEN u.status = 'rejected' THEN 'rejected' "
            "WHEN u.status = 'pending' THEN 'pending' "
            "WHEN u.telegram_id IS NOT NULL THEN 'other_status' "
            f"{delegation}"
            "WHEN EXISTS (SELECT 1 FROM reg_started rs WHERE rs.telegram_id = cm.telegram_id) "
            "THEN 'started' "
            "WHEN EXISTS (SELECT 1 FROM chat_admins ca WHERE ca.chat_id = cm.chat_id "
            "AND ca.telegram_id = cm.telegram_id) THEN 'chat_admin' "
            "ELSE 'unidentified' END AS cat, COUNT(*) AS cnt "
            "FROM chat_members cm LEFT JOIN users u ON u.telegram_id = cm.telegram_id "
            f"WHERE cm.chat_id = ? AND cm.status IN ({present_ph}) GROUP BY cat",
            (*here_params, chat["chat_id"], *_CHAT_PRESENT_STATUSES),
        ).fetchall()
        for row in rows:
            counts[row["cat"]] = row["cnt"]
    present = sum(counts.values())
    return {
        "present": present,
        "no_application": sum(counts[k] for k in ("delegation", "started", "chat_admin", "unidentified")),
        "rows": [{"key": k, "label": labels[k][0], "hint": labels[k][1], "count": counts[k]}
                 for k in _CHAT_WHO_KEYS],
    }


def chat_form_delegations(conn, scope: Scope, chat: dict) -> dict | None:
    """Ответы внешних форм с вопросом про ник: `answers` — всего, `in_chat` — чьи авторы сейчас
    в ЭТОМ чате (по matched_telegram_id, по нику из chat_usernames или из users). Отдельная
    метрика, в сумму разбивки не входит. Форма к городу не привязана, поэтому строка есть на
    карточке любого чата, где такие ответы есть; `in_chat` считает только присутствующих здесь,
    так что в чате другого города он естественно близок к нулю. None — нечего показывать."""
    if not _chat_scope_ok(scope, chat):
        return None
    if not _has_column(conn, "external_form_answers", "username_needle"):
        return None
    forms = ("FROM external_form_answers a JOIN external_forms f ON f.id = a.form_id "
             "WHERE f.key_username_q IS NOT NULL")
    total = _scalar(conn, f"SELECT COUNT(*) {forms}") or 0
    if not total:
        return None
    present_ph = ",".join("?" for _ in _CHAT_PRESENT_STATUSES)
    in_chat = _scalar(
        conn,
        f"SELECT COUNT(*) {forms} AND EXISTS (SELECT 1 FROM chat_members cm "
        f"WHERE cm.chat_id = ? AND cm.status IN ({present_ph}) AND ("
        "cm.telegram_id = a.matched_telegram_id OR (a.username_needle != '' AND ("
        "EXISTS (SELECT 1 FROM chat_usernames cu WHERE cu.telegram_id = cm.telegram_id "
        "AND LOWER(LTRIM(cu.username, '@')) = a.username_needle) "
        "OR EXISTS (SELECT 1 FROM users u WHERE u.telegram_id = cm.telegram_id "
        "AND LOWER(u.username) = a.username_needle)))))",
        (chat["chat_id"], *_CHAT_PRESENT_STATUSES),
    ) or 0
    return {"answers": total, "in_chat": in_chat}


def chat_joins_daily(conn, chat_id: int) -> list[tuple[str, int]]:
    """Плотный календарь вступлений по дням — из `chat_events` (`event = 'join'`), тот же
    приём заполнения дыр, что `daily_registrations`."""
    rows = conn.execute(
        "SELECT substr(ts, 1, 10) AS day, COUNT(*) AS cnt FROM chat_events "
        "WHERE chat_id = ? AND event = 'join' GROUP BY day ORDER BY day ASC",
        (chat_id,),
    ).fetchall()
    sparse = [(row["day"], row["cnt"]) for row in rows]
    return _fill_missing_days(sparse)


# Служебный аккаунт Telegram (автопересылки связанного канала). До квика 260927 его
# сообщения засчитывались в chat_activity как делегату; накопленные строки не показываем.
_SERVICE_USER_ID = 777000


def chat_messages_daily(conn, chat_id: int) -> list[tuple[str, int]]:
    """Плотный календарь сообщений по дням — `SUM(messages)` из `chat_activity` (без служебного
    777000)."""
    rows = conn.execute(
        "SELECT day, SUM(messages) AS cnt FROM chat_activity WHERE chat_id = ? "
        "AND telegram_id != ? GROUP BY day ORDER BY day ASC",
        (chat_id, _SERVICE_USER_ID),
    ).fetchall()
    sparse = [(row["day"], row["cnt"]) for row in rows]
    return _fill_missing_days(sparse)


def chat_not_joined(conn, scope: Scope, chat: dict, limit: int = 200) -> list[dict]:
    """Одобренные без присутствия в чате — telegram_id, город, дата одобрения, новые сверху.

    Отклонение от планового текста задачи («ФИО, @ник, город, дата одобрения»): имя и ник —
    персональные данные делегата, а `dashboard/queries.py` — единственный модуль дашборда с
    ЖЁСТКИМ структурным сторожем «без ПД» (D-17, `tests/test_dashboard_queries.py::
    test_queries_module_never_selects_pii_columns`, сканирует исходник на колонки-персоналии
    из карточки заявки). Дашборд — отдельный веб-периметр за Cloudflare Tunnel для держателей
    права `stats` (шире, чем доступ к самому боту) — персоналии туда осознанно не пускают ни
    в одном другом запросе модуля. Числовой telegram-идентификатор персоналией не считается
    (уже используется дашбордом как identity сессии) — менеджер находит человека по нему в
    самом боте («📇 Список заявок»), где персоналии уже показываются штатно."""
    if not _chat_scope_ok(scope, chat):
        return []
    where_people, people_params = _approved_population_sql(conn, scope, chat)
    present_ph = ",".join("?" for _ in _CHAT_PRESENT_STATUSES)
    rows = conn.execute(
        "SELECT u.telegram_id, u.event_city, u.approved_at FROM users u "
        f"WHERE u.status = 'approved'{where_people} AND NOT EXISTS (SELECT 1 FROM chat_members cm "
        "WHERE cm.telegram_id = u.telegram_id AND cm.chat_id = ? AND cm.status IN "
        f"({present_ph})) ORDER BY u.approved_at DESC LIMIT ?",
        (*people_params, chat["chat_id"], *_CHAT_PRESENT_STATUSES, limit),
    ).fetchall()
    out: list[dict] = []
    for row in rows:
        city_code = row["event_city"]
        city_label_text = None
        if city_code:
            city_row = conn.execute("SELECT label FROM cities WHERE code = ?", (city_code,)).fetchone()
            city_label_text = city_row["label"] if city_row is not None else city_code
        out.append({
            "telegram_id": row["telegram_id"],
            "city": city_label_text,
            "approved_at": row["approved_at"],
        })
    return out


# ── рефералы (задача владельца «считать в дашборде инфу по рефералкам») ─────────────────────
#
# Источник — ИСКЛЮЧИТЕЛЬНО `users.referrer_id` (поданные заявки). Ни `reg_started`, ни
# `reg_drafts` не хранят `referrer_id` отдельной колонкой (`reg_drafts.meta` теоретически может
# нести его внутри JSON, но парсить построчно ради незавершённых анкет — риск без ценности:
# бросивший анкету делегат ещё не выбрал ни город, ни сезон, посчитать его в СКОУПЕ страницы
# нечем) — незавершённые сюда осознанно не попадают, только поданные заявки.
#
# Подпись пригласившего — telegram-ник (`users.username`), НЕ ФИО из анкеты: ту колонку этот
# модуль структурно не читает (D-17, test_queries_module_never_selects_pii_columns). Без ника —
# показываем telegram_id (тот же приём, что у `chat_not_joined`).

_REFERRAL_TOP_LIMIT = 20

_REFERRAL_STATUS_LABELS = {
    "pending": "На модерации",
    "approved": "Одобрено",
    "rejected": "Отклонено",
}


def _referral_status_label(status: "str | None") -> str:
    if not status:
        return "—"
    return _REFERRAL_STATUS_LABELS.get(status, status)


def referral_summary(conn, scope: Scope) -> dict:
    """Итоги блока «Рефералы» в скоупе (город+сезон): сколько заявок пришло по ссылкам (и
    какая это доля от всех заявок скоупа), их статусы, сколько делегатов имеют свою ссылку
    (`is_ambassador`) и сколько ответили «да» на вопрос об амбассадорстве
    (`is_ambassador_candidate`), сколько человек привели хотя бы одного делегата."""
    parts, params = _scope_sql(conn, scope)
    total_all = _scalar(conn, f"SELECT COUNT(*) FROM users{_where(parts)}", params) or 0

    ref_parts = parts + ["referrer_id IS NOT NULL"]
    referred_total = _scalar(
        conn, f"SELECT COUNT(*) FROM users{_where(ref_parts)}", params
    ) or 0

    statuses = {"pending": 0, "approved": 0, "rejected": 0}
    rows = conn.execute(
        f"SELECT status, COUNT(*) AS cnt FROM users{_where(ref_parts)} GROUP BY status", params
    ).fetchall()
    for row in rows:
        if row["status"] in statuses:
            statuses[row["status"]] = row["cnt"]

    ambassadors = _scalar(
        conn, f"SELECT COUNT(*) FROM users{_where(parts + ['is_ambassador = 1'])}", params
    ) or 0
    candidates = _scalar(
        conn,
        f"SELECT COUNT(*) FROM users{_where(parts + ['is_ambassador_candidate = 1'])}",
        params,
    ) or 0
    inviters = _scalar(
        conn, f"SELECT COUNT(DISTINCT referrer_id) FROM users{_where(ref_parts)}", params
    ) or 0

    return {
        "total_all": total_all,
        "referred_total": referred_total,
        "referred_share": (
            round(referred_total / total_all * 100, 1) if total_all else None
        ),
        "referred_pending": statuses["pending"],
        "referred_approved": statuses["approved"],
        "referred_rejected": statuses["rejected"],
        "ambassadors": ambassadors,
        "candidates": candidates,
        "inviters": inviters,
    }


def referral_top(conn, scope: Scope) -> list[dict]:
    """Топ-`_REFERRAL_TOP_LIMIT` пригласивших — группировка по `referrer_id` СРЕДИ
    приглашённых В СКОУПЕ страницы (город+сезон приглашённого, а не самого пригласившего:
    воронка про того, КОГО привели). Пригласивший может быть удалён из `users`
    (`referrer_id` без соответствующей строки) — такая строка получает `deleted=True` вместо
    падения (аналог LEFT JOIN, только вторым запросом — тот же приём, что у `city_comparison`,
    который тоже резолвит справочник по одному коду за раз)."""
    parts, params = _scope_sql(conn, scope)
    ref_parts = parts + ["referrer_id IS NOT NULL"]
    sql = (
        "SELECT referrer_id, COUNT(*) AS total, "
        "SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) AS approved "
        f"FROM users{_where(ref_parts)} GROUP BY referrer_id "
        "ORDER BY total DESC, referrer_id ASC LIMIT ?"
    )
    rows = conn.execute(sql, params + (_REFERRAL_TOP_LIMIT,)).fetchall()

    result: list[dict] = []
    for row in rows:
        referrer_id = row["referrer_id"]
        referrer = conn.execute(
            "SELECT username, event_city, status, is_ambassador FROM users WHERE telegram_id = ?",
            (referrer_id,),
        ).fetchone()
        if referrer is None:
            result.append({
                "telegram_id": referrer_id,
                "username": None,
                "deleted": True,
                "city": None,
                "status_label": "—",
                "is_ambassador": False,
                "total": row["total"],
                "approved": row["approved"] or 0,
            })
            continue
        city_code = referrer["event_city"]
        city_label = None
        if city_code:
            city_row = conn.execute(
                "SELECT label FROM cities WHERE code = ?", (city_code,)
            ).fetchone()
            city_label = city_row["label"] if city_row is not None else city_code
        result.append({
            "telegram_id": referrer_id,
            "username": referrer["username"],
            "deleted": False,
            "city": city_label,
            "status_label": _referral_status_label(referrer["status"]),
            "is_ambassador": bool(referrer["is_ambassador"]),
            "total": row["total"],
            "approved": row["approved"] or 0,
        })
    return result


def referral_daily(conn, scope: Scope) -> list[tuple[str, int]]:
    """Плотный календарь регистраций по реф-ссылкам — тот же приём заполнения дыр, что
    `daily_registrations`, сужено `referrer_id IS NOT NULL`."""
    parts, params = _scope_sql(conn, scope)
    date_parts = parts + [
        "referrer_id IS NOT NULL",
        "registration_date IS NOT NULL",
        "TRIM(registration_date) != ''",
    ]
    rows = conn.execute(
        "SELECT substr(registration_date, 1, 10) AS day, COUNT(*) AS cnt FROM users"
        f"{_where(date_parts)} GROUP BY day ORDER BY day ASC",
        params,
    ).fetchall()
    sparse = [(row["day"], row["cnt"]) for row in rows]
    return _fill_missing_days(sparse)


def referral_city_breakdown(conn, scope: Scope) -> list[tuple[str, int]]:
    """Разрез приглашённых по ссылке по городам мероприятия — только когда включён модуль
    городов (`event_city_enabled`, тот же гейт, что у `breakdown('event_city', …)`) и страница
    смотрит на «все города» (`scope.city is None`) — менеджеру, привязанному к своему городу,
    разрез по городам самого себя ничего не добавляет (D-10 показывает такому менеджеру только
    его город целиком)."""
    flags = dashboard_flags(conn)
    if flags.get("event_city_enabled") != "on" or scope.city is not None:
        return []
    parts, params = _scope_sql(conn, scope)
    city_parts = parts + [
        "referrer_id IS NOT NULL",
        "event_city IS NOT NULL", "TRIM(event_city) != ''", "event_city != '-'",
    ]
    rows = conn.execute(
        "SELECT event_city AS code, COUNT(*) AS cnt FROM users"
        f"{_where(city_parts)} GROUP BY event_city ORDER BY cnt DESC",
        params,
    ).fetchall()
    result: list[tuple[str, int]] = []
    for row in rows:
        city_row = conn.execute(
            "SELECT label FROM cities WHERE code = ?", (row["code"],)
        ).fetchone()
        label = city_row["label"] if city_row is not None else row["code"]
        result.append((label, row["cnt"]))
    return result


def referral_block(conn, scope: Scope) -> dict | None:
    """`None`, если тумблер `dashboard_block_referrals` выключен ИЛИ в скоупе странице
    нечего показать (нет ни одной заявки по ссылке, ни амбассадоров, ни кандидатов) — та же
    семантика «тумблер + наличие данных», что у `game_block`/`questions_block`."""
    flags = dashboard_flags(conn)
    if not dashboard_block_on(
        conn, "dashboard_block_referrals", scope.city, flags.get("dashboard_block_referrals"),
    ):
        return None

    summary = referral_summary(conn, scope)
    if not summary["referred_total"] and not summary["ambassadors"] and not summary["candidates"]:
        return None

    daily_rows = referral_daily(conn, scope)
    return {
        "summary": summary,
        "top": referral_top(conn, scope),
        "daily": daily_rows,
        "city_cut": referral_city_breakdown(conn, scope),
    }


# ── амбассадоры и волны (D-33/D-34) ──────────────────────────────────────────────────────
#
# Формулы — `.planning/phases/32-ambassador-waves/32-RESEARCH-DOMAIN.md`, раздел «Metric
# Definitions (D-33)». Схема — план 32-01 (`ambassador_waves`/`wave_results`/
# `referral_credits`, колонки `game_tasks.wave_id`/`audience`, `coins.task_id`,
# `users.is_ambassador`/`ambassador_since`). Сервис `services/amb/ambassador_waves.py`
# (параллельный план 32-03) считает ТЕ ЖЕ метрики для бота — держать в синхроне с этим модулем
# при изменении формул; здесь — независимая read-only реализация (дашборд не импортирует
# сервисы бота, см. модульный докстринг файла), сверка чисел — тест
# `test_ambassador_block_matches_domain_fixture` на общей фикстуре.

_AMBASSADOR_ROWS_LIMIT = 20

# Копия `database.db.NO_DEADLINE_AT` — модуль НЕ импортирует `database.db` (см. докстринг
# файла), дрейф ловит `test_ambassador_no_deadline_sentinel_matches_bot_db`.
_NO_DEADLINE_AT = "9999-12-31 23:59:59"


def _ambassador_current_wave(conn, scope: Scope) -> "dict | None":
    """Волна, в чьи даты попадает «сейчас» (МСК); если такой нет — последняя ОБЪЯВЛЕННАЯ
    волна скоупа. Единственная таблица в запросе — `ambassador_waves`, колонка `event_city`
    не квалифицируется (`_user_scoped_parts` здесь не нужен, ни с чем не джойнимся).

    Фикс WR-14 (фаза 32): `state != 'draft'` — та же оговорка, что у бота
    (`database.db.wave_at`, «состояние не 'draft'»). Без неё «Скопировать прошлую» с датами,
    захватывающими текущий момент, подставляла дашборду ещё не запущенный черновик — на
    боевом рейтинге волны амбассадоров бота эта волна не видна вовсе."""
    city_frag, city_params = _city_sql(conn, scope.city)
    parts = [city_frag] if city_frag else []
    now = msk_now().strftime("%Y-%m-%d %H:%M:%S")
    state_not_draft = "state != 'draft'"
    row = conn.execute(
        f"SELECT * FROM ambassador_waves{_where(parts + ['starts_at <= ?', 'ends_at >= ?', state_not_draft])} "
        "ORDER BY starts_at DESC LIMIT 1",
        tuple(city_params) + (now, now),
    ).fetchone()
    if row is None:
        row = conn.execute(
            f"SELECT * FROM ambassador_waves{_where(parts + ['state = ?'])} "
            "ORDER BY ends_at DESC LIMIT 1",
            tuple(city_params) + ("announced",),
        ).fetchone()
    return dict(row) if row is not None else None


def _ambassador_funnel(conn, scope: Scope) -> list[dict]:
    """Воронка приглашённых на амбассадора: подали / одобрены / оплатили / уже принесли
    баллы (`referral_credits`). Группировка одним запросом по ВСЕМ `referrer_id` (без городского
    скоупа приглашённого — воронка про амбассадора, не про город приглашённого), городской скоуп
    применяется только к списку самих амбассадоров. Сортировка по числу одобренных, потолок —
    `_AMBASSADOR_ROWS_LIMIT`.

    IN-08 (32-REVIEW.md): приглашённый фильтруется СВОИМ сезоном (`_season_sql`, D-13 —
    `season=None` значит текущий) — раньше воронка считала приглашённых ВСЕХ сезонов, и
    амбассадор, приглашавший людей в прошлом сезоне, показывал завышенную воронку в разрезе
    текущего события. Городской скоуп на приглашённого по-прежнему не накладывается (см. абзац
    выше) — только сезон."""
    parts, params = _scope_sql(conn, scope)
    ambassadors = conn.execute(
        f"SELECT telegram_id, username FROM users{_where(parts + ['is_ambassador = 1'])}",
        params,
    ).fetchall()
    if not ambassadors:
        return []
    amb_usernames = {row["telegram_id"]: row["username"] for row in ambassadors}

    season_frag, season_params = _season_sql(conn, scope.season)
    funnel_rows = conn.execute(
        "SELECT referrer_id, COUNT(*) AS submitted, "
        "SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) AS approved, "
        "SUM(CASE WHEN payment_status = 'paid' THEN 1 ELSE 0 END) AS paid "
        f"FROM users{_where(['referrer_id IS NOT NULL', season_frag])} GROUP BY referrer_id",
        tuple(season_params),
    ).fetchall()
    funnel_by_id = {row["referrer_id"]: row for row in funnel_rows}

    # у referral_credits тоже есть колонка season — в JOIN фильтр сезона квалифицируем по users
    credited_frags = [season_frag.replace("season", "u.season")]
    rc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(referral_credits)")}
    if {"referrer_was_ambassador", "excluded_at", "revoked_at"} <= rc_cols:
        credited_frags.append(
            "COALESCE(rc.referrer_was_ambassador, 1) = 1 AND rc.excluded_at IS NULL "
            "AND rc.revoked_at IS NULL"
        )
    credited_rows = conn.execute(
        "SELECT rc.referrer_id, COUNT(*) AS credited FROM referral_credits rc "
        f"JOIN users u ON u.telegram_id = rc.invitee_id{_where(credited_frags)} "
        "GROUP BY rc.referrer_id",
        tuple(season_params),
    ).fetchall()
    credited_by_id = {row["referrer_id"]: row["credited"] for row in credited_rows}

    result = []
    for telegram_id, username in amb_usernames.items():
        row = funnel_by_id.get(telegram_id)
        result.append({
            "telegram_id": telegram_id,
            "username": username,
            "submitted": row["submitted"] if row else 0,
            "approved": (row["approved"] or 0) if row else 0,
            "paid": (row["paid"] or 0) if row else 0,
            "credited": credited_by_id.get(telegram_id, 0),
        })
    result.sort(key=lambda r: (-r["approved"], r["telegram_id"]))
    return result[:_AMBASSADOR_ROWS_LIMIT]


def _ambassador_wave_results_snapshot(conn, wave: dict) -> list[dict]:
    """Фикс WR-14 (фаза 32): волна `announced` — читаем неизменяемый снимок призёров
    `wave_results` (D-17), а НЕ пересчитываем по `coins`/`referral_credits`. Сдача, проверенная
    уже ПОСЛЕ объявления, продолжает пополнять общий зачёт (D-17), но не имеет права задним
    числом изменить то, что увидели амбассадоры в сообщении об итогах — живой пересчёт молча
    разошёлся бы с уже объявленными числами. Снимок хранит места ВСЕХ участников волны (призёры
    помечены `is_winner`), поэтому после объявления список той же длины, что и во время волны."""
    rows = conn.execute(
        "SELECT wr.user_id AS user_id, wr.points AS points, users.username AS username "
        "FROM wave_results wr JOIN users ON users.telegram_id = wr.user_id "
        "WHERE wr.wave_id = ? ORDER BY wr.place ASC",
        (wave["id"],),
    ).fetchall()
    return [
        {"telegram_id": row["user_id"], "username": row["username"], "points": row["points"]}
        for row in rows
    ]


def _ambassador_wave_rating(conn, scope: Scope, wave: "dict | None") -> list[dict]:
    """Рейтинг ТЕКУЩЕЙ волны: баллы = сумма `coins` по заданиям волны (привязка задания,
    не дата проверки, D-14а) + сумма `referral_credits` этой волны (D-14б). `[]`, если волны
    сейчас нет в скоупе.

    Фикс WR-14 (фаза 32): участвуют ТОЛЬКО те, кто проходит `wave_eligible` бота —
    `users.is_ambassador = 1` И (`ambassador_since` пусто ИЛИ не позже старта волны), иначе
    вышедший амбассадор или обычный делегат, сдавший задание волны с аудиторией «всем»,
    попадал на дашборд, которого нет в рейтинге бота. `c.source = 'task'` — та же граница, что
    у бота (`database.db.sum_task_coins_for_wave`), а не «любой положительный coins.delta»
    (ручная правка/штраф с отрицательным delta по тому же заданию раньше пропадали из суммы)."""
    if wave is None:
        return []
    if wave["state"] == "announced":
        return _ambassador_wave_results_snapshot(conn, wave)
    parts, params = _scope_sql(conn, scope)
    eligible = ["users.is_ambassador = 1", "(users.ambassador_since IS NULL OR users.ambassador_since <= ?)"]
    eligible_params = params + (wave["starts_at"],)
    source_is_task = "c.source = 'task'"

    task_sql = (
        "SELECT c.user_id AS user_id, SUM(c.delta) AS points FROM coins c "
        "JOIN users ON users.telegram_id = c.user_id "
        "JOIN game_tasks t ON t.id = c.task_id "
        f"{_where(_user_scoped_parts(parts) + eligible + ['t.wave_id = ?', source_is_task])} "
        "GROUP BY c.user_id"
    )
    points: dict[int, int] = {
        row["user_id"]: row["points"] or 0
        for row in conn.execute(task_sql, eligible_params + (wave["id"],)).fetchall()
    }

    rc_has_excluded = any(
        r["name"] == "excluded_at" for r in conn.execute("PRAGMA table_info(referral_credits)")
    )
    ref_where = ["rc.wave_id = ?"] + (["rc.excluded_at IS NULL"] if rc_has_excluded else [])
    ref_sql = (
        "SELECT rc.referrer_id AS user_id, SUM(rc.coins) AS points FROM referral_credits rc "
        "JOIN users ON users.telegram_id = rc.referrer_id "
        f"{_where(_user_scoped_parts(parts) + eligible + ref_where)} GROUP BY rc.referrer_id"
    )
    for row in conn.execute(ref_sql, eligible_params + (wave["id"],)).fetchall():
        points[row["user_id"]] = points.get(row["user_id"], 0) + (row["points"] or 0)

    if not points:
        return []
    placeholders = ", ".join("?" for _ in points)
    usernames = {
        row["telegram_id"]: row["username"]
        for row in conn.execute(
            f"SELECT telegram_id, username FROM users WHERE telegram_id IN ({placeholders})",
            tuple(points),
        ).fetchall()
    }
    rows = [
        {"telegram_id": uid, "username": usernames.get(uid), "points": pts}
        for uid, pts in points.items()
    ]
    rows.sort(key=lambda r: (-r["points"], r["telegram_id"]))
    return rows[:_AMBASSADOR_ROWS_LIMIT]


def _ambassador_lifetime_top(conn, scope: Scope) -> list[dict]:
    """Верхушка общего зачёта (D-15: весь `coins`, без фильтра по волне) среди амбассадоров
    скоупа страницы."""
    parts, params = _scope_sql(conn, scope)
    sql = (
        "SELECT c.user_id AS user_id, users.username AS username, SUM(c.delta) AS points "
        "FROM coins c JOIN users ON users.telegram_id = c.user_id "
        f"{_where(parts + ['users.is_ambassador = 1'])} "
        "GROUP BY c.user_id, users.username ORDER BY points DESC, c.user_id ASC LIMIT ?"
    )
    rows = conn.execute(sql, params + (_AMBASSADOR_ROWS_LIMIT,)).fetchall()
    return [
        {"telegram_id": row["user_id"], "username": row["username"], "points": row["points"] or 0}
        for row in rows
    ]


def _ambassador_past_winners(conn, scope: Scope) -> list[dict]:
    """Призёры прошлых волн из неизменяемого снимка `wave_results` (D-17), скоуп страницы
    квалифицирован к колонке-владельцу — `users.event_city`/`users.season` (победитель, не
    сама волна): волна и её призёры всегда одного города, поэтому это то же самое множество,
    но без второй ручной квалификации алиаса `w.`."""
    parts, params = _scope_sql(conn, scope)
    sql = (
        "SELECT w.number AS number, wr.place AS place, wr.points AS points, "
        "wr.user_id AS user_id, users.username AS username "
        "FROM wave_results wr "
        "JOIN ambassador_waves w ON w.id = wr.wave_id "
        "JOIN users ON users.telegram_id = wr.user_id"
        f"{_where(_user_scoped_parts(parts))} ORDER BY w.number DESC, wr.place ASC LIMIT ?"
    )
    rows = conn.execute(sql, params + (_AMBASSADOR_ROWS_LIMIT,)).fetchall()
    return [
        {
            "wave_number": row["number"], "place": row["place"], "points": row["points"],
            "telegram_id": row["user_id"], "username": row["username"],
        }
        for row in rows
    ]


def _ambassador_wave_tasks(conn, scope: Scope, wave: "dict | None") -> list[dict]:
    """По каждому заданию ТЕКУЩЕЙ волны: сдано всего / вовремя / с просрочкой. Задание с
    `deadline_at == _NO_DEADLINE_AT` (сентинел «без срока») — все его сдачи «вовремя» (план,
    формула D-33: «задание без срока попадает в вовремя, а не в просрочку»).

    IN-08 (32-REVIEW.md): отклонённая сдача (`status = 'rejected'`) — не сдача с точки зрения
    этой метрики (менеджер её отверг, задание фактически не выполнено) — раньше она всё равно
    попадала в «сдано» и, если пришла до дедлайна, в «вовремя», завышая оба числа."""
    if wave is None:
        return []
    parts, params = _scope_sql(conn, scope)
    not_rejected = "s.status != 'rejected'"
    sql = (
        "SELECT t.id AS id, t.title AS title, t.text AS text, t.deadline_at AS deadline_at, "
        "s.submitted_at AS submitted_at FROM game_submissions s "
        "JOIN users ON users.telegram_id = s.user_id "
        "JOIN game_tasks t ON t.id = s.task_id "
        f"{_where(_user_scoped_parts(parts) + ['t.wave_id = ?', not_rejected])}"
    )
    rows = conn.execute(sql, params + (wave["id"],)).fetchall()

    by_task: dict[int, dict] = {}
    for row in rows:
        entry = by_task.setdefault(row["id"], {
            "title": _task_title(row["title"], row["text"]),
            "submitted": 0, "on_time": 0, "late": 0,
        })
        entry["submitted"] += 1
        deadline = row["deadline_at"]
        if deadline == _NO_DEADLINE_AT or row["submitted_at"] <= deadline:
            entry["on_time"] += 1
        else:
            entry["late"] += 1

    result = []
    for entry in by_task.values():
        entry["on_time_share"] = (
            round(entry["on_time"] / entry["submitted"] * 100, 1) if entry["submitted"] else None
        )
        result.append(entry)
    result.sort(key=lambda r: r["submitted"], reverse=True)
    return result[:_AMBASSADOR_ROWS_LIMIT]


def _amb_team_stats(conn, parts: list[str], params: tuple, scope=None) -> "dict | None":
    """Команда амбассадоров по статусу (`users.ambassador_status`), только числа. `None` — модуль
    «Отбор амбассадоров» выключен или в базе ещё нет колонок статуса (старая схема).
    Один город в скоупе читает городской оверрайд тумблера и лимита мест."""
    try:
        from dashboard.amb_tiers_block import setting_for_city_scope

        cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        if not {"ambassador_status", "ambassador_slot_at"} <= cols:
            return None
        enabled = setting_for_city_scope(conn, "amb_team_selection_enabled", scope)
        if enabled != "on":
            return None

        def count(extra: str) -> int:
            return _scalar(conn, f"SELECT COUNT(*) FROM users{_where(parts + [extra])}", params) or 0

        try:
            raw_limit = setting_for_city_scope(conn, "amb_slots_limit", scope)
            limit = max(0, int(raw_limit)) if raw_limit is not None else 0
        except (TypeError, ValueError):
            limit = 0
        with_pack = count("ambassador_status = 'active' AND ambassador_slot_at IS NOT NULL")
        return {
            "team": count("ambassador_status = 'active'"),
            "candidates": count("ambassador_status = 'candidate'"),
            "declined": count("ambassador_status = 'declined'"),
            "with_pack": with_pack,
            "without_pack": count("ambassador_status = 'active' AND ambassador_slot_at IS NULL"),
            "slots_limit": limit or None,
            "slots_taken": with_pack if limit else None,
        }
    except Exception:
        return None


def ambassador_block(conn, scope: Scope) -> "dict | None":
    """`None`, если тумблер `dashboard_block_ambassadors` выключен ИЛИ в скоупе страницы нет
    ни одного амбассадора (та же семантика «тумблер + наличие данных», что у `game_block`/
    `referral_block`). Соединение только на чтение — ни одного INSERT/UPDATE (T-32-09-04)."""
    flags = dashboard_flags(conn)
    if not dashboard_block_on(
        conn, "dashboard_block_ambassadors", scope.city,
        flags.get("dashboard_block_ambassadors"),
    ):
        return None

    parts, params = _scope_sql(conn, scope)
    total = _scalar(
        conn, f"SELECT COUNT(*) FROM users{_where(parts + ['is_ambassador = 1'])}", params
    ) or 0
    team = _amb_team_stats(conn, parts, params, scope)
    if total == 0 and not (team and (team["candidates"] or team["team"])):
        return None

    wave = _ambassador_current_wave(conn, scope)
    active = 0
    activation_share = None
    if wave is not None:
        active_sql = (
            "SELECT COUNT(DISTINCT s.user_id) FROM game_submissions s "
            "JOIN users ON users.telegram_id = s.user_id "
            "JOIN game_tasks t ON t.id = s.task_id "
            f"{_where(_user_scoped_parts(parts) + ['users.is_ambassador = 1', 't.wave_id = ?', 's.submitted_at >= ?', 's.submitted_at <= ?'])}"
        )
        active = _scalar(
            conn, active_sql, params + (wave["id"], wave["starts_at"], wave["ends_at"])
        ) or 0
        eligible_sql = (
            f"SELECT COUNT(*) FROM users{_where(parts + ['is_ambassador = 1', '(ambassador_since IS NULL OR ambassador_since <= ?)'])}"
        )
        eligible = _scalar(conn, eligible_sql, params + (wave["starts_at"],)) or 0
        activation_share = round(active / eligible * 100, 1) if eligible else None

    wave_view = None
    if wave is not None:
        # IN-08 (32-REVIEW.md): в режиме «все города» (`scope.city is None`) номер волны сам
        # по себе неоднозначен — у каждого города своя нумерация («Волна 2» Москвы и «Волна 2»
        # Петербурга — разные волны). Город показываем ТОЛЬКО когда скоуп не сужен и у волны
        # вообще есть свой город (волна «все города» — `event_city` пуст — города не имеет).
        wave_city = None
        if scope.city is None and wave.get("event_city"):
            city_row = conn.execute(
                "SELECT label FROM cities WHERE code = ?", (wave["event_city"],)
            ).fetchone()
            wave_city = city_row["label"] if city_row is not None else wave["event_city"]
        wave_view = {
            "number": wave["number"], "starts_at": wave["starts_at"], "ends_at": wave["ends_at"],
            "state": wave["state"], "city": wave_city,
        }

    return {
        "total": total,
        "team": team,
        "wave": wave_view,
        "active": active,
        "activation_share": activation_share,
        "funnel": _ambassador_funnel(conn, scope),
        "wave_rating": _ambassador_wave_rating(conn, scope, wave),
        "lifetime": _ambassador_lifetime_top(conn, scope),
        "past_winners": _ambassador_past_winners(conn, scope),
        "tasks": _ambassador_wave_tasks(conn, scope, wave),
        # Ступени амбассадоров СкиллАп: четыре агрегата, None при выключенной программе.
        "tiers": _amb_tiers_block(conn, scope),
    }


# ── Страница «Форум» (25.09): сессии/оценки, SOS, доставка решений, опросы после форума.
# Приход/стойки уже посчитаны arrival_block/arrival_floor выше (общий с ботом shared/arrival_stats.py,
# не дублируем). Здесь — агрегаты, которых в shared/arrival_stats.py нет. SOS/доставка решений — ТОЛЬКО
# счётчики, без текстов/имён (D-17: дашборд без ПД).

def session_ratings(conn) -> dict[int, dict]:
    """`{session_id: {avg, count, comments}}` из `session_feedback` (⭐1–5 + комментарий, одна
    строка на делегата+сессию). У таблицы нет своего города/сезона — сессия сама несёт их через
    `program_sessions` (id уникален по всей базе), поэтому здесь читаются ВСЕ строки без
    городского фильтра — вызывающий (`main.build_forum_context`) берёт из результата только id
    сессий, уже суженных scope через `arrival_block`."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'session_feedback'"
    ).fetchone()
    if has_table is None:
        return {}
    rows = conn.execute(
        "SELECT session_id, AVG(rating), COUNT(rating), "
        "COUNT(CASE WHEN comment IS NOT NULL AND TRIM(comment) != '' THEN 1 END) "
        "FROM session_feedback GROUP BY session_id"
    ).fetchall()
    return {
        r[0]: {
            "avg": round(r[1], 1) if r[1] is not None else None,
            "count": r[2] or 0,
            "comments": r[3] or 0,
        }
        for r in rows
    }


def sos_block(conn, scope: Scope) -> dict | None:
    """Раздел «SOS»: всего / решено / среднее время до «Беру», по дням — ТОЛЬКО счётчики
    (D-17: без ПД, никаких текстов обращений/имён). `sos_reports.city` — снимок города на
    момент отправки (тот же приём, что `checkin_qr_sends.event_city`); сезона у таблицы нет —
    сужаем его через JOIN с `users` по автору обращения. `None`, пока обращений не было
    (гейт по данным, тот же приём, что `arrival_block`/`questions_block`)."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sos_reports'"
    ).fetchone()
    if has_table is None:
        return None
    season_frag, season_params = _season_sql(conn, scope.season)
    parts = [f"telegram_id IN (SELECT telegram_id FROM users WHERE {season_frag})"]
    params: list = list(season_params)
    if scope.city is not None:
        # `sos_reports.city` — своя колонка (не `users.event_city`): `_city_fragment` сравнивает
        # именно `event_city`, подменяем имя колонки, форма условия та же.
        city_frag, city_params = _city_fragment(conn, scope.city)
        parts.append(city_frag.replace("event_city", "city"))
        params.extend(city_params)
    total = _scalar(conn, f"SELECT COUNT(*) FROM sos_reports{_where(parts)}", params) or 0
    if not total:
        return None
    resolved = _scalar(
        conn, f"SELECT COUNT(*) FROM sos_reports{_where(parts + ['resolved_at IS NOT NULL'])}", params,
    ) or 0
    avg_claim_min = _scalar(
        conn,
        "SELECT AVG((julianday(claimed_at) - julianday(created_at)) * 1440.0) FROM sos_reports"
        f"{_where(parts + ['claimed_at IS NOT NULL'])}",
        params,
    )
    by_day_rows = conn.execute(
        f"SELECT substr(created_at, 1, 10), COUNT(*) FROM sos_reports{_where(parts)} "
        "GROUP BY 1 ORDER BY 1",
        params,
    ).fetchall()
    return {
        "total": total,
        "resolved": resolved,
        "unresolved": total - resolved,
        "avg_claim_minutes": round(avg_claim_min, 1) if avg_claim_min is not None else None,
        "avg_claim_label": format_processing_time(avg_claim_min),
        "by_day": [
            {"day": arrival_stats.day_short(r[0]), "count": r[1]} for r in by_day_rows if r[0]
        ],
    }


# Строка причины сбоя должна совпадать с `services.applications.decision_delivery.ERROR_BLOCKED` — дашборд
# НЕ импортирует `services/*` (не тянуть транзитивно aiogram/aiosqlite в slim-образ, см.
# докстринг модуля), поэтому строка продублирована здесь; дрейф ловит
# `tests/test_dashboard_forum_stats_260926.py`.
_DECISION_ERROR_BLOCKED = "бот заблокирован делегатом"


def decision_delivery_block(conn, scope: Scope) -> dict | None:
    """Раздел «Решения по заявкам»: доставлено / не доставлено (в т.ч. заблокировали бота) /
    в очереди / неизвестно — та же раскладка, что `services.applications.decision_delivery.
    summarize_deliveries` (бот), но одним SQL-агрегатом по `users.decision_delivery_status` —
    без обхода списка людей в Python и без ПД (D-17: только счётчики, ни одного имени)."""
    has_column = any(
        row["name"] == "decision_delivery_status" for row in conn.execute("PRAGMA table_info(users)")
    )
    if not has_column:
        return None
    parts, params = _scope_sql(conn, scope)
    decided_parts = list(parts) + ["status IN ('approved', 'rejected')"]
    total = _scalar(conn, f"SELECT COUNT(*) FROM users{_where(decided_parts)}", params) or 0
    if not total:
        return None

    def _count(extra_parts: list[str], extra_params: list | None = None) -> int:
        return _scalar(
            conn,
            f"SELECT COUNT(*) FROM users{_where(decided_parts + extra_parts)}",
            tuple(params) + tuple(extra_params or ()),
        ) or 0

    delivered = _count(["decision_delivery_status = 'delivered'"])
    failed = _count(["decision_delivery_status = 'failed'"])
    blocked = _count(
        ["decision_delivery_status = 'failed'", "decision_delivery_error = ?"], [_DECISION_ERROR_BLOCKED],
    )
    queued = _count(["decision_delivery_status = 'queued'"])
    unknown = _count(["(decision_delivery_status IS NULL OR decision_delivery_status = '')"])
    uncertain = _count(["decision_delivery_status = 'uncertain'"])
    return {
        "total": total,
        "delivered": delivered,
        "failed": failed,
        "blocked": blocked,
        "resendable": failed - blocked,
        "queued": queued,
        "unknown": unknown,
        "uncertain": uncertain,
    }


# Подписи причин — те же коды `FORUM_NOSHOW_REASON_*` из `database/db.py` (единая точка правды
# кодов, подписи здесь — дефолтный русский текст соседних редактируемых кнопок опроса).
_NOSHOW_REASON_ORDER = ("changed_mind", "study_work", "far", "forgot", "other")
_NOSHOW_REASON_LABELS = {
    "changed_mind": "Передумал(а)",
    "study_work": "Учёба/работа",
    "far": "Далеко/дорого",
    "forgot": "Забыл(а)",
    "other": "Другое",
}


def noshow_poll_block(conn, scope: Scope) -> dict | None:
    """«Ответили N из M»: те же запросы, что `database.db.forum_noshow_poll_summary` (бот,
    экран менеджера «🎪 Форум: функции»), здесь — read-only sqlite3. `None`, пока опрос никому
    не уходил."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'forum_noshow_poll'"
    ).fetchone()
    if has_table is None:
        return None
    season = scope.season or _current_event_season(conn)
    if not season:
        return None
    parts = ["season = ?"]
    params: list = [season]
    if scope.city is not None:
        # `forum_noshow_poll.city` — своя колонка (не `users.event_city`), тот же приём, что
        # у `sos_block`.
        city_frag, city_params = _city_fragment(conn, scope.city)
        parts.append(city_frag.replace("event_city", "city"))
        params.extend(city_params)
    where = _where(parts)
    sent = _scalar(conn, f"SELECT COUNT(*) FROM forum_noshow_poll{where}", params) or 0
    if not sent:
        return None
    reason_rows = conn.execute(
        f"SELECT reason, COUNT(*) FROM forum_noshow_poll{where} AND reason IS NOT NULL GROUP BY reason",
        params,
    ).fetchall()
    counts = {r[0]: r[1] for r in reason_rows}
    answered = sum(counts.values())
    return {
        "sent": sent,
        "answered": answered,
        "by_reason": [
            {"label": _NOSHOW_REASON_LABELS.get(code, code), "count": counts.get(code, 0)}
            for code in _NOSHOW_REASON_ORDER
        ],
    }


def regional_move_block(conn, scope: Scope) -> dict | None:
    """«Предложено N, перенеслись M, отказались K» — те же запросы, что
    `database.db.regional_noshow_move_summary` (бот). `source_city` — снимок города-источника
    на момент отправки; фрагмент городского сравнения переиспользует `_city_fragment`
    (сравнивает `event_city` — подменяем имя колонки, сама форма условия та же)."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'regional_noshow_move'"
    ).fetchone()
    if has_table is None:
        return None
    season = scope.season or _current_event_season(conn)
    if not season:
        return None
    parts = ["season = ?"]
    params: list = [season]
    if scope.city is not None:
        city_frag, city_params = _city_fragment(conn, scope.city)
        parts.append(city_frag.replace("event_city", "source_city"))
        params.extend(city_params)
    where = _where(parts)
    offered = _scalar(conn, f"SELECT COUNT(*) FROM regional_noshow_move{where}", params) or 0
    if not offered:
        return None
    resp_rows = conn.execute(
        f"SELECT response, COUNT(*) FROM regional_noshow_move{where} AND response IS NOT NULL GROUP BY response",
        params,
    ).fetchall()
    counts = {r[0]: r[1] for r in resp_rows}
    return {"offered": offered, "moved": counts.get("moved", 0), "declined": counts.get("declined", 0)}


def stats_card_block(conn, scope: Scope) -> dict | None:
    """«Юлид в цифрах»: сколько карточек-итогов отправлено — тот же запрос, что
    `database.db.forum_stats_card_summary` (бот сам не считает знаменатель M кандидатов для
    этой рассылки — не выдумываем его и здесь, честное «отправлено N»)."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'forum_stats_card_sends'"
    ).fetchone()
    if has_table is None:
        return None
    season = scope.season or _current_event_season(conn)
    if not season:
        return None
    parts = ["season = ?"]
    params: list = [season]
    if scope.city is not None:
        # `forum_stats_card_sends.city` — своя колонка (не `users.event_city`), тот же приём,
        # что у `sos_block`.
        city_frag, city_params = _city_fragment(conn, scope.city)
        parts.append(city_frag.replace("event_city", "city"))
        params.extend(city_params)
    sent = _scalar(conn, f"SELECT COUNT(*) FROM forum_stats_card_sends{_where(parts)}", params) or 0
    if not sent:
        return None
    return {"sent": sent}


# ── Опросы и фидбек за день форума ──────────────────────────────────────────────────────

_CHECKIN_ENTRY_POINT = "entry"
_CHECKIN_YES = "yes"
_CHECKIN_DAY_TODAY = "today"
_FORM_TYPE_SURVEY = "опрос бота"
_FORM_TYPE_POLL = "голосование"
_FORM_TYPE_SESSION = "фидбек сессии"
_FORM_TYPE_EXTERNAL = "внешняя форма"
_REG_FORM_HINTS = ("фио", "университет", "вуз", "персональных данных", "согласие")
_QTYPE_LABELS = {
    "single": "Один вариант",
    "multi": "Несколько вариантов",
    "scale": "Шкала 1–5",
    "text": "Свободный ответ",
    "table": "Таблица",
}


def _table_exists(conn, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _pct(done: int, should: int) -> float | None:
    """Доля заполнения. Ноль ожидаемых при уже сданных ответах — не 0.0%."""
    if should <= 0:
        return None if done > 0 else 0.0
    return round(100.0 * done / should, 1)


def _csv_pct(value) -> str:
    if value is None:
        return "—"
    return str(value).replace(".", ",")


def _audience_count(conn, spec) -> int | None:
    """Число людей по audience_json опроса — те же поля, что `count_and_list_filtered`
    для checkin_entry/event_city/status. None = спека пустая или неразобранная."""
    if not spec:
        return None
    clauses: list[str] = []
    params: list = []
    today = msk_now().strftime("%Y-%m-%d")
    for item in spec:
        if not isinstance(item, dict):
            continue
        field, value = item.get("field"), item.get("value")
        if field == "checkin_entry":
            if value != _CHECKIN_YES:
                clauses.append("0")
                continue
            day = item.get("day")
            if day == _CHECKIN_DAY_TODAY:
                day = today
            exists = (
                "EXISTS (SELECT 1 FROM checkins c WHERE c.telegram_id = users.telegram_id "
                "AND c.point = ?" + (" AND c.day = ?)" if day else ")")
            )
            clauses.append(exists)
            params.append(_CHECKIN_ENTRY_POINT)
            if day:
                params.append(day)
        elif field == "event_city":
            exclude = item.get("exclude") or []
            if exclude:
                placeholders = ", ".join("?" for _ in exclude)
                clauses.append(f"(event_city IS NULL OR event_city NOT IN ({placeholders}))")
                params.extend(exclude)
            elif value:
                clauses.append("event_city = ?")
                params.append(value)
            else:
                clauses.append("0")
        elif field == "status" and value:
            clauses.append("status = ?")
            params.append(value)
        elif field == "season" and value:
            clauses.append("season = ?")
            params.append(value)
    if not clauses:
        return None
    sql = "SELECT COUNT(*) FROM users WHERE " + " AND ".join(clauses)
    return int(_scalar(conn, sql, params) or 0)


def _arrived_on_day(conn, scope: Scope, day: str) -> int:
    parts = ["c.point = ?", "c.day = ?"]
    params: list = [_CHECKIN_ENTRY_POINT, day]
    city_frag, city_params = _city_sql(conn, scope.city)
    season_frag, season_params = _season_sql(conn, scope.season)
    if city_frag:
        parts.append(city_frag)
        params.extend(city_params)
    if season_frag:
        parts.append(season_frag)
        params.extend(season_params)
    sql = (
        "SELECT COUNT(DISTINCT c.telegram_id) FROM checkins c "
        "JOIN users ON users.telegram_id = c.telegram_id"
        f"{_where(parts)}"
    )
    return int(_scalar(conn, sql, params) or 0)


def _looks_like_registration_form(conn, form_id: int) -> bool:
    rows = conn.execute(
        "SELECT label FROM external_form_columns WHERE form_id = ?", (form_id,)
    ).fetchall()
    if not rows:
        return False
    labels = " ".join((row["label"] or "").lower() for row in rows)
    return sum(1 for hint in _REG_FORM_HINTS if hint in labels) >= 2


def _session_feedback_on(conn, city: str | None) -> bool:
    """Явный ключ в bot_settings. Нет ключа → выключено, как дефолт схемы (`off`)."""
    keys = []
    if city:
        keys.append(f"session_feedback_enabled__city__{city}")
    keys.append("session_feedback_enabled")
    for key in keys:
        row = conn.execute("SELECT value FROM bot_settings WHERE key = ?", (key,)).fetchone()
        if row is not None and row["value"] is not None:
            return row["value"] == "on"
    return False


def _json_val(raw, default=None):
    if raw is None or raw == "":
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _opt_label(opt) -> str:
    if isinstance(opt, dict):
        return str(opt.get("t") or "")
    return str(opt or "")


def _choice_options(counts: list[int], options: list) -> list[dict]:
    total = sum(counts)
    out = []
    for i, n in enumerate(counts):
        label = _opt_label(options[i]) if i < len(options) else f"Вариант {i + 1}"
        out.append({"label": label, "count": int(n), "pct": _pct(n, total)})
    return out


def _scale_options(dist: list[int]) -> list[dict]:
    total = sum(dist)
    return [
        {"label": str(i), "count": dist[i - 1], "pct": _pct(dist[i - 1], total)}
        for i in range(1, 6)
    ]


def _fill_fields(should, done, started) -> dict:
    should_n = int(should or 0)
    done_n = int(done or 0)
    not_started = None
    abandoned = None
    if started is not None:
        started_n = int(started)
        not_started = max(should_n - started_n, 0)
        abandoned = max(started_n - done_n, 0)
    return {
        "should": should_n,
        "done": done_n,
        "started": started,
        "not_started": not_started,
        "abandoned": abandoned,
        "pct": _pct(done_n, should_n),
    }


def _survey_question_stats(conn, poll_id: int) -> tuple[list[dict], list[dict]]:
    """Итоги анкеты как в админке опросов: счётчики вариантов, без сырого текста ответов."""
    if not _table_exists(conn, "survey_questions"):
        return [], []
    questions = conn.execute(
        "SELECT id, position, qtype, text, options_json, rows_json "
        "FROM survey_questions WHERE poll_id = ? ORDER BY position, id",
        (poll_id,),
    ).fetchall()
    grouped: dict[int, list] = {}
    if _table_exists(conn, "survey_answers"):
        for a in conn.execute(
            "SELECT question_id, user_id, sub, value_json FROM survey_answers WHERE poll_id = ?",
            (poll_id,),
        ):
            grouped.setdefault(int(a["question_id"]), []).append(a)
    stuck: dict[int, int] = {}
    if _table_exists(conn, "survey_progress"):
        for row in conn.execute(
            "SELECT current_qid, COUNT(*) AS n FROM survey_progress "
            "WHERE poll_id = ? AND state != 'done' AND current_qid IS NOT NULL "
            "GROUP BY current_qid",
            (poll_id,),
        ):
            stuck[int(row["current_qid"])] = int(row["n"])
    q_out: list[dict] = []
    funnel: list[dict] = []
    for q in questions:
        qid = int(q["id"])
        qt = q["qtype"] or "text"
        opts = _json_val(q["options_json"], []) or []
        rows_def = _json_val(q["rows_json"], []) or []
        rows_a = grouped.get(qid, [])
        item: dict = {
            "id": qid,
            "n": int(q["position"] or 0),
            "text": q["text"] or "",
            "type": qt,
            "type_label": _QTYPE_LABELS.get(qt, qt),
            "respondents": 0,
            "options": [],
            "rows": [],
            "avg": None,
            "texts": 0,
        }
        if qt in ("single", "multi"):
            counts = [0] * len(opts)
            people: set[int] = set()
            for a in rows_a:
                if a["sub"] != "":
                    continue
                v = _json_val(a["value_json"], None)
                for i in (v if isinstance(v, list) else [v]):
                    if isinstance(i, int) and 0 <= i < len(counts):
                        counts[i] += 1
                        people.add(int(a["user_id"]))
            item["respondents"] = len(people)
            item["options"] = _choice_options(counts, opts)
        elif qt == "scale":
            dist = [0] * 5
            for a in rows_a:
                if a["sub"] != "":
                    continue
                v = _json_val(a["value_json"], None)
                if isinstance(v, int) and 1 <= v <= 5:
                    dist[v - 1] += 1
            n = sum(dist)
            item["respondents"] = n
            item["avg"] = round(sum((i + 1) * c for i, c in enumerate(dist)) / n, 1) if n else None
            item["options"] = _scale_options(dist)
        elif qt == "table":
            people = set()
            per_row = []
            for k, name in enumerate(rows_def):
                dist = [0] * 5
                vals: list[int] = []
                na = 0
                for a in rows_a:
                    if a["sub"] != f"r{k}":
                        continue
                    people.add(int(a["user_id"]))
                    v = _json_val(a["value_json"], None)
                    if isinstance(v, int) and 1 <= v <= 5:
                        dist[v - 1] += 1
                        vals.append(v)
                    elif v == 0:
                        na += 1
                n = len(vals)
                per_row.append({
                    "name": str(name),
                    "n": n,
                    "na": na,
                    "avg": round(sum(vals) / n, 1) if n else None,
                    "options": _scale_options(dist),
                })
            item["respondents"] = len(people)
            item["rows"] = per_row
        else:
            people = {int(a["user_id"]) for a in rows_a if a["sub"] == ""}
            item["respondents"] = len(people)
            item["texts"] = len(people)
        q_out.append(item)
        funnel.append({
            "id": qid,
            "n": item["n"],
            "text": item["text"],
            "answered": item["respondents"],
            "stuck": stuck.get(qid, 0),
        })
    return q_out, funnel


def _poll_question_stats(conn, poll_id: int, question: str, options_json) -> list[dict]:
    options = _json_val(options_json, []) or []
    if not isinstance(options, list):
        options = []
    counts = [0] * len(options)
    respondents = 0
    if _table_exists(conn, "poll_answers"):
        for a in conn.execute(
            "SELECT option_ids_json FROM poll_answers WHERE poll_id = ?", (poll_id,)
        ):
            ids = _json_val(a["option_ids_json"], []) or []
            if not isinstance(ids, list):
                continue
            respondents += 1
            for i in ids:
                if isinstance(i, int) and 0 <= i < len(counts):
                    counts[i] += 1
    return [{
        "id": poll_id,
        "n": 1,
        "text": question or "",
        "type": "single",
        "type_label": "Голосование",
        "respondents": respondents,
        "options": _choice_options(counts, options),
        "rows": [],
        "avg": None,
        "texts": 0,
    }]


def _session_rating_question(dist: list[int], avg, comments: int) -> list[dict]:
    n = sum(dist)
    return [
        {
            "id": 0,
            "n": 1,
            "text": "Оценка сессии",
            "type": "scale",
            "type_label": "Шкала 1–5",
            "respondents": n,
            "options": _scale_options(dist),
            "rows": [],
            "avg": avg,
            "texts": 0,
        },
        {
            "id": 1,
            "n": 2,
            "text": "Комментарий",
            "type": "text",
            "type_label": "Свободный ответ",
            "respondents": comments,
            "options": [],
            "rows": [],
            "avg": None,
            "texts": comments,
        },
    ]


def _empty_form_extras() -> dict:
    return {
        "hall": "",
        "avg": None,
        "comments": 0,
        "prompted": 0,
        "questions": [],
        "funnel": [],
    }


def _session_forms_for_day(conn, scope: Scope, day: str, notes: list[str], hourly_by_key: dict):
    """Сессии дня — всегда, даже если тумблер выключен и оценок 0: факт заполнения, не настройка."""
    if not _table_exists(conn, "program_sessions"):
        return []
    has_fb = _table_exists(conn, "session_feedback")
    has_halls = _table_exists(conn, "program_halls")
    has_checkins = _table_exists(conn, "checkins")
    hall_join = "LEFT JOIN program_halls h ON h.id = s.hall_id" if has_halls else ""
    hall_col = "h.name AS hall" if has_halls else "NULL AS hall"
    marked_sql = (
        "(SELECT COUNT(*) FROM checkins c WHERE c.point = 'session:' || s.id)"
        if has_checkins else "0"
    )
    sql = (
        f"SELECT s.id, s.title, s.city, s.start_time, s.end_time, {hall_col}, "
        f"{marked_sql} AS marked FROM program_sessions s {hall_join} WHERE s.day = ?"
    )
    params: list = [day]
    if scope.city is not None:
        sql += " AND s.city = ?"
        params.append(scope.city)
    sql += " ORDER BY s.start_time, s.id"
    session_rows = conn.execute(sql, params).fetchall()
    enabled = _session_feedback_on(conn, scope.city)
    stats: dict[int, dict] = {}
    hours_by_sid: dict[int, dict[str, int]] = {}
    if has_fb and session_rows:
        ids = [int(s["id"]) for s in session_rows]
        placeholders = ",".join("?" for _ in ids)
        for row in conn.execute(
            "SELECT session_id, "
            "COUNT(*) AS prompted, "
            "COUNT(rating) AS rated, "
            "AVG(rating) AS avg_rating, "
            "SUM(CASE WHEN comment IS NOT NULL AND TRIM(comment) != '' THEN 1 ELSE 0 END) AS comments "
            f"FROM session_feedback WHERE session_id IN ({placeholders}) GROUP BY session_id",
            ids,
        ):
            stats[int(row["session_id"])] = {
                "prompted": int(row["prompted"] or 0),
                "rated": int(row["rated"] or 0),
                "avg": round(row["avg_rating"], 1) if row["avg_rating"] is not None else None,
                "comments": int(row["comments"] or 0),
                "dist": [0, 0, 0, 0, 0],
            }
        for row in conn.execute(
            "SELECT session_id, rating, COUNT(*) AS n FROM session_feedback "
            f"WHERE session_id IN ({placeholders}) AND rating BETWEEN 1 AND 5 "
            "GROUP BY session_id, rating",
            ids,
        ):
            bucket = stats.setdefault(int(row["session_id"]), {
                "prompted": 0, "rated": 0, "avg": None, "comments": 0, "dist": [0, 0, 0, 0, 0],
            })
            rating = int(row["rating"])
            bucket["dist"][rating - 1] = int(row["n"])
        for hr in conn.execute(
            "SELECT session_id, substr(rated_at, 12, 2) AS hour, COUNT(*) AS n "
            f"FROM session_feedback WHERE session_id IN ({placeholders}) "
            "AND rating IS NOT NULL AND rated_at LIKE ? GROUP BY session_id, hour",
            [*ids, f"{day}%"],
        ):
            if hr["hour"]:
                hours_by_sid.setdefault(int(hr["session_id"]), {})[hr["hour"]] = int(hr["n"])
    forms = []
    prompted_total = 0
    rated_total = 0
    comments_total = 0
    rating_sum = 0.0
    rating_n = 0
    for s in session_rows:
        sid = int(s["id"])
        st = stats.get(sid, {
            "prompted": 0, "rated": 0, "avg": None, "comments": 0, "dist": [0, 0, 0, 0, 0],
        })
        prompted = int(st["prompted"])
        rated = int(st["rated"])
        comments = int(st["comments"])
        prompted_total += prompted
        rated_total += rated
        comments_total += comments
        if st["avg"] is not None and rated:
            rating_sum += st["avg"] * rated
            rating_n += rated
        should = int(s["marked"] or 0)
        fill = _fill_fields(should, rated, prompted)
        key = f"session-{sid}"
        forms.append({
            "key": key,
            "id": sid,
            "name": s["title"] or f"Сессия {sid}",
            "type": _FORM_TYPE_SESSION,
            "kind": "session",
            **fill,
            "city": s["city"] or "",
            "ref": f"session:{sid}",
            "hall": (s["hall"] or "") if "hall" in s.keys() else "",
            "avg": st["avg"],
            "comments": comments,
            "prompted": prompted,
            "start": s["start_time"] or "",
            "end": s["end_time"] or "",
            "questions": _session_rating_question(st["dist"], st["avg"], comments),
            "funnel": [],
        })
        hourly_by_key[key] = hours_by_sid.get(sid, {})
    avg_all = round(rating_sum / rating_n, 1) if rating_n else None
    if not enabled:
        notes.append(
            f"Фидбек сессий: тумблер выключен, приглашений {prompted_total}, "
            f"оценок {rated_total} — бот форму оценки после сессии не слал."
        )
    elif prompted_total == 0:
        notes.append(
            f"Фидбек сессий: тумблер включён, но приглашений сегодня 0, оценок {rated_total}."
        )
    return forms, {
        "sessions": len(forms),
        "marked": sum(f["should"] for f in forms),
        "prompted": prompted_total,
        "rated": rated_total,
        "comments": comments_total,
        "avg": avg_all,
        "enabled": enabled,
    }


_FEEDBACK_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def feedback_program_days(conn, scope: Scope) -> list[dict]:
    """Дни программы: у выбранного города или у всех, если город на странице не выбран.
    Подпись кнопки — день и месяц, не код даты."""
    if not _table_exists(conn, "program_sessions"):
        return []
    if scope.city is not None:
        rows = conn.execute(
            "SELECT DISTINCT day FROM program_sessions "
            "WHERE city = ? AND day IS NOT NULL ORDER BY day",
            (scope.city,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT DISTINCT day FROM program_sessions "
            "WHERE day IS NOT NULL ORDER BY day"
        ).fetchall()
    days: list[dict] = []
    for row in rows:
        raw = str(row["day"] or "")
        if not _FEEDBACK_DAY_RE.match(raw):
            continue
        days.append({
            "day": raw,
            "label": datetime.strptime(raw, "%Y-%m-%d").strftime("%d.%m"),
        })
    return days


def resolve_feedback_day(raw: str | None, days: list[dict], today: str) -> str:
    """День экрана. Кривой адрес и дата вне программы не принимаются.
    Без выбора: сегодня, если оно в программе, иначе последний прошедший день,
    иначе первый день программы. Без программы остаётся сегодня, как раньше."""
    known = [d["day"] for d in days]
    if raw and _FEEDBACK_DAY_RE.match(raw) and (not known or raw in known):
        return raw
    if today in known:
        return today
    past = [d for d in known if d <= today]
    if past:
        return past[-1]
    if known:
        return known[0]
    return today


def feedback_day(conn, scope: Scope, *, day: str | None = None) -> dict:
    """Опросы бота, голосования дня, фидбек сессий и внешние формы за `day` (МСК).
    Без ПД на странице: счётчики, распределение закрытых вопросов, не сырой текст.
    Сессии дня показываются всегда — даже если тумблер выключен: факт строк, не настройка."""
    day = day or msk_now().strftime("%Y-%m-%d")
    now = msk_now()
    try:
        day_label = datetime.strptime(day, "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        day_label = day
    when = "сегодня" if day == now.strftime("%Y-%m-%d") else day_label
    notes: list[str] = []
    forms: list[dict] = []
    hourly_by_key: dict[str, dict[str, int]] = {}

    if _table_exists(conn, "polls"):
        has_kind = any(r["name"] == "kind" for r in conn.execute("PRAGMA table_info(polls)"))
        kind_sql = "COALESCE(kind, 'poll')" if has_kind else "'poll'"
        city_sql = "1=1"
        city_params: list = []
        if scope.city is not None:
            city_sql = "(city IS NULL OR city = ?)"
            city_params.append(scope.city)
        rows = conn.execute(
            f"SELECT id, question, city, audience_json, status, scheduled_at, sending_since, "
            f"options_json, {kind_sql} AS kind FROM polls "
            f"WHERE status IN ('sending', 'open') AND {city_sql} ORDER BY id",
            city_params,
        ).fetchall()
        has_progress = _table_exists(conn, "survey_progress")
        has_answers = _table_exists(conn, "poll_answers")
        has_messages = _table_exists(conn, "poll_messages")
        for row in rows:
            kind = row["kind"] or "poll"
            sent_at = row["sending_since"] or row["scheduled_at"] or ""
            sent_today = str(sent_at).startswith(day)
            if kind == "survey":
                form_type = _FORM_TYPE_SURVEY
            elif kind == "poll":
                if not sent_today:
                    continue
                form_type = _FORM_TYPE_POLL
            else:
                continue
            spec = []
            raw = row["audience_json"]
            if raw:
                loaded = _json_val(raw, [])
                if isinstance(loaded, list):
                    spec = loaded
            should = _audience_count(conn, spec)
            delivered = 0
            if has_messages:
                delivered = int(_scalar(
                    conn,
                    "SELECT COUNT(*) FROM poll_messages WHERE poll_id = ? AND status = 'ok'",
                    (row["id"],),
                ) or 0)
            if should is None:
                should = delivered
            started = None
            done = 0
            hours: dict[str, int] = {}
            questions: list[dict] = []
            funnel: list[dict] = []
            if kind == "survey" and has_progress:
                started = int(_scalar(
                    conn,
                    "SELECT COUNT(*) FROM survey_progress WHERE poll_id = ?",
                    (row["id"],),
                ) or 0)
                done = int(_scalar(
                    conn,
                    "SELECT COUNT(*) FROM survey_progress WHERE poll_id = ? AND state = 'done'",
                    (row["id"],),
                ) or 0)
                for hr in conn.execute(
                    "SELECT substr(finished_at, 12, 2) AS hour, COUNT(*) AS n "
                    "FROM survey_progress WHERE poll_id = ? AND state = 'done' "
                    "AND finished_at LIKE ? GROUP BY hour",
                    (row["id"], f"{day}%"),
                ):
                    if hr["hour"]:
                        hours[hr["hour"]] = int(hr["n"])
                questions, funnel = _survey_question_stats(conn, row["id"])
            elif kind == "poll" and has_answers:
                done = int(_scalar(
                    conn,
                    "SELECT COUNT(*) FROM poll_answers WHERE poll_id = ?",
                    (row["id"],),
                ) or 0)
                for hr in conn.execute(
                    "SELECT substr(answered_at, 12, 2) AS hour, COUNT(*) AS n "
                    "FROM poll_answers WHERE poll_id = ? AND answered_at LIKE ? "
                    "GROUP BY hour",
                    (row["id"], f"{day}%"),
                ):
                    if hr["hour"]:
                        hours[hr["hour"]] = int(hr["n"])
                questions = _poll_question_stats(
                    conn, row["id"], row["question"] or "", row["options_json"],
                )
            key = f"{kind}-{row['id']}"
            fill = _fill_fields(should, done, started)
            forms.append({
                "key": key,
                "id": row["id"],
                "name": row["question"] or f"Опрос {row['id']}",
                "type": form_type,
                "kind": kind,
                **fill,
                "city": row["city"] or "",
                "ref": f"{kind}:{row['id']}",
                **_empty_form_extras(),
                "questions": questions,
                "funnel": funnel,
            })
            hourly_by_key[key] = hours

    session_forms, sessions_totals = [], {
        "sessions": 0, "marked": 0, "prompted": 0, "rated": 0,
        "comments": 0, "avg": None, "enabled": False,
    }
    if _table_exists(conn, "program_sessions"):
        session_forms, sessions_totals = _session_forms_for_day(
            conn, scope, day, notes, hourly_by_key,
        )

    if _table_exists(conn, "external_forms") and _table_exists(conn, "external_form_answers"):
        ext_rows = conn.execute(
            "SELECT id, title, platform FROM external_forms ORDER BY id"
        ).fetchall()
        ext_today = 0
        for form in ext_rows:
            n_today = int(_scalar(
                conn,
                "SELECT COUNT(*) FROM external_form_answers "
                "WHERE form_id = ? AND COALESCE(answered_at, received_at) LIKE ?",
                (form["id"], f"{day}%"),
            ) or 0)
            ext_today += n_today
            if n_today == 0:
                continue
            if _looks_like_registration_form(conn, form["id"]):
                notes.append(
                    f"Внешняя форма «{form['title']}» за {when} есть ответы, "
                    "но это анкета регистрации — в таблицу не входит."
                )
                continue
            should = _arrived_on_day(conn, scope, day)
            key = f"ext-{form['id']}"
            hours: dict[str, int] = {}
            for hr in conn.execute(
                "SELECT substr(COALESCE(answered_at, received_at), 12, 2) AS hour, COUNT(*) AS n "
                "FROM external_form_answers WHERE form_id = ? "
                "AND COALESCE(answered_at, received_at) LIKE ? GROUP BY hour",
                (form["id"], f"{day}%"),
            ):
                if hr["hour"]:
                    hours[hr["hour"]] = int(hr["n"])
            fill = _fill_fields(should, n_today, None)
            forms.append({
                "key": key,
                "id": form["id"],
                "name": form["title"] or f"Форма {form['id']}",
                "type": _FORM_TYPE_EXTERNAL,
                "kind": "external",
                **fill,
                "city": scope.city or "",
                "ref": f"ext:{form['id']}:{form['platform']}",
                **_empty_form_extras(),
            })
            hourly_by_key[key] = hours
        if ext_today == 0 and ext_rows:
            notes.append(f"Внешних форм с ответами за {when} нет.")

    hour_set: set[str] = set()
    for hours in hourly_by_key.values():
        hour_set.update(hours)
    if hour_set:
        lo = min(int(h) for h in hour_set)
        hi = max(int(now.strftime("%H")), max(int(h) for h in hour_set))
        hour_labels = [f"{h:02d}" for h in range(lo, hi + 1)]
    else:
        hour_labels = []
    hourly_series = []
    totals_by_hour = [0] * len(hour_labels)
    visible_forms = forms + session_forms
    for form in visible_forms:
        hours = hourly_by_key.get(form["key"], {})
        data = [hours.get(h, 0) for h in hour_labels]
        if any(data):
            hourly_series.append({"key": form["key"], "name": form["name"], "data": data})
            for i, n in enumerate(data):
                totals_by_hour[i] += n
    if hourly_series:
        hourly_series.insert(0, {"key": "total", "name": "Все формы", "data": totals_by_hour})

    should_sum = sum(f["should"] for f in forms)
    done_sum = sum(f["done"] for f in forms)
    started_sum = sum(f["started"] or 0 for f in forms)
    not_started_sum = sum(f["not_started"] or 0 for f in forms)
    abandoned_sum = sum(f["abandoned"] or 0 for f in forms)
    arrived = _arrived_on_day(conn, scope, day)
    return {
        "day": day,
        "day_label": day_label,
        "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "arrived": arrived,
        "forms": forms,
        "sessions": session_forms,
        "totals": {
            "forms": len(forms),
            "should": should_sum,
            "done": done_sum,
            "started": started_sum,
            "not_started": not_started_sum,
            "abandoned": abandoned_sum,
            "pct": _pct(done_sum, should_sum),
        },
        "sessions_totals": sessions_totals,
        "hourly": {
            "hours": [f"{h}:00" for h in hour_labels],
            "series": hourly_series,
        },
        "notes": notes,
    }


def _csv_write(rows: list[list]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", quotechar='"', quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    for row in rows:
        writer.writerow([
            arrival_stats._sheet_safe(v) if isinstance(v, str) else v for v in row
        ])
    return b"\xef\xbb\xbf" + out.getvalue().encode("utf-8")


def _csv_summary_rows(block: dict) -> list[list]:
    rows = [
        ["Сводка форм", block.get("day_label") or block.get("day") or ""],
        [],
        ["Форма", "Тип", "Город", "Зал", "Должны", "Начали", "Завершили",
         "Не начинали", "Бросили", "Процент", "Средняя оценка", "Комментариев"],
    ]
    for f in list(block.get("forms") or []) + list(block.get("sessions") or []):
        avg = f.get("avg")
        rows.append([
            f.get("name") or "",
            f.get("type") or "",
            f.get("city") or "",
            f.get("hall") or "",
            f.get("should") or 0,
            "" if f.get("started") is None else f.get("started"),
            f.get("done") or 0,
            "" if f.get("not_started") is None else f.get("not_started"),
            "" if f.get("abandoned") is None else f.get("abandoned"),
            _csv_pct(f.get("pct")),
            "" if avg is None else str(avg).replace(".", ","),
            f.get("comments") or 0,
        ])
    totals = block.get("totals") or {}
    rows.append([
        "Итого опросы", f"{totals.get('forms') or 0} форм", "", "",
        totals.get("should") or 0, totals.get("started") or 0, totals.get("done") or 0,
        totals.get("not_started") or 0, totals.get("abandoned") or 0,
        _csv_pct(totals.get("pct")), "", "",
    ])
    st = block.get("sessions_totals") or {}
    rows.append([
        "Итого сессии", f"{st.get('sessions') or 0} сессий", "", "",
        st.get("marked") or 0, st.get("prompted") or 0, st.get("rated") or 0,
        "", "", "",
        "" if st.get("avg") is None else str(st.get("avg")).replace(".", ","),
        st.get("comments") or 0,
    ])
    return rows


def _append_question_csv_rows(rows: list[list], form_name: str, questions: list[dict]) -> None:
    for q in questions or []:
        qname = q.get("text") or ""
        qtype = q.get("type_label") or q.get("type") or ""
        if q.get("rows"):
            for sub in q["rows"]:
                label = f"{qname} — {sub.get('name') or ''}"
                for opt in sub.get("options") or []:
                    rows.append([
                        form_name, label, qtype, opt.get("label") or "",
                        opt.get("count") or 0,
                        str(opt.get("pct") or 0).replace(".", ","),
                        sub.get("n") or 0,
                    ])
            continue
        if q.get("options"):
            for opt in q["options"]:
                rows.append([
                    form_name, qname, qtype, opt.get("label") or "",
                    opt.get("count") or 0,
                    str(opt.get("pct") or 0).replace(".", ","),
                    q.get("respondents") or 0,
                ])
            continue
        rows.append([
            form_name, qname, qtype, "ответили",
            q.get("respondents") or q.get("texts") or 0, "",
            q.get("respondents") or 0,
        ])


def _open_text_rows(conn, block: dict) -> list[list]:
    """Открытые ответы — как выгрузка админки опросов, без ФИО/телефона со страницы."""
    rows: list[list] = []
    if _table_exists(conn, "survey_answers") and _table_exists(conn, "survey_questions"):
        for form in block.get("forms") or []:
            if form.get("kind") != "survey":
                continue
            for a in conn.execute(
                "SELECT q.text, q.qtype, a.sub, a.value_json "
                "FROM survey_answers a JOIN survey_questions q ON q.id = a.question_id "
                "WHERE a.poll_id = ? ORDER BY q.position, a.sub",
                (form["id"],),
            ):
                qt = a["qtype"]
                is_text = qt == "text" or str(a["sub"] or "").startswith("m")
                if not is_text:
                    continue
                val = _json_val(a["value_json"], "")
                if not isinstance(val, str) or not val.strip():
                    continue
                qname = a["text"] or ""
                rows.append([form.get("name") or "", qname, val.strip()])
    if _table_exists(conn, "session_feedback"):
        for form in block.get("sessions") or []:
            for a in conn.execute(
                "SELECT comment FROM session_feedback "
                "WHERE session_id = ? AND comment IS NOT NULL AND TRIM(comment) != '' "
                "ORDER BY commented_at, id",
                (form["id"],),
            ):
                rows.append([form.get("name") or "", "Комментарий", a["comment"]])
    return rows


def feedback_csv(conn, scope: Scope, *, part: str = "summary", day: str | None = None) -> tuple[bytes, str]:
    """Два файла: сводка форм и детализация ответов по вопросам. UTF-8 BOM, `;`."""
    block = feedback_day(conn, scope, day=day)
    day_s = block.get("day") or "day"
    if part == "answers":
        rows = [
            ["Ответы по вопросам", block.get("day_label") or day_s],
            [],
            ["Форма", "Вопрос", "Тип", "Вариант", "Число", "Процент", "Ответили"],
        ]
        for form in list(block.get("forms") or []) + list(block.get("sessions") or []):
            _append_question_csv_rows(rows, form.get("name") or "", form.get("questions") or [])
        texts = _open_text_rows(conn, block)
        if texts:
            rows.append([])
            rows.append(["Открытые ответы"])
            rows.append(["Форма", "Вопрос", "Ответ"])
            rows.extend(texts)
        return _csv_write(rows), f"опросы-ответы-{day_s}.csv"
    return _csv_write(_csv_summary_rows(block)), f"опросы-{day_s}.csv"
