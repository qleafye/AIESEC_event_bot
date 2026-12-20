"""Quick 260724-c0x tests: settings landing screen no longer dumps ~40 fields inline;
fields are grouped into per-group sub-screens (settings_group:{token}) with status flags
(«задано»/«не задано»/«по умолчанию») instead of raw values. Existing edit/photo/file/toggle
callbacks stay byte-identical — only render/navigation changed.

pytest-asyncio is unavailable in this env (see tests/test_db_phase5.py) — every async
helper is driven via asyncio.run() and config.DB_PATH points at a tmp_path file.
"""
import asyncio

from config import config
from database import db
from domain.settings.ui_text_fields import BACKGROUND_BUTTON_FIELD_ORDER
import domain.settings.delegate_text_fields as _DT
from handlers import admin as admin_mod
from handlers.settings import admin_settings  # Phase 13 (13-06): settings moved out of admin.py
from handlers.access.admin_caps import required_capability


ADMIN_ID = 900002


def _admin_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_settings_groups_c0x.db")
    fast_init_db()
    config.ADMIN_IDS = [ADMIN_ID]


class FakeUser:
    def __init__(self, uid):
        self.id = uid


class FakeMessage:
    def __init__(self):
        self.text = None
        self.markup = None
        self.edit_calls = 0

    async def edit_text(self, text, parse_mode=None, reply_markup=None):
        self.text = text
        self.markup = reply_markup
        self.edit_calls += 1


class FakeCallback:
    def __init__(self, data, user_id=ADMIN_ID):
        self.data = data
        self.from_user = FakeUser(user_id)
        self.message = FakeMessage()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


def _flat_callback_data(kb):
    return [btn.callback_data for row in kb.inline_keyboard for btn in row]


# ── Task 1: coverage — every SETTINGS_FIELDS key lands in exactly one group (or leftover) ──

def test_settings_groups_cover_every_field_key():
    grouped_keys = [k for _, __, keys in admin_settings.SETTINGS_GROUPS for k in keys]
    all_keys = [k for k, _, _ in admin_settings.SETTINGS_FIELDS]
    leftover = admin_settings._settings_group_keys("misc")

    # No duplicates within declared groups.
    assert len(grouped_keys) == len(set(grouped_keys))

    for key in all_keys:
        assert key in grouped_keys or key in leftover, f"{key} missing from all groups"

    # Nothing invented: every grouped/leftover key must be a real SETTINGS_FIELDS key.
    for key in grouped_keys + leftover:
        assert key in all_keys


# ── Task 1: landing no longer dumps values inline ───────────────────────────────────

def test_landing_text_has_no_inline_value_dump(tmp_path):
    _admin_ready(tmp_path)
    long_value = "x" * 200
    asyncio.run(db.set_setting("start_text", long_value))

    text = asyncio.run(admin_settings.render_settings_text())

    assert ("x" * 61) not in text
    assert "…" not in text


def test_landing_keyboard_emits_group_nav_not_per_field(tmp_path):
    _admin_ready(tmp_path)
    kb = asyncio.run(admin_settings.build_settings_keyboard())
    flat = _flat_callback_data(kb)

    # Phase 20 (20-01): состав рядов-групп зафиксирован целиком, а не «хотя бы один» —
    # разрез «📝 Регистрация» на анкету и «📋 Заявки» обязан быть виден этому сторожу.
    assert [cd for cd in flat if cd and cd.startswith("settings_group:")] == [
        # 09.10: «✏️ Подписи кнопок меню» — сразу за «🎪 Событие/Медиа».
        "settings_group:event", "settings_group:menu_labels", "settings_group:reg", "settings_group:apps",
        "settings_group:sheets", "settings_group:pay", "settings_group:party",
        "settings_group:consent", "settings_group:game", "settings_group:amb",
        # Квик 260927: «💬 Чат делегатов» (веса рейтинга чата) — перед «🔧 Система».
        "settings_group:chat", "settings_group:vk", "settings_group:system",
        # 10.10: тексты чата, правившиеся только в приложении (domain/settings/chat_fields.py).
        "settings_group:ref_offer", "settings_group:reg_chat", "settings_group:modcard_labels",
        "settings_group:forum_chat", "settings_group:broadcast_texts", "settings_group:miniapp_chat",
        # Сообщения менеджеру о сверке после привязки чата.
        "settings_group:chat_bind_texts",
    ]
    assert not any(cd and cd.startswith("settings_edit:") for cd in flat)
    assert not any(cd and cd.startswith("settings_photo:") for cd in flat)
    assert not any(cd and cd.startswith("settings_file:") for cd in flat)

    # Prior toggle/back callbacks must still be present, untouched.
    assert "toggle_payment_enabled" in flat
    assert "settings_toggle_reg" in flat
    assert "settings_back" in flat


# ── Task 2: per-group sub-screen — flags, collapse, callback integrity ─────────────

def test_group_pay_shows_configured_and_unconfigured_flags(tmp_path):
    _admin_ready(tmp_path)
    asyncio.run(db.set_setting("payment_options", "Полный билет|5000"))

    text = asyncio.run(admin_settings.render_settings_group_text("pay"))
    kb = asyncio.run(admin_settings.build_settings_group_keyboard("pay"))
    flat = _flat_callback_data(kb)

    assert "✏️ задано" in text
    assert "не задано" in text
    assert "settings_edit:payment_options" in flat
    assert "admin_menu" in flat  # группа pay снята с раздела: «Назад» ведёт в корень, не в «💳 Оплата»


def test_group_event_contains_photo_and_file_callbacks(tmp_path):
    _admin_ready(tmp_path)
    _, flat = _joined_group_pages("event")

    assert any(cd.startswith("settings_photo:") for cd in flat)
    assert any(cd.startswith("settings_file:") for cd in flat)
    assert any(cd.startswith("settings_edit:") for cd in flat)


def test_group_keyboard_collapses_unconfigured_under_noop_header(tmp_path):
    _admin_ready(tmp_path)
    # pay group has 7 keys, none set -> all unconfigured -> noop header must appear.
    kb = asyncio.run(admin_settings.build_settings_group_keyboard("pay"))
    flat = _flat_callback_data(kb)
    assert "settings_group_noop" in flat


def test_show_settings_group_handler_renders_subscreen(tmp_path):
    _admin_ready(tmp_path)
    cb = FakeCallback("settings_group:pay")
    asyncio.run(admin_settings.show_settings_group(cb))

    assert cb.message.edit_calls == 1
    assert "Оплата" in cb.message.text
    flat = _flat_callback_data(cb.message.markup)
    assert "settings_edit:payment_options" in flat


def test_show_settings_group_is_capability_guarded():
    # Phase 8 / D-01: the old per-handler `config.ADMIN_IDS` check (and the direct-call test
    # that exercised it) is gone (08-04, one-shot migration, D-03) -- CapabilityMiddleware is
    # now the ONLY enforcement point, and it only wraps events dispatched through the real
    # router, not direct handler calls. The structural guarantee survives with a new carrier:
    # the handler stays registered, and its callback_data resolves to a real capability.
    names = {h.callback.__name__ for h in admin_mod.router.callback_query.handlers}
    assert "show_settings_group" in names
    assert required_capability(callback_data="settings_group:pay") == "settings"


def test_settings_group_noop_just_answers(tmp_path):
    _admin_ready(tmp_path)
    cb = FakeCallback("settings_group_noop")
    asyncio.run(admin_settings.settings_group_noop(cb))
    assert cb.message.edit_calls == 0
    assert cb.answers


# ── Phase 6 plan 06-01 (REG-01/02/03): settings_schema registry — event-group pilot ──
# The five tests below drive the registry module into existence (RED first — settings_schema
# does not exist yet, this file will fail to collect with ModuleNotFoundError). See
# .planning/phases/06-settings-schema-registry/06-01-PLAN.md / 06-CONTEXT.md (D-15/D-16/D-17).

from domain.settings.schema import (  # noqa: E402
    PILES, SETTINGS_SCHEMA, _parse_setting, get_setting_typed, setting_pile, setting_rare,
)
from tests._dbtpl import fast_init_db


def _key_for_label(label: str) -> str | None:
    for key, meta in SETTINGS_SCHEMA.items():
        if meta.get("label") == label:
            return key
    return None


def _flag_host(label: str, main: str, rare: str) -> str:
    key = _key_for_label(label)
    if key and setting_rare(key):
        return rare
    return main


def _assert_piled_edits(flat, token: str, expected_keys: list[str]) -> None:
    edit_cbs = [cd for cd in flat if cd and cd.startswith("settings_edit:")]
    visible = [key for key in expected_keys if not setting_rare(key)]
    ordered = []
    for pile in PILES:
        ordered.extend(key for key in visible if setting_pile(key) == pile)
    assert edit_cbs == [f"settings_edit:{key}" for key in ordered]
    if any(setting_rare(key) for key in expected_keys):
        assert f"settings_group:{token}:rare" in flat


def _assert_piled_labels(text: str, labels: list[str]) -> None:
    ordered = []
    for pile in PILES:
        for label in labels:
            key = _key_for_label(label)
            if key is None or setting_rare(key):
                continue
            if setting_pile(key) == pile:
                ordered.append(label)
    # «Не настроено» тоже содержит подписи, но без двоеточия флага. Ищем строку флага.
    positions = [text.index(f"{label}:") for label in ordered]
    assert positions == sorted(positions), "label order drifted"


def test_parse_setting_text_passthrough():
    # Non-empty raw passes through unchanged.
    assert _parse_setting("start_text", "Привет, форум!") == "Привет, форум!"
    # None raw resolves to the registry default (None for event text keys).
    assert _parse_setting("start_text", None) == SETTINGS_SCHEMA["start_text"]["default"]


def test_parse_setting_enum_falsy_to_default():
    default = SETTINGS_SCHEMA["event_type"]["default"]
    # Non-empty raw passes through unchanged.
    assert _parse_setting("event_type", "forum") == "forum"
    # BOTH None AND empty-string resolve to default — byte-for-byte with the live
    # `get_setting(k) or "<default>"` idiom (D-15/CRITICAL enum contract).
    assert _parse_setting("event_type", None) == default
    assert _parse_setting("event_type", "") == default


def test_parse_setting_photo_file_passthrough():
    # photo/file entries are passthrough — the raw file_id is returned unchanged (D-10).
    assert _parse_setting("program", "AgACAgIAAxkBAAI_fake_photo_id") == "AgACAgIAAxkBAAI_fake_photo_id"
    assert _parse_setting("reg_bonus", "BQACAgIAAxkBAAI_fake_file_id") == "BQACAgIAAxkBAAI_fake_file_id"
    # None raw resolves to the registry default (None) for both.
    assert _parse_setting("program", None) == SETTINGS_SCHEMA["program"]["default"]
    assert _parse_setting("reg_bonus", None) == SETTINGS_SCHEMA["reg_bonus"]["default"]


