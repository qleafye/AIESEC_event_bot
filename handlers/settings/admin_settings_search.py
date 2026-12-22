"""«🔎 Найти настройку» в админке бота.

Менеджер пишет слово («приветствие», «оплата») — бот показывает до восьми подходящих
настроек кнопками «подпись · раздел». Кнопка ведёт ровно туда же, куда кнопка настройки на
экране её группы (`settings_edit:` / `settings_photo:` / `settings_file:`), поэтому экран
правки, проверки, права и «Назад» после сохранения — общие, второго редактора нет.

Ищем только то, что бот и так показывает на экранах групп настроек (`SETTINGS_GROUPS` +
«📦 Прочие» + фото/файлы события) и экраны-кнопки разделов (`admin_sections.SECTIONS`,
«🖼 Аватар бота», «👥 Роли и доступы»…): найденное обязано открываться здесь же, в боте.
Вход — первая строка раздела «🔧 Управление» (`admin_sections.SECTIONS`): корень админки по
решению фазы 20 — только разделы, не больше десяти строк.
Сопоставление и ранжирование — `settings_search` (тот же модуль отдаёт синонимы Mini App).

Права: вход и сам поиск — право «⚙️ Настройки» (как у всех `settings_*`). Ключи группы
амбассадоров видны только с правом «🤝 Управление амбассадорами». Менеджер, у
которого в правах один город, а в шапке «Все города», не увидит городских настроек — общее
значение городской настройки он править не может (то же правило, что `editable` в Mini App).

Шов к общему `admin.router`, импортируется хвостом `handlers/admin.py`.
"""
from __future__ import annotations

import html

from aiogram import F, types
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import config
from domain.cities import ALL_CITIES, admin_selected_city, city_codes, city_label, cities_module_on, is_per_city
from handlers.admin import router
from handlers.states import SettingsSearch
from domain.settings.schema import SETTINGS_SCHEMA
from domain.settings.search import Candidate, search, search_terms, words
from domain.settings.synonyms import TELEGRAM_SCREEN_SYNONYMS

# INVARIANT (13-01 cap-test): каждый `@router.*` декоратор ниже — в ОДНУ строку.

RESULT_LIMIT = 8
_BUTTON_MAX = 60

ENTRY_BUTTON_TEXT = "🔎 Найти настройку"
PROMPT_TEXT = (
    "🔎 <b>Найти настройку</b>\n\n"
    "Напишите слово или фразу — например «оплата», «приветствие» или «уведомления о новых заявках». "
    "Покажу доступные настройки и рабочие экраны."
)
NOT_FOUND_TEXT = (
    "Не нашёл. Ищу по названию настройки, подсказке и известным словам. "
    "Новое слово находится, если оно есть в этих полях, в том числе внутри слова от 4 букв. "
    "Пример: «оплата» или «приветствие»."
)
NOT_TEXT_TEXT = "Пришлите слово текстом — например «оплата» или «приветствие»."
TOO_LONG_TEXT = "Слишком длинно, напишите одно-два слова — например «оплата» или «приветствие»."
# Запрос длиннее — не поиск, а, скорее всего, случайно отправленный текст; эхо в ответе режем,
# чтобы длинный запрос не раздул ответ сверх 4096 символов.
QUERY_MAX = 100
ECHO_MAX = 60


def entry_button() -> InlineKeyboardButton:
    return InlineKeyboardButton(text=ENTRY_BUTTON_TEXT, callback_data="settings_search")


def _cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="← Назад", callback_data="settings_search_cancel")],
    ])


