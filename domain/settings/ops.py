"""Правила настроек — общие для бота и веб-слоя Mini App, БЕЗ aiogram.

Перенесено из `handlers/settings/admin_settings.py` byte-for-byte (Phase 22, план 22-01, D-12):
`_apply_event_type_preset` -> `apply_event_type_preset`, `_SHEET_TAB_WRITE_MODE` ->
`SHEET_TAB_WRITE_MODE`, `HTML_SETTINGS` (имя то же), `_after_tab_setting_saved` ->
`after_tab_setting_saved`, `_per_city_visible_codes` -> `per_city_visible_codes`,
`_base_setting_key` -> `base_setting_key`, `_tab_confirm_text` -> `tab_confirm_text_html`,
`_tab_check_failed_warning` -> `tab_check_failed_warning`. `admin_settings.py` импортирует
отсюда и держит модульные алиасы под старыми приватными именами — тела хендлеров и их
порядок не тронуты (golden-снапшот `test_refac_snapshot_260816.py`).

Причина выноса — `miniapp/` (FastAPI-процесс) не имеет права импортировать aiogram-модуль
(`miniapp/deps.py`: «Модуль aiogram-free»), а `admin_settings.py` стоит на потолке размера
(`tests/test_module_size_convention_260816.py`). Без этого модуля веб-слой фазы 22 либо
тянет за собой бота целиком, либо заводит вторую копию правил — та же формула, что у
соседнего `domain/settings/validation.py`.

Плюс — четыре карты, ВЫВЕДЕННЫЕ из `SETTINGS_SCHEMA`/`admin_settings.SETTINGS_GROUPS`/
`admin_sections.SECTIONS`, отвечающие на вопрос «что веб даёт править, где это лежит и что
опасно» (D-01/D-02/D-08/D-13): `editable_keys`, `SECTION_GROUPS`, `TOGGLE_SECTION`,
`DANGEROUS_KEYS`, конструктор `item_spec`.

Зависимости — ТОЛЬКО `config`/`settings_schema`/`cities`/`database.db`/`services.sheets.sheets`
(тот же `_reset_sheet_cache`, что и раньше), ни одного импорта `aiogram` или `handlers.*`
(сторож `tests/test_settings_ops.py::test_settings_ops_module_does_not_load_aiogram`).

Phase 28 (28-10, SU-11): плюс корневой `reg_presets` (тоже aiogram-free, см. его докстринг) —
`apply_event_type_preset("skillup")` зовёт тот же bulk-writer, что кнопка пресета в боте.

Quick 260919-mlu (Task 2): плюс расчёт плана переименования вкладок — `SHEET_TAB_NAME_KEYS`,
`normalize_tab_prefix`, `bot_tab_prefix`, `TabTarget`, `current_tab_titles`,
`plan_prefix_renames`. Чистая логика (без записи в Sheets — та же граница, что у остального
модуля: пишет `handlers/sheets/admin_sheet_tabs.py`, здесь только «что считать своим и как назвать»).
"""
from __future__ import annotations

import html as html_module
import re
from dataclasses import dataclass

from config import config
from domain.cities import (
    ALL_CITIES, PER_CITY_SEP, city_codes, city_label, city_reg_close_date, city_tab_base,
    delegation_close_rejects, get_city, get_setting_typed_for_city, normalize_city,
    split_per_city_key, tab_suffix,
)
from database.db import delete_setting, get_setting, get_staff_city, set_setting
from domain.regform.presets import apply_reg_preset
from services.sheets.sheets import _reset_sheet_cache
import domain.settings.placeholders as settings_placeholders
from domain.settings.schema import SETTINGS_SCHEMA, get_setting_typed, multi_labels, multi_options
from domain.settings.validation import (
    AMB_THRESHOLD_KEYS, amb_threshold_order_error, is_command_like, validate_setting_value,
)


# ── event_type preset (D-05) ──────────────────────────────────────────────────────────────

async def apply_event_type_preset(event_type: str, admin_id: int | None = None) -> list[str]:
    """D-05: event type presets module flags; each is still manually overridable after.
    conference → payment+consent+вопрос о ЛК ON; forum → payment+consent OFF; custom → no change.
    Phase 28 (28-10, SU-11): fourth branch "skillup" → the whole «🎓 Форум СкиллАп» preset
    (reg_presets.apply_reg_preset), the same bulk-writer the bot's preset button calls —
    web and bot apply identical state (T-28-10-01).

    Пишет с автором (`admin_id`) через `write_setting_logged` и возвращает все записанные ключи:
    бот гонит по ним хуки (`settings_audit.run_setting_hooks_batch`), приложение ставит в очередь
    `settings_changed` — иначе пресет менял бы десятки настроек без следа в логе и без реакции."""
    from services.settings.audit import write_setting_logged

    writes: dict[str, str] = {}
    if event_type == "conference":
        writes = {"payment_enabled": "on", "consent_enabled": "on",
                  # Делегаты конференции — члены АЙСЕК, их ЛК нужен в заявке.
                  "reg_q_lc": "on"}
    elif event_type == "forum":
        writes = {"payment_enabled": "off", "consent_enabled": "off"}
    elif event_type == "skillup":
        return await apply_reg_preset("skillup", admin_id)
    for key, value in writes.items():
        await write_setting_logged(admin_id, key, value)
    # "custom" → no change (manual control)
    return list(writes)


# ── per-city право на правку (Phase 09.2/09.3) ──────────────────────────────────────────────

def writes_common_value(key: str) -> bool:
    """Запись ключа меняет значение для всех городов: это не городское значение
    (`{base}__city__{code}`), а сам ключ — общая настройка или общее значение городской."""
    return PER_CITY_SEP not in key


def sees_all_cities(visible_codes: list[str]) -> bool:
    return set(visible_codes) == set(city_codes())


async def can_write_common(admin_id: int | None) -> bool:
    """Общее значение (одно на все города) пишет только тот, кто видит все города: суперадмин
    или менеджер без привязки к городу. Привязанный к городу правит только свой город — иначе,
    правя «свою» настройку, он менял бы её чужим городам. Модуль городов выключен — город
    один, правило не действует. Единое правило бота (handlers/settings/admin_settings_global.py) и
    приложения (validate_batch_item)."""
    from domain.cities import cities_module_on  # ленивый: cities тянет БД, settings_ops импортируют в тестах без неё

    if admin_id is None or admin_id in config.ADMIN_IDS:
        return True
    from domain.access.assignments import load_access
    access = await load_access(admin_id)
    if access.scoped:
        return access.allows("common", "*") and access.allows("settings", "*")
    if not await cities_module_on():
        return True
    return not await get_staff_city(admin_id)


async def per_city_visible_codes(admin_id: int) -> list[str]:
    """Which city codes this admin may edit — a RIGHT, not a filter (Phase 07.2 terminology).
    Superadmins (config.ADMIN_IDS) see every city; a manager bound to a city (get_staff_city)
    sees exactly that one; an unbound manager sees all."""
    if admin_id in config.ADMIN_IDS:
        return city_codes()
    from domain.access.assignments import load_access
    access = await load_access(admin_id)
    if access.scoped:
        return [code for code in city_codes() if access.allows("settings", code)]
    bound = await get_staff_city(admin_id)
    if bound:
        return [normalize_city(bound)]
    return city_codes()


# ── HTML-разметка текстовых ключей ────────────────────────────────────────────────────────

# Канал после новой заявки. Веб кладёт их в «📋 Заявки» по группе "apps" в реестре;
# бот перечисляет те же ключи в _APPS_FIELD_ORDER.
REG_CHANNEL_KEYS = ("reg_channel_enabled", "reg_channel_label", "reg_channel_url")

HTML_SETTINGS = {
    "start_text", "start_text_registered", "start_text_returning", "start_text_rejected",
    "reg_complete_text",
    "approve_text", "approve_text__party",
    # Phase 17.1 (17.1-03): единая политика для текстовых ключей 17.1 — если prompt обещает
    # менеджеру «Поддерживается HTML», ввод берётся из message.html_text (жирный/курсив из
    # Telegram сохраняются, «<»/«&» экранируются сами), как у соседей выше. Ключи, которые
    # консьюмер дополнительно html.escape'ит (preselect_*) или шлёт с parse_mode=None,
    # сюда НЕ входят. Инвариант «prompt говорит HTML <=> ключ здесь» сторожит
    # tests/test_delegate_texts_registry_260819.py::test_html_promise_in_prompt_matches_html_settings.
    "pending_gate_text",
    "waitlist_delegate_text",  # лист ожидания: письмо уходит с parse_mode="HTML"
    # Напоминание и отмена слота: send_message без parse_mode, у бота дефолт HTML.
    # Сырой «<» из message.text роняет отправку; отмена слота ещё и глотает ошибку.
    "interview_reminder_text", "interview_slot_cancelled_text",
    "poll_intro_text",  # опросы: вступление шлётся send_message с parse_mode=HTML (default бота)
    "start_returning_cta_text", "recall_generic_prompt_text",
    "payment_option_picker_header_text", "payment_details_template_text",
    "payment_pay_later_text", "payment_pay_later_menu_hint_text",
    "payment_receipt_received_text",
    "shop_reserved_text", "shop_my_reservations_header_text",  # бронь в магазине: сообщения с parse_mode=HTML
    "leaderboard_header_text", "leaderboard_rank_line_text",
    "balance_history_header_text", "referral_list_header_text",
    "game_wizard_preview_title",  # Phase 16 (16-03): заголовок превью финального шага визарда
    "program_empty_text", "speakers_empty_text", "contacts_empty_text",
    "ask_question_prompt_text", "ask_question_sent_text",
    # Quick 260906-8uq: faq_ask_button_text — подпись inline-кнопки (Telegram не парсит
    # разметку в тексте кнопки) — сюда НЕ входит, только сообщения экрана FAQ.
    "faq_intro_text", "faq_empty_text",
    # Phase 21 Plan 02 (FORM-SYNC-04): анкета Mini App — три ключа уходят сообщением в чат
    # с parse_mode="HTML" (реестровый текст, не badge/подпись кнопки).
    "reg_sync_from_app_text", "reg_resume_restart_confirm_text", "reg_form_closed_text",
    # Phase 32 (32-02): тексты волн — prompt каждого явно обещает «Поддерживается HTML»
    # (wave_rating_header_text несёт <b> в самом дефолте).
    "wave_start_message_text", "wave_deadline_reminder_text", "wave_results_announce_text",
    "wave_results_winner_text", "wave_rating_header_text", "wave_end_manager_text",
    # Ступени амбассадоров СкиллАп: уведомления уходят с parse_mode="HTML", prompt обещает HTML.
    "amb_tier1_text", "amb_tier2_granted_text", "amb_tier2_waitlist_text", "amb_tier3_text",
    "amb_tier4_text", "amb_tier5_text", "amb_tier1_waitlist_text", "amb_tier3_waitlist_text",
    "amb_tier4_waitlist_text", "amb_tier5_waitlist_text",
    # Форумные тексты делегатам: уходят с parse_mode=HTML, один «<» ронял рассылку всему городу.
    # Разметку и длину подписи к фото проверяет settings_validation.FORUM_HTML_KEYS.
    "checkin_qr_broadcast_text", "checkin_qr_morning_text", "checkin_not_arrived_text",
    "checkin_volunteer_guide_text", "forum_welcome_text", "reserve_invite_text",
    "forum_noshow_poll_question_text",
    "forum_stats_card_caption_text",
}


