"""Phase 19 (19-07 Task 2, D-19): настройки-лайт из Mini App — закрытый белый список
тумблеров `on`/`off`. Экран — облегчённая версия боевого экрана настроек бота
(`handlers/settings/admin_dashboard.py`): подпись из реестра, «✅/☐», тап переключает.

`EDITABLE_KEYS` вычисляется из `SETTINGS_SCHEMA` (не переписывается руками, иначе список
разъедется с реестром при добавлении новых ключей): все ключи `miniapp_section_*`,
`miniapp_staff_only`, `miniapp_enabled`, и ключи группы `game` с `type == "enum"` и
`options == ["on", "off"]` (сейчас в группе `game` таких нет — задел на будущее, список
просто пуст в этой части и подрастёт сам, когда такой ключ появится в реестре). Все
текстовые, числовые, ролевые ключи (`role_caps_*`), ключи оплаты (`payment_*`) и Sheets —
вне списка: их поверхность правки остаётся ботом («настройки только внутри бота» не
нарушается — Mini App тот же бот, T-19-43).

Обе мутации — `require_cap("settings")` + `require_section("settings")`; CSRF по
cookie-ветке уже закрыт в `miniapp.deps.principal` (T-19-04), здесь дублировать не нужно.

260824-8qw (MD-03): опасное направление тумблера («Приложение включено» -> off, «Только
менеджерам» -> on) требует второго тапа на фронте — текст последствий кладётся в поле
`confirm` элемента списка, читается из реестра. Обратное (безопасное) направление —
`confirm` = None, фронт переключает с одного тапа, как раньше. POST не трогается:
подтверждение — шаг интерфейса, серверный контракт (белый список + capability) не слабеет.

Phase 22 (22-04, WEB-SET-01/03/04): ниже старых ручек — полный реестр (`settings/all`),
шапка города (`settings/city`), атомарный пакет правок (`settings/batch`) и превью
(`settings/preview`). Старые `GET`/`POST /app/api/admin/settings` и `EDITABLE_KEYS` живут
как есть — открытые вебвью держат их в руках (22-CONTEXT § Reusable Assets). Всё
бот-знание — из aiogram-free `settings_ops`/`settings_validation`/`settings_schema`/`cities`;
`handlers.*` этот модуль не импортирует.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

import domain.regform.engine as reg_engine
import domain.settings.ops as settings_ops
import shared.web_theme as web_theme
from domain.cities import (
    ALL_CITIES,
    ALL_CITIES_LABEL,
    admin_selected_city,
    cities_module_on,
    city_codes,
    city_label,
    city_override_codes,
    get_setting_typed_for_city,
    is_per_city,
    per_city_key,
    set_admin_city,
    split_per_city_key,
)
from database.db import get_setting, settings_snapshot
from services.i18n import i18n
from services.applications.reject_rules_affects import affects_reject_rules
from services.settings.audit import CommonSettingDenied, set_setting_by_admin, write_setting_logged
from domain.settings.schema import (
    EMPTY_PILE_TEXT,
    FEATURE_SWITCH,
    PILE_DELEGATE,
    RARE_LABEL,
    SETTINGS_SCHEMA,
    arrange_feature_keys,
    feature_status_lines,
    get_setting_typed,
    is_wiring_key,
    multi_labels,
    option_label,
    client_omits_secret,
    sensitive_display,
    setting_pile,
    switch_phrase,
)
from domain.settings.search import search_terms

from miniapp.deps import Principal, require_cap, require_section
from miniapp.setup_wizard import TEXTS as SETUP_TEXTS
from miniapp.setup_wizard import STEPS as SETUP_STEPS
from miniapp.setup_wizard import city_steps, step_done, step_numbers, visible_steps

logger = logging.getLogger(__name__)

router = APIRouter()

# Человеческая подпись группы реестра — только для тех групп, что реально бывают в
# EDITABLE_KEYS (T-19-45: код ключа человеку не показывается, группа — да).
GROUP_LABELS = {"miniapp": "Mini App", "game": "Геймификация"}

BAD_VALUE_TEXT = "Значение переключателя — «включено» или «выключено»."


def _is_editable(key: str, meta: dict) -> bool:
    if key == "miniapp_enabled" or key == "miniapp_staff_only" or key.startswith("miniapp_section_"):
        return True
    return (
        meta.get("group") == "game"
        and meta.get("type") == "enum"
        and meta.get("options") == ["on", "off"]
    )


# Вычислено один раз при импорте из текущего SETTINGS_SCHEMA — реестр не меняется в рантайме.
EDITABLE_KEYS = tuple(key for key, meta in SETTINGS_SCHEMA.items() if _is_editable(key, meta))

# 260824-8qw (MD-03): ключ тумблера + значение, В КОТОРОЕ он переключится -> ключ реестра с
# текстом подтверждения. Оба направления отнимают доступ у всех делегатов разом (1000+
# человек): miniapp_enabled -> off прячет приложение у делегатов (персонал входит как прежде —
# miniapp/main.py::_passes_when_off); miniapp_staff_only -> on отбирает у них разделы. Обратные направления (вернуть доступ) —
# безопасные, без подтверждения, ровно как «Вернуть из архива» у заданий.
DANGER_CONFIRM = {
    ("miniapp_enabled", "off"): "miniapp_confirm_disable_text",
    ("miniapp_staff_only", "on"): "miniapp_confirm_staff_only_text",
}


def _amb_hidden(key: str, caps: set[str] | frozenset[str] | None) -> bool:
    if caps is None:
        return False
    return settings_ops.is_amb_catalog_key(key) and "moderate_amb" not in caps


async def _items(caps: set[str] | frozenset[str] | None = None) -> list[dict]:
    items = []
    # Perf (17.09): один снимок bot_settings на весь список — без него каждый ключ открывал
    # своё SQLite-соединение (см. database.db.settings_snapshot).
    async with settings_snapshot():
        for key in EDITABLE_KEYS:
            if _amb_hidden(key, caps):
                continue
            meta = SETTINGS_SCHEMA[key]
            group = meta.get("group")
            value = await get_setting_typed(key)
            next_value = "off" if value == "on" else "on"
            confirm_key = DANGER_CONFIRM.get((key, next_value))
            items.append({
                "key": key,
                "label": meta["label"],
                "value": value,
                "group_label": GROUP_LABELS.get(group, str(group or "")),
                "confirm": await get_setting_typed(confirm_key) if confirm_key else None,
            })
    return items


@router.get("/app/api/admin/settings")
async def settings_list(
    p: Principal = Depends(require_cap("settings")),
    _: Principal = Depends(require_section("settings")),
) -> list[dict]:
    return await _items(p.caps)


class SettingIn(BaseModel):
    key: str
    value: str


BOT_NOT_NOTIFIED_TEXT = (
    "Сохранено, но бот пока не применил изменение (очередь недоступна). "
    "Нажмите сохранить ещё раз — тогда бот подхватит."
)


async def _tell_bot(keys: list[str], by: int, **extra) -> bool:
    """Ставит в очередь бота `settings_changed`. Настройка и строка очереди пишутся разными
    вызовами (запись настройки несёт побочные эффекты — снимок, перевод, счётчик), одной
    транзакцией их не свести, поэтому провал очереди НЕ глотается: возвращает False, и
    вызывающий честно говорит пользователю «сохранено, но бот не применил»."""
    from miniapp.outbox import enqueue

    return await enqueue("settings_changed", {"keys": keys, "by": by, **extra}) is not None


@router.post("/app/api/admin/settings")
async def settings_set(
    body: SettingIn,
    p: Principal = Depends(require_cap("settings")),
    _: Principal = Depends(require_section("settings")),
) -> list[dict]:
    if p.assignment_version and not await settings_ops.can_write_common(p.telegram_id):
        raise HTTPException(403, {"reason": "common_denied"})
    if body.key not in EDITABLE_KEYS or _amb_hidden(body.key, p.caps):
        raise HTTPException(403, {"reason": "not_editable"})
    if body.value not in ("on", "off"):
        raise HTTPException(400, {"reason": "bad_value", "text": BAD_VALUE_TEXT})
    from services.settings.audit import stage_setting_surface
    stage_setting_surface(
        p.telegram_id, entry_type="accepted_step", button="save_setting",
        screen="settings", channel="miniapp", via="cookie" if p.via == "cookie" else None,
    )
    changed = await write_setting_logged(p.telegram_id, body.key, body.value)
    if not changed:
        from services.settings.audit import claim_setting_surface
        claim_setting_surface(p.telegram_id)
    if changed:
        try:
            from miniapp.interaction import note_change
            note_change(p, "settings", "save_setting", changed=True)
        except Exception:
            pass
    # Реакции бота на правку (кнопка меню чата, джобы) — через очередь, как у пакетной записи.
    if not await _tell_bot([body.key], p.telegram_id):
        raise HTTPException(503, {"reason": "bot_not_notified", "text": BOT_NOT_NOTIFIED_TEXT})
    return await _items(p.caps)


# ══ Quick 260903 (BACKLOG-0309-COUNTDOWN): подсказка менеджеру про незаданную дату ═══════
#
# Сегодня пустой `miniapp_hub_countdown_date` = молча отсутствующая строка отсчёта у делегата
# — менеджер об этом не узнаёт никак. Текст собирается ЗДЕСЬ (D-06: hub.js человеко-видимых
# литералов не заводит), ключ настройки менеджеру не показываем — только подпись из реестра.

COUNTDOWN_KEY = "miniapp_hub_countdown_date"


def _countdown_missing_text(cities: list[str] | None) -> str:
    label = SETTINGS_SCHEMA[COUNTDOWN_KEY]["label"]
    text = (
        f"Не задана «{label}» — делегаты не видят, сколько дней осталось. "
        "Укажите дату в формате ДД.ММ.ГГГГ."
    )
    if cities:
        text += f" Города без даты: {', '.join(cities)}."
    return text


async def _countdown_hint(telegram_id: int) -> dict | None:
    """`None` — дата задана (везде, где это сейчас проверяется); иначе — текст с переходом в
    настройки. Три ветки повторяют лестницу `_city_ctx`/`get_setting_typed_for_city` (D-04):
    модуль городов выключен -> одно глобальное значение; шапка на конкретном городе ->
    проверяется только он; шапка «все города» -> обходим все города, называем те, где нет
    даже эффективного (per-city ИЛИ общего) значения."""
    if not await cities_module_on():
        value = await get_setting_typed_for_city(COUNTDOWN_KEY, None)
        return None if value else {"text": _countdown_missing_text(None), "hash": "#/settings"}

    selected = await admin_selected_city(telegram_id)
    if selected not in (None, ALL_CITIES):
        value = await get_setting_typed_for_city(COUNTDOWN_KEY, selected)
        return None if value else {"text": _countdown_missing_text(None), "hash": "#/settings"}

    missing = []
    for code in city_codes():
        value = await get_setting_typed_for_city(COUNTDOWN_KEY, code)
        if not value:
            missing.append(await city_label(code))
    if not missing:
        return None
    return {"text": _countdown_missing_text(missing), "hash": "#/settings"}


# Quick 260904-dq1: «в очереди: N» — та же форма, что countdown выше (None при пустой
# очереди), тот же счётчик, что читает бот (handlers/settings/admin_sections.py::section_screen).
async def _quiet_queue_hint() -> dict | None:
    from services.comms import quiet_hours
    pending = await quiet_hours.queued_count()
    if not pending:
        return None
    return {"text": f"🌙 Тихие часы: в очереди {pending}", "hash": "#/settings"}


@router.get("/app/api/admin/settings/hints")
async def settings_hints(
    p: Principal = Depends(require_cap("settings")),
    _: Principal = Depends(require_section("settings")),
) -> dict:
    async with settings_snapshot():  # _countdown_hint обходит все города при «все города»
        return {
            "countdown": await _countdown_hint(p.telegram_id),
            "quiet_queue": await _quiet_queue_hint(),
        }


# ══ Phase 22 (22-04): весь правимый реестр + шапка города ═══════════════════════════════
#
# D-01: не белый список выше, а весь SETTINGS_SCHEMA минус группа roles — формула
# `settings_ops.editable_keys()`; подписи/подсказки/дефолты/опасность/синонимы — из реестра и
# карт settings_ops/settings_synonyms: роутер ничего не сочиняет и ничего не считает сам.


def _display(value) -> str:
    """Строка значения для экрана (поиск по значению, маркер, diff) — `value` при этом едет
    типизированным, как читает его бот."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, list):
        return "\n".join(str(v) for v in value)
    return str(value)


