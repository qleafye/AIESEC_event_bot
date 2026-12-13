"""Phase 20 (20-01, ADMIN-IA-01..04) — сторож разделов админки по пути делегата.

Семь сюжетов:
  (1) покрытие «до/после» — ни одна кнопка, достижимая с корня или с экрана настроек до
      фазы 20, не пропала при переезде в разделы;
  (2) каждая кнопка живёт ровно в ОДНОМ разделе (иначе менеджер найдёт одну настройку в
      двух местах и не поймёт, какая «настоящая»);
  (3) видимость по правам — раздел рендерится тогда и только тогда, когда в нём есть хотя
      бы одна доступная строка;
  (4) экран раздела: шапка города, «← Назад» в корень, отсутствие тупиков;
  (5) корень /admin — только разделы, и «Назад» с каждого экрана ведёт в его раздел (20-03);
  (6) после действия менеджера (тумблер, правка значения, приём медиа, отмена, выход) экран
      возврата — тот, с которого действовали, а не исчезнувший плоский лендинг (20-04);
  (7) доки и встроенная справка не разъезжаются с раскладкой: путь к каждому пункту первой
      настройки события — не глубже трёх нажатий от /admin, а «где менять» в справке бота и
      подписи разделов в шпаргалке взяты из реестра, а не написаны от руки (20-05).

pytest-asyncio в этом окружении нет — каждый async-вызов через asyncio.run(), config.DB_PATH
смотрит в tmp_path (конвенция проекта, conftest.py нет).
"""
from tests._delegate_preview import confirm_delegate_preview
from tests._paths import REPO_ROOT
import asyncio
import re
from pathlib import Path

import pytest

from config import config
from database import db
import domain.cities as cities
from handlers.regform import admin_reg_config as regcfg
from handlers.regform import admin_reg_percity as regpercity  # module-size split: questions/prompts screens
from handlers.access import admin_roles as roles
from handlers.settings import admin_sections as sec
from handlers.settings import admin_settings as st
from handlers.sheets import admin_sheets  # module-size split: rebuild/sync moved out of admin_settings.py
from handlers.access.admin_caps import role_caps_key
from tests.test_roles_phase8 import (
    ADMIN_ID,
    MANAGER_ID,
    STRANGER_ID,
    _flat_callback_data,
    _roles_ready,
)


# ── Fake-объекты (в проекте нет pytest-asyncio и нет aiogram-моков) ────────────────────────

class FakeUser:
    def __init__(self, uid):
        self.id = uid


class FakeMessage:
    def __init__(self):
        self.text = None
        self.markup = None
        self.edit_calls = 0
        self.sent: list[tuple] = []

    async def edit_text(self, text, parse_mode=None, reply_markup=None):
        self.text = text
        self.markup = reply_markup
        self.edit_calls += 1

    async def answer(self, text=None, parse_mode=None, reply_markup=None, **kwargs):
        # Тумблеры-модули дёргают напоминание о целях согласий через callback.message.answer.
        self.sent.append((text, reply_markup))


class FakeCallback:
    def __init__(self, data, user_id=ADMIN_ID):
        self.data = data
        self.from_user = FakeUser(user_id)
        self.message = FakeMessage()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


def _enable_cities():
    asyncio.run(db.set_setting("event_city_enabled", "on"))


def _only_caps(role: str, caps: str):
    """Сузить набор прав роли до перечисленных (role_caps_* хранится построчно)."""
    asyncio.run(db.set_setting(role_caps_key(role), caps))


# ══════════════════════════════════════════════════════════════════════════════════════════
# (1) Покрытие «до/после» (ADMIN-IA-02)
# ══════════════════════════════════════════════════════════════════════════════════════════

# Множество точек входа, достижимых с корня /admin и с экрана настроек ДО фазы 20.
# ЛИТЕРАЛЫ, а не вычисление из кода: сторож, который собирает «до» из того же источника,
# что и «после», самообнуляется — он всегда зелёный и ничего не стережёт.
#
# `admin_settings` и `settings_back` в это множество НЕ входят: это навигация СТАРОГО
# лендинга настроек, а не кнопка-функция. Её судьба (корень настроек остаётся живым
# callback'ом, на него ссылаются десятки «← Назад») — предмет отдельного теста обратной
# совместимости в плане 20-03, а не этого покрытия.
FROZEN_BEFORE = frozenset({
    # 21 строка _ADMIN_MENU_ROWS (22-я — сам admin_settings, см. комментарий выше)
    # quick 260904: экран залипших поглощён журналом, callback жив как алиас —
    # "admin_stuck_questions" убран отсюда, "admin_questions" добавлен.
    "admin_stats", "admin_monthly_stats", "admin_source_stats",
    "admin_export_csv", "admin_export_incomplete",
    "admin_applications", "admin_receipts", "admin_questions",
    "admin_broadcast", "admin_polls",
    "admin_sync_sheet", "admin_rebuild_sheet", "admin_dedupe_sheet",
    "admin_settings_guide", "admin_cities",
    "admin_game_tasks", "admin_game_review", "admin_coins_manual",
    "admin_coins_journal", "admin_game_sync_sheet", "admin_game_stats",
    # строки лендинга настроек: тумблеры…
    "settings_toggle_reg", "settings_regmode_reset", "settings_toggle_bonus",
    "settings_toggle_full_approval", "settings_toggle_short_approval",
    "settings_toggle_notify", "toggle_payment_enabled", "toggle_payment_reminders",
    "toggle_consent_enabled", "toggle_uni_mode", "toggle_edu_conditional",
    "toggle_show_progress", "toggle_party_enabled", "toggle_party_fork_question",
    "settings_toggle_party_approval", "toggle_preselect_enabled",
    "toggle_pending_reminder", "toggle_nudge_enabled",
    # …и входы в под-экраны
    "admin_consent_pdfs", "admin_event_preset", "admin_reg_questions", "admin_reg_prompts",
    "admin_menu_buttons", "admin_roles", "admin_dashboard_settings", "admin_miniapp_settings",
    # кнопки, жившие ВНУТРИ экрана группы «🎪 Событие/Медиа»
    "admin_season_reset", "admin_season_import",
    # группы настроек
    "settings_group:event",
    "settings_group:reg",
    "settings_group:sheets",
    "settings_group:pay",
    "settings_group:party",
    "settings_group:consent",
    "settings_group:game",
    "settings_group:system",
})

# Сняты с разделов: те же экраны уже открывает Mini App (коды row-* в settings.js).
# Хендлеры живы, в реестре разделов этих callback больше нет.
MOVED_TO_MINI_APP = frozenset({
    "toggle_payment_enabled",
    "toggle_payment_reminders",
    "toggle_pending_reminder",
    "toggle_nudge_enabled",
    "admin_reg_questions",
    "admin_reg_prompts",
    "admin_menu_buttons",
    "settings_group:pay",
    "settings_group:consent",
    "settings_group:system",
})

_SETTINGS_ROW_CODES = (
    "row-menu", "row-texts", "row-questions", "row-reminders",
    "row-pay", "row-chat", "row-amb", "row-rare",
)

_GROUPS_BEFORE = frozenset(cb for cb in FROZEN_BEFORE if cb.startswith("settings_group:"))


def _structural_callbacks() -> set:
    """Проход №1 — по реестру: callback_data каждой объявленной строки каждого раздела."""
    return {sec.row_callback(row) for _token, _label, rows in sec.SECTIONS for row in rows}


def _rendered_callbacks(admin_id: int) -> set:
    """Проход №2 — по фактическому рендеру всех восьми экранов.

    ЭТОТ ПРОХОД НЕ УПРОЩАТЬ ДО СТРУКТУРНОГО. Часть строк раздела рождается УСЛОВНО, внутри
    других строк, и статический обход `SECTIONS` физически не может их произвести:
    «↩️ Как везде» (`settings_regmode_reset`) не объявлена строкой реестра — её создаёт
    `settings_toggle_rows` внутри строки ("toggle", "settings_toggle_reg") и только когда у
    города шапки есть собственное значение registration_mode. Тем же проходом ловятся любые
    будущие условные строки (например динамическая группа «📦 Прочие» в «🔧 Управление»).
    Сторож, построенный только на структуре, молча потерял бы их из фриза."""
    found = set()
    for token, _label, _rows in sec.SECTIONS:
        kb = asyncio.run(sec.build_section_keyboard(token, admin_id))
        found.update(cd for cd in _flat_callback_data(kb) if cd)
    return found