def base_setting_key(key: str) -> str:
    """Phase 09.2 (C, CITY-05): strips a `{key}__city__{code}` composite key down to the
    base registry key — used for the HTML_SETTINGS membership check, so per-city text saves
    get the same HTML parsing as the global save."""
    return key.split(PER_CITY_SEP)[0]


def is_amb_catalog_key(key: str) -> bool:
    """Ключ группы «amb», включая городской композит. Читать и писать его может moderate_amb."""
    return SETTINGS_SCHEMA.get(base_setting_key(key), {}).get("group") == "amb"


def shown_default(key: str) -> str | None:
    """Значение по умолчанию словами для экрана правки («по умолчанию — 2»), если оно короткое:
    число, вариант выбора; длинные тексты не дублируем."""
    entry = SETTINGS_SCHEMA.get(base_setting_key(key), {})
    dflt = entry.get("default")
    if dflt is None or dflt == "" or entry.get("type") == "list":
        return None
    if entry.get("type") == "enum":
        return str((entry.get("option_labels") or {}).get(dflt, dflt))
    dflt = str(dflt)
    return dflt if entry.get("type") in ("int", "float") or len(dflt) <= 40 else None


# ── Sheets-вкладки: режим записи + confirm-тексты (Quick 260815-3hw) ─────────────────────

# Which Google Sheets tab-name keys the bot actually WRITES to, and HOW. "rewrite" = the sync
# path does ws.clear() + full rewrite (rebuild_main_sheet / sync_named_worksheet); "append" =
# only new rows are ever added (append_to_named_sheet), never a clear. preselect_tab
# (read-only) and the six city_tab_suffix__* keys are deliberately ABSENT — the confirm-gate
# only fires for a key present in this dict.
SHEET_TAB_WRITE_MODE = {
    "main_sheet_tab": "rewrite",
    "incomplete_sheet_tab": "rewrite",
    "game_matrix_tab": "rewrite",
    "game_history_tab": "rewrite",
    "game_coins_log_tab": "rewrite",
    "shop_sheet_tab": "rewrite",
    "enroll_sessions_tab": "rewrite",
    "enroll_people_tab": "rewrite",
    "short_sheet_tab": "append",
    "party_sheet_tab": "append",
}


async def after_tab_setting_saved(key: str) -> None:
    """Called after EVERY save/clear of a SHEET_TAB_WRITE_MODE key — resets the cached MAIN
    worksheet handle (services.sheets.sheets._sheet global) so a renamed main_sheet_tab takes effect
    on the very next write, no bot restart needed. Named-tab caches need no reset: they're
    keyed BY NAME."""
    if key == "main_sheet_tab":
        _reset_sheet_cache()


def tab_confirm_text_html(key: str, value: str, rows: int) -> str:
    """Confirm-screen body (HTML, для бота) for an EXISTING tab name — text differs by write
    mode (CLAUDE.md: a confirmation has to name the actual damage, and for an append-only tab
    nothing is actually lost)."""
    label = SETTINGS_SCHEMA.get(key, {}).get("label", key)
    safe_value = html_module.escape(value)
    mode = SHEET_TAB_WRITE_MODE.get(key)
    if mode == "append":
        body = (
            f"Вкладка «{safe_value}» уже существует, в ней {rows} строк.\n\n"
            "Бот будет дописывать в неё строки заявок, к тому, что там уже есть — ничего не "
            "сотрётся."
        )
    else:
        body = (
            f"Вкладка «{safe_value}» уже существует, в ней {rows} строк.\n\n"
            "Бот будет перезаписывать её целиком при каждой синхронизации — <b>всё, что там "
            "сейчас есть, пропадёт.</b>"
        )
        if key == "main_sheet_tab":
            body += (
                "\n\nРегистрации будут дописываться в неё по одной; кнопка «♻️ Пересобрать "
                "таблицу» очистит её целиком и запишет заново."
            )
    return f"⚠️ <b>{html_module.escape(label)}</b>\n\n{body}"


def tab_check_failed_warning(key: str) -> str:
    """Appended to the post-save confirmation text when tab_row_count() couldn't check the
    spreadsheet at all (Sheets down/unconfigured) — the value is saved regardless, but the
    manager needs to know the existing-tab check didn't run."""
    mode = SHEET_TAB_WRITE_MODE.get(key)
    if mode == "append":
        tail = "если такая вкладка уже есть, бот будет дописывать в неё, ничего не потеряется."
    else:
        tail = "если такая вкладка уже есть, при следующей синхронизации она будет перезаписана."
    return f"\n\n⚠️ Значение сохранено, но проверить вкладку в Google-таблице не удалось — {tail}"


# ── Quick 260919-mlu (Task 2): план переименований вкладок ───────────────────────────────
#
# SHEET_TAB_NAME_KEYS — все 14 ключей-ИМЁН вкладок из реестра. Это НЕ SHEET_TAB_WRITE_MODE
# выше (там 10 ключей и только РЕЖИМ записи rewrite/append — определяет текст гейта задачи
# 260815-3hw). Здесь — полный список ключей, чьё ЗНАЧЕНИЕ является именем реального листа
# Google-таблицы (включая polls_sheet_tab/preselect_tab/history_sheet_tab/questions_sheet_tab,
# которых нет в SHEET_TAB_WRITE_MODE, потому что туда бот либо не пишет вовсе, либо пишет не
# через rebuild/append-путь, который гейт 260815-3hw вообще проверяет).
SHEET_TAB_NAME_KEYS: tuple[str, ...] = (
    "main_sheet_tab", "short_sheet_tab", "party_sheet_tab", "incomplete_sheet_tab",
    "polls_sheet_tab", "game_matrix_tab", "game_history_tab", "game_coins_log_tab",
    "shop_sheet_tab", "preselect_tab",
    "history_sheet_tab", "questions_sheet_tab", "enroll_sessions_tab", "enroll_people_tab",
)

_DELEGATE_PREVIEW_TYPES = frozenset({"text", "textarea"})


def needs_delegate_preview(key: str) -> bool:
    """Текст, который читает делегат: до записи менеджер видит, как он прочитается.

    Вкладка таблицы, приписка листа и служебный префикс — не письмо делегату.
    Тумблер, число, дата, список, фото и файл сюда не входят.
    """
    base = base_setting_key(key)
    if base in SHEET_TAB_NAME_KEYS or base == "sheet_tab_bot_prefix" or base.startswith("city_tab_suffix__"):
        return False
    entry = SETTINGS_SCHEMA.get(base) or {}
    if entry.get("sensitive") or entry.get("pile") == "service":
        return False
    return entry.get("type") in _DELEGATE_PREVIEW_TYPES

# Городские треки (kind), у которых есть отдельный лист = база города + приписка
# (cities.tab_suffix). "main" — не трек, суффикса нет, база города И ЕСТЬ главная вкладка.
_CITY_TRACK_KINDS: tuple[str, ...] = ("short", "party", "incomplete", "game", "game_history", "game_coins_log")

_CITY_KIND_LABELS: dict[str, str] = {
    "main": "основная", "short": "краткая форма", "party": "вечеринка",
    "incomplete": "незавершённые", "game": "гейма", "game_history": "история сдач", "game_coins_log": "журнал баллов",
}

_PINNED_MAIN_TAB_SETTING_KEY = "sheets_main_tab_pinned_title"


def normalize_tab_prefix(raw: str | None) -> str:
    """Зеркало `cities.tab_suffix`'s нормализации, но с пробелом на ХВОСТЕ, не в начале —
    префикс приписывается ПЕРЕД именем («🤖 Незавершённые»), суффикс ПОСЛЕ («СПб Акция»).
    `settings_edit_value` уже делает `.strip()` перед сохранением, поэтому «🤖 », введённое
    менеджером, долетает досюда как «🤖» — здесь оно снова получает ровно один пробел на
    конце. Пустая строка и «-» (универсальный «сбросить» для текстовых настроек,
    см. `handlers/settings/admin_settings.py::settings_edit_value`) означают «без префикса»."""
    value = (raw or "").strip()
    if not value or value == "-":
        return ""
    return f"{value} "


async def bot_tab_prefix() -> str:
    """Текущий префикс ботовых вкладок — настройка или дефолт реестра, нормализованные."""
    raw = await get_setting_typed("sheet_tab_bot_prefix") or SETTINGS_SCHEMA[
        "sheet_tab_bot_prefix"
    ]["default"]
    return normalize_tab_prefix(raw)