def test_registry_coverage_event():
    # "toggles" added 06-04 (D-12): the feature-switch enum group.
    # "roles" added 08-01 (D-09/D-10): role -> capability matrix + per-role kill switch.
    # "sheets" added quick 260815-3hw: Google Sheets tab names ("📄 Вкладки таблицы" screen).
    # "game" added Phase 09.1 (A): free-form submission flow texts ("🎮 Геймификация" screen).
    allowed_groups = {
        "event", "reg", "reg_questions", "pay", "party", "consent", "toggles", "roles",
        "sheets", "game", "misc",
        # "menu" added Phase 09.2 (B): тумблеры кнопок главного меню, экран «🔘 Кнопки
        # главного меню»
        "menu",
        # "system" added Phase 14 (CFG-01): proxy timings that used to live only in .env,
        # экран «🔧 Система».
        "system",
        # "dashboard" added Phase 15 (15-02, D-19): восемь тумблеров блоков веб-дашборда,
        # свой экран «📊 Дашборд» (handlers/settings/admin_dashboard.py) — вне SETTINGS_FIELDS.
        "dashboard",
        # "miniapp" added Phase 19 (19-01, D-06): тумблеры/оформление/разделы/тексты Mini App,
        # свой экран «🎨 Оформление» (план 19-08) — вне SETTINGS_FIELDS, как и dashboard.
        "miniapp",
        # "apps" added quick 260902-tzh: modcard_fields/modcard_answer_limit — набор вопросов
        # и лимит длины ответа для карточки заявки, свой экран «🧾 Поля карточки заявки»
        # (handlers/applications/admin_modcard.py) — вне SETTINGS_FIELDS, как dashboard/miniapp.
        "apps",
        # "reg_prompts" added Phase 25 (CITYQ-01): 44 текста вопросов анкеты, переопределяемые
        # по городу — свой экран «✏️ Тексты вопросов» (handlers/regform/admin_reg_config.py), вне
        # SETTINGS_FIELDS, как reg_questions.
        "reg_prompts",
        # "chat" added quick 260927: веса формулы рейтинга чата (экран «💬 Чат делегатов» раздела
        # «🔧 Управление») + режим и правила города (экран «🏆 Рейтинг чата»).
        "chat",
        # "amb" — собственная группа раздела «🤝 Амбассадоры» (ключи переехали из game).
        "amb",
        # "menu_labels" (09.10): подписи кнопок главного меню, экран «✏️ Подписи кнопок меню».
        "menu_labels",
        # "vk": одно сообщество на процесс, экран «💬 ВКонтакте».
        "vk",
    }
    # Phase 31 (31-03, D-30): "date_only" — дата без времени (форма отдельная от "date",
    # у которой время суток осмысленно — payment_deadline/планировщик напоминаний).
    allowed_types = {
        "toggle", "int", "list", "multi", "date", "date_only", "text", "enum", "photo", "file",
    }

    event_keys_seen = set()
    for key, entry in SETTINGS_SCHEMA.items():
        assert entry["group"] in allowed_groups, f"{key} has unknown group {entry['group']!r}"
        assert entry["type"] in allowed_types, f"{key} has unknown type {entry['type']!r}"
        # Registry default must parse cleanly through _parse_setting without raising.
        _parse_setting(key, entry["default"])
        if entry["group"] == "event":
            assert key not in event_keys_seen, f"{key} duplicated in event group"
            event_keys_seen.add(key)

    expected_event_keys = {
        "event_date", "event_time", "event_place_name", "event_place_address",
        "contact_person", "contact_vk", "contact_tg", "start_text", "event_name", "event_type",
    }
    assert expected_event_keys <= event_keys_seen


def test_event_render_snapshot(tmp_path):
    _admin_ready(tmp_path)

    text, flat = _joined_group_pages("event")

    # Byte-for-byte render invariant (D-16): the concrete event field labels must still
    # render exactly as before the registry became the source of this group.
    for label in [
        "🗓 Дата", "⌚ Время", "📍 Место", "📫 Адрес", "👤 Контакт",
        "🔵 VK", "🔹 TG", "💬 Приветствие", "🎪 Название меро", "🎭 Тип события",
    ]:
        assert label in text, f"missing event label: {label}"

    # settings_edit/photo/file callbacks stay byte-identical (D-14, no call-site rewrites).
    assert "settings_edit:event_date" in flat
    assert any(cd.startswith("settings_photo:") for cd in flat)
    assert any(cd.startswith("settings_file:") for cd in flat)
    # Fresh DB -> nothing configured yet -> the unconfigured collapse header must appear.
    assert "settings_group_noop" in flat
    # Back button unchanged.
    assert "admin_sec:event" in flat


# ── Phase 6 plan 06-02 (REG-01/REG-03): reg/pay/party/consent groups migrated into the
# registry. Parse-equivalence tests prove int/date/list types parse byte-for-byte identical
# to the pre-migration ad-hoc parse helpers (D-15); render-snapshot tests capture the CURRENT
# (pre-Task-2) group render/keyboard output so they fail if Task 2's registry-driven
# generation drifts from it (D-16).

def test_parse_equivalence_int():
    from services.comms.reminders import _reminder_interval

    for raw in [None, "", "abc", "0", "-5", "900", "1800"]:
        assert _parse_setting("pending_reminder_interval", raw) == _reminder_interval(raw), (
            f"mismatch for raw={raw!r}"
        )
    # Registry default MUST be 1800 (matches services.comms.reminders.DEFAULT_INTERVAL).
    assert SETTINGS_SCHEMA["pending_reminder_interval"]["default"] == 1800


def test_parse_equivalence_date():
    from services.scheduler import _parse_schedule_dt

    for raw in [None, "", "garbage", "15.08.2026 23:59"]:
        assert _parse_setting("payment_deadline", raw) == _parse_schedule_dt(raw), (
            f"mismatch for raw={raw!r}"
        )


def test_parse_equivalence_list():
    def _expected_options(raw):
        # splitlines/strip (registration.py::_get_options) extended with the `;` inline
        # separator (Telegram Enter=send trap convention already used elsewhere).
        if raw:
            items = [
                segment.strip()
                for line in raw.splitlines()
                for segment in line.split(";")
                if segment.strip()
            ]
            if items:
                return items
        return []

    for raw in [None, "", "a\nb\n\n c ", "a; b ;c"]:
        assert _parse_setting("source_options", raw) == _expected_options(raw), (
            f"mismatch for raw={raw!r}"
        )


def test_registry_coverage_all_text_groups():
    """Every reg/pay/party/consent key exists in SETTINGS_SCHEMA with the correct group/type
    (D-04 taxonomy), and its registry `default` parses cleanly through `_parse_setting`
    without raising. (Source-level "no key in both a literal tuple AND the registry" check is
    a grep-based Task 2 acceptance criterion, not re-implemented here.)"""
    expected = {
        "reg": {
            "source_options": "list", "reg_complete_text": "text", "approve_text": "text",
            "reject_text": "text", "pending_reminder_interval": "int", "city_options": "list",
            "study_field_options": "list", "goal_options": "list", "formats_options": "list",
            "university_options": "list",
        },
        "pay": {
            "payment_options": "list", "payment_requisites": "text",
            "payment_requisites_by_lc": "list", "payment_deadline": "date",
            "payment_reminder_text": "text", "payment_overdue_text": "text",
            "penalty_schedule": "list",
        },
        "party": {
            # party_sheet_tab moved to the "sheets" group (quick 260815-3hw) -- covered by
            # tests/test_sheet_tabs_settings_260815.py instead.
            "party_closed_text": "text", "approve_text__party": "text",
        },
        "consent": {
            "consent_button_text": "text", "consent_list": "list",
        },
    }
    for group, keys in expected.items():
        for key, expected_type in keys.items():
            assert key in SETTINGS_SCHEMA, f"{key} missing from SETTINGS_SCHEMA"
            entry = SETTINGS_SCHEMA[key]
            assert entry["group"] == group, f"{key} group {entry['group']!r} != {group!r}"
            assert entry["type"] == expected_type, f"{key} type {entry['type']!r} != {expected_type!r}"
            _parse_setting(key, entry.get("default"))  # must not raise