def _after_callbacks(tmp_path) -> set:
    """Объединение обоих проходов; рендер-проход прогоняется ДВАЖДЫ — обычным админом и
    админом, у чьего города шапки есть собственное значение registration_mode."""
    _roles_ready(tmp_path)
    after = _structural_callbacks() | _rendered_callbacks(ADMIN_ID)

    _enable_cities()
    code = cities.city_codes()[1]
    assert asyncio.run(cities.set_admin_city(ADMIN_ID, code))
    own_key = cities.per_city_key("registration_mode", code)
    asyncio.run(db.set_setting(own_key, "short"))
    after |= _rendered_callbacks(ADMIN_ID)
    return after


def test_coverage_frozen_before_is_fully_reachable(tmp_path):
    """Каждая кнопка, достижимая до фазы 20, достижима и после — кроме тех, что уехали
    в Mini App. Уехавшие не возвращаются строкой раздела; их код владельца есть в settings.js."""
    after = _after_callbacks(tmp_path)
    missing = sorted((FROZEN_BEFORE - MOVED_TO_MINI_APP) - after)
    assert not missing, f"кнопки пропали при переезде в разделы: {missing}"
    leaked = sorted(MOVED_TO_MINI_APP & _structural_callbacks())
    assert not leaked, f"уехавшие в Mini App снова объявлены в разделах: {leaked}"
    js = (REPO_ROOT / "miniapp" / "static" / "js" / "screens" / "settings.js").read_text(encoding="utf-8")
    absent = [code for code in _SETTINGS_ROW_CODES if code not in js]
    assert not absent, absent


def test_coverage_apps_is_the_only_new_settings_group(tmp_path):
    """Группы, которые остались в разделах. amb, menu_labels, pay, consent и system
    уехали в Mini App. «Чат» и тексты сверки снова в «Управлении»."""
    after = _after_callbacks(tmp_path)
    groups_after = {cb for cb in after if cb.startswith("settings_group:")}
    left_for_app = {
        "settings_group:amb", "settings_group:menu_labels",
        "settings_group:pay", "settings_group:consent",
        "settings_group:system",
    }
    assert groups_after == (_GROUPS_BEFORE - left_for_app) | {
        "settings_group:apps",
        # 10.10: тексты чата, правившиеся только в приложении (domain/settings/chat_fields.py).
        "settings_group:ref_offer", "settings_group:reg_chat", "settings_group:modcard_labels",
        "settings_group:forum_chat", "settings_group:broadcast_texts", "settings_group:miniapp_chat",
        # Сообщения менеджеру о сверке после привязки чата — в «🔧 Управление».
        "settings_group:chat_bind_texts",
        "settings_group:chat",
        "settings_group:vk",
    }
    assert not (left_for_app & groups_after)


def test_coverage_regmode_reset_comes_only_from_the_render_pass(tmp_path):
    """Проверка, что рендер-проход живой, а не декоративный: «↩️ Как везде» есть в
    объединении, но его НЕТ в структурном множестве — значит второй проход реально
    доставляет то, чего структура дать не может."""
    _roles_ready(tmp_path)
    assert "settings_regmode_reset" not in _structural_callbacks()

    _enable_cities()
    code = cities.city_codes()[1]
    assert asyncio.run(cities.set_admin_city(ADMIN_ID, code))
    asyncio.run(db.set_setting(cities.per_city_key("registration_mode", code), "short"))
    assert "settings_regmode_reset" in _rendered_callbacks(ADMIN_ID)


def test_coverage_regmode_reset_absent_without_city_override(tmp_path):
    """Оборотная сторона: без городского override строки сброса нет вовсе — «↩️ Как везде»
    никогда не показывается, когда отменять нечего (идиома 09.3)."""
    _roles_ready(tmp_path)
    _enable_cities()
    code = cities.city_codes()[1]
    assert asyncio.run(cities.set_admin_city(ADMIN_ID, code))
    assert "settings_regmode_reset" not in _rendered_callbacks(ADMIN_ID)


# ══════════════════════════════════════════════════════════════════════════════════════════
# (2) Ровно один раздел на кнопку
# ══════════════════════════════════════════════════════════════════════════════════════════

def test_every_callback_lives_in_exactly_one_section():
    seen: dict[str, str] = {}
    for token, _label, rows in sec.SECTIONS:
        for row in rows:
            cb = sec.row_callback(row)
            assert cb not in seen, f"{cb} встречается и в «{seen.get(cb)}», и в «{token}»"
            seen[cb] = token


def test_every_op_row_has_a_label_and_every_label_has_a_section():
    """Пакет C, п.1 (общий сторож вместо точечного): строка `("op", cb)` в `SECTIONS` берёт
    подпись из `_ADMIN_MENU_ROWS`. Нет подписи — `build_section_keyboard` молча выбрасывает
    кнопку («🆘 SOS» так прожила ночь невидимой). Обратное тоже ловим: подпись в
    `_ADMIN_MENU_ROWS` без строки ни в одном разделе — операция недостижима из панели."""
    from handlers.settings.admin_core import _ADMIN_MENU_ROWS

    labelled = {cb for _text, cb in _ADMIN_MENU_ROWS}
    ops = {row[1] for _t, _l, rows in sec.SECTIONS for row in rows if row[0] == "op"}
    assert not ops - labelled, f"op-строки без подписи в _ADMIN_MENU_ROWS: {sorted(ops - labelled)}"
    in_sections = {sec.row_callback(row) for _t, _l, rows in sec.SECTIONS for row in rows}
    orphans = labelled - in_sections - {"admin_settings"}  # admin_settings = сам корень панели
    assert not orphans, f"подписи без раздела (недостижимы из панели): {sorted(orphans)}"


def test_sections_are_the_nine_delegate_flow_steps():
    # 30.09: «🤝 Амбассадоры» (amb) — сразу после «🎮 Геймификации».
    assert [t for t, _, _ in sec.SECTIONS] == [
        "event", "form", "apps", "pay", "comms", "game", "amb", "data", "manage"]
    # обратный индекс выведен из реестра, а не из второго словаря-литерала
    assert sec.section_of("apps") == "apps"
    assert sec.section_of("sheets") == "data"
    # Группа system снята с «🔧 Управление»: владелец больше не выводится из SECTIONS.
    assert sec.section_of("system") is None
    assert sec.section_of("misc") == "manage"
    assert sec.section_of("нет-такой-группы") is None


def test_flat_menu_and_sections_agree_on_who_sees_anything():
    """На вопрос «видит ли этот человек в панели хоть что-нибудь» отвечают два разных фильтра:
    `_visible_menu_rows` (плоские строки `_ADMIN_MENU_ROWS`) и `visible_sections` (реестр
    `SECTIONS`). Пока оба говорят одно и то же, расхождения не видно; разойдутся — менеджеру
    с таким правом `/admin` скажет «нет доступных разделов», хотя панель раздел бы нарисовала
    (или наоборот: раздел есть, а войти в него не с чего)."""
    from handlers.access.admin_caps import ADMIN_CAPS
    from handlers.settings.admin_core import _visible_menu_rows

    single = {c for v in ADMIN_CAPS.values() for c in (v if isinstance(v, tuple) else (v,))}
    for cap in sorted(single):
        flat = bool(_visible_menu_rows({cap}))
        sections = bool(sec.visible_sections({cap}, False))
        assert flat == sections, (
            f"право «{cap}»: плоское меню {'рисует строки' if flat else 'пусто'}, "
            f"а разделы {'есть' if sections else 'пусты'} — /admin и панель разошлись "
            f"в ответе на «видит ли этот человек хоть что-то»"
        )


# ══════════════════════════════════════════════════════════════════════════════════════════
# (3) Видимость по правам (ADMIN-IA-03)
# ══════════════════════════════════════════════════════════════════════════════════════════