def candidates() -> list[Candidate]:
    """Все настройки, которые бот показывает на экранах групп, — с подписью раздела."""
    from handlers.settings import admin_settings as s  # ленивый шов: admin_settings импортирует этот модуль хвостом цепочки

    field_labels = {k: lbl for k, lbl, _ in s.SETTINGS_FIELDS}
    out: list[Candidate] = []
    seen: set[str] = set()
    for group_label, token in s._settings_nav_groups():
        for key in s._settings_group_keys(token):
            if key in seen:
                continue
            seen.add(key)
            entry = SETTINGS_SCHEMA.get(key, {})
            out.append(Candidate(
                key=key,
                label=field_labels.get(key) or entry.get("label") or key,
                help=entry.get("prompt") or "",
                terms=search_terms(key, bot=True),
                extra={"cb": f"settings_edit:{key}", "section": group_label},
            ))
    media_section = s._settings_group_label(s.PHOTO_FILE_GROUP)
    for fields, cb in ((s.PHOTO_FIELDS, "settings_photo"), (s.FILE_FIELDS, "settings_file")):
        for prefix, label, prompt in fields:
            out.append(Candidate(
                key=prefix, label=label, help=prompt,
                terms=search_terms(prefix, bot=True) + search_terms(f"{prefix}_photo_file_id", bot=True),
                extra={"cb": f"{cb}:{prefix}", "section": media_section, "media": True},
            ))
    return out


async def screen_candidates(admin_id: int) -> list[Candidate]:
    """Экраны-кнопки разделов («🖼 Аватар бота», «👥 Роли и доступы»…): их нет в реестре, но
    менеджер ищет их тем же словом. Кнопка — тот же callback, что из раздела; видимость — та
    же, что у строки раздела (`visible_rows`: право строки, «только суперадмину»)."""
    from handlers.settings import admin_sections as sec  # ленивый шов (цикл импортов)
    from handlers.settings.admin_core import _ADMIN_MENU_ROWS

    caps = await sec.resolve_capabilities(admin_id)
    is_super = admin_id in config.ADMIN_IDS
    out: list[Candidate] = []
    for token, section_label, _rows in sec.SECTIONS:
        for row in sec.visible_rows(token, caps, is_super):
            cb = sec.row_callback(row)
            if cb == "admin_source_links":
                # Экран создания ссылок зарегистрирован как операция в разделе «Данные».
                label = next(text for text, action in _ADMIN_MENU_ROWS if action == cb)
                out.append(Candidate(
                    key=f"screen:{cb}", label=label, terms=["utm", "метки кампаний"],
                    extra={"cb": cb, "section": section_label, "screen": True},
                ))
                continue
            if row[0] not in ("screen", "screen_admin") or cb == "settings_search":
                continue
            condition = sec._ROW_VISIBLE_IF.get(cb)
            if condition and not await condition(admin_id):
                continue
            terms = TELEGRAM_SCREEN_SYNONYMS.get(cb, [])
            if cb == "admin_dashboard_settings":
                terms = search_terms("dashboard_block_utm", bot=True)
            out.append(Candidate(
                key=f"screen:{cb}", label=row[2], terms=terms,
                extra={"cb": cb, "section": section_label, "screen": True},
            ))
    return out


async def _section_actions(
    admin_id: int, header: str | None, city_write: bool, can_enable_cities: bool,
) -> list[Candidate]:
    from handlers.settings import admin_sections as sec
    from handlers.settings.admin_core import _ADMIN_MENU_ROWS
    from handlers.settings.admin_settings_notify import pending_notify_rows

    caps = await sec.resolve_capabilities(admin_id)
    is_super = admin_id in config.ADMIN_IDS
    out = []
    for key, section, cb in (
        ("pending_notify_mode", "apps", "settings_toggle_notify"),
        ("reg_submit_notify_mode", "apps", "toggle_reg_submit_notify"),
        ("registration_mode", "form", "settings_toggle_reg"),
    ):
        if not city_write or not any(
            sec.row_callback(row) == cb for row in sec.visible_rows(section, caps, is_super)
        ):
            continue
        route = f"admin_sec:{section}"
        if key == "pending_notify_mode":
            rows = await pending_notify_rows(admin_id, header)
            if not rows:
                continue
            route = rows[0][0].callback_data
        out.append(Candidate(
            key=key, label=SETTINGS_SCHEMA[key]["label"], terms=search_terms(key, bot=True),
            extra={"cb": route, "section": sec._SECTION_LABELS[section]},
        ))
    pay_rows = {sec.row_callback(row) for row in sec.visible_rows("pay", caps, is_super)}
    if "admin_receipts" in pay_rows:
        label = next(text for text, cb in _ADMIN_MENU_ROWS if cb == "admin_receipts")
        out.append(Candidate(
            key="screen:admin_receipts", label=label, terms=TELEGRAM_SCREEN_SYNONYMS["admin_receipts"],
            extra={"cb": "admin_receipts", "section": sec._SECTION_LABELS["pay"], "screen": True},
        ))
    if can_enable_cities and any(
        sec.row_callback(row) == "admin_cities" for row in sec.visible_rows("manage", caps, is_super)
    ):
        label = next(text for text, cb in _ADMIN_MENU_ROWS if cb == "admin_cities")
        out.append(Candidate(
            key="screen:admin_cities", label=label, terms=search_terms("city_reg_close_date", bot=True),
            extra={"cb": "admin_cities", "section": sec._SECTION_LABELS["manage"], "screen": True},
        ))
    return out