@dataclass(frozen=True)
class TabTarget:
    """Одна вкладка Google-таблицы, которую бот считает СВОЕЙ — то, что кнопка «Добавить
    префикс» готова тронуть, и то, из чего строится развилка задачи 3. `origin` различает
    ключ-имя настройки (`"key"`, один из SHEET_TAB_NAME_KEYS минус `preselect_tab` — см.
    `current_tab_titles`) от городской вкладки трека (`"city"`, собранной из
    `cities.city_tab_base` + `cities.tab_suffix`). `label` — человеческая подпись для экрана
    подтверждения (CLAUDE.md: коды ключей менеджеру не показываем)."""
    title: str
    origin: str  # "key" | "city"
    key: str | None
    city_code: str | None
    kind: str | None
    label: str


async def current_tab_titles() -> list[TabTarget]:
    """Что сейчас считает своими вкладками бот — вход для `plan_prefix_renames` и для экрана
    подтверждения массового переименования. `preselect_tab` сюда НАМЕРЕННО не входит: этот
    лист бот только ЧИТАЕТ, заполняет его менеджер руками, а значок «руками не трогать» на
    нём был бы ложью (решение планировщика квика 260919-mlu). Города с пустой базой
    (`tab_base == ""` — например, Москва, чьи строки идут в основную вкладку без города)
    пропускаются целиком, включая все их треки: пустая база + суффикс сама по себе не имя
    вкладки. Дублирующиеся заголовки схлопываются — один и тот же лист не переименовывается
    дважды, даже если на него сослались два разных ключа/города."""
    targets: list[TabTarget] = []
    seen_titles: set[str] = set()

    for key in SHEET_TAB_NAME_KEYS:
        if key == "preselect_tab":
            continue
        entry = SETTINGS_SCHEMA.get(key, {})
        value = await get_setting_typed(key)
        if not value and key == "main_sheet_tab":
            # Резолв основной вкладки повторяет 4-ступенчатую цепочку services.sheets.sheets._get_sheet
            # (bot_settings -> .env -> легаси-пин), но без RuntimeError на 4-й ступени — пустой
            # результат здесь просто означает «эту цель пропускаем», не «бот сломан».
            env_value = (config.GOOGLE_SHEET_TAB or "").strip().strip('"').strip("'").strip()
            value = env_value or await get_setting(_PINNED_MAIN_TAB_SETTING_KEY)
        elif not value:
            value = entry.get("default")
        title = (value or "").strip()
        if not title or title in seen_titles:
            continue
        seen_titles.add(title)
        targets.append(TabTarget(
            title=title, origin="key", key=key, city_code=None, kind=None,
            label=entry.get("label", key),
        ))

    for code in city_codes():
        base = (await city_tab_base(code)).strip()
        if not base:
            continue  # Москва и подобные: строки идут в основную вкладку, своей нет
        city_lbl = await city_label(code)

        if base not in seen_titles:
            seen_titles.add(base)
            targets.append(TabTarget(
                title=base, origin="city", key=None, city_code=code, kind="main",
                label=f"{city_lbl} — {_CITY_KIND_LABELS['main']}",
            ))

        for kind in _CITY_TRACK_KINDS:
            suffix = await tab_suffix(kind)
            title = f"{base}{suffix}".strip()
            if not title or title in seen_titles:
                continue
            seen_titles.add(title)
            targets.append(TabTarget(
                title=title, origin="city", key=None, city_code=code, kind=kind,
                label=f"{city_lbl} — {_CITY_KIND_LABELS[kind]}",
            ))

    return targets


def plan_prefix_renames(
    targets: list[TabTarget], existing_titles: list[str], prefix: str, *, add: bool,
) -> tuple[list[tuple[TabTarget, str, str]], list[tuple[TabTarget, str, str]]]:
    """Чистая синхронная функция (без единого вызова записи) — план массового при-/от-соединения
    префикса. `existing_titles` — то, что реально есть в таблице СЕЙЧАС (`list_worksheet_titles`),
    `targets` — то, что бот считает своими (`current_tab_titles`). Возвращает `(renames, skipped)`:

    - `renames` — список `(target, old_title, new_title)`, готовый к последовательному
      исполнению `rename_worksheet`;
    - `skipped` — список `(target, old_title, причина)` с человеческой причиной-строкой
      (`"нет в таблице"` / `"уже с префиксом"` / `"имя занято"` / `"без префикса"`), чтобы
      экран подтверждения мог честно сказать, почему лист не тронут — без причины «просто
      ничего не произошло» (CLAUDE.md: ошибка объясняет, что сделать).

    `add=True`: `new = prefix + old`. `add=False` (кнопка «Убрать префикс»): `new` — срез
    `old` без префикса, БЕЗ дополнительного `.strip()` — имя, которое менеджер задал сам,
    могло начинаться с пробела намеренно, и обрезать его - не наша забота.

    Идемпотентность в обе стороны: второй прогон с тем же `prefix`/`existing_titles` даёт
    пустой `renames` (всё уже либо с префиксом, либо без него — попадает в `skipped`)."""
    existing = set(existing_titles)
    renames: list[tuple[TabTarget, str, str]] = []
    skipped: list[tuple[TabTarget, str, str]] = []
    seen_old: set[str] = set()

    for target in targets:
        old = target.title
        if old in seen_old:
            continue
        seen_old.add(old)

        if not prefix:
            # Пустой префикс (менеджер сбросил настройку «-») — ни добавлять, ни снимать
            # нечего; без этой общей проверки "убрать" переименовало бы каждый лист сам в
            # себя (old.startswith("") всегда True).
            skipped.append((target, old, "без префикса"))
            continue

        if add:
            if old.startswith(prefix):
                skipped.append((target, old, "уже с префиксом"))
                continue
            if old not in existing:
                skipped.append((target, old, "нет в таблице"))
                continue
            new = f"{prefix}{old}"
            if new in existing:
                skipped.append((target, old, "имя занято"))
                continue
        else:
            if not old.startswith(prefix):
                skipped.append((target, old, "без префикса"))
                continue
            if old not in existing:
                skipped.append((target, old, "нет в таблице"))
                continue
            new = old[len(prefix):]
            if not new:
                skipped.append((target, old, "без префикса"))
                continue
            if new in existing:
                skipped.append((target, old, "имя занято"))
                continue

        renames.append((target, old, new))

    return renames, skipped


# ── plain_text — снятие HTML-разметки для JSON-ответа веб-слоя (D-06) ────────────────────

_TAG_RE = re.compile(r"<[^>]+>")


def plain_text(value: str) -> str:
    """Снимает HTML-теги бота и разэкранирует сущности — тексты ошибок/подтверждений,
    отдаваемые в JSON веб-слоем (D-06: «plain-text, без HTML бота»). Используется планом
    22-04; здесь только объявляется и покрывается снимком поведения."""
    return html_module.unescape(_TAG_RE.sub("", value))


# ── D-01/D-02/D-08/D-13: что веб даёт править, где это лежит, что опасно ────────────────
#
# Четыре карты ниже ВЫВЕДЕНЫ из SETTINGS_SCHEMA/admin_sections.SECTIONS, а не переписаны
# руками вторым списком (та же формула, что у editable_keys() ниже: один источник правды,
# правка реестра не требует править эту карту отдельно).

# Правка ролей (role_caps_*) из веба вынесена за границу фазы 22 (22-CONTEXT.md § Phase
# Boundary) — у неё свой экран и своя модель прав (T-22-07: элевация через веб-редактор ролей).
EXCLUDED_GROUPS = ("roles",)

# Квик 260919-mlu (дыра, найденная исполнителем): ключи-ИМЕНА вкладок Google Sheets правятся
# только из бота, где стоит развилка «переименовать существующую / писать в имеющуюся /
# завести новую пустую» (handlers/sheets/admin_sheet_tabs.py). Через веб-поверхность эта развилка
# не проходит: там ключ просто перезаписывался, бот заводил пустую вкладку, а данные
# оставались в брошенной — ровно так в проде родились три поколения «Незавершённых»
# (956 / 20 / 432 строки) и два поколения «Геймы». Группу `sheets` целиком исключать нельзя:
# в ней же живут безобидные `sheet_logs_autosync` и `sheet_tab_bot_prefix`, которые менять
# из веба безопасно (префикс сам по себе ничего не переименовывает — переименование делает
# отдельная кнопка с подтверждением).
#
# ИЗВЕСТНОЕ ОГРАНИЧЕНИЕ: шесть `city_tab_suffix__*` здесь НЕ перечислены. Они тоже задают имена
# вкладок, но развилки под них нет и в самом боте (гейт смотрит только SHEET_TAB_WRITE_MODE) —
# запирать их в вебе, оставляя открытыми в боте, значило бы прятать проблему, а не чинить.
# Гейт для суффиксов — отдельная задача, до неё суффиксы ведут себя как раньше в обеих
# поверхностях.
# Квик 260927: задания для «упоминаний в соцсетях» рейтинга чата хранятся id заданий игры — это
# коды; в вебе их пришлось бы набирать руками. Правятся только экраном-галочками бота «🏆 Рейтинг
# чата» (handlers/chat/admin_chat_rating.py), где видны названия заданий.
# Делегации вузов: id форм и qkey вопросов — коды. Человеческие ключи модуля (геймификация,
# отсечка, курсы, тексты) тоже не в общем веб-списке.
# Эти ключи правит экран чата «Делегации», веб их не показывает.
_DELEGATION_SERVICE_KEYS = frozenset({
    "delegation_form_id", "delegation_q_fullname", "delegation_q_university",
    "delegation_q_course", "delegation_q_email",
    "delegation_armed_form_id",
    "registration_form_id", "ambassador_form_id",
})
_DELEGATION_HUMAN_KEYS = frozenset({
    "delegation_game_enabled", "delegation_ta_cutoff", "delegation_not_ta_courses",
    "delegation_welcome_text", "delegation_welcome_existing_text", "delegation_game_off_text",
})
# Таблица события (`google_sheet_id`): смена — только суперадмином на экране бота «🔗 Какая
# таблица», где ссылка разбирается и доступ сервисного аккаунта проверяется до сохранения.
EXCLUDED_KEYS: frozenset[str] = (
    frozenset(SHEET_TAB_NAME_KEYS)
    | {"chat_rules_social_tasks", "google_sheet_id", "season_recap_dismissed"}
    | _DELEGATION_SERVICE_KEYS | _DELEGATION_HUMAN_KEYS
)

