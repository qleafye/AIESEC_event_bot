import asyncio
import logging
import re
import sqlite3
import threading
from contextlib import nullcontext
from itertools import islice, zip_longest
from shared.secret_redact import redact_secrets

import gspread
from config import config
from services.sheets import sheet_target as _sheet_target

logger = logging.getLogger(__name__)

# Находка 08-sheets-dashboard (квик 260919): каждый пишущий вызов gspread в этом модуле несёт
# ЯВНЫЙ value_input_option=RAW, а не полагается на дефолт библиотеки (который сегодня и есть
# RAW — но апгрейд gspread может это тихо поменять). При RAW Google Sheets НИКОГДА не
# интерпретирует ячейку как формулу/дату/число — значит нейтрализатор CSV-инъекции
# (database.db._csv_safe, который приписывает ВИДИМЫЙ апостроф) для записи в Sheets не нужен и
# не применяется: см. database.db._sheet_safe (функция-тождество для построителей строк листа)
# и её докстринг. _csv_safe остаётся только для настоящих CSV-экспортов (export_users_csv и
# т.п.), которые открывают в Excel — там ведущий =/+/-/@ реально триггерит формулу.
_RAW = gspread.utils.ValueInputOption.raw

# scripts/youlead_reconcile.py: hidden copy «Архив {YYYYMMDD-HHMMSS} {tab}»[:98] plus a blank
# first row. The blank row is not an id — column scan still sees the delegate — so the name is.
_GENERATED_ARCHIVE_TITLE = re.compile(r"^Архив \d{8}-\d{6} \S")


def is_generated_archive_title(title: str | None) -> bool:
    """True only for a generated restore tab, e.g. ``Архив 20261220-110511 СПб``."""
    if not isinstance(title, str) or not title or len(title) > 98:
        return False
    return _GENERATED_ARCHIVE_TITLE.match(title) is not None

# Same busy timeout as database.db._connect(): these worker-thread reads share the file
# with the async writers, and a concurrent commit must make them wait, not fail.
_DB_BUSY_TIMEOUT_S = 5.0

MAX_RETRIES = 3
RETRY_DELAYS = [5, 15, 30]

# Quick task 260813: sentinel distinct from the generic "-1 = unconfigured/API error" return
# used across this module, so callers (handlers/admin.py) can show the admin an ACTIONABLE
# message ("set GOOGLE_SHEET_TAB") instead of the generic "check logs" failure text.
REFUSED_UNPINNED_TAB = -2

# P0 audit T-dw1-02: bot injection hook for the exhausted-retry admin alert. sheets.py has no
# bot reference of its own today (services/scheduler.py holds its own via init_scheduler) —
# main.py wires this in at startup via set_alert_bot(bot).
_alert_bot = None
_alert_bot_warned = False
# Цикл, на котором живёт бот. _get_sheet синхронный и часто внутри to_thread — оттуда
# корутину не вызвать. Промах главной вкладки ставим на этот цикл (set_alert_bot зовут
# уже с работающего цикла в main).
_alert_loop = None

# «🚦 Готовность к форуму» (бэклог №25): когда таблица последний раз приняла запись и когда
# последний раз отказала — time.time(), в памяти процесса (после рестарта «записей ещё не было»).
# Отмечают ВСЕ пути записи (append, точечное обновление строки, перевод города, статусы,
# пересборка) — иначе «Готовность» писала «записей ещё не было» сразу после записи в лист.
_write_state: dict = {"ok": None, "fail": None}


def _note_write(ok: bool) -> None:
    import time
    _write_state["ok" if ok else "fail"] = time.time()


def last_write_state() -> dict:
    """`{"ok": ts|None, "fail": ts|None}` — последняя удачная и неудачная запись в таблицу."""
    return dict(_write_state)


def set_alert_bot(bot):
    global _alert_bot, _alert_loop
    _alert_bot = bot
    try:
        _alert_loop = asyncio.get_running_loop()
    except RuntimeError:
        _alert_loop = None


async def _tab_explicitly_configured() -> bool:
    """True if EITHER bot_settings.main_sheet_tab (an admin naming the tab from «📄 Вкладки
    таблицы») OR GOOGLE_SHEET_TAB (.env) carries an explicit, non-empty value (after stripping
    the stray quotes/whitespace some .env parsers leave around GOOGLE_SHEET_TAB). Both are
    equally explicit human choices — without the bot_settings check, a manager who just named
    the tab from the admin screen would still hit "⛔ Пересборка отключена: не задан
    GOOGLE_SHEET_TAB в .env", a dead end for someone who has no reason to touch .env at all.

    Async (quick 260815-3hw, plan-checker correction): all THREE current callers
    (warn_if_tab_unconfigured/dedupe_sheet_by_id/rebuild_main_sheet) already run on the asyncio
    event loop, where the non-blocking `await get_setting_typed(...)` (aiosqlite, project
    convention) is available — unlike `_get_sheet()` itself, which runs inside
    `asyncio.to_thread` and has no event loop to attach to (that is why `_get_sheet()` uses the
    separate PLAIN-sync `_load_main_tab_setting()` below, never this function).

    Checked directly against config/bot_settings, NOT against whatever _sheet happens to be
    cached right now — so destructive-op refusal (rebuild/dedupe, see REFUSED_UNPINNED_TAB
    above) and the startup warning below both reflect the CURRENT settings, not stale
    in-process cache state."""
    from domain.settings.schema import get_setting_typed  # local import: settings_schema has no
    # reverse dependency on this module, so this is safe, but keeping it local avoids widening
    # this module's top-level import surface for a single call site.
    main_tab = await get_setting_typed(_MAIN_TAB_SETTING_KEY)
    if main_tab:
        return True
    tab = (config.GOOGLE_SHEET_TAB or "").strip().strip('"').strip("'").strip()
    return bool(tab)


async def _send_admin_alert(text: str) -> None:
    """Shared low-level admin broadcast used by every fail-soft Sheets alert in this module
    (the exhausted-retry alert below, and warn_if_tab_unconfigured's startup warning — quick
    task 260813, hardening the main-tab resolution incident). NEVER raises — callers rely on
    that to stay fail-soft themselves."""
    global _alert_bot_warned
    try:
        if _alert_bot is None:
            if not _alert_bot_warned:
                logger.warning("_send_admin_alert: no alert bot set, skipping admin alert")
                _alert_bot_warned = True
            return
        text = redact_secrets(text)
        for admin_id in config.ADMIN_IDS:
            try:
                await _alert_bot.send_message(admin_id, text, parse_mode=None)
            except Exception as e:
                logger.error(f"Sheets alert to {admin_id} failed: {e}")
    except Exception as e:
        logger.error(f"_send_admin_alert failed: {e}")


async def _alert_admins_sheet_failure(context: str) -> None:
    """Fail-soft admin alert fired after a Sheets append exhausts MAX_RETRIES (mirrors
    services/scheduler.py::allowlist_refresh_job's per-admin send pattern). Wrapped so this can
    NEVER raise or block the caller's retry loop."""
    text = (
        f"⚠️ Google Sheets: не удалось записать строку после {MAX_RETRIES} попыток "
        f"({context}). SQLite не затронут — синхронизация таблицы отстаёт. "
        "Проверьте квоту/доступ Google API."
    )
    await _send_admin_alert(text)


# Координатор 25.09 (fix update_row_by_id: вкладка либо главный лист, а не «откат вслепую» —
# инцидент 21.09 standalone-script-sheet-traps / находка 2 lost-applications-260914): строка
# делегата, найденная сразу на 2+ вкладках с одинаковой шапкой, не пишется никуда — бот не
# угадывает, какая свежее. Процессный троттлинг «раз в час» на telegram_id, та же форма, что
# services/sos.py::_mark_chat_unhealthy (не БД, не критичный журнал — переживёт рестарт молча).
_row_ambiguous_alert_at: dict[int, float] = {}
_ROW_AMBIGUOUS_ALERT_COOLDOWN_S = 60 * 60


async def _alert_row_ambiguous(telegram_id: int, tab_titles: list[str]) -> None:
    import time

    now = time.monotonic()
    # None, а не 0.0: monotonic считает от загрузки машины — на свежем сервере (аптайм < 1 ч)
    # «0.0» глушил САМЫЙ ПЕРВЫЙ алерт как «уже был в пределах часа».
    last = _row_ambiguous_alert_at.get(telegram_id)
    if last is not None and now - last < _ROW_AMBIGUOUS_ALERT_COOLDOWN_S:
        return
    _row_ambiguous_alert_at[telegram_id] = now
    if len(tab_titles) == 1:
        await _send_admin_alert(
            f"⚠️ Google Sheets: строка делегата (id={telegram_id}) не обновлена — она уже есть "
            f"на вкладке «{tab_titles[0]}» с другой шапкой. Вторую строку не добавляем. "
            "Сверьте эту вкладку с анкетой."
        )
        return
    tabs_text = ", ".join(f"«{t}»" for t in tab_titles)
    await _send_admin_alert(
        f"⚠️ Google Sheets: строка делегата (id={telegram_id}) не обновлена — совпадение сразу "
        f"на нескольких вкладках с одинаковой шапкой ({tabs_text}), непонятно какая актуальна. "
        "Проверьте «🔄 Синхронизация таблицы» и таблицу вручную."
    )


# Имя главной вкладки задано, а листа с таким названием в таблице нет (переименовали в
# Google, в настройке осталось старое). Пустую вкладку не создаём — строки уехали бы туда,
# а данные остались на переименованной. Алерт не чаще раза в час на одно и то же имя.
_missing_main_tab_alert_at: dict[str, float] = {}
_MISSING_MAIN_TAB_ALERT_COOLDOWN_S = 60 * 60


def _missing_main_tab_text(tab: str) -> str:
    return (
        f"⚠️ Google Sheets: вкладка «{tab}» не найдена. Записи в неё не уходят.\n\n"
        "Проверьте имя в «📄 Вкладки таблицы» или верните прежнее имя вкладки в Google."
    )


class MainTabMissing(RuntimeError):
    """Имя главной вкладки задано, но такого листа нет. Это не повод создавать пустой."""

    def __init__(self, tab: str):
        self.tab = tab
        super().__init__(_missing_main_tab_text(tab))


async def _alert_missing_main_tab(tab: str) -> None:
    import time

    now = time.monotonic()
    # None, а не 0.0: monotonic считает от загрузки машины — на свежем сервере (аптайм < 1 ч)
    # «0.0» глушил САМЫЙ ПЕРВЫЙ алерт как «уже был в пределах часа».
    last = _missing_main_tab_alert_at.get(tab)
    if last is not None and now - last < _MISSING_MAIN_TAB_ALERT_COOLDOWN_S:
        return
    _missing_main_tab_alert_at[tab] = now
    await _send_admin_alert(_missing_main_tab_text(tab))


def _schedule_missing_main_tab_alert(tab: str) -> None:
    """Поставить алерт на цикл бота. Синхронно и без исключений наружу: _get_sheet бывает
    внутри to_thread, await оттуда нельзя, а сбой постановки не должен ронять поток."""
    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = _alert_loop
        if loop is None or not loop.is_running():
            return
        asyncio.run_coroutine_threadsafe(_alert_missing_main_tab(tab), loop)
    except Exception as e:
        logger.warning("Алерт о вкладке %r не поставлен: %s", tab, e)


def _refuse_missing_main_tab(tab: str) -> None:
    logger.error(
        "Главная вкладка %r не найдена в Google-таблице — пустую не создаю, запись не идёт.",
        tab,
    )
    _schedule_missing_main_tab_alert(tab)
    raise MainTabMissing(tab)


async def _give_up_missing_main_tab(exc: MainTabMissing) -> None:
    """Промах постоянный: ретраи с паузами вкладку не вернут, а общий алерт «после N попыток»
    ушёл бы на каждую строку. Здесь — тот же отказ, что у других сбоев листа, без новой вкладки."""
    _reset_sheet_cache()
    _note_write(False)
    logger.warning(
        "Google Sheets: вкладка %r не найдена — запись этого вызова пропущена.",
        exc.tab,
    )
    await _alert_missing_main_tab(exc.tab)


_startup_tab_warning_sent = False