async def find(admin_id: int, query: str, delivery_key: str | None = None) -> tuple[list[Candidate], int]:
    """Кандидаты для экрана поиска, открытого с правом settings, с учётом прав на город."""
    from domain.settings.ops import can_write_common, is_amb_catalog_key, per_city_visible_codes
    from services.product_chat import track

    await track(
        surface="organizer_settings_search", channel="telegram", raw_id=admin_id,
        goal="setting_change", entry_type="text_menu", outcome="stepped",
        button="settings_search", screen="settings_search", step="search", path="search",
        delivery_key=delivery_key,
    )
    from services.settings.audit import note_setting_intent
    await note_setting_intent(
        admin_id, entry_type="text_menu", button="settings_search",
        screen="settings_search", channel="telegram", outcome="stepped", step="search",
    )
    from handlers.access.admin_caps import has_capability

    q_words = words(query)
    if not q_words:
        return [], 0
    header = await admin_selected_city(admin_id)
    city_on = await cities_module_on()
    common_write = await can_write_common(admin_id)
    visible = await per_city_visible_codes(admin_id) if city_on else []
    city_write = header in visible if city_on and header not in (None, ALL_CITIES) else (
        common_write and (not city_on or visible == city_codes())
    )
    field_candidates = candidates()
    pool = [
        c for c in field_candidates
        if (city_write if is_per_city(c.key) and not c.extra.get("media") else common_write)
        and (city_on or c.key != "city_reg_close_date")
    ]
    if not common_write and header not in (None, ALL_CITIES):
        from services.access.program import city_allowed
        if await city_allowed(admin_id, header, media=True):
            pool += [c for c in field_candidates if c.extra["cb"] == "settings_photo:program"]
    if not await has_capability(admin_id, "moderate_amb"):
        pool = [c for c in pool if not is_amb_catalog_key(c.key)]
    pool += await screen_candidates(admin_id)
    pool += await _section_actions(admin_id, header, city_write, not city_on and common_write)
    found = search(pool, query)
    # Точный запрос рабочего экрана ставит его выше текстов об этой операции.
    found.sort(key=lambda c: not (
        c.extra["cb"] in ("admin_game_waves", "admin_receipts")
        and any(words(term) == q_words for term in c.terms)
    ))
    return found[:RESULT_LIMIT], len(found)


def _button_text(c: Candidate) -> str:
    text = f"{c.label} · {c.extra['section']}"
    return text if len(text) <= _BUTTON_MAX else text[: _BUTTON_MAX - 1] + "…"