# Токены групп в ТОМ ЖЕ порядке, что экраны бота (handlers.settings.admin_settings.SETTINGS_GROUPS) —
# литерал, а не импорт: admin_settings.py тянет aiogram, domain/settings/ops.py — нет (D-12), а
# импортировать оттуда сюда список токенов означало бы либо цикл (admin_settings уже
# импортирует settings_ops), либо протаскивание aiogram транзитивно. Список — десять
# литералов, меняющихся вместе с редкой перестановкой экранов бота, не риск дрейфа кода
# ключей (в отличие от подписей/текста, которые полностью читаются из реестра).
_GROUP_SCREEN_ORDER = (
    "event", "reg", "apps", "sheets", "pay", "party", "consent", "game", "amb", "chat", "vk", "system",
)


def _key_editable_in_web(key: str, group: str | None) -> bool:
    """Единственный предикат исключения — и для ключей групп экранов бота, и для хвоста.
    Раньше проверка EXCLUDED_GROUPS стояла ТОЛЬКО во втором цикле: исключить группу из
    _GROUP_SCREEN_ORDER было нельзя, отфильтровалась бы лишь та её часть, что в хвосте.
    Сегодня это никого не задевало ("roles" в порядке экранов нет), но ловушка стояла
    заряженной под следующее исключение — а им как раз и стали вкладки группы `sheets`,
    которая в _GROUP_SCREEN_ORDER есть."""
    return group not in EXCLUDED_GROUPS and key not in EXCLUDED_KEYS


def editable_keys() -> tuple[str, ...]:
    """Все ключи SETTINGS_SCHEMA, кроме групп из EXCLUDED_GROUPS и отдельных ключей из
    EXCLUDED_KEYS (D-01: показываем весь реестр, прячем только явно вынесенное за границу
    фазы). Порядок — сначала ключи групп экранов бота (_GROUP_SCREEN_ORDER, паритет с ботом),
    затем остальные (toggles/reg_questions/menu/dashboard/miniapp/...) в порядке реестра."""
    by_group: dict[str | None, list[str]] = {}
    for key, meta in SETTINGS_SCHEMA.items():
        by_group.setdefault(meta.get("group"), []).append(key)

    ordered: list[str] = []
    seen_groups: set[str | None] = set()
    for group in _GROUP_SCREEN_ORDER:
        ordered.extend(
            key for key in by_group.get(group, []) if _key_editable_in_web(key, group)
        )
        seen_groups.add(group)

    for key, meta in SETTINGS_SCHEMA.items():
        group = meta.get("group")
        if group in seen_groups or not _key_editable_in_web(key, group):
            continue
        ordered.append(key)

    return tuple(ordered)


# Человеческая подпись группы (T-19-45: код ключа/группы человеку не показывается). Для
# групп из SETTINGS_GROUPS бота — те же подписи, что на экранах бота; для групп, которых в
# SETTINGS_GROUPS нет вовсе (reg_questions/menu/dashboard/miniapp — Известное ограничение
# ниже), подписи по формуле экрана-входа, которым они сегодня открываются в боте.
GROUP_LABELS: dict[str, str] = {
    "event": "🎪 Событие/Медиа",
    "reg": "📝 Регистрация",
    "apps": "📋 Заявки",
    "sheets": "📄 Вкладки таблицы",
    "pay": "💳 Оплата",
    "party": "🎉 Вечеринка",
    "consent": "📋 Согласия",
    "game": "🎮 Геймификация",
    "amb": "🤝 Амбассадоры",
    "chat": "💬 Чат делегатов",
    "vk": "💬 ВКонтакте",
    "system": "🔧 Система",
    "reg_questions": "📋 Вопросы регистрации",
    "reg_prompts": "✏️ Тексты вопросов",
    "menu": "🔘 Кнопки меню",
    "menu_labels": "✏️ Подписи кнопок меню",
    "dashboard": "📊 Дашборд",
    "miniapp": "🎨 Приложение",
}

# (section_token, section_label, (group_token, ...)) — в порядке разделов
# handlers.settings.admin_sections.SECTIONS. Раздел «comms» настроек не имеет (пустой раздел не
# рисует заголовка — 22-UI-SPEC.md) и в карте отсутствует.
#
# Известное ограничение (см. SUMMARY): группы menu/dashboard/reg_questions/miniapp не
# объявлены строками ("group", …) в admin_sections.SECTIONS и привязаны к разделам здесь
# ВРУЧНУЮ (menu→event, dashboard→data, reg_questions→form, miniapp→manage) — сторож ниже
# сверяет подписи и порядок разделов, но не принадлежность именно этих четырёх групп
# конкретному разделу; дрейф в боте (если менеджер физически перенесёт кнопку экрана в
# другой раздел) этим тестом не ловится.
SECTION_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("event", "🎪 Событие", ("event", "menu", "menu_labels")),
    ("form", "📝 Анкета", ("reg_questions", "reg_prompts", "reg", "party", "consent")),
    ("apps", "📋 Заявки", ("apps",)),
    ("pay", "💳 Оплата", ("pay",)),
    ("game", "🎮 Геймификация", ("game",)),
    ("amb", "🤝 Амбассадоры", ("amb",)),
    ("data", "📊 Данные", ("sheets", "dashboard")),
    ("manage", "🔧 Управление", ("miniapp", "chat", "vk", "system")),
)

# Phase 22 Plan 07 (D-16, владелец 03.09): какие разделы стартового экрана настроек попадают
# в первый ряд плиток «Нужно менеджеру» — константа, а не хардкод в JS (веб-слой читает
# `sections[].tier`, ничего не решает сам). Раздел, не попавший сюда, едет во второй ряд
# «Реже» (сегодня — только "manage"; список подрастёт сам, если структура SECTION_GROUPS
# изменится, а этот список забудут поправить — тест ниже сверяет, что каждый код здесь
# реально существует в SECTION_GROUPS).
SETTINGS_MAIN_SECTIONS: frozenset[str] = frozenset({"event", "form", "apps", "pay", "game", "amb", "data"})