async def warn_if_tab_unconfigured() -> None:
    """Startup check — call once from main.py, right after set_alert_bot(bot). If Sheets sync
    is active (table + credentials set, services/sheet_target) but neither bot_settings.main_sheet_tab nor
    GOOGLE_SHEET_TAB names the main tab explicitly, _get_sheet() has nothing to resolve by name
    and refuses outright (see _get_sheet's docstring — position is never consulted, quick
    260815-3hw / audit 2026-08-14). Logs loudly and alerts admins ONCE per process start
    (mirrors _alert_bot_warned's one-shot pattern) — never spams on every write."""
    global _startup_tab_warning_sent
    if _startup_tab_warning_sent:
        return
    if not _sheet_target.sheets_enabled():
        return  # Sheets integration off entirely — nothing to warn about
    if await _tab_explicitly_configured():
        return
    _startup_tab_warning_sent = True
    logger.error(
        "Основная вкладка Google-таблицы не задана (ни bot_settings.main_sheet_tab, ни "
        "GOOGLE_SHEET_TAB): запись регистраций отказывает вместо угадывания по позиции. "
        "Задайте вкладку в «⚙️ Настройки → 📄 Вкладки таблицы → 📄 Основная (регистрации)» — "
        "сработает без перезапуска."
    )
    await _send_admin_alert(
        "⚠️ Google Sheets: основная вкладка не задана. Запись регистраций в таблицу не идёт "
        "(бот не угадывает вкладку по позиции — тихая подмена данных страшнее одной "
        "отставшей строки, которую догонит «🔄 Синхронизация»).\n\n"
        "Задайте вкладку в «⚙️ Настройки → 📄 Вкладки таблицы → 📄 Основная (регистрации)» — "
        "сработает сразу, без перезапуска бота. Альтернатива для разработчика — "
        "GOOGLE_SHEET_TAB в .env (нужен перезапуск)."
    )


# Cache the authorized client + worksheet handle: gspread.service_account() re-auths
# (token fetch) and open_by_key() is a network call, so rebuilding on every append cost
# ~3 round-trips per registration. google-auth refreshes the token on the cached client,
# so the handle stays valid; _reset_sheet_cache() drops it after a failure to force re-auth.
_sheet = None
# ID таблицы, под которую собран `_sheet` (services/sheet_target.sheet_id()).
_sheet_for_id: str | None = None
# WR-05: sheet ops run across worker threads (asyncio.to_thread), so the check-then-set in
# _get_sheet is a TOCTOU race — two concurrent ops could both build a fresh client. Guard with
# a threading.Lock (NOT asyncio.Lock, which is single-thread only).
_sheet_lock = threading.Lock()

# Quick task 260813: real production incident — with GOOGLE_SHEET_TAB empty, the main tab used
# to resolve by POSITION (sh.sheet1) on every single _get_sheet() call. A manager dragging a
# tab to the front of the spreadsheet (completely normal in the Sheets UI) silently redirected
# every registration write into it, and "♻️ Пересобрать таблицу" (rebuild_main_sheet) then
# cleared and overwrote that unrelated tab.
#
# The first fix resolved by position AT MOST ONCE and persisted the winning title here. The
# audit of 2026-08-14 showed why that is still not enough: on the live spreadsheet the first
# tab is «STATISTICS», a manager-maintained formulas sheet, so the one permitted positional
# guess would have pinned — and then filled — precisely the wrong tab. Position is no longer
# consulted at all; an unconfigured main tab is now a refusal (see _get_sheet).
#
# This key is therefore READ-ONLY legacy: installs that pinned a title under the old behaviour
# keep resolving to it, but nothing writes a new pin any more.
_PINNED_MAIN_TAB_SETTING_KEY = "sheets_main_tab_pinned_title"

# Quick 260815-3hw (TABS-01/02/03): the admin-configurable main tab name (settings_schema
# "sheets" group, screen «📄 Вкладки таблицы»). This is the FIRST stage of _get_sheet()'s
# priority chain — an explicit human choice, same standing as GOOGLE_SHEET_TAB (.env), just
# picked from a button instead of a config file.
_MAIN_TAB_SETTING_KEY = "main_sheet_tab"


def _load_main_tab_setting() -> str | None:
    """Read bot_settings.main_sheet_tab via a PLAIN sync sqlite3 connection — exact same
    mechanics as `_load_pinned_tab_title()` below (copy, not a shared helper — see that
    function's docstring for why aiosqlite cannot be used here: `_get_sheet()` runs inside
    `asyncio.to_thread`, a worker thread with no running event loop). Value is stripped through
    the same `.strip().strip('"').strip("'").strip()` chain as the .env value, in case an admin
    pasted a value with stray surrounding quotes/whitespace from Telegram."""
    try:
        conn = sqlite3.connect(config.DB_PATH, timeout=_DB_BUSY_TIMEOUT_S)
        try:
            cur = conn.execute(
                "SELECT value FROM bot_settings WHERE key = ?",
                (_MAIN_TAB_SETTING_KEY,),
            )
            row = cur.fetchone()
            raw = row[0] if row else None
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"_load_main_tab_setting failed (falling back to unset): {e}")
        return None
    return (raw or "").strip().strip('"').strip("'").strip() or None


def _load_pinned_tab_title() -> str | None:
    """Read the persisted pin from bot_settings via a PLAIN sync sqlite3 connection — NOT
    aiosqlite/database.db.get_setting. _get_sheet() runs inside asyncio.to_thread (a worker
    thread, off the asyncio event loop aiosqlite needs), so an async DB call here would have no
    running loop to attach to. sqlite3.connect() is a stdlib blocking call, safe from any
    thread; a fresh connection is opened and closed per call (this only runs when the sheet
    cache is empty — at most once per process per cache-reset, not per write). Fails soft: a
    missing DB file/table (e.g. _get_sheet() called before init_db() has run once) returns None
    rather than raising — the caller then refuses, which is the safe direction."""
    try:
        conn = sqlite3.connect(config.DB_PATH, timeout=_DB_BUSY_TIMEOUT_S)
        try:
            cur = conn.execute(
                "SELECT value FROM bot_settings WHERE key = ?",
                (_PINNED_MAIN_TAB_SETTING_KEY,),
            )
            row = cur.fetchone()
            return row[0] if row else None
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"_load_pinned_tab_title failed (falling back to unpinned): {e}")
        return None


def _cached_sheet_current(sid: str) -> bool:
    """Кэш листа годен, пока таблица та же: суперадмин сменил её в боте («🔗 Какая таблица») —
    следующая запись открывает новую, без перезапуска. `_sheet_for_id is None` — лист положили в
    кэш в обход `_get_sheet` (тесты), сверять не с чем."""
    return _sheet is not None and (_sheet_for_id is None or _sheet_for_id == sid)


def _gspread_client():
    """Один клиент на открытие таблицы. У HTTPClient timeout по умолчанию None,
    а set_timeout(None) возвращает это бесконечное ожидание — зависание не становится ошибкой."""
    gc = gspread.service_account(filename=config.GOOGLE_CREDENTIALS_FILE)
    gc.set_timeout((30, 30))
    return gc


def _get_sheet():
    global _sheet, _sheet_for_id
    sid = _sheet_target.sheet_id()
    if _cached_sheet_current(sid):
        return _sheet
    with _sheet_lock:
        # Re-check inside the lock — another thread may have built it while we waited.
        if _cached_sheet_current(sid):
            return _sheet
        _sheet = None
        _sheet_for_id = sid
        gc = _gspread_client()
        sh = gc.open_by_key(sid)

        # Quick 260815-3hw: priority chain, stage 1 — bot_settings.main_sheet_tab (admin screen
        # «📄 Вкладки таблицы»). Checked FIRST so a manager who names the tab from the button
        # overrides a stale/wrong .env value without editing .env or restarting. A missing
        # title is a refusal, not add_worksheet: the tab was renamed in Google and the setting
        # still has the old name — a new empty sheet would take the writes, the data stays put.
        tab = _load_main_tab_setting()
        if tab:
            try:
                _sheet = sh.worksheet(tab)
            except gspread.WorksheetNotFound:
                _refuse_missing_main_tab(tab)
            return _sheet

        # Stage 2 — GOOGLE_SHEET_TAB (.env). Defensively strip stray quotes some .env parsers
        # keep around the value. Same refusal as stage 1: do not invent an empty tab.
        tab = (config.GOOGLE_SHEET_TAB or "").strip().strip('"').strip("'").strip()
        if tab:
            try:
                _sheet = sh.worksheet(tab)
            except gspread.WorksheetNotFound:
                _refuse_missing_main_tab(tab)
            return _sheet

        # Stage 3 — legacy pin (READ-ONLY, nothing writes a new one). Never resolve by raw
        # position more than once — check whether a previous resolution (this process or an
        # earlier one, under the pre-2026-08-14 behaviour) already pinned a title.
        pinned_title = _load_pinned_tab_title()
        if pinned_title:
            try:
                _sheet = sh.worksheet(pinned_title)
                return _sheet
            except gspread.WorksheetNotFound:
                # The pinned tab was renamed/deleted since we last pinned it. There is no safe
                # "same tab" target left, and guessing a replacement by position is exactly the
                # drift the pin exists to prevent — fall through to the refusal below. Loud,
                # because a human has to say which tab is the right one now.
                logger.warning(
                    f"Pinned main tab {pinned_title!r} no longer exists on the spreadsheet; "
                    "refusing to re-resolve by position."
                )

        # Nothing configured and nothing pinned: REFUSE rather than guess. Resolving by raw
        # position used to land here and pin whatever tab happened to be first — on the live
        # spreadsheet that is «STATISTICS», a manager-maintained formulas tab, and appending
        # registrations into it destroys their work silently. Every caller of _get_sheet() is
        # fail-soft (append_to_sheet retries, logs, then alerts admins), so raising costs one
        # recoverable sheet row — «🔄 Синхронизация таблицы» replays it from the DB, which is
        # the source of truth — instead of corrupting an unrelated tab beyond repair.
        # Quick 260815-3hw: this text reaches a HUMAN — sync_sheet (handlers/admin.py) catches
        # the exception and echoes str(e) into the admin chat — so it must name the button that
        # fixes it, not the .env variable a manager has no reason to touch (CLAUDE.md: «ошибка
        # объясняет, что сделать»). Same wording as the startup warning above, deliberately.
        raise RuntimeError(
            "Основная вкладка Google-таблицы не задана: бот не угадывает вкладку по позиции, "
            "поэтому запись отказывает вместо подмены чужого листа. Задайте вкладку в "
            "«⚙️ Настройки → 📄 Вкладки таблицы → 📄 Основная (регистрации)» — сработает сразу, "
            "без перезапуска. Альтернатива для разработчика — GOOGLE_SHEET_TAB в .env "
            "(нужен перезапуск)."
        )


def _reset_sheet_cache():
    global _sheet, _sheet_for_id
    _sheet = None
    _sheet_for_id = None


def _append_to_sheet_sync(data: list):
    sheet = _get_sheet()
    sheet.append_row(data, value_input_option=_RAW)


class SheetSchemaMismatch(RuntimeError):
    """Existing registration data must not be relabelled in place."""


def _check_registration_header(current, headers, populated):
    if not headers or headers[0] != "ID Telegram" or not populated:
        return
    if not current or headers[:len(current)] != current:
        raise SheetSchemaMismatch("Столбцы расходятся с анкетой. Сначала сверьте вкладку с базой.")


def _ensure_header_sync(headers: list[str]):
    sheet = _get_sheet()
    # Grow the grid FIRST. Unlike append_row/append_rows (which auto-expand), sheet.update()
    # and insert_row() raise "exceeds grid limits" when the target range is wider than the
    # worksheet's current column count (default 26). Enabling enough registration questions to
    # push the header past that width made the reconcile below fail silently (ensure_sheet_header
    # is fail-soft) — so data rows kept appending wider while the header row stayed stuck at its
    # old, narrower width. Widening the grid up front keeps header and data aligned.
    if sheet.col_count < len(headers):
        sheet.add_cols(len(headers) - sheet.col_count)
    col1 = sheet.col_values(1)
    if not col1:
        # empty sheet → header becomes the first row
        sheet.append_row(headers, value_input_option=_RAW)
        return
    first = (col1[0] or "").strip()
    if first.lstrip("-").isdigit():
        # first row is data (a Telegram id) → no header yet, insert one on top
        sheet.insert_row(headers, 1, value_input_option=_RAW)
        return
    # a text header is already present — reconcile it if it drifted from the
    # current schema (columns added/reordered in code). Overwrite row 1 in place
    # so data rows below keep their positions.
    current = [h.strip() for h in sheet.row_values(1)]
    _check_registration_header(current, headers, len(col1) > 1)
    if current != headers:
        end = gspread.utils.rowcol_to_a1(1, len(headers))
        sheet.update(values=[headers], range_name=f"A1:{end}", value_input_option=_RAW)