def test_render_snapshot_reg(tmp_path):
    _admin_ready(tmp_path)
    text, flat = _joined_group_pages("reg")
    rare_text, _ = _joined_group_pages("reg", rare_only=True)

    # Phase 20 (20-01): в группе остались ТОЛЬКО настройки анкеты — тексты «после
    # регистрации / одобрения / отклонения / на рассмотрении», предотбор и догонялка
    # переехали в «📋 Заявки» (см. test_render_snapshot_apps ниже).
    expected_keys = [
        "source_options", "city_options", "study_field_options",
        # Phase 28 (28-01, SU-01/SU-08, СкиллАп 5): четыре новых списка вариантов + пояснение
        # кейс-чемпионата, сразу после study_field_options (handlers/settings/admin_settings.py).
        "stack_options", "experience_options", "readiness_options", "education_status_options",
        # 28.10: семь списков вариантов анкеты без логики по значению — рядом со статусами.
        *_DT.REG_OPTIONS_FIELD_ORDER,
        "edu_studying_statuses",
        "reg_case_optin_description_text",
        # Phase 28 (28-03, SU-02): лимит мультивыбора — числа + тексты, сразу после
        # reg_case_optin_description_text (handlers/settings/admin_settings.py::_REG_FIELD_ORDER).
        # 10.10: лимит блоков портфолио и две подсказки «минимум» / «от — до» — читались в
        # чате, правились только в приложении.
        "reg_multi_max_goal", "reg_multi_max_stack", "reg_repeatable_max_mini_portfolio",
        "reg_multi_limit_hint_text", "reg_multi_min_hint_text", "reg_multi_min_max_hint_text",
        "reg_multi_limit_counter_text", "reg_multi_limit_error_text",
        "goal_options", "formats_options", "university_options",
        # Phase 17.1 (17.1-03, schema-completeness): экран выбора города при /start —
        # в хвосте группы.
        "city_fork_text",
        # Квик 260923-p37 (CITY-REG-CLOSE, D-01): закрытие регистрации на город по дате — сразу
        # после city_fork_text (handlers/settings/admin_settings.py::_REG_FIELD_ORDER).
        "city_reg_close_date", "city_reg_closed_text", "city_reg_all_closed_text", "delegation_close_date",
        # Phase 28 (28-04, SU-04): развилка резюме — вайтлист доменов + подписи трёх кнопок R1
        # + маркеры/ошибка ссылки R2b + «Пропустить» мини-подшага, сразу после city_fork_text
        # (handlers/settings/admin_settings.py::_REG_FIELD_ORDER).
        "reg_resume_link_whitelist",
        # Владелец 17.09: четвёртая ветка развилки «Написать текстом» — кнопка сразу после
        # «Ссылка», вопрос/ошибка ветки — в хвосте группы (handlers/settings/admin_settings.py::
        # _REG_FIELD_ORDER).
        "reg_resume_fork_file_label", "reg_resume_fork_link_label", "reg_resume_fork_text_label",
        "reg_resume_fork_none_label",
        "reg_resume_link_whitelist_hint_text", "reg_resume_link_other_hint_text",
        "reg_resume_link_invalid_text", "reg_mini_portfolio_skip_label",
        # Phase 28 (28-05, SU-04): подсказка «выбери кнопкой» — сразу после
        # reg_mini_portfolio_skip_label (handlers/settings/admin_settings.py::_REG_FIELD_ORDER).
        "reg_resume_fork_pick_hint_text",
        "reg_resume_fork_text_prompt_text", "reg_resume_fork_text_invalid_text",
        # 13.10: напоминание про бумажное резюме в режиме «только мини-анкета».
        "reg_resume_mini_only_notice_text",
        # Phase 31 (31-03, D-18): текст «заявку пересмотрят» — хвост группы (handlers/
        # admin_settings.py::_REG_FIELD_ORDER).
        "reject_rules_return_text",
        # Внешняя форма «📝 Регистрация»: текст человеку «заявка из формы получена».
        "ext_reg_pending_text",
    ]
    expected_labels = [
        "📢 Источники", "🏙 Города (варианты)", "🎯 Направления обучения (варианты)",
        "🧰 Стек (варианты)", "💼 Опыт (варианты)", "🚀 Готовность (варианты)",
        "🎓 Статусы образования (варианты)",
        *(SETTINGS_SCHEMA[k]["label"] for k in _DT.REG_OPTIONS_FIELD_ORDER),
        "🎓 Кто считается учащимся",
        "🏆 Кейс-чемпионат: пояснение",
        "🎯 Максимум вариантов: Цель участия", "🧰 Максимум вариантов: Стек",
        "📝 Мультивыбор: подсказка лимита", "📝 Мультивыбор: счётчик выбранного",
        "📝 Мультивыбор: ошибка превышения лимита",
        "🎯 Цель участия (варианты)", "📋 Форматы форума (варианты)", "🏫 Список ВУЗов",
        "🏙 Выбор города: вопрос",
        "🔒 Город: регистрация закрывается", "🔒 Город закрыт: текст", "🔒 Все города закрыты: текст",
        "🔗 Проверенные сайты для ссылки на резюме",
        "📎 Развилка резюме: кнопка «Файл»", "🔗 Развилка резюме: кнопка «Ссылка»",
        "✍️ Развилка резюме: кнопка «Текстом»",
        "🙅 Развилка резюме: кнопка «Нет резюме»",
        "🔗 Ссылка на резюме: маркер «сайт проверенный»",
        "🔗 Ссылка на резюме: маркер «другой сайт»",
        "🔗 Ссылка на резюме: ошибка формата",
        "🖼 Мини-профиль: кнопка «Пропустить»",
        "📎 Развилка резюме: подсказка «выбери кнопкой»",
        "✍️ Развилка резюме: вопрос «Опиши опыт текстом»",
        "✍️ Развилка резюме: ошибка «пришли текстом»",
        "🔄 При возврате заявки на пересмотр",
        "📝 Текст: заявка из внешней формы получена",
    ]
    # Fresh DB -> nothing configured. Phase 17.1 (17.1-01): «⏳ Заявка на рассмотрении» —
    # первый ключ этой группы с непустым дефолтом в реестре, поэтому у него флаг
    # «по умолчанию» (менеджер видит: текст участнику уходит, просто стандартный), а не
    # «— не задано». У остальных ключей группы дефолта нет — флаг прежний.
    # Phase 17.1 (17.1-03): у трёх новых текстов есть дефолт (тот же флаг «по умолчанию»);
    # «🎯 Предотбор: ссылка» дефолта не имеет — «— не задано».
    # Quick 260819: «⏰ Догонялка: текст напоминания» -- текст с дефолтом (флаг «по умолчанию»);
    # «⏰ Догонялка: через сколько минут» -- int, как pending_reminder_interval: функциональный
    # parse-дефолт НЕ показывается как display-дефолт (_SETTINGS_DISPLAY_DEFAULTS только text).
    # Phase 28 (28-01): «🏆 Кейс-чемпионат: пояснение» — text с непустым дефолтом, тот же флаг.
    # Phase 28 (28-03): три текста лимита мультивыбора — тоже text с непустым дефолтом (тот же
    # флаг); оба числовых ключа (reg_multi_max_goal/stack) — int, парс-дефолт не показывается
    # (тот же приём, что nudge_after_minutes) -> «— не задано».
    # Phase 28 (28-04): семь текстовых ключей развилки резюме имеют непустой дефолт (тот же
    # флаг «по умолчанию»); вайтлист доменов — list с default=None -> «— не задано», как
    # соседние *_options.
    # Phase 28 (28-05): подсказка «выбери кнопкой» — тоже text с непустым дефолтом, тот же флаг.
    # Владелец 17.09: три новых ключа ветки «Написать текстом» — тоже text с непустым дефолтом.
    # Квик 260923-p37: «🔒 Город закрыт: текст»/«🔒 Все города закрыты: текст» — text с непустым
    # дефолтом (тот же флаг); «🔒 Город: регистрация закрывается» — date_only с default=None,
    # как forum_date, -> «— не задано».
    defaulted_labels = {
        "🏙 Выбор города: вопрос", "🏆 Кейс-чемпионат: пояснение",
        "📝 Текст: заявка из внешней формы получена",  # text с непустым дефолтом
        "🔒 Город закрыт: текст", "🔒 Все города закрыты: текст",
        "📝 Мультивыбор: подсказка лимита", "📝 Мультивыбор: счётчик выбранного",
        "📝 Мультивыбор: ошибка превышения лимита",
        "📎 Развилка резюме: кнопка «Файл»", "🔗 Развилка резюме: кнопка «Ссылка»",
        "✍️ Развилка резюме: кнопка «Текстом»",
        "🙅 Развилка резюме: кнопка «Нет резюме»",
        "🔗 Ссылка на резюме: маркер «сайт проверенный»",
        "🔗 Ссылка на резюме: маркер «другой сайт»",
        "🔗 Ссылка на резюме: ошибка формата",
        "🖼 Мини-профиль: кнопка «Пропустить»",
        "📎 Развилка резюме: подсказка «выбери кнопкой»",
        "✍️ Развилка резюме: вопрос «Опиши опыт текстом»",
        "✍️ Развилка резюме: ошибка «пришли текстом»",
        # Приёмка 10.10: текст возврата из автоотказа переехал из кода в реестр — менеджер
        # видит стандартный текст в настройках.
        "🔄 При возврате заявки на пересмотр",
    }
    for label in defaulted_labels:
        host = _flag_host(label, text, rare_text)
        assert f"{label}: <i>по умолчанию</i>" in host, f"missing/wrong flag for {label}"
    for label in expected_labels:
        if label in defaulted_labels:
            continue
        host = _flag_host(label, text, rare_text)
        assert f"{label}: <i>— не задано</i>" in host, f"missing/wrong flag for {label}"
    # Quick 260815-3hw: short_sheet_tab moved to the new "sheets" group screen -- no longer
    # rendered here at all (see tests/test_sheet_tabs_settings_260815.py::test_render_snapshot_sheets).
    _assert_piled_labels(text, expected_labels)
    _assert_piled_edits(flat, "reg", expected_keys)
    assert "settings_group_noop" in flat
    assert "admin_sec:form" in flat


def _joined_group_pages(token: str, *, rare_only: bool = False) -> tuple[str, list]:
    """Склеить страницы экрана: длинная группа больше не отдаёт все ключи одним сообщением."""
    texts = []
    flat = []
    for page in range(30):
        text = asyncio.run(admin_settings.render_settings_group_text(token, rare_only=rare_only, page=page))
        kb = asyncio.run(admin_settings.build_settings_group_keyboard(token, rare_only=rare_only, page=page))
        texts.append(text)
        page_flat = _flat_callback_data(kb)
        flat.extend(page_flat)
        nxt = f"settings_group:{token}:rare:{page + 1}" if rare_only else f"settings_group:{token}:{page + 1}"
        if nxt not in page_flat:
            break
    return "\n".join(texts), flat


