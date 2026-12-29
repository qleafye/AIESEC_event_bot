"""Phase 13 REFAC (13-02, REFAC-02): registration data registries + sheet-schema plumbing
shared by handlers/registration.py and handlers/admin.py.

Extracted from handlers/registration.py to remove admin.py's reach into a handler module
(CONCERNS.md "Fix approach"): admin.py used to import 17 names directly out of the
registration router module, including two underscore-private symbols. This module holds NO
Router and NO @router.* handler -- it is pure data + pure/async helper functions, importable
by both handlers/registration.py (which re-imports everything it still needs at its own
top, since these definitions used to live there) and handlers/admin.py.

Behavior is byte-for-byte unchanged from the pre-move code -- every definition below is a
verbatim relocation, not a rewrite. Where a moved function needed a function-body-local
import to dodge an import cycle back into handlers.registration (approve_user's historical
`from handlers.payment import start_payment_step`, and the new local imports this move
required for incomplete_city_batches), that pattern is used exactly as registration.py
already used it elsewhere.
"""
import json
import logging

from aiogram import Bot

from database import free_notice
from database.db import get_setting, set_setting, get_user, mark_approval_notice
from domain.cities import get_setting_typed_for_city
from services.settings.audit import set_setting_by_admin
from domain.settings.schema import SETTINGS_SCHEMA, get_setting_typed
# Phase 19 (Mini App): подписи анкеты живут в корневом aiogram-free `domain/regform/labels.py`;
# здесь — реэкспорт ТЕХ ЖЕ объектов (admin.py, admin_reg_config.py, admin_moderation.py
# импортируют их отсюда как раньше).
from domain.regform.labels import DELEGATE_LABELS, REG_LABELS, STATUS_LABELS  # noqa: F401
# Phase 21 (21-01, FORM-SYNC-01): REG_FLOW и его непосредственные зависимости переехали в
# корневой aiogram-free domain/regform/engine.py (та же причина, что у REG_LABELS выше — веб-процесс
# Mini App не должен импортировать handlers.* и тянуть за собой весь бот). Реэкспорт ТЕХ ЖЕ
# объектов — handlers/registration.py, handlers/admin.py, admin_reg_config.py и тесты
# продолжают импортировать их отсюда как раньше.
from domain.regform.engine import (  # noqa: F401
    REG_FLOW, _is_party_track, SHORT_TRACK, _is_short_track,
    REG_DEFAULTS, _is_step_enabled, _is_module_enabled,
    STEP_TO_COLUMN, REG_STEP_TYPES, is_step_enabled_for_track,
    parse_repeatable, repeatable_display,
    MINI_RESUME_STEPS, mini_resume_branch_active,
)
from domain.cities import cities_module_on, normalize_city, is_default_city, default_city_code, city_tab_base, tab_suffix, get_setting_for_city, per_city_key
from keyboards.builders import get_main_menu_kb
# Квик 260917-en (приёмка 17.09, п.4): текст после одобрения — самый частый делегатский текст
# после /start, раньше уходил по-русски даже при lang=en (bot.send_message мимо reg_i18n.say,
# у этой функции нет message-объекта — только telegram_id). reg_i18n не импортирует
# handlers.reg.reg_schema ни статически, ни лениво — цикла нет; модуль не заводит Router/хендлеры,
# порядок регистрации хендлеров (golden-снимок) не затронут.
from handlers.i18n import reg_i18n
from services.i18n import i18n as i18n_service

logger = logging.getLogger(__name__)

# --- Registration Flow Engine ---
# REG_FLOW moved to domain/regform/engine.py (Phase 21, 21-01, FORM-SYNC-01); imported above (re-export
# block, same reason/pattern as REG_LABELS).

# step_key → its reg_q_* setting key, for resolving human labels in dropout analytics.
_STEP_TO_SETTING = {step_key: setting_key for step_key, setting_key, _t in REG_FLOW}


def dropout_step_label(step_key: str | None) -> str:
    """Human label for a persisted last_step (dropout analytics). Handles the special
    pre-flow steps (ФИО / consent) and falls back to the raw key if unmapped."""
    if not step_key:
        return "— (не начал отвечать)"
    if step_key == "full_name":
        return "🪪 ФИО"
    if step_key.startswith("consent:"):
        return "📋 Согласие"
    setting_key = _STEP_TO_SETTING.get(step_key)
    if setting_key:
        # REG_LABELS is defined below but only read at call time, so the forward ref is fine.
        return REG_LABELS.get(setting_key, step_key)
    return step_key


def delegate_step_label(step_key: str | None) -> str:
    """Подпись шага для делегата (экран «Прошлый ответ» в чате): служебные уточнения админской
    подписи заменены человеческими (`DELEGATE_LABELS`, тот же словарь, что у анкеты
    приложения), остальные шаги — как `dropout_step_label`. Аналитика отвалов в админке
    по-прежнему видит админскую подпись."""
    return DELEGATE_LABELS.get(_STEP_TO_SETTING.get(step_key or "")) or dropout_step_label(step_key)


# REG_DEFAULTS moved to domain/regform/engine.py (Phase 21, 21-01) alongside REG_FLOW; imported above.
# The NAME is retained unchanged because handlers/admin.py still imports/iterates it
# (admin.py:59 import, :501, :2097 _is_question_on, :2248, and the preset bulk-write loop at
# :2336/:2412) — deleting the name would break those call sites for no benefit.

# REG_LABELS — см. корневой domain/regform/labels.py (Phase 19), импорт вверху модуля.

# --- Event-type presets (admin one-tap bulk toggle) ---
# Phase 28 (28-10, SU-11): REG_PRESETS + the bulk-writer moved verbatim to the root
# aiogram-free `domain/regform/presets.py` — domain/settings/ops.py (Mini App web process) needs the same
# writer without importing anything from `handlers.*`. Re-exported under the same name so
# every existing import site here keeps working unchanged.
from domain.regform.presets import REG_PRESETS  # noqa: F401,E402


# WR-03: the D-08 overnight-only questions are excluded from _apply_party_preset's blanket
# on/off pass. They are governed by the participant_type == 'party_overnight' skip rule in
# _get_enabled_steps, not by the preset — writing an explicit __party=off override for them
# would force them off even in a conf-style deployment where they are enabled globally,
# defeating D-08 entirely. Left at inherit (no __party key written) so that rule keeps
# working exactly as it does for any other config that never touched the preset.
_PARTY_PRESET_OVERNIGHT_EXEMPT = {"reg_q_housing", "reg_q_bed_sharing", "reg_q_bed_partner"}


