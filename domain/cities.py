"""Event-city registry (Phase 07.1, CITY-01).

`event_city` is the CITY OF THE EVENT (Moscow / SPb / Tyumen) — a NEW, orthogonal field.
It must never be confused with the existing `city` registration question, which is the
DELEGATE's own home city. See .planning/phases/07.1-.../07.1-CONTEXT.md for the full
naming rationale — this is documented as the most expensive mistake this phase could make.

Design (mirrors domain/settings/schema.py's one-directional dependency, D-01):
- Lives in its own top-level module — imports ONLY `config.config`,
  `database.db.get_setting` and `settings_schema.get_setting_typed`. No `handlers.*`
  import — settings_schema does not import cities, so there is no cycle.
- The city LIST + its DEFAULT LABELS/TAB BASES come from `.env` only (owner decision,
  2026-08-07). Per-city overrides (label/tab/enabled) live in `bot_settings`, resolved
  through this module's async accessors — one setting per city, not one setting per
  city*track combination (that would out-scale the number of cities).
- `normalize_city` is the SINGLE point in the whole project where "no city on record"
  becomes "Москва". Nothing else may hardcode that fallback, and nothing may write the
  resolved default back into storage (no backfill — see CONTEXT.md).
"""
import logging
import re
import time
from datetime import datetime

from config import config
from database.db import (
    get_setting, set_setting, get_staff_city,
    list_cities_rows, count_cities, insert_city,
)
from domain.settings.schema import SETTINGS_SCHEMA, _parse_setting, get_setting_typed
# Квик 260923-p37 (D-02): импорт МОДУЛЬНЫМ именем (не `from services.infra.timeutil import msk_now as
# _msk_now`) — тест закрытия города монки-патчит именно `cities.msk_now`, чтобы заморозить
# «сейчас» без правки системных часов.
from services.infra.timeutil import msk_now

logger = logging.getLogger(__name__)

CITY_SEP = ";"
FIELD_SEP = "|"

_MAX_CODE_LEN = 16


def parse_cities(raw: str) -> list[dict]:
    """Pure sync parser (no DB, no async — the unit-test surface).

    `raw` format: `code|label|tab_base;code|label|tab_base;...` — `tab_base` is optional
    (missing third field = ""). Entries are skipped (never raise) when: code is empty,
    code fails `code.isascii() and code.replace("_", "").isalnum()`, code is longer than
    16 chars, or label is empty. On a duplicate code the FIRST occurrence wins. Bad/empty
    input returns [].
    """
    result: list[dict] = []
    seen: set[str] = set()
    if not raw:
        return result
    for entry in raw.split(CITY_SEP):
        entry = entry.strip()
        if not entry:
            continue
        fields = entry.split(FIELD_SEP)
        code = (fields[0] if len(fields) > 0 else "").strip()
        label = (fields[1] if len(fields) > 1 else "").strip()
        tab_base = (fields[2] if len(fields) > 2 else "").strip()
        if not code:
            continue
        if not (code.isascii() and code.replace("_", "").isalnum()):
            continue
        if len(code) > _MAX_CODE_LEN:
            continue
        if not label:
            continue
        if code in seen:
            continue
        seen.add(code)
        result.append({"code": code, "label": label, "tab_base": tab_base})
    return result


# Phase 14 (CITY-07): this is now a COLD fallback value, computed once at import time, NOT
# the source of truth. The source of truth is the `cities` table; `reload_cities()` below
# overwrites this same list's CONTENTS at startup (main.py, right after `seed_cities_if_empty`)
# and after every admin edit. Keeping the .env-derived value here (rather than starting from
# `[]`) is deliberate fail-soft: a process that boots with the DB unreachable still has a
# city list instead of none, and every existing test that reads CITIES before any reload
# keeps working unchanged (Pattern 3, 14-RESEARCH.md).
CITIES = parse_cities(config.EVENT_CITIES)


async def reload_cities() -> list[dict]:
    """Refreshes `CITIES` from the `cities` table. MUTATES THE SAME LIST OBJECT IN PLACE —
    `CITIES = fresh` is FORBIDDEN here: `handlers/admin.py` and `handlers/registration.py`
    both do `from domain.cities import CITIES`, binding their own module-level name to this exact
    list object at import time. A rebind would leave both of those aliases pointing at a
    now-stale, disconnected list forever (14-RESEARCH.md Pattern 3 / Pitfall 2) — every
    reader of `CITIES` by name would silently stop seeing new/edited/deleted cities.

    An EMPTY `list_cities_rows()` result is treated as "don't touch the cache", not "clear
    it" — a transiently unreachable/mid-migration DB must never zero out every known city for
    every reader at once (T-14-30, Denial of Service disposition in the plan's threat model).
    """
    rows = await list_cities_rows()
    if not rows:
        return CITIES
    fresh = [
        {
            "code": row["code"],
            "label": row["label"],
            "tab_base": row["tab_base"] or "",
            "enabled": int(row["enabled"]) if row["enabled"] is not None else 1,
            "sort_order": row["sort_order"],
        }
        for row in rows
    ]
    # Mutate in place — see the docstring above. Never `CITIES = fresh`.
    CITIES.clear()
    CITIES.extend(fresh)
    return CITIES