async def results_screen(
    admin_id: int, query: str, delivery_key: str | None = None,
) -> tuple[str, InlineKeyboardMarkup] | None:
    """Экран результатов или `None`, если ничего не нашлось."""
    from handlers.access.admin_caps import has_capability

    if not await has_capability(admin_id, "settings"):
        return None
    shown, total = await find(admin_id, query, delivery_key=delivery_key)
    if not shown:
        return None
    q = query.strip()
    q = html.escape(q if len(q) <= ECHO_MAX else q[: ECHO_MAX - 1] + "…")
    lines = [f"🔎 По запросу «{q}» нашлось: {total}. Выберите настройку или рабочий экран."]
    if total > len(shown):
        lines.append(f"<i>Показываю первые {len(shown)} — уточните слово, если нужной нет.</i>")
    header = await admin_selected_city(admin_id)
    if header and header != ALL_CITIES and any(is_per_city(c.key) for c in shown if not c.extra.get("media")):
        lines.append(f"🏙 В шапке {html.escape(await city_label(header))}: городские настройки откроются для этого города.")
    rows = [[InlineKeyboardButton(text=_button_text(c), callback_data=c.extra["cb"])] for c in shown]
    rows.append([InlineKeyboardButton(text="🔎 Искать другое", callback_data="settings_search")])
    rows.append([InlineKeyboardButton(text="← Назад", callback_data="settings_search_cancel")])
    return "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "settings_search")
async def settings_search_start(callback: types.CallbackQuery, state: FSMContext):
    from services.product_chat import telegram_transport, track

    await track(
        surface="organizer_settings_search", channel="telegram", raw_id=callback.from_user.id,
        goal="setting_change", entry_type="button", outcome="started",
        button="settings_search", screen="settings_search", step="start", path="search",
        delivery_key=telegram_transport(callback),
    )
    from services.settings.audit import note_setting_intent
    await note_setting_intent(
        callback.from_user.id, entry_type="button", button="settings_search",
        screen="settings_search", channel="telegram",
    )
    await state.clear()
    await state.set_state(SettingsSearch.waiting_query)
    await callback.message.edit_text(PROMPT_TEXT, parse_mode="HTML", reply_markup=_cancel_kb())
    await callback.answer()


@router.callback_query(F.data == "settings_search_cancel")
async def settings_search_cancel(callback: types.CallbackQuery, state: FSMContext):
    from services.product_chat import telegram_transport, track

    await track(
        surface="organizer_settings_search", channel="telegram", raw_id=callback.from_user.id,
        goal="setting_change", entry_type="button", outcome="cancelled",
        button="back", screen="settings_search", step="cancel", path="search",
        delivery_key=telegram_transport(callback),
    )
    from services.settings.audit import note_setting_intent
    await note_setting_intent(
        callback.from_user.id, entry_type="button", button="back",
        screen="settings_search", channel="telegram", outcome="cancelled", step="cancel",
    )
    from handlers.settings.admin_sections import settings_return_screen  # ленивый шов (цикл импортов)

    await state.clear()
    # Строка «🔎 Найти настройку» объявлена в разделе «🔧 Управление» — туда и возвращаемся.
    text, kb = await settings_return_screen(callback.from_user.id, callback_data="settings_search")
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()


@router.message(SettingsSearch.waiting_query, F.text)
async def settings_search_query(message: types.Message, state: FSMContext):
    from keyboards.builders import all_menu_button_texts
    from keyboards.menu_dynamic import is_dynamic_menu_text

    text = message.text or ""
    # Команда или тап по кнопке меню — не запрос: менеджер ушёл из поиска. Сбрасываем ожидание
    # и отдаём сообщение настоящему обработчику дальше по роутерам (тот же приём, что у правки
    # настройки в admin_settings.settings_edit_value).
    if text.startswith("/") or text in all_menu_button_texts() or await is_dynamic_menu_text(text):
        await state.clear()
        raise SkipHandler
    if len(text.strip()) > QUERY_MAX:
        await message.answer(TOO_LONG_TEXT, reply_markup=_cancel_kb())
        return
    from services.product_chat import telegram_transport

    screen = await results_screen(
        message.from_user.id, text, delivery_key=telegram_transport(message),
    )
    if screen is None:
        # Состояние остаётся: следующее слово можно прислать сразу, без лишней кнопки.
        await message.answer(NOT_FOUND_TEXT, reply_markup=_cancel_kb())
        return
    await state.clear()
    text, kb = screen
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@router.message(SettingsSearch.waiting_query)
async def settings_search_not_text(message: types.Message):
    await message.answer(NOT_TEXT_TEXT, reply_markup=_cancel_kb())