def _get_existing_ids_sync() -> set[int]:
    sheet = _get_sheet()
    col_values = sheet.col_values(1)
    ids = set()
    for v in col_values[1:]:
        try:
            ids.add(int(v))
        except (ValueError, TypeError):
            continue
    return ids


def _append_rows_sync(rows: list[list]):
    sheet = _get_sheet()
    sheet.append_rows(rows, value_input_option=_RAW)


def _get_allowlist_rows_sync(tab_name: str) -> list[str]:
    """Read column 1 of a non-sheet1 tab (the pre-selection allowlist, D-09).
    Raises WorksheetNotFound if the tab is missing — caller (refresh_allowlist) is fail-soft."""
    gc = _gspread_client()
    sh = gc.open_by_key(_sheet_target.sheet_id())
    ws = sh.worksheet(tab_name)
    return ws.col_values(1)


def _append_row_id(data: list) -> int | None:
    """Первая ячейка — столбец id, который уже читают update_row_by_id и write_sheet_row.
    Пусто, «-» или не число: такого id нет, повтор append не с чем сверять."""
    if not data:
        return None
    text = _id_cell_text(data[0])
    if not text or not text.lstrip("-").isdigit():
        return None
    try:
        return int(text)
    except (ValueError, TypeError):
        return None


async def _retry_append_already_there(data: list, open_sheet) -> bool:
    """Перед повтором append: Google мог уже принять строку, а клиент увидел ошибку.
    Нет id — False, лист не читаем. Сбой чтения — тоже False: лучше повтор, чем проглотить запись."""
    row_id = _append_row_id(data)
    if row_id is None:
        return False
    try:
        sheet = await asyncio.to_thread(open_sheet)
        if sheet is None:
            return False
        return bool(_matching_row_indexes(sheet.col_values(1), row_id))
    except Exception as e:
        logger.warning(
            f"Повтор append: не прочитать id {row_id} ({e}); пишем строку как раньше"
        )
        return False


async def append_to_sheet(data: list):
    if not _sheet_target.sheets_enabled():
        logger.warning("Google Sheet ID or Credentials not set. Skipping sheet export.")
        return

    for attempt in range(MAX_RETRIES):
        if attempt and await _retry_append_already_there(data, _get_sheet):
            logger.info(
                f"Append retry skipped: telegram_id={(data[0] if data else '?')!r} "
                "already on the sheet"
            )
            _note_write(True)
            return
        try:
            await asyncio.to_thread(_append_to_sheet_sync, data)
            # WR-06: log only the id, not the full row — data carries PII (phone/email/name)
            # and the file handler retains 5×10MB rotated logs on disk.
            logger.info(f"Successfully appended row for telegram_id={(data[0] if data else '?')!r} to Google Sheet")
            _note_write(True)
            return
        except MainTabMissing as e:
            await _give_up_missing_main_tab(e)
            return
        except Exception as e:
            _reset_sheet_cache()  # drop possibly-stale client/handle before retrying
            delay = RETRY_DELAYS[attempt] if attempt < len(RETRY_DELAYS) else RETRY_DELAYS[-1]
            logger.warning(f"Sheet append attempt {attempt + 1}/{MAX_RETRIES} failed: {e}. Retrying in {delay}s...")
            await asyncio.sleep(delay)

    logger.error(f"Failed to append to Google Sheet after {MAX_RETRIES} attempts for telegram_id={(data[0] if data else '?')!r}")
    _note_write(False)
    await _alert_admins_sheet_failure(f"основная вкладка, telegram_id={(data[0] if data else '?')!r}")


async def ensure_sheet_header(headers: list[str]):
    """Make sure row 1 of the sheet is the column-name header. Fail-soft: a missing
    sheet/credentials or API error never blocks the bot."""
    if not _sheet_target.sheets_enabled():
        return
    try:
        await asyncio.to_thread(_ensure_header_sync, headers)
        return True
    except Exception as e:
        _reset_sheet_cache()
        logger.warning(f"ensure_sheet_header failed (skipping): {e}")
        return False


async def get_existing_sheet_ids() -> set[int]:
    return await asyncio.to_thread(_get_existing_ids_sync)


async def append_rows_to_sheet(rows: list[list]):
    if not rows:
        return 0
    await asyncio.to_thread(_append_rows_sync, rows)
    return len(rows)


# Concurrent MSP exports must measure the report left by the preceding write.
_expanded_refresh_lock = threading.Lock()


def _expanded_refresh_values(ws, values: list[list], *, created: bool) -> list[list]:
    # A new tab is empty. A report covering the entire existing grid also needs
    # no read. Otherwise Sheets omits trailing empty cells and rows from get().
    previous = ()
    if not created and (len(values) < ws.row_count or any(
        len(row) < ws.col_count for row in islice(values, ws.row_count)
    )):
        previous = ws.get(value_render_option=gspread.utils.ValueRenderOption.formula)

    width = max(map(len, values))
    if ws.row_count < len(values):
        ws.add_rows(len(values) - ws.row_count)
    if ws.col_count < width:
        ws.add_cols(width - ws.col_count)

    # Sheets skips JSON nulls. Empty strings explicitly replace old values,
    # including the ends of ragged rows, in the same values.update request.
    return [
        ["" if cell is None else cell for cell in row] + [""] * max(0, len(old) - len(row))
        for row, old in zip_longest(values, previous, fillvalue=())
    ]


def _sync_named_worksheet_sync(
    title: str, headers: list[str], rows: list[list], *, expand_grid: bool = False,
) -> int:
    """Overwrite a dedicated tab (create if missing) with header + rows. Used for the
    «Незавершённые» dropout export — a full refresh, not an append."""
    gc = _gspread_client()
    sh = gc.open_by_key(_sheet_target.sheet_id())
    with _expanded_refresh_lock if expand_grid else nullcontext():
        created = False
        try:
            ws = sh.worksheet(title)
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(title=title, rows=max(len(rows) + 10, 100), cols=max(len(headers), 4))
            created = True
        if expand_grid:
            values = _expanded_refresh_values(ws, [headers, *rows], created=created)
        else:
            ws.clear()
            values = [headers] + [list(r) for r in rows]
        ws.update(values=values, range_name="A1", value_input_option=_RAW)
    return len(rows)


def _dedupe_sheet_sync() -> int:
    """Remove duplicate rows on the data tab that share a Telegram id (col 1), keeping the
    LAST occurrence (freshest data). Deletes whole rows (bottom-up so indices don't shift),
    which preserves any manual columns on the kept row. Row 1 (header) is never touched.
    Returns the number of rows deleted."""
    sheet = _get_sheet()
    col1 = sheet.col_values(1)
    rows_by_id: dict[str, list[int]] = {}
    for offset, val in enumerate(col1[1:], start=2):  # row numbers are 1-based; skip header
        v = (val or "").strip()
        if not v or not v.lstrip("-").isdigit():
            continue
        rows_by_id.setdefault(v, []).append(offset)
    to_delete = [r for rowlist in rows_by_id.values() if len(rowlist) > 1 for r in rowlist[:-1]]
    for r in sorted(to_delete, reverse=True):
        sheet.delete_rows(r)
    return len(to_delete)


async def dedupe_sheet_by_id() -> int:
    """Fail-soft wrapper. Returns rows deleted, REFUSED_UNPINNED_TAB (-2) if neither
    bot_settings.main_sheet_tab nor GOOGLE_SHEET_TAB is explicitly set (see rebuild_main_sheet's
    docstring — same reasoning: this permanently DELETES rows on whatever tab _get_sheet()
    resolves, and an unconfigured main tab is not a safe target for a destructive op), or -1
    for unconfigured / API error."""
    if not _sheet_target.sheets_enabled():
        return -1
    if not await _tab_explicitly_configured():
        logger.warning("dedupe_sheet_by_id refused: main tab not set (bot_settings.main_sheet_tab / GOOGLE_SHEET_TAB)")
        return REFUSED_UNPINNED_TAB
    try:
        return await asyncio.to_thread(_dedupe_sheet_sync)
    except Exception as e:
        _reset_sheet_cache()
        logger.error(f"dedupe_sheet_by_id failed: {e}")
        return -1


async def sync_named_worksheet(
    title: str, headers: list[str], rows: list[list], *, expand_grid: bool = False,
) -> int:
    """Fail-soft full-refresh of a named tab. Returns the number of data rows written,
    or -1 when the sheet is not configured / an API error occurs."""
    if not _sheet_target.sheets_enabled():
        return -1
    try:
        n = await asyncio.to_thread(_sync_named_worksheet_sync, title, headers, rows, expand_grid=expand_grid)
        _note_write(True)
        return n
    except Exception as e:
        _note_write(False)
        logger.error("sync_named_worksheet('%s') failed: %s", title, type(e).__name__ if expand_grid else e)
        return -1


# --- Статус заявки в таблице (Таня п.5) -------------------------------------------------
# Список значений выпадашки в колонке «Статус». Совпадает с registration.STATUS_LABELS.
STATUS_HEADER = "Статус"
STATUS_DROPDOWN = ["Новая", "Одобрена", "Отклонена"]
# ярлык → фон (light): жёлтый / зелёный / красный.
_STATUS_COLORS = [
    ("Новая", (1.0, 0.95, 0.6)),
    ("Одобрена", (0.72, 0.88, 0.70)),
    ("Отклонена", (0.96, 0.78, 0.78)),
]
_WAITLIST_COLOR = ("Лист ожидания", (0.85, 0.85, 0.85))


def status_dropdown_values(enabled: bool) -> list[str]:
    """Три старых значения остаются на тех же местах. Четвёртое — только при включённом тумблере."""
    if enabled:
        return [*STATUS_DROPDOWN, "Лист ожидания"]
    return list(STATUS_DROPDOWN)


# Форум-ночь B2 (идея №17): точка прихода — та же колонка-точечное-обновление, что «Статус»,
# схема — хвост SHEET_COLUMNS/PARTY_SHEET_COLUMNS/SHORT_SHEET_SYSTEM_HEADERS (handlers/
# reg_schema.py, handlers/registration.py): новая колонка ВСЕГДА в конце, не в середине —
# старт бота переписывает шапку листа, колонка посреди схемы сдвигает уже записанные строки.
ARRIVED_HEADER = "Пришёл"

# 29.09: «В чате» — состоит ли одобренный делегат в чате своего города. Тоже хвост схемы, ПОСЛЕ
# «Пришёл», по тому же правилу: новая колонка только в конец (ловушка прода 19.09 — колонка
# посреди шапки сдвигает уже записанные строки). Пишет очередь `sheet_chat_queue`
# (`services/sheets/sheet_chat_sync.py`), значение — `services.chat_tracking.chat_cell_values`.
CHAT_HEADER = "В чате"


def _arrived_col_index(sheet) -> int:
    """0-based индекс колонки «Пришёл» по фактической шапке (row 1). -1 если её нет (например,
    лист собран до того, как в схему добавили эту колонку — менеджер ещё не нажимал «♻️
    Пересобрать таблицу»)."""
    try:
        return [h.strip() for h in sheet.row_values(1)].index(ARRIVED_HEADER)
    except ValueError:
        return -1


def _status_col_index(sheet) -> int:
    """0-based индекс колонки «Статус» по фактической шапке (row 1). -1 если её нет."""
    try:
        return [h.strip() for h in sheet.row_values(1)].index(STATUS_HEADER)
    except ValueError:
        return -1