async def _apply_party_preset(admin_id: int | None = None) -> None:
    """D-07: bulk-write __party overrides ONLY — mirrors _apply_event_preset's
    determinism guarantee (handlers/admin.py:2040-2048) but targets the __party
    namespace exclusively. Every REG_FLOW step EXCEPT the D-08 overnight-only trio
    (_PARTY_PRESET_OVERNIGHT_EXEMPT, WR-03) gets an explicit on/off __party key, so
    re-tapping the preset is deterministic regardless of prior manual overrides. Matches
    on setting_key, consistent with the "on" list spelling above — matching on step_key
    while the list holds setting_keys would silently write "off" for every question.

    This function's ONLY write is to __party-suffixed keys (setting_key + "__party");
    it never writes a bare reg_q_* key, never touches payment_enabled/party_enabled/
    party_approval/party_fork_question, and never calls delete_setting. That isolation
    is the entire point of D-07: applying the party preset while a full delegate is
    mid-registration cannot alter that delegate's question set (T-05-02-01)."""
    on_set = set(REG_PRESETS["party"]["on"])
    for _step_key, setting_key, *_rest in REG_FLOW:
        if setting_key in _PARTY_PRESET_OVERNIGHT_EXEMPT:
            continue
        await set_setting_by_admin(
            admin_id, f"{setting_key}__party", "on" if setting_key in on_set else "off",
        )


async def _apply_short_preset(admin_id: int | None = None) -> None:
    """Phase 7 (SHORT-03): bulk-write __short overrides ONLY — mirrors _apply_party_preset's
    determinism guarantee, targets the __short namespace exclusively. Unlike the party preset,
    there is no exempt set here: _PARTY_PRESET_OVERNIGHT_EXEMPT exists purely to protect D-08's
    participant_type == 'party_overnight' skip rule, which is gated on _is_party_track and
    therefore structurally cannot fire for the short track — every REG_FLOW key gets an
    explicit on/off write, making a repeated tap fully deterministic.

    This function's ONLY write is to __short-suffixed keys (setting_key + "__short"); it
    never writes a bare reg_q_* key, never touches __party, and never touches
    payment_enabled/registration_mode. That isolation means applying the promo preset mid-
    registration cannot alter a full or party delegate's question set."""
    on_set = set(REG_PRESETS["short"]["on"])
    for _step_key, setting_key, *_rest in REG_FLOW:
        await set_setting_by_admin(
            admin_id, f"{setting_key}__short", "on" if setting_key in on_set else "off",
        )


# Display grouping for the admin question-toggle view. Disjoint buckets covering every
# REG_FLOW key exactly once — purely cosmetic (helps the manager find a question), does
# not affect which questions are asked (that is REG_DEFAULTS + per-key settings).
REG_CATEGORIES = [
    ("🚀 Активность", [
        "reg_q_activity_org", "reg_q_activity_forums", "reg_q_activity_count",
        "reg_q_activity_chat", "reg_q_activity_break",
    ]),
    ("👥 Общие", ["reg_q_age", "reg_q_vk", "reg_q_work"]),
    ("🏛 Форум", [
        "reg_q_education", "reg_q_course", "reg_q_university", "reg_q_study_field",
        "reg_q_expectations", "reg_q_source", "reg_q_work_sphere", "reg_q_skills",
    ]),
    ("🎤 Конфа", [
        "reg_q_phone", "reg_q_lc", "reg_q_department", "reg_q_aiesec_role",
        "reg_q_alumni_status",
        "reg_q_english", "reg_q_allergies", "reg_q_food", "reg_q_arrival",
        "reg_q_bed_sharing", "reg_q_bed_partner",
        "reg_q_transport", "reg_q_cc_shop", "reg_q_exp_organizers", "reg_q_volunteer",
        "reg_q_payment_date",
    ]),
    ("➕ Экстра", [
        "reg_q_city", "reg_q_goal", "reg_q_formats", "reg_q_ambassador", "reg_q_resume",
        "reg_q_email", "reg_q_position", "reg_q_specialty", "reg_q_attendance",
        "reg_q_informal_day", "reg_q_comments", "reg_q_certificate", "reg_q_housing",
        "reg_q_exp_content", "reg_q_arrival_date", "reg_q_birth_date",
    ]),
]


# _is_party_track/SHORT_TRACK/_is_short_track moved to domain/regform/engine.py (Phase 21, 21-01);
# imported above (re-export block).


def _sheet_details(data: dict) -> str:
    parts = []
    if data.get("referrer_id"):
        parts.append(f"Referrer ID: {data['referrer_id']}")
    # Phase 21 (21-08, D-16): пометка правки — «✏️ Изменена дд.мм (поля: ...)». Дописывается
    # ВТОРЫМ элементом (после Referrer ID, если он есть), а не отдельной колонкой листа
    # (Pitfall 4 — новая колонка посреди сезона сдвигает уже записанные строки). Значение
    # проставляет services.registration.reg_finalize.post_finalize перед сборкой строки — здесь только
    # читаем готовую строку, никакой логики форматирования.
    if data.get("_edited_note"):
        parts.append(str(data["_edited_note"]))
    # Phase 31 (31-06, D-26): пометка автоотказа/правила-пометки — «Детали» ЕДИНСТВЕННАЯ
    # колонка листа для неё (новую колонку посреди сезона не заводим, инцидент 13.09). В
    # отличие от `_edited_note` (эфемерная, собирается в post_finalize из changed_columns),
    # `auto_rule_note` — ПЕРСИСТЕНТНАЯ колонка users (её пишет `services.registration.reg_finalize.
    # _auto_reject_patch`) — здесь только читаем готовое значение из `data` (= `full`, строка
    # users), никакой логики форматирования.
    if data.get("auto_rule_note"):
        parts.append(str(data["auto_rule_note"]))
    return " | ".join(parts) if parts else "-"


# status код БД → человеческий ярлык в колонке «Статус» (Таня, п.5). «Новая» = ещё не
# смотрели (pending), «Одобрена»/«Отклонена» — после решения менеджера. Совпадает со
# списком значений выпадашки в services.sheets.sheets.STATUS_LABELS.
# Сам словарь — в корневом domain/regform/labels.py (Phase 19), импорт вверху модуля.