def _is_default(raw: str | None, meta: dict) -> bool:
    """«по умолчанию» = сырого значения нет либо оно равно дефолту реестра (D-03)."""
    if raw is None:
        return True
    default = meta.get("default")
    if default is None:
        return False
    if isinstance(default, list):
        items = [s.strip() for line in raw.splitlines() for s in line.split(";") if s.strip()]
        return items == list(default)
    return raw == str(default)


class _CityCtx:
    """Контекст города на один запрос: модуль, шапка (`admin_selected_city` — та же функция,
    что у бота, D-04) и право на правку (`per_city_visible_codes`, D-11)."""

    def __init__(self, on: bool, selected: str | None, visible: list[str], common: bool = True):
        self.on = on
        self.selected = selected
        self.visible = visible
        self.common = common

    @property
    def sees_all(self) -> bool:
        return self.common and self.visible == city_codes()


async def _city_ctx(telegram_id: int) -> _CityCtx:
    common = await settings_ops.can_write_common(telegram_id)
    if not await cities_module_on():
        return _CityCtx(False, None, city_codes(), common)
    return _CityCtx(
        True,
        await admin_selected_city(telegram_id),
        await settings_ops.per_city_visible_codes(telegram_id),
        common,
    )


async def _city_header(ctx: _CityCtx) -> dict | None:
    if not ctx.on:
        return None
    selected = ctx.selected
    return {
        "selected": selected,
        "selected_label": ALL_CITIES_LABEL if selected == ALL_CITIES else await city_label(selected),
        "cities": [{"code": code, "label": await city_label(code)} for code in ctx.visible],
        "all_cities": ALL_CITIES,
        "all_cities_label": ALL_CITIES_LABEL,
        "can_select_all": ctx.sees_all,
    }