def _apply_status_formatting_sync(sheet, num_rows: int, dropdown=None):
    """Выпадашка (data validation ONE_OF_LIST) + условное форматирование (цвета) на
    колонку «Статус». strict=False — ручные/IMPORTRANGE-значения не блокируются.
    IN-08: удаляем существующие conditional-format правила перед добавлением, чтобы
    повторные «Пересобрать таблицу» не копили дубли.

    `dropdown is None` — прежний список из трёх значений. Серый для «Лист ожидания»
    добавляется только вместе с этим значением и не сдвигает три старых цвета."""
    col0 = _status_col_index(sheet)
    if col0 < 0:
        return
    end_row = 1 + max(num_rows, 1)  # данные с row 2 (row 1 — шапка)
    grid = {
        "sheetId": sheet.id,
        "startRowIndex": 1,
        "endRowIndex": end_row,
        "startColumnIndex": col0,
        "endColumnIndex": col0 + 1,
    }
    # IN-08: count existing conditional-format rules on this sheet and delete them (highest
    # index first) in the same batch before re-adding, so rules don't accumulate over rebuilds.
    existing_rules = 0
    try:
        meta = sheet.spreadsheet.fetch_sheet_metadata()
        for s in meta.get("sheets", []):
            if s.get("properties", {}).get("sheetId") == sheet.id:
                existing_rules = len(s.get("conditionalFormats", []) or [])
                break
    except Exception:
        existing_rules = 0
    requests = [
        {"deleteConditionalFormatRule": {"sheetId": sheet.id, "index": i}}
        for i in range(existing_rules - 1, -1, -1)
    ]
    values = STATUS_DROPDOWN if dropdown is None else list(dropdown)
    colors = list(_STATUS_COLORS)
    if "Лист ожидания" in values:
        colors.append(_WAITLIST_COLOR)
    requests.append({
        "setDataValidation": {
            "range": grid,
            "rule": {
                "condition": {
                    "type": "ONE_OF_LIST",
                    "values": [{"userEnteredValue": v} for v in values],
                },
                "showCustomUi": True,
                "strict": False,
            },
        }
    })
    for idx, (val, (r, g, b)) in enumerate(colors):
        requests.append({
            "addConditionalFormatRule": {
                "index": idx,
                "rule": {
                    "ranges": [grid],
                    "booleanRule": {
                        "condition": {"type": "TEXT_EQ", "values": [{"userEnteredValue": val}]},
                        "format": {"backgroundColor": {"red": r, "green": g, "blue": b}},
                    },
                },
            }
        })
    sheet.spreadsheet.batch_update({"requests": requests})


def _status_sheet_kind(participant_type: str | None) -> str:
    """Pure classification mirroring handlers/registration.py::_sheet_kind byte-for-byte
    (party -> short -> main, same order, load-bearing there too). Duplicated here rather than
    imported: handlers.registration imports services.sheets.sheets at module top level (append_to_sheet
    / append_to_named_sheet), so importing it back — even lazily inside a function — would pull
    the entire registration FSM/router module into a lower-layer service module just to reuse a
    three-line predicate. If handlers/registration.py::_sheet_kind's track vocabulary ever
    changes, mirror the change here too (quick 260819-sst)."""
    if participant_type in ("party_overnight", "party_noovernight", "party_breakfast", "elections"):
        return "party"
    if participant_type == "short":
        return "short"
    return "main"


async def _resolve_status_tab(telegram_id: int) -> str | None:
    """Resolve the worksheet a delegate's row actually lives on, mirroring the tab the LIVE
    append used (handlers/registration.py::city_row_tab + _sheet_kind) — Approve/Reject/«Одобрить
    все» used to only ever look at the main worksheet (_get_sheet()), so a delegate routed to a
    city tab (СПб/Тюмень, short/party sub-tabs) never got their «Статус» cell updated at all
    (quick 260819-sst, owner report).

    Returns `None` when the row belongs on the main sheet (module off, default/Moscow city,
    unknown user, or no per-city tab-base configured) — same "use the legacy appender" contract
    as city_row_tab itself. Async and run BEFORE the asyncio.to_thread hop below: get_user
    (aiosqlite) and the domain/cities.py helpers (get_setting_typed) need a running event loop, which
    the sync worker thread does not have."""
    from domain.cities import cities_module_on, city_tab_base, is_default_city, normalize_city, tab_suffix
    from database.db import get_user

    user = await get_user(telegram_id)
    if not user:
        return None
    if not await cities_module_on():
        return None
    code = normalize_city(user.get("event_city"))
    if is_default_city(code):
        return None
    base = await city_tab_base(code)
    if not base:
        return None
    return f"{base}{await tab_suffix(_status_sheet_kind(user.get('participant_type')))}"


def _update_cell_in_row_range(sheet, target: str, col0: int, value: str) -> bool:
    """Shared row scan for a single (sheet, telegram_id) pair — find col1==target and write
    `value` into column `col0` (0-based). False if `col0` is invalid (-1, column not on this
    sheet — например, лист собран ДО того, как в схему добавили эту колонку) or the row isn't
    on this sheet. Forum-night B2: split out of the old `_update_status_in_row_range` so the
    «Пришёл» writer (`_update_arrived_in_row_range` below) reuses the exact same row-scan/RAW-
    write mechanics instead of a copy-pasted twin — only the target column differs.

    Инцидент 13.09: при нескольких строках с одним telegram_id (дубли, не разгребённые
    «Убрать дубли») пишем в ПОСЛЕДНЮЮ совпавшую строку, а не в первую — последняя подача
    самая свежая, и это ровно та строка, которую оставляет `_dedupe_sheet_sync`. Обновлять
    все совпадения дороже по квоте API и маскирует сам факт дублей.

    gspread's `update_cell` hardcodes USER_ENTERED with no way to override it (находка
    08-sheets-dashboard) — использован `update()` на единственную ячейку вместо него, чтобы
    и этот пишущий вызов нёс явный RAW, как весь остальной модуль."""
    if col0 < 0:
        return False
    col1 = sheet.col_values(1)
    last_idx = None
    for row_idx, val in enumerate(col1[1:], start=2):  # skip header
        if (val or "").strip() == target:
            last_idx = row_idx
    if last_idx is None:
        return False
    a1 = gspread.utils.rowcol_to_a1(last_idx, col0 + 1)  # 1-based col
    sheet.update(values=[[value]], range_name=a1, value_input_option=_RAW)
    return True


def _update_status_in_row_range(sheet, target: str, label: str) -> bool:
    return _update_cell_in_row_range(sheet, target, _status_col_index(sheet), label)


def _update_status_in_sheet_sync(telegram_id: int, label: str, tab_name: str | None) -> bool:
    """Write label into the «Статус» column, targeting the resolved city tab first (tab_name,
    resolved async by the caller via _resolve_status_tab) and falling back to the main sheet if
    the row isn't there — either because tab_name is None (Moscow/legacy/module-off routing) or
    because the row predates per-city routing and still lives on the main sheet. False (with a
    WARNING) if the row isn't found anywhere."""
    target = str(telegram_id)
    if tab_name:
        try:
            named_sheet = _get_named_sheet(tab_name)
            if _update_status_in_row_range(named_sheet, target, label):
                return True
        except Exception as e:
            logger.warning(
                f"_update_status_in_sheet_sync: tab {tab_name!r} lookup failed for "
                f"telegram_id={telegram_id}, falling back to main sheet: {e}"
            )

    if _update_status_in_row_range(_get_sheet(), target, label):
        return True

    logger.warning(
        f"update_status_in_sheet: telegram_id={telegram_id} not found on tab {tab_name!r} "
        "or the main sheet"
    )
    return False


def _update_arrived_in_row_range(sheet, target: str, stamp: str) -> bool:
    return _update_cell_in_row_range(sheet, target, _arrived_col_index(sheet), stamp)


def _update_arrived_in_sheet_sync(telegram_id: int, stamp: str, tab_name: str | None) -> bool:
    """Write the arrival timestamp into the «Пришёл» column — форум-ночь B2 (идея №17), same
    tab-then-main-sheet fallback as `_update_status_in_sheet_sync` (mirrors it byte-for-byte
    apart from the target column)."""
    target = str(telegram_id)
    if tab_name:
        try:
            named_sheet = _get_named_sheet(tab_name)
            if _update_arrived_in_row_range(named_sheet, target, stamp):
                return True
        except Exception as e:
            logger.warning(
                f"_update_arrived_in_sheet_sync: tab {tab_name!r} lookup failed for "
                f"telegram_id={telegram_id}, falling back to main sheet: {e}"
            )

    if _update_arrived_in_row_range(_get_sheet(), target, stamp):
        return True

    logger.warning(
        f"update_arrived_in_sheet: telegram_id={telegram_id} not found on tab {tab_name!r} "
        "or the main sheet"
    )
    return False


async def update_arrived_in_sheet(telegram_id: int, stamp: str) -> bool:
    """Fail-soft автосинк времени прихода в таблицу (форум-ночь B2, идея №17). True если ячейка
    обновлена. Tab resolution reuses `_resolve_status_tab` — same city-routing rule, no second
    async resolver needed (its name doesn't need to change: it resolves WHICH TAB a delegate's
    row lives on, which is not specific to the «Статус» column)."""
    if not _sheet_target.sheets_enabled():
        return False
    from services.sheets.sheet_arrival_sync import arrival_cell_value, city_offsets_by_user  # вид ячейки как у очереди
    stamp = arrival_cell_value(stamp, (await city_offsets_by_user([telegram_id])).get(telegram_id, 0))
    try:
        tab_name = await _resolve_status_tab(telegram_id)
        ok = await asyncio.to_thread(_update_arrived_in_sheet_sync, telegram_id, stamp, tab_name)
        _note_write(True)
        return ok
    except Exception as e:
        _reset_sheet_cache()
        _note_write(False)
        logger.warning(f"update_arrived_in_sheet({telegram_id}) failed: {e}")
        return False


def _write_column_on_sheet(sheet, header_name: str, id_to_value: dict[str, str]) -> set[str]:
    """Одна вкладка очереди колонки («Пришёл», «В чате»): ОДНО чтение (шапка + столбец id одним
    batch_get) и один batch_update на все найденные строки. Возвращает найденные id. Нет
    колонки `header_name` — ничего не найдено (решает вызывающий: откат на главный лист или
    «не найден»), другие колонки не трогаются. Дубли строк одного id — пишем в последнюю, как
    `_update_cell_in_row_range`."""
    header, col1 = sheet.batch_get(["1:1", "A:A"])
    header = [str(h).strip() for h in (header[0] if header else [])]
    if header_name not in header:
        return set()
    col = header.index(header_name) + 1
    updates: dict[str, dict] = {}
    for row_idx, cells in enumerate(list(col1)[1:], start=2):  # skip header
        key = str(cells[0]).strip() if cells else ""
        if key in id_to_value:
            a1 = gspread.utils.rowcol_to_a1(row_idx, col)
            updates[key] = {"range": a1, "values": [[id_to_value[key]]]}
    if updates:
        sheet.batch_update(list(updates.values()), value_input_option=_RAW)
    return set(updates)


def _write_arrived_on_sheet(sheet, id_to_value: dict[str, str]) -> set[str]:
    """Очередь «Пришёл» — тонкая обёртка над `_write_column_on_sheet`."""
    return _write_column_on_sheet(sheet, ARRIVED_HEADER, id_to_value)


def _write_column_sync(header_name: str, id_to_value: dict[str, str],
                       tab_by_id: dict[str, str | None]) -> dict:
    """Очередь колонки: группы по вкладке (как `_bulk_update_status_sync`), не найденные на
    городской вкладке — вторым проходом на главный лист (старые строки до разбивки по
    городам). Сбой вкладки (сеть/API) — её id в `failed` с текстом ошибки, остальные вкладки
    пишутся дальше. Возвращает {"written": set, "missing": set, "failed": {id: str}}."""
    groups: dict[str, dict[str, str]] = {}
    for key, value in id_to_value.items():
        groups.setdefault(tab_by_id.get(key) or "", {})[key] = value
    written: set[str] = set()
    failed: dict[str, str] = {}
    to_main: dict[str, str] = dict(groups.pop("", {}))
    for tab_name, part in groups.items():
        try:
            # НЕ _get_named_sheet: тот создаёт пустую вкладку на промахе (инцидент 05.09 —
            # переименованная вкладка -> бот завёл новую). Нет вкладки — второй проход на
            # главный лист, как у строки, не найденной на вкладке. Кэшированный хэндл значит,
            # что вкладка уже существовала, — берём его без лишних запросов метаданных.
            _scope_tab_caches()
            sheet = _named_sheets.get(tab_name) or _open_named_or_main_sync(tab_name)
            found = _write_column_on_sheet(sheet, header_name, part) if sheet is not None else set()
        except Exception as e:
            _reset_named_sheet_cache(tab_name)
            failed |= {k: f"{tab_name}: {e}" for k in part}
            continue
        written |= found
        to_main |= {k: v for k, v in part.items() if k not in found}
    missing: set[str] = set()
    if to_main:
        try:
            found = _write_column_on_sheet(_get_sheet(), header_name, to_main)
            written |= found
            missing = set(to_main) - found
        except Exception as e:
            _reset_sheet_cache()
            failed |= {k: str(e) for k in to_main}
    return {"written": written, "missing": missing, "failed": failed}