def test_render_snapshot_apps(tmp_path):
    """Phase 20 (20-01, ADMIN-IA-01): «📋 Заявки» — всё, что делегат видит ПОСЛЕ подачи
    анкеты. Ключи те же, что были в «📝 Регистрация», порядок — путь делегата: подтверждение
    -> решение -> ожидание -> предотбор -> догонялка."""
    _admin_ready(tmp_path)
    text, flat = _joined_group_pages("apps")
    rare_text, _rare_flat = _joined_group_pages("apps", rare_only=True)

    expected_keys = [
        # 10.10: ответ при автоприёме — рядом с обычным текстом одобрения.
        "reg_complete_text", "reg_channel_enabled", "reg_channel_label", "reg_channel_url",
        "approve_text", "checklist_text", "approve_text__auto", "reject_text",
        "reserve_invite_text", "pending_gate_text",
        "pending_reminder_interval",
        # 10.10: порог «🔒 залип» у вопросов делегатов — сразу после интервала напоминаний.
        "question_stuck_minutes",
        "preselect_no_username_text", "preselect_fail_text", "preselect_link",
        "nudge_after_minutes", "nudge_text",
        # Phase 28 (28-09, SU-09): слово-фоллбэк для {remaining} — рядом с текстом догонялки.
        "nudge_remaining_fallback_text",
        # 10.10: две кнопки сообщения-догонялки (правились только в приложении).
        "reg_nudge_chat_button_text", "reg_nudge_app_button_text",
        # Phase 23-01 (APP-TINDER-01, D-05): шаблоны причин отказа шторки Mini App.
        "reject_reason_templates",
        # Phase 28 (28-07, SU-08): шесть скоринговых правил — до экрана-пикера (план 28-08).
        "score_it_fields", "score_senior_statuses", "score_readiness_counts",
        "score_experience_counts", "score_course_from", "score_stack_from",
        # Тексты в чат без своего экрана: лист ожидания и интервью — перед тихими часами,
        # чтобы хвост из 35 ключей с quiet_hours_start не сдвинулся.
        "waitlist_delegate_text", "interview_reminder_text", "interview_slot_cancelled_text",
        "interview_window_start", "interview_window_end",
        # Quick 260904-dq1: «🌙 Тихие часы» — «с»/«до» и приписка менеджеру, в хвосте группы.
        "quiet_hours_start", "quiet_hours_end", "quiet_hours_manager_notice_text",
        # Квик 260911-w2m: текст делегату при закрытой правке анкеты — в хвосте группы.
        "reg_edit_closed_text",
        # Квик 260922-wrg: текст делегату при закрытой повторной подаче после отказа —
        # СРАЗУ ПОСЛЕ reg_edit_closed_text (тот же приём, тот же сосед).
        "reg_resubmit_closed_text",
        # Квик 260916: окно тишины дайджеста заявок — новый хвост группы (сам режим
        # reg_submit_notify_mode — тумблер раздела, в группу не входит).
        "reg_submit_notify_format", "reg_submit_digest_minutes",
        # Квик 260923 (форум-чекин, D-01..D-04): метка события + подпись/текст «выключен» —
        # новый хвост группы (сам master-тумблер checkin_qr_enabled — тумблер раздела).
        # 10.10: ответ на «Сохранил QR» — сразу за подписью к QR.
        "checkin_event_tag", "checkin_qr_caption_text", "checkin_qr_confirm_receipt_text",
        "checkin_qr_disabled_text",
        # Форум-ночь (ночная приёмка, задача 3): текст самой рассылки QR — был в реестре,
        # но не в боте (только Mini App); дописан рядом с соседями QR-чек-ина.
        "checkin_qr_broadcast_text",
        # 01.10: утренний повтор QR в день форума — свой текст без «Завтра форум!».
        "checkin_qr_morning_text",
        # Форум-ночь п.6 (D-25, идея №14): текст шаблона «Не пришёл» — новый хвост группы.
        # 10.10: следом три ответа на его кнопки.
        "checkin_not_arrived_text", "checkin_not_arrived_show_qr_hint_text",
        "checkin_not_arrived_coming_ack_text", "checkin_not_arrived_cant_ack_text",
        # Форум-ночь (ночная приёмка, задача 3): шпаргалка волонтёра чек-ина — тот же пропуск,
        # что у checkin_qr_broadcast_text выше.
        "checkin_volunteer_guide_text",
        # Идея №3 бэклога чек-ина: текст приветствия после первой отметки входа — новый хвост
        # группы (тумблер forum_welcome_enabled — тумблер раздела, в группу не входит).
        "forum_welcome_text", "checkin_message_text",
        # Идея №4 бэклога чек-ина: строка статуса «✅ Ты отмечен» — новый хвост группы.
        "checked_in_status_text",
        # Идея №23 бэклога чек-ина: опрос неявившихся «почему не пришёл» — вопрос, пять
        # подписей кнопок, подсказка после «Другое», ответ-подтверждение — новый хвост группы
        # (тумблер forum_noshow_poll_enabled — тумблер раздела, в группу не входит).
        "forum_noshow_poll_question_text",
        "forum_noshow_poll_option_changed_mind_text", "forum_noshow_poll_option_study_work_text",
        "forum_noshow_poll_option_far_text", "forum_noshow_poll_option_forgot_text",
        "forum_noshow_poll_option_other_text",
        "forum_noshow_poll_other_prompt_text", "forum_noshow_poll_thanks_text",
        # Идея №20 бэклога чек-ина: текст поста бюро находок — новый хвост группы (тумблер
        # lost_found_enabled — тумблер раздела, в группу не входит).
        "lost_found_post_text",
        # Трек «региональные форумы → Москва»: текст предложения переноса — новый хвост
        # группы (тумблер regional_noshow_offer_enabled и кнопочные ключи target_city/
        # move_status — в группу не входят, живут на своём экране).
        "regional_noshow_offer_text",
        # Phase 33 (delegate-card admin actions): текст уведомления делегату о переводе в
        # другой город — новый хвост группы (тумблер «сообщить делегату» живёт на самом
        # экране перевода, не здесь).
        "city_move_delegate_notice_text",
        # Phase 33 (delegate-card admin actions): три сообщения делегату с карточки /find —
        # новый хвост группы (кнопки экрана подтверждения — не ключи реестра).
        "revert_pending_notify_text", "resubmit_granted_notify_text", "edit_granted_notify_text",
        # Phase 33 (delegate-card admin actions, задача 1): текст делегату при сбросе
        # зависшей анкеты — новый хвост группы, тот же приём, что у трёх ключей выше.
        "reg_reset_notify_text",
        # Идея №29 бэклога чек-ина («Твой Юлид в цифрах»): подпись к фото карточки-итога —
        # новый хвост группы (тумблер forum_stats_card_enabled и фон — не здесь, живут на
        # своём экране handlers/forum/admin_forum_stats_card.py).
        "forum_stats_card_caption_text",
        # 10.10 (бэклог «🛠» P1): подписи кнопок фоновых сообщений — новый хвост группы.
        *BACKGROUND_BUTTON_FIELD_ORDER,
        # 28.10: фразы делегату, вынесенные из кода (возвращение, «Не пришёл», перенос).
        *_DT.APPS_FIELD_ORDER,
    ]
    expected_labels = [
        "✅ После регистрации", "📣 Канал после заявки", "📣 Канал: подпись кнопки", "📣 Канал: ссылка",
        "🎉 После одобрения", "📋 Текст чек-листа",
        "✅ После автоприёма (без модерации)", "🚫 При отклонении",
        "📮 Письмо резерву",
        "⏳ Заявка на рассмотрении",
        "🕒 Как часто присылать сводку о заявках",
        "🎯 Предотбор: нет @username", "🎯 Предотбор: не прошёл", "🎯 Предотбор: ссылка",
        "⏰ Догонялка: через сколько минут", "⏰ Догонялка: текст напоминания",
        "⏰ Догонялка: слово вместо числа при сбое",
        "✍️ Причины отказа",
        "🧮 Балл: IT-направления", "🧮 Балл: старшие статусы образования",
        "🧮 Балл: какая готовность засчитывается", "🧮 Балл: какой опыт засчитывается",
        "🧮 Балл: курс от", "🧮 Балл: сколько пунктов стека засчитывать",
        "📋 Текст: лист ожидания", "🗓 Напоминание об интервью",
        "🗓 Текст: время интервью отменили",
        "🗓 Запись на интервью открыта с", "🗓 Запись на интервью закрыта",
        "🌙 Тихие часы: с", "🌙 Тихие часы: до", "🌙 Приписка менеджеру о тихих часах",
        "✏️ Правка закрыта: текст делегату",
        "🔁 Повторная подача закрыта: текст делегату",
        # Квик 260916: окно тишины дайджеста заявок.
        "📄 Формат уведомления о заявке", "📥 Дайджест заявок: окно тишины (мин)",
        # Квик 260923 (форум-чекин): метка события + подпись/текст «выключен».
        "🎟 Метка события в QR чек-ина", "🎟 Подпись к QR чек-ина", "🎟 QR чек-ина выключен: текст",
        # Форум-ночь (ночная приёмка, задача 3): текст рассылки QR — дописан в бот.
        "🎟 Текст рассылки QR перед форумом",
        # Форум-ночь п.6 (D-25, идея №14): текст шаблона «Не пришёл».
        "🚪 «Не пришёл»: текст рассылки",
        # Форум-ночь (ночная приёмка, задача 3): шпаргалка волонтёра чек-ина — дописана в бот.
        "🎫 Шпаргалка волонтёра чек-ина",
        # Идея №3 бэклога чек-ина: текст приветствия после первой отметки входа.
        "👋 Текст приветствия после отметки на входе",
        # Идея №4 бэклога чек-ина: строка статуса «✅ Ты отмечен».
        "✅ «Ты отмечен»: строка статуса",
        # Идея №23 бэклога чек-ина: опрос неявившихся «почему не пришёл».
        "❓ Опрос неявившихся: текст вопроса",
        "❓ Опрос неявившихся: кнопка «Передумал(а)»", "❓ Опрос неявившихся: кнопка «Учёба/работа»",
        "❓ Опрос неявившихся: кнопка «Далеко ехать»", "❓ Опрос неявившихся: кнопка «Забыл(а)»",
        "❓ Опрос неявившихся: кнопка «Другое»",
        "❓ Опрос неявившихся: подсказка после «Другое»", "❓ Опрос неявившихся: ответ после любой кнопки",
        # Идея №20 бэклога чек-ина: текст поста бюро находок.
        "🧳 Бюро находок: текст поста",
        # Трек «региональные форумы → Москва»: текст предложения переноса.
        "🚌 Перенос в другой город: текст предложения",
        # Phase 33 (delegate-card admin actions): текст уведомления о переводе в город.
        "🏙 Уведомление о переводе в другой город",
        # Phase 33 (delegate-card admin actions): три сообщения делегату с карточки /find.
        "↩️ Возврат в ожидание: текст делегату",
        "🔁 Разрешена повторная подача: текст делегату",
        "✏️ Открыта правка после решения: текст делегату",
        # Phase 33 (delegate-card admin actions, задача 1): текст делегату при сбросе
        # зависшей анкеты.
        "🧹 Сброс зависшей анкеты: текст делегату",
        # Идея №29 бэклога чек-ина («Твой Юлид в цифрах»): подпись к фото карточки-итога.
        "📊 Карточка «Мы в цифрах»: подпись",
    ]
    # 09.10: запасные тексты после регистрации/одобрения/отказа переехали из кода в дефолт реестра.
    defaulted_labels = {
        "✅ После регистрации", "📣 Канал: подпись кнопки",
        "🎉 После одобрения", "✅ После автоприёма (без модерации)",
        "🚫 При отклонении",
        "📮 Письмо резерву",
        "⏳ Заявка на рассмотрении",
        "📋 Текст: лист ожидания",
        "🗓 Напоминание об интервью", "🗓 Текст: время интервью отменили",
        "🎯 Предотбор: нет @username",
        "🎯 Предотбор: не прошёл", "⏰ Догонялка: текст напоминания",
        # Phase 28 (28-09, SU-09): дефолт "несколько" — тоже настоящий текстовый дефолт.
        "⏰ Догонялка: слово вместо числа при сбое",
        "📋 Текст: лист ожидания", "🗓 Напоминание об интервью",
        "🗓 Текст: время интервью отменили",
        # Quick 260904-dq1: все три ключа тихих часов имеют дефолт в реестре.
        "🌙 Тихие часы: с", "🌙 Тихие часы: до", "🌙 Приписка менеджеру о тихих часах",
        # Квик 260911-w2m: дефолтный текст отказа в правке — тоже настоящий текстовый дефолт.
        "✏️ Правка закрыта: текст делегату",
        # Квик 260922-wrg: дефолтный текст отказа в повторной подаче — тоже настоящий
        # текстовый дефолт.
        "🔁 Повторная подача закрыта: текст делегату",
        # Квик 260923 (форум-чекин): подпись и текст «выключен» имеют непустой дефолт в
        # реестре (checkin_event_tag — default None, остаётся «не задано»).
        "🎟 Подпись к QR чек-ина", "🎟 QR чек-ина выключен: текст",
        # Форум-ночь (ночная приёмка, задача 3): текст рассылки QR имеет непустой дефолт.
        "🎟 Текст рассылки QR перед форумом",
        # Форум-ночь п.6 (D-25, идея №14): текст шаблона «Не пришёл» имеет непустой дефолт.
        "🚪 «Не пришёл»: текст рассылки",
        # Форум-ночь (ночная приёмка, задача 3): шпаргалка волонтёра имеет непустой дефолт.
        "🎫 Шпаргалка волонтёра чек-ина",
        # Идея №3/№4 бэклога чек-ина: оба новых текста имеют непустой дефолт в реестре.
        "👋 Текст приветствия после отметки на входе", "✅ «Ты отмечен»: строка статуса",
        # Идея №23 бэклога чек-ина: все восемь ключей опроса неявившихся имеют непустой
        # дефолт в реестре.
        "❓ Опрос неявившихся: текст вопроса",
        "❓ Опрос неявившихся: кнопка «Передумал(а)»", "❓ Опрос неявившихся: кнопка «Учёба/работа»",
        "❓ Опрос неявившихся: кнопка «Далеко ехать»", "❓ Опрос неявившихся: кнопка «Забыл(а)»",
        "❓ Опрос неявившихся: кнопка «Другое»",
        "❓ Опрос неявившихся: подсказка после «Другое»", "❓ Опрос неявившихся: ответ после любой кнопки",
        # Идея №20 бэклога чек-ина: текст поста бюро находок имеет непустой дефолт в реестре.
        "🧳 Бюро находок: текст поста",
        # Трек «региональные форумы → Москва»: текст предложения переноса имеет непустой
        # дефолт в реестре.
        "🚌 Перенос в другой город: текст предложения",
        # Phase 33 (delegate-card admin actions): текст уведомления о переводе в город имеет
        # непустой дефолт в реестре.
        "🏙 Уведомление о переводе в другой город",
        # Phase 33 (delegate-card admin actions): все три сообщения делегату имеют непустой
        # дефолт в реестре.
        "↩️ Возврат в ожидание: текст делегату",
        "🔁 Разрешена повторная подача: текст делегату",
        "✏️ Открыта правка после решения: текст делегату",
        # Phase 33 (delegate-card admin actions, задача 1): текст делегату при сбросе
        # зависшей анкеты имеет непустой дефолт в реестре.
        "🧹 Сброс зависшей анкеты: текст делегату",
        # Идея №29 бэклога чек-ина («Твой Юлид в цифрах»): подпись к фото карточки-итога
        # имеет непустой дефолт в реестре.
        "📊 Карточка «Мы в цифрах»: подпись",
    }
    # Phase 28 (28-07): "по умолчанию" флаг в этом экране считается ТОЛЬКО по
    # _SETTINGS_DISPLAY_DEFAULTS (type == "text"), см. admin_settings.py — пороги курса/стека
    # (type "int", как nudge_after_minutes/pending_reminder_interval рядом) всегда «не задано»,
    # пока менеджер явно не впишет число, даже имея функциональный дефолт 3/2 в реестре.
    for label in defaulted_labels:
        host = _flag_host(label, text, rare_text)
        assert f"{label}: <i>по умолчанию</i>" in host, f"missing/wrong flag for {label}"
    for label in expected_labels:
        if label in defaulted_labels:
            continue
        host = _flag_host(label, text, rare_text)
        assert f"{label}: <i>— не задано</i>" in host, f"missing/wrong flag for {label}"
    _assert_piled_labels(text, expected_labels)

    assert "Заявки" in text
    _assert_piled_edits(flat, "apps", expected_keys)
    assert "admin_sec:apps" in flat