# Приёмка 16.09 («не показывается 4-й город»): `reload_cities()` зовут ТОЛЬКО процесс бота
# (`main.py` на старте и `handlers/cities/admin_cities.py` после каждой правки менеджера). Веб-процесс
# Mini App — отдельный процесс со своим импортом `cities`, и его `CITIES` так и оставался
# холодным фоллбэком из `.env`: город, заведённый менеджером в админке ПОСЛЕ выката, в
# приложении не появлялся вовсе (на стенде в `.env` три города, в таблице `cities` — четыре).
# Перезапуск веба тоже не помогал бы надолго — менеджер добавляет города на ходу.
# TTL, а не reload на каждый запрос: список городов меняется раз в сезон, лишний SELECT на
# каждое нажатие в анкете ни к чему.
CITIES_FRESH_TTL_SECONDS = 60.0
_cities_loaded_at = 0.0


async def ensure_cities_fresh(ttl: float = CITIES_FRESH_TTL_SECONDS) -> list[dict]:
    """Подтянуть `CITIES` из таблицы, если кэш старше `ttl` (или не грузился ни разу).

    Fail-soft тем же правилом, что `reload_cities()`: сбой чтения оставляет прежний кэш —
    список городов не должен схлопываться из-за одной неудачной выборки. Отметка времени
    ставится ДО чтения, чтобы падающая база не превращала каждый запрос в новую попытку."""
    global _cities_loaded_at
    now = time.monotonic()
    if _cities_loaded_at and now - _cities_loaded_at < ttl:
        return CITIES
    _cities_loaded_at = now
    try:
        await reload_cities()
    except Exception as e:  # noqa: BLE001 — падение чтения не должно ронять запрос делегата
        logger.error(f"ensure_cities_fresh failed: {e}")
    return CITIES


def all_cities() -> list[dict]:
    """Sync read of the current cache — a COPY, so a caller mutating the returned list can
    never corrupt the shared cache object that `reload_cities()` mutates in place."""
    return list(CITIES)


def set_cities_for_test(rows: list[dict]) -> None:
    """Test-only cache mutation, same in-place discipline as `reload_cities()` (never
    `CITIES = rows`). Deliberately NOT `monkeypatch.setattr(cities, "CITIES", ...)`:
    monkeypatch would rebind the module attribute, which is exactly the aliasing hazard this
    module exists to prevent — a test using monkeypatch could pass locally while masking a
    real `reload_cities()` regression that only breaks the `from domain.cities import CITIES`
    aliases in `handlers/admin.py`/`handlers/registration.py`."""
    CITIES.clear()
    CITIES.extend(rows)


async def seed_cities_if_empty() -> int:
    """One-time migration off `.env`: if the `cities` table already has rows, this is a
    no-op (returns 0) — `.env`'s `EVENT_CITIES` is never read again after the first
    successful seed. On an empty table, parses `config.EVENT_CITIES` (today's format) and
    inserts one row per city:
    - `sort_order`: the `config.EVENT_CITY_DEFAULT` city gets 0 (so it sorts first, becoming
      `default_city_code()`'s answer byte-for-byte); every other city keeps its relative
      order from the `.env` string, numbered from 1.
    - `enabled`: migrated from the OLD toggle key `city_enabled__{code}` in `bot_settings`
      (`"off"` -> 0, anything else -> 1) — the old key is NOT deleted, `is_city_enabled` keeps
      reading it as a higher-priority override until plan 14-07's screen retires it.
    Returns the number of cities seeded.
    """
    if await count_cities() > 0:
        return 0
    parsed = parse_cities(config.EVENT_CITIES)
    codes: list[str] = []
    counter = 1
    for city in parsed:
        code = city["code"]
        sort_order = 0 if code == config.EVENT_CITY_DEFAULT else counter
        if code != config.EVENT_CITY_DEFAULT:
            counter += 1
        raw_enabled = await get_setting(f"city_enabled__{code}")
        enabled = 0 if raw_enabled == "off" else 1
        await insert_city(code, city["label"], city["tab_base"], sort_order, enabled)
        codes.append(code)
    logger.warning("cities seeded from .env: %s", codes)
    return len(codes)