def _write_arrivals_sync(id_to_value: dict[str, str], tab_by_id: dict[str, str | None]) -> dict:
    """Очередь «Пришёл» — тонкая обёртка над `_write_column_sync`."""
    return _write_column_sync(ARRIVED_HEADER, id_to_value, tab_by_id)


async def write_column_batch(header_name: str, id_to_value: dict[int, str]) -> dict:
    """Пачка очереди колонки (`services/sheets/sheet_arrival_sync.py`, `services/sheets/sheet_chat_sync.py`):
    `{telegram_id: значение}` -> {"written": set[int], "missing": set[int], "failed": {int: str}}.
    Вкладка каждого делегата — `_resolve_status_tab`, то же правило, что у точечной записи.
    Бросает, только если сломалось всё до похода в лист (разбор вызывающий считает сбоем всей
    пачки)."""
    tab_by_id: dict[str, str | None] = {}
    for tid in id_to_value:
        tab_by_id[str(tid)] = await _resolve_status_tab(int(tid))
    res = await asyncio.to_thread(
        _write_column_sync, header_name, {str(k): v for k, v in id_to_value.items()}, tab_by_id,
    )
    if res["written"]:
        _note_write(True)
    if res["failed"]:
        _note_write(False)
    return {
        "written": {int(k) for k in res["written"]},
        "missing": {int(k) for k in res["missing"]},
        "failed": {int(k): v for k, v in res["failed"].items()},
    }


async def write_arrivals_batch(id_to_value: dict[int, str]) -> dict:
    """Пачка очереди «Пришёл» — тонкая обёртка над `write_column_batch`."""
    return await write_column_batch(ARRIVED_HEADER, id_to_value)


def _update_row_by_id_in_range(sheet, telegram_id: int, row: list) -> bool:
    """Point single-row update (D-16): col1 scan with the same normalization as
    _update_status_in_row_range (`(val or "").strip()`, header row skipped), then ONE
    `sheet.update` call over the whole matched row — never update_cell in a loop, never
    rebuild. Width is exactly len(row); the frozen header and every other row are untouched.

    Инцидент 13.09: при нескольких строках с одним telegram_id пишем в ПОСЛЕДНЮЮ совпавшую
    строку — последняя подача самая свежая, и это ровно та строка, которую оставляет
    `_dedupe_sheet_sync`; обновлять все совпадения дороже по квоте API и маскирует сам факт
    дублей."""
    target = str(telegram_id)
    col1 = sheet.col_values(1)
    last_idx = None
    for row_idx, val in enumerate(col1[1:], start=2):  # skip header
        if (val or "").strip() == target:
            last_idx = row_idx
    if last_idx is None:
        return False
    end = gspread.utils.rowcol_to_a1(last_idx, len(row))
    sheet.update(values=[row], range_name=f"A{last_idx}:{end}", value_input_option=_RAW)
    return True


def _sheet_header_row(sheet) -> list[str]:
    """Row 1, stripped — same normalization `_ensure_named_header_sync` uses to compare an
    existing header against the expected one."""
    return [str(h).strip() for h in sheet.row_values(1)]


def _headers_compatible(a: list[str], b: list[str]) -> bool:
    """Одна шапка — те же колонки в том же порядке. Хвостовые пустые ячейки не считаются, и
    шапка, отстающая на колонки в КОНЦЕ, тоже совместима: бот при старте дописывает новые
    колонки в хвост шапки (не в середину), вкладка, до которой дописывание ещё не дошло, пишется
    теми же позициями, лишняя хвостовая ячейка просто ляжет правее."""
    def trim(h):
        h = list(h)
        while h and not h[-1]:
            h.pop()
        return h
    a, b = trim(a), trim(b)
    if not a or not b:
        return False
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return long_[:len(short)] == short


def _row_id_present(sheet, telegram_id: int) -> bool:
    """Col1 membership check only (no write) — used while scanning candidate tabs during the
    cross-tab search below, where we must know IF a tab has the row before deciding whether to
    touch it at all."""
    target = str(telegram_id)
    return any((v or "").strip() == target for v in sheet.col_values(1)[1:])  # skip header


def _update_row_by_id_sync(
    tab_name: str | None, telegram_id: int, row: list, expected_header: list[str] | None = None,
    service_titles: set[str] | None = None,
) -> tuple[str, list[str]]:
    """One attempt. Returns `(code, extra)` — never a bare bool (сознательно шире контракта —
    см. update_row_by_id's docstring for why): code is "updated" | "not_found" | "ambiguous";
    `extra` is the list of matched tab titles for "ambiguous" (used only by the async wrapper's
    admin alert), `[]` otherwise.

    Координатор 25.09 (памятка standalone-script-sheet-traps находка 2 / lost-applications-260914
    находка 2): раньше промах на именованной вкладке ВСЕГДА откатывался на главный лист и писал
    туда чужой строкой — при переносе города это тихо перезаписывало Московскую строку колонками
    другого города. Теперь:

    1. Целевая вкладка открывается СТРОГО по реальному списку (`_open_named_or_main_sync` /
       `_get_sheet()` для tab_name=None) — никогда не создаётся (это была отдельная дыра:
       _get_named_sheet заводит пустую вкладку на промахе, D-11's auto-create предназначен для
       append, не для «просто посмотреть»).
    2. Нет на целевой (или целевой ещё нет) — ищем по ВСЕМ реально существующим вкладкам, чья
       шапка (row 1, точное совпадение порядка и состава колонок — позиционная запись иначе
       легла бы не под те заголовки) совпадает с шапкой целевой вкладки, а если целевой нет —
       с `expected_header` (заголовки, которые получила бы свежесозданная вкладка; передаёт
       вызывающий, знающий трек/город — сам sheets.py его не считает, чтобы не тянуть
       handlers.registration). Нет `expected_header` и целевой нет — сравнивать не с чем,
       "not_found" сразу (безопасный дефолт: вызывающий добавит строку на свою обычную
       вкладку, как и раньше этого фикса).
    3. Ровно одно совпадение — обновляем ЕГО, а не целевую (тем же update, что и «нашли сразу»).
       Больше одного — "ambiguous": НИЧЕГО не пишем (не угадываем, какая строка свежее)."""
    if tab_name is None:
        target = _get_sheet()  # raises if unconfigured — propagates for the retry loop, unchanged
    else:
        target = _open_named_or_main_sync(tab_name)  # real worksheet or None; NEVER creates

    if target is not None:
        if expected_header and expected_header[0] == "ID Telegram":
            actual = _sheet_header_row(target)
            if actual != expected_header:
                _check_registration_header(actual, expected_header, bool(target.col_values(1)[1:]))
                if tab_name is None:
                    _ensure_header_sync(expected_header)
                else:
                    _ensure_named_header_sync(tab_name, expected_header)
                if _sheet_header_row(target) != expected_header:
                    raise SheetSchemaMismatch("Не удалось подтвердить столбцы анкеты")
        if _update_row_by_id_in_range(target, telegram_id, row):
            return "updated", []
        reference_header = _sheet_header_row(target)
    elif expected_header:
        reference_header = [str(h).strip() for h in expected_header]
    else:
        reference_header = None

    if reference_header is None:
        logger.warning(
            f"update_row_by_id: telegram_id={telegram_id} not found — tab {tab_name!r} doesn't "
            "exist yet and no expected header was given, skipping the cross-tab search"
        )
        return "not_found", []

    target_title = target.title if target is not None else None
    candidates = []
    schema_conflict: list[str] = []
    registration = bool(expected_header and expected_header[0] == "ID Telegram")
    for ws in _all_worksheets_sync():
        title = getattr(ws, "title", None)
        if target_title is not None and title == target_title:
            continue  # уже проверили выше
        if is_generated_archive_title(title):
            continue
        if service_titles is not None and title in service_titles:
            continue
        try:
            other_header = _sheet_header_row(ws)
            if registration:
                # Служебный лист без шапки анкеты сюда не попадает. Другая шапка анкеты с тем же
                # id — не «строки нет». Список служебных вкладок, если он есть, их исключает.
                # Если список не прочитан — всё равно не пропускаем проверку id.
                if not other_header or other_header[0] != "ID Telegram":
                    continue
                if other_header != reference_header:
                    if _row_id_present(ws, telegram_id):
                        schema_conflict.append(title or "?")
                    continue
            elif not _headers_compatible(other_header, reference_header):
                continue
            matched = _row_id_present(ws, telegram_id)
        except Exception as e:
            logger.warning(
                f"update_row_by_id: skipping tab {title!r} during cross-tab "
                f"search for telegram_id={telegram_id}: {e}"
            )
            continue
        if matched:
            candidates.append(ws)

    if schema_conflict:
        titles = list(schema_conflict)
        titles.extend(getattr(ws, "title", "?") for ws in candidates)
        logger.warning(
            f"update_row_by_id: telegram_id={telegram_id} already on "
            f"{', '.join(map(repr, titles))} with a different registration header — "
            f"refusing a second row for tab {tab_name!r}"
        )
        return "ambiguous", titles

    if not candidates:
        logger.warning(
            f"update_row_by_id: telegram_id={telegram_id} not found on tab {tab_name!r} "
            "or any header-compatible tab"
        )
        return "not_found", []
    if len(candidates) > 1:
        titles = [getattr(ws, "title", "?") for ws in candidates]
        logger.warning(
            f"update_row_by_id: telegram_id={telegram_id} matched on {len(candidates)} "
            f"header-compatible tabs ({', '.join(map(repr, titles))}) for tab {tab_name!r} — "
            "refusing to write"
        )
        return "ambiguous", titles

    if _update_row_by_id_in_range(candidates[0], telegram_id, row):
        return "updated", []
    # Строку успели удалить между поиском и записью — пусть вызывающий допишет её как обычно.
    return "not_found", []


async def _service_tab_titles() -> set[str] | None:
    """Имена служебных вкладок. None — список не прочитан; чужая шапка анкеты всё равно блокирует запись."""
    try:
        from services.sheets.sheet_reconcile import _known_non_delegate_tab_titles
        return set(await _known_non_delegate_tab_titles())
    except Exception as e:
        logger.warning(f"update_row_by_id: service tabs unread ({e})")
        return None


async def update_row_by_id(
    tab_name: str | None, telegram_id: int, row: list, expected_header: list[str] | None = None,
) -> bool:
    """Точечное обновление строки делегата по telegram_id вместо второй строки-append (D-16):
    правка анкеты в Mini App обновляет ту же строку таблицы, а не дублирует её.

    Контракт возврата (координатор 25.09 — раньше промах на именованной вкладке тихо откатывался
    на главный лист и перезаписывал чужую строку, см. `_update_row_by_id_sync`'s docstring):
    - `True` — вызывающему БОЛЬШЕ НЕЧЕГО ДЕЛАТЬ: строка либо найдена и обновлена (на целевой
      вкладке или на единственной другой вкладке с той же шапкой), либо запись сознательно
      отказана как опасная (совпадение сразу на нескольких вкладках, либо тот же id на другой
      вкладке анкеты с другой шапкой) — админы уже предупреждены
      (`_alert_row_ambiguous`), делать append здесь было бы ВТОРЫМ, лишним дублем.
    - `False` — строка не найдена нигде безопасно проверяемом месте: вызывающий делает append по
      своей обычной логике (план 21-08), это НЕ изменилось этим фиксом — append остаётся
      единственным местом, где решение «дописать или нет» реально принимается.

    При регистрации expected_header задаёт порядок ячеек. На несовместимой вкладке
    или после исчерпания попыток чтения SheetSchemaMismatch останавливает запись,
    чтобы ошибка проверки не превратилась в добавление второй строки."""
    if not _sheet_target.sheets_enabled():
        logger.warning("Google Sheet ID or Credentials not set. Skipping row update.")
        return False

    service_titles = None
    if expected_header and expected_header[0] == "ID Telegram":
        service_titles = await _service_tab_titles()

    for attempt in range(MAX_RETRIES):
        try:
            code, titles = await asyncio.to_thread(
                _update_row_by_id_sync, tab_name, telegram_id, row, expected_header, service_titles,
            )
            if code == "ambiguous":
                await _alert_row_ambiguous(telegram_id, titles)
                return True
            if code == "updated":
                _note_write(True)
            return code == "updated"
        except SheetSchemaMismatch:
            _note_write(False)
            await _alert_admins_sheet_failure("проверьте столбцы анкеты и вкладку таблицы")
            raise
        except MainTabMissing as e:
            await _give_up_missing_main_tab(e)
            return False
        except Exception as e:
            _reset_sheet_cache()
            delay = RETRY_DELAYS[attempt] if attempt < len(RETRY_DELAYS) else RETRY_DELAYS[-1]
            logger.warning(
                f"Sheet update_row_by_id attempt {attempt + 1}/{MAX_RETRIES} failed for "
                f"telegram_id={telegram_id}: {e}. Retrying in {delay}s..."
            )
            await asyncio.sleep(delay)

    if expected_header and expected_header[0] == "ID Telegram":
        _note_write(False)
        await _alert_admins_sheet_failure("не удалось проверить строку анкеты")
        raise SheetSchemaMismatch("Не удалось проверить строку анкеты")
    logger.error(f"Failed to update row after {MAX_RETRIES} attempts for telegram_id={telegram_id}")
    _note_write(False)
    await _alert_admins_sheet_failure(f"обновление строки, telegram_id={telegram_id}")
    return False