def _status_label(data: dict) -> str:
    return STATUS_LABELS.get(data.get("status") or "pending", "Новая")


# Phase 28 (28-04, SU-04): человеческие слова способа резюме в листе — код `resume_type`
# делегату/менеджеру в таблице не показываем (D-02).
_RESUME_TYPE_SHEET_LABELS = {"file": "Файл", "link": "Ссылка", "text": "Текстом", "mini": "Мини-профиль"}


def _sheet_answer(data: dict, key: str):
    """Ячейка вопроса: пустое и отсутствующее — «-», ноль и «0» остаются как есть."""
    value = data.get(key)
    if value is None or value == "":
        return "-"
    return value


# Google Sheet columns: (header, gate_setting_or_None, value_fn). gate=None → always
# written (identity/system columns). gate=reg_q_* → column appears only when that question
# is enabled, so the sheet width tracks the active preset instead of always being 44 wide.
# Порядок = порядок вопросов в анкете (REG_FLOW), Таня п.1: сначала системные колонки
# (ID/Username/Дата/Статус/ФИО/Детали), затем вопросы ровно в том порядке, в каком их
# задаёт бот. При изменении порядка старые строки на листе разъедутся (шапка правится
# in place, данные — нет) — пользуйся admin «♻️ Пересобрать таблицу» для выравнивания.
SHEET_COLUMNS = [
    # --- системные (всегда) ---
    ("ID Telegram", None, lambda d: d.get("telegram_id") or "-"),
    ("Username", None, lambda d: d.get("username") or "-"),
    ("Дата регистрации", None, lambda d: d.get("registration_date") or "-"),
    ("Статус", None, _status_label),
    ("ФИО", None, lambda d: d.get("full_name") or "-"),
    ("Детали", None, _sheet_details),
    # Phase 28 (28-07, SU-08, СкиллАп 5): автоскоринг — сигнал качества заявки, менеджер
    # видит его раньше построчных ответов анкеты (тот же порядок приоритета, что в карточке
    # модерации). Свой gate reg_scoring_enabled (default off, D-06) — ширина листа YL/РилТолка
    # не меняется, пока менеджер не включит скоринг явно (Pitfall 5).
    ("Балл", "reg_scoring_enabled", lambda d: d.get("score") if d.get("score") is not None else "-"),
    ("IT 3+", "reg_scoring_enabled", lambda d: "Да" if d.get("is_it_3plus") else "-"),
    # --- вопросы в порядке REG_FLOW ---
    ("Телефон", "reg_q_phone", lambda d: d.get("phone") or "-"),
    ("Аламни/айсекер", "reg_q_alumni_status", lambda d: d.get("alumni_status") or "-"),
    ("ВК", "reg_q_vk", lambda d: d.get("vk_username") or "-"),
    ("Город", "reg_q_city", lambda d: d.get("city") or "-"),
    ("Образование", "reg_q_education", lambda d: d.get("education_status") or "-"),
    ("Курс", "reg_q_course", lambda d: d.get("course") or "-"),
    ("ВУЗ", "reg_q_university", lambda d: d.get("university") or "-"),
    ("Направление обучения", "reg_q_study_field", lambda d: d.get("study_field") or "-"),
    # Phase 28 (28-01, SU-01, СкиллАп 5) — свои gate-тумблеры, ширина листа YL/РилТолка не
    # меняется (Pitfall 5): у них reg_q_stack/reg_q_experience/reg_q_readiness выключены.
    ("Стек", "reg_q_stack", lambda d: d.get("stack") or "-"),
    ("Опыт работы", "reg_q_experience", lambda d: d.get("experience") or "-"),
    ("Готовность", "reg_q_readiness", lambda d: d.get("readiness") or "-"),
    ("Цель участия", "reg_q_goal", lambda d: d.get("goal") or "-"),
    ("Форматы форума", "reg_q_formats", lambda d: d.get("formats") or "-"),
    ("Ожидания", "reg_q_expectations", lambda d: d.get("expectations") or "-"),
    ("Ожидания (AR)", "reg_q_expectations", lambda d: d.get("expectations_ar") or "-"),
    ("Источник", "reg_q_source", lambda d: d.get("source") or "-"),
    ("Амбассадор", "reg_q_ambassador", lambda d: "Да" if d.get("is_ambassador_candidate") else "-"),
    ("Резюме (текст)", "reg_q_resume", lambda d: d.get("resume_text") or "-"),
    # Ссылку, присланную в развилке резюме («🔗 Ссылка»), тоже сюда: своя колонка ниже живёт
    # за тумблером reg_q_resume_link, по умолчанию выключенным, и без этого ссылки на лист
    # не попадали вовсе. Новую колонку не заводим — вставка в середину сдвигает строки.
    ("Резюме (ссылка)", "reg_q_resume", lambda d: d.get("resume_url") or d.get("resume_link") or "-"),
    # Phase 28 (28-04, SU-04, СкиллАп 5): развилка резюме — способ и признак проверенного
    # домена, человеческие слова (D-02); gate reg_q_resume — тот же тумблер, что у вопроса.
    (
        "Способ резюме", "reg_q_resume",
        lambda d: _RESUME_TYPE_SHEET_LABELS.get(d.get("resume_type"), "-"),
    ),
    ("Ссылка проверена", "reg_q_resume", lambda d: "Да" if d.get("link_verified") else "-"),
    # Phase 28 (28-01, SU-04, СкиллАп 5) — развилка резюме R2b/R2c, свои gate-тумблеры.
    ("Резюме (ссылка на профиль)", "reg_q_resume_link", lambda d: d.get("resume_link") or "-"),
    ("Проекты", "reg_q_mini_projects", lambda d: d.get("mini_projects") or "-"),
    # Phase 30 (30-04, A2-05): mini_portfolio хранится в двух форматах (JSON-список блоков
    # `{"title","description"}` ИЛИ легаси-свободный текст) — `parse_repeatable` разбирает
    # ОБА, `repeatable_display` склеивает их в «Название — описание; …» ОДИНАКОВО что для
    # старой строки, что для новой. Единственная точка форматирования: лист (`_build_sheet_row`)
    # и карточка менеджера (`_sheet_value_map`) читают эту же лямбду, второй не заводим.
    ("Портфолио", "reg_q_mini_portfolio", lambda d: repeatable_display(parse_repeatable(d.get("mini_portfolio"))) or "-"),
    ("Направление развития", "reg_q_mini_direction", lambda d: d.get("mini_direction") or "-"),
    ("Кейс-чемпионат", "reg_q_case_optin", lambda d: d.get("case_optin") or "-"),
    ("Email", "reg_q_email", lambda d: d.get("email") or "-"),
    ("Локальный комитет", "reg_q_lc", lambda d: d.get("local_committee") or "-"),
    ("Позиция", "reg_q_position", lambda d: d.get("position") or "-"),
    ("Специальность", "reg_q_specialty", lambda d: d.get("specialty") or "-"),
    ("Работает", "reg_q_work", lambda d: "Yes" if d.get("work_status") else "No"),
    ("Сфера работы", "reg_q_work_sphere", lambda d: d.get("work_sphere") or "-"),
    ("Не хватает навыков", "reg_q_skills", lambda d: d.get("missing_skills") or "-"),
    ("Формат участия", "reg_q_attendance", lambda d: d.get("attendance_format") or "-"),
    ("Неформальный день", "reg_q_informal_day", lambda d: d.get("informal_day") or "-"),
    ("Комментарии", "reg_q_comments", lambda d: d.get("comments") or "-"),
    ("Департамент", "reg_q_department", lambda d: d.get("department") or "-"),
    ("Роль АЙСЕК", "reg_q_aiesec_role", lambda d: d.get("aiesec_role") or "-"),
    ("Справка в ВУЗ", "reg_q_certificate", lambda d: d.get("needs_certificate") or "-"),
    ("Английский", "reg_q_english", lambda d: d.get("english_level") or "-"),
    ("Аллергии", "reg_q_allergies", lambda d: d.get("allergies") or "-"),
    ("Питание", "reg_q_food", lambda d: d.get("food_pref") or "-"),
    ("Приезд", "reg_q_arrival", lambda d: d.get("arrival") or "-"),
    ("Проживание", "reg_q_housing", lambda d: d.get("housing") or "-"),
    ("Общая кровать", "reg_q_bed_sharing", lambda d: d.get("bed_sharing") or "-"),
    ("Сосед по кровати", "reg_q_bed_partner", lambda d: d.get("bed_partner") or "-"),
    ("Трансфер", "reg_q_transport", lambda d: d.get("transport") or "-"),
    ("CC-shop", "reg_q_cc_shop", lambda d: d.get("cc_shop") or "-"),
    ("Ожидания от орг", "reg_q_exp_organizers", lambda d: d.get("exp_organizers") or "-"),
    ("Ожидания от контента", "reg_q_exp_content", lambda d: d.get("exp_content") or "-"),
    ("Волонтёр", "reg_q_volunteer", lambda d: d.get("volunteer") or "-"),
    ("Дата приезда", "reg_q_arrival_date", lambda d: d.get("arrival_date") or "-"),
    ("Дата рождения", "reg_q_birth_date", lambda d: d.get("birth_date") or "-"),
    ("Дата план. оплаты", "reg_q_payment_date", lambda d: d.get("payment_plan_date") or "-"),
    # Форум-ночь B2 (идея №17): точка прихода — В КОНЦЕ схемы, не посреди (см. предупреждение
    # в докстринге модуля выше: старт бота переписывает шапку листа, колонка посреди сдвигает
    # уже записанные строки). Отметку пишет джоба очереди «Пришёл» (services/sheets/sheet_arrival_sync.py),
    # но ЛЮБАЯ полная перезапись строки (правка анкеты, перевод в город, пересборка, синхронизация)
    # пишет и эту ячейку — поэтому значение берётся из базы тем же правилом, что у очереди: строители
    # строки кладут его в `d[ARRIVED_CELL_KEY]` (`with_arrived_cell` / `arrived_cells_map`). Раньше
    # здесь стояло «-», и пересборка листа в день форума стирала все отметки прихода.
    ("Пришёл", None, lambda d: d.get(ARRIVED_CELL_KEY) or "-"),
    # 29.09: «В чате» — ПОСЛЕДНЕЙ, после «Пришёл», по тому же правилу «новая колонка только в
    # конец». Значение из базы (`services.chat_tracking.chat_cell_values`): строители строки
    # кладут его в `d[CHAT_CELL_KEY]` (`with_chat_cell` / `chat_cells_map`), живые изменения
    # дописывает очередь `sheet_chat_queue` (`services/sheets/sheet_chat_sync.py`).
    ("В чате", None, lambda d: d.get(CHAT_CELL_KEY) or "-"),
    # Возраст был в анкете (reg_q_age) и не попадал в лист. Новая колонка только в конец:
    # вставка в середину сдвигает уже записанные строки.
    ("Возраст", "reg_q_age", lambda d: _sheet_answer(d, "age")),
    # Пять вопросов активности — строго в этом порядке, хвостом схемы, каждый за своим reg_q_.
    ("Организация", "reg_q_activity_org", lambda d: _sheet_answer(d, "activity_org")),
    ("Форумы", "reg_q_activity_forums", lambda d: _sheet_answer(d, "activity_forums")),
    ("Число активностей", "reg_q_activity_count", lambda d: _sheet_answer(d, "activity_count")),
    ("Активность в чате", "reg_q_activity_chat", lambda d: _sheet_answer(d, "activity_chat")),
    ("Перерыв", "reg_q_activity_break", lambda d: _sheet_answer(d, "activity_break")),
]