def city_codes() -> list[str]:
    return [c["code"] for c in CITIES]


def get_city(code: str | None) -> dict | None:
    if not code:
        return None
    for c in CITIES:
        if c["code"] == code:
            return c
    return None


def default_city_code() -> str:
    """`config.EVENT_CITY_DEFAULT` if it names a known city; else the first parsed city;
    else the literal "msk" (last-resort fallback so the bot never crashes on a broken
    .env)."""
    configured = config.EVENT_CITY_DEFAULT
    if get_city(configured):
        return configured
    if CITIES:
        return CITIES[0]["code"]
    return "msk"


def normalize_city(code: str | None) -> str:
    """THE single point of "no city on record" -> Москва. A known code passes through
    unchanged; None/empty/unknown resolves to `default_city_code()`. Never writes back to
    storage — callers read this on every access, they never persist its result over a
    NULL `event_city`."""
    if get_city(code):
        return code
    return default_city_code()


def is_default_city(code: str | None) -> bool:
    return normalize_city(code) == default_city_code()


def optional_city_code(code: str | None) -> str | None:
    """Keep unspecified and all-city scopes common, normalize a supplied city as usual."""
    if (code or "").strip() in ("", ALL_CITIES):
        return None
    return normalize_city(code)


# Tab-name suffix per track, appended to a city's tab base (owner decision: "base city name
# + track suffix", not one setting per city*track combination). Moscow's tab_base is ""
# (legacy tabs untouched byte-for-byte); a new city's tab_base + these suffixes produce its
# tab names.
TAB_SUFFIX = {
    "main": "",
    "short": " Акция",
    "party": " Party",
    "incomplete": " Незавершённые",
    # Quick GAME-CITY-TABS: per-city gamification tabs («СПб Гейма» / «СПб История сдач») —
    # same base+suffix convention as the registration tabs, registry keys
    # city_tab_suffix__game / city_tab_suffix__game_history (services/game/game_sheets.py).
    "game": " Гейма",
    "game_history": " История сдач",
    "game_coins_log": " Журнал баллов",
}


async def is_city_enabled(code: str) -> bool:
    """Phase 14 (CITY-07): the `cities.enabled` column is now the source of truth, but an
    EXPLICIT old-style `city_enabled__{code}` key in `bot_settings` still wins when present —
    backward compat with today's toggle until plan 14-07's screen migrates writes onto the
    column directly. Absent both -> True (a city with no record either way is enabled)."""
    override = await get_setting(f"city_enabled__{code}")
    if override is not None:
        return override == "on"
    city = get_city(code)
    if city is not None and "enabled" in city:
        return bool(city["enabled"])
    return True


async def city_label(code: str) -> str:
    """Phase 09.3 (CITY-08): `ALL_CITIES` ("*") is not a city — its label is the fixed
    `ALL_CITIES_LABEL` constant, never read from `bot_settings`. A manager cannot override the
    "all cities" mode's display text via `city_label__*` (there is no such city to name)."""
    if code == ALL_CITIES:
        return ALL_CITIES_LABEL
    override = await get_setting(f"city_label__{code}")
    if override:
        return override
    city = get_city(code)
    if city:
        return city["label"]
    return code


async def city_label_or_none(code: str | None) -> str | None:
    """Код города -> подпись для человека там, где города может не быть (плашка сканера,
    строка поиска, карточка). Работает ВСЕГДА, в том числе при выключенном модуле городов:
    выключенный модуль прячет выбор города, но код «msk» в `users.event_city` остаётся, и
    показывать его человеку нельзя (CLAUDE.md: кодовые значения человеку не показываем).
    Пусто/«—» (плейсхолдер QR) -> `None`; остальное — `city_label` (настройка -> реестр ->
    сам код только для неизвестного кода)."""
    if not code or code == "—":
        return None
    return await city_label(code)


async def city_labels_map() -> dict[str, str]:
    """Код -> подпись для ВСЕХ городов реестра (включённых и нет) — для отчётов, где у строки
    свой город (сессии в CSV «Статистика прихода»), в том числе при выключенном модуле."""
    return {c["code"]: await city_label(c["code"]) for c in all_cities()}