def test_interview_outbound_texts_are_html_in_the_editor():
    """Напоминание и отмена слота уходят send_message без parse_mode: у бота дефолт HTML.
    Редактор обязан брать html_text, иначе «<» роняет отправку, а отмена слота ошибку глотает."""
    from domain.settings.schema import SETTINGS_SCHEMA

    for key in ("interview_reminder_text", "interview_slot_cancelled_text"):
        assert key in admin_settings.HTML_SETTINGS
        assert "html" in SETTINGS_SCHEMA[key]["prompt"].lower()


def test_render_snapshot_pay(tmp_path):
    _admin_ready(tmp_path)
    text = asyncio.run(admin_settings.render_settings_group_text("pay"))
    rare_text = asyncio.run(admin_settings.render_settings_group_text("pay", rare_only=True))
    kb = asyncio.run(admin_settings.build_settings_group_keyboard("pay"))
    flat = _flat_callback_data(kb)

    expected_keys = [
        "payment_options", "payment_requisites", "payment_requisites_by_lc",
        "payment_deadline", "payment_reminder_first_days", "payment_reminder_second_days",
        "payment_reminder_text", "payment_overdue_text", "penalty_schedule",
        # Phase 17.1 (17.1-02): делегатские экраны платёжного потока — в хвосте группы.
        "payment_option_picker_header_text", "payment_details_template_text",
        "payment_pay_later_text", "payment_pay_later_menu_hint_text",
        "payment_receipt_received_text",
        # 28.10: фразы и подписи экрана оплаты и загрузки чека, вынесенные из кода.
        *_DT.PAY_FIELD_ORDER,
    ]
    expected_labels = [
        "💳 Варианты оплаты", "💰 Реквизиты оплаты", "💳 Реквизиты по ЛК",
        "📅 Дедлайн оплаты",
        "⏰ Первое напоминание об оплате, за сколько дней",
        "⏰ Второе напоминание об оплате, за сколько дней", "⏰ Текст напоминания об оплате", "⌛ Текст «оплата просрочена»",
        "⚠️ Штрафы за отмену",
    ]
    # Phase 17.1 (17.1-02): у новых ключей есть дефолт в реестре -> флаг «по умолчанию»
    # (текст делегату уходит, просто стандартный), а не «— не задано».
    defaulted_labels = [
        "💳 Выбор варианта: заголовок", "💰 Экран оплаты: шаблон",
        "⏭ «Оплачу позже»: ответ", "⏭ «Оплачу позже»: подсказка про меню",
        "✅ Чек получен: подтверждение",
    ]
    # 28.10: у текстов напоминания и «оплата просрочена» дефолт переехал из кода планировщика
    # в реестр — флаг «по умолчанию», место на экране прежнее.
    defaulted_early = {"⏰ Текст напоминания об оплате", "⌛ Текст «оплата просрочена»"}
    for label in expected_labels:
        flag = "по умолчанию" if label in defaulted_early else "— не задано"
        host = _flag_host(label, text, rare_text)
        assert f"{label}: <i>{flag}</i>" in host, f"missing/wrong flag for {label}"
    for label in defaulted_labels:
        host = _flag_host(label, text, rare_text)
        assert f"{label}: <i>по умолчанию</i>" in host, f"missing/wrong flag for {label}"
    _assert_piled_labels(text, expected_labels + defaulted_labels)

    _assert_piled_edits(flat, "pay", expected_keys)
    assert "settings_group_noop" in flat
    assert "admin_menu" in flat  # settings_group:pay больше не строка раздела


def test_render_snapshot_party(tmp_path):
    _admin_ready(tmp_path)
    text = asyncio.run(admin_settings.render_settings_group_text("party"))
    kb = asyncio.run(admin_settings.build_settings_group_keyboard("party"))
    flat = _flat_callback_data(kb)

    # party_closed_text carries a display default (_SETTINGS_DISPLAY_DEFAULTS pre-migration ->
    # registry `default` post-migration, T-06-06) -> «по умолчанию» flag. party_sheet_tab moved
    # to the new "sheets" group screen (quick 260815-3hw) -- no longer rendered here.
    assert "🎉 Текст «вечеринка закрыта»: <i>по умолчанию</i>" in text
    # approve_text__party has no display default -> plain unconfigured flag.
    assert "🎉 После одобрения (Party): <i>— не задано</i>" in text
    # Phase 17.1 (17.1-03, schema-completeness): party_fork_text carries the old
    # DEFAULT_PARTY_FORK_TEXT literal as its registry default -> «по умолчанию».
    assert "🔀 Развилка формата: вопрос: <i>по умолчанию</i>" in text

    # 28.10: подписи трёх кнопок развилки формата — хвост группы.
    expected_keys = ["party_closed_text", "approve_text__party", "party_fork_text", *_DT.PARTY_FIELD_ORDER]
    _assert_piled_edits(flat, "party", expected_keys)
    assert "admin_sec:form" in flat


def test_broadcast_consent_line_without_key_is_rejected():
    """Рассылка берёт только «название|ключ». Обычная фраза с кнопки «добавить пункт»
    не должна сохраняться: иначе список «задан», а кнопки в письме нет."""
    from domain.settings.validation import validate_setting_value

    saved, error = validate_setting_value(
        "consent_broadcast_list", "Согласие на съёмку|photo",
    )
    assert error is None
    assert saved == "Согласие на съёмку|photo"
    saved, error = validate_setting_value(
        "consent_broadcast_list", "Узнал(-а) от друга",
    )
    assert saved is None
    assert error and "Согласие на съёмку|photo" in error
    assert "consent_" not in error


def test_render_snapshot_consent(tmp_path):
    _admin_ready(tmp_path)
    text = asyncio.run(admin_settings.render_settings_group_text("consent"))
    kb = asyncio.run(admin_settings.build_settings_group_keyboard("consent"))
    flat = _flat_callback_data(kb)

    assert "✅ Текст кнопки согласия: <i>— не задано</i>" in text
    assert "📋 Список согласий: <i>— не задано</i>" in text

    # quick 260822: +consent_version / +consent_recollect_text (версионирование согласий)
    expected_keys = [
        "consent_button_text", "consent_list", "consent_broadcast_list",
        "consent_version", "consent_recollect_text",
    ]
    assert "📸 Согласия только для рассылки: <i>— не задано</i>" in text
    _assert_piled_edits(flat, "consent", expected_keys)
    assert "settings_group_noop" in flat
    assert "admin_menu" in flat  # settings_group:consent больше не строка раздела «📝 Анкета»


# ── Phase 6 plan 06-04 (REG-01/REG-02, D-06/D-12): toggle wave — reg_q_* toggles +
# feature-switch enums registered; REG_DEFAULTS becomes a computed re-export; the three
# duplicated reg_q on/off read-sites resolve their default through the registry. The
# 44-key REG_DEFAULTS oracle below is FROZEN (copied verbatim from the pre-migration
# handlers/registration.py:197-241 literal) so this test file is independent of the
# migrated derivation — it is the byte-for-byte parity oracle (T-06-12/T-06-13).