ARRIVED_CELL_KEY = "_arrived_cell"
CHAT_CELL_KEY = "_chat_cell"


async def arrived_cells_map() -> dict[int, str]:
    """{telegram_id: значение ячейки «Пришёл»} для всех, у кого есть вход, — ОДИН запрос к базе
    на массовую пересборку/синхронизацию листа."""
    from database.db import first_entry_scanned_at_map
    from services.sheets.sheet_arrival_sync import arrival_cell_value, city_offsets_by_user

    stamps = await first_entry_scanned_at_map()
    offsets = await city_offsets_by_user(stamps)
    return {tid: arrival_cell_value(at, offsets.get(tid, 0)) for tid, at in stamps.items()}


async def with_arrived_cell(data: dict) -> dict:
    """Копия `data` со значением ячейки «Пришёл» из базы (для построения ОДНОЙ строки). Уже
    положенное значение (массовый путь через `arrived_cells_map`) не перезапрашивается."""
    if ARRIVED_CELL_KEY in data or not data.get("telegram_id"):
        return data
    from database.db import first_entry_scanned_at
    from services.sheets.sheet_arrival_sync import arrival_cell_value, city_offsets_by_user

    tid = int(data["telegram_id"])
    at = await first_entry_scanned_at(tid)
    offsets = await city_offsets_by_user([tid])
    return {**data, ARRIVED_CELL_KEY: arrival_cell_value(at, offsets.get(tid, 0))}