def test_manager_with_moderate_reg_only_sees_the_applications_section(tmp_path):
    _roles_ready(tmp_path)
    asyncio.run(db.add_staff(MANAGER_ID, "reg_manager", ADMIN_ID))
    _only_caps("reg_manager", "moderate_reg")
    from handlers.access.admin_caps import resolve_capabilities

    caps = asyncio.run(resolve_capabilities(MANAGER_ID))
    assert caps == {"moderate_reg"}
    # 09.10: «👥 Список участников» и «📄 Открыть таблицу» в «📊 Данные» открыты и moderate_reg.
    assert sec.visible_sections(caps, False) == [("apps", "📋 Заявки"), ("data", "📊 Данные")]
    screen = FakeCallback("admin_sec:apps", user_id=MANAGER_ID)
    asyncio.run(sec.show_admin_section(screen))
    assert "<b>📋 Заявки</b>" in screen.message.text
    assert "после подачи" in screen.message.text


DOOR_ID = 900805
DESK_CAPTION = "✅ Отметки на форуме · 🧳 Нашли вещь"


def _apps_screen(user_id):
    screen = FakeCallback("admin_sec:apps", user_id=user_id)
    asyncio.run(sec.show_admin_section(screen))
    return screen


def test_checkin_volunteer_apps_caption_names_the_rows_they_can_open(tmp_path, monkeypatch):
    _roles_ready(tmp_path)
    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "")
    asyncio.run(db.add_staff(DOOR_ID, "volunteer", ADMIN_ID))
    from handlers.access.admin_caps import resolve_capabilities
    from handlers.settings.admin_core import build_admin_keyboard

    caps = asyncio.run(resolve_capabilities(DOOR_ID))
    assert caps == {"checkin"}
    assert sec.visible_sections(caps, False) == [("apps", DESK_CAPTION)]
    assert len(DESK_CAPTION) <= 64
    root = [button.text for row in asyncio.run(build_admin_keyboard(DOOR_ID)).inline_keyboard for button in row]
    assert DESK_CAPTION in root
    assert "📋 Заявки" not in root

    screen = _apps_screen(DOOR_ID)
    assert f"<b>{DESK_CAPTION}</b>" in screen.message.text
    assert "Отметки на входе и найденные вещи." in screen.message.text
    assert "после подачи" not in screen.message.text
    assert "Очередь заявок" not in screen.message.text
    assert _flat_callback_data(screen.message.markup) == ["admin_checkin", "lost_found_new", "admin_menu"]

    asyncio.run(db.add_staff(DOOR_ID + 1, "reg_volunteer", ADMIN_ID))
    reg_caps = asyncio.run(resolve_capabilities(DOOR_ID + 1))
    assert reg_caps == {"checkin", "checkin_approve"}
    assert sec.visible_sections(reg_caps, False) == [("apps", DESK_CAPTION)]
    reg_screen = _apps_screen(DOOR_ID + 1)
    assert f"<b>{DESK_CAPTION}</b>" in reg_screen.message.text
    assert _flat_callback_data(reg_screen.message.markup) == ["admin_checkin", "lost_found_new", "admin_menu"]


def test_settings_holder_sees_every_settings_section(tmp_path):
    _roles_ready(tmp_path)
    asyncio.run(db.add_staff(MANAGER_ID, "reg_manager", ADMIN_ID))
    _only_caps("reg_manager", "settings")
    from handlers.access.admin_caps import resolve_capabilities

    caps = asyncio.run(resolve_capabilities(MANAGER_ID))
    tokens = [t for t, _ in sec.visible_sections(caps, False)]
    # Правка 15.09 (владелец, «привязка через личку админа»): строка-вход «💬 Чат делегатов»
    # (требовала `settings`) снесена вместе с экраном — «📢 Общение» несёт только
    # admin_broadcast/admin_polls (капа `broadcast`), держателю одного `settings` раздел
    # больше показать нечего (visible_rows пуст -> раздел не рисуется, docstring
    # visible_sections выше). Тумблер учёта чата теперь строка «🔧 Управление» (там уже была
    # видна держателю `settings`) — новый список короче на «comms».
    # 10.10: в «📢 Общение» снова есть строка под `settings` — тексты «🔕 Не присылать сегодня».
    # Оплата для одного права settings пуста: чеки требуют moderate_receipts, а тумблеры
    # и группа pay уехали в приложение.
    # Амбассадоры для одного права settings пусты: экраны раздела требуют moderate_amb,
    # а группа amb уехала в приложение.
    assert tokens == ["event", "form", "apps", "comms", "game", "data", "manage"]


def test_stranger_sees_no_sections(tmp_path):
    _roles_ready(tmp_path)
    from handlers.access.admin_caps import resolve_capabilities

    caps = asyncio.run(resolve_capabilities(STRANGER_ID))
    assert caps == set()
    assert sec.visible_sections(caps, False) == []


def test_apps_section_for_moderate_reg_has_operations_only():
    """Раздел рендерится, но внутри — только доступное: тумблеры и группы требуют `settings`."""
    # quick 260904: экран залипших поглощён журналом, callback жив как алиас — раздел несёт
    # "admin_questions", не "admin_stuck_questions".
    # quick 260906-8uq: «❓ Частые вопросы» встал сразу после журнала вопросов, той же капой.
    # квик 260914-rgq: «📇 Список заявок» встал сразу после "admin_applications", той же капой.
    # Форум-ночь п.8 (идея №19, SOS): «🆘 SOS» — та же капа `moderate_reg`, встал сразу после
    # "admin_checkin" (та НЕ входит в этот список — гейтится капой `checkin`, не `moderate_reg`).
    # D-36 (24.09, аудит форумных тумблеров): «🎪 Форум: функции» — та же капа `moderate_reg`,
    # встал сразу после "admin_sos" (последний форумный экран раздела).
    # 06.10 (делегации вузов): «🏫 Делегации» — та же капа `moderate_reg`, в SECTIONS стоит
    # после «🚫 Правила автоотказа» (та и два экрана правил перед ней гейтятся `settings` и в
    # этом списке отсутствуют).
    # Лист ожидания — единственный тумблер раздела на капе `moderate_reg`: его включает тот же
    # менеджер, который разбирает заявки. Остальные тумблеры по-прежнему требуют `settings`.
    # Запись на интервью — экран того же менеджера, сразу перед тумблером листа ожидания.
    rows = sec.visible_rows("apps", {"moderate_reg"}, False)
    assert [sec.row_callback(r) for r in rows] == [
        "admin_applications", "admin_app_list", "admin_questions", "admin_faq", "admin_sos",
        "admin_forum_functions", "rsv", "admin_delegations", "admin_interviews",
        "toggle_apps_waitlist",
    ]
    assert [sec.row_callback(r) for r in rows if r[0] in ("toggle", "group")] == [
        "toggle_apps_waitlist",
    ]


def test_admin_sos_row_is_not_an_orphan(tmp_path, caplog):
    """Пакет C, п.1: «🆘 SOS» была объявлена строкой раздела «apps» (`SECTIONS`, капа
    `moderate_reg` — см. тест выше), но забыта в `_ADMIN_MENU_ROWS` — карте «callback_data ->
    подпись», которую читает `build_section_keyboard`. Без записи там строка находит капу
    (`visible_rows` пропускает её), но подпись не находится, и `build_section_keyboard` тихо
    выбрасывает строку с warning'ом в лог (docstring `build_section_keyboard`, «строка-сирота
    ... должна быть НЕВИДИМОЙ») — держатель `moderate_reg` открывал раздел «📋 Заявки» и не
    видел кнопку SOS вовсе, хотя право у него было."""
    _roles_ready(tmp_path)
    asyncio.run(db.add_staff(MANAGER_ID, "reg_manager", ADMIN_ID))
    _only_caps("reg_manager", "moderate_reg")

    import logging
    caplog.set_level(logging.WARNING, logger="handlers.settings.admin_sections")
    kb = asyncio.run(sec.build_section_keyboard("apps", MANAGER_ID))

    assert "admin_sos" in _flat_callback_data(kb)
    assert not any("admin_sos" in rec.message for rec in caplog.records), (
        "build_section_keyboard залогировал сироту admin_sos — подпись в _ADMIN_MENU_ROWS "
        "снова потерялась"
    )


def test_quiet_hours_entry_row_is_declared_once_right_after_its_toggle():
    """Тихие часы уехали в приложение. Вход и тумблер не объявлены ни в одном разделе,
    включая «apps», и снова соседними их не ставим."""
    for token, _label, _rows in sec.SECTIONS:
        callbacks = [sec.row_callback(r) for r in sec._declared_rows(token)]
        assert "admin_quiet_hours" not in callbacks, token
        assert "toggle_quiet_hours" not in callbacks, token