async def tab_suffix(kind: str) -> str:
    """Quick 260815-3hw (TABS-01/02/03): admin-configurable tab-name suffix for a track kind
    ("short"/"party"/"incomplete"/"game"/"game_history"/"game_coins_log"), read from the registry
    (city_tab_suffix__{kind}) with a fallback to the TAB_SUFFIX literal above. `kind == "main"` is not a registry key (the main
    tab has no suffix, a city's base name IS its main tab) — returns "" unconditionally, no
    registry lookup, no normalization.

    Normalization: admin input arrives already `.strip()`-ped (handlers/admin.py::
    settings_edit_value) — a manager typing «Акция» would otherwise produce «СПбАкция»
    (base + suffix concatenated with no separator). A non-empty result that doesn't already
    start with a space gets exactly one leading space added; TAB_SUFFIX's own literals already
    carry it (" Акция" etc.), so this is a no-op for the un-configured path."""
    if kind == "main":
        return ""
    configured = await get_setting_typed(f"city_tab_suffix__{kind}")
    value = configured if configured else TAB_SUFFIX.get(kind, "")
    if value and not value.startswith(" "):
        value = f" {value}"
    return value


async def city_tab_base(code: str) -> str:
    override = await get_setting(f"city_tab__{code}")
    if override:
        return override
    city = get_city(code)
    if city:
        return city["tab_base"]
    return ""


async def enabled_cities() -> list[dict]:
    out = []
    for c in CITIES:
        if await is_city_enabled(c["code"]):
            out.append(c)
    return out


# ── Квик 260923-p37 (CITY-REG-CLOSE): закрытие регистрации на город по дате ─────────────────
#
# `is_city_registration_open`/`open_cities` — ОТДЕЛЬНАЯ функция-правда от `enabled_cities`/
# `is_city_enabled` выше: те обслуживают админку, контент-тексты и рассылки, где закрытый по
# дате город обязан оставаться видимым (менеджер продолжает его администрировать, делегат
# закрытого города продолжает получать свои per-city тексты) — их семантика этим квиком не
# меняется НИ СТРОКОЙ. Эта пара — то, что видит НОВЫЙ делегат: развилка выбора города при
# /start и deep-link `?start=city_{code}` на конкретный город.

async def city_reg_close_date(code: str) -> datetime | None:
    """Дата закрытия регистрации на город (`city_reg_close_date`, per-city, тип date_only) —
    `None`, если не задана. Fail-open (T-p37-05): если сохранённое значение почему-то не
    datetime (не должно случиться — `_parse_setting`/`validate_setting_value` уже гарантируют
    формат, но резолвер городов не полагается на это молча), город считается НЕ закрытым, а не
    закрытым «по умолчанию» — опечатка менеджера не должна тихо заблокировать регистрацию."""
    value = await get_setting_typed_for_city("city_reg_close_date", code)
    return value if isinstance(value, datetime) else None


async def is_city_registration_open(code: str) -> bool:
    """Функция-правда «открыт ли город для НОВОЙ подачи» (D-02/D-03). `False`, если город
    выключен (`is_city_enabled`) — выключение по-прежнему сильнее любой даты. `False`, если
    задана `city_reg_close_date` и `msk_now() >= эта дата` — дата хранится как полночь дня
    (`_parse_setting` для date_only не несёт времени), поэтому сравнение «>=» и есть «закрылось
    ровно в 00:00 указанного дня по Москве». Иначе `True`."""
    if not await is_city_enabled(code):
        return False
    close_date = await city_reg_close_date(code)
    if close_date is not None and msk_now() >= close_date:
        return False
    return True


# Приём делегаций закрывается своим днём, раньше личного (`city_reg_close_date`).
# Сравнение дней — delegation_close_rejects; «закрыто с полуночи» — как у личного приёма.
DELEGATION_INTAKE_CLOSED = "Приём делегаций закрыт."
DELEGATION_CLOSE_TOO_LATE = (
    "Дата закрытия делегаций должна быть раньше личного приёма. "
    "Пришлите более ранний день, например 2026-10-20."
)


async def delegation_close_date(code: str) -> datetime | None:
    """Дата закрытия делегаций (`delegation_close_date`). None — не задана.
    Это не `city_reg_close_date`: личный приём живёт своей датой."""
    value = await get_setting_typed_for_city("delegation_close_date", code)
    return value if isinstance(value, datetime) else None


def delegation_close_rejects(proposed: datetime, personal: datetime | None) -> str | None:
    """Строго раньше `city_reg_close_date` того же города. Личный приём без даты
    запись не блокирует. Тот же календарный день или позже — текст с примером."""
    if personal is None:
        return None
    if proposed.date() >= personal.date():
        return DELEGATION_CLOSE_TOO_LATE
    return None


async def is_delegation_intake_open(code: str) -> bool:
    """False с 00:00 даты закрытия делегаций по Москве. Личный приём не смотрит."""
    close_date = await delegation_close_date(code)
    if close_date is not None and msk_now() >= close_date:
        return False
    return True