async def _confirm_text(base: str, value) -> str | None:
    """Текст подтверждения для направления «из текущего значения» — источник один
    (`settings_ops.dangerous_confirm_key`), plain-текст (D-06). Ключи вкладок Sheets — None:
    их подтверждение считается при записи по числу строк вкладки."""
    return await settings_ops.dangerous_confirm_text(base, settings_ops.next_value_from(base, value))


async def _item_for(base: str, ctx: _CityCtx) -> dict:
    """Один элемент ответа для базового ключа реестра с учётом шапки города: при выбранном
    городе per-city ключ едет композитным (`{base}__city__{code}`), при «все города» или
    выключенном модуле — глобальным со счётчиком переопределений (D-03/D-04)."""
    meta = SETTINGS_SCHEMA[base]
    per_city = bool(meta.get("per_city"))
    key = base
    is_city_override = False
    override_labels: list[str] = []

    composite = None
    if per_city and ctx.on and ctx.selected not in (None, ALL_CITIES):
        composite = per_city_key(base, ctx.selected)
    if composite:
        key = composite
        # local_raw — строка именно этого ключа (для base и stale). Пустая и
        # отсутствующая не считаются своим значением города. raw ниже — то, что
        # показываем: своя непустая строка, иначе общий ключ. «off» в общем ключе
        # истинный, поэтому раньше он попадал в raw и уезжал в base как будто
        # город уже был записан.
        local_raw = await get_setting(composite)
        is_city_override = bool(local_raw)
        raw = local_raw if local_raw else await get_setting(base)
        value = await get_setting_typed_for_city(base, ctx.selected)
        editable = ctx.selected in ctx.visible
    else:
        if settings_ops.is_welcome_photo(base):
            raw = await settings_ops.welcome_photo_file_id()
            value = raw
        else:
            raw = await get_setting(base)
            value = await get_setting_typed(base)
        local_raw = raw
        if per_city and ctx.on:
            override_labels = [await city_label(code) for code in await city_override_codes(base)]
        editable = ctx.sees_all if ctx.on else ctx.common

    # Quick 260906-6xe: закрытый набор `multi` (сегодня — modcard_fields) уезжает в JSON
    # ПОДПИСЯМИ, а не кодами (CLAUDE.md) — единственная точка перевода:
    # `settings_schema.multi_labels`, сюда логика маппинга не копируется. `item_spec`
    # конвертирует `options`/`default` сам (та же функция), здесь — только отмеченное
    # значение и строка состояния.
    is_multi = meta.get("type") == "multi"
    value_for_spec = multi_labels(base, value) if is_multi else value

    # Phase 28 (28-08, SU-08, A5): `options_from_step` — динамический набор (в отличие от
    # закрытого `options_ref` у `multi`) — актуальные подписи резолвит РОУТЕР (доступ к
    # `reg_engine`), а не `item_spec` (тот остаётся чистым конструктором из реестра). Подпись,
    # сохранённая раньше и отсутствующая в текущем списке вариантов, не выбрасывается молча
    # (28-UI-SPEC §8) — попадает в `stale_options`, текст маркера — из реестра (D-13, тот же
    # приём, что `miniapp_settings_stale_badge_text` у другого вида «устарело»).
    options_step = meta.get("options_from_step")
    resolved_options = None
    stale_options: list[str] = []
    stale_option_text = None
    if options_step:
        resolved_options = await reg_engine.options(options_step)
        current_labels = value_for_spec if isinstance(value_for_spec, list) else []
        stale_options = [label for label in current_labels if label not in resolved_options]
        if stale_options:
            stale_option_text = await get_setting_typed("miniapp_settings_option_gone_text")

    spec = settings_ops.item_spec(key, raw=raw, value=value_for_spec, is_default=_is_default(raw, meta))
    spec.setdefault("max_len", None)
    if resolved_options is not None:
        spec["options"] = resolved_options
    # UAT 07.09 (T-d6t-05): `display` — «было» в диалоге сохранения и сено для поиска по
    # значению; код там человеку не показываем и искать по коду не заставляем. Ветки
    # multi/options_from_step не трогаем — у них своя подпись выше (value_for_spec уже
    # подписи, не коды).
    if spec.get("option_labels") and not is_multi and not options_step and value is not None:
        display_value = option_label(base, value)
    else:
        display_value = ", ".join(value_for_spec) if is_multi else _display(value)

    spec.update({
        # Запятая, а не перевод строки: строка уезжает в «было» диалога сохранения и в
        # маркер строки списка, где перенос строки выглядит мусором (multi-специфика,
        # обычные списки продолжают печатать через `\n` — `_display`).
        "display": display_value,
        "is_city_override": is_city_override,
        "city_override_count": len(override_labels),
        "city_override_labels": override_labels,
        "confirm_text": await _confirm_text(base, value),
        "search_terms": search_terms(base),
        "editable": editable,
        # Quick 260904-8o3 Task 3 (E5/E6): группа "miniapp" несёт ключи оформления ВПЕРЕМЕШКУ
        # с обычными текстами Mini App (row["theme_preview"] в _sections отмечает всю группу
        # целиком) — фронт различает, какие из group.items реально можно слать в
        # POST /admin/theme/preview, без второго хардкод-списка ключей в JS (T-8o3-02: чужой
        # ключ там 403, случайно попавшая в pending НЕ-тема правка не должна ронять весь запрос
        # превью и уводить экран в «нет доступа», см. api.js::authErrorHandler на любой 403).
        "theme_key": base in web_theme.THEME_KEYS.values(),
        "stale_options": stale_options,
        "stale_option_text": stale_option_text,
    })
    if meta.get("sensitive"):
        shown = sensitive_display(raw)
        spec["display"] = shown
        spec["raw"] = None
        spec["value"] = ""
        spec["help"] = f"{shown}. Пришлите новый ключ, если нужно заменить."
        local_raw = None
    # Секрет в local_raw не кладём: сверка base для него отключена (client_omits_secret).
    spec["local_raw"] = local_raw
    return spec


async def _reg_questions_matrix(ctx: _CityCtx | None = None) -> dict:
    """Для каждой ячейки показываем ответ движка анкеты и ключ для записи в выбранной области.

    Унаследованная ячейка может быть включена, хотя локальной строки нет. Фронт
    отправляет для неё base=null, чтобы обнаружить параллельную правку города.
    """
    city = ctx.selected if ctx and ctx.on and ctx.selected != ALL_CITIES else None
    editable = True
    if ctx is not None:
        if city is not None:
            editable = city in ctx.visible
        else:
            editable = ctx.sees_all if ctx.on else ctx.common
    tracks = (("full", "", "full"), ("party", "__party", "party_overnight"), ("short", "__short", "short"))
    rows = []
    for step, base, *_ in reg_engine.REG_FLOW:
        row = {"step_key": step, "label": reg_engine.label_for(step)}
        for column, suffix, participant in tracks:
            target = base + suffix
            key = per_city_key(target, city) if city else target
            if key is None:
                raise HTTPException(409, {"reason": "city_changed"})
            enabled = await reg_engine.is_step_enabled_for_track(base, participant, city)
            cell = {"key": key, "value": "on" if enabled else "off"}
            if suffix:
                local_raw = await get_setting(key)
                cell["is_inherited"] = local_raw is None
                if editable and local_raw is not None and local_raw != cell["value"]:
                    cell["local_raw"] = local_raw
            if not editable:
                cell["editable"] = False
            row[column] = cell
        rows.append(row)
    matrix = {"rows": rows}
    if not editable:
        matrix["readonly_hint"] = "Только просмотр. Чтобы изменить вопросы, обратитесь к организатору."
    return matrix