def test_quiet_hours_back_button_targets_apps_section():
    """Владельца в SECTIONS больше нет: живой `back_button` ведёт в корень, не в «apps»."""
    from handlers.settings import admin_sections as sec_mod
    assert sec_mod.section_of("admin_quiet_hours") is None
    btn = sec_mod.back_button("admin_quiet_hours")
    assert btn.callback_data == "admin_menu"


def test_season_reset_row_is_superadmin_only():
    caps = {"settings"}
    superadmin = [sec.row_callback(r) for r in sec.visible_rows("manage", caps, True)]
    plain = [sec.row_callback(r) for r in sec.visible_rows("manage", caps, False)]
    assert "admin_season_reset" in superadmin
    assert "admin_season_reset" not in plain
    # «Импорт прошлого события» суперадминства не требует (CONTEXT D, 07.3-06)
    assert "admin_season_import" in plain


# ══════════════════════════════════════════════════════════════════════════════════════════
# (4) Экран раздела: шапка, «Назад», отсутствие тупиков
# ══════════════════════════════════════════════════════════════════════════════════════════

def test_every_section_keyboard_ends_with_back_to_root(tmp_path):
    _roles_ready(tmp_path)
    for token, _label, _rows in sec.SECTIONS:
        kb = asyncio.run(sec.build_section_keyboard(token, ADMIN_ID))
        last = kb.inline_keyboard[-1][0]
        assert last.callback_data == "admin_menu", token
        assert len(kb.inline_keyboard) > 1, f"{token}: экран из одной кнопки «Назад» — тупик"


def test_section_keyboard_has_city_header_when_module_on(tmp_path):
    _roles_ready(tmp_path)
    _enable_cities()
    code = cities.city_codes()[1]
    assert asyncio.run(cities.set_admin_city(ADMIN_ID, code))
    label = asyncio.run(cities.city_label(code))
    for token, _label, _rows in sec.SECTIONS:
        kb = asyncio.run(sec.build_section_keyboard(token, ADMIN_ID))
        header = kb.inline_keyboard[0][0]
        # Шапка несёт свой раздел: смена города должна вернуть менеджера туда же (ревью фазы 20).
        assert header.callback_data == f"admin_city_switch:{token}", token
        assert header.text == f"🏙 Город: {label}", token


def test_section_keyboard_has_no_city_header_when_module_off(tmp_path):
    """Паритет 09.3: модуль городов выключен — строки шапки нет вовсе, а не пустая/«все»."""
    _roles_ready(tmp_path)
    for token, _label, _rows in sec.SECTIONS:
        kb = asyncio.run(sec.build_section_keyboard(token, ADMIN_ID))
        assert all(not (b.callback_data or "").startswith("admin_city_switch")
                   for row in kb.inline_keyboard for b in row), token


# Ревью фазы 20: шапка города — единственная кнопка раздела, которая никуда не возвращала.
# Смена города это контекст ВСЕГО раздела, а менеджер после неё оказывался в корне.

def _picker_of(callback_data: str):
    from handlers.cities import admin_cities as cities_mod

    cb = FakeCallback(callback_data)
    asyncio.run(cities_mod.admin_city_switch(cb))
    return cb, _flat_callback_data(cb.message.markup)


def _pick(callback_data: str):
    from handlers.cities import admin_cities as cities_mod

    cb = FakeCallback(callback_data)
    asyncio.run(cities_mod.admin_city_pick(cb))
    return cb


def test_city_switch_from_a_section_returns_to_that_section(tmp_path):
    _roles_ready(tmp_path)
    _enable_cities()
    code = cities.city_codes()[1]

    _cb, picker = _picker_of("admin_city_switch:data")
    assert picker[-1] == "admin_sec:data"  # «Назад» пикера — в раздел, а не в корень
    picks = [cd for cd in picker if cd.startswith("admin_city_pick:")]
    assert picks and all(cd.endswith(":data") for cd in picks), picks

    pick = _pick(f"admin_city_pick:{code}:data")
    assert asyncio.run(cities.admin_selected_city(ADMIN_ID)) == code
    _assert_is_section_screen(pick.message.markup, "data")


def test_city_switch_from_the_root_still_lands_on_the_root(tmp_path):
    """Голая форма — это шапка КОРНЯ и все клавиатуры, отрисованные до правки: они живут в
    чатах вечно и обязаны вести себя ровно как раньше."""
    _roles_ready(tmp_path)
    _enable_cities()
    code = cities.city_codes()[1]

    _cb, picker = _picker_of("admin_city_switch")
    assert picker[-1] == "admin_menu"
    picks = [cd for cd in picker if cd.startswith("admin_city_pick:")]
    assert picks and all(cd.count(":") == 1 for cd in picks), picks

    pick = _pick(f"admin_city_pick:{code}")
    assert asyncio.run(cities.admin_selected_city(ADMIN_ID)) == code
    assert "Панель администратора" in pick.message.text


def test_city_switch_with_an_unknown_section_falls_back_to_the_root(tmp_path):
    """Раздел могли переименовать после того, как клавиатуру отрисовали, — тупика быть не должно."""
    _roles_ready(tmp_path)
    _enable_cities()
    code = cities.city_codes()[1]

    _cb, picker = _picker_of("admin_city_switch:нет-такого-раздела")
    assert picker[-1] == "admin_menu"
    assert all(cd.count(":") == 1 for cd in picker if cd.startswith("admin_city_pick:"))

    pick = _pick(f"admin_city_pick:{code}:нет-такого-раздела")
    assert "Панель администратора" in pick.message.text


def test_section_screen_renders_title_and_human_hint(tmp_path):
    _roles_ready(tmp_path)
    cb = FakeCallback("admin_sec:apps")
    asyncio.run(sec.show_admin_section(cb))

    assert cb.message.edit_calls == 1
    assert "<b>📋 Заявки</b>" in cb.message.text
    assert "после подачи" in cb.message.text
    assert "admin_applications" in _flat_callback_data(cb.message.markup)


def test_unavailable_section_answers_alert_without_editing(tmp_path):
    """Раздел без единой доступной строки не открывается: сообщение не трогается вовсе."""
    _roles_ready(tmp_path)
    asyncio.run(db.add_staff(MANAGER_ID, "reg_manager", ADMIN_ID))
    _only_caps("reg_manager", "moderate_reg")

    cb = FakeCallback("admin_sec:manage", user_id=MANAGER_ID)
    asyncio.run(sec.show_admin_section(cb))

    assert cb.message.edit_calls == 0
    assert cb.answers == [("Раздел недоступен.", True)]


def test_unknown_section_token_answers_alert_without_editing(tmp_path):
    _roles_ready(tmp_path)
    cb = FakeCallback("admin_sec:__evil__")
    asyncio.run(sec.show_admin_section(cb))

    assert cb.message.edit_calls == 0
    assert cb.answers == [("Раздел недоступен.", True)]
    # текст алерта не перечисляет существующие разделы и не отражает присланный токен
    assert "__evil__" not in (cb.answers[0][0] or "")


def test_toggle_rows_are_shared_with_the_settings_screen(tmp_path):
    """Тумблеры оплаты уехали в приложение: на разделе «💳 Оплата» их нет, и в структурном
    обходе разделов тоже. Хелпер settings_toggle_rows их ещё собирает — это не повод вернуть строку."""
    _roles_ready(tmp_path)
    kb = asyncio.run(sec.build_section_keyboard("pay", ADMIN_ID))
    texts = {b.callback_data: b.text for row in kb.inline_keyboard for b in row}
    structural = _structural_callbacks()
    for cb_data in ("toggle_payment_enabled", "toggle_payment_reminders"):
        assert cb_data not in texts
        assert cb_data not in structural


# ══════════════════════════════════════════════════════════════════════════════════════════
# (5) Корень переключён на разделы (20-03, ADMIN-IA-01)
# ══════════════════════════════════════════════════════════════════════════════════════════

def _root_section_tokens() -> list[str]:
    return [token for token, _label, _rows in sec.SECTIONS]


def _settings_webapp(kb):
    found = [b for row in kb.inline_keyboard for b in row if b.web_app is not None]
    return found