async def open_cities() -> list[dict]:
    """`CITIES` в их порядке, отфильтрованные `is_city_registration_open` — развилка выбора
    города и deep-link на конкретный город читают ЭТУ функцию, не `enabled_cities()`."""
    out = []
    for c in CITIES:
        if await is_city_registration_open(c["code"]):
            out.append(c)
    return out


async def cities_module_on() -> bool:
    """Master toggle (`event_city_enabled`, default "off" — plan 04 turns it on). Deliberately
    a SETTINGS_SCHEMA-registered enum key (not a dynamic per-city key), so it participates in
    the normal admin toggle rendering."""
    return await get_setting_typed("event_city_enabled") == "on"


# ── Phase 07.2 Plan 01 (CITY-02): city scope layer ───────────────────────────
#
# Filtering (city_scope) and access control (which cities an admin is ALLOWED to pick) are
# TWO DIFFERENT LAYERS. This module only builds the former. Phase 8 (staff/capabilities)
# plugs into the latter — it will narrow the set of codes `set_admin_city` accepts and that
# `admin_selected_city` may return, WITHOUT touching `city_scope` itself and WITHOUT touching
# a single SQL query in `database/db.py`. Nothing here binds a manager to a city; any admin
# may pick any city today (owner decision, 07.2-CONTEXT.md).

# Phase 09.3 (CITY-08): a THIRD state for "which city is admin panel scoped to", alongside
# `None` (module off) and a real city code. `ALL_CITIES = "*"` means "module ON, admin
# explicitly chose no filter" — data screens see the same unfiltered result as module-off
# (`city_scope(ALL_CITIES) -> None`), but callers that render a LABEL must never conflate the
# two: `None` still means ONLY "module disabled" everywhere in this file, `ALL_CITIES` means
# "module enabled, scoped to everything". Never let `"*"` reach `normalize_city` — a known
# city code passes through unchanged, but `"*"` is not a known code, so `normalize_city("*")`
# would silently resolve it to `default_city_code()`, turning "all cities" into "only Moscow".
ALL_CITIES = "*"
ALL_CITIES_LABEL = "🌍 Все города"

ADMIN_CITY_KEY_PREFIX = "admin_city__"


def city_scope(code: str | None) -> tuple[str, tuple[str, ...]] | None:
    """Pure, sync city-scope descriptor for `database.db._city_clause` — no DB access, no
    await, no knowledge of SQL. `database/db.py` cannot import this module (it would create
    an import cycle: `domain/cities.py` already imports `database.db`), so the resolved scope is
    handed to db.py BY VALUE as this `(code, exclude)` tuple, never by importing the registry.

    `code is None` -> `None` ("no scope" — the caller wants every row, unfiltered; this is
    what makes module-off / "no city chosen" collapse to a byte-identical, unfiltered query).

    `code == ALL_CITIES` ("*") -> also `None` (Phase 09.3, CITY-08) — same unfiltered SQL
    result as module-off, but this branch MUST come before `normalize_city` runs: the module
    is ON and the admin explicitly chose "all cities", which is a different reason for the
    same result than module-off. `normalize_city("*")` would resolve to the DEFAULT city
    (`get_city("*")` is None -> `default_city_code()`), silently turning "all cities" into
    "only Moscow" — this early return exists specifically to prevent that collapse.

    Otherwise the code is resolved through `normalize_city` (the SAME collapse the Sheets tabs
    already use), then:
      - resolved is the DEFAULT city -> `(resolved, tuple_of_every_other_known_code)`. The
        default city is deliberately described by EXCLUSION of the other known cities, not by
        equality, because it must also catch `event_city IS NULL` (never-migrated / pre-cities
        rows) and any unknown/garbage code — exactly `normalize_city`'s semantics. An equality
        match on the default code would silently drop every NULL row from "Moscow" and split
        the admin's view from what the Sheets tab already shows.
      - resolved is any OTHER known city -> `(resolved, ())` — plain equality, no exclusion.
    """
    if code is None:
        return None
    if code == ALL_CITIES:
        return None
    resolved = normalize_city(code)
    if is_default_city(resolved):
        others = tuple(c["code"] for c in CITIES if c["code"] != resolved)
        return (resolved, others)
    return (resolved, ())