async def _enabled_phrase(token: str, ctx: _CityCtx) -> str:
    """Та же фраза «включено», что на экране фичи в чате. Код значения наружу не отдаём."""
    switch = FEATURE_SWITCH.get(token)
    if not switch:
        return switch_phrase(None, None)
    raw = None
    city = ctx.selected
    if ctx.on and city not in (None, ALL_CITIES) and is_per_city(switch):
        composed = per_city_key(switch, city)
        own = await get_setting(composed) if composed else None
        raw = own or await get_setting(switch)
    else:
        raw = await get_setting(switch)
    return switch_phrase(switch, raw)


def _feature_block(keys: list[str], items: list[dict], enabled: str) -> dict:
    """Кучи и строки шапки из реестра. Список строк группы не заменяется."""
    arranged = arrange_feature_keys(keys)
    by_base: dict[str, dict] = {}
    for item in items:
        by_base.setdefault(item["base_key"], item)
    wiring = [key for key in keys if is_wiring_key(key)]
    connected = True
    if wiring:
        connected = False
        for key in wiring:
            item = by_base.get(key)
            meta = SETTINGS_SCHEMA.get(key) or {}
            stored = bool(item and item.get("raw"))
            factory = meta.get("type") == "text" and meta.get("default") not in (None, "")
            if stored or factory:
                connected = True
                break
    missing: list[str] = []
    for key in keys:
        if setting_pile(key) != PILE_DELEGATE:
            continue
        meta = SETTINGS_SCHEMA.get(key) or {}
        if meta.get("type") != "text":
            continue
        item = by_base.get(key)
        if item and item.get("raw"):
            continue
        if meta.get("default") not in (None, ""):
            continue
        missing.append((item or {}).get("label") or meta.get("label") or "Настройка")
    return {
        "piles": arranged["piles"],
        "rare": {"label": RARE_LABEL, "keys": arranged["rare_keys"]},
        "status_lines": feature_status_lines(connected, enabled, missing),
        "empty_text": EMPTY_PILE_TEXT,
    }


async def _sections(ctx: _CityCtx, caps: set[str] | frozenset[str] | None = None) -> tuple[list[dict], int]:
    """Разделы в порядке SECTION_GROUPS; внутри — тумблеры раздела (TOGGLE_SECTION, строки
    уровня раздела, как в боте) и группы в порядке карты; пустое не рисуется. Ключ, не
    попавший ни в одну карту (сторож test_settings_ops держит это множество пустым), уезжает
    в хвостовой раздел, а не теряется молча."""
    by_group: dict[str, list[str]] = {}
    toggles_by_section: dict[str, list[str]] = {}
    leftovers: list[str] = []
    known_groups = {g for _s, _l, groups in settings_ops.SECTION_GROUPS for g in groups}
    for key in settings_ops.editable_keys():
        if _amb_hidden(key, caps):
            continue
        section = settings_ops.TOGGLE_SECTION.get(key)
        group = SETTINGS_SCHEMA[key].get("group")
        if section:
            toggles_by_section.setdefault(section, []).append(key)
        elif group in known_groups:
            by_group.setdefault(group, []).append(key)
        else:
            leftovers.append(key)

    sections: list[dict] = []
    total = 0
    for token, label, groups in settings_ops.SECTION_GROUPS:
        toggles = [await _item_for(k, ctx) for k in toggles_by_section.get(token, [])]
        group_rows = []
        for group in groups:
            keys = by_group.get(group, [])
            if group == "miniapp":
                # Подпись отмены скана остаётся в группе event ради перевода волонтёру,
                # но менеджер ищет её среди настроек приложения.
                keys = list(keys)
                if "checkin_undo_button_text" not in keys:
                    keys.append("checkin_undo_button_text")
            if not keys:
                continue
            items = [await _item_for(k, ctx) for k in keys]
            row = {
                "token": group,
                "label": settings_ops.GROUP_LABELS.get(group, group),
                "items": items,
            }
            row.update(_feature_block(keys, items, await _enabled_phrase(group, ctx)))
            if group == "reg_questions":
                # D-17 Task 3: тот же список ключей, что и `items` выше (флат-список остаётся
                # для поиска, T-19-45), плюс матричный вид трек × вопрос для экрана — тумблеры
                # матрицы шлют трек-композиты (settings_ops.reg_question_track_base), не сами
                # эти ключи.
                row["matrix"] = await _reg_questions_matrix(ctx)
            # Quick 260904-8o3 Task 3 (E5/E6): решение «где рисовать живое превью оформления»
            # принимает СЕРВЕР, не фронт (тот же приём, что row["matrix"] выше) — признак:
            # пересечение ключей группы с web_theme.THEME_KEYS.
            if set(keys) & set(web_theme.THEME_KEYS.values()):
                row["theme_preview"] = True
            group_rows.append(row)
        if not toggles and not group_rows:
            continue
        total += len(toggles) + sum(len(g["items"]) for g in group_rows)
        tier = "main" if token in settings_ops.SETTINGS_MAIN_SECTIONS else "rare"
        sections.append({"token": token, "label": label, "toggles": toggles, "groups": group_rows, "tier": tier})
    if leftovers:
        misc_label = settings_ops.GROUP_LABELS.get("misc", "📦 Прочие")
        items = [await _item_for(k, ctx) for k in leftovers]
        total += len(items)
        misc_group = {"token": "misc", "label": misc_label, "items": items}
        misc_group.update(_feature_block(leftovers, items, await _enabled_phrase("misc", ctx)))
        sections.append({
            "token": "misc",
            "label": misc_label,
            "toggles": [],
            "groups": [misc_group],
            "tier": "rare",
        })
    return sections, total


async def _texts(city: str | None) -> dict[str, str]:
    """Все надписи экрана — ключи `miniapp_settings_*` реестра (план 22-02): экран не хранит
    ни одной строки (Copywriting Contract 22-UI-SPEC)."""
    return {
        key: await get_setting_typed_for_city(key, city)
        for key in settings_ops.editable_keys()
        if key.startswith("miniapp_settings_")
    }


def close_season_copy() -> dict[str, str]:
    """Тексты тихого ряда на экране «Редкое». Отдельного ключа реестра у ряда нет."""
    return {
        "label": "Закрыть сезон",
        "meta": "Первая настройка снова появится. Заявки и люди останутся.",
        "dialog": (
            "Заявки, оплаты и люди останутся в базе. "
            "Плитка «Первая настройка» снова появится на доме."
        ),
        "confirm": "Вернуть первую настройку",
        "cancel": "Оставить как есть",
    }