def _bulk_update_status_row_range(sheet, wanted: set[str], id_to_label: dict[str, str]) -> tuple[int, set[str]]:
    """Shared batch_update pass for one worksheet: writes every id in `wanted` that's found on
    this sheet's col1, one batch_update for the whole sheet. Returns (updated_count, found_ids).

    Инцидент 13.09: при нескольких строках с одним telegram_id пишем ТОЛЬКО в последнюю
    совпавшую — та же причина, что и в точечных хелперах выше (последняя подача самая
    свежая, это строка, которую оставляет `_dedupe_sheet_sync`; писать во все дубли дороже
    по квоте и маскирует сам факт дублей). `updated_count` — число УНИКАЛЬНЫХ id, записанных
    на этом листе, а не число совпавших строк."""
    status_col = _status_col_index(sheet)  # 0-based
    if status_col < 0:
        return 0, set()
    col1 = sheet.col_values(1)
    updates_by_key: dict[str, dict] = {}
    for row_idx, val in enumerate(col1[1:], start=2):  # skip header
        key = (val or "").strip()
        if key in wanted:
            a1 = gspread.utils.rowcol_to_a1(row_idx, status_col + 1)
            updates_by_key[key] = {"range": a1, "values": [[id_to_label[key]]]}  # последнее совпадение затирает предыдущее
    updates = list(updates_by_key.values())
    found = set(updates_by_key.keys())
    if updates:
        sheet.batch_update(updates, value_input_option=_RAW)
    return len(updates), found


def _bulk_update_status_sync(id_to_label: dict[str, str], tab_by_id: dict[str, str | None]) -> int:
    """Groups ids by their resolved tab (tab_by_id, resolved async by the caller via
    _resolve_status_tab) and does ONE batch_update per tab (quota-friendly for mass-approve
    across several cities at once) — mirrors _update_status_in_sheet_sync's per-tab-then-main
    fallback, just batched. Ids whose resolved (non-main) tab doesn't have their row fall back to
    a second batch_update pass on the main sheet (legacy rows written before city routing
    existed). A tab lookup failure (network/API) is logged and skipped rather than aborting the
    whole batch — one bad city tab must not zero out status sync for every other city.
    Returns the total number of cells updated."""
    groups: dict[str, list[str]] = {}
    for key in id_to_label:
        groups.setdefault(tab_by_id.get(key) or "", []).append(key)

    total = 0
    fallback_ids: set[str] = set()
    for tab_name, ids in groups.items():
        wanted = set(ids)
        try:
            sheet = _get_named_sheet(tab_name) if tab_name else _get_sheet()
            updated, found = _bulk_update_status_row_range(sheet, wanted, id_to_label)
            total += updated
            missing = wanted - found
        except Exception as e:
            logger.warning(f"_bulk_update_status_sync: tab {tab_name!r} failed, deferring to main-sheet fallback: {e}")
            missing = wanted
        if missing and tab_name:  # non-main tab only — main was already the attempt above
            fallback_ids |= missing
        elif missing:
            for key in missing:
                logger.warning(f"bulk_update_status_in_sheet: telegram_id={key} not found on the main sheet")

    if fallback_ids:
        updated, found = _bulk_update_status_row_range(_get_sheet(), fallback_ids, id_to_label)
        total += updated
        for key in fallback_ids - found:
            logger.warning(f"bulk_update_status_in_sheet: telegram_id={key} not found on any resolved tab or the main sheet")

    return total


def _rebuild_main_sheet_sync(headers: list[str], rows: list[list], dropdown=None) -> int:
    """Полная пересборка листа данных: очистить, записать шапку + все строки в текущем
    порядке колонок, применить выпадашку/цвета к «Статус». Выравнивает старые строки после
    смены порядка колонок."""
    sheet = _get_sheet()
    if sheet.col_count < len(headers):
        sheet.add_cols(len(headers) - sheet.col_count)
    sheet.clear()
    values = [headers] + [list(r) for r in rows]
    sheet.update(values=values, range_name="A1", value_input_option=_RAW)
    try:
        _apply_status_formatting_sync(sheet, len(rows), dropdown)
    except Exception as e:
        logger.warning(f"apply_status_formatting failed (skipping): {e}")
    return len(rows)


async def update_status_in_sheet(telegram_id: int, label: str) -> bool:
    """Fail-soft автосинк статуса заявки в таблицу. True если ячейка обновлена.

    Quick 260819-sst: resolves the delegate's city tab (_resolve_status_tab, same routing as
    the live append) BEFORE the asyncio.to_thread hop — get_user/city_tab_base/tab_suffix need
    a running event loop, which the sync worker thread does not have."""
    if not _sheet_target.sheets_enabled():
        return False
    try:
        tab_name = await _resolve_status_tab(telegram_id)
        ok = await asyncio.to_thread(_update_status_in_sheet_sync, telegram_id, label, tab_name)
        _note_write(True)
        return ok
    except Exception as e:
        _reset_sheet_cache()
        _note_write(False)
        logger.warning(f"update_status_in_sheet({telegram_id}) failed: {e}")
        return False


async def bulk_update_status_in_sheet(id_to_label: dict[str, str]) -> int:
    """Fail-soft массовый автосинк статусов (одобрить все). Возвращает число обновлённых
    ячеек или -1 при ошибке.

    Quick 260819-sst: resolves every id's city tab (_resolve_status_tab) up front, then groups
    by tab for a single batch_update per tab — same reasoning as update_status_in_sheet above."""
    if not id_to_label or not _sheet_target.sheets_enabled():
        return -1
    try:
        tab_by_id: dict[str, str | None] = {}
        for key in id_to_label:
            try:
                tid = int(key)
            except (TypeError, ValueError):
                tab_by_id[key] = None
                continue
            tab_by_id[key] = await _resolve_status_tab(tid)
        n = await asyncio.to_thread(_bulk_update_status_sync, id_to_label, tab_by_id)
        _note_write(True)
        return n
    except Exception as e:
        _reset_sheet_cache()
        _note_write(False)
        logger.warning(f"bulk_update_status_in_sheet failed: {e}")
        return -1


async def rebuild_main_sheet(headers: list[str], rows: list[list]) -> int:
    """Fail-soft полная пересборка листа данных. Возвращает число строк, REFUSED_UNPINNED_TAB
    (-2) если основная вкладка не задана явно (ни bot_settings.main_sheet_tab, ни
    GOOGLE_SHEET_TAB), или -1 при ошибке.

    Quick task 260813 (tightened 260815-3hw): this is the operation that CLEARS the resolved
    worksheet before rewriting it (_rebuild_main_sheet_sync -> sheet.clear()) — the single most
    destructive Sheets call in this module. Position (sh.sheet1) is NEVER consulted by
    _get_sheet() (see its docstring — the live spreadsheet's first tab is «STATISTICS», a
    manager-maintained formulas sheet). Wiping is refused until an admin explicitly names the
    tab (bot_settings.main_sheet_tab from «📄 Вкладки таблицы», or GOOGLE_SHEET_TAB in .env), at
    which point _get_sheet() targets it by name unambiguously."""
    if not _sheet_target.sheets_enabled():
        return -1
    if not await _tab_explicitly_configured():
        logger.warning("rebuild_main_sheet refused: main tab not set (bot_settings.main_sheet_tab / GOOGLE_SHEET_TAB)")
        return REFUSED_UNPINNED_TAB
    dropdown = None
    try:
        from database.db import get_setting
        if await get_setting("apps_waitlist_enabled") == "on":
            dropdown = status_dropdown_values(True)
    except Exception as e:
        logger.warning(f"rebuild_main_sheet: тумблер листа ожидания не прочитан ({e})")
    try:
        if dropdown is None:
            n = await asyncio.to_thread(_rebuild_main_sheet_sync, headers, rows)
        else:
            n = await asyncio.to_thread(_rebuild_main_sheet_sync, headers, rows, dropdown)
        _note_write(True)
        return n
    except Exception as e:
        _reset_sheet_cache()
        _note_write(False)
        logger.error(f"rebuild_main_sheet failed: {e}")
        return -1


# --- Phase 5 (D-11/D-12, plan 05-06): incremental append to a SECOND, admin-named tab ------
# `append_to_sheet` above is hardcoded to the single cached `_sheet` global (the main tab); the
# party tab needs the exact same incremental-append shape but keyed by an arbitrary tab name.
# `sync_named_worksheet` (above) already targets an arbitrary tab but does a FULL OVERWRITE —
# wrong shape for per-registration appends. Do not repurpose either — add a parallel cache.

# Second cache, keyed by tab name, mirroring _sheet/_sheet_lock exactly (same TOCTOU rationale
# at WR-05 above — sheet ops run across worker threads via asyncio.to_thread).
_named_sheets: dict[str, object] = {}
_named_sheets_lock = threading.Lock()

# Квик 260914-k74: отметка «заголовок этой вкладки уже сверен в этом процессе» — одно add/один
# lookup по set, отдельный лок не нужен (тот же посыл, что у fast-path чтения _named_sheets
# выше). Сбрасывается вместе с кэшем листа в _reset_named_sheet_cache — иначе после
# пересоздания воркшита заголовок больше никогда не проверится.
_header_checked_tabs: set[str] = set()

# Оба кэша выше — вкладки ОДНОЙ таблицы: ID, под который они собраны. Суперадмин сменил
# таблицу в боте («🔗 Какая таблица») — резолвер вернул другой ID, и кэши очищаются при первом
# же обращении: вкладки и сверенные шапки старого файла не живут до рестарта. Так же
# переключается и процесс Mini App — ему никто кэш не сбрасывает, он видит новый ID сам.
_tab_caches_for_id: str | None = None


def _scope_tab_caches() -> None:
    global _tab_caches_for_id
    sid = _sheet_target.sheet_id()
    if sid == _tab_caches_for_id:
        return
    with _named_sheets_lock:
        if _tab_caches_for_id is not None:
            _named_sheets.clear()
            _header_checked_tabs.clear()
        _tab_caches_for_id = sid


def _get_named_sheet(tab_name: str):
    """Lazy double-checked-lock cache keyed by tab name (mirrors _get_sheet). Auto-creates the
    tab on WorksheetNotFound (D-11: the party tab needs no manual setup)."""
    _scope_tab_caches()
    if tab_name in _named_sheets:
        return _named_sheets[tab_name]
    with _named_sheets_lock:
        if tab_name in _named_sheets:
            return _named_sheets[tab_name]
        gc = _gspread_client()
        sh = gc.open_by_key(_sheet_target.sheet_id())
        try:
            ws = sh.worksheet(tab_name)
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(title=tab_name, rows=1000, cols=30)
        _named_sheets[tab_name] = ws
        return ws


def _reset_named_sheet_cache(tab_name: str):
    _named_sheets.pop(tab_name, None)
    _header_checked_tabs.discard(tab_name)


def _append_to_named_sheet_sync(tab_name: str, data: list):
    _get_named_sheet(tab_name).append_row(data, value_input_option=_RAW)