_FROZEN_REG_DEFAULTS_ORACLE = {
    "reg_q_age": "on",
    "reg_q_vk": "on",
    "reg_q_email": "off",
    "reg_q_phone": "off",
    "reg_q_city": "off",
    "reg_q_source": "on",
    "reg_q_lc": "off",
    "reg_q_position": "off",
    "reg_q_education": "on",
    "reg_q_university": "on",
    "reg_q_course": "on",
    "reg_q_study_field": "on",
    "reg_q_specialty": "off",
    "reg_q_work": "on",
    "reg_q_work_sphere": "on",
    "reg_q_skills": "on",
    "reg_q_expectations": "on",
    "reg_q_attendance": "off",
    "reg_q_informal_day": "off",
    "reg_q_comments": "off",
    "reg_q_department": "off",
    "reg_q_aiesec_role": "off",
    "reg_q_certificate": "off",
    "reg_q_alumni_status": "off",
    "reg_q_english": "off",
    "reg_q_allergies": "off",
    "reg_q_food": "off",
    "reg_q_arrival": "off",
    "reg_q_housing": "off",
    "reg_q_bed_sharing": "off",
    "reg_q_bed_partner": "off",
    "reg_q_transport": "off",
    "reg_q_payment_date": "off",
    "reg_q_cc_shop": "off",
    "reg_q_exp_organizers": "off",
    "reg_q_exp_content": "off",
    "reg_q_volunteer": "off",
    "reg_q_arrival_date": "off",
    "reg_q_birth_date": "off",
    "reg_q_goal": "off",
    "reg_q_formats": "off",
    "reg_q_ambassador": "off",
    "reg_q_resume": "off",
    # Phase 28 (28-01, SU-01/SU-04, СкиллАп 5): восемь новых тумблеров, default OFF (D-06) —
    # оракул расширен добавлением, ни одна из прежних 43 строк не тронута.
    "reg_q_stack": "off",
    "reg_q_experience": "off",
    "reg_q_readiness": "off",
    "reg_q_resume_link": "off",
    "reg_q_mini_projects": "off",
    "reg_q_mini_portfolio": "off",
    "reg_q_mini_direction": "off",
    "reg_q_case_optin": "off",
    # 64-03: пять вопросов активности, default OFF. Прежние строки не тронуты.
    "reg_q_activity_org": "off",
    "reg_q_activity_forums": "off",
    "reg_q_activity_count": "off",
    "reg_q_activity_chat": "off",
    "reg_q_activity_break": "off",
}
# Quick 260921 (fix, найден при исполнении фазы 31): `reg_scoring_enabled`/`reject_rules_enabled`
# больше НЕ входят в этот оракул — были ошибочно добавлены сюда фазами 28/31 (28-07/31-03) как
# «REG_DEFAULTS их тоже подхватывает», но они не парный шаг REG_FLOW, а модуль-рубильники
# (group "apps"); пресет типа события выключал их молча вместе с вопросами анкеты — см.
# `reg_engine.MODULE_SWITCH_TOGGLES`. Их дефолт "off" не изменился, просто больше не читается
# через REG_DEFAULTS-фолбэк — см. `tests/test_preset_does_not_touch_module_switches_260921.py`.

# NOTE (deviation, Rule 1): 06-04-PLAN.md's interfaces table labels this a "44-key" oracle,
# but handlers/registration.py:197-241's actual REG_DEFAULTS literal has 43 keys (verified by
# direct count of the source dict) — the plan's count label was off-by-one. This assertion
# pins the VERIFIED source count (43), not the plan's stated count, per the "byte-for-byte
# matches registration.py:197-241 exactly" acceptance criterion (source is the ground truth).
# Phase 28 (28-01): +8 новых reg_q_* ключей (default "off") — 43 + 8 = 51.
# 64-03: +5 вопросов активности (default "off") — 51 + 5 = 56.
# Quick 260921: reg_scoring_enabled/reject_rules_enabled removed (see comment above) — count
# stays 51, not 53 (28-07/31-03 wrongly bumped it to 52/53).
assert len(_FROZEN_REG_DEFAULTS_ORACLE) == 56  # sanity — must match the live table (source-verified)

# Feature-switch (enum) defaults verified byte-for-byte from the live call sites
# (06-04-PLAN.md interfaces table) — DO NOT guess, DO NOT edit without re-checking the
# call sites (admin.py/registration.py/payment.py/scheduler.py).
_FROZEN_ENUM_DEFAULTS_ORACLE = {
    "party_enabled": "off",
    "party_fork_question": "off",
    "reg_bonus_enabled": "off",
    "payment_enabled": "off",
    "consent_enabled": "off",
    "payment_reminders_enabled": "on",
    "edu_conditional": "on",
    "reg_show_progress": "off",
    "reg_university_mode": "text",
    "registration_mode": "short",
    "pending_notify_mode": "batched",
    "full_approval": "manual",
    "short_approval": "auto",
    "party_approval": "manual",
}


def test_toggle_parse_equivalence_all_keys():
    for key, default in _FROZEN_REG_DEFAULTS_ORACLE.items():
        for raw in [None, "on", "off", "", "garbage"]:
            expected = (raw == "on") if raw is not None else (default == "on")
            assert _parse_setting(key, raw) == expected, f"mismatch for {key} raw={raw!r}"


def test_reg_defaults_parity():
    from handlers.reg.reg_schema import REG_DEFAULTS

    assert REG_DEFAULTS == _FROZEN_REG_DEFAULTS_ORACLE


def test_toggle_keys_coverage():
    # Quick 260921 (fix): the old blanket "every toggle key must be in REG_DEFAULTS" assertion
    # WAS the bug — it forced reg_scoring_enabled/reject_rules_enabled (module switches, group
    # "apps") into the set every event-type preset sweeps and force-writes "off" to whatever
    # it doesn't mention. See reg_engine.MODULE_SWITCH_TOGGLES for the explicit allowlist that
    # replaces this blanket rule.
    from handlers.reg.reg_schema import REG_DEFAULTS
    from domain.regform.engine import MODULE_SWITCH_TOGGLES

    toggle_keys_in_schema = {k for k, v in SETTINGS_SCHEMA.items() if v["type"] == "toggle"}
    assert set(REG_DEFAULTS.keys()) <= toggle_keys_in_schema, (
        "every REG_DEFAULTS key must exist in SETTINGS_SCHEMA with type toggle"
    )
    assert not (set(REG_DEFAULTS.keys()) & MODULE_SWITCH_TOGGLES), (
        "REG_DEFAULTS must never contain a module-switch toggle — presets sweep every "
        "REG_DEFAULTS key and would force it off"
    )
    non_question_toggles = toggle_keys_in_schema - set(REG_DEFAULTS.keys())
    assert non_question_toggles == MODULE_SWITCH_TOGGLES, (
        "новый тумблер модуля: либо сделайте его enum on/off, как payment_enabled, либо "
        "добавьте в MODULE_SWITCH_TOGGLES — иначе пресет анкеты будет молча его выключать"
    )


def test_enum_feature_switch_defaults():
    for key, default in _FROZEN_ENUM_DEFAULTS_ORACLE.items():
        assert key in SETTINGS_SCHEMA, f"{key} missing from SETTINGS_SCHEMA"
        entry = SETTINGS_SCHEMA[key]
        assert entry["type"] == "enum", f"{key} type {entry['type']!r} != 'enum'"
        assert entry["default"] == default, f"{key} default {entry['default']!r} != {default!r}"

        # `or`-idiom byte-for-byte (D-15): both None and "" resolve to default; a real
        # value passes through unchanged.
        assert _parse_setting(key, "") == default
        assert _parse_setting(key, None) == default
        assert _parse_setting(key, "on") == "on"


# ── Phase 6 plan 06-05 (REG-02, D-12, T-06-19/T-06-20): admin feature-switch READ-SITE
# regression net. Captures the CURRENT (pre-migration) render_settings_text +
# build_settings_keyboard output byte-for-byte, over both the all-default (fresh DB) case
# and a mixed/non-default case, so Task 2's get_setting_typed read-migration cannot drift
# the landing text or the bespoke toggle-button callback_data/text. These tests PASS
# against the pre-migration code (regression lock, not RED-first) and MUST still pass,
# unchanged, after Task 2.

def test_settings_landing_text_snapshot(tmp_path):
    _admin_ready(tmp_path)

    # ── all-default case (fresh DB, every feature-switch unset) ──
    text = asyncio.run(admin_settings.render_settings_text())

    assert "📝 Форма регистрации: <b>⚡ Краткая</b>" in text
    assert "🎁 Бонус за регистрацию: <b>❌ Выкл</b>" in text
    assert "✅ Модерация полной формы: <b>👮 Ручная</b>" in text
    assert "✅ Модерация краткой формы: <b>⚡ Авто</b>" in text
    assert "🔔 О новых заявках: <b>🕒 Сводкой по таймеру</b>" in text
    assert "💳 Модуль оплаты: <b>❌ Выкл</b>" in text
    assert "📋 Модуль согласий: <b>❌ Выкл</b>" in text
    assert "⏰ Автонапоминания об оплате: <b>✅ Вкл</b>" in text
    assert "🎉 Трек вечеринки: <b>❌ Выкл</b>" in text
    assert "🔀 Вопрос-развилка формата: <b>❌ Выкл</b>" in text
    assert "✅ Модерация вечеринки: <b>👮 Ручная</b>" in text
    assert "🎯 Предотбор по таблице: <b>❌ Выкл</b>" in text
    assert "📋 Сводка о заявках в ожидании: <b>✅ Вкл</b>" in text
    assert "⏰ Догонялка брошенных анкет: <b>✅ Вкл</b>" in text

    # ── mixed/non-default case: party_enabled="on", full_approval="auto" flips two lines ──
    asyncio.run(db.set_setting("party_enabled", "on"))
    asyncio.run(db.set_setting("full_approval", "auto"))
    text2 = asyncio.run(admin_settings.render_settings_text())

    assert "🎉 Трек вечеринки: <b>✅ Вкл</b>" in text2
    assert "✅ Модерация полной формы: <b>⚡ Авто</b>" in text2
    # Untouched lines stay at their default rendering.
    assert "✅ Модерация краткой формы: <b>⚡ Авто</b>" in text2