@router.get("/app/api/admin/settings/all")
async def settings_all(
    p: Principal = Depends(require_cap("settings")),
    _: Principal = Depends(require_section("settings")),
) -> dict:
    # Perf (стенд 17.09: 4.65 с / 2239 SQLite-соединений на этот ответ, миниапп-CONTEXT):
    # весь ~700-ключевой реестр читается из ОДНОГО снимка bot_settings, не по ключу за раз.
    async with settings_snapshot():
        ctx = await _city_ctx(p.telegram_id)
        from miniapp.routers.page import FORM_V2_TEXT_KEYS, screen_texts_for_city

        lang, tr_map = await i18n.context(p.telegram_id)
        sections, total = await _sections(ctx, p.caps)
        return {
            "assignment_version": p.assignment_version,
            "sections": sections,
            "city_header": await _city_header(ctx),
            "texts": await _texts(ctx.selected),
            "screen_texts": await screen_texts_for_city(ctx.selected, lang, tr_map),
            "form_v2_texts": {
                name: await get_setting_typed_for_city(key, ctx.selected) or ""
                for name, key in FORM_V2_TEXT_KEYS.items() if name.startswith("mgr_")
            },
            "total": total,
            "close_season": close_season_copy(),
        }


# Квик 260915-4mu (мастер первой настройки): тумблеры модулей решают состав шагов — то же
# самое, что видит менеджер на экране настроек, мастер не заводит своих флагов. Набор берётся
# из самих шагов (`requires`), как у бота (`handlers/settings/admin_setup_wizard.py`), —
# иначе новый `requires` молча прячет шаг только в одном из двух мастеров.
_SETUP_MODULE_FLAGS = tuple(sorted({s.requires for s in SETUP_STEPS if s.requires}))


async def _wizard_tile_dismissed(ctx: _CityCtx, city: str | None) -> bool:
    """Плитка скрыта при «on». Кто видит все города, читает только общий ключ.
    У привязанного менеджера непустой городской ключ решает сам; пустой — как общий."""
    common_on = (await get_setting_typed("setup_wizard_dismissed")) == "on"
    if not ctx.on or ctx.sees_all:
        return common_on
    composed = per_city_key("setup_wizard_dismissed", city) if city else None
    if not composed:
        return common_on
    raw = await get_setting(composed)
    if raw is None or str(raw).strip() == "":
        return common_on
    return str(raw).strip() == "on"


@router.get("/app/api/admin/setup")
async def setup_status(
    mode: str = Query("full", pattern="^(full|city)$"),
    p: Principal = Depends(require_cap("settings")),
    _: Principal = Depends(require_section("settings")),
) -> dict:
    """Мастер первой настройки — только чтение шагов. Плитку возвращает
    `POST /admin/settings/close-season`."""
    async with settings_snapshot():  # Perf 17.09 — тот же приём, что у settings_all
        ctx = await _city_ctx(p.telegram_id)
        event_type = await get_setting_typed("event_type")
        flags = {name: (await get_setting_typed(name)) == "on" for name in _SETUP_MODULE_FLAGS}

        from services.forum.program import own_forum_date
        from domain.cities import city_reg_close_date, is_city_registration_open

        # Шапка «Все города» и выключенный модуль оба дают selected не-город.
        # Для forum_date это разные случаи: модуль включён — даты нет, пока не выбран город.
        forum_city = ctx.selected if ctx.on and ctx.selected not in (None, ALL_CITIES) else None
        pick_city_note = (
            "Выберите город в шапке мастера. Дата начала форума берётся только "
            "из даты выбранного города."
        )
        header = await _city_header(ctx)
        mode_hint = SETUP_TEXTS["full_hint"]
        steps_out = []
        done_count = 0
        total = 0
        steps = visible_steps(event_type, flags)
        if mode == "city":
            if forum_city is None or forum_city not in ctx.visible:
                steps = []
                mode_hint = SETUP_TEXTS["choose_city_text" if ctx.on and ctx.visible else "no_cities"]
            else:
                steps = city_steps(steps)
                mode_hint = SETUP_TEXTS["city_hint"]
        if forum_city and forum_city in ctx.visible:
            state = "приём открыт" if await is_city_registration_open(forum_city) else "приём закрыт"
            mode_hint += f" {await city_label(forum_city)} — {state}."
        numbers = step_numbers(steps)
        for step in steps:
            fields_out = [await _item_for(key, ctx) for key in step.fields]
            for item in fields_out:
                base = item["base_key"]
                if base == "city_options":
                    item.update(label=SETUP_TEXTS["options_label"], help=SETUP_TEXTS["options_help"],
                                placeholder="Введите город и нажмите Enter")
                if base == "reg_q_city":
                    item["label"] = SETUP_TEXTS["residence_label"]
                if base in ("reg_q_city", "event_city_enabled"):
                    item["texts"] = {"on": "Включено", "off": "Выключено"}
                if base == "city_reg_close_date":
                    if forum_city is None:
                        item.update(editable=False, help=SETUP_TEXTS["choose_city_text"])
                    else:
                        item["help"] = "Этот срок действует только для выбранного города. При очистке поля вернётся общий срок, если он задан."
                if ctx.on and base == "forum_date":
                    # Своя дата города остаётся. Общая, унаследованная и дата шапки
                    # «Все города» в поле не показываются — иначе шаг выглядит закрытым.
                    if forum_city is None or not item.get("is_city_override"):
                        item["value"] = None
                        item["display"] = ""
                        item["is_default"] = True
                        item["raw"] = None if forum_city is None else item.get("local_raw")
                    if forum_city is None:
                        item["editable"] = False
                        item["help"] = f"{pick_city_note}\n\n{item.get('help') or ''}".strip()
            if step.toggles:  # кнопки меню: «задано» = включена (значение «off» тоже непустое)
                filled = {key: item["value"] == "on" for key, item in zip(step.fields, fields_out)}
            else:
                filled = {
                    key: (
                        step.accept_default or not item["is_default"]
                        or (step.explicit_choice and item["raw"] not in (None, ""))
                    ) and item["display"] != ""
                    for key, item in zip(step.fields, fields_out)
                }
            if "forum_date" in filled:
                filled["forum_date"] = (
                    (not ctx.on or forum_city is not None) and await own_forum_date(forum_city) is not None
                )
            if "city_reg_close_date" in filled:
                filled["city_reg_close_date"] = bool(forum_city and await city_reg_close_date(forum_city))
            counts = step.kind == "fields"
            done = step_done(step, filled)
            if counts:
                total += 1
                if done:
                    done_count += 1
            hint = step.hint
            if ctx.on and forum_city is None and "forum_date" in step.fields:
                hint = f"{step.hint} {pick_city_note}"
            steps_out.append({
                "key": step.key,
                "title": step.title,
                "hint": hint,
                "kind": step.kind,
                "counts": counts,
                "done": done,
                # «Шаг n из m» по шагам с полями — тот же знаменатель, что у total; у подсказок None.
                "n": numbers.get(step.key, (None, None))[0],
                "m": numbers.get(step.key, (None, None))[1],
                "fields": fields_out,
                "link": {"hash": step.link[0], "label": step.link[1]} if step.link else None,
            })

        dismissed = await _wizard_tile_dismissed(ctx, p.city)
    return {
        "assignment_version": p.assignment_version,
        "event_type": event_type,
        "mode": mode,
        "mode_hint": mode_hint,
        "city_header": header,
        "steps": steps_out,
        "done_count": done_count,
        "total": total,
        "show_tile": (not dismissed) and done_count < total,
        "texts": {
            **SETUP_TEXTS,
            "assignment_changed_text": (
                "Изменились права доступа или выбранный город. "
                "Если вы меняли поля, скопируйте введённые данные перед обновлением."
            ),
            "assignment_reload_text": "Обновить мастер",
        },
    }