async def append_to_named_sheet(tab_name: str, data: list, headers: list[str] | None = None):
    """Fire-and-forget row append to a named (non-main) tab. Mirrors append_to_sheet's
    retry/backoff loop verbatim — same MAX_RETRIES/RETRY_DELAYS, same fail-soft posture.
    WR-06: log only the id + tab name, never the full row (party rows carry phone/allergy PII).

    Инцидент 13.09: короткая форма Питера создала именованную вкладку «СПб Акция» без строки
    заголовков (_get_named_sheet делает add_worksheet и заголовок не пишет вовсе) — первая
    строка данных легла в строку 1, _status_col_index вернул -1, статусы 27 одобренных не
    проставились (20 WARNING «update_status_in_sheet … not found on tab» в логах). `headers`
    (опционален, `None` — прежнее поведение байт-в-байт) сверяется РОВНО один раз на вкладку за
    процесс: успешная сверка отмечается в `_header_checked_tabs`, сбой сверки — fail-soft,
    отметка не ставится, но строка данных всё равно аппендится."""
    if not _sheet_target.sheets_enabled():
        logger.warning(f"Google Sheet ID or Credentials not set. Skipping named sheet export (tab={tab_name!r}).")
        return

    _scope_tab_caches()
    if headers and tab_name not in _header_checked_tabs:
        try:
            await asyncio.to_thread(_ensure_named_header_sync, tab_name, headers)
            _header_checked_tabs.add(tab_name)
        except SheetSchemaMismatch:
            logger.exception("Skipping registration append to %r", tab_name)
            _note_write(False)
            return
        except Exception as e:
            if headers[0] == "ID Telegram":
                _reset_named_sheet_cache(tab_name)
                _note_write(False)
                await _alert_admins_sheet_failure("не удалось подтвердить столбцы вкладки")
                return
            logger.warning(f"append_to_named_sheet: header check failed for tab {tab_name!r} (appending row anyway): {e}")
            _reset_named_sheet_cache(tab_name)

    def _open_named():
        return _get_named_sheet(tab_name)

    for attempt in range(MAX_RETRIES):
        if attempt and await _retry_append_already_there(data, _open_named):
            logger.info(
                f"Named sheet ({tab_name!r}) append retry skipped: "
                f"telegram_id={(data[0] if data else '?')!r} already on the sheet"
            )
            _note_write(True)
            return
        try:
            await asyncio.to_thread(_append_to_named_sheet_sync, tab_name, data)
            logger.info(f"Successfully appended row for telegram_id={(data[0] if data else '?')!r} to tab {tab_name!r}")
            _note_write(True)
            return
        except Exception as e:
            _reset_named_sheet_cache(tab_name)
            delay = RETRY_DELAYS[attempt] if attempt < len(RETRY_DELAYS) else RETRY_DELAYS[-1]
            logger.warning(f"Named sheet ({tab_name!r}) append attempt {attempt + 1}/{MAX_RETRIES} failed: {e}. Retrying in {delay}s...")
            await asyncio.sleep(delay)

    logger.error(f"Failed to append to tab {tab_name!r} after {MAX_RETRIES} attempts for telegram_id={(data[0] if data else '?')!r}")
    _note_write(False)
    await _alert_admins_sheet_failure(f"вкладка {tab_name!r}, telegram_id={(data[0] if data else '?')!r}")


def _ensure_named_header_sync(tab_name: str, headers: list[str]):
    """Mirror _ensure_header_sync exactly, targeting the named tab."""
    sheet = _get_named_sheet(tab_name)
    if sheet.col_count < len(headers):
        sheet.add_cols(len(headers) - sheet.col_count)
    col1 = sheet.col_values(1)
    if not col1:
        sheet.append_row(headers, value_input_option=_RAW)
        return
    first = (col1[0] or "").strip()
    if first.lstrip("-").isdigit():
        sheet.insert_row(headers, 1, value_input_option=_RAW)
        return
    current = [h.strip() for h in sheet.row_values(1)]
    _check_registration_header(current, headers, len(col1) > 1)
    if current != headers:
        end = gspread.utils.rowcol_to_a1(1, len(headers))
        sheet.update(values=[headers], range_name=f"A1:{end}", value_input_option=_RAW)


async def named_sheet_exists(tab_name: str | None) -> bool:
    """Есть ли вкладка среди реальных (НИКОГДА не создаёт). Fail-soft: нет таблицы/ключей или
    сбой API -> False (вызывающий тогда просто не трогает вкладку)."""
    if not tab_name or not _sheet_target.sheets_enabled():
        return False
    try:
        return await asyncio.to_thread(_open_named_or_main_sync, tab_name) is not None
    except Exception as e:
        logger.warning(f"named_sheet_exists({tab_name!r}) failed: {e}")
        return False


async def ensure_named_sheet_header(tab_name: str, headers: list[str]):
    """Fail-soft, mirrors ensure_sheet_header but targets a named tab."""
    if not _sheet_target.sheets_enabled():
        return
    try:
        await asyncio.to_thread(_ensure_named_header_sync, tab_name, headers)
        return True
    except Exception as e:
        _reset_named_sheet_cache(tab_name)
        logger.warning(f"ensure_named_sheet_header({tab_name!r}) failed (skipping): {e}")
        return False


# --- Quick 260825-ldi: incremental read/append for a named tab, mirroring get_existing_sheet_ids
# / append_rows_to_sheet (main tab) but keyed by tab name. Needed by handlers/settings/admin_settings.py's
# «🔄 Синхронизация» (sync_sheet), which used to always dozapisyvat missing rows into the main
# tab even for delegates whose city routes them to a named tab -- the fix loops over city tabs and
# needs read+append primitives that don't abort the whole sync when a single tab misbehaves.

def _named_existing_ids_sync(tab_name: str) -> set[int]:
    sheet = _get_named_sheet(tab_name)
    col_values = sheet.col_values(1)
    ids = set()
    for v in col_values[1:]:
        try:
            ids.add(int(v))
        except (ValueError, TypeError):
            continue
    return ids


async def get_existing_named_sheet_ids(tab_name: str) -> set[int] | None:
    """Fail-soft read of column 1 (ids) on a named tab. Returns `None` — NOT `set()` — on any
    failure (missing credentials or API error): `None` means «could not read the tab», `set()`
    means «tab is empty». Collapsing those two into an empty set would make every delegate look
    missing and flood the tab with duplicates on the next sync -- exactly the bug this task
    fixes. Fail-soft (unlike get_existing_sheet_ids, which propagates) because this is called in
    a per-tab loop where one bad tab must not cancel the rest."""
    if not _sheet_target.sheets_enabled():
        return None
    try:
        return await asyncio.to_thread(_named_existing_ids_sync, tab_name)
    except Exception as e:
        _reset_named_sheet_cache(tab_name)
        logger.warning(f"get_existing_named_sheet_ids({tab_name!r}) failed: {e}")
        return None


def _append_rows_to_named_sheet_sync(tab_name: str, rows: list[list]):
    _get_named_sheet(tab_name).append_rows(rows, value_input_option=_RAW)


async def append_rows_to_named_sheet(tab_name: str, rows: list[list]) -> int:
    """Batch append to a named tab, mirroring append_rows_to_sheet. Returns `-1` — the tab-failed
    marker already used by the rebuild report (`f"{t}: {n if n >= 0 else '❌'}"`) — instead of
    raising, for the same per-tab-loop-must-not-abort reason as get_existing_named_sheet_ids
    above. No MAX_RETRIES/RETRY_DELAYS loop and no _alert_admins_sheet_failure: this is an
    admin-triggered batch op behind a button (the manager just re-taps «Синхронизация»), not a
    per-registration append where a silent retry matters; the sync report already tells the
    manager which tab to retry."""
    if not rows:
        return 0
    if not _sheet_target.sheets_enabled():
        return -1
    try:
        await asyncio.to_thread(_append_rows_to_named_sheet_sync, tab_name, rows)
        _note_write(True)
        return len(rows)
    except Exception as e:
        _reset_named_sheet_cache(tab_name)
        _note_write(False)
        logger.warning(f"append_rows_to_named_sheet({tab_name!r}) failed: {e}")
        return -1


# --- Quick 260815-3hw (Task 3): existing-tab confirm gate for the admin "📄 Вкладки таблицы" ---
# screen -- before saving a NEW name for a tab the bot actually WRITES to, warn the manager if
# that name already names an existing tab with data on it (CLAUDE.md: destructive operations
# need a confirmation naming the actual damage).

def _tab_row_count_sync(title: str) -> tuple[bool, int]:
    """Opens the spreadsheet fresh (does NOT touch the cached _sheet/_get_named_sheet handles --
    this is a read-only probe of an arbitrary title, unrelated to which tab is currently
    cached) and looks the title up by name. `(False, 0)` if the tab doesn't exist yet;
    `(True, N)` with N = number of filled rows (header included, one API call via
    get_all_values()) if it does."""
    gc = _gspread_client()
    sh = gc.open_by_key(_sheet_target.sheet_id())
    try:
        ws = sh.worksheet(title)
    except gspread.WorksheetNotFound:
        return (False, 0)
    return (True, len(ws.get_all_values()))


async def tab_row_count(title: str) -> tuple[bool, int] | None:
    """Fail-soft probe for the settings_edit_value confirm-gate (handlers/admin.py).

    Return contract (documented here because the three-way split matters — see this module's
    callers for exactly which UI branch each value drives):
    - `None` — could not check (Sheets integration off/unconfigured, API error, network
      failure). The caller must NOT block saving on this: an unreachable Sheets API is not a
      reason to refuse a settings change (registration must never depend on Sheets being up).
    - `(False, 0)` — the tab does not exist yet. Nothing to protect, save silently.
    - `(True, N)` — the tab exists with N rows. This is the only branch that should gate the
      save behind a confirmation, because N rows of REAL data could be overwritten/appended to.
    """
    if not _sheet_target.sheets_enabled():
        return None
    try:
        return await asyncio.to_thread(_tab_row_count_sync, title)
    except Exception as e:
        logger.warning(f"tab_row_count({title!r}) failed (treating as unknown): {e}")
        return None


# --- Quick 260919-mlu (Task 1): rename-in-place instead of orphaning the old tab ------------
# _get_named_sheet auto-creates a NEW empty tab on WorksheetNotFound when an admin just
# retypes a key's name — the old tab with real data is left an orphan (three generations of
# «Незавершённые» on prod). The main tab does not: _get_sheet refuses a missing configured
# name instead of add_worksheet. gspread.Worksheet.update_title() renames a tab in-place,
# keeping its rows and letting Google fix in-sheet formula references itself.

def _list_worksheet_titles_sync() -> list[str]:
    gc = _gspread_client()
    sh = gc.open_by_key(_sheet_target.sheet_id())
    return [ws.title for ws in sh.worksheets() if not is_generated_archive_title(ws.title)]


async def list_worksheet_titles() -> list[str] | None:
    """Read-only probe (same fail-soft contract as `tab_row_count`, no admin alert on
    failure): `None` if Sheets integration is off/unconfigured or the API call fails; the
    list of every tab title in the spreadsheet, in sheet order, except generated
    restore copies (`Архив YYYYMMDD-HHMMSS …`), otherwise."""
    if not _sheet_target.sheets_enabled():
        return None
    try:
        return await asyncio.to_thread(_list_worksheet_titles_sync)
    except Exception as e:
        logger.warning(f"list_worksheet_titles() failed (treating as unknown): {e}")
        return None


def _rename_worksheet_sync(old: str, new: str) -> str:
    """Sync worker — opens the spreadsheet fresh (same posture as `_tab_row_count_sync`, does
    NOT touch the cached `_sheet`/`_named_sheets` handles itself; the async wrapper below does
    that once it knows the rename actually happened). Returns a string code, never raises:
    "ok" | "not_found" (no tab named `old`) | "duplicate" (a tab named `new` already exists —
    Google refuses two worksheets with the same title) | "error" (unexpected exception)."""
    gc = _gspread_client()
    sh = gc.open_by_key(_sheet_target.sheet_id())
    try:
        ws = sh.worksheet(old)
    except gspread.WorksheetNotFound:
        return "not_found"
    existing_titles = {w.title for w in sh.worksheets()}
    if new in existing_titles:
        return "duplicate"
    ws.update_title(new)
    return "ok"


async def rename_worksheet(old: str, new: str) -> str:
    """Fail-soft wrapper — NEVER raises (module-wide contract). Returns:
    "skipped" (old == new, or either name is empty — nothing to do), "ok", "not_found",
    "duplicate", or "error" (unexpected exception; admins are alerted — unlike the read-only
    probes above, this is a WRITE operation, a silent failure here leaves the manager thinking
    a rename happened when it didn't).

    On "ok" both the main-tab cache AND the named-tab cache (under both the old and the new
    title) are reset, so the very next write resolves the renamed tab by its new name instead
    of continuing to write through a stale cached handle."""
    if not old or not new or old == new:
        return "skipped"
    try:
        result = await asyncio.to_thread(_rename_worksheet_sync, old, new)
    except Exception as e:
        logger.error(f"rename_worksheet({old!r} -> {new!r}) failed: {e}")
        await _alert_admins_sheet_failure(f"переименование вкладки {old!r} → {new!r}")
        return "error"
    if result == "ok":
        _reset_sheet_cache()
        _reset_named_sheet_cache(old)
        _reset_named_sheet_cache(new)
    return result


