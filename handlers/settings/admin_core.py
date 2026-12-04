"""Phase 13 (13-04, REFAC-01): shared aggregator-core helpers.

Genuinely cross-domain private helpers pulled out of `handlers/admin.py` so every seam module
(admin_gamification.py, admin_roles.py, and later admin plans) can import them without reaching
back into the god-file or recreating a circular import. No `Router` here, no `@router.*`
handler — this module is plumbing only, mirroring the `handlers/reg/reg_schema.py` pattern from
13-02.

Two clusters live here (.planning CONCERNS.md "Internal coupling inside handlers/admin.py"):
- `admin_keyboard_for` + its dependency chain (`build_admin_keyboard`, `_visible_menu_rows`,
  `_ADMIN_MENU_ROWS`) — called from nearly every domain (every handler that re-renders the main
  admin panel after an action).
- The city-scope cluster (`_admin_city_view`/`_admin_city_scope`/`_admin_city_label`/
  `_card_out_of_scope`/`_submission_out_of_scope` + their alert strings) — moderation
  (appr_*/rcpt_*, still in admin.py) and gamification review (grev_*, admin_gamification.py)
  both gate per-card/per-submission actions through it.
"""
import logging
from urllib.parse import urlsplit

from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo

from config import config
from database.db import get_user
from domain.cities import (
    admin_selected_city,
    city_label,
    city_scope,
    normalize_city,
    ALL_CITIES,
    ALL_CITIES_LABEL,
)
from handlers.access.admin_caps import required_capability, resolve_capabilities, _holds

logger = logging.getLogger(__name__)