@router.post("/app/api/admin/settings/close-season")
async def settings_close_season(
    p: Principal = Depends(require_cap("settings")),
    _: Principal = Depends(require_section("settings")),
) -> dict:
    """Вернуть плитку первой настройки. Общий ключ пишет тот, кто видит все города
    или у кого модуль городов выключен. Привязанный менеджер общий ключ не пишет:
    сервер сам кладёт «off» в ключ его города. Код города из запроса не читается."""
    ctx = await _city_ctx(p.telegram_id)
    if not ctx.on or ctx.sees_all:
        key = "setup_wizard_dismissed"
    else:
        key = per_city_key("setup_wizard_dismissed", p.city) if p.city else None
        if key is None:
            raise HTTPException(403, {
                "reason": "no_city",
                "text": settings_ops.COMMON_DENIED_TEXT,
            })
    try:
        await set_setting_by_admin(p.telegram_id, key, "off")
    except CommonSettingDenied:
        raise HTTPException(403, {
            "reason": "common_denied",
            "text": settings_ops.COMMON_DENIED_TEXT,
        })
    return {"ok": True}


class CityIn(BaseModel):
    code: str


@router.post("/app/api/admin/settings/city")
async def settings_city(
    body: CityIn,
    p: Principal = Depends(require_cap("settings")),
    _: Principal = Depends(require_section("settings")),
) -> dict:
    """Переключение шапки города — тот же `cities.set_admin_city`, что и в боте (D-04): один
    замок на город менеджера, одна запись `admin_city__{id}` в bot_settings."""
    if not await cities_module_on():
        raise HTTPException(400, {"reason": "cities_off"})
    if not await set_admin_city(p.telegram_id, body.code):
        raise HTTPException(400, {"reason": "bad_city"})
    header = await _city_header(await _city_ctx(p.telegram_id))
    assert header is not None
    return header


# ══ Phase 22 (22-04): атомарный пакет правок ═════════════════════════════════════════════


class BatchChange(BaseModel):
    key: str
    value: str | None = None  # None = сброс к значению по умолчанию (D-10, «-» бота)


class SettingsBatchIn(BaseModel):
    assignment_version: str | None = None
    changes: list[BatchChange]
    base: dict[str, str | None] = {}  # строка, которую видел экран (D-09, D006)
    confirm: list[str] = []  # ключи, подтверждённые в диалоге (опасные, вкладки, stale)
    # «local»: base — строка самого ключа, null = своей записи не было.
    # Нет поля: старый редактор прислал показанное значение и не сказал, городская это строка или общая.
    base_contract: str | None = None


_LOCAL_BASE_CONTRACT = "local"


async def _batch_base_is_fresh(
    key: str,
    current: str | None,
    presented: str | None,
    *,
    local_contract: bool,
) -> bool:
    """Свежий ли предложенный base. Одно правило и для записи, и для сброса.

    Контракт `local` сравнивает base со строкой этого ключа. null совпадает только
    с отсутствием строки, явный «off» — только с записанным «off».

    Без контракта клиент прислал показанное значение. У обычного ключа оно и есть
    строка ключа. У города то же показанное «off» бывает и общей строкой, и явным
    локальным «off», и сбросом такого «off». Совпадение с общим значением не
    доказывает, что чужой правки не было, поэтому такую правку не принимаем.
    Отличающееся непустое локальное значение мог показать только городской ключ.
    """
    if local_contract:
        return current == presented
    split = split_per_city_key(key)
    if split is None:
        return current == presented
    if current != presented:
        return False
    if not current:
        # Пустой base — заявление «строки не было», не показанное общее значение.
        return True
    return current != await get_setting(split[0])


async def _stale_notice(key: str, base: str, current: str | None, ctx: _CityCtx) -> dict:
    """Что сейчас в боте. Для города — то же наследование, что отдаёт список настроек."""
    if settings_ops.is_welcome_photo(key):
        value = current
    elif key == base:
        value = await get_setting_typed(key)
    else:
        value = current
    notice = {"key": key, "raw": current, "value": value}
    split = split_per_city_key(key)
    if split is None or split[0] != base:
        return notice
    item = await _item_for(base, ctx)
    if item.get("key") != key:
        return notice
    notice["value"] = item["value"]
    notice["local_raw"] = item["local_raw"]
    notice["shown_raw"] = item["raw"]
    notice["display"] = item["display"]
    notice["is_city_override"] = item["is_city_override"]
    notice["is_default"] = item["is_default"]
    return notice


def _editable_target(key: str) -> str | None:
    """База ключа из `changes`, если его можно править из веба: сам ключ реестра, per-city
    композит над per_city-ключом реестра, либо трек-композит вопроса анкеты
    (D-17 Task 3, `settings_ops.reg_question_track_base`). Иначе None -> 403 not_editable.

    Трек-композит возвращается САМ СОБОЙ (не своей базой) — у него нет `item_spec`-обёртки
    (матрица красит ячейку сама, без переотрисовки `item`, см. `settings_batch` ниже), в
    отличие от per-city композита, для которого `_item_for(base, ctx)` с шапкой города сам
    пересчитывает правильный составной ключ ответа."""
    if settings_ops.reg_question_track_base(key) is not None:
        return key
    if settings_ops.reg_setting_city_track_base(key) is not None:
        return key
    base = settings_ops.base_setting_key(key)
    if base not in settings_ops.editable_keys():
        return None
    if key != base and not SETTINGS_SCHEMA[base].get("per_city"):
        return None
    return base