def test_settings_toggle_button_snapshot(tmp_path):
    _admin_ready(tmp_path)

    # ── all-default case: exact button texts + callback_data, in position order ──
    kb = asyncio.run(admin_settings.build_settings_keyboard())
    flat_buttons = [btn for row in kb.inline_keyboard for btn in row]
    texts = [btn.text for btn in flat_buttons]
    cbs = [btn.callback_data for btn in flat_buttons]

    expected_default = [
        ("📝 Регистрация: ⚡ Краткая → 📋 Полная", "settings_toggle_reg"),
        ("🎁 Бонус: ❌ Выкл → ✅ Вкл", "settings_toggle_bonus"),
        ("✅ Полная форма: 👮 Ручная → ⚡ Авто", "settings_toggle_full_approval"),
        ("✅ Краткая форма: ⚡ Авто → 👮 Ручная", "settings_toggle_short_approval"),
        ("🔔 О новых заявках: 🕒 Сводкой по таймеру → 📨 О каждой", "settings_toggle_notify"),
        ("💳 Оплата: ❌ Выкл → ✅ Вкл", "toggle_payment_enabled"),
        ("⏰ Автонапоминания оплаты: ✅ Вкл → ❌ Выкл", "toggle_payment_reminders"),
        ("📋 Согласия: ❌ Выкл → ✅ Вкл", "toggle_consent_enabled"),
        ("🧾 PDF согласий", "admin_consent_pdfs"),
        ("🏫 ВУЗ: свободный ввод → выбор из списка", "toggle_uni_mode"),
        ("🎓 ВУЗ/курс только у студентов: ✅ Вкл → ❌ Выкл", "toggle_edu_conditional"),
        ("🔢 Нумерация вопросов: ❌ Выкл → ✅ Вкл", "toggle_show_progress"),
        ("🎉 Трек вечеринки: ❌ Выкл → ✅ Вкл", "toggle_party_enabled"),
        ("🔀 Вопрос-развилка формата: ❌ Выкл → ✅ Вкл", "toggle_party_fork_question"),
        ("✅ Модерация вечеринки: 👮 Ручная → ⚡ Авто", "settings_toggle_party_approval"),
        ("🎯 Предотбор по таблице: ❌ Выкл → ✅ Вкл", "toggle_preselect_enabled"),
        ("📋 Сводка о заявках: ✅ Вкл → ❌ Выкл", "toggle_pending_reminder"),
        ("⏰ Догонялка анкет: ✅ Вкл → ❌ Выкл", "toggle_nudge_enabled"),
        ("🎛 Тип события (пресет)", "admin_event_preset"),
        ("📋 Вопросы регистрации", "admin_reg_questions"),
        ("✏️ Тексты вопросов", "admin_reg_prompts"),
        ("🔘 Кнопки меню", "admin_menu_buttons"),
    ]
    for i, (expected_text, expected_cb) in enumerate(expected_default):
        assert texts[i] == expected_text, f"button {i} text drifted: {texts[i]!r} != {expected_text!r}"
        assert cbs[i] == expected_cb, f"button {i} callback_data drifted: {cbs[i]!r} != {expected_cb!r}"

    # ── mixed case: party_enabled="on", payment_enabled="on", pending_notify_mode="instant" ──
    asyncio.run(db.set_setting("party_enabled", "on"))
    asyncio.run(db.set_setting("payment_enabled", "on"))
    asyncio.run(db.set_setting("pending_notify_mode", "instant"))
    kb2 = asyncio.run(admin_settings.build_settings_keyboard())
    flat_buttons2 = [btn for row in kb2.inline_keyboard for btn in row]
    texts2 = [btn.text for btn in flat_buttons2]
    cbs2 = [btn.callback_data for btn in flat_buttons2]

    assert texts2[4] == "🔔 О новых заявках: 📨 О каждой → 🕒 Сводкой по таймеру"
    assert cbs2[4] == "settings_toggle_notify"
    assert texts2[5] == "💳 Оплата: ✅ Вкл → ❌ Выкл"
    assert cbs2[5] == "toggle_payment_enabled"
    assert texts2[12] == "🎉 Трек вечеринки: ✅ Вкл → ❌ Выкл"
    assert cbs2[12] == "toggle_party_enabled"
    # Untouched buttons keep their default text/position.
    assert texts2[0] == expected_default[0][0]
    assert cbs2[0] == "settings_toggle_reg"


def test_toggle_preselect_enabled_flips_and_rerenders_landing(tmp_path):
    """Quick 260819: «🎯 Предотбор по таблице» — кнопка-переключатель на лендинге настроек.
    Тап переключает preselect_enabled off -> on -> off (дефолт из реестра = off), перерисовывает
    текст и клавиатуру лендинга, и тап защищён capability `settings`."""
    _admin_ready(tmp_path)
    assert required_capability(callback_data="toggle_preselect_enabled") == "settings"

    cb = FakeCallback("toggle_preselect_enabled")
    asyncio.run(admin_settings.toggle_preselect_enabled(cb))
    assert asyncio.run(db.get_setting("preselect_enabled")) == "on"
    assert cb.message.edit_calls == 1
    # Phase 20 (20-04): перерисовывается РАЗДЕЛ-владелец тумблера («📋 Заявки»), а не
    # исчезнувший плоский лендинг — новое состояние видно в подписи самой кнопки.
    assert "<b>📋 Заявки</b>" in cb.message.text
    assert "🎯 Предотбор по таблице: ✅ Вкл → ❌ Выкл" in [b.text for r in cb.message.markup.inline_keyboard for b in r]
    assert cb.answers and cb.answers[0][0] == "🎯 Предотбор по таблице: ✅ Вкл"

    cb2 = FakeCallback("toggle_preselect_enabled")
    asyncio.run(admin_settings.toggle_preselect_enabled(cb2))
    assert asyncio.run(db.get_setting("preselect_enabled")) == "off"
    assert "🎯 Предотбор по таблице: ❌ Выкл → ✅ Вкл" in [b.text for r in cb2.message.markup.inline_keyboard for b in r]


def test_scheduler_and_reminder_keys_declared_with_code_defaults(tmp_path):
    """Quick 260819: ключи services/scheduler.py / services/comms/reminders.py объявлены в реестре,
    дефолты байт-в-байт равны прежним литералам кода (`_int_or_default(..., N)`,
    `!= "off"`, DEFAULT_NUDGE_TEXT), генерический UI рендерит int/text как у соседей, а
    on/off — тумблеры на лендинге (дефолт ON: тап выключает)."""
    from services import scheduler as sched
    _admin_ready(tmp_path)
    expected = {
        "nudge_after_minutes": ("int", "reg", 120),
        "nudge_text": ("text", "reg", sched.DEFAULT_NUDGE_TEXT),
        "nudge_scan_minutes": ("int", "system", 15),
        "allowlist_refresh_minutes": ("int", "system", 60),
        "incomplete_sync_hours": ("int", "system", 2),
        "nudge_enabled": ("enum", "toggles", "on"),
        "pending_reminder_enabled": ("enum", "toggles", "on"),
    }
    for key, (typ, group, default) in expected.items():
        entry = SETTINGS_SCHEMA[key]
        assert (entry["type"], entry["group"], entry["default"]) == (typ, group, default), key
        assert _parse_setting(key, None) == default
        if typ != "text":  # text-ветка -- passthrough ("" остаётся ""), как у соседей
            assert _parse_setting(key, "") == default
    # int-ветка generic-парсера: мусор -> дефолт (та же терпимость, что _int_or_default)
    assert _parse_setting("nudge_scan_minutes", "abc") == 15
    assert _parse_setting("incomplete_sync_hours", "3") == 3
    assert sched._int_or_default("abc", 15) == 15
    # группы: system рендерит три новых int-поля, reg -- два поля догонялки
    # Квик 260911-mx6: два ключа сеялки — новый хвост _SYSTEM_FIELD_ORDER.
    # Квик 260914-rgr (D-11): chat_refresh_minutes — новый хвост _SYSTEM_FIELD_ORDER.
    # Квик 260916: daily_digest_time — новый хвост _SYSTEM_FIELD_ORDER.
    # Форум-ночь п.7 («❗ Важное»): +1 хвост -- important_broadcast_label, срез расширен до 9.
    # 28.10 (готовность к форуму): +2 хвоста -- ready_remind_enabled/ready_remind_days, срез 11.
    assert admin_settings._settings_group_keys("system")[-11:] == [
        "nudge_scan_minutes", "allowlist_refresh_minutes", "incomplete_sync_hours",
        "resume_retry_minutes", "uat_seed_enabled", "uat_seed_testers", "chat_refresh_minutes",
        "daily_digest_time", "important_broadcast_label",
        "ready_remind_enabled", "ready_remind_days"]
    # Phase 20 (20-01): поля догонялки переехали из «📝 Регистрация» в «📋 Заявки» вместе
    # с остальными послеподачными текстами — сама пара ключей и её порядок не менялись.
    # Phase 23-01 (APP-TINDER-01, D-05): reject_reason_templates добавлен хвостом _APPS_FIELD_ORDER.
    # Quick 260904-dq1: три ключа «🌙 Тихие часы» — новый хвост _APPS_FIELD_ORDER.
    # Квик 260911-w2m: reg_edit_closed_text — новый хвост _APPS_FIELD_ORDER.
    # Квик 260916: reg_submit_digest_minutes — новый хвост _APPS_FIELD_ORDER.
    # Квик 260922-wrg: reg_resubmit_closed_text — встал СРАЗУ ПОСЛЕ reg_edit_closed_text.
    # Квик 260923 (форум-чекин): метка события + подпись/текст «выключен» — новый хвост
    # _APPS_FIELD_ORDER.
    # Форум-ночь п.6 (D-25, идея №14): checkin_not_arrived_text — новый хвост _APPS_FIELD_ORDER.
    # Форум-ночь (ночная приёмка, задача 3): checkin_qr_broadcast_text и
    # checkin_volunteer_guide_text дописаны в бот — были в реестре, но правились только в
    # Mini App; хвост _APPS_FIELD_ORDER удлинился на два ключа.
    # Форум-ночь (идеи №3/№4 бэклога чек-ина): forum_welcome_text и checked_in_status_text —
    # новый хвост _APPS_FIELD_ORDER, ещё два ключа.
    # Идея №23 бэклога чек-ина (опрос неявившихся): вопрос, пять подписей кнопок, подсказка
    # после «Другое», ответ-подтверждение — новый хвост _APPS_FIELD_ORDER, восемь ключей.
    # Идея №20 бэклога чек-ина (бюро находок): lost_found_post_text — новый хвост
    # _APPS_FIELD_ORDER, ещё один ключ.
    # Phase 33 (delegate-card admin actions): city_move_delegate_notice_text — новый хвост
    # _APPS_FIELD_ORDER, ещё один ключ; следом три сообщения делегату с карточки /find
    # (возврат в ожидание / разрешение повторной подачи / разрешение правки после решения) —
    # срез расширен до 28; задача 1 (сброс зависшей анкеты) добавляет ещё один ключ — срез
    # расширен до 29. 01.10: checkin_qr_morning_text сразу после checkin_qr_broadcast_text —
    # срез расширен до 31.
    # 10.10: +4 ключа QR/«Не пришёл» внутри среза — срез расширен до 35.
    # 10.10: хвост — подписи кнопок фоновых сообщений (BACKGROUND_BUTTON_FIELD_ORDER), срез
    # прежних ключей сдвинут на их число.
    # 28.10: самый хвост — фразы делегату, вынесенные из кода (delegate_text_fields.APPS_FIELD_ORDER).
    _bg = len(BACKGROUND_BUTTON_FIELD_ORDER)
    _dt = len(_DT.APPS_FIELD_ORDER)
    assert admin_settings._settings_group_keys("apps")[-_dt:] == _DT.APPS_FIELD_ORDER
    _apps = admin_settings._settings_group_keys("apps")[:-_dt]
    assert _apps[-_bg:] == BACKGROUND_BUTTON_FIELD_ORDER
    assert _apps[-37 - _bg:-_bg] == [
        "quiet_hours_start", "quiet_hours_end", "quiet_hours_manager_notice_text",
        "reg_edit_closed_text", "reg_resubmit_closed_text", "reg_submit_notify_format", "reg_submit_digest_minutes",
        "checkin_event_tag", "checkin_qr_caption_text", "checkin_qr_confirm_receipt_text",
        "checkin_qr_disabled_text",
        "checkin_qr_broadcast_text", "checkin_qr_morning_text", "checkin_not_arrived_text",
        "checkin_not_arrived_show_qr_hint_text", "checkin_not_arrived_coming_ack_text",
        "checkin_not_arrived_cant_ack_text",
        "checkin_volunteer_guide_text",
        "forum_welcome_text", "checkin_message_text", "checked_in_status_text",
        "forum_noshow_poll_question_text",
        "forum_noshow_poll_option_changed_mind_text", "forum_noshow_poll_option_study_work_text",
        "forum_noshow_poll_option_far_text", "forum_noshow_poll_option_forgot_text",
        "forum_noshow_poll_option_other_text",
        "forum_noshow_poll_other_prompt_text", "forum_noshow_poll_thanks_text",
        "lost_found_post_text",
        # Трек «региональные форумы → Москва»: текст предложения переноса — новый хвост.
        "regional_noshow_offer_text",
        "city_move_delegate_notice_text",
        # Phase 33 (delegate-card admin actions): три сообщения делегату с карточки /find —
        # новый хвост _APPS_FIELD_ORDER.
        "revert_pending_notify_text", "resubmit_granted_notify_text", "edit_granted_notify_text",
        # Phase 33 (delegate-card admin actions, задача 1): текст делегату при сбросе
        # зависшей анкеты — новый хвост _APPS_FIELD_ORDER.
        "reg_reset_notify_text",
        # Идея №29 бэклога чек-ина («Твой Юлид в цифрах»): подпись к фото карточки-итога —
        # новый хвост _APPS_FIELD_ORDER.
        "forum_stats_card_caption_text"]
    text = asyncio.run(admin_settings.render_settings_group_text("system"))
    # int без значения в БД -- «— не задано» (как proxy_*: parse-дефолт не display-дефолт)
    assert "⏱ Догонялка: как часто проверять: <i>— не задано</i>" in text
    kb = asyncio.run(admin_settings.build_settings_group_keyboard("system"))
    assert "settings_edit:incomplete_sync_hours" in _flat_callback_data(kb)
    # тумблеры: дефолт ON -> первый тап выключает; чтение консьюмеров (`!= "off"`) не меняется
    from services.comms import reminders
    cb = FakeCallback("toggle_pending_reminder")
    asyncio.run(admin_settings.toggle_pending_reminder(cb))
    assert asyncio.run(db.get_setting("pending_reminder_enabled")) == "off"
    assert reminders._reminder_enabled(asyncio.run(db.get_setting("pending_reminder_enabled"))) is False
    cb2 = FakeCallback("toggle_nudge_enabled")
    asyncio.run(admin_settings.toggle_nudge_enabled(cb2))
    assert asyncio.run(db.get_setting("nudge_enabled")) == "off"
    assert sched._nudge_enabled(asyncio.run(db.get_setting("nudge_enabled"))) is False
    assert required_capability(callback_data="toggle_pending_reminder") == "settings"
    assert required_capability(callback_data="toggle_nudge_enabled") == "settings"