# ROLE-01 (D-15): the ONE list of (text, callback_data) menu rows. Phase 20 (20-03,
# ADMIN-IA-01): this is NO LONGER the layout of the root panel — the root now renders the
# eight sections declared in `handlers/settings/admin_sections.py::SECTIONS`, and every row below is
# reachable through its own section. What this list still is, and why it must stay:
#   — the map «callback_data -> подпись операции» that `build_section_keyboard` reads its
#     button texts from (one operation cannot get two different labels on two screens);
#   — the input of `_visible_menu_rows`, the pure per-person right filter still used by
#     `/admin`'s auto-open decision (handlers/admin.py::cmd_admin_help, D-16).
# There is no second "button -> required right" map anywhere in this file (D-01/D-15
# invariant) — the required capability for each row is looked up straight from `ADMIN_CAPS`
# (via `required_capability`), the exact map `CapabilityMiddleware` enforces on the backend.
_ADMIN_MENU_ROWS: list[tuple[str, str]] = [
    ("📊 Статистика регистраций", "admin_stats"),
    ("🗓 Регистрации по месяцам", "admin_monthly_stats"),
    ("📈 Источники", "admin_source_stats"),
    ("🔗 Ссылки с метками", "admin_source_links"),  # маркетологу: метки + новая ссылка кнопкой
    ("📄 Экспорт CSV", "admin_export_csv"),
    ("🤝 Экспорт для партнёров", "admin_export_partner"),
    ("📝 Незавершённые → таблица", "admin_export_incomplete"),
    ("📋 Заявки", "admin_applications"),
    ("🧾 Чеки", "admin_receipts"),
    # Quick 260904-2cj: «🔒 Залипшие вопросы» поглощён журналом «❓ Вопросы делегатов» —
    # видит все три статуса, а не только «в работе». Старый callback `admin_stuck_questions`
    # жив как алиас (клавиатуры, живущие в чатах) — см. handlers/admin.py::show_stuck_questions.
    ("❓ Вопросы делегатов", "admin_questions"),
    # Quick 260906-8uq (FAQ-01..06): раздел ведения FAQ, рядом с журналом вопросов (кнопка
    # «❓ В FAQ» задачи 4 кладёт пункт из журнала прямо сюда).
    ("❓ Частые вопросы", "admin_faq"),
    ("📢 Рассылка", "admin_broadcast"),
    ("📊 Опросы", "admin_polls"),  # рядом с рассылками: та же аудитория, то же право
    ("🔄 Синхронизация таблицы", "admin_sync_sheet"),
    ("♻️ Пересобрать таблицу", "admin_rebuild_sheet"),
    # Phase 33 (delegate-card admin actions): «🔍 Сверить с БД» — тот же класс операции, что
    # соседние две строки выше (handlers/sheets/admin_sheet_reconcile.py).
    ("🔍 Сверить таблицу с базой", "admin_sheet_reconcile"),
    ("🧹 Убрать дубли из таблицы", "admin_dedupe_sheet"),
    ("⚙️ Настройки форума", "admin_settings"),
    ("📖 Справка по настройкам", "admin_settings_guide"),
    ("🏙 Города мероприятия", "admin_cities"),
    # Форум-ночь п.4 (расписание форума в боте — владелец отверг импорт из таблицы):
    # handlers/forum/admin_program.py.
    ("🗓 Программа форума", "admin_program"),
    ("🎯 Задания", "admin_game_tasks"),  # Phase 16 (16-03): same label as the delegate's section
    ("🎮 Проверка заданий", "admin_game_review"),
    ("🛍 Магазин баллов", "admin_shop"),
    ("🪙 Баллы вручную", "admin_coins_manual"),
    ("📜 Ручные начисления", "admin_coins_journal"),
    ("📥 Перенос баллов из таблицы", "admin_coins_transfer"),
    ("🔄 Таблица геймы", "admin_game_sync_sheet"),
    ("📊 Статистика геймы", "admin_game_stats"),
    # Экраны «🤝 Амбассадоры» — не операции: подпись у них в SECTIONS. Строка нужна,
    # чтобы /admin не считал меню пустым у держателя одного moderate_amb.
    ("🚪 Вход и лимит", "admin_amb_entry"),
    # Кандидаты в коротком меню используют то же право moderate_amb, что и в разделе.
    ("🙋 Кандидаты и команда", "admin_amb_candidates"),
    # Phase 12 (FORUM-CHECKIN.md): раздел «✅ Отметки на форуме» — счётчик пришедших +
    # загрузка выгрузки офлайн-сканера (handlers/forum/admin_checkin.py).
    ("✅ Отметки на форуме", "admin_checkin"),
    # Форум-ночь п.8 (идея №19, SOS): «🆘 SOS» (handlers/forum/admin_sos.py) — эта строка была
    # заведена в `admin_sections.SECTIONS` (раздел «apps»), но забыта здесь: без записи в
    # ЭТОМ списке `build_section_keyboard` не находит подпись для "admin_sos" и молча
    # выбрасывает строку (лог-warning «строка без подписи»), хотя капа `moderate_reg` у
    # строки в SECTIONS верная — сирота была видна только в логе, не в панели.
    ("🆘 SOS", "admin_sos"),
    # D-36 (24.09, аудит форумных тумблеров): «🎪 Форум: функции» — единый статус-экран всех
    # форумных тумблеров (handlers/forum/admin_forum_functions.py).
    ("🎪 Форум: функции", "admin_forum_functions"),
    # Идея №20 бэклога чек-ина: «🧳 Нашли вещь» (handlers/forum/admin_lost_found.py) — капа
    # `checkin`, та же видимость, что у «✅ Отметки на форуме» выше: волонтёр без единого
    # другого права всё равно видит раздел «apps» не пустым.
    ("🧳 Нашли вещь", "lost_found_new"),
]


def _visible_menu_rows(caps: set) -> list[tuple[str, str]]:
    """Pure, synchronous, no I/O (docs/CONVENTIONS.md `_private`-helper idiom) — the unit-testable
    half of D-15's "menu built from this person's rights". `caps` must already be resolved
    (the SQLite read happens once, in `build_admin_keyboard`, not per-row here). Hiding a row
    the caller can't reach is convenience only — `CapabilityMiddleware` (handlers/access/admin_caps.py)
    is what actually enforces access on every callback, independently of what this function
    returns (D-15 requires "AND", never "OR")."""
    rows = []
    for text, callback_data in _ADMIN_MENU_ROWS:
        cap = required_capability(callback_data=callback_data)
        if cap is None:
            continue  # deny-by-default (D-02): an unmapped row is never shown either
        if _holds(caps, cap):  # "*" = любое право, кортеж = «любое из», иначе ровно это право
            rows.append((text, callback_data))
    return rows