# Ключ группы "toggles" -> раздел, куда его кладёт соответствующая строка ("toggle", …) в
# handlers.settings.admin_sections.SECTIONS (тридцать два ключа группы "toggles" в SETTINGS_SCHEMA,
# распределены ровно по одному разу — сторож tests/test_settings_ops.py).
TOGGLE_SECTION: dict[str, str] = {
    "reg_bonus_enabled": "event",
    "registration_mode": "form",
    "reg_university_mode": "form",
    "edu_conditional": "form",
    "reg_show_progress": "form",
    "party_enabled": "form",
    "party_fork_question": "form",
    "consent_enabled": "form",
    "consent_recollect_enabled": "form",
    "full_approval": "apps",
    "short_approval": "apps",
    "party_approval": "apps",
    "pending_notify_mode": "apps",
    "preselect_enabled": "apps",
    "pending_reminder_enabled": "apps",
    "nudge_enabled": "apps",
    "payment_enabled": "pay",
    "payment_reminders_enabled": "pay",
    "event_city_enabled": "manage",
    "quiet_hours_enabled": "apps",
    "reg_resume_mode": "form",
    # Phase 27 (LANG-01): тумблеры английского языка анкеты — строки ("toggle", …) раздела
    # «📝 Анкета» в admin_sections.SECTIONS.
    "delegate_lang_enabled": "form",
    "delegate_lang_ask_on_start": "form",
    # Phase 28 (28-06, SU-05/SU-06/SU-07): реф-механика СкиллАпа — строки ("toggle", …)
    # раздела «📝 Анкета» в admin_sections.SECTIONS.
    "reg_skip_source_for_referred": "form",
    "reg_referrer_must_be_ambassador": "form",
    "reg_offer_ref_link": "form",
    # Phase 28 (28-09, SU-10): имя файла резюме в облаке — строка ("toggle", …) раздела
    # «📝 Анкета» в admin_sections.SECTIONS, рядом с реф-механикой СкиллАпа выше.
    "resume_filename_short_mode": "form",
    # Phase 28 (28-08, SU-08): сортировка очереди заявок — строка ("toggle", …) раздела
    # «📋 Заявки» в admin_sections.SECTIONS.
    "apps_queue_sort_by_score": "apps",
    # Квик 260911-w2m: «можно ли делегату сейчас править анкету» — строка ("toggle", …)
    # раздела «📋 Заявки» в admin_sections.SECTIONS, сразу перед toggle_reg_edit_remoderation
    # (тот вне этого словаря — его SETTINGS_SCHEMA group="reg", не "toggles").
    "reg_edit_policy": "apps",
    # Квик 260922-wrg: «можно ли отклонённому подать анкету заново в этом сезоне» — строка
    # ("toggle", …) раздела «📋 Заявки» в admin_sections.SECTIONS, сразу после
    # toggle_reg_edit_policy (та же пара «можно ли», что и reg_edit_policy выше).
    "reg_resubmit_after_reject": "apps",
    # Phase 30 (30-01, A2-08): девять тумблеров «Анкета 2.0» — строки ("toggle", …) раздела
    # «📝 Анкета» в admin_sections.SECTIONS, сразу после toggle_resume_filename_short_mode
    # (артборд 13, порядок: мастер → чипы → поиск → образование → повторяемые → счётчик →
    # статус → шапка → вибрация).
    "reg_form_v2_enabled": "form",
    "reg_form_chips": "form",
    "reg_form_lookup_search": "form",
    "reg_form_edu_card": "form",
    "reg_form_repeatable": "form",
    "reg_form_limit_counter": "form",
    "reg_form_status_screen": "form",
    "reg_form_header_settings": "form",
    "reg_form_haptics": "form",
    # Phase 30 (30-07, задача 4, A2-03): три атрибута списка-справочника (чипы/поиск/свой
    # вариант) на каждый из двух lookup-списков (university_options/city_options) — правятся
    # кнопками на экране правки СПИСКА (handlers/settings/admin_settings_lists.py), не отдельной
    # строкой раздела в admin_sections.SECTIONS (в отличие от девяти тумблеров выше) —
    # достаточно попасть в раздел «form» здесь, второй ("toggle", …) строки не заводится.
    "university_options_chips_enabled": "form",
    "university_options_search_enabled": "form",
    "university_options_other_allowed": "form",
    "city_options_chips_enabled": "form",
    "city_options_search_enabled": "form",
    "city_options_other_allowed": "form",
    # Квик 260916: «📊 Итоги дня» — строка ("toggle", …) раздела «🔧 Управление» в
    # `admin_sections.SECTIONS`, рядом с учётом чата: тот же веб-раздел, где лежит и её
    # собственное время (daily_digest_time, group="system").
    "daily_digest_enabled": "manage",
    # Правка 15.09 (владелец, «привязка через личку админа»): главный тумблер учёта чата
    # делегатов — строка ("toggle", …) раздела бота «manage» («🔧 Управление») в
    # `admin_sections.SECTIONS` (экран «💬 Чат» снесён целиком). "manage" — тот же веб-раздел,
    # где уже живут остальные ключи семьи чата (chat_refresh_minutes/delegate_chat_id/
    # delegate_chat_title, group="system") — тумблер остаётся рядом со своими соседями и в
    # боте, и в Mini App.
    "chat_tracking_enabled": "manage",
    # Квик 260923 (форум-чекин, D-01..D-04): master-тумблер выпуска QR — строка ("toggle", …)
    # раздела «📋 Заявки» в `admin_sections.SECTIONS`, сразу после toggle_apps_queue_sort_by_score.
    "checkin_qr_enabled": "apps",
    "checkin_qr_broadcast_enabled": "apps",  # рассылка QR перед форумом
    # D-33 (решение владельца 24.09): шпаргалка волонтёра накануне форума — тот же раздел
    # «📋 Заявки», что сосед checkin_qr_broadcast_enabled выше (обе — рассылки-напоминания
    # накануне форума).
    "checkin_volunteer_guide_broadcast_enabled": "apps",
    # Идея №1 бэклога чек-ина: режим «день форума» главного меню делегата (services/
    # forum_day_menu.py) — тот же раздел «📋 Заявки», что соседи выше (обе про форумный день),
    # свой экран у бота — handlers/forum/admin_forum_functions.py (forumdaymenu_cfg:*), не строка
    # раздела admin_sections.SECTIONS (тот же приём, что у checkin_qr_broadcast_enabled).
    "forum_day_menu_enabled": "apps",
    # Идея №3 бэклога чек-ина: приветствие после первой отметки входа делегата (services/
    # forum_welcome.py) — тот же раздел «📋 Заявки», свой экран у бота —
    # handlers/forum/admin_forum_functions.py (forumwelcome_cfg:*), тот же приём, что у
    # forum_day_menu_enabled выше.
    "forum_welcome_enabled": "apps",
    # Идея №16 бэклога чек-ина: отчёт дня форума вечером (services/forum_day_report.py) — тот
    # же раздел «📋 Заявки», свой экран у бота — handlers/forum/admin_forum_functions.py
    # (forumdayreport_cfg:*), тот же приём, что у forum_day_menu_enabled/forum_welcome_enabled
    # выше.
    "forum_day_report_enabled": "apps",
    # Идея №23 бэклога чек-ина: опрос неявившихся «почему не пришёл» (services/
    # forum_noshow_poll.py) — тот же раздел «📋 Заявки», свой экран у бота —
    # handlers/forum/admin_forum_functions.py (forumnoshowpoll_cfg:*), тот же приём, что у соседей
    # выше.
    "forum_noshow_poll_enabled": "apps",
    # Идея №5 бэклога чек-ина: приглашение волонтёров ссылкой — тот же раздел «📋 Заявки», свой
    # экран у бота — handlers/forum/admin_volunteer_invite.py (volinvite_cfg:*), тот же приём, что у
    # соседей выше (forum_day_menu_enabled и т.д.).
    "volunteer_invite_enabled": "apps",
    # D-41: регистрация на месте — тот же раздел «📋 Заявки», свой экран у бота (хаб
    # «🎪 Форум: функции»), тот же приём, что у соседей выше.
    "onsite_reg_enabled": "apps",
    # Идея №20 бэклога чек-ина: бюро находок — тот же раздел «📋 Заявки», свой экран у бота —
    # handlers/forum/admin_lost_found.py (lostfound_cfg:*), тот же приём, что у соседей выше.
    "lost_found_enabled": "apps",
    # Трек «региональные форумы → Москва»: перенос неявившихся — тот же раздел «📋 Заявки»,
    # свой экран у бота — handlers/forum/admin_forum_functions.py (rgnm_cfg:*), тот же приём, что у
    # соседей выше (forum_noshow_poll_enabled и т.д.).
    "regional_noshow_offer_enabled": "apps",
    # Идея №29 бэклога чек-ина («Твой Юлид в цифрах»): картинка-итог после форума — тот же
    # раздел «📋 Заявки», свой экран у бота — handlers/forum/admin_forum_stats_card.py
    # (forumstats_cfg:*), тот же приём, что у соседей выше.
    "forum_stats_card_enabled": "apps",
}

# Единственный источник «что подтверждаем» для ОБЕИХ поверхностей (UI-SPEC A6): вкладки
# Sheets (пересчёт строк), event_type (пресет модулей), режимы регистрации/модерации, пара
# сегодняшнего DANGER_CONFIRM миниаппа (miniapp/routers/settings.py).
DANGEROUS_KEYS: frozenset[str] = frozenset(SHEET_TAB_WRITE_MODE) | {
    "event_type",
    "registration_mode",
    "full_approval",
    "short_approval",
    "party_approval",
    "miniapp_enabled",
    "miniapp_staff_only",
}

# Phase 22 Plan 07 (D-17 Task 3): трек-переопределения вопросов регистрации (`reg_q_X__party`/
# `reg_q_X__short`) — та же ось, что per-city composite (`cities.per_city_key`), только вместо
# города различает трек анкеты. Ни один из этих составных ключей НЕ объявлен в
# SETTINGS_SCHEMA (как и per-city composite) — `validate_batch_item`/`commit_batch_item` уже
# читают/пишут их как обычную строку (ветка `entry is None` в `validate_setting_value`), здесь
# только распознавание «можно ли вообще их править» (миниапп/routers/settings.py::
# `_editable_target`) и то же множество допустимых базовых ключей, что
# `handlers.regform.admin_reg_config` сверяет по `REG_FLOW` перед записью (T-05-03-02/T-07-09) —
# крафченный `reg_q_noop__party` не долетает до `bot_settings`.
REG_QUESTION_TRACK_SUFFIXES = ("__party", "__short")


def reg_question_track_base(key: str) -> str | None:
    """Базовый ключ `reg_q_*`, если `key` — валидный трек-композит над вопросом анкеты
    (группа `reg_questions`, `type == "toggle"`); иначе `None` (в том числе для суффикса над
    любым другим ключом реестра — тот же гейт, что у бота)."""
    for suffix in REG_QUESTION_TRACK_SUFFIXES:
        if key.endswith(suffix):
            base = key[: -len(suffix)]
            meta = SETTINGS_SCHEMA.get(base)
            if meta and meta.get("type") == "toggle" and meta.get("group") == "reg_questions":
                return base
            return None
    return None


# Phase 25 (CITYQ-01): композит трек×город над ключом реестра — `{base}{TRACK}__city__{CODE}`
# (трек-суффикс ДО `__city__`, 25-RESEARCH Pattern A/Pitfall 2: обратный порядок ломает
# `split_per_city_key`'s проверку кода города и потому недостижим намеренно). Функция чистая
# (без I/O) — используется `miniapp/routers/settings.py::_editable_target`, чтобы такой
# составной ключ не отдавал 403 «not_editable» веб-клиенту Mini App.
#
# ВАЖНО (fix после 65255e9): эта функция распознаёт ТОЛЬКО композит трек×город — то есть
# требует трекового суффикса ПОД городским. Обычный per-city композит без трека
# (`{base}__city__{code}` над ключом реестра с `per_city: True`, например `start_text__city__
# msk` или `reg_q_1__city__msk`) сюда НЕ входит и обязан возвращать `None`: такой ключ уже
# правильно резолвится через `base_setting_key` + `editable_keys()`/`per_city` fallthrough в
# `_editable_target`, а если бы эта функция перехватывала и его тоже, `_editable_target` вернул
# бы композит целиком вместо базы — и `_item_for(base, ctx)` ниже по стеку падал бы с
# `KeyError` на `SETTINGS_SCHEMA[композит]` (миниапп/routers/settings.py::_item_for).

def reg_setting_city_track_base(key: str) -> str | None:
    """Базовый ключ `reg_q_*`, если `key` — валидный композит трек×город (трек-композит
    вопроса анкеты, `reg_question_track_base`, с городским суффиксом поверх). `None` для
    любого другого случая, в том числе для обычного per-city композита без трека (тот не
    наш случай — см. предупреждение выше) и при невалидном коде города после `__city__`
    (`split_per_city_key` уже это проверяет)."""
    if PER_CITY_SEP not in key:
        return None
    parsed = split_per_city_key(key)
    if parsed is None:
        return None
    base, _code = parsed
    return reg_question_track_base(base)