@router.post("/app/api/admin/settings/batch")
async def settings_batch(
    body: SettingsBatchIn,
    p: Principal = Depends(require_cap("settings")),
    _: Principal = Depends(require_section("settings")),
) -> dict:
    """Две фазы, между ними ни одной записи (D-08, T-22-02): (1) по каждому ключу — право на
    правку, `stale`-сверка `base` с текущим сырым значением, проверки бота
    (`settings_ops.validate_batch_item`); (2) только
    при пустых `errors`/`needs_confirm`/`stale` — `commit_batch_item` по каждому ключу.
    HTTP 200 и при непустых `errors` — это состояние формы, а не отказ запроса."""
    from domain.access.assignments import load_access
    if p.assignment_version or body.assignment_version:
        if not p.assignment_version or p.assignment_version != body.assignment_version:
            raise HTTPException(409, {"reason": "assignment_changed"})
        if any(settings_ops.writes_common_value(c.key) for c in body.changes):
            if not await settings_ops.can_write_common(p.telegram_id):
                raise HTTPException(403, {"reason": "common_denied"})
    seen: set[str] = set()
    targets: dict[str, str] = {}
    for change in body.changes:
        if change.key in seen:
            raise HTTPException(400, {"reason": "duplicate_key", "key": change.key})
        seen.add(change.key)
        base = _editable_target(change.key)
        if base is None or _amb_hidden(change.key, p.caps):
            raise HTTPException(403, {"reason": "not_editable", "key": change.key})
        targets[change.key] = base

    if body.base_contract not in (None, "", _LOCAL_BASE_CONTRACT):
        raise HTTPException(400, {"reason": "bad_base_contract"})
    local_contract = body.base_contract == _LOCAL_BASE_CONTRACT

    # Perf 17.09: один снимок на весь пакет — фаза 1 (проверки), фаза 2 (запись) и пересборка
    # `items` в конце читают/пишут его; `set_setting`/`delete_setting` изнутри `commit_batch_item`
    # обновляют этот же снимок (database.db.settings_snapshot), так что пересборка `items` видит
    # только что записанные значения, не старые.
    async with settings_snapshot():
        ctx = await _city_ctx(p.telegram_id)
        confirmed = set(body.confirm)
        errors: dict[str, str] = {}
        needs_confirm: list[dict] = []
        stale: list[dict] = []
        warnings: dict[str, str] = {}
        checked: dict[str, str | None] = {}

        # Фаза 1 — проверки по всем ключам.
        for change in body.changes:
            key = change.key
            if key in body.base and key not in confirmed:
                current = (
                    await settings_ops.welcome_photo_file_id()
                    if settings_ops.is_welcome_photo(key)
                    else await get_setting(key)
                )
                presented = body.base[key]
                if not client_omits_secret(key, presented) and not await _batch_base_is_fresh(
                    key, current, presented, local_contract=local_contract,
                ):
                    stale.append(await _stale_notice(key, targets[key], current, ctx))
            # Квик 260919-mlu: здесь стояла проба вкладки Google Sheets (`tab_row_count`) для
            # ключей SHEET_TAB_WRITE_MODE — веб-версия гейта 260815-3hw. Ветка стала
            # недостижимой: все эти ключи ушли из `editable_keys()` (settings_ops.EXCLUDED_KEYS)
            # и отбиваются выше как `not_editable`, ещё до фазы проверок. Веб-гейт умел только
            # «новая вкладка уже существует» и НЕ умел главного — предложить переименовать
            # СТАРУЮ вкладку вместе с данными, из-за чего правка из приложения бросала строки
            # в осиротевшем листе. Живой гейт — в боте (handlers/sheets/admin_sheet_tabs.py).
            if ctx.on and key == "forum_date":
                # При включённых городах форумные функции читают только дату города; общий
                # ключ молча игнорировался бы (тот же запрет, что у бота с шапкой «Все города»).
                errors[key] = ("Дата форума задаётся для города: выберите город в шапке сверху. "
                               "Общей даты «для всех» нет — QR, SOS и меню дня форума берут "
                               "только дату своего города.")
                continue
            probe = None
            check = await settings_ops.validate_batch_item(
                key, change.value,
                visible_codes=ctx.visible, selected_city=ctx.selected, cities_on=ctx.on,
                tab_probe=probe, confirmed=key in confirmed, defer_tier_order=True,
            )
            if check.error:
                errors[key] = check.error
                continue
            if check.needs_confirm:
                needs_confirm.append({"key": key, "text": check.needs_confirm})
                continue
            if check.warning:
                warnings[key] = check.warning
            checked[key] = check.value

        if not errors and not needs_confirm and not stale:
            errors.update(await settings_ops.proposed_tier_errors(checked))

        saved: list[str] = []
        bot_applied = True
        if not errors and not needs_confirm and not stale:
            # Фаза 2 — записи. Аудит «кто правит» — та же строка, что у бота (Quick 260820-rms).
            # Имя бота: прежнее значение — в очередь, бот вернёт его, если Telegram откажет.
            prev_bot_name = await get_setting("bot_name")
            # До записи сырое значение ещё прежнее. В очередь попадут только ключи, которые
            # реально сохранились: переход модерации в «авто», не повтор уже стоящего авто.
            raw_now = {change.key: await get_setting(change.key) for change in body.changes}
            turned_auto = settings_ops.approval_keys_turned_auto(
                [(change.key, checked.get(change.key)) for change in body.changes],
                raw_now,
            )
            # Ключи, которые ФАКТИЧЕСКИ тронуты записью: событие для бота ставится по ним, даже
            # если пакет упал на середине — иначе бот не применит хуки уже сохранённого.
            event_keys: list[str] = []
            failure: tuple[str, Exception] | None = None
            failing_key = ""
            batch_changed = any(raw_now.get(change.key) != checked.get(change.key) for change in body.changes)
            from services.settings.audit import (
                claim_setting_surface, hold_setting_emit, note_setting_intent, release_setting_emit,
            )
            via = "cookie" if p.via == "cookie" else None
            if batch_changed:
                await note_setting_intent(
                    p.telegram_id, entry_type="accepted_step", button="save_setting",
                    screen="settings", channel="miniapp", via=via,
                )
            hold = hold_setting_emit(True)
            try:
                for change in body.changes:
                    if p.assignment_version and (await load_access(p.telegram_id)).version != p.assignment_version:
                        raise HTTPException(409, {"reason": "assignment_changed"})
                    key = failing_key = change.key
                    logger.info(f"admin {p.telegram_id} правит настройку {key}")
                    event_keys.append(key)
                    warning = await settings_ops.commit_batch_item(
                        key, checked[key], p.telegram_id, written=event_keys)
                    if warning:
                        warnings[key] = (warnings.get(key, "") + "\n\n" + warning).strip()
                    saved.append(key)
                recheck_keys = [key for key in saved if affects_reject_rules(key)]
                if recheck_keys:
                    # Сбой очереди не откатывает уже записанные настройки.
                    try:
                        from miniapp.outbox import enqueue

                        await enqueue("reject_rules_recheck", {"keys": recheck_keys})
                    except Exception as exc:  # noqa: BLE001 — сохранение важнее уведомления
                        logger.warning(
                            "settings/batch: пересчёт правил автоотказа не поставлен в очередь: %s",
                            exc,
                        )
                # E5 (quick 260904-de4): смена пресета в вебе обязана дописать ручки пресета — тот
                # же приём, что у кнопки пресета в боте (`miniapp_preset_apply`). Дозапись — ТОЛЬКО
                # после успешной фазы 2 (право "settings" уже проверил `require_cap` выше), только
                # по ключам из `web_theme.THEME_KEYS`, значения — из `PRESETS`, не из тела запроса
                # (T-de4-03).
                preset_key = web_theme.THEME_KEYS["preset"]
                if preset_key in saved:
                    preset_name = checked.get(preset_key)
                    if isinstance(preset_name, str) and preset_name in web_theme.PRESETS:
                        preset_writes = web_theme.preset_handle_writes(preset_name, skip_keys=seen)
                        for handle_key, handle_value in preset_writes.items():
                            failing_key = handle_key
                            event_keys.append(handle_key)
                            await write_setting_logged(p.telegram_id, handle_key, handle_value)
                            targets[handle_key] = handle_key
                            saved.append(handle_key)
                        logger.info(f"admin {p.telegram_id} применил пресет {preset_name} в вебе")
            except Exception as exc:  # noqa: BLE001 — сообщаем, что успело сохранилось
                logger.exception("settings/batch: запись упала на ключе %s", failing_key)
                failure = (failing_key, exc)
            finally:
                release_setting_emit(hold)
            if batch_changed:
                from services.applications.applications import product_emit
                surface = claim_setting_surface(p.telegram_id)
                await product_emit(
                    p.telegram_id, "setting_save",
                    "failed" if failure else "succeeded",
                    role="organizer", operation=None, channel="miniapp",
                    entry_type=surface.get("entry_type", "accepted_step"),
                    button=surface.get("button", "save_setting"),
                    screen=surface.get("screen", "settings"),
                    step="fail" if failure else "save",
                    via=surface.get("via", via),
                    flow_id=surface.get("flow_id"),
                )
            if event_keys:
                # Реакции на правку (описание бота, время «Итогов дня», автоотказ) живут в
                # процессе бота — просим его через очередь, как после записи из бота.
                # Алерт «модерацию выключили» бот шлёт сам: у процесса приложения бота нет.
                alert_keys = [key for key in turned_auto if key in set(saved)]
                extra = {"approval_turned_auto": alert_keys} if alert_keys else {}
                bot_applied = await _tell_bot(list(dict.fromkeys(event_keys)), p.telegram_id,
                                              prev_bot_name=prev_bot_name, **extra)
            if failure:
                raise HTTPException(500, {
                    "reason": "partial_save",
                    "saved": saved,
                    "failed_key": failure[0],
                    "bot_applied": bot_applied,
                    "text": ("Сохранилось не всё: " + (f"записано {len(saved)}, " if saved else "")
                             + "остальное не записалось. Откройте раздел заново, проверьте "
                             "значения и повторите сохранение."),
                })
        else:
            warnings = {}

        # Свежие элементы затронутых ключей — экран не перезапрашивает весь реестр. Трек-композит
        # (D-17 Task 3) и трек×город композит (Phase 25 CITYQ-01) сюда не попадают: у них нет
        # item_spec-обёртки (targets[key] == key, не обычный ключ реестра), матрица красит свою
        # ячейку сама — фронт уже знает точное записанное значение (тумблер матрицы всегда шлёт
        # явное "on"/"off", не сброс). Для всех остальных ключей `base_setting_key` — единственный
        # нормализатор композита к базе реестра перед `_item_for`/`SETTINGS_SCHEMA[...]`: он же
        # режет и обычный per-city композит без трека (`{base}__city__{code}`, любой ключ с
        # `per_city: True`, не только `reg_q_*`), и совпадает с тем, что `_item_for` дальше сам
        # пересчитывает нужный композит ответа по шапке города (D-03/D-04) — передавать в него уже
        # готовый композит вместо базы означало бы падение на `SETTINGS_SCHEMA[композит]`.
        ctx = await _city_ctx(p.telegram_id)
        items = [
            await _item_for(settings_ops.base_setting_key(key), ctx)
            for key in saved
            if settings_ops.reg_question_track_base(key) is None
            and settings_ops.reg_setting_city_track_base(key) is None
        ]
        return {
            "saved": saved,
            "errors": errors,
            "needs_confirm": needs_confirm,
            "stale": stale,
            "warnings": warnings,
            "items": items,
            "bot_applied": bot_applied,
            "notice": "" if bot_applied else BOT_NOT_NOTIFIED_TEXT,
        }