def test_root_falls_back_to_sections_without_usable_app_url(tmp_path, monkeypatch):
    """Корень: шапка города, если модуль включён, плюс видимые разделы, плюс не больше одной
    WebApp. Лимит «не больше десяти строк» больше не договор: девять разделов, шапка и кнопка
    «Настройки» вместе длиннее. Пустой адрес кнопки не рисует, разделы остаются."""
    _roles_ready(tmp_path)
    _enable_cities()
    from handlers.settings.admin_core import admin_keyboard_for

    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "")
    kb = asyncio.run(admin_keyboard_for(ADMIN_ID))
    # Раздел «🤝 Амбассадоры» в корне и при выключенном отборе.
    assert len(kb.inline_keyboard) == 1 + len(_root_section_tokens())
    assert _settings_webapp(kb) == []
    asyncio.run(db.set_setting("amb_team_selection_enabled", "on"))
    kb = asyncio.run(admin_keyboard_for(ADMIN_ID))
    assert len(kb.inline_keyboard) == 1 + len(sec.SECTIONS)
    assert _settings_webapp(kb) == []

    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "https://dash.example.test/")
    kb = asyncio.run(admin_keyboard_for(ADMIN_ID))
    assert 'admin_game_review' in _flat_callback_data(kb)
    assert 'admin_sec:manage' not in _flat_callback_data(kb)
    assert len(_settings_webapp(kb)) == 1

    class _BadUrl(str):
        def rstrip(self, chars=None):
            raise RuntimeError("unusable public url")

    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", _BadUrl("https://dash.example.test"))
    kb = asyncio.run(admin_keyboard_for(ADMIN_ID))
    assert len(kb.inline_keyboard) == 1 + len(_root_section_tokens())
    assert _settings_webapp(kb) == []


def test_root_city_header_and_settings_launch(tmp_path, monkeypatch):
    """Кроме шапки города на корне только разделы в порядке реестра и, при праве settings и
    непустом адресе, одна последняя кнопка «Настройки». Операций и callback work/settings/forum нет."""
    _roles_ready(tmp_path)
    _enable_cities()
    from handlers.settings.admin_core import admin_keyboard_for

    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "")
    flat = _flat_callback_data(asyncio.run(admin_keyboard_for(ADMIN_ID)))
    assert flat[0] == "admin_city_switch"
    assert flat[0] == "admin_city_switch"
    assert flat[1] == "ready_list"
    assert flat[2:] == [f"admin_sec:{token}" for token in _root_section_tokens()]
    for banned in ("work", "settings", "forum"):
        assert banned not in flat
        assert f"admin_sec:{banned}" not in flat

    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "https://dash.example.test")
    kb = asyncio.run(admin_keyboard_for(ADMIN_ID))
    rows = kb.inline_keyboard
    assert rows[0][0].callback_data == "admin_city_switch"
    assert "admin_applications" in _flat_callback_data(kb)
    assert not any(cb.startswith("admin_sec:") for cb in _flat_callback_data(kb) if cb)
    last = rows[-1][0]
    assert last.text == "Настройки"
    assert last.callback_data is None
    assert getattr(last, "style", None) is None
    url = last.web_app.url
    assert "open=settings" in url
    assert url.endswith("/app?open=settings")
    assert "#/settings" not in url and "#/hub" not in url and "#" not in url
    cbs = [b.callback_data for row in rows for b in row if b.callback_data]
    for banned in ("work", "settings", "forum"):
        assert banned not in cbs
        assert f"admin_sec:{banned}" not in cbs


def test_root_of_moderate_reg_manager_shows_daily_operations(tmp_path, monkeypatch):
    """Менеджер регистрации видит рабочие действия по выданному праву."""
    _roles_ready(tmp_path)
    asyncio.run(db.add_staff(MANAGER_ID, "reg_manager", ADMIN_ID))
    _only_caps("reg_manager", "moderate_reg")
    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "https://dash.example.test")
    from handlers.access.admin_caps import resolve_capabilities
    from handlers.settings.admin_core import build_admin_keyboard

    caps = asyncio.run(resolve_capabilities(MANAGER_ID))
    assert "settings" not in caps
    kb = asyncio.run(build_admin_keyboard(MANAGER_ID))
    callbacks = _flat_callback_data(kb)
    assert 'admin_applications' in callbacks and 'admin_questions' in callbacks
    assert 'admin_game_review' not in callbacks and 'admin_receipts' not in callbacks
    assert not any(cb.startswith('admin_sec:') for cb in callbacks if cb)
    assert len(_settings_webapp(kb)) == 1


def test_root_of_a_stranger_stays_empty(tmp_path, monkeypatch):
    """T-20-09: у человека без прав корень пуст — чужой список разделов не утекает,
    и кнопка «Настройки» ему не достаётся, даже если публичный адрес задан."""
    _roles_ready(tmp_path)
    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "https://dash.example.test")
    from handlers.settings.admin_core import build_admin_keyboard

    assert asyncio.run(build_admin_keyboard(STRANGER_ID)).inline_keyboard == []


# Таблица «экран -> его раздел» — ФИКСАЦИЯ РЕШЕНИЯ (D-01), а `section_of` — её проверка
# против SECTIONS. Список литеральный и включает ВСЕ экраны фазы, а не только три, которые
# перенацелены планом 20-03: план 20-04 (модуль настроек) опирается на этот же тест как на
# контракт своих правок — если он уведёт «Назад» не туда, красным станет этот сторож.
BACK_TARGETS = {
    "admin_dashboard_settings": "data",
    "admin_miniapp_settings": "manage",
    "admin_roles": "manage",
    "admin_consent_pdfs": "form",
    "settings_toggle_reg": "form",
    "settings_group:apps": "apps",
    # Quick 260902-tzh: «🧾 Поля карточки заявки» — экран раздела «📋 Заявки».
    "modcard_open": "apps",
    # Phase 28 (28-08, SU-08): «🧮 Правила балла» — экран раздела «📋 Заявки».
    "admin_reg_scoring": "apps",
    "settings_group:event": "event",
    # Ревью фазы 20: «← Отмена» обоих визардов сезона вела литералом на экран группы
    # «🎪 Событие/Медиа», откуда эта же фаза их кнопки и убрала, — отмена приземляла
    # менеджера туда, где повторить действие нечем.
    "admin_season_reset": "manage",
    "admin_season_import": "manage",
    # Quick 260902-vth: «🕓 Журналы в таблицу» — экран раздела «📊 Данные».
    "sheet_logs_open": "data",
}


def test_every_screen_back_target_is_its_section():
    bad = {cb: sec.section_of(cb) for cb, token in BACK_TARGETS.items()
           if sec.section_of(cb) != token}
    assert not bad, bad
    # Эти три экрана сняты с разделов: «Назад» ведёт в корень, вторую карту не заводим.
    for cb in ("admin_menu_buttons", "admin_reg_questions", "admin_reg_prompts"):
        assert sec.section_of(cb) is None, cb
        assert sec.back_button(cb).callback_data == "admin_menu", cb


def test_season_wizards_cancel_through_the_registry_not_a_literal():
    """Экраны подтверждения визардов сезона собираются inline (не через общий рендер), поэтому
    сторож нужен на уровне исходника: литеральной цели в модуле нет вовсе, а `back_button`
    выводит её из реестра — переезд «🔄 Новый сезон» в другой раздел уведёт и отмену."""
    from pathlib import Path

    src = (REPO_ROOT / "handlers" / "cities" / "admin_cities.py").read_text(encoding="utf-8")
    assert "settings_group:event" not in src, "отмена визарда снова целится литералом в группу"
    for screen in ("admin_season_reset", "admin_season_import"):
        assert f'back_button("{screen}", text="← Отмена")' in src, screen
        assert sec.back_button(screen).callback_data == "admin_sec:manage"


def test_back_button_target_is_derived_not_a_second_map():
    """«Назад» строится ОДНОЙ функцией из реестра; подпись — просто «← Назад», потому что
    кнопка ведёт в раздел, а не «к настройкам»."""
    btn = sec.back_button("admin_roles")
    assert btn.callback_data == "admin_sec:manage"
    assert btn.text == "← Назад"
    assert sec.back_button("settings_group:apps").callback_data == "admin_sec:apps"


def test_back_button_falls_back_to_root_for_unknown_screen():
    """T-20-11: неизвестный экран не даёт тупика — «Назад» ведёт в существующий корень."""
    assert sec.section_of("нет-такого-экрана") is None
    assert sec.back_button("нет-такого-экрана").callback_data == "admin_menu"


