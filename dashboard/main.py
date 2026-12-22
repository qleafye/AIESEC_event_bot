"""Phase 15 Plan 05 (STAT-01/STAT-02, D-03/D-09/D-11/D-16/D-17): FastAPI-приложение
дашборда — маршруты, работа за Cloudflare Tunnel, модель доступа на КАЖДЫЙ запрос.

Работа за Cloudflare Tunnel (D-03, пересмотр 22.08): порт наружу не публикуется вовсе
(план 15-06) — единственный источник запроса к origin — контейнер cloudflared из
docker-сети `edge`. Самый внешний слой приложения — `ProxyHeadersMiddleware` с доверенной
подсетью `cfg.trusted_proxies`: он подменяет `scope["scheme"]`/`scope["client"]` по
`X-Forwarded-Proto`/`X-Forwarded-For`, но ТОЛЬКО если запрос пришёл с доверенного адреса —
именно поэтому список доверия задаётся подсетью, а не флагом uvicorn `--proxy-headers`
(его дефолт доверия — `127.0.0.1`, адрес cloudflared другой).

Все абсолютные ссылки наружу (redirect-цель Login Widget) строятся от `cfg.public_url`,
НИКОГДА от `request.url` — так они остаются `https://`, даже если middleware по какой-то
причине не сработал.

Маршрут `/app` НЕ занят (D-02, зарезервирован под Mini App Phase 19). Публичного `/export`
нет (D-17). Выгрузка опросов — `/feedback.csv` за той же сессией, что страница.
`/docs`/`/openapi.json` отключены — дашборд смотрит на базу с ПД, автодокументация FastAPI
не должна быть публичной.
"""
from __future__ import annotations

import logging
import mimetypes
import os
import sqlite3
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

import shared.web_theme as web_theme
from shared.secret_redact import install_log_redaction, register_secret
from dashboard import chat_rating
from dashboard import day_result
from dashboard import portraits
from dashboard import queries
from dashboard import skillup_block
from dashboard import sources_daily
from dashboard.access import has_stats, staff_city, viewer_scope
from dashboard.product import ProductDenied, ProductQueryError, open_product, template_context
from dashboard.auth import session_middleware_kwargs, verify_login_payload
from dashboard.cf_access import require_superadmin_email
from dashboard.compare import _describe_open_error, build_compare_context
from dashboard.certificate_markup import markup_page
from dashboard.forum_day import (
    letter_page, lift_reject_page, nudge_page, reserve_page, training_move_page,
)
from dashboard.config import DashboardConfig, load_config
from dashboard.db import read_conn
from dashboard.files import FILE_ID_RE, fetch_theme_asset, is_theme_asset
from dashboard.notify import notify_access_request
from dashboard.polls_block import polls_block
from dashboard.registry import multi_mode
from dashboard.timeutil import msk_now

# Ось динамики /compare — белый список (T-26.1-02-08: query не должен попадать в контекст
# непроверенным значением дальше "day_n"/"calendar").
_COMPARE_AXES = ("day_n", "calendar")

# D-14: разрезы (сверх городов/тарифа, у которых своя логика показа) — фиксированный порядок
# страницы (источник, вуз, курс, направление, трек), связь колонки/тумблера/подписи. `None`
# в toggle_key означает «разрез не гасится тумблером» (трек в D-19 не заведён).
_BREAKDOWN_CUTS: tuple[tuple[str, str, "str | None"], ...] = (
    ("source", "Источник", "dashboard_block_sources"),
    ("university", "ВУЗ", "dashboard_block_universities"),
    ("course", "Курс", "dashboard_block_courses"),
    ("study_field", "Направление обучения", "dashboard_block_study_fields"),
    ("age", "Возраст", None),  # корзинами, queries.age_breakdown; без тумблера, как трек
    ("participant_type", "Трек", None),
    ("payment_option", "Тариф", None),  # гасится payment_enabled в срезе страницы
)

# Квик-задача 260905-iyw: подпись процента воронки должна называть ступень, от которой он
# посчитан (родительный падеж), а не всегда «зашедших» — база сместилась на первую ненулевую
# ступень (см. _funnel_display). Ключи — те же подписи, что и stages в queries.funnel().
_FUNNEL_BASELINE_LABELS: dict[str, str] = {
    "Зашли": "зашедших",
    "Начали анкету": "начавших анкету",
    "Дошли до конца": "дошедших до конца",
    "На модерации": "отправленных на модерацию",
    # Phase 31 (31-07, D-27): ступень «🤖 Автоотказ» — та же родительный падеж, что у соседей.
    "🤖 Автоотказ": "автоотклонённых",
    "Одобрено": "одобренных",
    "Оплатили": "оплативших",
}

# Квик 12.09 (UI-аудит, пункт 5): первые три ступени воронки считаются по событийному
# трекингу (`reg_events`), а не по `users.status` — у делегатов, импортированных мимо
# анкеты (Excel/прошлый сезон), событий физически нет. Раньше это давало невозможную на вид
# последовательность «Дошли до конца: 0» рядом с «На модерации: 4» — менеджер читал её как
# «все потерялись на последнем шаге», хотя на самом деле трекинга не было вовсе. Остальные
# ступени считаются по состоянию записи (`users.status`/`payment_status`) — у них такой
# проблемы нет, `users`-запись есть у каждого делегата независимо от источника.
_FUNNEL_EVENT_STAGES: tuple[str, ...] = ("Зашли", "Начали анкету", "Дошли до конца")

logger = logging.getLogger(__name__)