async def with_chat_cell(data: dict) -> dict:
    """Копия `data` со значением ячейки «В чате» из базы (для ОДНОЙ строки). Уже положенное
    значение (массовый путь через `chat_cells_map`) не перезапрашивается."""
    if CHAT_CELL_KEY in data or not data.get("telegram_id"):
        return data
    from services.chat_tracking import chat_cell_values

    tid = int(data["telegram_id"])
    return {**data, CHAT_CELL_KEY: (await chat_cell_values([tid])).get(tid, "-")}


async def with_sheet_cells(data: dict) -> dict:
    """Обе ячейки «из базы» (Пришёл + В чате) для строки главной/городской/короткой вкладки."""
    return await with_chat_cell(await with_arrived_cell(data))

# Full static header list (all columns) — kept for reference/tests. Live sync uses the
# dynamic active_sheet_headers() below.
SHEET_HEADERS = [h for h, _g, _f in SHEET_COLUMNS]


def _build_sheet_row(data: dict) -> list:
    """Full-width row (every column) — reference/tests. Live path uses active_sheet_row()."""
    return [fn(data) for _h, _g, fn in SHEET_COLUMNS]


def _sheet_value_map(data: dict) -> dict:
    return {h: fn(data) for h, _g, fn in SHEET_COLUMNS}


# _is_step_enabled moved to domain/regform/engine.py (Phase 21, 21-01); imported above.


# Приёмка 19.09 (review-260919, «Модерация» находки №2/№3): колонки трёх шагов мини-профиля —
# та же группа, что `MINI_RESUME_STEPS`, выраженная в форме gate-ключей `SHEET_COLUMNS`.
_MINI_RESUME_GATES = tuple(f"reg_q_{step}" for step in MINI_RESUME_STEPS)


async def active_sheet_headers(city_code: str | None = None) -> list[str]:
    """Headers for only the columns whose gating question is enabled (system columns
    always included). The sheet width follows the active preset. NOTE: this reflects the
    CURRENT toggles — set the event type before delegates register (the physical header row
    is created once by ensure_sheet_header and is not rewritten if toggles change later).

    Phase 25 (CITYQ-03): `city_code` (default `None` = main tab, byte-identical to before)
    threads the city layer through `is_step_enabled_for_track(gate, None, city_code)` —
    `participant_type=None` means the full track, which is exactly the track this column set
    (and every named non-default-city tab built from it) belongs to; party/short have their
    own builders below.

    Приёмка 19.09 (находки №2/№3): три колонки мини-профиля (`_MINI_RESUME_GATES`) появляются
    ТАКЖЕ когда развилка резюме сейчас предлагает ветку «мини» (`mini_resume_branch_active`),
    независимо от их персональных тумблеров `reg_q_mini_*` — та же логика, что уже пускает
    делегата по шагам (`reg_engine._enabled_steps_impl`), иначе ответы есть в `users`, а в
    листе для них нет столбца."""
    # Основная вкладка — лист города по умолчанию. При включённом модуле городов
    # city_code=None читает его тумблеры, а не глобальный слой (у Москвы свои
    # reg_q_*__city__<default>). Модуль выключен — None, поведение прежнее.
    if city_code is None and await cities_module_on():
        city_code = default_city_code()
    mini_active = None
    out = []
    for header, gate, _fn in SHEET_COLUMNS:
        if gate is None or await is_step_enabled_for_track(gate, None, city_code):
            out.append(header)
            continue
        if gate in _MINI_RESUME_GATES:
            if mini_active is None:
                mini_active = await mini_resume_branch_active(city_code)
            if mini_active:
                out.append(header)
    return out


async def set_sheet_schema(headers: list[str], city_code: str | None = None) -> None:
    """CR-9: persist the header snapshot so appended rows stay aligned to the PHYSICAL header
    written to the sheet, even if question toggles change mid-event. Fail-soft — a bot_settings
    hiccup must never block startup or a rebuild.

    Phase 25 (CITYQ-03): `city_code=None` (default) keeps writing the single legacy global key
    — byte-identical to before the phase. A non-`None` code writes to its OWN per-tab snapshot
    key instead, assembled through `cities.per_city_key` (the ONLY point in this module that
    builds that key — T-25-07: an f-string composing it directly is forbidden). An unknown
    city code makes `per_city_key` return `None`; the snapshot write is skipped rather than
    silently falling back to the global key (that would corrupt the main tab's own snapshot)."""
    key = "sheet_header_schema"
    if city_code is not None:
        composed = per_city_key("sheet_header_schema", city_code)
        if composed is None:
            logger.warning(f"set_sheet_schema: unknown city code {city_code!r}, snapshot not saved")
            return
        key = composed
    try:
        await set_setting(key, json.dumps(headers, ensure_ascii=False))
    except Exception:
        logger.warning("Failed to persist sheet_header_schema", exc_info=True)


# --- Phase 07.1 (CITY-02, plan 07.1-02): city selects the TAB, track selects the COLUMNS ----
# _sheet_dispatch (handlers/registration.py) stays the sole source of ROW BUILDER +
# exclusivity; the helper below only resolves a TAB NAME. It must never be merged into
# _sheet_dispatch's signature.
def _sheet_kind(participant_type: str | None) -> str:
    """Pure classification of a track into a tab "kind" for TAB_SUFFIX lookup. Mirrors
    _sheet_dispatch's own party -> short -> main check order (load-bearing, do not reorder)."""
    if _is_party_track(participant_type):
        return "party"
    if _is_short_track(participant_type):
        return "short"
    return "main"


async def city_row_tab(event_city: str | None, participant_type: str | None) -> str | None:
    """Tab name for a non-default city, or None meaning "use the legacy appender from
    _sheet_dispatch as-is" (Moscow / cities module off / no per-city tab-base override).

    The route deliberately does NOT depend on `is_city_enabled`: a registration submitted
    while a city was still enabled must keep landing on that city's own tab even if the city
    gets switched off afterwards (data integrity) — the enabled flag only affects the city-pick
    screen and startup tab materialization, never write routing."""
    if not await cities_module_on():
        return None
    code = normalize_city(event_city)
    if is_default_city(code):
        return None
    base = await city_tab_base(code)
    if not base:
        return None
    return f"{base}{await tab_suffix(_sheet_kind(participant_type))}"