# ══════════════════════════════════════════════════════════════════════════════════════════
# (6) После действия — тот же экран (20-04)
#
# Ревью фазы 20, BLOCKER 1: callback_data тумблеров намеренно не менялись (D-02), поэтому
# промах перерисовки не ловится НИЧЕМ, кроме прямой проверки клавиатуры — и старый плоский
# экран, и экран раздела отвечают на те же самые callback'и. Правило всех тестов ниже:
# сравнить МНОЖЕСТВО callback_data полученной клавиатуры с множеством эталона И дополнительно
# убедиться, что оно НЕ равно множеству плоского лендинга. Второе утверждение обязательно:
# без него тест прошёл бы и на лендинге, окажись тот случайно надмножеством.
# ══════════════════════════════════════════════════════════════════════════════════════════

class FakePhoto:
    def __init__(self, file_id):
        self.file_id = file_id


class FakeDocument:
    def __init__(self, file_id, mime_type):
        self.file_id = file_id
        self.mime_type = mime_type


class FakeAnswerMessage:
    """Сообщение ОТ менеджера (пути message-хендлеров): текст/фото/файл на входе, ответы бота
    на выходе. Экран возврата — последний ответ С клавиатурой: подтверждение «✅ Фото
    обновлено!» приходит отдельным сообщением и клавиатуры не несёт."""

    def __init__(self, text=None, user_id=ADMIN_ID, photo=None, document=None):
        self.text = text
        self.html_text = text
        self.caption = None
        self.photo = photo
        self.document = document
        self.from_user = FakeUser(user_id)
        self.sent: list[tuple] = []

    async def answer(self, text=None, parse_mode=None, reply_markup=None, **kwargs):
        self.sent.append((text, reply_markup))

    @property
    def screen(self) -> tuple:
        with_kb = [pair for pair in self.sent if pair[1] is not None]
        assert with_kb, f"бот не прислал ни одного экрана: {self.sent}"
        return with_kb[-1]


class FakeState:
    def __init__(self, data=None, state=None):
        self._data = dict(data or {})
        self.state = state
        self.cleared = False

    async def get_data(self):
        return dict(self._data)

    async def get_state(self):
        # aiogram отдаёт СТРОКУ («EditSetting:waiting_for_file»), а фейк хранит объект State —
        # существующие тесты сверяют именно объект. Приводим на выходе, чтобы хендлеры видели
        # ровно то, что увидят в проде.
        return getattr(self.state, "state", self.state)

    async def clear(self):
        self._data = {}
        self.state = None
        self.cleared = True

    async def update_data(self, **kwargs):
        self._data.update(kwargs)

    async def set_data(self, data):
        self._data = dict(data)

    async def set_state(self, state):
        self.state = state


def _cbs(kb) -> set:
    return {cd for cd in _flat_callback_data(kb) if cd}


def _assert_is_section_screen(kb, token: str):
    assert _cbs(kb) == _cbs(asyncio.run(sec.build_section_keyboard(token, ADMIN_ID))), token
    assert _cbs(kb) != _cbs(asyncio.run(st.build_settings_keyboard(ADMIN_ID))), token


def _assert_is_group_screen(kb, token: str):
    assert _cbs(kb) == _cbs(asyncio.run(st.build_settings_group_keyboard(token, ADMIN_ID))), token
    assert _cbs(kb) != _cbs(asyncio.run(st.build_settings_keyboard(ADMIN_ID))), token


@pytest.mark.parametrize("handler_name,callback_data,section", [
    ("toggle_full_approval", "settings_toggle_full_approval", "apps"),
    ("toggle_uni_mode", "toggle_uni_mode", "form"),
    ("toggle_bonus", "settings_toggle_bonus", "event"),
])
def test_toggle_inside_section_redraws_that_section(tmp_path, handler_name, callback_data, section):
    """Тумблеры из четырёх разных разделов и из трёх разных generic-хелперов: после тапа
    менеджер остаётся ТАМ, где нажал, а не проваливается на плоский экран из 26 кнопок."""
    _roles_ready(tmp_path)
    if handler_name == "toggle_full_approval":
        # Квик 260913-16o: manual -> auto теперь уходит в экран подтверждения (другая
        # клавиатура, не раздел) — эта проверка про мгновенный путь auto -> manual,
        # который остался byte-for-byte прежним.
        asyncio.run(db.set_setting("full_approval", "auto"))
    cb = FakeCallback(callback_data)
    asyncio.run(getattr(st, handler_name)(cb))

    assert cb.message.edit_calls == 1
    assert sec.section_of(callback_data) == section  # раздел выведен из реестра, не задан
    _assert_is_section_screen(cb.message.markup, section)


@pytest.mark.parametrize("handler_name,callback_data", [
    ("toggle_nudge_enabled", "toggle_nudge_enabled"),
    ("toggle_payment_enabled", "toggle_payment_enabled"),
])
def test_removed_toggles_redraw_the_root(tmp_path, handler_name, callback_data):
    """Снятый тумблер владельца в SECTIONS не имеет: settings_return_screen рисует корень,
    а не раздел pay или apps. Хендлер ради старого раздела не переписываем."""
    _roles_ready(tmp_path)
    from handlers.settings.admin_core import admin_keyboard_for

    cb = FakeCallback(callback_data)
    asyncio.run(getattr(st, handler_name)(cb))
    assert sec.section_of(callback_data) is None
    root = asyncio.run(admin_keyboard_for(ADMIN_ID))
    assert _cbs(cb.message.markup) == _cbs(root)
    assert _cbs(cb.message.markup) != _cbs(asyncio.run(sec.build_section_keyboard("pay", ADMIN_ID)))
    assert _cbs(cb.message.markup) != _cbs(asyncio.run(sec.build_section_keyboard("apps", ADMIN_ID)))


# Ревью фазы 20: тумблеры перерисовку получили, а ОПЕРАЦИИ — нет. Экран результата любой из
# них дорисовывал корень, поэтому менеджер, запустивший «🔄 Синхронизация» из «📊 Данные»,
# заходил в раздел заново ради соседней кнопки. Здесь — те операции, которые выполняются на
# одной локальной БД; те, что ходят в Google API, стережёт сторож по исходнику ниже.
@pytest.mark.parametrize("module,handler_name,callback_data,section", [
    ("admin", "show_admin_stats", "admin_stats", "data"),
    ("admin", "show_admin_monthly_stats", "admin_monthly_stats", "data"),
    ("admin", "show_admin_source_stats", "admin_source_stats", "data"),
    # quick 260904: экран залипших поглощён журналом, callback жив как алиас — новый экран
    # интерактивный и несёт СВОЮ клавиатуру (как admin_applications, которого в этом списке и
    # не было), а `_assert_is_section_screen` требует ровно клавиатуру раздела.
    ("game", "show_game_stats", "admin_game_stats", "game"),
])
def test_operation_inside_section_redraws_that_section(tmp_path, module, handler_name, callback_data, section):
    from handlers import admin as admin_mod
    from handlers.game import admin_gamification as game_mod

    _roles_ready(tmp_path)
    cb = FakeCallback(callback_data)
    asyncio.run(getattr(admin_mod if module == "admin" else game_mod, handler_name)(cb))

    assert sec.section_of(callback_data) == section  # раздел выведен из реестра, не задан
    # Часть операций правит своё же сообщение, часть присылает отчёт новым — берём последнюю
    # клавиатуру, какой бы дорогой она ни пришла.
    kb = cb.message.markup if cb.message.markup is not None else cb.message.sent[-1][1]
    _assert_is_section_screen(kb, section)


def test_sheet_operations_return_to_their_section_too():
    """Синхронизация / пересборка / дедуп / синк листов геймы ходят в живой Google API, поэтому
    сторож здесь на уровне исходника: ни одна больше не дорисовывает корень, а операции за
    гейтом подтверждения называют callback_data СВОЕЙ кнопки в разделе (строки «…_go» в
    SECTIONS не объявлены — резолвер увёл бы их в корень)."""
    import inspect

    from handlers.cities import admin_cities as cities_mod
    from handlers.game import admin_gamification as game_mod

    cases = [
        (admin_sheets.sync_sheet, "callback.data", "admin_sync_sheet", "data"),
        (admin_sheets.rebuild_sheet, '"admin_rebuild_sheet"', "admin_rebuild_sheet", "data"),
        (cities_mod.dedupe_sheet_run, '"admin_dedupe_sheet"', "admin_dedupe_sheet", "data"),
        (game_mod.sync_game_sheets, '"admin_game_sync_sheet"', "admin_game_sync_sheet", "game"),
    ]
    for func, arg, declared, section in cases:
        source = inspect.getsource(func)
        assert "admin_keyboard_for(" not in source, f"{func.__name__} снова дорисовывает корень"
        assert f"op_return_keyboard(callback.from_user.id, {arg})" in source, func.__name__
        assert sec.section_of(declared) == section, declared