# Операции короткого корня. Подписи и права — только из `_visible_menu_rows`
# (тот же `_ADMIN_MENU_ROWS` + `ADMIN_CAPS`). Порядок — рабочие экраны смены, не разделы.
_OPS_SHORTLIST: tuple[str, ...] = (
    "admin_checkin",
    "admin_applications",
    "admin_game_review",
    "admin_shop",
    "admin_amb_candidates",
    "admin_sos",
    "lost_found_new",
    "admin_source_links",
    "admin_broadcast",
    "admin_polls",
    "admin_questions",
    "admin_receipts",
    "admin_stats",
)


def _public_app_base() -> str | None:
    """Публичный https-адрес приложения или None. Пустая строка, не-URL и ошибка `rstrip` — None."""
    try:
        raw = config.DASHBOARD_PUBLIC_URL
        if not isinstance(raw, str):
            return None
        url = raw.rstrip("/ \t\r\n").lstrip()
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment:
            return None
        return url
    except Exception:
        logger.error("public app url unusable")
        return None


def https_compact_staff(caps: set) -> bool:
    """Короткий корень: персонал приложения и рабочий https. Кнопка WebApp для этого не нужна."""
    from services.access.miniapp_access import is_app_staff

    return bool(is_app_staff(caps) and _public_app_base())


def manager_app_button(caps: set) -> InlineKeyboardButton | None:
    from services.access.miniapp_access import is_app_staff

    if not is_app_staff(caps):
        return None
    base = _public_app_base()
    if not base:
        return None
    if "settings" in caps:
        label, path = "Настройки", "/app?open=settings"
    elif "moderate_game" in caps:
        label, path = "🎮 Геймификация", "/app/#/coins-shop"
    else:
        # При запуске без права settings хаб откроет доступный рабочий режим.
        label, path = "📱 Кабинет менеджера", "/app?open=settings"
    return InlineKeyboardButton(text=label, web_app=WebAppInfo(url=base + path))


async def _game_webapp_has_work(caps: set) -> bool:
    """Игровой WebApp есть, только если открыт экран геймы или стойка магазина.
    «📊 Статистика» считается при праве `stats`."""
    from domain.settings.schema import get_setting_typed
    from services.game.shop_point import shop_point_available

    if "moderate_game" not in caps:
        return False
    for section in ("admin_tasks", "review", "coins"):
        if await get_setting_typed(f"miniapp_section_{section}") == "on":
            return True
    if "stats" in caps and await get_setting_typed("miniapp_section_stats") == "on":
        return True
    return await shop_point_available(caps)


async def compact_work_button(caps: set) -> InlineKeyboardButton | None:
    """Кнопка приложения на коротком корне. Игровой WebApp без экранов и без стойки не рисуем."""
    button = manager_app_button(caps)
    if button is None:
        return None
    if "settings" not in caps and "moderate_game" in caps and not await _game_webapp_has_work(caps):
        return None
    return button


READY_CALLBACK = "ready_list"  # экран «✅ Готовность к форуму» (handlers/settings/admin_readiness.py)


async def _ops_shortlist_rows(
    user_id: int, caps: set, app: InlineKeyboardButton | None,
) -> list[list[InlineKeyboardButton]]:
    """Кнопки смены: только те callback из короткого списка, которые этот человек и так видит.

    Магазин открывает `shp_work` (то же право, что `admin_shop`). Кандидаты амбассадоров
    скрыты, если отбор выключен в городе шапки.
    """
    from handlers.amb.amb_panel import header_city
    from services.amb.amb_status import selection_enabled

    visible = {callback: text for text, callback in _visible_menu_rows(caps)}
    hide_candidates = (
        "admin_amb_candidates" in visible and not await selection_enabled(await header_city(user_id))
    )
    rows: list[list[InlineKeyboardButton]] = []
    for callback in _OPS_SHORTLIST:
        if callback not in visible:
            continue
        if callback == "admin_amb_candidates" and hide_candidates:
            continue
        data = "shp_work" if callback == "admin_shop" else callback
        rows.append([InlineKeyboardButton(text=visible[callback], callback_data=data)])
    if app is not None:
        rows.append([app])
    return rows