# Модерация заявок. Опасное направление — в «авто»: новые заявки одобряются сами.
APPROVAL_MODE_KEYS = frozenset({"full_approval", "short_approval", "party_approval"})


def approval_keys_turned_auto(
    changes: list[tuple[str, str | None]],
    current: dict[str, str | None],
) -> list[str]:
    """Ключи пакета, где модерацию заявок включают в «авто».

    База — один из `APPROVAL_MODE_KEYS`, в том числе городской `{base}__city__{code}`
    (`base_setting_key`). Новое значение ровно `auto`, текущее сырое — не `auto`: повтор
    уже стоящего авто и переход в ручную не попадают. Чужой ключ молчит. Ничего не пишет."""
    found: list[str] = []
    for key, value in changes:
        if base_setting_key(key) not in APPROVAL_MODE_KEYS:
            continue
        if value != "auto":
            continue
        if current.get(key) == "auto":
            continue
        found.append(key)
    return found


def dangerous_confirm_key(key: str, next_value: str) -> str | None:
    """Ключ реестра с текстом последствий для опасного направления `key -> next_value`, или
    `None`, если текст считается по месту (ключи Sheets-вкладок — `tab_confirm_text_html` +
    `plain_text`) либо направление безопасно (обратное — без подтверждения)."""
    if key in SHEET_TAB_WRITE_MODE:
        return None
    if key == "miniapp_enabled" and next_value == "off":
        return "miniapp_confirm_disable_text"
    if key == "miniapp_staff_only" and next_value == "on":
        return "miniapp_confirm_staff_only_text"
    if key == "registration_mode":
        return "miniapp_settings_confirm_reg_mode_text"
    if key in APPROVAL_MODE_KEYS:
        return "miniapp_settings_confirm_approval_mode_text"
    if key == "event_type" and next_value == "skillup":
        # Phase 28 (28-10, SU-11, 28-UI-SPEC.md §8/A7): пресет «СкиллАп» переписывает
        # десятки настроек разом, не только оплату/согласия — своё подтверждение вместо
        # общей фразы про два модуля ниже.
        return "skillup_preset_confirm_text"
    if key == "event_type":
        return "miniapp_settings_confirm_event_type_text"
    return None


def next_value_from(key: str, current) -> str:
    """Значение, В КОТОРОЕ уйдёт ключ при смене «из текущего»: для on/off-тумблера —
    противоположное (направление важно: miniapp_enabled -> off опасно, -> on нет), для
    остальных ключей направление не различается — пустая строка."""
    base = base_setting_key(key)
    if SETTINGS_SCHEMA.get(base, {}).get("options") == ["on", "off"]:
        return "off" if current == "on" else "on"
    return ""


async def _delegation_close_date_error(key: str, value: str) -> str | None:
    """День делегаций строго раньше личного приёма того же города. Формат уже проверил
    валидатор; здесь только сравнение с `city_reg_close_date`."""
    from datetime import datetime
    try:
        proposed = datetime.strptime(value.strip(), "%d.%m.%Y")
    except ValueError:
        return None
    split = split_per_city_key(key)
    if split:
        personal = await city_reg_close_date(split[1])
    else:
        raw = await get_setting_typed("city_reg_close_date")
        personal = raw if isinstance(raw, datetime) else None
    return delegation_close_rejects(proposed, personal)


async def cross_setting_error(key: str, value: str | None) -> str | None:
    """Проверки, которым нужны ДРУГИЕ настройки (валидатор значения их не видит): пороги
    ступеней амбассадоров обязаны расти 1 < 2 < … (для включённых ступеней). Сверка — с сохранёнными значениями двух
    других порогов. `None` — всё в порядке, иначе готовый текст ошибки для менеджера."""
    if value is None or value == "-":
        return None
    if key == "bot_name":
        # Имя бота: длина, а в процессе бота — сразу setMyName (отказ Telegram — эта же ошибка,
        # запись не состоится). Ленивый импорт: корневой модуль не тянет services/* на верх.
        from services.bot.bot_profile import precheck_bot_name
        return await precheck_bot_name(value)
    from services.bot.menu_labels import base_label_key, label_conflict_text  # ленивый: без aiogram
    if base_label_key(key):  # подпись кнопки меню, занятая другой кнопкой (любой город)
        return await label_conflict_text(key, value)
    if base_setting_key(key) == "delegation_close_date":
        return await _delegation_close_date_error(key, value)
    if key not in AMB_THRESHOLD_KEYS:
        return None
    current = {k: int(await get_setting_typed(k)) for k in AMB_THRESHOLD_KEYS}
    count = int(await get_setting_typed("amb_tiers_count"))
    return amb_threshold_order_error(key, value, current, count)


async def dangerous_confirm_text(key: str, next_value: str) -> str | None:
    """Plain-текст подтверждения (D-06) для направления `key -> next_value` из реестра, либо
    `None`: направление безопасно или текст считается по месту (вкладки Sheets)."""
    confirm_key = dangerous_confirm_key(base_setting_key(key), next_value)
    if not confirm_key:
        return None
    text = await get_setting_typed(confirm_key)
    return plain_text(str(text)) if text else None


# Длинный текст в реестре — тоже `text` (textarea на клиенте решает form.js по html/max_len).
_PLACEHOLDER_TEXT_TYPES = frozenset({"text", "textarea"})


def _text_placeholder_chips(key: str, entry_type: str | None) -> list[dict[str, str]]:
    """Чипы вставки для текстового поля. Пустой список — чипов нет (тумблер, enum, фото, файл).
    Подпись — из expected_placeholders; пустую не отдаём, сырой token подписью не подставляем."""
    if entry_type not in _PLACEHOLDER_TEXT_TYPES:
        return []
    return [
        {"token": token, "label": label}
        for token, label in settings_placeholders.expected_placeholders(key).items()
        if label and token != "city"
    ]


def item_spec(key: str, *, raw: str | None, value, is_default: bool) -> dict:
    """Чистый конструктор словаря одного поля для ответа веб-API — ни одной подписи функция
    не сочиняет, всё из реестра. `search_terms` и per-city счётчики подмешивает роутер
    (планы 22-02/22-04)."""
    base = base_setting_key(key)
    entry = SETTINGS_SCHEMA.get(base, {})
    options = entry.get("options")
    default = entry.get("default")
    if entry.get("type") == "multi":
        # Quick 260906-6xe: закрытый набор `multi` уезжает в JSON ПОДПИСЯМИ — коды
        # (`options`/`default` в реестре — коды) не должны попасть в ответ API нигде
        # (CLAUDE.md). `value` уже пришёл подписями от вызывающего (роутер, Task 2) —
        # здесь конвертируются только options/default, `item_spec` остаётся чистым
        # конструктором из реестра.
        options = [label for _code, label in multi_options(base)]
        default = multi_labels(base, default or [])
    spec = {
        "key": key,
        "base_key": base,
        "label": entry.get("label", key),
        "type": entry.get("type"),
        "options": options,
        "help": ((entry.get("prompt") or "") + ("\n\n" + h if (h := settings_placeholders.hint(key, entry.get("prompt"))) else "")) or None,
        "default": default,
        "value": value,
        "raw": raw,
        "is_default": is_default,
        "per_city": bool(entry.get("per_city")),
        "html": base in HTML_SETTINGS,
        "dangerous": key in DANGEROUS_KEYS or base in DANGEROUS_KEYS,
        # Phase 28 (28-08, SU-08, A5): атрибут ключа реестра, не значение для показа —
        # пробрасывается КАК ЕСТЬ (или None), сам конструктор остаётся чистым (без реестра
        # вариантов вопроса). Резолвит реальные `options`/`stale_options` роутер
        # (`miniapp/routers/settings.py::_item_for`) — тому есть доступ к reg_engine.
        "options_from_step": entry.get("options_from_step"),
        # UAT 07.09 (T-d6t-05): человеческая подпись для enum-варианта, код (`options`)
        # остаётся значением, которое уезжает в batch. Ключи on/off (нет `option_labels`
        # в реестре) получают None — фронт работает как раньше.
        "option_labels": entry.get("option_labels"),
        "placeholders": _text_placeholder_chips(key, entry.get("type")),
        # Письмо делегату: диалог «Было / Станет» показывает preview_text, не сырые скобки.
        "delegate_preview": needs_delegate_preview(key),
    }
    max_len = entry.get("max_len")
    if max_len is not None:
        spec["max_len"] = max_len
    return spec


# ══ Phase 22 (22-04, D-06/D-08/D-10/D-11): ядро пакетной правки — без FastAPI, без aiogram ═
#
# `validate_batch_item` повторяет порядок девяти проверок `handlers.settings.admin_settings.
# settings_edit_value` (пустое -> команда -> per-city TOCTOU -> validate_setting_value ->
# гейт вкладки / опасный ключ), но без message/state и с plain-текстами (D-06); запись —
# `commit_batch_item` (сброс -> delete_setting, иначе set_setting; event_type -> пресет;
# *_options -> предупреждение о служебных словах; ключ вкладки -> сброс кэша листа).
# Веб-роутер зовёт их по списку ключей в две фазы: сначала ВСЕ проверки, потом ВСЕ записи —
# либо пакет целиком, либо ничего (T-22-02). Второго валидатора нет: `is_command_like` /
# `validate_setting_value` — те же функции, что у бота (T-22-03).

EMPTY_VALUE_TEXT = (
    "Не понял значение — введите его текстом (например: Реги бот). Чтобы очистить настройку, "
    "сбросьте её к значению по умолчанию."
)
CITIES_OFF_TEXT = "Города выключены — правка отменена."
COMMON_DENIED_TEXT = (
    "Это общая настройка — одна на все города. Менять её может суперадмин или менеджер без "
    "привязки к городу: напишите им, что поменять."
)
FOREIGN_CITY_TEXT = "Этот город правит суперадмин — правка отменена."
CITY_HEADER_MOVED_TEXT = "Город админки изменился — начните правку заново."