def test_stats_screen_keeps_the_root_when_it_comes_from_a_command():
    """`/stats` экрана-источника не имеет — там корень остаётся правильным ответом, и общая
    клавиатура статистики обязана уметь оба режима."""
    import inspect

    from handlers import admin as admin_mod

    source = inspect.getsource(admin_mod._stats_keyboard_for)
    assert "admin_keyboard_for(user_id)" in source  # ветка команды
    assert "op_return_keyboard(user_id, callback_data)" in source  # ветка кнопки раздела


def test_edit_value_returns_to_its_group_screen(tmp_path):
    """Правка значения возвращает на экран ГРУППЫ: кнопка «✏️ …» живёт только там. Заодно
    сторожит перекладку ключа — «После одобрения» после 20-01 лежит в «📋 Заявки»."""
    _roles_ready(tmp_path)
    msg = FakeAnswerMessage("Ждём тебя на форуме!")
    state = FakeState({"setting_key": "approve_text"})
    asyncio.run(st.settings_edit_value(msg, state))
    asyncio.run(confirm_delegate_preview(msg, state))

    assert asyncio.run(db.get_setting("approve_text")) == "Ждём тебя на форуме!"
    _assert_is_group_screen(msg.screen[1], "apps")


def test_cancel_returns_to_the_screen_it_came_from(tmp_path, monkeypatch):
    """Отмена с контекстом — на экран группы; отмена БЕЗ контекста (данные FSM протухли после
    рестарта, MemoryStorage) — на корень разделов, а не на плоский лендинг и не в тупик."""
    _roles_ready(tmp_path)
    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "")

    cb = FakeCallback("settings_cancel")
    asyncio.run(st.cancel_edit_setting_callback(cb, FakeState({"setting_key": "approve_text"})))
    _assert_is_group_screen(cb.message.markup, "apps")

    cb_empty = FakeCallback("settings_cancel")
    asyncio.run(st.cancel_edit_setting_callback(cb_empty, FakeState()))
    flat = _flat_callback_data(cb_empty.message.markup)
    # 28.10/готовность: первый ряд ready_list — не раздел.
    assert flat and flat[0] == "ready_list", flat
    assert all(cd.startswith("admin_sec:") for cd in flat[1:]), flat


def test_photo_and_file_return_to_event_group(tmp_path):
    """Приём медиа возвращает на экран группы, где живут кнопки «📷 …»/«📎 …»; PDF согласия
    ключом SETTINGS_SCHEMA не является, поэтому его ветка возвращает в раздел-владелец
    экрана «🧾 PDF согласий»."""
    _roles_ready(tmp_path)

    photo_msg = FakeAnswerMessage(photo=[FakePhoto("photo-file-id")])
    asyncio.run(st.settings_receive_photo(photo_msg, FakeState({"photo_setting": "start"})))
    assert asyncio.run(db.get_setting("start_photo_file_id")) == "photo-file-id"
    _assert_is_group_screen(photo_msg.screen[1], "event")

    doc_msg = FakeAnswerMessage(document=FakeDocument("doc-file-id", "application/pdf"))
    asyncio.run(st.settings_receive_file_doc(doc_msg, FakeState({"file_setting": "reg_bonus"})))
    assert asyncio.run(db.get_setting("reg_bonus_doc_file_id")) == "doc-file-id"
    _assert_is_group_screen(doc_msg.screen[1], "event")

    pdf_msg = FakeAnswerMessage(document=FakeDocument("pdf-file-id", "application/pdf"))
    asyncio.run(st.settings_receive_file_doc(pdf_msg, FakeState({"raw_file_key": "consent_pdf_offer"})))
    assert asyncio.run(db.get_setting("consent_pdf_offer")) == "pdf-file-id"
    _assert_is_section_screen(pdf_msg.screen[1], "form")


def test_reg_config_exits_land_in_their_sections(tmp_path):
    """Выход с экранов вопросов и кнопок меню больше не ищет снятую строку раздела:
    владельца в SECTIONS нет, settings_return_screen рисует корень. Хендлеры живы."""
    _roles_ready(tmp_path)
    from handlers.settings.admin_core import admin_keyboard_for

    root = _cbs(asyncio.run(admin_keyboard_for(ADMIN_ID)))
    cb_q = FakeCallback("reg_q_back")
    asyncio.run(regpercity.reg_questions_back(cb_q))
    assert sec.section_of("admin_reg_questions") is None
    assert _cbs(cb_q.message.markup) == root

    cb_m = FakeCallback("menu_back")
    asyncio.run(regcfg.menu_buttons_back(cb_m))
    assert sec.section_of("admin_menu_buttons") is None
    assert _cbs(cb_m.message.markup) == root


def test_no_handler_redraws_the_flat_settings_screen():
    """Структурный сторож — защита от возврата бага при следующей правке модуля настроек:
    единственное упоминание `build_settings_keyboard(` на весь handlers/ — её объявление."""
    from pathlib import Path

    settings_src = (REPO_ROOT / "handlers/settings/admin_settings.py").read_text(encoding="utf-8")
    regcfg_src = (REPO_ROOT / "handlers/regform/admin_reg_config.py").read_text(encoding="utf-8")

    assert settings_src.count("build_settings_keyboard(") == 1, "перерисовка снова целится в лендинг"
    assert "async def build_settings_keyboard(" in settings_src  # это именно объявление
    assert regcfg_src.count("build_settings_keyboard(") == 0


def test_legacy_admin_settings_lands_on_root(tmp_path, monkeypatch):
    """D-03: кнопка «⚙️ Настройки форума» из клавиатуры, отрисованной до фазы 20 и живущей в
    чате вечно, открывает корень разделов И объясняет, что изменилось, — не тупик и не
    молчаливый корень."""
    _roles_ready(tmp_path)
    monkeypatch.setattr(config, "DASHBOARD_PUBLIC_URL", "")
    cb = FakeCallback("admin_settings")
    asyncio.run(st.show_admin_settings(cb))

    assert cb.message.edit_calls == 1
    assert any(cd.startswith("admin_sec:") for cd in _flat_callback_data(cb.message.markup))
    assert "переехали" in cb.message.text


# (7) Доки и встроенная справка не разъезжаются с раскладкой (20-05, ADMIN-IA-04)

# Пункты «Первой настройки события» из docs/ADMIN_CHEATSHEET.md, которые делаются В БОТЕ. Первый
# пункт (имя, аватар и описание бота) с 09.10 тоже в боте, раньше делался в @BotFather. Последний пункт («🗓 Дата
# отсчёта до форума», quick 260903) тоже не входит: ключ `miniapp_hub_countdown_date` живёт в
# группе `miniapp`, которая не объявлена ни в одной секции бота (`_taps_from_admin` дал бы 99
# и был бы прав) — правится только в приложении, не в `/admin`.
# Пара: человеческое имя пункта -> идентификатор кнопки, до которой менеджеру нужно дойти.
FIRST_SETUP: list[tuple[str, str]] = [
    ("Аватар бота", "admin_bot_avatar"),
    ("Имя бота", "settings_edit:bot_name"),
    ("Описание бота", "settings_edit:bot_description"),
    ("Приветствие", "settings_edit:start_text"),
    ("Фото приветствия", "settings_photo:start"),
    ("Инфо о форуме (дата, время, место, адрес)", "settings_edit:event_date"),
    ("Контакты", "settings_edit:contact_person"),
    ("Текст после одобрения", "settings_edit:approve_text"),
    ("Текст при отклонении", "settings_edit:reject_text"),
]

# Эти два пункта шпаргалки больше не ищутся внутри SECTIONS: их меняют в приложении.
FIRST_SETUP_IN_APP: list[tuple[str, str]] = [
    ("Кнопки меню делегата", "admin_menu_buttons"),
    ("Тексты вопросов анкеты", "admin_reg_prompts"),
]