def _registry_source(cfg: DashboardConfig, code: str | None):
    """Источник события по коду из реестра. Пустая строка и неизвестный код — None.
    Совпадает код целиком, не префикс. Путь к базе отсюда не читается."""
    if not code:
        return None
    for source in cfg.events:
        if source.code == code:
            return source
    return None

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"
# Фаза 26-01 (RT-01): растры орнамента живут в Mini App (`miniapp/static/pattern/`), не
# копируются в `dashboard/static/` — источник один, второй копии бинарника в репозитории
# быть не должно. В образе (Dockerfile) раскладка совпадает с репозиторием, поэтому путь
# резолвится одинаково и локально, и в контейнере.
PATTERN_DIR = BASE_DIR.parent / "miniapp" / "static" / "pattern"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _read_setting(conn, key: str):
    """Сырое чтение ключа реестра по read-only подключению. Намеренно БЕЗ `settings_schema`:
    тот модуль импортирует `database.db` → aiosqlite, которого в slim-образе дашборда нет
    (образ падал `ModuleNotFoundError` на старте, 31.08). Типизация здесь не нужна: единственный
    потребитель — `web_theme.resolve_theme`, он сам проверяет hex/enum и подставляет пресет."""
    row = conn.execute("SELECT value FROM bot_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row is not None else None


def _asset_url(conn, key: str) -> "str | None":
    """Общий резолвер «ключ реестра -> `/api/file/{value}`», проверенный тем же `FILE_ID_RE`,
    что и сам прокси (T-26-02-01) — второго правила валидации file_id не заводим, мусор в
    ключе просто гасится в `None`, а не попадает в HTML."""
    value = _read_setting(conn, key)
    if not value or not FILE_ID_RE.match(value):
        return None
    return f"/api/file/{value}"


def _event_logo_url(conn) -> "str | None":
    """Фаза 26-02 (RT-01/RT-05): `miniapp_logo` — тот же ключ, что читает Mini App в
    «🎨 Оформление». ЛОГО мероприятия на странице (`<img class="event-logo">`) — не favicon,
    см. `_favicon_url` ниже для вкладки браузера (квик 260921, разведены по разным ключам).

    Страницы `login.html`/`no_access.html` этот хелпер не зовут — они сегодня не ходят в БД
    вовсе, и ради лого заводить им подключение не нужно: их шаблоны просто не рисуют `<img>`
    без `event_logo_url` в контексте."""
    return _asset_url(conn, "miniapp_logo")


def _favicon_url(conn) -> "str | None":
    """Квик 260921: своя иконка вкладки браузера дашборда — `dashboard_favicon`, отдельный
    ключ реестра от лого мероприятия (`miniapp_logo`), загружается ДОКУМЕНТОМ (не фото) с
    экрана «🎭 Пресеты и ручки оформления» (handlers/settings/admin_miniapp_theme.py,
    shared/favicon.py). Порядок отката: своя иконка -> лого мероприятия -> ничего (пустой
    `favicon_url` в `base.html` уходит на статичную иконку АЙСЕК, тот же приём, что раньше
    был завязан на `event_logo_url`) — менеджер, ничего не загрузивший отдельно, видит во
    вкладке браузера то же лого, что видел до этого квика."""
    return _asset_url(conn, "dashboard_favicon") or _asset_url(conn, "miniapp_logo")


def _thousands(value) -> str:
    """`1284` → `1 284` (ru-RU: разряды через пробел, без «12.9K» — менеджеру нужна точная
    цифра). Не-числа (`None`, `—`, строки) возвращаются как есть."""
    if isinstance(value, bool) or not isinstance(value, int):
        return value
    return "{:,}".format(value).replace(",", " ")


templates.env.filters["thousands"] = _thousands


def _bar_rows(rows: list[tuple[str, int]]) -> list[dict]:
    """Пары (подпись, число) → готовые для рендера строки с процентом ширины бара
    относительно максимума в наборе (T-15-05-02: значения экранируются самим Jinja2 при
    рендере, здесь только числа)."""
    if not rows:
        return []
    top = max(count for _, count in rows) or 1
    return [
        {"label": label, "count": count, "pct": round(count / top * 100, 1)}
        for label, count in rows
    ]


def _format_since_ddmm(tracking_since: "str | None") -> "str | None":
    """Дата начала трекинга событий в формате ДД.ММ (`"2026-09-05 22:57:00"` -> `"05.09"`),
    для подписей «с ДД.ММ — …». `None`, если трекинга ещё нет или `ts` не парсится (сбой
    формата не должен ронять страницу) — общий хелпер для воронки (`_funnel_display`) и
    блока «Метки кампаний» (квик 260914-tj3), обе подписи должны читаться одинаково."""
    if not tracking_since:
        return None
    try:
        return datetime.strptime(tracking_since, "%Y-%m-%d %H:%M:%S").strftime("%d.%m")
    except ValueError:
        return None


def _funnel_display(rows: "list[tuple[str, int]] | None", tracking_since: "str | None" = None) -> "dict | None":
    """`None` — блок выключен тумблером (D-19: блока нет вовсе). Иначе — ширина бара каждой
    ступени относительно ПЕРВОЙ НЕНУЛЕВОЙ ступени (не обязательно rows[0] — в городе, где
    «Зашли» пусто, но «Начали анкету» уже есть данные, база — вторая ступень; иначе процент
    был бы неопределён/0% там, где данные реально есть), плюс `has_data`, чтобы шаблон мог
    показать заглушку «пока нет данных» вместо нулевой графики.

    `baseline_label` — родительный падеж подписи ступени, ставшей базой (для строки
    «N% от {baseline_label}» в шаблоне) — без него подпись всегда врала бы «от зашедших»,
    даже когда база сместилась. `since` — дата начала трекинга событий в формате ДД.ММ для
    подписи «с ДД.ММ — по событиям бота»; `None`, если трекинга ещё нет или `ts` не парсится
    (сбой формата не должен ронять страницу)."""
    if rows is None:
        return None
    baseline_label = "зашедших"
    baseline = 0
    baseline_index = None
    for idx, (label, count) in enumerate(rows):
        if count:
            baseline = count
            baseline_label = _FUNNEL_BASELINE_LABELS.get(label, "зашедших")
            baseline_index = idx
            break
    has_data = any(count for _, count in rows)
    # Квик 12.09 (UI-аудит, пункт 5): максимум по ступеням состояния записи (НЕ событийным) —
    # если он положительный, а конкретная событийная ступень пуста, это не «все потерялись»,
    # это «трекинга не было» (импорт мимо анкеты). Если и ступени состояния пусты тоже (вся
    # воронка на нулях) — противоречить нечему, работает прежняя заглушка `has_data`.
    non_event_max = max(
        (count for label, count in rows if label not in _FUNNEL_EVENT_STAGES), default=0,
    )
    # Базовой ступени процент не подписываем: «100% от зашедших» под «Зашли» — тавтология
    # (владелец, 06.09). Шаблон вместо процента ставит «база для процентов ниже».
    steps = [
        {
            "label": label,
            "count": count,
            "pct": round(count / baseline * 100, 1) if baseline else 0,
            "is_baseline": idx == baseline_index,
            "untracked": label in _FUNNEL_EVENT_STAGES and count == 0 and non_event_max > 0,
        }
        for idx, (label, count) in enumerate(rows)
    ]
    since = _format_since_ddmm(tracking_since)
    return {"steps": steps, "has_data": has_data, "baseline_label": baseline_label, "since": since}


# Решение владельца 23.09 (DASHBOARD-IA-PROPOSAL-260923): раздел «Откуда приходят» показывает
# разрез «Источник» отдельно от остальных разрезов (раздел «Кто подаёт»), но сам разрез
# по-прежнему считается общим циклом по `_BREAKDOWN_CUTS` — эта функция просто вынимает его
# из уже посчитанного списка `cuts`, не трогая порядок и SQL-запросы.
def _split_source_cut(cuts: list[dict]) -> "tuple[dict | None, list[dict]]":
    source_cut = None
    rest: list[dict] = []
    for cut in cuts:
        if source_cut is None and cut["title"] == "Источник":
            source_cut = cut
        else:
            rest.append(cut)
    return source_cut, rest


def _page_sections(ctx: dict) -> list[dict]:
    """Список непустых разделов главной страницы дашборда в порядке предложения
    (DASHBOARD-IA-PROPOSAL-260923) — пустой раздел не попадает в список, вместе с ним
    исчезает и его кнопка в липком оглавлении (шаблон рисует и раздел, и кнопку только по
    `id in section_ids`). "Сейчас" и "Модерация и ответы" всегда в списке — там всегда есть
    хотя бы плитка KPI/«Среднее время обработки», гасить их нечем."""
    sections = [{"id": "now", "title": "Сейчас"}]
    if ctx["dynamics_enabled"] or ctx["funnel"] or ctx["dropout"] or ctx["months"]:
        sections.append({"id": "flow", "title": "Поток заявок"})
    sections.append({"id": "moderation", "title": "Модерация и ответы"})
    if ctx["utm"] or ctx["source_cut"] or ctx["referrals"] or ctx.get("skillup_it") or ctx.get("skillup_case"):
        sections.append({"id": "sources", "title": "Откуда приходят"})
    if ctx["cuts"]:
        sections.append({"id": "who", "title": "Кто подаёт"})
    if ctx.get("delegations"):
        sections.append({"id": "delegations", "title": "Делегации"})
    if ctx["game"] or ctx["ambassadors"] or ctx["chat_bindings"]:
        sections.append({"id": "engagement", "title": "Вовлечение"})
    return sections


def _city_label(conn, code: "str | None") -> "str | None":
    if not code:
        return None
    row = conn.execute("SELECT label FROM cities WHERE code = ?", (code,)).fetchone()
    return row["label"] if row is not None else code


def build_page_context(
    conn, cfg: DashboardConfig, scope: queries.Scope, viewer: dict, cuts_approved: bool = False,
    *, event_code: str | None = None,
) -> dict:
    """Собирает ВЕСЬ контекст страницы одним вызовом — шаблон сам не зовёт БД (D-16: на лету
    на каждый запрос, без кэша). Каждый блок гасится своим тумблером `dashboard_block_*`
    (D-19: выключен — блока нет вовсе, а не пустая карточка) — сама заглушка «пока нет
    данных» для включённого, но пустого блока рисуется в шаблоне по `has_data`/пустому списку.
    """
    flags = queries.dashboard_flags(conn)
    page_city = scope.city

    def block_on(key: str) -> bool:
        return queries.dashboard_block_on(conn, key, page_city, flags.get(key))

    reject_on = queries.reject_master_on(conn, scope.city)

    funnel_rows = queries.funnel(conn, scope) if block_on("dashboard_block_funnel") else None
    funnel_since = queries.funnel_tracking_since(conn) if funnel_rows is not None else None
    # Решение владельца 23.09 (DASHBOARD-IA-PROPOSAL-260923): разбивка «какое правило сколько
    # отсеяло» переехала в раздел «Модерация и ответы» и больше не привязана к воронке —
    # раньше блок гасился ОБОИМИ тумблерами (блок воронки И reject_rules_enabled), теперь
    # только reject_rules_enabled, та же дисциплина module-off, что у остальных блоков.
    auto_reject_rows = (
        queries.auto_reject_breakdown(conn, scope)
        if reject_on
        else None
    )
    # Квик 260923 (D-H): число РАЗНЫХ людей за той же живой выборкой — подпись «сумма больше
    # числа людей» печатается в шаблоне ТОЛЬКО когда разбивка по правилам это доказывает
    # (человек может попасть под несколько правил разом).
    auto_reject_people = (
        queries.auto_reject_people_count(conn, scope) if auto_reject_rows else None
    )
    # У главной своего выбранного дня нет — «сегодня» считает reserve_counts тем же
    # msk_now, что плитки KPI. Выбранный день экрана передаётся аргументом day.
    reserve = (
        queries.reserve_counts(conn, scope)
        if reject_on
        else None
    )
    daily_rows = (
        queries.daily_registrations(conn, scope)
        if block_on("dashboard_block_dynamics")
        else None
    )
    dropout_rows = (
        queries.dropout_steps(conn, scope) if block_on("dashboard_block_dropout") else None
    )
    utm_rows = (
        queries.utm_table(conn, scope) if flags.get("dashboard_block_utm") == "on" else None
    )
    # Квик 260914-tj3: «Старты»/конверсия в utm_table считаются только с начала трекинга
    # событий (см. докстринг utm_table) — та же подпись «с ДД.ММ», что и у воронки, чтобы
    # менеджер понимал, откуда взялось окно, внутри которого посчитана конверсия.
    utm_since = (
        _format_since_ddmm(queries.funnel_tracking_since(conn)) if utm_rows is not None else None
    )
    monthly_rows = (
        queries.monthly_table(conn, scope) if block_on("dashboard_block_months") else None
    )

    city_options = queries.city_options(conn)
    # Квик 260914-rgr (RGR-01..07): дешёвый запрос (SELECT по bot_settings) — нужен только
    # чтобы решить, рисовать ли ссылку «💬 Чат» в шапке; сама страница /chat строит СВОЙ
    # контекст через build_chat_context, здесь второй раз ничего не считается.
    chat_bindings = queries.chat_bindings(conn)
    bound_city_code = viewer.get("bound_city")
    # D-15: свитчер городов — только когда модуль городов включён И зритель не привязан к
    # своему городу (у привязанного менеджера — статичная подпись, без выбора, D-10).
    show_city_switcher = bool(city_options) and not bound_city_code
    city_cut = None
    if city_options and scope.city is None:
        # «Все города» — сравнение городов рядом (семантика render_stats_text), а не разрез
        # одного из них.
        city_cut = queries.city_comparison(conn, scope)

    cuts: list[dict] = []
    for column, title, toggle_key in _BREAKDOWN_CUTS:
        if toggle_key is not None and not block_on(toggle_key):
            continue
        if column == "payment_option" and not queries.payment_on(conn, scope, flags):
            continue  # тариф — только при оплате (D-14), тумблера у него нет
        # Фильтр «только одобренные» — для раздела «Кто подаёт»; источник живёт в «Откуда
        # приходят» и всегда считается по всем заявкам.
        approved_only = cuts_approved and column != "source"
        if column == "age":
            rows = queries.age_breakdown(conn, scope=scope, approved_only=approved_only)
        else:
            rows = queries.breakdown(conn, column, scope=scope, limit=10, approved_only=approved_only)
        cuts.append({"title": title, "rows": _bar_rows(rows), "has_data": bool(rows)})

    game_stats = queries.game_block(conn, scope) if block_on("dashboard_block_game") else None
    ambassadors = (
        queries.ambassador_block(conn, scope)
        if block_on("dashboard_block_ambassadors")
        else None
    )
    referrals = (
        queries.referral_block(conn, scope)
        if block_on("dashboard_block_referrals")
        else None
    )
    delegations = (
        queries.delegations_block(conn, scope)
        if block_on("dashboard_block_delegations")
        else None
    )
    skillup_it = (
        skillup_block.it_block(conn, scope)
        if block_on("dashboard_block_it3plus")
        else None
    )
    skillup_case = (
        skillup_block.case_block(conn, scope)
        if block_on("dashboard_block_case_optin")
        else None
    )
    referrals_daily_chart = None
    if referrals is not None:
        if referrals["daily"]:
            # NB: ключ НЕ "values" — та же ловушка Jinja2/bound-метода, что у daily_chart выше.
            referrals_daily_chart = {
                "labels": [day for day, _ in referrals["daily"]],
                "counts": [count for _, count in referrals["daily"]],
            }
        # Разрез по городам приводится к тому же виду (label/count/pct), что и «Разрезы»/
        # «Где бросают» (`_bar_rows`) — один и тот же компонент бар-строки в CSS/шаблоне.
        referrals["city_cut"] = _bar_rows(referrals["city_cut"])
    # `questions_block` без чтения тумблера (D-2 квика 260910-tt5): вопрос делегата — базовая
    # функция, не отключаемый модуль, гейт по наличию данных живёт ВНУТРИ самой функции.
    questions_stats = queries.questions_block(conn, scope)
    # Задача 25.09: «Приход»/«Сейчас на площадке» переехали на отдельную страницу «🎪 Форум»
    # (build_forum_context ниже, вместе с сессиями/оценками, SOS, доставкой решений, опросами
    # после форума) — ссылка на неё в шапке рисуется безусловно (шаблон), второй запрос сюда
    # заводить незачем.

    daily_chart = None
    if daily_rows is not None and daily_rows:
        # NB: ключ НЕ "values" — у dict есть одноимённый встроенный метод, и Jinja2 сначала
        # пробует getattr (тогда `daily_chart.values` вернёт bound-метод, а не список).
        daily_chart = {
            "labels": [day for day, _ in daily_rows],
            "counts": [count for _, count in daily_rows],
        }

    # Решение владельца 23.09: раздел «Откуда приходят» показывает разрез «Источник» отдельно
    # от раздела «Кто подаёт» (остальные разрезы) — сам разрез по-прежнему из общего цикла
    # `_BREAKDOWN_CUTS` выше, `_split_source_cut` только перекладывает готовый элемент.
    source_cut, cuts = _split_source_cut(cuts)
    scope_params = {
        k: v for k, v in (("city", scope.city), ("season", scope.season), ("event", event_code)) if v
    }

    ctx = {
        "event_name": flags.get("event_name"),
        "event_season": scope.season or flags.get("event_season"),
        "event_logo_url": _event_logo_url(conn),
        "favicon_url": _favicon_url(conn),
        "viewer": viewer,
        "scope": scope,
        "city_options": city_options,
        "show_city_switcher": show_city_switcher,
        "chat_bindings": chat_bindings,
        "bound_city_label": _city_label(conn, bound_city_code),
        "season_options": queries.season_options(conn),
        "kpi": queries.kpi_row(conn, scope, include_statuses=True),
        "application_city_label": _city_label(conn, scope.city) or scope.city,
        "past_season": queries.past_season_block(conn, scope),
        # Строки «автоотказов» и «реги-автоотказы» под «Всего заявок» — только при
        # включённом автоотказе.
        "reject_rules_enabled": reject_on,
        "funnel": _funnel_display(funnel_rows, funnel_since),
        # Пустой список тоже уходит в шаблон «как есть» — Jinja2 читает пустой список как
        # falsy, блок не рисуется без отдельного has_data (D-27: «блок не рисуется при пустом
        # или None-значении»).
        "auto_reject_breakdown": _bar_rows(auto_reject_rows) if auto_reject_rows else None,
        # Квик 260923 (D-H): подпись «сумма больше числа людей» — только когда разбивка по
        # правилам это доказывает (сумма > people). auto_reject_rows пуст/None -> оба None,
        # шаблон ничего не рисует.
        "auto_reject_people": auto_reject_people,
        "auto_reject_sum_exceeds_people": bool(
            auto_reject_rows and auto_reject_people is not None
            and sum(count for _label, count in auto_reject_rows) > auto_reject_people
        ),
        "reserve": reserve,
        "dynamics_enabled": daily_rows is not None,
        "daily_chart": daily_chart,
        "city_cut": (
            {"rows": city_cut} if city_cut is not None else None
        ),
        "source_cut": source_cut,
        "cuts": cuts,
        "cuts_approved": cuts_approved,
        "cuts_approved_total": queries.approved_count(conn, scope),
        "cuts_links": {
            "all": "?" + urlencode(scope_params) + "#who",
            "approved": "?" + urlencode({**scope_params, "who": "approved"}) + "#who",
        },
        "dropout": (
            {"rows": _bar_rows(dropout_rows), "has_data": bool(dropout_rows)}
            if dropout_rows is not None
            else None
        ),
        "utm": (
            {"rows": utm_rows, "has_data": bool(utm_rows), "since": utm_since}
            if utm_rows is not None else None
        ),
        "months": (
            {"rows": monthly_rows, "has_data": bool(monthly_rows)}
            if monthly_rows is not None
            else None
        ),
        "bot_username": cfg.bot_username,
        "game": game_stats,
        "ambassadors": ambassadors,
        "referrals": referrals,
        "delegations": delegations,
        "skillup_it": skillup_it,
        "skillup_case": skillup_case,
        "deleg_daily": queries.delegation_daily(conn, scope),
        "referrals_daily_chart": referrals_daily_chart,
        "questions": questions_stats,
        "event_code": event_code,
    }
    ctx["page_sections"] = _page_sections(ctx)
    ctx["section_ids"] = {s["id"] for s in ctx["page_sections"]}
    return ctx


def _chat_rating_block(conn, chat: dict, period: str, admin_ids: set, now: datetime,
                       season: str | None = None, registered_only: bool | None = None) -> dict:
    """Режим рейтинга берётся из настроек города чата: формула (по умолчанию) или правила.
    `registered_only=None` — умолчание режима (формула — только с анкетой, правила — все)."""
    if chat_rating.chat_mode(conn, chat) == "rules":
        return {"rating": None, "rules_rating": chat_rating.rules_rating(
            conn, chat, period=period, admin_ids=admin_ids, now=now, season=season,
            registered_only=registered_only,
        )}
    return {"rating": chat_rating.chat_rating(
        conn, chat, period=period, admin_ids=admin_ids, now=now,
        registered_only=registered_only, season=season,
    ), "rules_rating": None}


def _parse_reg(reg) -> bool | None:
    """Параметр страницы «Только с анкетой»: «1»/«0»; всё остальное — умолчание режима."""
    return {"1": True, "0": False}.get(reg)


def build_chat_context(
    conn, cfg: DashboardConfig, scope: queries.Scope, viewer: dict, period: str | None = None,
    reg: str | None = None, chat: str | None = None, *, event_code: str | None = None,
) -> dict:
    """Квик 260914-rgr (RGR-01..07): собирает ВЕСЬ контекст страницы «Чат» одним вызовом
    (тот же принцип, что `build_page_context` — шаблон в БД не ходит). Менеджер, привязанный
    к городу (`viewer["bound_city"]`), видит плитку только своего чата — тот же D-10, что у
    остальных страниц дашборда."""
    flags = queries.dashboard_flags(conn)
    all_chats = queries.chat_bindings(conn)
    bound_city_code = viewer.get("bound_city")
    visible_chats = (
        [c for c in all_chats if c["city"] == bound_city_code] if bound_city_code else all_chats
    )

    period = chat_rating.normalize_period(period)
    registered_only = _parse_reg(reg)
    now = msk_now()
    # Ссылки переключателей сохраняют город/сезон страницы (и явный выбор «Только с анкетой»).
    base_params = {
        k: v for k, v in (("city", scope.city), ("season", scope.season), ("event", event_code)) if v
    }
    reg_params = {} if registered_only is None else {"reg": "1" if registered_only else "0"}
    # Владелец 14.10: чаты городов не простынёй подряд, а вкладками, как «Город:» на главной.
    # Выбор — ?chat=<chat_id>; без него — чат города из ?city=, иначе первый. Вкладки только
    # когда чатов больше одного (менеджер города и так видит один свой).
    selected = next((c for c in visible_chats if str(c["chat_id"]) == str(chat or "")), None)
    if selected is None and scope.city:
        selected = next((c for c in visible_chats if c["city"] == scope.city), None)
    if selected is None and visible_chats:
        selected = visible_chats[0]
    chat_tabs = [
        {
            "label": c["label"],
            "active": c is selected,
            "href": "/chat?" + urlencode({**base_params, "chat": c["chat_id"], "period": period,
                                          **reg_params}),
        }
        for c in visible_chats
    ] if len(visible_chats) > 1 else []
    if chat_tabs:
        base_params = {**base_params, "chat": selected["chat_id"]}
    cards = []
    for chat in ([selected] if selected is not None else []):
        joins_rows = queries.chat_joins_daily(conn, chat["chat_id"])
        messages_rows = queries.chat_messages_daily(conn, chat["chat_id"])
        # NB: ключ НЕ "values" — та же ловушка, что у daily_chart в build_page_context.
        joins_chart = (
            {"labels": [day for day, _ in joins_rows], "counts": [cnt for _, cnt in joins_rows]}
            if joins_rows else None
        )
        messages_chart = (
            {"labels": [day for day, _ in messages_rows], "counts": [cnt for _, cnt in messages_rows]}
            if messages_rows else None
        )
        cards.append({
            "chat": chat,
            "overview": queries.chat_overview(conn, scope, chat),
            "who": queries.chat_who_breakdown(conn, scope, chat),
            "form": queries.chat_form_delegations(conn, scope, chat),
            "joins_chart": joins_chart,
            "messages_chart": messages_chart,
            # Владелец 15.09: «последняя сверка» на карточке — тот же MAX(updated_at), что
            # раньше показывал снесённый экран «💬 Чат» в боте.
            "last_sync": queries.chat_last_sync_at(conn, chat["chat_id"]),
            # Квик 260927: живой рейтинг по баллам (формула chat_score, общая с тулом по
            # экспорту) вместо голого счёта сообщений, либо — для города в режиме «По
            # правилам города» — таблица правил (коины СПб). Команда в таблицу не входит.
            **_chat_rating_block(conn, chat, period, set(cfg.admin_ids), now, scope.season,
                                 registered_only),
        })
        block = cards[-1]["rating"] or cards[-1]["rules_rating"]
        reg_on = bool(block["registered_only"])
        cards[-1]["reg_chip"] = {
            "active": reg_on,
            "href": "/chat?" + urlencode({**base_params, "period": period, "reg": "0" if reg_on else "1"}),
        }

    period_links = [
        {
            "code": code, "label": label, "active": code == period,
            "href": "/chat?" + urlencode({**base_params, "period": code, **reg_params}),
        }
        for code, label in chat_rating.PERIODS
    ]

    return {
        "event_name": flags.get("event_name"),
        "event_season": scope.season or flags.get("event_season"),
        "event_logo_url": _event_logo_url(conn),
        "favicon_url": _favicon_url(conn),
        "viewer": viewer,
        "scope": scope,
        "chat_bindings": all_chats,
        "cards": cards,
        "chat_tabs": chat_tabs,
        "period": period,
        "period_links": period_links,
        "bot_username": cfg.bot_username,
        "event_code": event_code,
    }


def build_forum_context(
    conn, cfg: DashboardConfig, scope: queries.Scope, viewer: dict, arrival_day: str | None = None,
    *, event_code: str | None = None,
) -> dict:
    """Задача 25.09: страница «🎪 Форум» — приход/стойки (переехали сюда с главной, тот же
    `arrival_block`/`arrival_floor`, общий с ботом `shared/arrival_stats.py` — не дублируем), сессии
    с оценками (`session_feedback`, дашборд-only — в shared/arrival_stats.py их нет), SOS, доставка
    решений, опросы после форума. Каждый блок — `None`/пустой список, пока данных нет; шаблон
    сам решает, показывать ли раздел ("нет данных" вместо пустой карточки)."""
    flags = queries.dashboard_flags(conn)
    arrival = queries.arrival_block(conn, scope)
    arrival_floor = queries.arrival_floor(conn, scope, arrival["days"], arrival_day) if arrival else None

    sessions: list[dict] = []
    if arrival:
        ratings = queries.session_ratings(conn)
        for s in arrival["sessions"]:
            r = ratings.get(s["id"], {})
            sessions.append({
                **s,
                "avg_rating": r.get("avg"),
                "ratings_count": r.get("count", 0),
                "comments_count": r.get("comments", 0),
            })
    rated = [s for s in sessions if s["avg_rating"] is not None]
    top_sessions = sorted(rated, key=lambda s: (-s["avg_rating"], -s["ratings_count"]))[:5]
    bottom_sessions = sorted(rated, key=lambda s: (s["avg_rating"], -s["ratings_count"]))[:5]

    city_options = queries.city_options(conn)
    bound_city_code = viewer.get("bound_city")
    polls_enabled = queries.dashboard_block_on(
        conn, "dashboard_block_polls", scope.city, flags.get("dashboard_block_polls"),
    )

    return {
        "event_name": flags.get("event_name"),
        "event_season": scope.season or flags.get("event_season"),
        "event_logo_url": _event_logo_url(conn),
        "favicon_url": _favicon_url(conn),
        "viewer": viewer,
        "scope": scope,
        "city_options": city_options,
        "show_city_switcher": bool(city_options) and not bound_city_code,
        "bound_city_label": _city_label(conn, bound_city_code),
        "season_options": queries.season_options(conn),
        "arrival": arrival,
        "arrival_floor": arrival_floor,
        "sessions": sessions,
        "enroll": queries.enroll_block(conn, scope),
        "top_sessions": top_sessions,
        "bottom_sessions": bottom_sessions,
        "sos": queries.sos_block(conn, scope),
        "decision_delivery": queries.decision_delivery_block(conn, scope),
        "noshow_poll": queries.noshow_poll_block(conn, scope),
        "regional_move": queries.regional_move_block(conn, scope),
        "stats_card": queries.stats_card_block(conn, scope),
        "polls_enabled": polls_enabled,
        "polls": polls_block(conn, scope) if polls_enabled else None,
        "bot_username": cfg.bot_username,
        "event_code": event_code,
    }


def _with_survey_links(block: dict, bot_username: str | None) -> dict:
    """Deep-link на анкету бота. Имя бота — из конфига дашборда, не из БД."""
    name = (bot_username or "").strip().lstrip("@")
    for form in block.get("forms") or []:
        if form.get("kind") == "survey" and name:
            form["link"] = f"https://t.me/{name}?start=survey_{form['id']}"
        else:
            form["link"] = form.get("ref") or str(form.get("id") or "")
    return block


def _feedback_payload(
    conn, cfg: DashboardConfig, scope: queries.Scope, day: str,
) -> dict:
    """Опросы за выбранный день и сводка «ФОРУМ: ИТОГИ». Оба куска читают базу заново."""
    block = _with_survey_links(
        queries.feedback_day(conn, scope, day=day), cfg.bot_username,
    )
    block["portraits"] = portraits.forum_portraits(conn, scope)
    return block


def build_feedback_context(
    conn, cfg: DashboardConfig, scope: queries.Scope, viewer: dict,
    *, event_code: str | None = None, day: str | None = None,
) -> dict:
    """Страница «ФОРУМ: ИТОГИ»: портрет регистраций и дошедших, оценки форума
    и опросы за выбранный день. Те же цифры отдаёт `/feedback.json`."""
    flags = queries.dashboard_flags(conn)
    city_options = queries.city_options(conn)
    bound_city_code = viewer.get("bound_city")
    program_days = queries.feedback_program_days(conn, scope)
    selected = queries.resolve_feedback_day(
        day, program_days, queries.msk_now().strftime("%Y-%m-%d"),
    )
    block = _feedback_payload(conn, cfg, scope, selected)
    q_parts = {
        k: v for k, v in (
            ("city", scope.city), ("season", scope.season),
            ("event", event_code), ("day", selected),
        ) if v
    }
    q = urlencode(q_parts)
    csv_summary_href = "/feedback.csv" + (f"?{q}" if q else "")
    csv_answers_href = "/feedback.csv?" + urlencode({**q_parts, "part": "answers"})
    return {
        "event_name": flags.get("event_name"),
        "event_season": scope.season or flags.get("event_season"),
        "event_logo_url": _event_logo_url(conn),
        "favicon_url": _favicon_url(conn),
        "viewer": viewer,
        "scope": scope,
        "city_options": city_options,
        "show_city_switcher": bool(city_options) and not bound_city_code,
        "bound_city_label": _city_label(conn, bound_city_code),
        "season_options": queries.season_options(conn),
        "poll_seconds": 12,
        "csv_summary_href": csv_summary_href,
        "csv_answers_href": csv_answers_href,
        "event_code": event_code,
        "day_options": program_days,
        **block,
    }


# Группа фильтра, которую переключает клик по легенде/заголовку колонки данной разбивки.
_SOURCES_GROUP_OF_BY = {"answer": "src", "tag": "tag", "status": "status"}
_SOURCES_BY_OF_GROUP = {v: k for k, v in _SOURCES_GROUP_OF_BY.items()}


def build_sources_context(
    conn, cfg: DashboardConfig, scope: queries.Scope, viewer: dict, q: "sources_daily.SourcesQuery",
    *, event_code: str | None = None,
) -> dict:
    """Запрос менеджера DXP СПб 27.09: конструктор «Источники по дням» — фильтры-чипы
    (ИЛИ внутри группы, И между группами), разбивка, шаг, период; всё состояние в URL, чтобы
    ссылкой можно было поделиться и работала кнопка «назад». Числа — `sources_daily.build`,
    здесь только ссылки чипов/легенды и подписи."""
    flags = queries.dashboard_flags(conn)
    city_options = queries.city_options(conn)
    bound_city_code = viewer.get("bound_city")
    show_city_switcher = bool(city_options) and not bound_city_code
    city = scope.city
    season = scope.season
    if q.by == "city" and (not city_options or city):
        q = replace(q, by="answer")  # разбивка по городу внутри одного города бессмысленна

    result = sources_daily.build(conn, scope, q)

    def href(**kw) -> str:
        return q.href(city=kw.pop("city", city), season=season, event=event_code, **kw)

    def chips(group: str, items: list[dict], selected: tuple) -> list[dict]:
        # Цвет-метка у чипа — только у группы, по которой сейчас разбита таблица: тот же
        # цвет, что у колонки и у столбика графика.
        colored = _SOURCES_BY_OF_GROUP.get(group) == q.by
        return [
            {
                "label": item["label"],
                "count": item.get("count"),
                "color": item.get("color") if colored else None,
                "active": item.get("selected", item["value"] in selected),
                "tail": item.get("tail", False),
                "href": href(toggle=(group, item["value"])),
            }
            for item in items
        ]

    def group_of(title: str, group: str, items: list[dict], selected: tuple) -> dict:
        # Хвост (всё за топ-7) прячем под «Показать все N», но каждое значение в нём
        # выбирается; если выбрано что-то из хвоста — раскрываем сразу.
        built = chips(group, items, selected)
        main = [c for c in built if not c["tail"]]
        tail = [c for c in built if c["tail"]]
        return {
            "title": title, "items": main, "tail": tail,
            "tail_open": any(c["active"] for c in tail),
        }

    options = result["options"]
    groups: list[dict] = [
        group_of("Статус заявки", "status", options["status"], q.statuses),
        group_of(sources_daily.BY_LABELS["answer"], "src", options["answer"], q.answers),
    ]
    if len(options["tag"]) > 1 or q.tags:
        groups.append(group_of("Ссылка, по которой пришёл", "tag", options["tag"], q.tags))
    if len(options["track"]) > 1 or q.tracks:
        groups.append(group_of("Трек", "track", options["track"], q.tracks))
    groups.append({"title": "Амбассадоры", "tail": [], "tail_open": False, "items": [{
        "label": "Только по ссылке амбассадора", "count": None, "color": None,
        "active": q.ambassador_only, "href": href(ambassador_only=not q.ambassador_only),
    }]})

    city_links: list[dict] = []
    if show_city_switcher:
        city_links.append({"label": "Все города", "active": not city, "href": href(city=None)})
        city_links += [
            {"label": c["label"], "active": city == c["code"], "href": href(city=c["code"])}
            for c in city_options
        ]

    by_allowed = {"answer", "tag", "status"} | ({"city"} if city_options and not city else set())
    by_links = [
        {"label": sources_daily.BY_LABELS[b], "active": q.by == b, "href": href(by=b)}
        for b in sources_daily.BREAKDOWNS if b in by_allowed
    ]
    step_links = [
        {"label": sources_daily.STEP_LABELS[s], "active": q.step == s, "href": href(step=s)}
        for s in sources_daily.STEPS
    ]
    period_links = [
        {
            "label": sources_daily.PERIOD_LABELS[p],
            "active": not q.custom_range and q.period == p,
            "href": href(period=p, date_from=None, date_to=None),
        }
        for p in ("today", "yesterday", "7", "30", "all")
    ]
    # Форма «свои даты» — GET, прочие параметры едут скрытыми полями, чтобы выбор дат не
    # сбрасывал уже нажатые чипы.
    range_form_fields = replace(q, period="all", date_from=None, date_to=None).pairs(
        city=city, season=season, event=event_code,
    )

    legend: list[dict] = []
    for column in result["columns"]:
        if q.by == "city":
            link = (
                href(city=column["key"], by="answer")
                if column["key"] != sources_daily.REST and show_city_switcher else None
            )
        elif q.by == "status" and column["key"] not in sources_daily.STATUS_LABELS:
            link = None
        else:
            link = href(toggle=(_SOURCES_GROUP_OF_BY[q.by], column["key"]))
        legend.append({**column, "href": link})

    description = sources_daily.describe(q, city_label=_city_label(conn, city))
    csv_href = sources_daily.csv_data_href(result, description) if result["has_data"] else None

    return {
        "event_name": flags.get("event_name"),
        "event_season": season or flags.get("event_season"),
        "event_logo_url": _event_logo_url(conn),
        "favicon_url": _favicon_url(conn),
        "viewer": viewer,
        "scope": scope,
        "q": q,
        "result": result,
        "groups": groups,
        "city_links": city_links,
        "bound_city_label": _city_label(conn, bound_city_code),
        "by_links": by_links,
        "step_links": step_links,
        "period_links": period_links,
        "range_form_fields": range_form_fields,
        "legend": legend,
        "reset_href": href(
            statuses=(), answers=(), tags=(), tracks=(), ambassador_only=False,
            period="all", date_from=None, date_to=None,
        ),
        "description": description,
        "csv_href": csv_href,
        "csv_filename": f"источники-{msk_now():%Y-%m-%d}.csv",
        "by_label": sources_daily.BY_LABELS[q.by],
        "week": q.step == "week",
        "event_code": event_code,
    }


def _build_asgi_app(cfg: DashboardConfig) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    app.state.cfg = cfg

    # Фаза 26-01 (RT-01): mount `/static/pattern` ДО `/static` — Starlette матчит mounts в
    # порядке добавления, иначе `/static` перехватил бы `/static/pattern/...` первым же и
    # растр орнамента отдавала бы (или не отдавала) не та точка монтирования. Регистрация
    # webp — тот же приём, что в `miniapp/main.py` (BACKLOG-0309-PATTERN): на части машин
    # `mimetypes.guess_type("a.webp")` даёт `(None, None)`, без явной регистрации StaticFiles
    # отдал бы растр как `application/octet-stream`.
    if PATTERN_DIR.is_dir():
        mimetypes.add_type("image/webp", ".webp")
        app.mount("/static/pattern", StaticFiles(directory=str(PATTERN_DIR)), name="pattern")

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    app.add_middleware(SessionMiddleware, **session_middleware_kwargs(cfg))

    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.get("/health")
    def health() -> dict:
        # Открыт, без обращения к БД — только для HEALTHCHECK контейнера.
        return {"status": "ok"}

    @app.get("/certificates/markup", response_class=HTMLResponse)
    def certificate_markup_page() -> HTMLResponse:
        # Доли пишет приложение. Здесь только вход: дашборд базу не меняет.
        return HTMLResponse(markup_page())

    @app.get("/forum-day/reserve", response_class=HTMLResponse)
    def forum_day_reserve() -> HTMLResponse:
        # Не список: отбор живёт в Mini App. Вторая выборка здесь разошлась бы с шапкой чата.
        return HTMLResponse(reserve_page())

    @app.get("/forum-day/nudge", response_class=HTMLResponse)
    def forum_day_nudge() -> HTMLResponse:
        # Не список: отбор живёт в Mini App. Вторая выборка здесь разошлась бы с карточкой анкеты.
        return HTMLResponse(nudge_page())

    @app.get("/forum-day/letter", response_class=HTMLResponse)
    def forum_day_letter() -> HTMLResponse:
        # Не отправка: письмо живёт в Mini App. Вторая копия здесь разошлась бы с чатом.
        return HTMLResponse(letter_page())

    @app.get("/forum-day/lift-reject", response_class=HTMLResponse)
    def forum_day_lift_reject() -> HTMLResponse:
        # Не одобрение: флип живёт в Mini App. Вторая запись здесь разошлась бы с карточкой.
        return HTMLResponse(lift_reject_page())

    @app.get("/forum-day/training-move", response_class=HTMLResponse)
    def forum_day_training_move() -> HTMLResponse:
        # Не запись: перенос живёт в Mini App. Вторая копия здесь разошлась бы с чатом.
        return HTMLResponse(training_move_page())

    @app.get("/theme.css")
    def theme_css() -> Response:
        # Phase 19.1-02 (D-03): тот же движок, что `/app/theme.css` Mini App — resolve_theme
        # читает ручки пресета из bot_settings, theme_css_text собирает CSS. Дашборд саму
        # атрибут-ветку `[data-theme="dark"]` никогда не активирует (D-06: остаётся светлым
        # при любой системной теме) — блок в CSS присутствует, но мёртв на этой поверхности.
        #
        # Фаза 26-01 (RT-01): asset_base="" — префикс `/app` принадлежит Mini App, у хоста
        # дашборда (rt26., su26.) правила пути `/app` в Cloudflare нет вовсе, и с этим
        # префиксом орнамент и лого молча 404-ят. Дашборд отдаёт свои ассеты со своего корня.
        with read_conn(cfg.db_path) as conn:
            settings = {key: _read_setting(conn, key) for key in web_theme.THEME_KEYS.values()}
        resolved = web_theme.resolve_theme(settings)
        body = web_theme.theme_css_text(resolved, asset_base="")
        return Response(body, media_type="text/css", headers={"Cache-Control": "no-cache"})

    @app.get("/api/file/{file_id}")
    def api_file(file_id: str) -> Response:
        # Фаза 26-01 (RT-01/RT-02, T-26-01-01/T-26-01-02): прокси ассетов оформления
        # мероприятия — allow-list по значениям ключей `dashboard.files.ASSET_SETTING_KEYS`
        # (логотип + весь `web_theme.ASSET_KEYS`), НЕ «любой file_id, который знает бот».
        # Открыт БЕЗ сессии (принят риск T-26-01-02, тот же, что у `ASSET_KEYS` в Mini App):
        # логотип нужен и в favicon, и на странице входа. Именно 404, а не 403 — маршрут не
        # должен подтверждать своим кодом ответа сам факт существования file_id.
        # Префикс `/api`, а НЕ `/app`: последний зарезервирован за Mini App (сторож
        # test_no_app_route_and_no_export_or_csv_route).
        if not FILE_ID_RE.match(file_id):
            raise HTTPException(404, {"reason": "not_found"})
        if not is_theme_asset(cfg.db_path, file_id):
            raise HTTPException(404, {"reason": "not_found"})
        asset = fetch_theme_asset(cfg, file_id)
        if asset is None:
            raise HTTPException(404, {"reason": "not_found"})
        content, content_type = asset
        return Response(content, media_type=content_type, headers={"Cache-Control": "private, max-age=3000"})

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        if request.session.get("telegram_id") is not None:
            return RedirectResponse(url="/", status_code=302)
        public_url = cfg.public_url.rstrip("/")
        bot_id, separator, _ = cfg.bot_token.partition(":")
        # Telegram вернёт результат в эту же вкладку. Его обработает штатный виджет.
        same_tab_url = None
        if separator and bot_id.isdecimal() and public_url.startswith("https://"):
            same_tab_url = "https://oauth.telegram.org/auth?" + urlencode({
                "bot_id": bot_id, "origin": public_url, "return_to": public_url + "/login",
            })
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "public_url": public_url,
                "same_tab_url": same_tab_url,
                "bot_username": cfg.bot_username,
            },
        )

    @app.get("/auth/callback")
    def auth_callback(request: Request):
        if not request.query_params:  # Пользователь открыл ссылку без авторизации в Telegram.
            return RedirectResponse(url="/login", status_code=302)
        telegram_id = verify_login_payload(dict(request.query_params), cfg.bot_token)
        if telegram_id is None:
            # Человеческая страница без деталей проверки подписи в теле ответа.
            return HTMLResponse(
                "<!doctype html><html lang=\"ru\"><body>"
                "<p>Не удалось подтвердить вход через Telegram. "
                "Попробуйте войти ещё раз со страницы входа.</p>"
                "</body></html>",
                status_code=400,
            )
        # D-09: в сессию — ТОЛЬКО telegram_id (плюс имя/username для приветствия). Набор прав
        # не кэшируется — каждый защищённый маршрут пересверяет has_stats заново.
        request.session["telegram_id"] = telegram_id
        request.session["username"] = request.query_params.get("username")
        request.session["first_name"] = request.query_params.get("first_name")
        return RedirectResponse(url="/", status_code=302)

    @app.get("/logout")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse(url="/login", status_code=302)

    def _event_denied(request: Request, *, as_json: bool):
        _email, reason = require_superadmin_email(request, cfg)
        if reason == "ok":
            return None
        logger.warning("супердашборд: отказ в допуске к %s (%s)", request.url.path, reason)
        if as_json:
            return JSONResponse({"error": "no_access"}, status_code=403)
        return templates.TemplateResponse(
            request, "no_access.html", {"super_only": True}, status_code=403,
        )

    def _event_missing(*, as_json: bool):
        if as_json:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return HTMLResponse(
            "<!doctype html><html lang=\"ru\"><body>"
            "<p>Такого события в сводке нет.</p>"
            "<p><a href=\"/compare\">К сравнению</a></p>"
            "</body></html>",
            status_code=404,
        )

    def _event_unavailable(exc: Exception, source, *, as_json: bool):
        logger.warning(
            "супердашборд: событие %r (%s) недоступно: %s",
            source.code, source.db_path, type(exc).__name__,
        )
        if as_json:
            return JSONResponse({"error": "unavailable"}, status_code=503)
        return HTMLResponse(
            "<!doctype html><html lang=\"ru\"><body>"
            f"<p>{_describe_open_error(exc)}</p>"
            "<p><a href=\"/compare\">К сравнению</a></p>"
            "</body></html>",
            status_code=200,
        )

    def _open_event(request: Request, event: str, *, as_json: bool):
        denied = _event_denied(request, as_json=as_json)
        if denied is not None:
            return None, denied
        source = _registry_source(cfg, event)
        if source is None:
            return None, _event_missing(as_json=as_json)
        return source, None

    def _html_event(request, event, template, build, *, city, season):
        if not (event or "").strip():
            return RedirectResponse(url="/compare", status_code=302)
        source, early = _open_event(request, event.strip(), as_json=False)
        if early is not None:
            return early
        viewer = {"telegram_id": None, "bound_city": None}
        try:
            with read_conn(source.db_path) as conn:
                scope = queries.Scope(city=city or None, season=season or None)
                context = build(conn, scope, viewer, source)
        except (sqlite3.Error, OSError) as exc:
            return _event_unavailable(exc, source, as_json=False)
        if os.path.abspath(source.db_path) != os.path.abspath(cfg.db_path):
            context["event_logo_url"] = None
            context["favicon_url"] = None
        return templates.TemplateResponse(request, template, context)

    def _data_event(request, event, build, *, city, season, csv_part=None):
        if not (event or "").strip():
            return JSONResponse({"error": "not_found"}, status_code=404)
        source, early = _open_event(request, event.strip(), as_json=True)
        if early is not None:
            return early
        try:
            with read_conn(source.db_path) as conn:
                scope = queries.Scope(city=city or None, season=season or None)
                payload = build(conn, scope, source)
        except (sqlite3.Error, OSError) as exc:
            return _event_unavailable(exc, source, as_json=True)
        if csv_part is None:
            return payload
        data, filename = payload
        ascii_name = "feedback-answers.csv" if csv_part == "answers" else "feedback.csv"
        return Response(
            data,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": (
                    f"attachment; filename=\"{ascii_name}\"; "
                    f"filename*=UTF-8''{quote(filename)}"
                ),
                "Cache-Control": "no-store",
            },
        )

    @app.get("/compare", response_class=HTMLResponse)
    def compare_page(
        request: Request,
        events: Optional[str] = None,
        axis: str = "day_n",
        seasons: Optional[str] = None,
    ):
        # Phase 26.1-02 (SD-08): на стеке одного события экрана нет вовсе — не редирект на
        # `/` (тот не намекает, что где-то есть сводка), а честный 404.
        if not multi_mode(cfg.events):
            raise HTTPException(404)

        # Периметр — ТОЛЬКО подписанный токен Access + список e-mail (owner_decision_260906):
        # сессия Telegram, has_stats, resolve_capabilities, notify_access_request здесь не
        # участвуют вовсе.
        email, reason = require_superadmin_email(request, cfg)
        if reason != "ok":
            logger.warning("супердашборд: отказ в допуске к /compare (%s)", reason)
            return templates.TemplateResponse(
                request,
                "no_access.html",
                {"super_only": True},
                status_code=403,
            )

        known_codes = {event.code for event in cfg.events}

        selected_codes = None
        if events:
            requested = [code.strip() for code in events.split(",") if code.strip()]
            filtered = [code for code in requested if code in known_codes]
            if len(filtered) >= 2:
                selected_codes = filtered
            # < 2 известных кодов после фильтра — берутся все события реестра (selected_codes
            # остаётся None, build_compare_context(codes=None) сам берёт cfg.events).

        if axis not in _COMPARE_AXES:
            axis = "day_n"

        selected_seasons: dict[str, str] = {}
        if seasons:
            for pair in seasons.split(","):
                pair = pair.strip()
                if not pair or ":" not in pair:
                    continue
                code, _, season_value = pair.partition(":")
                code = code.strip()
                season_value = season_value.strip()
                # Сам сезон здесь НЕ валидируется (build_compare_context откатывается к
                # текущему сезону события при мусоре) — только код должен быть известным.
                if code in known_codes and season_value:
                    selected_seasons[code] = season_value

        context = build_compare_context(cfg, codes=selected_codes, axis=axis, seasons=selected_seasons)
        # `context` может быть тем же объектом из TTL-кэша (compare.py: «считать
        # неизменяемым») — не мутировать его, собрать новый словарь для шаблона.
        page_context = {
            **context,
            "viewer_email": email,
            "axis": axis,
            "selected_codes": [e["code"] for e in context["events"]],
            "selected_seasons": selected_seasons,
        }
        return templates.TemplateResponse(request, "compare.html", page_context)

    @app.get("/", response_class=HTMLResponse)
    def dashboard_page(
        request: Request,
        city: Optional[str] = None,
        season: Optional[str] = None,
        who: Optional[str] = None,
        event: Optional[str] = None,
    ):
        # Phase 26.1-02 (SD-08): на хосте супердашборда Telegram-вход не работает и не должен
        # (домен за ботом не закреплён) — показывать заведомо нерабочий /login хуже, чем
        # редирект на /compare. Одиночный реестр (multi_mode ложно) этот маршрут НЕ трогает.
        # С ?event= после той же почты, что у /compare, открывается страница этого события.
        if multi_mode(cfg.events):
            return _html_event(
                request, event, "dashboard.html",
                lambda conn, scope, viewer, source: build_page_context(
                    conn, cfg, scope, viewer, cuts_approved=(who == "approved"),
                    event_code=source.code,
                ),
                city=city, season=season,
            )

        telegram_id = request.session.get("telegram_id")
        if telegram_id is None:
            return RedirectResponse(url="/login", status_code=302)

        with read_conn(cfg.db_path) as conn:
            # D-09: пересверка права на КАЖДЫЙ запрос, без кэша — снятое в боте право
            # закрывает доступ уже на следующем открытии страницы, без перелогина.
            if not has_stats(conn, telegram_id, cfg.admin_ids):
                notify_access_request(
                    cfg,
                    telegram_id=telegram_id,
                    username=request.session.get("username"),
                    first_name=request.session.get("first_name"),
                )
                return templates.TemplateResponse(
                    request,
                    "no_access.html",
                    {"bot_username": cfg.bot_username},
                    status_code=403,
                )

            # D-13: сезон резолвится отдельно от города — viewer_scope закрывает только
            # городскую ось (D-10), season из query подставляется поверх её результата.
            scope = replace(viewer_scope(conn, telegram_id, cfg.admin_ids, city), season=season)
            # D-10: привязка к городу — источник правды для «свитчер показывать или нет»,
            # а НЕ просто scope.city (тот совпадает со своим городом и у привязанного, и у
            # свободного зрителя, выбравшего конкретный город из списка).
            viewer = {
                "telegram_id": telegram_id,
                "bound_city": staff_city(conn, telegram_id),
            }
            # `who` — белый список: только "approved" включает фильтр, остальное = все заявки.
            context = build_page_context(conn, cfg, scope, viewer, cuts_approved=(who == "approved"))

        return templates.TemplateResponse(request, "dashboard.html", context)

    @app.get("/chat", response_class=HTMLResponse)
    def chat_page(
        request: Request,
        city: Optional[str] = None,
        season: Optional[str] = None,
        period: Optional[str] = None,
        reg: Optional[str] = None,
        chat: Optional[str] = None,
        event: Optional[str] = None,
    ):
        """Квик 260914-rgr (RGR-01..07): периметр — КОПИЯ маршрута `/` строка в строку
        (редирект супердашборда, сессия/логин, пересверка `stats` на каждый запрос,
        `viewer_scope`+`season`). Выгрузок/CSV нет (D-10 задачи — ПД за периметром, тот же
        D-17, что у остального дашборда)."""
        if multi_mode(cfg.events):
            return _html_event(
                request, event, "chat.html",
                lambda conn, scope, viewer, source: build_chat_context(
                    conn, cfg, scope, viewer, period=period, reg=reg, chat=chat,
                    event_code=source.code,
                ),
                city=city, season=season,
            )

        telegram_id = request.session.get("telegram_id")
        if telegram_id is None:
            return RedirectResponse(url="/login", status_code=302)

        with read_conn(cfg.db_path) as conn:
            if not has_stats(conn, telegram_id, cfg.admin_ids):
                notify_access_request(
                    cfg,
                    telegram_id=telegram_id,
                    username=request.session.get("username"),
                    first_name=request.session.get("first_name"),
                )
                return templates.TemplateResponse(
                    request,
                    "no_access.html",
                    {"bot_username": cfg.bot_username},
                    status_code=403,
                )

            scope = replace(viewer_scope(conn, telegram_id, cfg.admin_ids, city), season=season)
            viewer = {
                "telegram_id": telegram_id,
                "bound_city": staff_city(conn, telegram_id),
            }
            context = build_chat_context(conn, cfg, scope, viewer, period=period, reg=reg, chat=chat)

        return templates.TemplateResponse(request, "chat.html", context)

    @app.get("/forum", response_class=HTMLResponse)
    def forum_page(
        request: Request,
        city: Optional[str] = None,
        season: Optional[str] = None,
        arrival_day: Optional[str] = None,
        event: Optional[str] = None,
    ):
        """Задача 25.09: периметр — копия `/` (редирект супердашборда, сессия/логин,
        пересверка `stats` на каждый запрос, `viewer_scope`+`season`), тот же приём, что уже
        применён в `/chat`."""
        if multi_mode(cfg.events):
            return _html_event(
                request, event, "forum.html",
                lambda conn, scope, viewer, source: build_forum_context(
                    conn, cfg, scope, viewer, arrival_day=arrival_day, event_code=source.code,
                ),
                city=city, season=season,
            )

        telegram_id = request.session.get("telegram_id")
        if telegram_id is None:
            return RedirectResponse(url="/login", status_code=302)

        with read_conn(cfg.db_path) as conn:
            if not has_stats(conn, telegram_id, cfg.admin_ids):
                notify_access_request(
                    cfg,
                    telegram_id=telegram_id,
                    username=request.session.get("username"),
                    first_name=request.session.get("first_name"),
                )
                return templates.TemplateResponse(
                    request,
                    "no_access.html",
                    {"bot_username": cfg.bot_username},
                    status_code=403,
                )

            scope = replace(viewer_scope(conn, telegram_id, cfg.admin_ids, city), season=season)
            viewer = {
                "telegram_id": telegram_id,
                "bound_city": staff_city(conn, telegram_id),
            }
            context = build_forum_context(conn, cfg, scope, viewer, arrival_day=arrival_day)

        return templates.TemplateResponse(request, "forum.html", context)

    @app.get("/sources", response_class=HTMLResponse)
    def sources_page(
        request: Request,
        city: Optional[str] = None,
        season: Optional[str] = None,
        event: Optional[str] = None,
    ):
        """Конструктор «Источники по дням»: периметр — копия `/` (редирект супердашборда,
        сессия/логин, пересверка `stats` на каждый запрос, `viewer_scope`+`season`), как у
        `/chat` и `/forum`. Отдельного маршрута выгрузки нет (D-17): CSV — `data:`-ссылка
        прямо на странице, из тех же агрегатов."""
        if multi_mode(cfg.events):
            return _html_event(
                request, event, "sources.html",
                lambda conn, scope, viewer, source: build_sources_context(
                    conn, cfg, scope, viewer,
                    sources_daily.SourcesQuery.from_params(request.query_params),
                    event_code=source.code,
                ),
                city=city, season=season,
            )

        telegram_id = request.session.get("telegram_id")
        if telegram_id is None:
            return RedirectResponse(url="/login", status_code=302)

        with read_conn(cfg.db_path) as conn:
            if not has_stats(conn, telegram_id, cfg.admin_ids):
                notify_access_request(
                    cfg,
                    telegram_id=telegram_id,
                    username=request.session.get("username"),
                    first_name=request.session.get("first_name"),
                )
                return templates.TemplateResponse(
                    request,
                    "no_access.html",
                    {"bot_username": cfg.bot_username},
                    status_code=403,
                )

            scope = replace(viewer_scope(conn, telegram_id, cfg.admin_ids, city), season=season)
            viewer = {
                "telegram_id": telegram_id,
                "bound_city": staff_city(conn, telegram_id),
            }
            q = sources_daily.SourcesQuery.from_params(request.query_params)
            context = build_sources_context(conn, cfg, scope, viewer, q)

        return templates.TemplateResponse(request, "sources.html", context)

    def _product_response(request, conn, *, telegram_id: int, registry_event: str | None, db_path: str):
        try:
            page = open_product(
                conn,
                telegram_id=telegram_id,
                admin_ids=cfg.admin_ids,
                role=request.query_params.get("role"),
                city=request.query_params.get("city"),
                season=request.query_params.get("season"),
                start=request.query_params.get("start"),
                end=request.query_params.get("end"),
                registry_event=registry_event,
            )
        except ProductDenied:
            return templates.TemplateResponse(
                request, "no_access.html", {"bot_username": cfg.bot_username}, status_code=403,
            )
        except ProductQueryError:
            return HTMLResponse(
                "<!doctype html><html lang=\"ru\"><body><p>Период или роль указаны неверно.</p></body></html>",
                status_code=400,
            )
        context = template_context(
            page,
            queries.dashboard_flags(conn),
            events=tuple(item.code for item in cfg.events) if registry_event else (),
            params=request.query_params,
        )
        context["event_logo_url"] = _event_logo_url(conn)
        context["favicon_url"] = _favicon_url(conn)
        if os.path.abspath(db_path) != os.path.abspath(cfg.db_path):
            context["event_logo_url"] = None
            context["favicon_url"] = None
        return templates.TemplateResponse(request, "product.html", context)

    @app.get("/product", response_class=HTMLResponse)
    def product_page(
        request: Request,
        event: Optional[str] = None,
    ):
        if multi_mode(cfg.events):
            if not (event or "").strip():
                return RedirectResponse(url="/compare", status_code=302)
            source, early = _open_event(request, event.strip(), as_json=False)
            if early is not None:
                return early
            telegram_id = request.session.get("telegram_id")
            if telegram_id is None:
                return RedirectResponse(url="/login?next=/compare", status_code=302)
            try:
                with read_conn(source.db_path) as conn:
                    if not has_stats(conn, telegram_id, cfg.admin_ids):
                        notify_access_request(
                            cfg,
                            telegram_id=telegram_id,
                            username=request.session.get("username"),
                            first_name=request.session.get("first_name"),
                        )
                        return templates.TemplateResponse(
                            request, "no_access.html", {"bot_username": cfg.bot_username}, status_code=403,
                        )
                    raw_city = request.query_params.get("city")
                    city_arg = None if raw_city is None or not raw_city.strip() else raw_city.strip()
                    try:
                        viewed = viewer_scope(conn, telegram_id, cfg.admin_ids, city_arg)
                    except PermissionError:
                        return templates.TemplateResponse(
                            request, "no_access.html", {"bot_username": cfg.bot_username}, status_code=403,
                        )
                    if city_arg and viewed.city not in (None, city_arg):
                        return templates.TemplateResponse(
                            request, "no_access.html", {"bot_username": cfg.bot_username}, status_code=403,
                        )
                    return _product_response(
                        request, conn, telegram_id=telegram_id, registry_event=source.code,
                        db_path=source.db_path,
                    )
            except (sqlite3.Error, OSError) as exc:
                return _event_unavailable(exc, source, as_json=False)

        telegram_id = request.session.get("telegram_id")
        if telegram_id is None:
            return RedirectResponse(url="/login", status_code=302)
        with read_conn(cfg.db_path) as conn:
            if not has_stats(conn, telegram_id, cfg.admin_ids):
                notify_access_request(
                    cfg,
                    telegram_id=telegram_id,
                    username=request.session.get("username"),
                    first_name=request.session.get("first_name"),
                )
                return templates.TemplateResponse(
                    request,
                    "no_access.html",
                    {"bot_username": cfg.bot_username},
                    status_code=403,
                )
            raw_city = request.query_params.get("city")
            city_arg = None if raw_city is None or not raw_city.strip() else raw_city.strip()
            try:
                viewed = viewer_scope(conn, telegram_id, cfg.admin_ids, city_arg)
            except PermissionError:
                return templates.TemplateResponse(
                    request, "no_access.html", {"bot_username": cfg.bot_username}, status_code=403,
                )
            if city_arg and viewed.city not in (None, city_arg):
                return templates.TemplateResponse(
                    request, "no_access.html", {"bot_username": cfg.bot_username}, status_code=403,
                )
            return _product_response(
                request, conn, telegram_id=telegram_id, registry_event=None, db_path=cfg.db_path,
            )

    def _feedback_selected(conn, scope, raw: str | None) -> str:
        return queries.resolve_feedback_day(
            raw, queries.feedback_program_days(conn, scope),
            queries.msk_now().strftime("%Y-%m-%d"),
        )

    @app.get("/feedback", response_class=HTMLResponse)
    def feedback_page(
        request: Request,
        city: Optional[str] = None,
        season: Optional[str] = None,
        event: Optional[str] = None,
        day: Optional[str] = None,
    ):
        """Заполнение опросов и фидбека за выбранный день. Периметр — копия `/` (редирект
        супердашборда, сессия/логин, пересверка `stats` на каждый запрос)."""
        if multi_mode(cfg.events):
            return _html_event(
                request, event, "feedback.html",
                lambda conn, scope, viewer, source: build_feedback_context(
                    conn, cfg, scope, viewer, event_code=source.code, day=day,
                ),
                city=city, season=season,
            )

        telegram_id = request.session.get("telegram_id")
        if telegram_id is None:
            return RedirectResponse(url="/login", status_code=302)

        with read_conn(cfg.db_path) as conn:
            if not has_stats(conn, telegram_id, cfg.admin_ids):
                notify_access_request(
                    cfg,
                    telegram_id=telegram_id,
                    username=request.session.get("username"),
                    first_name=request.session.get("first_name"),
                )
                return templates.TemplateResponse(
                    request,
                    "no_access.html",
                    {"bot_username": cfg.bot_username},
                    status_code=403,
                )

            scope = replace(viewer_scope(conn, telegram_id, cfg.admin_ids, city), season=season)
            viewer = {
                "telegram_id": telegram_id,
                "bound_city": staff_city(conn, telegram_id),
            }
            context = build_feedback_context(conn, cfg, scope, viewer, day=day)

        return templates.TemplateResponse(request, "feedback.html", context)

    @app.get("/day", response_class=HTMLResponse)
    def day_page(
        request: Request,
        city: Optional[str] = None,
        season: Optional[str] = None,
        event: Optional[str] = None,
        day: Optional[str] = None,
    ):
        """Четыре уже посчитанных среза за выбранный день. Периметр — копия `/feedback`."""
        if multi_mode(cfg.events):
            return _html_event(
                request, event, "day.html",
                lambda conn, scope, viewer, source: day_result.build_day_context(
                    conn, cfg, scope, viewer, event_code=source.code, day=day,
                ),
                city=city, season=season,
            )

        telegram_id = request.session.get("telegram_id")
        if telegram_id is None:
            return RedirectResponse(url="/login", status_code=302)

        with read_conn(cfg.db_path) as conn:
            if not has_stats(conn, telegram_id, cfg.admin_ids):
                notify_access_request(
                    cfg,
                    telegram_id=telegram_id,
                    username=request.session.get("username"),
                    first_name=request.session.get("first_name"),
                )
                return templates.TemplateResponse(
                    request,
                    "no_access.html",
                    {"bot_username": cfg.bot_username},
                    status_code=403,
                )

            scope = replace(viewer_scope(conn, telegram_id, cfg.admin_ids, city), season=season)
            viewer = {
                "telegram_id": telegram_id,
                "bound_city": staff_city(conn, telegram_id),
            }
            context = day_result.build_day_context(conn, cfg, scope, viewer, day=day)

        return templates.TemplateResponse(request, "day.html", context)

    @app.get("/feedback.json")
    def feedback_json(
        request: Request,
        city: Optional[str] = None,
        season: Optional[str] = None,
        event: Optional[str] = None,
        day: Optional[str] = None,
    ):
        """Тот же агрегат, что HTML-страница — для polling без перезагрузки."""
        if multi_mode(cfg.events):
            return _data_event(
                request, event,
                lambda conn, scope, source: _feedback_payload(
                    conn, cfg, scope, _feedback_selected(conn, scope, day),
                ),
                city=city, season=season,
            )

        telegram_id = request.session.get("telegram_id")
        if telegram_id is None:
            return JSONResponse({"error": "login"}, status_code=401)

        with read_conn(cfg.db_path) as conn:
            if not has_stats(conn, telegram_id, cfg.admin_ids):
                return JSONResponse({"error": "no_access"}, status_code=403)
            scope = replace(viewer_scope(conn, telegram_id, cfg.admin_ids, city), season=season)
            block = _feedback_payload(
                conn, cfg, scope, _feedback_selected(conn, scope, day),
            )
        return block

    @app.get("/feedback.csv")
    def feedback_csv(
        request: Request,
        city: Optional[str] = None,
        season: Optional[str] = None,
        part: Optional[str] = None,
        event: Optional[str] = None,
        day: Optional[str] = None,
    ):
        """Сводка форм или детализация ответов. Та же сессия, что у `/feedback`, не публичный
        `/export`. `part=answers` — распределение и открытые ответы без ФИО со страницы."""
        if multi_mode(cfg.events):
            kind = "answers" if (part or "") == "answers" else "summary"
            return _data_event(
                request, event,
                lambda conn, scope, source: queries.feedback_csv(
                    conn, scope, part=kind, day=_feedback_selected(conn, scope, day),
                ),
                city=city, season=season, csv_part=kind,
            )

        telegram_id = request.session.get("telegram_id")
        if telegram_id is None:
            return JSONResponse({"error": "login"}, status_code=401)

        kind = "answers" if (part or "") == "answers" else "summary"
        with read_conn(cfg.db_path) as conn:
            if not has_stats(conn, telegram_id, cfg.admin_ids):
                return JSONResponse({"error": "no_access"}, status_code=403)
            scope = replace(viewer_scope(conn, telegram_id, cfg.admin_ids, city), season=season)
            data, filename = queries.feedback_csv(
                conn, scope, part=kind, day=_feedback_selected(conn, scope, day),
            )
        ascii_name = "feedback-answers.csv" if kind == "answers" else "feedback.csv"
        return Response(
            data,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": (
                    f"attachment; filename=\"{ascii_name}\"; "
                    f"filename*=UTF-8''{quote(filename)}"
                ),
                "Cache-Control": "no-store",
            },
        )

    return app