async def sheet_city_code(event_city: str | None) -> str | None:
    """Код города для НАБОРА КОЛОНОК вкладки (не для её имени — это `city_row_tab`) —
    Phase 25 (CITYQ-03). ИНВАРИАНТ, обязателен к сохранению: возвращает `None` РОВНО в тех же
    трёх случаях, что и `city_row_tab` (модуль городов выключен / город по умолчанию / у
    города нет `tab_base`), иначе — нормализованный код города. Набор колонок и адрес вкладки
    решаются ОДНИМ правилом — поэтому строка, уехавшая на основную вкладку (`city_row_tab`
    вернул `None`), всегда построена колонками основной вкладки (`active_sheet_headers(None)`),
    а строка на именной вкладке города — набором колонок ЭТОГО ЖЕ города. Не трек-специфична
    (в отличие от `city_row_tab`, которому нужен `participant_type` для party/short-суффикса
    имени вкладки) — набор колонок для party/short строит отдельная пара
    `party_sheet_headers`/`short_sheet_headers` в `handlers/registration.py`."""
    if not await cities_module_on():
        return None
    code = normalize_city(event_city)
    if is_default_city(code):
        return None
    base = await city_tab_base(code)
    if not base:
        return None
    return code


async def incomplete_city_batches() -> list[tuple[str, list[str], list[list]]]:
    """Single point of truth for BOTH the manual «Незавершённые → таблица» export
    (handlers/admin.py::export_incomplete) and the 2h auto-sync job
    (services/scheduler.py::sync_incomplete_sheet_job) — Phase 07.1 (CITY-04), extending the
    WR-01 parity guarantee to per-city tabs.

    Groups rows by the RESOLVED TAB NAME (city_incomplete_tab), not by raw city code: with the
    cities module off, every row's tab resolves to the single default «Незавершённые» name, so
    they all collapse into one batch — today's behavior, byte for byte.

    Phase 25 (CITYQ-03): `headers` is computed exactly ONCE PER CITY (not once per call
    overall, as before this phase) via `sheet_city_code` + a `headers_by_code` cache — still
    only one `incomplete_sheet_headers(code)` call per DISTINCT code (Google Sheets quota,
    T-25-10), so a city's own question toggles now show up in its «Незавершённые» tab instead
    of every tab silently sharing the main tab's column set. `sheet_city_code` and
    `city_incomplete_tab` are built on the SAME three-check ladder (module off / default city /
    no tab_base), so a row's tab and its header-cache code always agree: tab == default_tab
    iff code is None.

    The default city's tab is always present, even with an empty row list, so a full
    clear+rewrite (sync_named_worksheet) keeps wiping out dropouts that have since registered
    or been cleared — the same guarantee get_incomplete_rows()-based callers relied on before
    this plan. Other cities' tabs are only included when they have at least one row — an empty
    non-default city tab is never created/wiped by this path.

    13-02 (REFAC-02): the три helper below (incomplete_sheet_headers/city_incomplete_tab/
    incomplete_sheet_row) stay in handlers/registration.py — they are wired into
    _is_step_enabled_for_track, the live per-track FSM gate, which is registration-flow
    machinery rather than admin-shared sheet plumbing. Local import here mirrors the
    function-body-local-import pattern registration.py's own approve_user already used
    to dodge a cycle."""
    from handlers.registration import get_incomplete_rows_with_city, incomplete_sheet_headers, city_incomplete_tab, incomplete_sheet_row
    rows = await get_incomplete_rows_with_city()
    headers_by_code: dict[str | None, list[str]] = {}

    async def _headers_for(code: str | None) -> list[str]:
        if code not in headers_by_code:
            headers_by_code[code] = await incomplete_sheet_headers(code)
        return headers_by_code[code]

    default_tab = await city_incomplete_tab(None)
    default_headers = await _headers_for(await sheet_city_code(None))
    batch_headers: dict[str, list[str]] = {default_tab: default_headers}
    batch_rows: dict[str, list[list]] = {default_tab: []}
    for telegram_id, username, started_at, last_step, partial_data, event_city in rows:
        tab = await city_incomplete_tab(event_city)
        headers = await _headers_for(await sheet_city_code(event_city))
        batch_headers.setdefault(tab, headers)
        batch_rows.setdefault(tab, [])
        batch_rows[tab].append(
            incomplete_sheet_row(telegram_id, username, started_at, last_step, partial_data, headers)
        )
    return [(tab, batch_headers[tab], sheet_rows) for tab, sheet_rows in batch_rows.items()]


DEFAULT_APPROVE_TEXT = SETTINGS_SCHEMA["approve_text"]["default"]
# Quick 260904-3vm (E2): автоприём (short-трек/подобные сценарии без модерации) — своя
# причина принятия, не «прошёл отбор» (отбора не было вовсе).
DEFAULT_APPROVE_AUTO_TEXT = SETTINGS_SCHEMA["approve_text__auto"]["default"]


# _is_module_enabled moved to domain/regform/engine.py (Phase 21, 21-01); imported above.


async def _approve_text_for(participant_type: str | None, city_code: str | None = None, *,
                             auto_approved: bool = False) -> str:
    """Текст после одобрения для города делегата.

    Автоприём читает городской `approve_text__auto`. Пустое поле города — общий текст
    автоприёма. Пусты оба — стандарт автоприёма, не текст «прошёл отбор».
    Вечеринка читает городской `approve_text__party`. Пустое поле — общий текст вечеринки.
    Пустой общий текст падает в основной текст одобрения этого города, затем в стандарт.
    Остальные треки читают городской основной текст.
    """
    if participant_type == "elections":
        return "Регистрация на MCP-выборы подтверждена."
    if auto_approved:
        auto_text = await get_setting_for_city("approve_text__auto", city_code)
        return auto_text or DEFAULT_APPROVE_AUTO_TEXT
    if _is_party_track(participant_type):
        override = await get_setting_for_city("approve_text__party", city_code)
        if override:
            return override
    return await get_setting_for_city("approve_text", city_code) or DEFAULT_APPROVE_TEXT