def test_full_registry_coverage():
    """D-17/WARNING-2: iterate ALL SETTINGS_SCHEMA entries unconditionally — the
    catch-all coverage gate across every type (text/int/list/multi/date/enum/toggle/photo/
    file), not just the migrated-so-far groups."""
    # Phase 31 (31-03, D-30): "date_only" — дата без времени (форма отдельная от "date").
    allowed_types = {
        "toggle", "int", "list", "multi", "date", "date_only", "text", "enum", "photo", "file",
    }
    seen_keys = set()

    for key, entry in SETTINGS_SCHEMA.items():
        assert isinstance(entry["group"], str) and entry["group"], f"{key} has empty group"
        assert entry["type"] in allowed_types, f"{key} has unknown type {entry['type']!r}"
        assert key not in seen_keys, f"{key} duplicated in registry"
        seen_keys.add(key)
        _parse_setting(key, entry["default"])  # must not raise


# ── Phase 6 plan 07 (final coverage sweep): close the 06-05/06-06-flagged raw-idiom
# boundary -- render_settings_text's own registration_mode read (:466) and the three
# generic multi-key toggle helpers (_toggle_approval_setting :716, _toggle_module_setting
# :748, _toggle_value_setting :793) must resolve their current-value read through
# get_setting_typed instead of `get_setting(key) or default`. ────────────────────────────

def test_toggle_current_value_equiv_across_generic_helpers(tmp_path):
    """Value-equivalence: driving each public toggle handler across raw DB inputs
    (None/empty/each enum option) must produce the exact same NEW value the pre-migration
    `get_setting(key) or default` idiom would have flipped to. Established as PASS-first
    (byte-for-byte preserving swap of the read primitive only -- get_setting_typed's enum
    branch `raw if raw else default` is mathematically identical to `raw or default`),
    matching the 06-05 precedent for this class of migration."""
    _admin_ready(tmp_path)

    async def go():
        cases = [
            # (handler, key, raw_values, flip_fn(current) -> expected_new_val)
            # Квик 260913-16o: full/short/party_approval исключены отсюда — переход в "auto"
            # теперь идёт через экран подтверждения и не пишет сразу, см. отдельный цикл
            # ниже (test_approval_manual_to_auto_needs_confirm_gate_not_immediate_write).
            (admin_settings.toggle_payment_enabled, "payment_enabled", [None, "", "on", "off"],
             lambda cur: "off" if cur == "on" else "on"),
            (admin_settings.toggle_consent_enabled, "consent_enabled", [None, "", "on", "off"],
             lambda cur: "off" if cur == "on" else "on"),
            (admin_settings.toggle_party_enabled, "party_enabled", [None, "", "on", "off"],
             lambda cur: "off" if cur == "on" else "on"),
            (admin_settings.toggle_party_fork_question, "party_fork_question", [None, "", "on", "off"],
             lambda cur: "off" if cur == "on" else "on"),
            (admin_settings.toggle_preselect_enabled, "preselect_enabled", [None, "", "on", "off"],
             lambda cur: "off" if cur == "on" else "on"),
            (admin_settings.toggle_pending_reminder, "pending_reminder_enabled", [None, "", "on", "off"],
             lambda cur: "off" if cur == "on" else "on"),
            (admin_settings.toggle_nudge_enabled, "nudge_enabled", [None, "", "on", "off"],
             lambda cur: "off" if cur == "on" else "on"),
            (admin_settings.toggle_payment_reminders, "payment_reminders_enabled", [None, "", "on", "off"],
             lambda cur: "off" if cur == "on" else "on"),
            (admin_settings.toggle_uni_mode, "reg_university_mode", [None, "", "text", "list"],
             lambda cur: "text" if cur == "list" else "list"),
            (admin_settings.toggle_edu_conditional, "edu_conditional", [None, "", "on", "off"],
             lambda cur: "off" if cur == "on" else "on"),
            (admin_settings.toggle_show_progress, "reg_show_progress", [None, "", "on", "off"],
             lambda cur: "off" if cur == "on" else "on"),
        ]
        for handler, key, raw_values, flip_fn in cases:
            default = SETTINGS_SCHEMA[key]["default"]
            for raw in raw_values:
                await db.delete_setting(key)
                if raw is not None:
                    await db.set_setting(key, raw)
                cb = FakeCallback("noop")
                await handler(cb)
                new_val = await db.get_setting(key)
                current_oracle = raw or default  # pre-migration idiom: get_setting(key) or default
                expected_new = flip_fn(current_oracle)
                assert new_val == expected_new, (
                    f"{key}: raw={raw!r} -> new_val={new_val!r}, expected {expected_new!r}"
                )
    asyncio.run(go())

    # Render's own registration_mode read (:466) must also be byte-equivalent.
    async def go_render():
        for raw in [None, "", "full", "short"]:
            await db.delete_setting("registration_mode")
            if raw is not None:
                await db.set_setting("registration_mode", raw)
            text = await admin_settings.render_settings_text()
            oracle_mode = raw or "short"
            expected_label = "📋 Полная" if oracle_mode == "full" else "⚡ Краткая"
            assert f"📝 Форма регистрации: <b>{expected_label}</b>" in text, (
                f"render_settings_text registration_mode label mismatch for raw={raw!r}"
            )
    asyncio.run(go_render())


def test_approval_manual_to_auto_needs_confirm_gate_not_immediate_write(tmp_path):
    """Квик 260913-16o: `full_approval`/`short_approval`/`party_approval` больше не пишутся
    немедленно, когда результат переключения — "auto" (инцидент 06.09: 38 заявок одобрились
    молча, установить автора было нечем). Переход в "manual" остаётся мгновенным, как раньше
    (см. urezanный список `cases` выше в этом файле)."""
    _admin_ready(tmp_path)

    async def go():
        approval_cases = [
            (admin_settings.toggle_full_approval, "full_approval"),
            (admin_settings.toggle_short_approval, "short_approval"),
            (admin_settings.toggle_party_approval, "party_approval"),
        ]
        for handler, key in approval_cases:
            default = SETTINGS_SCHEMA[key]["default"]
            for raw in [None, "", "manual", "auto"]:
                await db.delete_setting(key)
                if raw is not None:
                    await db.set_setting(key, raw)
                cb = FakeCallback("noop")
                await handler(cb)
                new_val = await db.get_setting(key)
                current_oracle = raw or default
                if current_oracle == "manual":
                    # -> auto: экран подтверждения, ничего не записано.
                    assert new_val == raw, (
                        f"{key}: raw={raw!r} — переход в auto обязан ждать подтверждения, "
                        f"а не писать сразу (got {new_val!r})"
                    )
                else:
                    # -> manual: как раньше, пишет сразу, без подтверждения.
                    assert new_val == "manual", (
                        f"{key}: raw={raw!r} -> new_val={new_val!r}, ожидали 'manual'"
                    )
    asyncio.run(go())


def test_generic_toggle_helpers_wired_to_registry():
    """Wiring gate (RED before the migration, GREEN after): render_settings_text's own
    registration_mode read plus the three generic toggle helpers must call
    get_setting_typed -- not the raw get_setting(key) or default idiom -- for their
    current-value read. Source-inspection (inspect.getsource), matching the established
    pattern for reads embedded in shared/parameterized functions (06-06 precedent)."""
    import inspect

    render_src = inspect.getsource(admin_settings.render_settings_text)
    assert 'get_setting_typed("registration_mode")' in render_src, (
        "render_settings_text's own registration_mode read is not wired to get_setting_typed"
    )

    appr_src = inspect.getsource(admin_settings._toggle_approval_setting)
    assert "get_setting_typed(key)" in appr_src, (
        "_toggle_approval_setting is not wired to get_setting_typed"
    )

    mod_src = inspect.getsource(admin_settings._toggle_module_setting)
    assert "get_setting_typed(key)" in mod_src, (
        "_toggle_module_setting is not wired to get_setting_typed"
    )

    val_src = inspect.getsource(admin_settings._toggle_value_setting)
    assert "get_setting_typed(key)" in val_src, (
        "_toggle_value_setting is not wired to get_setting_typed"
    )