# WR-02: служебные слова потока регистрации — вариант списка, равный одному из них,
# недостижим для выбора (срабатывает отмена / «свой вариант»). Тот же набор, что в боте.
RESERVED_OPTION_WORDS = frozenset({"отмена", "другое", "пропустить"})


def command_like_text(value: str) -> str:
    return (
        f"«{value}» — это команда, а не значение настройки, сохранять её не стал. "
        "Введите значение текстом."
    )


def reserved_option_clashes(value: str) -> list[str]:
    """Строки списка, совпадающие со служебными словами (без учёта регистра); принимает и
    перенос строки, и «;» — оба разделителя читает `settings_schema._parse_setting`."""
    return sorted({
        seg.strip()
        for line in value.splitlines()
        for seg in line.split(";")
        if seg.strip().lower() in RESERVED_OPTION_WORDS
    })


def reserved_words_warning(clashes: list[str]) -> str:
    return (
        "Варианты " + ", ".join(f"«{c}»" for c in clashes)
        + " совпадают со служебными словами бота и будут недоступны для выбора. Переименуйте их."
    )


@dataclass(frozen=True)
class BatchCheck:
    """Итог проверки одного ключа: `value` — нормализованное значение (`None` = сброс);
    ровно одно из `error`/`needs_confirm` может быть непустым; `warning` — не блокирует."""
    value: str | None
    error: str | None = None
    needs_confirm: str | None = None
    warning: str | None = None


def _next_value_for_confirm(key: str, value: str | None) -> str:
    """Направление для `dangerous_confirm_key`: значение, которое ляжет в ключ; при сбросе —
    дефолт реестра (сброс miniapp_enabled -> «off» так же опасен, как явный off)."""
    if value is not None:
        return value
    default = SETTINGS_SCHEMA.get(base_setting_key(key), {}).get("default")
    return "" if default is None else str(default)


async def validate_batch_item(
    key: str,
    value: str | None,
    *,
    visible_codes: list[str],
    selected_city: str | None,
    cities_on: bool,
    tab_probe: tuple[bool, int] | None = None,
    confirmed: bool = False,
) -> BatchCheck:
    """Проверки бота для одного ключа пакета, ни одной записи. `tab_probe` — результат
    `services.sheets.sheets.tab_row_count` (роутер зовёт его сам, ядро остаётся синхронным по I/O
    Sheets); `confirmed` — ключ прислан в `confirm`: гейты подтверждения пропускаются."""
    if value is not None:
        value = value.strip()
        if not value:
            # Quick 260906-6xe: снятие ВСЕХ галочек `multi` — законный ввод («ни одного
            # варианта»), не «менеджер стёр текст» — пропускаем дальше, до
            # `validate_setting_value`, который превращает пустой набор в сентинел реестра.
            # Phase 28 (28-08, SU-08, A5): то же самое верно для `list` с `options_from_step`
            # (чекбокс-пикеры скоринга, form.js рисует их тем же `multiControl`) — без этого
            # снятие ВСЕХ галочек в веб-настройках падало бы с «не понял значение», хотя
            # пустой набор здесь — обычное, ожидаемое правило («ни один вариант не даёт балл»,
            # см. domain/settings/schema.py).
            base_meta = SETTINGS_SCHEMA.get(base_setting_key(key), {})
            is_checkbox_set = base_meta.get("type") == "multi" or bool(base_meta.get("options_from_step"))
            if not is_checkbox_set:
                return BatchCheck(None, error=EMPTY_VALUE_TEXT)
        elif is_command_like(value):
            return BatchCheck(None, error=command_like_text(value))

    if cities_on and writes_common_value(key) and not sees_all_cities(visible_codes):
        return BatchCheck(None, error=COMMON_DENIED_TEXT)  # привязанный к городу — общее не пишет
    if PER_CITY_SEP in key:
        parsed = split_per_city_key(key)
        if parsed is None or not cities_on:
            return BatchCheck(None, error=CITIES_OFF_TEXT)
        _base, code = parsed
        if code not in visible_codes:
            return BatchCheck(None, error=FOREIGN_CITY_TEXT)
        if code != selected_city:
            return BatchCheck(None, error=CITY_HEADER_MOVED_TEXT)

    if value is not None:
        value, error = validate_setting_value(key, value)
        error = error or await cross_setting_error(key, value)
        if error:
            return BatchCheck(None, error=plain_text(error))
        if base_setting_key(key) == "vk_community_token" and value:
            # Нет права на сообщения — сохранённый ключ стирается здесь, до записи пакета.
            from services.vk.vk_api_client import (
                forget_community_token_without_messages_right,
                validate_vk_token,
            )
            valid, error_msg = await validate_vk_token(value)
            if not valid:
                await forget_community_token_without_messages_right(error_msg, None)
                return BatchCheck(None, error=plain_text(error_msg or "Ключ не подошёл. Пришлите новый."))

    if confirmed:
        return BatchCheck(value)

    if value is not None:  # пропавшая/опечатанная {подстановка} — то же подтверждение, что в боте
        previous = await get_setting(key) or await get_setting(base_setting_key(key))
        if previous is None:
            default = SETTINGS_SCHEMA.get(base_setting_key(key), {}).get("default")
            previous = default if isinstance(default, str) else None
        found = settings_placeholders.check(key, value, previous)
        if not found.ok:
            return BatchCheck(value, needs_confirm=settings_placeholders.problem_text(key, found) + " Сохранить всё равно?")

    if key in SHEET_TAB_WRITE_MODE:
        if value is None:
            return BatchCheck(None)  # снятие значения — нечего защищать
        if tab_probe is None:
            return BatchCheck(value, warning=plain_text(tab_check_failed_warning(key)).strip())
        if tab_probe[0]:
            return BatchCheck(value, needs_confirm=plain_text(tab_confirm_text_html(key, value, tab_probe[1])))
        return BatchCheck(value)

    text = await dangerous_confirm_text(key, _next_value_for_confirm(key, value))
    if text:
        return BatchCheck(value, needs_confirm=text)
    return BatchCheck(value)


# Фото приветствия: в API и в реестре ключ `start`, в bot_settings бот пишет и читает
# `start_photo_file_id`. Старые сохранения приложения лежат в самом ключе `start`.
WELCOME_PHOTO_KEY = "start"
WELCOME_PHOTO_FILE_KEY = "start_photo_file_id"


def is_welcome_photo(key: str) -> bool:
    return key == WELCOME_PHOTO_KEY


async def welcome_photo_file_id() -> str | None:
    """file_id приветствия: физический ключ, а если его нет — старый ключ `start`."""
    stored = await get_setting(WELCOME_PHOTO_FILE_KEY)
    if stored:
        return stored
    return (await get_setting(WELCOME_PHOTO_KEY)) or None


async def commit_batch_item(
    key: str, value: str | None, admin_id: int | None = None, written: list[str] | None = None,
) -> str | None:
    """Шаги записи одного ключа (после того как ВЕСЬ пакет прошёл проверки). Возвращает
    предупреждение (не блокирующее) либо `None`. `admin_id` — автор правки для лога настроек;
    `written` — список, в который дописываются ключи, записанные пресетом типа события (для
    очереди `settings_changed` приложения)."""
    from services.settings.audit import write_setting_logged

    warning = None
    if is_welcome_photo(key):
        # Одна запись — в ключ, который читает бот. Сброс снимает и старый ключ `start`,
        # иначе пустой физический ключ снова покажет прежнее фото.
        await write_setting_logged(admin_id, WELCOME_PHOTO_FILE_KEY, value)
        if value is None:
            await write_setting_logged(admin_id, WELCOME_PHOTO_KEY, None)
    else:
        await write_setting_logged(admin_id, key, value)
    if value is not None:
        if key == "event_type":
            preset_keys = await apply_event_type_preset(value.strip().lower(), admin_id)
            if written is not None:
                written.extend(preset_keys)
        if key.endswith("_options"):
            clashes = reserved_option_clashes(value)
            if clashes:
                warning = reserved_words_warning(clashes)
    if key in SHEET_TAB_WRITE_MODE:
        await after_tab_setting_saved(key)
    return warning


# ══ Phase 22 (22-04, D-07): превью текста глазами делегата ════════════════════════════════
#
# Консьюмеры подставляют плейсхолдеры цепочками `.replace` (НЕ `.format`: текст менеджера
# может содержать посторонние `{}`) — grep по handlers/services/miniapp: {deadline} {season}
# {requisites} {reason} {penalties} {option} {label} {display} {delta} {count} {balance}
# {amount} {total} {step} {date}. Превью делает то же самое с образцами: реальные значения
# берутся из реестра/БД (`preview_samples`), недоступные — человеческие заглушки.

# Плейсхолдеры, которые подставляет АДРЕСАТ текста — экран настроек Mini App (счётчики
# поиска, diff, шапка города), а не бот делегату. Превью их не трогает; сторож в
# tests/test_miniapp_settings_batch.py требует, чтобы каждый плейсхолдер реестра был либо
# здесь, либо в PREVIEW_SAMPLES.
PREVIEW_ADDRESSEE_PLACEHOLDERS: frozenset[str] = frozenset({
    "shown", "suggestions", "cities", "default", "value", "tab", "rows", "consequence",
})