# ══ Phase 22 (22-04, D-07): превью — текст глазами делегата, до сохранения ═══════════════


@router.get("/app/api/admin/settings/preview")
async def settings_preview(
    key: str = Query(...),
    value: str = Query(""),
    after_reset: bool = Query(False),
    p: Principal = Depends(require_cap("settings")),
    _: Principal = Depends(require_section("settings")),
) -> dict:
    """Значение берётся из запроса (ещё не сохранённое), плейсхолдеры подставляются теми же
    `.replace`-цепочками, что у консьюмеров бота; результат — plain-текст для DOM.

    `after_reset` на ключе города считает текст после удаления этого ключа и присланное
    value не использует. В настройку ничего не пишет.
    """
    if _editable_target(key) is None:
        raise HTTPException(403, {"reason": "not_editable", "key": key})
    selected = await admin_selected_city(p.telegram_id)
    header = None if selected in (None, ALL_CITIES) else selected
    split = split_per_city_key(key)
    if after_reset:
        value = await settings_ops.text_after_reset(key, header)
        sample_city = split[1] if split else header
    else:
        sample_city = header
    samples = await settings_ops.preview_samples(sample_city)
    return {"text": settings_ops.preview_text(key, value, samples=samples)}


# ══ Quick 260904-8o3 Task 3 (E5/E6, T-8o3-02): живое превью оформления, ДО сохранения ═════


class ThemePreviewIn(BaseModel):
    changes: list[BatchChange]


@router.post("/app/api/admin/theme/preview")
async def theme_preview(
    body: ThemePreviewIn,
    p: Principal = Depends(require_cap("settings")),
    _: Principal = Depends(require_section("settings")),
) -> dict:
    """Мини-плита «🎨 Оформление» на экране настроек должна реагировать на смену пресета/
    паттерна/шрифта ДО того, как менеджер нажмёт «Сохранить» (владелец 04.09, E5/E6: сегодня
    видна только полоска сверху). Ручка НИЧЕГО не пишет в БД — читает текущие значения
    `web_theme.THEME_KEYS`, накладывает сверху черновик `changes` и пересчитывает CSS-
    переменные тем же `resolve_theme`/`theme_css_vars`, что и боевая `/app/theme.css`.

    Ключ вне `THEME_KEYS.values()` — недоверенный вход с клиента (T-8o3-02) — отклоняется
    403 `not_editable`, не тихим игнором: экран мог бы иначе прислать чужой ключ реестра
    незамеченным.

    Quick 260904-de4 (E5, второй корень): чтения — СЫРЫЕ (`get_setting`, `None` = «не
    задано»), а не `get_setting_typed`: незаданная ручка приходила бы дефолтом реестра, и
    `resolve_theme` считал бы любое валидное значение явной ручкой — пресет в превью никогда
    не побеждал бы. Если среди `changes` пришла смена пресета на валидное имя — подмешиваем
    `preset_handle_writes` (те же ручки, что допишет `settings_batch` при сохранении) поверх
    ключей из `changes`: превью обязано показывать РОВНО то состояние, которое даст
    «Сохранить», иначе менеджер увидит одно, а получит другое."""
    theme_keys = set(web_theme.THEME_KEYS.values())
    for change in body.changes:
        if change.key not in theme_keys:
            raise HTTPException(403, {"reason": "not_editable", "key": change.key})

    settings = {key: await get_setting(key) for key in theme_keys}
    changed_keys = {change.key for change in body.changes}
    for change in body.changes:
        settings[change.key] = change.value

    preset_key = web_theme.THEME_KEYS["preset"]
    if preset_key in changed_keys:
        preset_writes = web_theme.preset_handle_writes(settings[preset_key], skip_keys=changed_keys)
        settings.update(preset_writes)

    resolved = web_theme.resolve_theme(settings)
    return {
        "vars": web_theme.theme_css_vars(resolved),
        # Quick 260904-kk6 (E5/T-kk6-02): та же форма, что у `/app/api/me`
        # (miniapp/routers/page.py:246) — состояние для клиента, НЕ команда рисовать: сама
        # картинка уже погашена `--plate-pattern: none` внутри `theme_css_vars` выше. Флаг
        # считается сервером из `resolve_theme(settings)`, а не берётся из `body.changes`, так
        # что подделать его с клиента нельзя. Класс на контейнере мини-плиты не понадобился —
        # `--plate-pattern` из `vars` уже гасит фон сам (`applyThemePreviewVars` в settings.js
        # просто раскладывает vars на CSS-переменные плиты).
        "pattern_enabled": resolved["pattern_enabled"] == "on",
    }


__all__ = ["router", "EDITABLE_KEYS"]