def refresh_city_filter_spec(spec: list[dict]) -> list[dict] | None:
    """WR-02: re-resolve every `event_city` filter's `exclude` against the CURRENT registry.

    A scheduled broadcast stores its filter spec as JSON, and the `exclude` list inside it is
    a SNAPSHOT of "the other known city codes" taken at the moment the manager built the
    filter. `EVENT_CITIES` is an .env list that is edited between scheduling and sending — a
    city added afterwards is not in the frozen `exclude`, so the default-city condition
    (`event_city NOT IN (...)`) stops excluding it and its delegates leak into a broadcast
    that was addressed to another city.

    Returns a NEW spec with `exclude` recomputed from the live registry, or `None` when an
    `event_city` filter names a code the registry no longer knows. `None` means "refuse to
    send" — silently normalizing an unknown code would redirect the whole broadcast to the
    DEFAULT city (`normalize_city`'s fallback), which is worse than not sending at all.

    Non-`event_city` filters pass through untouched; a spec without city filters is returned
    unchanged in content.
    """
    out: list[dict] = []
    for f in spec:
        if isinstance(f, dict) and f.get("field") in ("session_enroll", "quiz") and f.get("city"):
            # фильтры «не записался» / «не прошёл тест» несут город в `city`, а не в `value`
            if get_city(f["city"]) is None:
                return None
            out.append({**f, "exclude": list(city_scope(f["city"])[1])})
            continue
        if not isinstance(f, dict) or f.get("field") != "event_city":
            out.append(f)
            continue
        value = f.get("value")
        if not value:
            out.append(f)  # empty value -> db._build_filter_clause fails it closed (WR-01)
            continue
        if get_city(value) is None:
            return None
        out.append({**f, "exclude": list(city_scope(value)[1])})
    return out


async def admin_selected_city(admin_id: int) -> str | None:
    """The one city an admin panel is currently scoped to, or `None` meaning "no scope,
    show everything" (module off — the SINGLE point where "module disabled" collapses to
    "nothing is filtered", mirroring `city_row_tab`'s escape hatch). With the module on and
    no stored choice yet, defaults to the default city code (never raw NULL — a screen must
    always have something to render).

    Phase 09.1 (C, ROLE-03): a manager bound to a city (`database.db.get_staff_city`, and not
    a bootstrap superadmin) always returns their bound city, ignoring any value previously
    saved to `bot_settings` for them — a choice made before the binding existed (or before it
    was set) must not silently keep acting once the person is locked to a city."""
    if not await cities_module_on():
        return None
    if admin_id not in config.ADMIN_IDS:  # D-12: bootstrap superadmins stay unrestricted
        from domain.access.assignments import load_access
        access = await load_access(admin_id)
        if access.scoped:
            return access.current()
        bound = await get_staff_city(admin_id)
        if bound:
            return normalize_city(bound)
    raw = await get_setting(f"{ADMIN_CITY_KEY_PREFIX}{int(admin_id)}")
    if raw == ALL_CITIES:
        return ALL_CITIES
    return normalize_city(raw)


# Ключ FSM-данных правки городской настройки, открытой с экрана, где город пришёл КНОПКОЙ
# (экраны форума: при шапке «🌍 Все города» хаб сам спрашивает город). Город ключа там не обязан
# совпадать с шапкой, поэтому сохранение (`settings_edit_value`) сверяет шапку не с городом
# ключа, а с её снимком на входе: сменил шапку посреди правки — правка отменяется, как и раньше.
HEADER_AT_EDIT_START = "header_at_edit_start"


async def header_snapshot(admin_id: int) -> dict:
    """`{HEADER_AT_EDIT_START: шапка сейчас}` — подмешать в `state.set_data` при входе в правку."""
    return {HEADER_AT_EDIT_START: await admin_selected_city(admin_id)}


async def set_admin_city(admin_id: int, code: str) -> bool:
    """Persist an admin's city choice in `bot_settings` (survives bot restarts — FSM does
    not). `code` must be a member of the closed set `city_codes()` (same guard shape as
    `handlers.admin.city_toggle`) — an unknown code is rejected and NOTHING is written,
    returning False. `admin_id` is coerced to `int` so the settings key is never assembled
    from an arbitrary string.

    Phase 09.1 (C, ROLE-03): this is the "right", not just the "filter" (07.2's own comment
    above already earmarks this exact seam) -- a manager bound to a city (`get_staff_city`)
    can only ever pick THEIR city; a bootstrap superadmin (`config.ADMIN_IDS`, D-12) or an
    unbound manager (`city IS NULL`) keeps today's unrestricted behavior.

    Phase 09.3 (CITY-08, T-093-01): a manager bound to a city is refused `ALL_CITIES`
    outright, not just "narrowed to their city" — without this explicit branch,
    `normalize_city(ALL_CITIES) != normalize_city(bound)` would compare `default_city_code()`
    against the bound city, and a manager bound to the DEFAULT city would silently pass the
    check and be allowed to write `"*"` into `bot_settings`."""
    if code != ALL_CITIES and code not in city_codes():
        return False
    if admin_id not in config.ADMIN_IDS:
        from domain.access.assignments import load_access
        access = await load_access(admin_id)
        if access.scoped and not access.caps(code):
            return False
        bound = None if access.scoped else await get_staff_city(admin_id)
        if bound and code == ALL_CITIES:
            return False
        if bound and normalize_city(code) != normalize_city(bound):
            return False
    await set_setting(f"{ADMIN_CITY_KEY_PREFIX}{int(admin_id)}", code)
    return True