async def _legacy_section_rows(user_id: int, caps: set) -> list[list[InlineKeyboardButton]]:
    """Прежний корень: готовность, разделы, кнопка настроек. Без шапки города."""
    from handlers.settings.admin_sections import visible_sections  # ленивый шов (см. docstring)

    sections = visible_sections(caps, user_id in config.ADMIN_IDS)
    rows = [
        [InlineKeyboardButton(text=label, callback_data=f"admin_sec:{token}")]
        for token, label in sections
    ]
    if _holds(caps, "settings"):
        from services.forum.readiness import pending_count_for_admin
        n = await pending_count_for_admin(user_id)
        text = f"⚠️ Не настроено: {n} — готовность к форуму" if n else "✅ Готовность к форуму"
        rows.insert(0, [InlineKeyboardButton(text=text, callback_data=READY_CALLBACK)])
        app = manager_app_button(caps)
        if app is not None:
            rows.append([app])
    return rows


async def build_admin_keyboard(user_id: int, *, full: bool = False) -> InlineKeyboardMarkup:
    """ROLE-01 (D-15): the panel built for THIS person — a fresh capability read
    (`resolve_capabilities`, D-05: no cache) followed by the pure row filter. Every caller
    MUST await this now; there is deliberately no synchronous fallback left, so a forgotten
    `await` fails loudly (a coroutine object is not a valid `reply_markup`) instead of
    silently showing an unfiltered panel to everyone.

    Персонал приложения и рабочий https: короткий список из `_visible_menu_rows`. Кнопка
    приложения та же, кроме игрового WebApp без включённых экранов геймы и без стойки.
    Тумблер «приложение делегатам» не смотрим — персонал входит всегда.
    Роль только для бота, `full=True` (`/admin tools`) и неразобранный адрес оставляют
    прежний корень. Старые callback разделов и операций не снимаются.

    The import of `admin_sections` is LAZY on purpose: it imports `admin_settings`, which
    imports back into `admin_core` — a module-level import here closes that cycle."""
    caps = await resolve_capabilities(user_id)  # D-05: одно свежее чтение на рендер, без кеша
    if not full and https_compact_staff(caps):
        app = await compact_work_button(caps)
        return InlineKeyboardMarkup(inline_keyboard=await _ops_shortlist_rows(user_id, caps, app))
    return InlineKeyboardMarkup(inline_keyboard=await _legacy_section_rows(user_id, caps))


# Phase 07.2 (CITY-02): per-admin city switcher, rendered as a header row over the panel.
# `build_admin_keyboard(user_id)` already does the D-15 capability filtering (ROLE-01/08-05);
# this wrapper only adds the city-switcher header row on top, unchanged from Phase 07.2.
async def admin_keyboard_for(admin_id: int, *, full: bool = False) -> InlineKeyboardMarkup:
    code = await admin_selected_city(admin_id)
    base = await (
        build_admin_keyboard(admin_id, full=True) if full else build_admin_keyboard(admin_id)
    )
    if code is None:  # module off — byte-identical to today, no switcher row
        return base
    # Phase 09.3 (CITY-08): «Все города» mode gets its own label (no "🏙 Город: " prefix) —
    # the button text ITSELF is ALL_CITIES_LABEL, not the label glued after the usual prefix.
    label_text = ALL_CITIES_LABEL if code == ALL_CITIES else f"🏙 Город: {await city_label(code)}"
    header = [InlineKeyboardButton(text=label_text, callback_data="admin_city_switch")]
    rows = list(base.inline_keyboard)
    # Кнопка готовности встаёт в ряд шапки города: корень — «шапка + не больше девяти разделов»
    # (tests/test_admin_sections_ia20.py), отдельный ряд дал бы одиннадцатый.
    if rows and rows[0][0].callback_data == READY_CALLBACK:
        header = header + rows.pop(0)
    return InlineKeyboardMarkup(inline_keyboard=[header] + rows)


