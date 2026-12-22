"""Phase 19 (расширено 19.1-02, D-03/D-04/D-07): оболочка и служебные маршруты — `/app`,
`/app/theme.css`, `/app/health`, `/app/api/me`.

`/app` — единственная Jinja-страница приложения (`templates/app.html`): шапка с названием
мероприятия и лого, контейнеры `#screen`/`#nav`, тексты экранов состояний из реестра в
data-атрибутах `<body>` (фронт-ядро читает их без отдельного запроса — экран «Откройте через
бота» нужен именно тогда, когда API недоступно без initData). При `miniapp_enabled = off`
тот же шаблон отдаёт человеку страницу-объяснение 503, а не JSON (гасящий middleware в
`miniapp.main` делает исключение для HTML-маршрута).

`/app/theme.css` — полный набор ручек активного пресета (акцент/вторичный/фон/шрифт
заголовков + осветлённая тёмная пара) из `web_theme.resolve_theme`/`theme_css_text` (D-03).
Отдельный маршрут вместо inline-`style` — чтобы CSP осталась без `'unsafe-inline'`. Значения
проверяются в `web_theme` дважды (при разрешении ручки и при сборке CSS), иначе молча
дефолт активного пресета (T-19-73/T-19.1-05: значение никогда не склеивается с разметкой;
fail-soft: опечатка менеджера не роняет приложение).

`/app/health` открыт и при `miniapp_enabled = off` (HEALTHCHECK контейнера). Читает
`PRAGMA user_version`: пока версия ниже `SCHEMA_READY_USER_VERSION`, файла БД нет или
чтение упало — 503 `{"status": "migrating"}`, не 500. Версия достаточна — 200
`{"status": "ok"}`.

`/app/api/me` — первый запрос фронта: кто я, какие разделы включены, оформление (пресет,
тон, ассеты).
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from dashboard.db import read_conn
from database.db import settings_snapshot
from domain.cities import get_setting_typed_for_city
from database.schema_ready import SCHEMA_READY_USER_VERSION
from domain.regform.labels import STATUS_LABELS
from domain.settings.schema import SETTINGS_SCHEMA

from services.i18n import i18n

import shared.web_theme as web_theme
from miniapp.deps import (
    SECTIONS, Principal, delegate_denial, form_access_denial, form_status_and_city, game_denial, principal,
    read_setting,
)
from miniapp.file_tokens import mint_file_token
from miniapp.routers.contacts import contacts_section_visible
from miniapp.routers.program import program_section_visible
from miniapp.routers.shop import shop_section_visible

logger = logging.getLogger(__name__)

router = APIRouter()

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = BASE_DIR / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# Квик 260922-wrg (задача 2, B-2): подпись статуса "returning" человеческая, НЕ код — но
# `reg_labels.STATUS_LABELS` её не несёт (её читают листы/purge/application_effects, там
# "returning" не статус БД, а производная form_status — второй смысл того же слова заводить
# нельзя, см. context квика). Локальная константа только для этого экрана.
_RETURNING_STATUS_LABEL = "Нужна новая анкета"

# Тексты экранов состояний: имя в контексте шаблона -> ключ реестра.
STATE_TEXT_KEYS = {
    "open_in_bot": "miniapp_open_in_bot_text",
    "login_button": "miniapp_login_button",
    "login_hint": "miniapp_login_hint",
    "session_expired": "miniapp_session_expired_text",
    "no_access": "miniapp_no_access_text",
    "disabled": "miniapp_disabled_text",
}

# Phase 23 план 05 (D-25, зеркало STATE_TEXT_KEYS/section_labels): подписи экрана «📋 Заявки»,
# которых НЕТ в ответе `GET /app/api/applications/next` (тот отдаёт только то, что зависит от
# карточки/фильтра — `filters.chips`/`reject_templates`/`empty_text`). Читаются один раз при
# рендере оболочки — тот же приём, что `section_labels`/`STATE_TEXT_KEYS`. Task 2 — подписи
# карточки; Task 3 — шторка отказа/тост отмены/«Принять всех».
APPLICATIONS_TEXT_KEYS = {
    "filters_label": "miniapp_applications_filters_label",
    "reset_filters": "miniapp_applications_reset_filters",
    "resume_heading": "miniapp_applications_resume_heading",
    "resume_unavailable": "miniapp_applications_resume_unavailable",
    "previous_button": "miniapp_applications_previous_button",
    "show_all": "miniapp_applications_show_all",
    # Quick 260904-kk6 (D17): подпись той же кнопки в раскрытом состоянии.
    "hide_all": "miniapp_applications_hide_all",
    "approve_button": "miniapp_applications_approve_button",
    "reject_button": "miniapp_applications_reject_button",
    "next_button": "miniapp_applications_next_button",
    "restart_button": "miniapp_applications_restart_button",
    "resume_open": "miniapp_applications_resume_open",
    # Приёмка 17.09 (п.2): развилка резюме R2b — ссылка вместо файла, своя подпись кнопки.
    "resume_open_link": "miniapp_applications_resume_open_link",
    "resume_none": "miniapp_applications_resume_none",
    "history_label": "miniapp_applications_history_label",
    "undo_button": "miniapp_applications_undo_button",
    "approved_toast": "miniapp_applications_approved_toast",
    "rejected_toast": "miniapp_applications_rejected_toast",
    "undone_toast": "miniapp_applications_undone_toast",
    "undo_too_late": "miniapp_applications_undo_too_late",
    "approve_all_confirm": "miniapp_applications_approve_all_confirm",
    "approve_all_button": "miniapp_applications_approve_all_button",
    "reject_no_reason": "miniapp_applications_reject_no_reason",
    "reject_own_reason": "miniapp_applications_reject_own_reason",
    "reject_cancel": "miniapp_applications_reject_cancel",
    # Phase 30 (30-05, задача 1, решение владельца №5): placeholder поля причины — «это увидит
    # делегат», та же подсказка звучит в чате бота (handlers/applications/admin_moderation.py).
    "reject_hint": "miniapp_applications_reject_hint_text",
}

# Phase 30 (30-05, задача 1, A2-07): тексты обзора перед отправкой и поповера настроек в
# шапке анкеты — оба экрана строит `screens/form.js` (планы 30-05 задачи 2/4), но ни в одном
# ответе `/app/api/reg/draft`/`hub/status` эти подписи не приходят (они не зависят от текущего
# состояния анкеты/делегата, статичные). Тот же приём, что `APPLICATIONS_TEXT_KEYS` — своя
# JSON-карта в `data-form-v2-texts`, не смешиваем со `SCREEN_TEXT_KEYS` (та — общие фоллбэки
# для ЛЮБОГО экрана, эта — специфичные подписи двух конкретных). Тексты самого экрана статуса
# (`#/status`) сюда НЕ входят — они приходят через `/app/api/hub/status` (уже резолюция города
# + прогон `i18n.tr`, план 30-05 задача 3), второй копии не заводим.
FORM_V2_TEXT_KEYS = {
    # Обзор перед отправкой (30-UI-SPEC.md § «Обзор перед отправкой»).
    "review_eyebrow": "reg_review_eyebrow_text",
    "review_title": "reg_review_title_text",
    "review_summary": "reg_review_summary_text",
    "review_group_about": "reg_review_group_about_text",
    "review_group_study": "reg_review_group_study_text",
    "review_group_event": "reg_review_group_event_text",
    "review_skipped_prefix": "reg_review_skipped_prefix_text",
    "review_fill_action": "reg_review_fill_action_text",
    "review_submit_button": "reg_review_submit_button_text",
    # Настройки в шапке анкеты (30-UI-SPEC.md § «Настройки в шапке анкеты»).
    "header_settings_theme_label": "reg_header_settings_theme_label_text",
    "header_settings_theme_auto": "reg_header_settings_theme_auto_text",
    "header_settings_theme_dark": "reg_header_settings_theme_dark_text",
    "header_settings_theme_light": "reg_header_settings_theme_light_text",
    "header_settings_lang_label": "reg_header_settings_lang_label_text",
    "header_settings_haptics_label": "reg_header_settings_haptics_label_text",
    "header_settings_haptics_on": "reg_header_settings_haptics_on_text",
    "header_settings_haptics_off": "reg_header_settings_haptics_off_text",
    "header_settings_scope_note": "reg_header_settings_scope_note_text",
    # Phase 30 (30-07, задача 1, A2-08): экран менеджера «Анкета мероприятия»
    # (screens/settings.js, раздел «form») — подписи/пояснения девяти тумблеров + пять
    # текстов самого экрана, дословно из 30-UI-SPEC.md. Кодовых имён настроек
    # (`reg_form_chips` и т.п.) в разметке экрана нет — только эти готовые подписи.
    "mgr_master_label": "reg_form_v2_master_label_text",
    "mgr_master_hint": "reg_form_v2_master_hint_text",
    "mgr_chips_label": "reg_form_chips_label_text",
    "mgr_chips_hint": "reg_form_chips_hint_text",
    "mgr_lookup_search_label": "reg_form_lookup_search_label_text",
    "mgr_lookup_search_hint": "reg_form_lookup_search_hint_text",
    "mgr_edu_card_label": "reg_form_edu_card_label_text",
    "mgr_edu_card_hint": "reg_form_edu_card_hint_text",
    "mgr_repeatable_label": "reg_form_repeatable_label_text",
    "mgr_repeatable_hint": "reg_form_repeatable_hint_text",
    "mgr_limit_counter_label": "reg_form_limit_counter_label_text",
    "mgr_limit_counter_hint": "reg_form_limit_counter_hint_text",
    "mgr_status_screen_label": "reg_form_status_screen_label_text",
    "mgr_status_screen_hint": "reg_form_status_screen_hint_text",
    "mgr_header_settings_label": "reg_form_header_settings_label_text",
    "mgr_header_settings_hint": "reg_form_header_settings_hint_text",
    "mgr_haptics_label": "reg_form_haptics_label_text",
    "mgr_haptics_hint": "reg_form_haptics_hint_text",
    "mgr_title": "reg_form_manager_title_text",
    "mgr_subtitle": "reg_form_manager_subtitle_text",
    "mgr_included_eyebrow": "reg_form_manager_included_eyebrow_text",
    "mgr_degrade_note": "reg_form_manager_degrade_note_text",
    "mgr_preview_button": "reg_form_manager_preview_button_text",
}

# Задача «Mini App на английском»: подмножество FORM_V2_TEXT_KEYS, которое видит ДЕЛЕГАТ
# (обзор перед отправкой + поповер настроек в шапке мастера) — `mgr_*` это подписи ОТДЕЛЬНОГО
# экрана менеджера «Анкета мероприятия» (screens/settings.js), делегат их не видит никогда.
# `/app/api/me` переводит и отдаёт ТОЛЬКО этот срез (см. `me()` ниже) — `data-form-v2-texts`
# в шапке HTML остаётся русским байт-в-байт (сервер не знает языка на рендере оболочки, нет
# initData — фрагмент `#tgWebAppData=…` браузер не пересылает), JS перезаписывает атрибут
# переведённой версией из `/api/me` ДО первого чтения кеша (`app.js::start`).
_FORM_V2_DELEGATE_KEYS = tuple(k for k in FORM_V2_TEXT_KEYS if not k.startswith("mgr_"))

# Quick 260911-5ij (W2, Пилар 6 + гейт сдачи): тексты состояний, нужные ИМЕННО тогда, когда
# API недоступно (отказ первичной загрузки экрана) или до первого запроса решают, рисовать ли
# форму (гейт `submit.js` по `task.can_submit`) — тот же приём JSON-атрибута оболочки, что
# `APPLICATIONS_TEXT_KEYS` -> `data-applications-texts`.
SCREEN_TEXT_KEYS = {
    "load_error": "miniapp_load_error_text",
    "retry": "miniapp_retry_button",
    "submit_pending": "miniapp_submit_pending_text",
    "submit_approved": "miniapp_submit_approved_text",
    "submit_limit": "miniapp_submit_limit_text",
    # Квик 12.09 (UI-аудит, пункт 3): обрыв сети на любом шаге анкеты — общий фоллбэк вместо
    # пустой плашки (12 мест в screens/form.js звали errorText(err, "")).
    "network_error": "miniapp_network_error_text",
    # Приёмка 10.10: «N операций» на главной (делегат и менеджер) — склонение по числу.
    "coins_ops_count": "miniapp_coins_ops_count_text",
}

# Хром делегатских экранов. Не настройки и не SCREEN_TEXT_KEYS (тест держит ровно 7 ключей).
# Английский — ручной словарь по хешу строки, не UI_EN.
CHROME_RU = {
    "nav_more": "Ещё",
    "nav_more_sheet": "Ещё разделы",
    "loading": "Загрузка…",
    "open_error": "Не получилось открыть экран. Попробуйте ещё раз.",
    "server_down": "Сервер не ответил — попробуйте позже",
    "open_in_telegram": "Открыть в Телеграме",
    "close": "Закрыть",
    "home": "На главную",
    "state_open_in_bot": "Откройте через бота",
    "state_expired": "Сессия истекла",
    "state_no_access": "Нет доступа",
    "state_disabled": "Приложение выключено",
    "state_missing": "Раздел пока недоступен",
    "missing_body": "Этот экран ещё не подключён. Всё то же самое есть в боте.",
    "denial_unregistered": "Сначала пройдите регистрацию в боте",
    "denial_section_off": "Организаторы пока не открыли программу",
    "denial_no_cap": "Раздел доступен сотрудникам с соответствующим правом",
    "past_heading": "Разделы откроются после новой анкеты. Обновите анкету, чтобы снова открыть задания, баллы и рейтинг.",
    "past_cta": "Обновить анкету",
    "history": "История",
    "refresh": "Обновить",
    "show_more": "Показать ещё ({n})",
    "rank_of": "{rank}-й из {total}",
    "rank_ord": "{rank}-й",
    "not_ranked": "Ты пока не в рейтинге",
    "you_rank": "Ты {rank}-й",
    "leader": "Лидер рейтинга",
    "gap_lead": "ещё ",
    "gap_tail": " {unit} до {place}-го места",
    "tail": "ещё {n} участников",
    "attempt_of": "попытка {n} из {limit}",
    "attempt_n": "попытка {n}",
    "until_when": "до {when}",
    "overdue": "просрочено",
    "tasks_total": "Всего заданий: {n}",
    "no_place": "пока без места",
    "you_rank_low": "ты {rank}-й",
    "active_n": "{n} активных",
    "deadline_passed": "срок вышел",
    "profile_empty": "Анкета пока пустая.",
    "role_delegate": "Делегат",
    "role_manager": "Менеджер",
    "pending": "на проверке",
    "approved": "принято",
    "rejected": "отклонено",
}


def deep_link(bot_username: str | None) -> str:
    return f"https://t.me/{bot_username}?start=app" if bot_username else ""


# D-29: вычисляемые разделы — без чекбокса `miniapp_section_*` (видимость решает сервер в
# `/app/api/me`, см. `program_section_visible`), поэтому подпись вкладки живёт здесь, а не в
# реестре. В `SECTIONS` их нет: там только разделы со своим тумблером (`require_section`).
# «🛍 Магазин» — тоже вычисляемый: плитка есть, пока менеджер открыл витрину и на ней есть
# товары (`miniapp.routers.shop.shop_section_visible`, то же правило, что у кнопки в чате).
COMPUTED_SECTION_LABELS = {
    "program": "📅 Программа",
    "shop": "🛍 Магазин",
    "contacts": "📞 Контакты",
}


def section_labels() -> dict[str, str]:
    """Подписи вкладок навигации — из label чекбоксов реестра (0 хардкода в JS)."""
    labels = {s: SETTINGS_SCHEMA[f"miniapp_section_{s}"]["label"] for s in SECTIONS}
    labels.update(COMPUTED_SECTION_LABELS)
    return labels


# Кэш-бастинг статики (находка живой приёмки 19-10): вебвью Telegram хранит JS-модули по URL
# и не ревалидирует их эвристический срок — деплой не доезжал до открытых клиентов. Версия в
# самом ПУТИ меняет URL всех модулей разом (относительные import'ы внутри JS резолвятся под
# тем же префиксом), поэтому свежая сборка качается сразу. Версия = max(mtime) файлов статики,
# считается один раз на старте процесса; легаси-путь /app/static/ остаётся смонтированным.
_STATIC_ASSETS_DIR = Path(__file__).resolve().parent.parent / "static"


def _static_version() -> str:
    try:
        return str(max(int(f.stat().st_mtime) for f in _STATIC_ASSETS_DIR.rglob("*") if f.is_file()))
    except (ValueError, OSError):
        return "0"


STATIC_PREFIX = f"/app/static/v{_static_version()}"


def _analytics_enabled() -> bool:
    """Сеть сбора выключена, пока ключ явно не включён. Пустое значение — выкл."""
    raw = os.environ.get("PRODUCT_ANALYTICS_ENABLED", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _bundle_meta() -> tuple[str, str]:
    """Версия выпуска и код события. mtime статики (STATIC_PREFIX) сюда не входит."""
    version = os.environ.get("PRODUCT_UI_VERSION", "").strip() or "unknown"
    event = os.environ.get("PRODUCT_ANALYTICS_EVENT", "").strip() or "default"
    return version, event


def _shell_context(request: Request, conn) -> dict:
    cfg = request.app.state.cfg
    ui_version, analytics_event = _bundle_meta()
    return {
        "static_prefix": STATIC_PREFIX,
        "ui_version": ui_version,
        "analytics_event": analytics_event,
        "analytics_enabled": "on" if _analytics_enabled() else "off",
        "section_labels": json.dumps(section_labels(), ensure_ascii=False),
        "event_name": read_setting(conn, "event_name"),
        "header_youlead": (read_setting(conn, "miniapp_theme_preset") == "youlead" and (read_setting(conn, "event_name") or "").strip().casefold() == "youlead 27"),
        "bot_username": cfg.bot_username,
        "deep_link": deep_link(cfg.bot_username),
        "logo_file_id": read_setting(conn, "miniapp_logo"),
        "logo_dark_file_id": read_setting(conn, "miniapp_logo_dark"),
        # Quick 260915-4mw: уровень анимаций едет атрибутом <body>, не полем /app/api/me —
        # applyMotionTier() должен решить уровень ДО первой отрисовки экрана (gotcha 5).
        "motion_setting": read_setting(conn, "miniapp_motion") or "auto",
        "sections": [s for s in SECTIONS if read_setting(conn, f"miniapp_section_{s}") == "on"],
        "texts": {name: read_setting(conn, key) or "" for name, key in STATE_TEXT_KEYS.items()},
        "applications_texts": json.dumps(
            {name: read_setting(conn, key) or "" for name, key in APPLICATIONS_TEXT_KEYS.items()},
            ensure_ascii=False,
        ),
        "screen_texts": json.dumps(
            {name: read_setting(conn, key) or "" for name, key in SCREEN_TEXT_KEYS.items()},
            ensure_ascii=False,
        ),
        "form_v2_texts": json.dumps(
            {name: read_setting(conn, key) or "" for name, key in FORM_V2_TEXT_KEYS.items()},
            ensure_ascii=False,
        ),
    }


def render_disabled_page(request: Request) -> HTMLResponse:
    """503 для человека: оболочка без ядра с текстом `miniapp_disabled_text`.
    Зовётся гасящим middleware `miniapp.main` на HTML-маршруте."""
    cfg = request.app.state.cfg
    try:
        with read_conn(cfg.db_path) as conn:
            context = _shell_context(request, conn)
    except Exception:  # noqa: BLE001 — БД недоступна: дефолт реестра и пустая шапка
        ui_version, _ = _bundle_meta()
        context = {
            "static_prefix": STATIC_PREFIX,
            "ui_version": ui_version,
            "analytics_event": "", "analytics_enabled": "off",
            "event_name": None, "bot_username": None,
            "deep_link": None, "logo_file_id": None, "logo_dark_file_id": None, "sections": [],
            "motion_setting": "auto",
            "section_labels": "{}",
            "texts": {name: "" for name in STATE_TEXT_KEYS},
            "applications_texts": "{}",
            "screen_texts": "{}",
            "form_v2_texts": "{}",
        }
    if not ("session" in request.scope and request.session.get("telegram_id")):
        context.update(event_name=None, logo_file_id=None, logo_dark_file_id=None, header_youlead=False, sections=[])
    context["disabled_text"] = (
        context["texts"].get("disabled") or "Приложение временно недоступно."
    )
    return templates.TemplateResponse(request, "app.html", context, status_code=503)


@router.get("/app", response_class=HTMLResponse)
def shell(request: Request):
    cfg = request.app.state.cfg
    with read_conn(cfg.db_path) as conn:
        context = _shell_context(request, conn)
        app_off = read_setting(conn, "miniapp_enabled") != "on"
    # Выключенное приложение отдаёт оболочку и делегатам (кто открыл, станет ясно только из
    # JS по initData) — значит, без личности ничего о событии в ней быть не должно: ни
    # названия, ни разделов, ни логотипа. Персонал получает всё это из /app/api/me.
    if app_off and not ("session" in request.scope and request.session.get("telegram_id")):
        context.update(event_name=None, logo_file_id=None, logo_dark_file_id=None, header_youlead=False, sections=[])
    return templates.TemplateResponse(request, "app.html", context)


@router.get("/app/", include_in_schema=False)
def shell_trailing_slash(request: Request) -> RedirectResponse:
    """`/app/` (со слэшем) -> `/app`. Приложение живёт с `redirect_slashes=False` (иначе
    Starlette редиректил бы и API), поэтому слэш-вариант оболочки нужно объявить руками —
    без него человек, набравший адрес сам, получал JSON 404 (находка 3 приёмки 19-10).
    308 — постоянный редирект с сохранением метода; query переносится сервером, фрагмент
    `#tgWebAppData=…` браузер переносит на редиректе сам (сервер его не видит)."""
    target = "/app" + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(url=target, status_code=308)


@router.get("/app/theme.css")
def theme_css(request: Request) -> Response:
    cfg = request.app.state.cfg
    with read_conn(cfg.db_path) as conn:
        settings = {key: read_setting(conn, key) for key in web_theme.THEME_KEYS.values()}
    resolved = web_theme.resolve_theme(settings)
    body = web_theme.theme_css_text(resolved)
    return Response(body, media_type="text/css", headers={"Cache-Control": "no-cache"})


@router.get("/app/health")
def health(request: Request) -> JSONResponse:
    """200, когда PRAGMA user_version догнал миграции бота. Иначе 503, не 500."""
    db_path = request.app.state.cfg.db_path
    try:
        if not db_path or not Path(db_path).is_file():
            return JSONResponse({"status": "migrating"}, status_code=503)
        with read_conn(db_path) as conn:
            row = conn.execute("PRAGMA user_version").fetchone()
        version = int(row[0]) if row else 0
    except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
        logger.warning("miniapp health: не удалось прочитать user_version (%s)", exc)
        return JSONResponse({"status": "migrating"}, status_code=503)
    if version < SCHEMA_READY_USER_VERSION:
        return JSONResponse({"status": "migrating"}, status_code=503)
    return JSONResponse({"status": "ok"})


def delegate_chrome(lang: str, tr_map: dict) -> dict[str, str]:
    """Те же русские строки, что fallback в JS. `tr` для ru отдаёт тот же объект."""
    return {name: i18n.tr(text, lang, tr_map) for name, text in CHROME_RU.items()}


async def screen_texts_for_city(city: str | None, lang: str, tr_map: dict) -> dict[str, str]:
    async with settings_snapshot():
        return {
            name: await i18n.tr_setting_for_city(key, city, lang, tr_map) or ""
            for name, key in SCREEN_TEXT_KEYS.items()
        }


async def onboarding_texts_for_city(city: str | None, lang: str, tr_map: dict) -> dict[str, str]:
    return {
        name: await i18n.tr_setting_for_city(f"miniapp_{name}", city, lang, tr_map) or ""
        for name in ("onboarding_text", "onboarding_cta", "onboarding_hero",
                     "onboarding_steps_title", "onboarding_steps")
    }


async def delegate_form_texts(city: str | None, lang: str, tr_map: dict) -> dict[str, str]:
    async with settings_snapshot():
        return {
            name: await i18n.tr_setting_for_city(FORM_V2_TEXT_KEYS[name], city, lang, tr_map) or ""
            for name in _FORM_V2_DELEGATE_KEYS
        }


@router.get("/app/api/me")
async def me(request: Request, p: Principal = Depends(principal)) -> dict:
    cfg = request.app.state.cfg
    # Задача «Mini App на английском»: первый запрос, где сервер УЖЕ знает делегата (initData
    # разобран гейтом `principal`) — в отличие от `/app` (HTML-оболочка рендерится ДО того,
    # как JS вообще прочитал `Telegram.WebApp.initData`, серверу неоткуда взять язык). Здесь
    # догружаем переведённые версии текстов, которые оболочка отдала русскими в data-атрибутах
    # (`section_labels`/`screen_texts`/`form_v2_texts` ниже) — `app.js::start()` перезаписывает
    # эти атрибуты ДО первого чтения кеша `ui.js`, второй JS-рендер не нужен.
    lang, tr_map = await i18n.context(p.telegram_id)
    lang = lang if lang in ("ru", "en") else "ru"
    with read_conn(cfg.db_path) as conn:
        sections = {s: read_setting(conn, f"miniapp_section_{s}") == "on" for s in SECTIONS}
        # Сырой чекбокс монет — до маски делегации. Админ-монеты и короткий корень смотрят
        # на раздел, а не на гейт делегата. Делегату без moderate_game флаг не отдаём.
        manager_coins_available = sections["coins"] and "moderate_game" in p.caps
        accent = read_setting(conn, "miniapp_accent")
        event_name = read_setting(conn, "event_name")
        event_type = read_setting(conn, "event_type")
        logo_file_id = read_setting(conn, "miniapp_logo")
        is_delegate = delegate_denial(conn, p) is None
        if game_denial(conn, p) is not None:
            # Делегация вуза при выключенной геме: плитки заданий, монет и рейтинга не рисуем —
            # по тапу они отвечали бы 403.
            for game_section in ("tasks", "coins", "leaderboard"):
                sections[game_section] = False
        # D-24/D-08: сервер решает, «открывать ли приложение на анкете» — JS только исполняет.
        # form_access считается той же функцией, что и form_gate (T-21-34).
        status, event_city = form_status_and_city(conn, p.telegram_id)
        form_access = form_access_denial(conn, p) is None
        # Quick 260904-aup (UAT D11 + Q4): сервер решает, кому вообще показывать привет-экран
        # (тот же принцип, что form_first строкой выше) — сотрудник и делегат с уже поданной
        # анкетой видели его снова на новом устройстве/после очистки localStorage, потому что
        # клиент решал это сам (только по localStorage). Здесь ТОЛЬКО «кому положено» —
        # «показывали ли уже на этом устройстве» по-прежнему решает localStorage в hub.js.
        # Квик 260922-wrg (задача 2, B-2): "returning" -- туда же, куда "none"/"draft" --
        # возвращенец прошлого сезона ещё не подал анкету ТЕКУЩЕГО сезона, привет-экран и
        # "дом приложения — анкета" ему положены так же, как новичку/черновику.
        show_onboarding = not p.is_staff and status in ("none", "draft", "returning") and form_access
        theme_settings = {key: read_setting(conn, key) for key in web_theme.THEME_KEYS.values()}
        assets = {name: read_setting(conn, key) for name, key in web_theme.ASSET_KEYS.items()}
        section_labels_raw = section_labels()
    async with settings_snapshot():
        screen_texts = await screen_texts_for_city(event_city, lang, tr_map)
        manager_screen_texts = (
            await screen_texts_for_city(p.city, lang, tr_map)
            if p.is_staff and p.city != event_city else screen_texts
        )
        applications_texts = {
            name: await get_setting_typed_for_city(key, p.city) or ""
            for name, key in APPLICATIONS_TEXT_KEYS.items()
        } if "moderate_reg" in p.caps else {}
        form_v2_texts = await delegate_form_texts(event_city, lang, tr_map)
        onboarding = await onboarding_texts_for_city(event_city, lang, tr_map)
        dashboard_tile_label = await get_setting_typed_for_city("miniapp_tile_dashboard_label", p.city) or ""
    # D-29: раздел «📅 Программа» — вычисляемый флаг, без своего тумблера: виден, когда делегату
    # в чате видна кнопка программы (тот же гейт, что `GET /app/api/program`). Не делегату
    # (сотрудник без заявки, cookie) не считаем вовсе — visibleNav() его всё равно не покажет.
    sections["program"] = is_delegate and await program_section_visible(p)
    sections["contacts"] = is_delegate and await contacts_section_visible(p)
    # Магазин баллов: плитка — пока витрина открыта и на ней есть товары; монеты закрыты
    # (раздел выключен или делегация без геймы) — ручки витрины ответят 403, плитки нет.
    sections["shop"] = is_delegate and sections["coins"] and await shop_section_visible()
    from services.game.shop_point import shop_point_available

    shop_point = await shop_point_available(p.caps)
    resolved = web_theme.resolve_theme(theme_settings)
    # Переводы — ПОСЛЕ закрытия `with read_conn`: `i18n.tr()` не ходит в БД (чистая функция над
    # уже загруженной `tr_map`), второй раз соединение открывать незачем.
    section_labels_i18n = {name: i18n.tr(text, lang, tr_map) for name, text in section_labels_raw.items()}
    chrome = delegate_chrome(lang, tr_map)
    # Плитка «Дашборд» хаба менеджера: адрес виден только staff (is_staff — любое право),
    # и только когда деплой задал `DASHBOARD_PUBLIC_URL` (cfg.public_url) — тот же источник,
    # что у кнопки «🌐 Открыть дашборд» в боте (handlers/admin.py::_stats_keyboard_for).
    dashboard_url = cfg.public_url if (p.is_staff and cfg.public_url) else None
    return {
        "telegram_id": p.telegram_id,
        "via": p.via,
        "caps": sorted(p.caps),
        "workspace": p.workspace and p.is_staff,
        "city": p.city,
        "is_delegate": is_delegate,
        "is_staff": p.is_staff,
        "sections": sections,
        "manager_coins_available": manager_coins_available,
        "shop_point_available": shop_point,
        "accent": accent,
        "event_name": event_name,
        "event_type": event_type,
        "logo_file_id": logo_file_id,
        "bot_username": cfg.bot_username,
        # Quick 260910-w3j (IMG-02): токен принципала для чтения файлов — единственное место
        # выдачи, клиент подмешивает его во все ссылки на файлы (miniapp/static/js/ui.js::
        # fileUrl). Тег <img> не может послать заголовок initData, а куки во встроенном
        # браузере Телеграма нет — без токена картинки внутри приложения не грузятся.
        "file_token": mint_file_token(cfg.bot_token, p.telegram_id),
        # Анкета (gap closure фазы 21, D-24): статус заявки/черновика, доступ к экрану анкеты
        # и признак «дом приложения — анкета» (нет заявки или незаконченный черновик новой).
        # `not p.caps` (находка 21-13): менеджер без своей заявки (`caps` не пустой, строки
        # `users` нет — статус тоже "none") всегда попадает в хаб, а не на чужую для него
        # анкету; плитка «Анкета» остаётся видна через `form_access`.
        "form_status": status,
        "form_status_label": i18n.tr(
            _RETURNING_STATUS_LABEL if status == "returning" else STATUS_LABELS.get(status, ""),
            lang, tr_map,
        ),
        "form_access": form_access,
        # Квик 260922-wrg (B-2): "returning" -- туда же, куда "none"/"draft".
        "form_first": form_access and sections["form"] and status in ("none", "draft", "returning") and not p.caps,
        "show_onboarding": show_onboarding,
        # Оформление (D-03/D-04/D-08/D-15/D-16) — новые поля, старые выше НЕ переименованы.
        "theme_preset": resolved["preset"],
        "playful_tone": resolved["playful_tone"] == "on",
        # Хаб (план 19.1-04, D-09): бренд-паттерн hero (только motion "full" + разрешение
        # пресета/кастома) и тексты приветственного экрана — 0 хардкода в hub.js.
        "pattern_enabled": resolved["pattern_enabled"] == "on",
        **onboarding,
        "dashboard_url": dashboard_url,
        "dashboard_tile_label": dashboard_tile_label,
        # Задача «Mini App на английском»: переведённые версии оболочечных data-атрибутов —
        # `app.js::start()` перезаписывает `body.dataset.sectionLabels`/`screenTexts`/
        # `formV2Texts` этими значениями ДО первого чтения кеша `ui.js` (кеш ленивый,
        # заполняется первым же screenText()/formV2Text() внутри route()).
        "section_labels": section_labels_i18n,
        "chrome": chrome,
        "screen_texts": manager_screen_texts if p.is_staff and not is_delegate else screen_texts,
        **({"manager_screen_texts": manager_screen_texts} if p.is_staff and is_delegate else {}),
        **({"delegate_screen_texts": screen_texts} if p.is_staff and not is_delegate else {}),
        "applications_texts": applications_texts,
        "form_v2_texts": form_v2_texts,
        **assets,
    }