async def send_completion_and_bonus(bot: Bot, telegram_id: int, with_menu: bool = True,
                                     participant_type: str | None = None, *,
                                     auto_approved: bool = False,
                                     respect_quiet_hours: bool = False,
                                     send_bonus: bool = True,
                                     send_checklist: bool = True,
                                     free_ticket: str | None = None,
                                     offer_city: str | None = None) -> Exception | None:
    """Deliver approve_text (post-approval script) + the configured registration bonus.
    Reused by the non-payment approval path, the free/single payment path (handlers.payment),
    and the admin receipt-confirm path (handlers.admin). Fail-soft: a blocked/unknown user
    never raises. `with_menu=False` skips the main-menu keyboard when the caller already sent it.
    Phase 5 (D-15): `participant_type` defaults to None so every pre-Phase-5 call site keeps
    compiling and behaving identically — only callers that know the track pass it explicitly.
    Text resolution is delegated entirely to _approve_text_for; no direct approve_text read
    remains in this function.
    Phase 09.2-04 (CITY-04): resolves the delegate's event_city ONCE, only when the cities
    module is on — this function receives only a chat id (no FSM data, unlike D-15's
    approve_user which already has a resolved user row for participant_type), so get_user is
    the only way to learn the city. Kept module-gated so an all-cities-off deployment adds
    zero extra DB reads to the approval path. A resolve failure falls back to city_code=None
    (global approve_text) — the approval message must still go out (T-05-04-04).
    Quick 260904-3vm (E2): `auto_approved=True` (short-трек/подобные сценарии без модерации)
    reroutes text resolution to `approve_text__auto` — see `_approve_text_for`. Default False
    keeps every existing caller (manual approve, receipt confirm, payment path) byte-for-byte
    unchanged.
    16.09 («все уведомления делегатам подходят под правило тихого часа»): `respect_quiet_hours=
    True` пропускает и текст, и бонус через `services.comms.quiet_hours` — в окне тишины они лягут в
    очередь (текст ВМЕСТЕ с главным меню, бонус отдельной строкой kind media) и уедут делегату
    утром. Единственный вызывающий с True — подтверждение чека менеджером
    (`handlers/applications/admin_moderation.py::rcpt_confirm`), где менеджер тут же видит приписку «делегат
    увидит утром». Дефолт False оставляет остальные пути (ручное одобрение, бесплатный/разовый
    взнос) байт-в-байт прежними — их черёд отдельным проходом.

    Координатор 25.09 (учёт доставки решения): возврат — `None` при успешной отправке ТЕКСТА
    решения (или его постановке в очередь тихих часов — контракт `quiet_hours.send_or_queue_text`
    здесь не считается провалом), иначе — итоговое исключение (после одного 429-ретрая,
    `services.infra.telegram_send.send_with_retry` — тот же приём, что у отказа в
    `services/applications/application_effects.py::apply_decision_effects`). Бонус (медиа) — best-effort:
    его сбой НЕ портит статус доставки решения (само письмо уже ушло), только логируется.
    Остаётся fail-soft: ни одна ветка не поднимает исключение наружу, вызывающий читает только
    возврат.

    Координатор 25.09 («📨 Переотправить решения»): `send_bonus=False` — переотправка одобрения
    шлёт ТОЛЬКО текст решения, бонус-файл повторно не уходит (делегат уже получил его при первом
    решении). Используется `resend_approve_text` ниже; остальные вызывающие держат дефолт True
    и ведут себя байт-в-байт прежними."""
    city_code = None
    try:
        if await cities_module_on():
            user_row = await get_user(telegram_id)
            city_code = normalize_city(user_row.get("event_city") if user_row else None)
    except Exception as e:
        logger.error(f"per-city resolve for approve text failed for {telegram_id}: {e}")
        city_code = None
    lang, tr_map = await i18n_service.context(telegram_id)
    try:
        complete_text = await _approve_text_for(participant_type, city_code, auto_approved=auto_approved)
        complete_text = reg_i18n.tr_text(complete_text, lang, tr_map)
        if isinstance(complete_text, str) and "{chat}" not in complete_text:
            line = reg_i18n.tr_text("Чат города: {chat}", lang, tr_map)
            complete_text = f"{complete_text}\n{line}" if complete_text else line
        kwargs = {"parse_mode": "HTML"}
        if with_menu:
            kwargs["reply_markup"] = await get_main_menu_kb(telegram_id)
        # `quiet_now` — «сейчас» для очереди тихих часов; None = путь без неё (дефолт), и тогда
        # обе отправки ниже идут напрямую, как до 16.09.
        # Ссылка чата подставляется только внутри немедленной отправки: очередь хранит {chat}.
        quiet_now = None

        async def _deliver_decision() -> None:
            from handlers.chat.city_chat_api import client_from_bot, notify_if_bot_ready
            from services.city_chat_link import render_for_delegate

            body = await render_for_delegate(
                complete_text, telegram_id, client_from_bot(bot), notify=notify_if_bot_ready,
            )
            await free_notice.require_current(telegram_id, free_ticket, offer_city)
            await bot.send_message(telegram_id, body, **kwargs)

        async def _send_decision_text() -> None:
            nonlocal quiet_now
            if respect_quiet_hours:
                from services.comms import quiet_hours
                from services.scheduler import _now_moscow_naive
                quiet_now = _now_moscow_naive()
                await quiet_hours.send_or_queue_text(
                    quiet_now, telegram_id, complete_text,
                    sender=_deliver_decision,
                    reply_markup=kwargs.get("reply_markup"),
                )
            else:
                await _deliver_decision()

        from services.infra.telegram_send import send_with_retry
        send_err = await send_with_retry(_send_decision_text)
        if send_err is not None:
            logger.error(f"Failed to send completion/bonus to {telegram_id}: {send_err}")
            return send_err

        bonus_err = checklist_err = None
        await free_notice.require_current(telegram_id, free_ticket, offer_city)
        if send_bonus and await get_setting_typed("reg_bonus_enabled") == "on":  # REG-02: registry-backed
            try:
                bonus_caption = reg_i18n.tr_text(
                    await get_setting("reg_bonus_caption") or "\U0001f381 Бонус за регистрацию!", lang, tr_map,
                )
                bonus_photo = await get_setting("reg_bonus_photo_file_id")
                bonus_doc = await get_setting("reg_bonus_doc_file_id")
                method, file_id = ("send_document", bonus_doc) if bonus_doc else (
                    ("send_photo", bonus_photo) if bonus_photo else (None, None)
                )
                if file_id and quiet_now is not None:
                    from services.comms import quiet_hours
                    await quiet_hours.send_or_queue_media(
                        quiet_now, telegram_id,
                        sender=lambda: getattr(bot, method)(
                            telegram_id, file_id, caption=bonus_caption, parse_mode="HTML",
                        ),
                        method=method, file_id=file_id, caption=bonus_caption, parse_mode="HTML",
                    )
                elif file_id:
                    await getattr(bot, method)(
                        telegram_id, file_id, caption=bonus_caption, parse_mode="HTML",
                    )
            except Exception as e:
                # Координатор 25.09: бонус — best-effort, сбой здесь НЕ считается недоставкой
                # решения (текст уже подтверждённо ушёл строкой выше).
                logger.error(f"Failed to send bonus to {telegram_id}: {e}")
                bonus_err = e
        if send_checklist:
            from services.registration.checklist_send import send_manager_checklist
            await free_notice.require_current(telegram_id, free_ticket, offer_city)
            checklist_err = await send_manager_checklist(bot, telegram_id, quiet_now=quiet_now, free_ticket=free_ticket)
        from services.forum.calendar_file import send_forum_calendar
        await free_notice.require_current(telegram_id, free_ticket, offer_city)
        calendar_err = await send_forum_calendar(bot, telegram_id, city_code)
        if free_ticket is not None:
            delivery_error = bonus_err or checklist_err or calendar_err
            if delivery_error is None:
                await free_notice.confirm(telegram_id, free_ticket)
            return delivery_error
        # Штамп — после удачной отдачи текста (сразу или в очередь тихих часов).
        # Сбой записи не отменяет уже ушедшее письмо и не помечает его недоставленным.
        try:
            await mark_approval_notice(telegram_id, text_only=not send_bonus)
        except Exception:
            logger.exception("approval notice stamp failed for %s", telegram_id)
        return None
    except Exception as e:
        logger.error(f"Failed to send completion/bonus to {telegram_id}: {e}")
        return e