# ── Phase 09.2 (A): per-city переопределение настроек ────────────────────────────────
#
# Обобщение уже существующей семьи "override-ключ на город" (`city_label__{code}`,
# `city_enabled__{code}`, `city_tab__{code}`, `admin_city__{admin_id}`) на ЛЮБОЙ ключ
# `SETTINGS_SCHEMA`, помеченный `"per_city": True` — реестр остаётся единственным
# источником правды о том, что можно переопределить по городу (CONTEXT A).
#
# Литерал `city` в разделителе — не случайность: он нужен, чтобы городской override не
# столкнулся с трековыми суффиксами `__short`/`__party`, которые уже живут в реестре
# (`approve_text__party`, `city_tab_suffix__short`). `approve_text__city__spb` и
# `approve_text__party` — два разных, не пересекающихся ключа.

PER_CITY_SEP = "__city__"


def per_city_key(key: str, code: str) -> str | None:
    """ЕДИНСТВЕННАЯ точка сборки ключа per-city переопределения — и для чтения, и для
    записи. Возвращает `None`, если `code` не входит в закрытое множество `city_codes()`
    (T-092-01/V5: код города только из реестра, никогда произвольная строка). Любой
    писатель (админ-UI, планы 09.2-05/06) обязан ходить через эту функцию и отказывать на
    `None` — собрать ключ строкой напрямую запрещено."""
    if code not in city_codes():
        return None
    return f"{key}{PER_CITY_SEP}{code}"


def split_per_city_key(composed: str) -> tuple[str, str] | None:
    """Обратная к `per_city_key`: `{base}__city__{code}` -> `(base, code)`. Возвращает
    `None`, если строка не составной per-city ключ ИЛИ код не входит в `city_codes()` —
    то есть ровно тогда, когда `per_city_key(base, code)` не собрал бы такой ключ. Нужна
    писателям, которые получают составной ключ не из callback_data, а из FSM (см.
    `handlers.settings.admin_settings.settings_edit_value`): право на запись перепроверяется по коду
    города в момент записи, а не только в момент входа в FSM."""
    if PER_CITY_SEP not in composed:
        return None
    base, code = composed.split(PER_CITY_SEP, 1)
    if not base or code not in city_codes():
        return None
    return base, code


def is_per_city(key: str) -> bool:
    """Реестр — источник правды: ключ переопределяем по городу тогда и только тогда,
    когда несёт `SETTINGS_SCHEMA[key]["per_city"] is True`."""
    return bool(SETTINGS_SCHEMA.get(key, {}).get("per_city"))


async def get_setting_for_city(key: str, city_code: str | None) -> str | None:
    """Резолвер с фолбэком на глобальное значение (CONTEXT A). Модуль городов выключен,
    ИЛИ `key` не `per_city`, ИЛИ `city_code is None` (город делегата ещё не известен) ->
    возвращается РОВНО `get_setting(key)` — байт-в-байт сегодняшнее поведение, тот же
    контракт "module off -> collapse to plain read", что у `admin_selected_city`
    (T-092-02: переопределение физически не может протечь, пока модуль выключен — все три
    ранних выхода читают глобальный ключ ДО первого обращения к городскому ключу).

    Phase 09.3 (CITY-08, T-093-03): маркер `ALL_CITIES` ("*", «все города» в шапке админки) —
    тоже ранний выход на общее значение, ДО нормализации кода города. Итог совпадает с
    `city_code is None` (оба отдают общее значение), но причина другая: `None` значит "город
    делегата ещё не известен", `"*"` значит "модуль включён, админ явно выбрал без фильтра".
    Без этой ветки нормализация схлопнула бы маркер в город по умолчанию, и «все города»
    тихо отдавали бы переопределение Москвы вместо общего текста."""
    if not is_per_city(key):
        return await get_setting(key)
    if not city_code or not city_code.strip():
        return await get_setting(key)
    if city_code == ALL_CITIES:
        return await get_setting(key)
    if not await cities_module_on():
        return await get_setting(key)
    code = normalize_city(city_code)
    override_key = per_city_key(key, code)
    if override_key:
        raw = await get_setting(override_key)
        if raw:  # пустая строка = "переопределения нет" (CONTEXT A), не NULL и не ""
            return raw
    return await get_setting(key)