def create_app(cfg: Optional[DashboardConfig] = None) -> FastAPI:
    """Фабрика для тестов (своя конфигурация/временная БД). Возвращает ASGI-приложение,
    самым внешним слоем которого является `ProxyHeadersMiddleware` (D-03) — без него
    заголовки `X-Forwarded-*` не могли бы прийти вообще ни от кого, а с флагом «доверять
    всем» дашборд слепо доверял бы подделанной схеме/адресу от кого угодно, кто дотянется
    до origin в обход туннеля.

    `fastapi_app` — ссылка на само FastAPI-приложение ПОД middleware, для тестов/интроспекции
    маршрутов (список путей и т.п.) — сам возврат этой функции больше не FastAPI-инстанс.
    """
    cfg = cfg or load_config()
    # dashboard.notify logs httpx errors whose text carries the Bot API URL with the token;
    # the dashboard has no logging setup of its own, so hook root/uvicorn/lastResort here.
    register_secret(cfg.bot_token)
    install_log_redaction()
    inner = _build_asgi_app(cfg)
    wrapped = ProxyHeadersMiddleware(inner, trusted_hosts=cfg.trusted_proxies)
    wrapped.fastapi_app = inner
    return wrapped  # type: ignore[return-value]


try:
    app = create_app()
except RuntimeError as exc:
    # Импорт модуля (напр. тестами, которые зовут create_app(cfg=...) явно со своей
    # временной конфигурацией) не должен падать из-за отсутствующего DASHBOARD_SESSION_SECRET
    # в окружении процесса — падать обязан только реальный запуск `uvicorn dashboard.main:app`
    # без .env, и тогда сообщение будет точно тем же (см. dashboard.config.load_config).
    logger.warning("dashboard.main: app не создан при импорте модуля (%s)", exc)
    app = None  # type: ignore[assignment]