async def approve_user(bot: Bot, telegram_id: int, *, auto_approved: bool = False) -> Exception | None:
    """Send the post-approval welcome (complete text + main menu + bonus) to a user
    by chat id. Reused by the auto-approve path here and the manager manual-approve
    path (admin.py). Fail-soft: a blocked/unknown user never raises.
    Quick 260904-3vm (E2): `auto_approved=True` — заявка принята БЕЗ модерации (short-трек и
    подобные сценарии) — делегат читает «заявка принята», а не «прошёл отбор». Default False
    keeps every existing caller (manual approve, receipt confirm, payment path) unchanged; the
    ONLY caller passing True is `services/registration/reg_finalize.py::post_finalize`'s auto-approve tail.

    Координатор 25.09 (учёт доставки решения): возврат — `None` при успехе, иначе итоговое
    исключение (`services/applications/application_effects.py` классифицирует и пишет `users.
    decision_delivery_*`). Остаётся fail-soft: ни один путь не поднимает исключение наружу,
    существующие вызывающие, игнорирующие возврат, ведут себя byte-for-byte прежними."""
    logger.info(f"user={telegram_id} action=approve_welcome")
    # Колонка «В чате» в листе: у одобренного «-» сменится на «да»/«нет»/«не проверено» —
    # событие в очередь `sheet_chat_queue` (fail-soft внутри, одобрение не задерживает).
    from database.db import enqueue_sheet_chat_cells

    await enqueue_sheet_chat_cells([telegram_id])
    # Phase 5 (D-15): resolve the track ONCE, here, at the top — BEFORE the module-gate
    # branch below (which checks the payment setting and returns early). approve_user
    # receives only a chat id (no FSM data), so get_user() is the only way to learn the
    # track. Plan 05-05 Task 2 consumes this same resolved value to pass participant_type
    # into start_payment_step and must not add a second get_user call. Wrapped so a lookup
    # failure degrades to "full" rather than blocking the approval — an approved user must
    # always receive a message (T-05-04-04).
    try:
        user_row = await get_user(telegram_id)
        participant_type = (user_row or {}).get("participant_type") or "full"
    except Exception as e:
        logger.error(f"Failed to resolve participant_type for {telegram_id}, defaulting to 'full': {e}")
        user_row = None
        participant_type = "full"
    try:
        # Phase 4 (D-09): payment module gates the welcome. When ON, the payment flow owns
        # all messaging (its own option/requisites/receipt path); the completion text + bonus
        # land after the manager confirms the receipt (admin rcpt_confirm) or immediately for
        # a free/single option. When OFF, behaviour is byte-identical to before.
        if await get_setting_typed_for_city("payment_enabled", (user_row or {}).get("event_city")) == "on":
            from handlers.payment import start_payment_step  # local import avoids circular
            # Phase 5 (05-05): reuse the SAME participant_type resolved once above (D-15's
            # ordering guard) — no second get_user call.
            return await start_payment_step(bot, telegram_id, participant_type)

        return await send_completion_and_bonus(
            bot, telegram_id, participant_type=participant_type, auto_approved=auto_approved,
        )
    except Exception as e:
        logger.error(f"Failed to send approval welcome to {telegram_id}: {e}")
        return e


async def resend_approve_text(bot: Bot, telegram_id: int) -> Exception | None:
    """Координатор 25.09 («📨 Переотправить решения»): переотправка одобрения — ТОЛЬКО текст
    решения (тот же `approve_text` для трека/города/языка, что и обычное одобрение), бонус-файл
    повторно НЕ шлётся (делегат уже получил его при первом решении). В отличие от `approve_user`,
    шаг оплаты НЕ открывается никогда — при `payment_enabled=on` обычное одобрение уходит в
    `handlers.payment.start_payment_step`, который заново рисует пикер тарифов и сбрасывает FSM
    делегата (см. `services/applications/application_effects.py::apply_decision_effects`, `resend=True`);
    переотправка обязана прислать письмо, а не открыть заново шаг оплаты, поэтому здесь модуль
    оплаты не проверяется вовсе — сразу `send_completion_and_bonus`."""
    try:
        user_row = await get_user(telegram_id)
        participant_type = (user_row or {}).get("participant_type") or "full"
    except Exception as e:
        logger.error(f"Failed to resolve participant_type for resend {telegram_id}, defaulting to 'full': {e}")
        participant_type = "full"
    return await send_completion_and_bonus(
        bot, telegram_id, participant_type=participant_type, send_bonus=False,
        send_checklist=False,
    )