def _taps_from_admin(target: str) -> tuple[int, str | None]:
    """Сколько нажатий от /admin до кнопки `target` и в каком разделе она живёт.

    Глубина считается ПО СТРУКТУРЕ реестра, а не кликами по живой клавиатуре:
      строка раздела (op / screen / screen_admin / toggle) — 2 нажатия (раздел, затем строка);
      поле внутри группы настроек (settings_edit / settings_photo / settings_file) — 3
      (раздел, кнопка группы, само поле).
    Неизвестная кнопка возвращает заведомо провальную глубину и None вместо раздела — тест
    обязан упасть, а не молча посчитать её достижимой."""
    token = sec.section_of(target)
    if token:
        return 2, token
    if target.startswith("settings_edit:"):
        group = st._group_of_setting_key(target.split(":", 1)[1])
    elif target.startswith(("settings_photo:", "settings_file:")):
        group = st.PHOTO_FILE_GROUP
    else:
        return 99, None
    return (3, sec.section_of(group)) if group else (99, None)


def test_first_setup_within_three_taps():
    """Критерий успеха №3 ROADMAP фазы 20 — путь к каждому пункту первой настройки события не
    глубже трёх нажатий от /admin. Проверяется по SECTIONS, поэтому это утверждение, за
    которое отвечает раскладка, а не обещание в тексте: блок «Первая настройка события» в
    docs/ADMIN_CHEATSHEET.md только пересказывает менеджеру то, что посчитано здесь."""
    assert len(FIRST_SETUP) + len(FIRST_SETUP_IN_APP) == 11, (
        "пункты шпаргалки в боте (первый — три кнопки: аватар, имя, описание) "
        "плюс два переехавших в приложение"
    )
    for name, target in FIRST_SETUP:
        taps, token = _taps_from_admin(target)
        assert token is not None, f"{name}: «{target}» не объявлена ни в одном разделе"
        assert taps <= 3, f"{name}: {taps} нажатий до «{target}» (раздел {token})"
    for name, target in FIRST_SETUP_IN_APP:
        assert sec.section_of(target) is None, f"{name}: «{target}» снова в разделе"


# Путь вёл на снятую кнопку раздела. Префикс «В приложении» разрешён только им.
_GUIDE_IN_APP = {
    "reg_q_resume": "Вопросы анкеты",
    "pending_reminder_enabled": "Запись и напоминания",
    "nudge_enabled": "Запись и напоминания",
    "wave_prize_places": "Амбассадоры",
    "wave_start_message_text": "Амбассадоры",
    "amb_tier1_threshold": "Амбассадоры",
    "amb_tier2_threshold": "Амбассадоры",
    "amb_tier3_threshold": "Амбассадоры",
    "amb_o2o_quota": "Амбассадоры",
    "amb_count_deadline": "Амбассадоры",
}


def test_settings_guide_where_starts_with_a_real_section():
    """T-20-14: «📖 Справка по настройкам» печатает менеджеру, ГДЕ менять каждую настройку.
    Путь обязан начинаться с подписи существующего раздела — переименуют раздел, забыв про
    справку, и этот тест покраснеет раньше, чем менеджер уткнётся в несуществующую кнопку.
    Записи, чей путь вёл на снятую кнопку, начинаются с «В приложении» и называют режим
    «Настройки» и строку. Остальным этот префикс запрещён."""
    labels = [label for _token, label, _rows in sec.SECTIONS]
    seen_app: set[str] = set()
    for _title, _subtitle, entries in roles.SETTINGS_GUIDE_SECTIONS:
        for entry in entries:
            where = entry["where"]
            assert "⚙️ Настройки →" not in where, entry["key"]
            row = _GUIDE_IN_APP.get(entry["key"])
            if row is not None:
                seen_app.add(entry["key"])
                assert where.startswith("В приложении"), (entry["key"], where)
                assert "«Настройки»" in where and f"«{row}»" in where, (entry["key"], where)
                continue
            assert not where.startswith("В приложении"), (entry["key"], where)
            assert any(where.startswith(label) for label in labels), (entry["key"], where)
    assert seen_app == set(_GUIDE_IN_APP)


def test_cheatsheet_covers_every_section():
    """Сторож от тихого расхождения доки ↔ код: подпись раздела правится в SECTIONS, шпаргалка
    обязана ехать следом. Плюс состав блока «Первая настройка события» — десять пунктов:
    первый про имя/аватар/описание бота (с 09.10 — в боте, не в BotFather), последний про дату
    отсчёта (шаг в приложении, не в боте, quick 260903)."""
    text = (REPO_ROOT / "docs" / "ADMIN_CHEATSHEET.md").read_text(encoding="utf-8")
    for _token, label, _rows in sec.SECTIONS:
        assert label in text, label

    assert "## Первая настройка события" in text
    block = text.split("## Первая настройка события", 1)[1].split("\n## ", 1)[0]
    numbered = [line for line in block.splitlines() if re.match(r"^\d+\. ", line)]
    assert len(numbered) == 10, numbered
    assert "🖼 Аватар бота" in numbered[0] and "🤖 Имя бота" in numbered[0], numbered[0]


def test_group_button_inside_section_never_repeats_section_label(tmp_path):
    """Quick 260902-32z (UAT 20, п.3): кнопка группы настроек прямо под заголовком раздела
    с ТОЙ ЖЕ подписью читалась как дубль («📋 Заявки» под «📋 Заявки», «💳 Оплата»,
    «🎮 Геймификация») — менеджеру неясно, что она ведёт в тексты и настройки. Совпавшая
    подпись заменяется «⚙️ Тексты и настройки»; несовпавшие («🎪 Событие/Медиа»,
    «📝 Регистрация»…) остаются именем группы, чтобы менеджер узнавал их на экране группы."""
    _roles_ready(tmp_path)
    renamed = set()
    for token, label, rows in sec.SECTIONS:
        kb = asyncio.run(sec.build_section_keyboard(token, ADMIN_ID))
        texts = {b.callback_data: b.text for row in kb.inline_keyboard for b in row}
        for row in rows:
            if row[0] != "group":
                continue
            text = texts[f"settings_group:{row[1]}"]
            assert text != label, (token, row[1])
            group_label = st._settings_group_label(row[1])
            if group_label == label:
                assert text == sec.GROUP_IN_SECTION_LABEL, (token, row[1])
                renamed.add(token)
            else:
                assert text == group_label, (token, row[1])
    assert renamed == {"apps", "game"}


def test_guide_and_cheatsheet_spell_group_path_with_new_label():
    """Путь через группу-тёзку в справке бота, шпаргалке и гайде пишется новой подписью кнопки —
    иначе менеджер ищет вторую «💳 Оплата», которой на экране больше нет. Для «📋 Заявки»
    удвоенный путь в доках легален: так называется и операция «карточки по одной»
    (`admin_applications`) — она своё имя не меняла; поэтому в доках сторожим только разделы,
    у которых с группой не совпадает ни одна операция, а справку бота — целиком."""
    from handlers.settings.admin_core import _ADMIN_MENU_ROWS

    op_labels = {text for text, _cb in _ADMIN_MENU_ROWS}
    group_only = [label for _t, label, _r in sec.SECTIONS if label not in op_labels]
    assert "💳 Оплата" in group_only and "🎮 Геймификация" in group_only
    assert "📋 Заявки" not in group_only  # операция-тёзка — см. докстринг

    for _title, _subtitle, entries in roles.SETTINGS_GUIDE_SECTIONS:
        for entry in entries:
            for _t, label, _r in sec.SECTIONS:
                assert f"{label} → «{label}»" not in entry["where"], (entry["key"], entry["where"])
    assert any(
        f"«{sec.GROUP_IN_SECTION_LABEL}» →" in entry["where"]
        for _t, _s, entries in roles.SETTINGS_GUIDE_SECTIONS for entry in entries
    )
    root = REPO_ROOT / "docs"
    for doc in ("ADMIN_CHEATSHEET.md", "ADMIN_GUIDE.md"):
        text = (root / doc).read_text(encoding="utf-8")
        for label in group_only:
            assert f"{label} → «{label}»" not in text, (doc, label)
            assert f"{label}** → «{label}»" not in text, (doc, label)
        assert f"«{sec.GROUP_IN_SECTION_LABEL}»" in text, doc