# --- Phase 33 (delegate-card admin actions, перевод города между вкладками) -----------------
# `_get_named_sheet` AUTO-CREATES a tab it can't find (D-11, needed for registration writes) --
# a city-move DELETE must never spin up an empty tab from a typo'd/renamed name instead (памятка
# `standalone-script-sheet-traps`: находка 21.09, разовый скрипт завёл пустую вкладку на проде
# именно так). These helpers resolve strictly against the REAL worksheet list (`sh.worksheets()`,
# same source `list_worksheet_titles()` already reads above) and REFUSE instead of creating.
# `tab_name is None` means "the main sheet" (`_get_sheet()`'s own resolution — position is never
# guessed there either, see that function's docstring), mirroring every other tab_name-or-main
# helper in this module (`_resolve_status_tab` callers, `_update_row_by_id_sync`).

def _open_named_or_main_sync(tab_name: str | None):
    """Resolve a worksheet by name WITHOUT ever creating one on a miss. Returns `None` when
    `tab_name` is given but no such worksheet exists among the REAL tabs — never
    `gspread.WorksheetNotFound` (callers get a plain, checkable sentinel, same posture as
    `_tab_row_count_sync`'s `(False, 0)`)."""
    if is_generated_archive_title(tab_name):
        return None
    if tab_name is None:
        return _get_sheet()
    gc = _gspread_client()
    sh = gc.open_by_key(_sheet_target.sheet_id())
    try:
        ws = sh.worksheet(tab_name)
    except gspread.WorksheetNotFound:
        return None
    if is_generated_archive_title(getattr(ws, "title", None)):
        return None
    return ws


def _all_worksheets_sync() -> list:
    """Fresh `sh.worksheets()` — real handles (not just titles, unlike
    `_list_worksheet_titles_sync`), NEVER creates. Sole caller today: `_update_row_by_id_sync`'s
    cross-tab search (координатор 25.09) — it needs each candidate's header AND col1, which a
    plain title list can't give without a second round-trip per tab."""
    try:
        # Уже открытая таблица главного листа — без нового входа и open_by_key на каждый промах.
        return _get_sheet().spreadsheet.worksheets()
    except Exception:
        gc = _gspread_client()
        sh = gc.open_by_key(_sheet_target.sheet_id())
        return sh.worksheets()


def _id_cell_text(value) -> str:
    """Текст ячейки столбца id для сравнения с telegram_id. Число из API не роняет `.strip()`,
    ведущий апостроф старых выгрузок и пробелы разряда («123 456 789», «123.0») не прячут строку."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, float) and value.is_integer():
        text = str(int(value))
    elif isinstance(value, int):
        text = str(value)
    else:
        text = str(value).strip()
    if text.startswith("'"):
        text = text[1:].strip()
    compact = text.replace(" ", "").replace("\u00a0", "")
    if compact.endswith(".0") and compact[:-2].lstrip("-").isdigit():
        compact = compact[:-2]
    return compact


def _matching_row_indexes(col1, telegram_id: int) -> list[int]:
    """1-based номера строк столбца 1 с этим telegram_id. Первая строка — шапка и пропускается,
    кроме вкладки без шапки: первая ячейка сама id (инцидент «СПб Акция» без заголовков)."""
    if not col1:
        return []
    first = _id_cell_text(col1[0])
    headerless = bool(first) and first.lstrip("-").isdigit()
    cells = col1 if headerless else col1[1:]
    start = 1 if headerless else 2
    target = str(telegram_id)
    return [i for i, v in enumerate(cells, start=start) if _id_cell_text(v) == target]


def _find_rows_by_id_sync(tab_name: str | None, telegram_id: int) -> list[int] | None:
    """1-based row indices on `tab_name` (or the main sheet) matching `telegram_id` in column 1.
    Header row is skipped unless the tab has no header. `None` if a NAMED tab doesn't exist —
    callers must not conflate that with `[]` (an existing tab with zero matching rows)."""
    sheet = _open_named_or_main_sync(tab_name)
    if sheet is None:
        return None
    return _matching_row_indexes(sheet.col_values(1), telegram_id)


async def find_rows_by_id(tab_name: str | None, telegram_id: int) -> list[int] | None:
    """Fail-soft read-only probe (same contract as `tab_row_count`): `None` on a missing named
    tab, unconfigured Sheets, or an API error; otherwise the list of matching row indices
    (possibly empty)."""
    if not _sheet_target.sheets_enabled():
        return None
    try:
        return await asyncio.to_thread(_find_rows_by_id_sync, tab_name, telegram_id)
    except Exception as e:
        logger.warning(f"find_rows_by_id({tab_name!r}, {telegram_id}) failed: {e}")
        return None


def _delete_row_by_id_sync(tab_name: str | None, telegram_id: int) -> str:
    """Deletes the row matching `telegram_id` in column 1 of `tab_name` (or the main sheet).
    Returns a string code, never raises: "ok" | "not_found_tab" (named tab doesn't exist — NEVER
    auto-created) | "not_found_row" (tab exists, no matching row) | "duplicate" (more than one
    match — refuses; a city-move caller must not guess which row to drop, same posture as
    `dedupe_sheet_by_id`'s own dedupe-first requirement)."""
    sheet = _open_named_or_main_sync(tab_name)
    if sheet is None:
        return "not_found_tab"
    matches = _matching_row_indexes(sheet.col_values(1), telegram_id)
    if not matches:
        return "not_found_row"
    if len(matches) > 1:
        return "duplicate"
    sheet.delete_rows(matches[0])
    return "ok"


def _delete_matching_rows_sync(tab_name: str | None, telegram_id: int, *, keep_last: bool) -> str:
    """Снимает строки этого id. `keep_last=False` — все. `keep_last=True` — все, кроме
    последней (её только что дописал перевод). Несколько строк одного id — один человек,
    угадывать нечего. Индексы снимаются снизу, чтобы удаление не сдвигало ещё не снятые."""
    sheet = _open_named_or_main_sync(tab_name)
    if sheet is None:
        return "not_found_tab"
    matches = _matching_row_indexes(sheet.col_values(1), telegram_id)
    if not matches:
        return "not_found_row"
    drop = matches[:-1] if keep_last else matches
    if not drop:
        return "ok"
    for row in sorted(drop, reverse=True):
        sheet.delete_rows(row)
    return "ok"


async def _delete_matching_rows(tab_name: str | None, telegram_id: int, *, keep_last: bool) -> str:
    if not _sheet_target.sheets_enabled():
        return "error"
    try:
        result = await asyncio.to_thread(
            _delete_matching_rows_sync, tab_name, telegram_id, keep_last=keep_last,
        )
    except Exception as e:
        logger.error(f"delete matching rows ({tab_name!r}, {telegram_id}) failed: {e}")
        _note_write(False)
        return "error"
    if result == "ok":
        _note_write(True)
        if tab_name is None:
            _reset_sheet_cache()
        else:
            _reset_named_sheet_cache(tab_name)
    return result


async def delete_all_rows_by_id(tab_name: str | None, telegram_id: int) -> str:
    """Все строки этого id на вкладке. Пустая вкладка — «not_found_row».
    Коды те же, что у `delete_row_by_id`, кроме «duplicate»: несколько строк здесь снимаются."""
    return await _delete_matching_rows(tab_name, telegram_id, keep_last=False)


async def keep_last_row_by_id(tab_name: str | None, telegram_id: int) -> str:
    """Оставляет одну, самую нижнюю строку этого id. Ровно одна строка — «ok» и без записи."""
    return await _delete_matching_rows(tab_name, telegram_id, keep_last=True)


async def delete_row_by_id(tab_name: str | None, telegram_id: int) -> str:
    """Fail-soft wrapper. "ok"/"not_found_tab"/"not_found_row"/"duplicate" from the sync worker,
    or "error" for unconfigured Sheets / an unexpected exception. Resets the relevant tab cache
    on "ok" only — nothing else in this module can have cached a handle whose row count just
    shifted."""
    if not _sheet_target.sheets_enabled():
        return "error"
    try:
        result = await asyncio.to_thread(_delete_row_by_id_sync, tab_name, telegram_id)
    except Exception as e:
        logger.error(f"delete_row_by_id({tab_name!r}, {telegram_id}) failed: {e}")
        _note_write(False)
        return "error"
    if result == "ok":
        _note_write(True)
        if tab_name is None:
            _reset_sheet_cache()
        else:
            _reset_named_sheet_cache(tab_name)
    return result


# --- Phase 33 review (R1): append that NEVER creates a tab ----------------------------------
# `append_to_named_sheet` above calls `_get_named_sheet`, which auto-creates the tab on a miss
# (D-11, needed at registration time — a delegate's first row must always land somewhere). A
# city-move APPEND must refuse instead, same posture as `delete_row_by_id`'s "not_found_tab":
# a city-move caller already has a fallback tab to try (the city's main tab) and, failing that,
# reports the problem in words rather than spinning up an empty tab on the live spreadsheet
# (памятка standalone-script-sheet-traps: находка 21.09, разовый скрипт завёл пустую вкладку
# именно так).

def _append_to_existing_tab_sync(tab_name: str | None, data: list) -> str:
    """Resolves `tab_name` strictly against the real worksheet list (`_open_named_or_main_sync`,
    same no-create posture as `_delete_row_by_id_sync`) and appends `data` if found. Returns
    "ok" or "not_found_tab", never raises (network/auth errors propagate to the async
    wrapper's `except`, same split as every other sync worker in this module)."""
    sheet = _open_named_or_main_sync(tab_name)
    if sheet is None:
        return "not_found_tab"
    sheet.append_row(data, value_input_option=_RAW)
    return "ok"


async def append_to_existing_named_sheet(tab_name: str, data: list) -> str:
    """City-move's append primitive: unlike `append_to_named_sheet`, a missing tab is refused,
    never created. `tab_name=None` resolves to the main sheet (`_open_named_or_main_sync`'s own
    rule) — always considered present, no worksheet-list check needed.

    Same retry/backoff posture as the sibling appenders (MAX_RETRIES/RETRY_DELAYS), except a
    "not_found_tab" result returns immediately on the first attempt — retrying a tab that does
    not exist burns the whole backoff window for a result that cannot change mid-loop. Returns
    "ok" | "not_found_tab" | "error" (unconfigured Sheets, or every retry raised)."""
    if not _sheet_target.sheets_enabled():
        logger.warning(f"Google Sheet ID or Credentials not set. Skipping existing-tab append (tab={tab_name!r}).")
        return "error"

    def _open_existing():
        return _open_named_or_main_sync(tab_name)

    for attempt in range(MAX_RETRIES):
        if attempt and await _retry_append_already_there(data, _open_existing):
            logger.info(
                f"append_to_existing_named_sheet({tab_name!r}) retry skipped: "
                f"telegram_id={(data[0] if data else '?')!r} already on the sheet"
            )
            _note_write(True)
            return "ok"
        try:
            result = await asyncio.to_thread(_append_to_existing_tab_sync, tab_name, data)
            if result == "not_found_tab":
                return result
            _note_write(True)
            logger.info(
                f"Successfully appended row for telegram_id={(data[0] if data else '?')!r} "
                f"to existing tab {tab_name!r}"
            )
            return result
        except MainTabMissing as e:
            await _give_up_missing_main_tab(e)
            return "error"
        except Exception as e:
            if tab_name is None:
                _reset_sheet_cache()
            else:
                _reset_named_sheet_cache(tab_name)
            delay = RETRY_DELAYS[attempt] if attempt < len(RETRY_DELAYS) else RETRY_DELAYS[-1]
            logger.warning(
                f"append_to_existing_named_sheet({tab_name!r}) attempt {attempt + 1}/{MAX_RETRIES} "
                f"failed: {e}. Retrying in {delay}s..."
            )
            await asyncio.sleep(delay)

    logger.error(
        f"Failed to append to existing tab {tab_name!r} after {MAX_RETRIES} attempts "
        f"for telegram_id={(data[0] if data else '?')!r}"
    )
    _note_write(False)
    await _alert_admins_sheet_failure(f"вкладка {tab_name!r} (без автосоздания), telegram_id={(data[0] if data else '?')!r}")
    return "error"