PREVIEW_SAMPLES: dict[str, str] = {
    "name": "Иван",
    # Делегации вузов: приветствие делегата подставляет вуз из формы.
    "university": "МГУ",
    # Квик 260927: пост рейтинга в чат — даты недели и название баллов города.
    "week": "21.09–27.09",
    "currency": "коины",
    # F19 (25.09): лесенка напоминаний взявшему SOS — номер заявки, минуты в работе, кто взял.
    "id": "12",
    "minutes": "80",
    "who": "Анна",
    # «✅ Отмечен на входе в {time} · сессий: {sessions}» и пост бюро находок.
    "sessions": "2",
    "where": "Нашли у зала А, забрать на стойке 1",
    # Приёмка 17.09: минимум вариантов мультивыбора и подпись раздела реф-ссылки в приложении.
    "min": "1",
    # Лимит попыток сдачи и максимум частей в одной сдаче задания.
    "limit": "3",
    "max_parts": "10",
    "section": "🔗 Моя реферальная ссылка",
    "season": "Форум'26",
    "deadline": "15.10.2026",
    "requisites": "Сбербанк, 2202 2000 0000 0000, Иван И.",
    "amount": "3500",
    "option": "Полная форма",
    # Отказ резюме не того формата: список принимаемых форматов (reg_engine.resume_formats_label).
    "formats": "PDF, DOCX",
    "penalties": "⚠️ Штрафы за отмену:\n• до 10.10.2026 — остаток 1000 ₽\n\n",
    "label": "Университет",
    "display": "МГУ",
    "delta": "+10",
    "reason": "за активность на форуме",
    "balance": "120",
    "count": "3",
    "total": "12",
    # Запись на сессии и тест: день форума, прежняя/новая сессия, компетенция и уровень.
    "day": "30.10",
    "old": "Карьера в консалтинге",
    "new": "Как запустить стартап",
    "competency": "Лидерство",
    "level": "Продвинутый",
    "percent": "75",
    "speaker": "Анна Майорова",
    "track": "Карьера",
    "competencies": "Адаптивность, Командная работа",
    # Напоминание о сессии (services/forum/session_remind.py): время начала и зал.
    "start": "10:30",
    "hall": "Главный зал",
    "step": "4",
    "date": "02.09.2026 14:30",
    "rank": "5",
    "link": "https://t.me/forum_bot?start=amb_123",
    "breakdown": "📷 1 фото, ✍️ 1 текст",
    "page": "1",
    "status": "на проверке",
    "days": "12",
    # Итог сверки чата делегатов после привязки (services/chat_tracking.py::bind_reconcile_job).
    "present": "841",
    "absent": "566",
    "not_found": "441",
    "done": "3",
    "filled": "14",
    "n": "10",
    # Quick 260904-dq1: {time} у quiet_hours_manager_notice_text — конец окна тихих часов,
    # подставляется services.comms.quiet_hours.manager_notice тем же .replace-приёмом.
    "time": "09:00",
    # Phase 28: лимит мультивыбора ({max}/{selected}) и маркер домена ссылки резюме ({domain}).
    "max": "5",
    "selected": "2",
    "domain": "github.com",
    # Phase 28 (28-09, SU-09): «осталось {remaining} вопросов» в тексте догонялки — образец
    # для превью в веб-настройках (сам дефолт nudge_text плейсхолдер не содержит, менеджер
    # добавляет его сам).
    "remaining": "3",
    # Бронь в магазине баллов: цена товара, код выдачи и название магазина.
    "price": "150",
    "code": "Ю-4821",
    "shop": "Юлид-шоп",
    # Phase 30 (30-03/30-04): новые типы шагов — {entity} название справочника в lookup/multi
    # («Впиши {entity} сам…»), {left} остаток лимита мультивыбора в заголовке-подсказке,
    # {noun} название повторяемого блока («Добавить ещё {noun}»), {query} строка поиска
    # lookup без совпадений.
    "entity": "город",
    "left": "2",
    "when": "12.09.2026 15:00",
    "threshold": "5",
    "noun": "проект",
    "query": "спбгу",
    # Phase 30 (30-05): обзор перед отправкой — {list} названия пропущенных необязательных
    # шагов через запятую (свёрнутая строка), {skipped} их число (счётчик заполненности).
    "list": "Портфолио, Специальность",
    "skipped": "2",
    # Амбассадорский слой (291bdd2): тексты волн (wave_start_message_text,
    # wave_deadline_reminder_text, wave_results_*_text, wave_rating_own_line_text,
    # game_task_penalty_hint_text, wave_end_manager_text).
    "wave": "2",
    "ends": "21.10",
    "intro": "В этой волне — задания на соцсети.",
    "tasks": "1. Репост в сторис\n2. Пригласить друга",
    "task": "Репост в сторис",
    "coins": "100",
    "winners": "Иван, Мария, Пётр",
    "place": "4",
    "points": "250",
    "prize": "Мерч АЙСЕК",
    "gap": "40",
    "penalized": "70",
    "top": "1. Иван — 300\n2. Мария — 280",
    "pending": "5",
    # Ступени амбассадоров СкиллАп: amb_progress_text / amb_invitees_counts_text.
    "qualified": "3",
    "next_step": "До нетворкинга: 4",
    # Квик 260923-p37 (CITY-REG-CLOSE): название закрытого города в city_reg_closed_text.
    "city": "Санкт-Петербург",
    # Ревью 24.09 (находка 3): «кто уже взял SOS» в sos_recent_followup_text
    # (services.sos.claim_status_label) — либо «взял(а) Имя», либо «ещё не взяли».
    "claim_status": "взял(а) Мария",
    # Форум-ночь п.9: название сессии в session_feedback_prompt_text («Как тебе «{title}»?»).
    "title": "Как продать идею АЙСЕК за 5 минут",
    # Трек «региональные форумы → Москва»: город назначения и даты его форума в
    # regional_noshow_offer_text («Приезжай на {event}: {target_city}{dates}») — `{dates}` уже
    # несёт ведущий пробел и скобки (см. `services.regional_noshow_move._dates_label_for`).
    "target_city": "Москва",
    "dates": " (12–13 сентября 2026)",
    # Название мероприятия (`services.comms.text_fill.event_label`): без «🎪 Название мероприятия» —
    # нейтральное слово, с ним — настоящее название (подменяется в `preview_samples`).
    "event": "мероприятие",
    # Интервью ({when}) и порог приглашённых ({threshold}): бот подставляет сам.
    "when": "6 ноября, 14:00",
    "threshold": "5",
}


async def preview_samples(city_code: str | None = None) -> dict[str, str]:
    """Образцы для превью: поверх заглушек — реальные значения мероприятия из реестра/БД
    (сезон, дедлайн оплаты, реквизиты), чтобы менеджер видел свой текст, а не абстрактный.

    Дедлайн и реквизиты — город шапки, если он выбран. Без города остаются общими.
    Само значение, которое менеджер сейчас правит, в этот словарь не входит."""
    samples = dict(PREVIEW_SAMPLES)
    if city_code and city_code != ALL_CITIES and get_city(city_code):
        samples["city"] = await city_label(city_code)
    event_title = await get_setting("event_name")
    if event_title and event_title.strip():
        samples["event"] = event_title.strip()
    season = await get_setting_typed("event_season")
    if season:
        samples["season"] = str(season)
    deadline = await get_setting_typed_for_city("payment_deadline", city_code)
    if hasattr(deadline, "strftime"):
        samples["deadline"] = deadline.strftime("%d.%m.%Y")
    elif deadline:
        samples["deadline"] = str(deadline).split()[0]
    requisites = await get_setting_typed_for_city("payment_requisites", city_code)
    if requisites:
        samples["requisites"] = str(requisites)
    return samples


async def _factory_delegate_text(base: str, city: str | None) -> str:
    """Заводской текст, когда своей строки нет. Выключенная оплата — бесплатный вариант."""
    from domain.settings.schema import _payment_enabled_for_free_text

    entry = SETTINGS_SCHEMA.get(base) or {}
    free = entry.get("default_free")
    if isinstance(free, str) and await _payment_enabled_for_free_text(city) != "on":
        return free
    default = entry.get("default")
    return default if isinstance(default, str) else ""


async def text_after_reset(key: str, header: str | None = None) -> str:
    """Что прочитает делегат после удаления ключа, который сейчас на экране.

    Городской ключ: остаётся общий текст, даже пустой. Его нет — заводской текст
    этого города. Общий ключ удаляется, но свой текст города шапки остаётся.
    """
    split = split_per_city_key(key)
    base = split[0] if split else base_setting_key(key)
    if split:
        shared = await get_setting(base)
        if shared is not None:
            return shared
        return await _factory_delegate_text(base, split[1])
    from domain.cities import cities_module_on, is_per_city, per_city_key

    if header and header != ALL_CITIES and await cities_module_on():
        if is_per_city(base):
            override_key = per_city_key(base, header)
            if override_key:
                own = await get_setting(override_key)
                if own:
                    return own
    return await _factory_delegate_text(base, None if not header or header == ALL_CITIES else header)


def preview_text(key: str, value: str, *, samples: dict[str, str]) -> str:
    """Текст, как его увидит делегат: подстановка образцов теми же `.replace`-цепочками, что у
    консьюмеров. Разметка снимается у любого ключа (`plain_text`) — в превью нет сырых тегов."""
    text = value
    for name, sample in samples.items():
        text = text.replace("{" + name + "}", sample)
    return plain_text(text)


# ══ Phase 22 (22-04, D-05, T-22-12): фото/файлы настроек через существующий staff-путь ═════

def file_setting_keys() -> tuple[str, ...]:
    """Правимые ключи типа photo/file — их значения (file_id) менеджер с правом `settings`
    вправе читать через GET /app/api/file/{file_id}, и только их."""
    return tuple(
        key for key in editable_keys()
        if SETTINGS_SCHEMA[key].get("type") in ("photo", "file")
    )


async def is_current_file_value(file_id: str) -> bool:
    """`file_id` прямо сейчас — значение какого-либо photo/file-ключа реестра (проверка по
    bot_settings, не по произвольному file_id — иначе право `settings` стало бы чтением любых
    файлов бота)."""
    if not file_id:
        return False
    for key in file_setting_keys():
        current = await welcome_photo_file_id() if is_welcome_photo(key) else await get_setting(key)
        if current == file_id:
            return True
    return False