async def get_setting_typed_for_city(key: str, city_code: str | None):
    """Типизированный вариант `get_setting_for_city`: та же лестница ранних выходов, но
    фолбэк — `get_setting_typed(key, city_code=code)` (тот же город, что у оверрайда:
    `default_free` смотрит его `payment_enabled`), а найденный override пропускается через
    `_parse_setting(key, raw)` с БАЗОВЫМ ключом (метаданные типа лежат у базового ключа
    реестра, не у составного `{key}__city__{code}`).

    Phase 09.3 (CITY-08, T-093-03): третье состояние — `"*"` = общее значение, `None` = город
    делегата ещё не известен; результат один, причины разные (см. `get_setting_for_city`)."""
    if not is_per_city(key):
        return await get_setting_typed(key)
    if not city_code or not city_code.strip():
        return await get_setting_typed(key)
    if city_code == ALL_CITIES:
        return await get_setting_typed(key)
    if not await cities_module_on():
        return await get_setting_typed(key)
    code = normalize_city(city_code)
    override_key = per_city_key(key, code)
    if override_key:
        raw = await get_setting(override_key)
        if raw:
            from domain.settings.template_guard import substitution_fault

            if not substitution_fault(key, raw):
                return _parse_setting(key, raw)
    return await get_setting_typed(key, city_code=code)


async def current_consent_version(city_code: str | None = None) -> str:
    """Редакция согласия для города мероприятия. Без города, при «*» и при выключенном
    модуле городов — общее значение. Пустая настройка -> DEFAULT_CONSENT_VERSION."""
    from database.db import DEFAULT_CONSENT_VERSION
    raw = await get_setting_typed_for_city("consent_version", city_code)
    version = (str(raw).strip() if raw else "") or DEFAULT_CONSENT_VERSION
    if city_code in city_codes() and await cities_module_on():
        # Уникальность user_consents — участник, ключ и редакция. Подпись общего
        # документа не должна закрывать городской с тем же ключом и номером версии.
        from domain.regform.consent_pdf import storage_key
        from domain.regform.engine import registration_consent_entries

        for _, key in await registration_consent_entries(city_code):
            local = storage_key(key, city_code)
            if local and await get_setting(local):
                return f"{version} [{city_code}]"
    return version


async def city_override_codes(key: str) -> list[str]:
    """Коды городов (в порядке `CITIES`), у которых есть непустое переопределение `key`.
    `[]`, если `key` не `per_city` или модуль городов выключен. Используется админ-UI для
    пометок "✅ своё" / "— как везде" и строки "Переопределено для: …"."""
    if not is_per_city(key):
        return []
    if not await cities_module_on():
        return []
    out: list[str] = []
    for c in CITIES:
        code = c["code"]
        override_key = per_city_key(key, code)
        if override_key and await get_setting(override_key):
            out.append(code)
    return out


# ── Phase 14 (CITY-07): server-side city-code generation ────────────────────────────────────
#
# The code is ALWAYS generated here, never accepted as raw human input (T-14-31, V5 input
# validation) — a manager typing a city name only ever produces the LABEL; this function turns
# it into a closed-alphabet [a-z0-9_] code, ≤ 16 chars, with collision suffixes. No external
# transliteration library (CONTEXT.md locked decision) — a small RU->latin dict is enough.

_TRANSLIT_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}

_NON_CODE_CHAR_RE = re.compile(r"[^a-z0-9]+")


def make_city_code(label: str, existing: set[str] | list[str]) -> str:
    """Pure, sync, closed-alphabet code generator. Lower-cases the label, transliterates
    Cyrillic letters via `_TRANSLIT_MAP` (untranslated characters, e.g. already-Latin text,
    pass through unchanged), replaces any run of non-`[a-z0-9]` characters with a single "_",
    strips leading/trailing "_", truncates to `_MAX_CODE_LEN` (16). An all-punctuation/empty
    label collapses to the literal "city". On a collision with `existing`, appends "_2", "_3",
    ... (the base is re-truncated each time so the suffixed code never exceeds 16 chars)."""
    existing_set = set(existing)
    lowered = label.strip().lower()
    translit = "".join(_TRANSLIT_MAP.get(ch, ch) for ch in lowered)
    collapsed = _NON_CODE_CHAR_RE.sub("_", translit).strip("_")
    code = (collapsed[:_MAX_CODE_LEN].rstrip("_")) or "city"
    if code not in existing_set:
        return code
    suffix_n = 2
    while True:
        suffix = f"_{suffix_n}"
        candidate = code[: _MAX_CODE_LEN - len(suffix)].rstrip("_") + suffix
        if candidate not in existing_set:
            return candidate
        suffix_n += 1