# Phase 07.2 (CITY-02): the ONE resolver both moderation queues (applications + receipts)
# read the selected city through — no handler calls admin_selected_city/city_scope directly.
# If a third moderation queue is ever added (gamification, Phase 9), it plugs in here too.
#
# WR-05: a screen must resolve the city ONCE and derive both the scope and the label from that
# single read. `_admin_city_scope` + `_admin_city_label` called back-to-back are two independent
# coroutines, each re-reading `admin_city__{id}` (cities_module_on() + get_setting = two more
# SQLite connections). aiogram processes updates concurrently, so the setting can change between
# the two awaits — the queue would then be FILTERED by one city and HEADED by another, exactly
# the confusion the header exists to prevent. Every render-time call site uses this helper.
async def _admin_city_view(admin_id: int) -> tuple[tuple[str, tuple[str, ...]] | None, str | None]:
    """(city_scope, label) for one admin, resolved from a SINGLE `admin_selected_city` read.
    Three states now (Phase 09.3, CITY-08):
    - `(None, None)` = no scope (module off) — the unfiltered, pre-CITY-02 behaviour.
    - `(None, ALL_CITIES_LABEL)` = module on, admin explicitly chose «Все города» — the SAME
      unfiltered SQL scope as module-off, but the label is NOT None. Every existing call site
      that branches on `label is None` to mean "module off, no city text" now gets a real
      (non-None) label for this mode instead — it will NOT crash or raise, but it WILL print
      the wrong copy (or the raw "*" literal, pre-this-fix) unless that branch is re-read and,
      where the text differs by mode, given a third branch. Re-check every `label is None`
      ternary you touch downstream of this function.
    - a real city code returns its own scoped tuple + label, unchanged."""
    code = await admin_selected_city(admin_id)
    if code is None:
        return None, None
    if code == ALL_CITIES:
        return None, await city_label(code)
    return city_scope(code), await city_label(code)


# Thin single-value views over _admin_city_view — kept because "what city is this admin scoped
# to" is the seam Phase 8 (staff/capabilities) plugs into, and the module-off parity contract
# asserts on them directly.
async def _admin_city_scope(admin_id: int) -> tuple[str, tuple[str, ...]] | None:
    return (await _admin_city_view(admin_id))[0]


async def _admin_city_label(admin_id: int) -> str | None:
    return (await _admin_city_view(admin_id))[1]


# WR-03: the QUEUE is scoped, but the per-card actions (appr_approve / appr_reject /
# rcpt_confirm / rcpt_reject) address a row by telegram_id from the callback data and knew
# nothing about the city. Cards stay in the chat history and inline buttons never expire, so a
# card rendered for city A and tapped after switching to city B acted OUTSIDE the current
# scope — breaking the "the panel shows and changes only the selected city" guarantee the
# ADMIN_GUIDE makes. These are single-record actions (the card shows the name), so one check is
# enough; unlike CR-02's mass approval, nothing here is redesigned.
async def _card_out_of_scope(admin_id: int, tid: int | None) -> bool:
    """True when `tid` does not belong to the admin's currently selected city. Always False
    with the module off (scope None = «ничего не фильтруется», the pre-CITY-02 path)."""
    if tid is None:
        return False
    scope = await _admin_city_scope(admin_id)
    if scope is None:
        return False
    user = await get_user(tid)
    # normalize_city collapses NULL/unknown into the default city — the SAME resolver the
    # queue's SQL scope uses, so «заявка без города» lands in Moscow here too, not «nowhere».
    return normalize_city((user or {}).get("event_city")) != scope[0]


_OUT_OF_SCOPE_ALERT = "Эта заявка из другого города — переключите город."


# CR-03 (09.1-REVIEW.md): the submission-level twin of `_card_out_of_scope` above. The QUEUE
# (`get_pending_submissions(city_scope=...)`) was already scoped by the DELEGATE's city — this
# checks the same thing for the per-card DECISION handlers (grev_approve /
# grev_approve_custom_start / grev_reject_start), which used to act on `submission_id` from
# callback_data with zero city check and credit coins / notify the delegate regardless. Checks
# the SUBMITTER's city, not the task's city (a task can be city-scoped or "all cities" — WR-06
# covers that at submit time; here we only care whether the DELEGATE is inside the admin's
# current scope, exactly the resolver `get_pending_submissions` itself uses).
async def _submission_out_of_scope(admin_id: int, submission: dict | None) -> bool:
    """True when the submission's delegate is outside the admin's currently selected city.
    Always False with the module off (scope None = «ничего не фильтруется», same parity
    contract as `_card_out_of_scope`)."""
    if submission is None:
        return False
    scope = await _admin_city_scope(admin_id)
    if scope is None:
        return False
    user = await get_user(submission["user_id"])
    return normalize_city((user or {}).get("event_city")) != scope[0]


_SUBMISSION_OUT_OF_SCOPE_ALERT = "Эта сдача из другого города — переключите город."
