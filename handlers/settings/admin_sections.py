"""Phase 20 (20-01, ADMIN-IA-01): разделы админки по пути делегата.

До фазы 20 раскладка админки была размазана по двум местам: 22 плоские строки
`_ADMIN_MENU_ROWS` (в порядке появления фаз, а не смысла) и тело `build_settings_keyboard`
(18 тумблеров + 7 входов + 8 групп на одном экране). Разделов было не «слишком много» —
их не было вовсе, и менеджер искал «После одобрения» в настройках анкеты.

Здесь лежит ОДНА декларация `SECTIONS`, из которой выводятся: экран раздела, обратный
индекс «группа настроек -> её раздел» (нужен «Назад» из экрана группы) и структурный тест
покрытия `tests/test_admin_sections_ia20.py`. Ни один callback_data, хендлер, capability или
ключ `SETTINGS_SCHEMA` этим модулем не создаётся и не меняется — переезжают только кнопки.

Форма модуля — та же, что у соседних швов (`admin_dashboard.py`, `admin_miniapp.py`):
своего `Router()` нет, хендлеры декорируют ОБЩИЙ `admin.router` (техника 13-02), а сам
модуль импортируется ХВОСТОМ `handlers/settings/admin_settings.py`. Импорты `admin_core`/
`admin_settings` — ленивые, внутри функций: на уровне модуля они дают цикл
(admin_core -> admin_sections -> admin_settings -> admin_core). Прецедент ленивого шва —
`handlers/game/admin_gamification.py`.
"""
import logging

from aiogram import F, types
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import config
from domain.cities import admin_selected_city, city_label, ALL_CITIES, ALL_CITIES_LABEL
from handlers.access.admin_caps import required_capability, resolve_capabilities, _holds
from handlers.admin import router
from services.settings.audit import can_read_settings_history

logger = logging.getLogger(__name__)
_HEADER_UNSET = object()

# INVARIANT (13-01 cap-test): каждый `@router.*` декоратор ниже — в ОДНУ строку.

# Типы строк раздела (первый элемент кортежа):
#   ("op", callback_data)                  -- операция; подпись берётся из _ADMIN_MENU_ROWS
#   ("screen", callback_data, label)       -- вход в существующий под-экран
#   ("toggle", callback_data)              -- строка(и) тумблера из settings_toggle_rows
#   ("group", group_token)                 -- кнопка settings_group:{token}
#   ("screen_admin", callback_data, label) -- то же, что screen, но рисуется только суперадмину
#
# Порядок внутри раздела: операции сверху, настройки ниже. Порядок разделов — путь делегата:
# узнал о событии -> заполнил анкету -> ждёт решения -> платит -> получает рассылки -> играет;
# «Данные» и «Управление» — хвост для менеджера, а не для делегата.
SECTIONS: list[tuple[str, str, list[tuple]]] = [
    ("event", "🎪 Событие", [
        ("group", "event"),
        # Кнопки меню и их подписи правятся в приложении (строки «Кнопки меню делегата»
        # и «Тексты делегату»), в разделе их больше нет.
        # 09.10: аватар бота без BotFather (handlers/settings/admin_bot_avatar.py), капа `settings`.
        ("screen", "admin_bot_avatar", "🖼 Аватар бота"),
        ("toggle", "settings_toggle_bonus"),
        # Форум-ночь п.4 (расписание форума в боте): контент события, та же капа `settings`,
        # что остальные строки этого раздела.
        ("op", "admin_program"),
    ]),
    ("form", "📝 Анкета", [
        ("screen", "admin_event_preset", "🎛 Тип события (пресет)"),
        # Вопросы и тексты вопросов — строка приложения «Вопросы анкеты», не этот раздел.
        ("toggle", "settings_toggle_reg"),
        ("toggle", "toggle_uni_mode"),
        ("toggle", "toggle_edu_conditional"),
        ("toggle", "toggle_show_progress"),
        ("toggle", "toggle_party_enabled"),
        ("toggle", "toggle_party_fork_question"),
        ("toggle", "toggle_consent_enabled"),
        ("screen", "admin_consent_pdfs", "🧾 PDF согласий"),
        # Phase 27 (27-02, LANG-01): английский язык анкеты — рядом с прочими тумблерами
        # анкеты, не в «📦 Прочие» (SETTINGS_SCHEMA group="toggles", в SETTINGS_FIELDS не
        # входит — тот же приём, что у toggle_reg_edit_remoderation в разделе «📋 Заявки»).
        ("toggle", "toggle_delegate_lang_enabled"),
        ("toggle", "toggle_delegate_lang_ask_on_start"),
        # Phase 27 (27-06, LANG-05/09): экран правки корпуса английских строк — рядом с
        # тумблерами языка, тот же раздел, что и «✏️ Тексты вопросов».
        ("screen", "admin_i18n", "🌐 Английские тексты"),
        # Phase 28 (28-06, SU-05/SU-06/SU-07): реф-механика СкиллАпа — рядом с прочими
        # тумблерами анкеты.
        ("toggle", "toggle_reg_skip_source_for_referred"),
        ("toggle", "toggle_reg_referrer_must_be_ambassador"),
        ("toggle", "toggle_reg_offer_ref_link"),
        # Тексты этого предложения (domain/settings/chat_fields.py) — сразу под его тумблером.
        ("group", "ref_offer"),
        # Phase 28 (28-09, SU-10): имя файла резюме в облаке — рядом с реф-механикой выше.
        ("toggle", "toggle_resume_filename_short_mode"),
        # Phase 30 (30-01, A2-08): девять тумблеров «Анкета 2.0» (артборд 13) — порядок:
        # мастер -> чипы -> поиск -> образование -> повторяемые -> счётчик -> статус -> шапка
        # -> вибрация. Хендлеры — handlers/regform/admin_reg_form.py, строки — settings_toggle_rows.
        ("toggle", "toggle_reg_form_v2"),
        ("toggle", "toggle_reg_form_chips"),
        ("toggle", "toggle_reg_form_lookup_search"),
        ("toggle", "toggle_reg_form_edu_card"),
        ("toggle", "toggle_reg_form_repeatable"),
        ("toggle", "toggle_reg_form_limit_counter"),
        ("toggle", "toggle_reg_form_status_screen"),
        ("toggle", "toggle_reg_form_header_settings"),
        ("toggle", "toggle_reg_form_haptics"),
        # Phase 30 (30-07, A2-03): экран «📚 Справочники» — очередь «Другое → влить как
        # псевдоним» и закрепление чипов, необязательная тонкая настройка (30-CONTEXT.md).
        ("screen", "admin_lookup", "📚 Справочники"),
        ("group", "reg"),
        # Кнопки и ответы анкеты в чате, раньше правившиеся только в приложении.
        ("group", "reg_chat"),
        ("group", "party"),
        # «📋 Согласия» — строка приложения «Оплата и согласия». «🧾 PDF согласий» остаётся выше.
    ]),
    ("apps", "📋 Заявки", [
        ("op", "admin_applications"),
        # квик 260914-rgq: очередь сверху (что делать сейчас), список — под ней (кто уже прошёл)
        ("screen", "admin_app_list", "📇 Список заявок"),
        # Quick 260904-2cj: «🔒 Залипшие вопросы» переехал в «❓ Вопросы делегатов» — экран
        # журнала со всеми тремя статусами; старый callback жив как алиас (см.
        # handlers/admin.py::show_stuck_questions).
        ("op", "admin_questions"),
        # Quick 260906-8uq (FAQ-01..06): раздел ведения FAQ, сразу после журнала вопросов.
        ("op", "admin_faq"),
        # Phase 12 (FORUM-CHECKIN.md): «✅ Отметки на форуме» — единственная строка, видимая
        # волонтёру, у которого из всех прав есть только `checkin` (D-16): раздел «apps» не
        # опустеет для него, даже если ни один другой ряд ниже ему не виден.
        ("op", "admin_checkin"),
        # Идея №20 бэклога чек-ина: «🧳 Нашли вещь» — та же капа `checkin`, что «✅ Отметки на
        # форуме» выше (волонтёр без единого другого права видит обе строки).
        ("op", "lost_found_new"),
        # Форум-ночь п.8 (идея №19, SOS): «🆘 SOS» — та же капа `moderate_reg`, что журнал
        # вопросов/FAQ выше (те же люди отвечают делегатам форума), сразу после чек-ина —
        # оба экрана про «форум идёт прямо сейчас».
        ("op", "admin_sos"),
        # D-36 (24.09, аудит форумных тумблеров): «🎪 Форум: функции» — единый статус-экран
        # всех форумных тумблеров, сразу после «🆘 SOS» (последний форумный экран раздела).
        # Право `moderate_reg`, тот же довод, что у соседнего "admin_sos" — массовые рассылки/
        # расписание форумных функций, не рутинное сканирование (`checkin`).
        ("op", "admin_forum_functions"),
        ("screen", "rsv", "Позвать резерв"),
        # Тексты форума в чате: регистрация на месте, приглашение волонтёра, лист учебных QR.
        ("group", "forum_chat"),
        ("screen", "modcard_open", "🧾 Поля карточки заявки"),
        ("group", "modcard_labels"),  # пометки той же карточки («Изменена», «Повторная подача»…)
        # Phase 28 (28-08, SU-08): чекбокс-пикеры скоринговых множеств — рядом с «🧾 Поля
        # карточки заявки» (тот же класс экрана: динамический набор, кнопки вместо кодов).
        ("screen", "admin_reg_scoring", "🧮 Правила балла"),
        # Phase 31 (31-08, D-09/D-15): «🚫 Правила автоотказа» — сразу после «🧮 Правила балла»,
        # два экрана «правил» читаются подряд.
        ("screen", "admin_reject_rules", "🚫 Правила автоотказа"),
        # Делегации вузов на Москву: экран «🏫 Делегации» внутри «📋 Заявки», своего раздела
        # не заводим — девять разделов зафиксированы (капа `moderate_reg`, как у заявок).
        ("screen", "admin_delegations", "🏫 Делегации"),
        ("screen", "admin_interviews", "🗓 Интервью"),
        ("toggle", "settings_toggle_full_approval"),
        ("toggle", "settings_toggle_short_approval"),
        ("toggle", "settings_toggle_party_approval"),
        ("toggle", "settings_toggle_notify"),
        # Квик 260916: КАК приходят уведомления о заявках (по одной / пачкой) — сразу под
        # «🔔 Уведомление о заявке», которое решает, приходят ли они вообще: пара читается
        # подряд, сначала «сообщать ли», потом «как именно».
        ("toggle", "toggle_reg_submit_notify"),
        ("toggle", "toggle_preselect_enabled"),
        # Сводка о заявках и догонялка анкет — строка приложения «Запись и напоминания».
        # Лист ожидания остаётся кнопкой здесь: его включает менеджер заявок.
        ("toggle", "toggle_apps_waitlist"),
        # Квик 260911-w2m: «можно ли делегату сейчас править анкету» — СРАЗУ ПЕРЕД
        # «что делать с правкой» (toggle_reg_edit_remoderation): читается парой, сначала
        # разрешение, потом последствие правки.
        ("toggle", "toggle_reg_edit_policy"),
        # Квик 260922-wrg: «можно ли отклонённому подать анкету заново» — СРАЗУ ПОСЛЕ
        # toggle_reg_edit_policy (обе строки про «можно ли делегату что-то сделать», читаются
        # подряд), ПЕРЕД toggle_reg_edit_remoderation (та — про последствие правки, третья в
        # тройке, но своя пара с ней не рвётся: обе идут ДО remoderation).
        ("toggle", "toggle_reg_resubmit_after_reject"),
        ("toggle", "toggle_reg_edit_remoderation"),
        # Тихие часы — та же строка приложения «Запись и напоминания», не раздел заявок.
        # Phase 28 (28-07, SU-08): главный выключатель автоскоринга — рядом с прочими
        # тумблерами очереди заявок; сами правила (множества/пороги) — в группе "apps" ниже.
        ("toggle", "toggle_reg_scoring_enabled"),
        # Phase 28 (28-08, SU-08): порядок очереди заявок по баллу — рядом с выключателем
        # самого скоринга.
        ("toggle", "toggle_apps_queue_sort_by_score"),
        # Квик 260923 (форум-чекин, D-01..D-04): master-тумблер выпуска личного QR — рядом с
        # прочими тумблерами очереди заявок (та же секция «Заявки»: делегат видит QR ПОСЛЕ
        # одобрения, ровно как всё остальное здесь). Машинная метка события в QR — текстом в
        # группе "apps" (settings_group:apps, экран не видит делегат). Подпись под фото и текст
        # «модуль выключен» — group "reg" (settings_group:reg, раздел «📝 Анкета»), не "apps":
        # это ДЕЛЕГАТСКИЙ текст, group "reg" — тот же корпус машинного перевода, что у соседних
        # reject_text/pending_gate_text (services/i18n/i18n_sources.py::DELEGATE_GROUPS).
        ("toggle", "toggle_checkin_qr_enabled"),
        ("group", "apps"),
    ]),
    ("pay", "💳 Оплата", [
        ("op", "admin_receipts"),
        # Тарифы, реквизиты и тумблеры оплаты — строка приложения «Оплата и согласия».
    ]),
    ("comms", "📢 Общение", [
        ("op", "admin_broadcast"),
        ("op", "admin_polls"),
        ("group", "broadcast_texts"),  # «🔕 Не присылать сегодня» под рассылками-альбомами
    ]),
    ("game", "🎮 Геймификация", [
        ("op", "admin_game_tasks"),
        ("op", "admin_game_review"),
        ("op", "admin_shop"),
        ("op", "admin_coins_manual"),
        ("op", "admin_coins_journal"),
        ("op", "admin_coins_transfer"),
        ("op", "admin_game_sync_sheet"),
        ("op", "admin_game_stats"),
        ("screen", "admin_game_waves", "🌊 Волны"),
        ("group", "game"),
    ]),
    # Вход, кандидаты, баллы, ступени, исключения, закрепление. Право moderate_amb.
    # Волны — в «🎮 Геймификация» (moderate_game). Выключенный блок свёрнут, данные не стираются.
    ("amb", "🤝 Амбассадоры", [
        ("screen", "admin_amb_entry", "🚪 Вход и лимит"),
        ("screen", "admin_amb_candidates", "🙋 Кандидаты и команда"),
        ("screen", "admin_amb_points", "💰 Баллы и приватность"),
        ("screen", "admin_amb_tiers", "🎓 Ступени амбассадоров"),
        ("screen", "ambt_excl_list:0", "🚫 Исключения из зачёта"),
        ("screen", "admin_amb_attach", "📎 Закрепить приглашённого"),
        # Тексты и пороги группы amb — строка приложения «Амбассадоры».
    ]),
    ("data", "📊 Данные", [
        ("op", "admin_stats"),
        ("op", "admin_monthly_stats"),
        ("op", "admin_source_stats"),
        # Маркетологу (право source_links) этот раздел показывает только две строки — эту и
        # «📈 Источники» выше: обе про метки, ни одной про людей.
        ("op", "admin_source_links"),
        # Ссылка-кнопка на Google-таблицу события (services/sheet_target: из бота, иначе .env);
        # таблица не подключена — не рисуется.
        ("link", "admin_open_sheet", "📄 Открыть таблицу"),
        # Какая таблица у события — вставить ссылку, бот проверит доступ. Только суперадмину:
        # смена таблицы уводит все записи бота в другой файл.
        ("screen_admin", "admin_sheet_target", "🔗 Какая таблица"),
        ("screen", "admin_export_participants", "👥 Список участников"),
        ("op", "admin_export_csv"),
        ("op", "admin_export_partner"),
        ("op", "admin_export_incomplete"),
        ("op", "admin_sync_sheet"),
        ("op", "admin_rebuild_sheet"),
        ("op", "admin_sheet_reconcile"),
        ("op", "admin_dedupe_sheet"),
        ("group", "sheets"),
        ("screen", "sheet_logs_open", "🕓 Журналы в таблицу"),
        ("screen", "admin_ext_forms", "📝 Внешние формы"),
        ("screen", "admin_dashboard_settings", "📊 Дашборд"),
    ]),
    ("manage", "🔧 Управление", [
        # «🔎 Найти настройку» — первой строкой: в сотнях настроек нужную ищут словом
        # (handlers/settings/admin_settings_search.py), кнопка ведёт на тот же экран правки.
        ("screen", "settings_search", "🔎 Найти настройку"),
        ("screen", "admin_settings_history", "🕓 Журнал изменений настроек"),
        # Мастер первой настройки в боте (handlers/settings/admin_setup_wizard.py) — тот же список шагов,
        # что в приложении; только суперадмину.
        ("screen_admin", "admin_setup_wizard", "🚀 Первая настройка"),
        ("op", "admin_cities"),
        ("op", "admin_settings_guide"),
        ("screen", "admin_roles", "👥 Роли и доступы"),
        ("screen", "admin_miniapp_settings", "🎨 Оформление"),
        # Сообщение с кнопкой приложения и «приложение выключено» — их видят и без приложения.
        ("group", "miniapp_chat"),
        # Phase 07.3 (02, RET-01): «🔄 Новый сезон» строже, чем весь экран, — только
        # суперадмин из config.ADMIN_IDS. Скрытие кнопки — это UX «бот для людей», НЕ
        # настоящий гейт: настоящий — перепроверка ADMIN_IDS внутри самих хендлеров
        # визарда, потому что стейл-клавиатура в чате живёт вечно.
        ("screen_admin", "admin_season_reset", "🔄 Новый сезон"),
        ("screen", "admin_season_import", "📥 Импорт прошлого события"),
        # Учёт чата и итоги дня — приложение, режим «Настройки», строка «Чат города».
        # Ссылка, допуск и сводка чужих заявок остаются этим экраном.
        ("screen", "admin_city_chat", "💬 Чат города"),
        ("screen", "admin_chat_rating", "🏆 Рейтинг чата"),
        # Квик 260927: автоочистка служебных уведомлений в чатах делегатов — рядом с рейтингом.
        ("screen", "admin_chat_cleanup", "🧹 Служебные сообщения в чате"),
        # 29.09: сверка состава всех привязанных чатов по кнопке (колонка «В чате» в таблице,
        # экраны «не в чате»); работает и при выключенном учёте — явное действие менеджера.
        # 28.10: без подключённого чата кнопки нет (`_ROW_VISIBLE_IF`).
        ("screen", "admin_chat_reconcile", "🔄 Сверить состав чата"),
        ("group", "chat"),
        # Тексты личных сообщений о сверке после привязки чата (domain/settings/chat_fields.py).
        # Группа system в раздел не возвращается: владелец экрана больше не выводится из SECTIONS.
        ("group", "chat_bind_texts"),
        ("group", "vk"),
    ]),
]

_SECTION_LABELS = {token: label for token, label, _ in SECTIONS}

# Одна человеческая строка под заголовком: зачем сюда заходят. Без кодов, токенов и
# английских терминов (CLAUDE.md: «мы делаем бота для людей, не для прогеров»).
_SECTION_HINTS = {
    "event": "Название, даты, место, контакты, приветствие и фото — то, что делегат видит до регистрации.",
    "form": "Какие вопросы задаём при регистрации и как они выглядят.",
    "apps": "Очередь заявок и всё, что делегат видит после подачи.",
    "pay": "Чеки делегатов, реквизиты, сроки и напоминания об оплате.",
    "comms": "Рассылки и опросы — всё, что уходит делегатам разом.",
    "game": "Задания, проверка сдач, волны и баллы.",
    "amb": "Команда амбассадоров: вход и места, кандидаты, баллы за приглашённых, ступени, исключения. Кто ответил «да» в анкете — фильтр в «Кандидаты и команда», команда видна и когда в команду берут сразу. Выключенное свёрнуто, данные сохранены.",
    "data": "Статистика, выгрузки и Google-таблица.",
    "manage": "Города, роли, оформление и запуск нового сезона.",
}


def sheet_url() -> str:
    from services.sheets.sheet_target import sheet_url as _url  # тот же резолвер, что у записи в лист
    return _url()


def row_callback(row: tuple) -> str:
    """callback_data строки раздела — и для фильтра прав, и для теста покрытия."""
    if row[0] == "group":
        return f"settings_group:{row[1]}"
    return row[1]


def _declared_rows(token: str) -> list[tuple]:
    for tok, _label, rows in SECTIONS:
        if tok == token:
            return list(rows)
    return []


def section_rows(token: str) -> list[tuple]:
    """Объявленные строки раздела + динамическая группа «📦 Прочие» в «🔧 Управление».

    Leftover-safety: `_settings_group_keys("misc")` собирает ключи, не попавшие ни в одну
    объявленную группу. Без этой строки перекладка ключей между группами могла бы тихо
    спрятать настройку от менеджера — она осталась бы в реестре, но исчезла бы с экранов."""
    rows = _declared_rows(token)
    if token == "manage":
        from handlers.settings.admin_settings import _settings_group_keys  # ленивый шов (см. docstring)
        if _settings_group_keys("misc"):
            rows.append(("group", "misc"))
    return rows


def section_of(callback_data: str) -> str | None:
    """Токен раздела, в котором объявлена строка с таким `callback_data`, или `None`.

    Это ЕДИНСТВЕННЫЙ ответ на вопрос «в какой раздел ведёт „← Назад“ с этого экрана», и он
    выведен ИЗ `SECTIONS`. Второй карты «кнопка -> раздел» в проекте нет и не будет — тот же
    инвариант, что и «нет второй карты кнопка -> право» (D-01/D-15): литеральный словарь
    разъехался бы с реестром при первом же переезде кнопки, и менеджер уехал бы «назад» в
    чужой раздел.

    Строка-группа матчится двумя способами сразу: и по полному `settings_group:{g}` (так
    выглядит кнопка), и по голому `g` (так группа зовётся внутри экрана группы)."""
    # «Прочие» рождаются в `section_rows("manage")` условно и в самом `SECTIONS` не объявлены —
    # обходом реестра их не найти, поэтому единственное исключение живёт здесь.
    if callback_data in ("misc", "settings_group:misc"):
        return "manage"
    for token, _label, rows in SECTIONS:
        for row in rows:
            if row_callback(row) == callback_data:
                return token
            if row[0] == "group" and row[1] == callback_data:
                return token
    return None


def back_button(callback_data: str, text: str = "← Назад") -> InlineKeyboardButton:
    """Кнопка возврата в РАЗДЕЛ-владелец экрана `callback_data`.

    Подпись по умолчанию — просто «← Назад»: старая подпись про возврат в настройки больше
    не описывает результат нажатия, кнопка ведёт в раздел (CLAUDE.md: подпись говорит, что
    произойдёт).

    T-20-11: неизвестный `callback_data` даёт запасной `admin_menu` (существующий корень) —
    тупика и необработанного callback'а не возникает ни при какой раскладке.

    T-20-10: это только навигация. При открытии раздела `show_admin_section` заново резолвит
    права и фильтрует строки, а каждый реальный callback проверяет `CapabilityMiddleware`."""
    token = section_of(callback_data)
    return InlineKeyboardButton(text=text, callback_data=f"admin_sec:{token}" if token else "admin_menu")


# Подзаголовки внутри «🤝 Амбассадоры»: строки группируются по смыслу, логика кнопок та же.
# Группа без единой доступной строки не рисуется вместе с заголовком. Выключенные отбор и
# ступени прячут свои кнопки уже после этой группировки — в одну строку «выключено».
AMB_SEPARATOR_CALLBACK = "amb_sep"
_AMB_SUBGROUPS = (
    ("Общее", ("admin_amb_points", "ambt_excl_list:0", "admin_amb_attach")),
    ("Команда и волны", ("admin_amb_entry", "admin_amb_candidates")),
    ("Ступени", ("admin_amb_tiers",)),
)


def _sep(label: str) -> tuple:
    return ("sep", f"── {label} ──")


def _amb_rows_with_separators(rows: list[tuple]) -> list[tuple]:
    by_cb = {row_callback(r): r for r in rows}
    placed = {cb for _, cbs in _AMB_SUBGROUPS for cb in cbs}
    out: list[tuple] = []
    for label, cbs in _AMB_SUBGROUPS:
        group = [by_cb[cb] for cb in cbs if cb in by_cb]
        if group:
            out += [_sep(label), *group]
    return out + [r for r in rows if row_callback(r) not in placed]  # новая строка не теряется


async def owner_back_button(callback_data: str, text: str = "← Назад") -> InlineKeyboardButton:
    """Возврат в раздел-владелец. Волны ведут в «🎮 Геймификация», ступени и баллы — в «🤝 Амбассадоры»."""
    return back_button(callback_data, text)


# Экран, на который приземляется старая кнопка «⚙️ Настройки форума» (callback `admin_settings`)
# из клавиатур, отрисованных ДО фазы 20 и живущих в чатах вечно (D-03), — и он же экран
# возврата, когда подсказки «откуда пришли» нет вовсе. Объявлен ОДИН раз: и `show_admin_settings`,
# и ветка КОРЕНЬ резолвера ниже берут текст отсюда, иначе две формулировки разъедутся.
SETTINGS_MOVED_TEXT = (
    "⚙️ <b>Настройки форума</b>\n\n"
    "Настройки переехали внутрь разделов: открой раздел — операции сверху, настройки ниже."
)


async def settings_return_screen(
    admin_id: int,
    *,
    callback_data: str | None = None,
    setting_key: str | None = None,
    group_token: str | None = None,
    return_to: tuple[str, str] | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    """ЕДИНСТВЕННЫЙ ответ на вопрос «куда вернуть менеджера ПОСЛЕ действия».

    0. `return_to=(callback_data, подпись)` — правку открыл свой экран (SOS, тексты теста,
       запись на сессии, отзыв о сессии) и положил себя в данные FSM (`return_cb`): его
       перерисовывает свой обработчик, поэтому возвращаем кнопкой на него, а не экраном группы
       реестра, где кнопки этой правки нет.

    Возвращает ПАРУ (текст, клавиатура): экран возврата меняет и то, и другое, поэтому
    вызывающий делает `text, kb = await settings_return_screen(...)` и один edit_text/answer.

    Порядок разрешения (первое совпадение выигрывает); каждый шаг выведен из уже существующих
    реестров — второй карты «кнопка -> экран» в проекте нет и не будет (D-01/D-15):

    1. Названа существующая ГРУППА настроек (явно через `group_token` или по ключу настройки
       через `_group_of_setting_key`) -> экран группы. Обоснование: кнопки `settings_edit:` /
       `settings_photo:` / `settings_file:` живут ТОЛЬКО на экране группы, значит менеджер
       правил значение именно оттуда, и возврат на уровень раздела отбросил бы его на шаг
       назад посреди работы. Путь наверх остаётся: «← Назад» экрана группы ведёт в раздел.
    2. `callback_data` объявлен строкой раздела (`section_of` вернул токен) -> экран РАЗДЕЛА.
       Это путь всех тумблеров: тумблер — строка раздела, значит менеджер был на разделе.
       Решает тот же `section_screen`, что и открытие раздела по кнопке, — один предикат
       «раздел показуем» на весь проект. Если права на раздел отозвали между нажатием и
       перерисовкой, шаг проваливается в шаг 3 и менеджер приземляется в корне: титульный
       экран раздела с единственной кнопкой «← Назад» был бы хуже.
    3. Иначе -> КОРЕНЬ разделов с объяснением переезда. Тупика не бывает ни при какой
       раскладке — тот же принцип запасного выхода, что у `back_button` (T-20-11).

    Шага «экран» здесь НЕТ и не будет: перерисовать под-экран (например «🧾 PDF согласий»)
    резолвер не может — под-экран строит свой хендлер, а реестра «callback_data -> экран» в
    проекте нет и заводить его значило бы завести вторую карту (D-01/D-15). Поэтому
    `callback_data="admin_consent_pdfs"` даёт шаг 2 и возвращает в раздел-владелец экрана,
    «📝 Анкета». Менеджер, загружающий пять PDF подряд, каждый раз открывает список заново —
    известное ограничение, а не промах перерисовки.

    WR-05: сам резолвер шапку города НЕ читает — ни одного её чтения здесь нет; каждая из
    трёх пар рендера читает шапку ровно один раз внутри себя, как и до фазы."""
    from handlers.settings.admin_settings import (  # ленивый шов (см. docstring модуля)
        SETTINGS_GROUPS, _group_of_setting_key,
        render_settings_group_text, build_settings_group_keyboard,
    )
    from handlers.settings.admin_core import admin_keyboard_for
    from handlers.settings.admin_setup_wizard import pop_return, step_screen

    # Правку поля открыли из «🚀 Первая настройка» — вернуть в тот же шаг мастера (только
    # сохранение этого поля; чужие сохранения и тумблеры идут своим путём).
    wizard_step = pop_return(admin_id, setting_key, callback_data)
    if wizard_step:
        screen = await step_screen(wizard_step, admin_id)
        if screen is not None:
            return screen

    if return_to:
        cb, label = return_to
        return "Готово.", InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label, callback_data=cb)]])
    token = group_token or (_group_of_setting_key(setting_key) if setting_key else None)
    if token and token in {tok for _label, tok, _keys in SETTINGS_GROUPS} | {"misc"}:
        return (await render_settings_group_text(token, admin_id, focus_key=setting_key),
                await build_settings_group_keyboard(token, admin_id, focus_key=setting_key))

    section_token = section_of(callback_data) if callback_data else None
    if section_token:
        screen = await section_screen(admin_id, section_token)
        if screen is not None:
            return screen

    # T-20-18: корень рисуется через `admin_keyboard_for` -> `build_admin_keyboard`, то есть
    # через свежий `resolve_capabilities` (D-05) — человек без прав получит пустую клавиатуру,
    # а не чужой список разделов.
    return SETTINGS_MOVED_TEXT, await admin_keyboard_for(admin_id)


async def op_return_keyboard(admin_id: int, callback_data: str) -> InlineKeyboardMarkup:
    """Клавиатура экрана возврата для ОПЕРАЦИИ (статистика, синхронизация, выгрузки, гейма).

    У операции свой текст — отчёт о проделанной работе, — а вот клавиатура должна быть той же,
    что и у экрана, с которого её запустили. Раньше все они дорисовывали КОРЕНЬ: до фазы 20 это
    и был предыдущий экран, после — нет, и менеджер, запустивший «🔄 Синхронизация» из раздела
    «📊 Данные», вылетал в корень и заходил в раздел заново ради соседней кнопки.

    Второй карты «операция -> экран» не заводим: раздел выводится из `callback_data` тем же
    `settings_return_screen`, что и у тумблеров. Операции за гейтом подтверждения
    (`admin_rebuild_sheet_go`, `admin_dedupe_sheet_go`) называют callback_data СВОЕЙ кнопки в
    разделе — строки `*_go` в `SECTIONS` не объявлены и без этого уводили бы в корень."""
    _text, kb = await settings_return_screen(admin_id, callback_data=callback_data)
    return kb


def visible_rows(token: str, caps: set, is_superadmin: bool) -> list[tuple]:
    """Чистая, синхронная, без I/O (идиома `_private`-хелперов docs/CONVENTIONS.md) — та же
    форма, что у `_visible_menu_rows`. Право строки берётся ЖИВЬЁМ из `ADMIN_CAPS` через
    `required_capability`; второй карты «кнопка -> право» в проекте нет и не будет (D-01/D-15,
    сторож — tests/test_roles_phase8.py::test_menu_has_no_second_map).

    Скрытие строки — удобство, а не защита: `CapabilityMiddleware` проверяет каждый реальный
    callback независимо от того, что вернула эта функция (D-15 требует «И», не «ИЛИ»)."""
    rows = []
    for row in section_rows(token):
        cap = required_capability(callback_data=row_callback(row))
        if cap is None:
            continue  # deny-by-default (D-02): строка без записи в ADMIN_CAPS не рисуется
        if not _holds(caps, cap):
            continue
        if row[0] == "screen_admin" and not is_superadmin:
            continue
        rows.append(row)
    return rows


# Волонтёр двери видит в «Заявках» только эти две строки. Подпись раздела тогда называет
# их, а не очередь заявок, которой у него нет. Любая другая строка — прежняя «📋 Заявки».
_APPS_DESK = ("admin_checkin", "lost_found_new")
_APPS_DESK_HINT = {
    frozenset({"admin_checkin", "lost_found_new"}): "Отметки на входе и найденные вещи.",
    frozenset({"admin_checkin"}): "Отметки на входе.",
    frozenset({"lost_found_new"}): "Найденные вещи.",
}


def apps_desk_face(caps: set, is_superadmin: bool) -> tuple[str, str] | None:
    """Подпись и пояснение, если в разделе видны только отметки и найденные вещи."""
    callbacks = [row_callback(row) for row in visible_rows("apps", caps, is_superadmin)]
    if not callbacks or any(callback not in _APPS_DESK for callback in callbacks):
        return None
    from handlers.settings.admin_core import _ADMIN_MENU_ROWS  # ленивый шов (см. docstring модуля)
    labels = {callback: text for text, callback in _ADMIN_MENU_ROWS}
    parts = [labels.get(callback) for callback in callbacks]
    if any(part is None for part in parts):
        return None
    caption = " · ".join(parts)
    if len(caption) > 64:
        return None
    return caption, _APPS_DESK_HINT.get(frozenset(callbacks), "")


def visible_sections(caps: set, is_superadmin: bool) -> list[tuple[str, str]]:
    """(token, label) разделов, в которых есть хотя бы одна доступная строка. Пустой раздел
    не показывается вовсе — менеджер не должен упираться в экран «здесь ничего нет»."""
    out = []
    for token, label, _rows in SECTIONS:
        if token == "amb" and "moderate_amb" not in caps:
            continue
        if not visible_rows(token, caps, is_superadmin):
            continue
        if token == "apps":
            face = apps_desk_face(caps, is_superadmin)
            if face is not None:
                label = face[0]
        out.append((token, label))
    return out


def render_section_text(token: str, *, label: str | None = None, hint: str | None = None) -> str:
    shown = _SECTION_LABELS.get(token, token) if label is None else label
    shown_hint = _SECTION_HINTS.get(token, "") if hint is None else hint
    return f"<b>{shown}</b>\n\n{shown_hint}" if shown_hint else f"<b>{shown}</b>"


GROUP_IN_SECTION_LABEL = "⚙️ Тексты и настройки"


def section_group_label(section_token: str, group_token: str) -> str:
    """Подпись кнопки группы настроек ВНУТРИ раздела. Три группы («📋 Заявки», «💳 Оплата»,
    «🎮 Геймификация») называются так же, как их раздел, и кнопка с той же подписью прямо
    под заголовком раздела читалась как дубль — менеджеру неясно, что она ведёт в тексты и
    настройки (UAT фазы 20, п.3). Совпала с подписью раздела — подписываем по назначению;
    остальные («🎪 Событие/Медиа», «📝 Регистрация», «🎉 Party»…) остаются своим именем.
    Заголовок экрана самой группы («⚙️ Настройки → 📋 Заявки») не трогаем — там это имя группы."""
    from handlers.settings.admin_settings import _settings_group_label  # ленивый шов (см. docstring модуля)

    label = _settings_group_label(group_token)
    return GROUP_IN_SECTION_LABEL if label == _SECTION_LABELS.get(section_token) else label


async def _chat_bound(_admin_id: int) -> bool:
    # Импорт ленивый: модульный не добавляем — хвост файла регистрирует хендлеры, порядок
    # роутеров фиксирует golden-снапшот.
    from services import chat_tracking

    return bool(await chat_tracking.bound_chats())


# Условные строки раздела: условие не выполнено — строка не рисуется (по образцу `link`
# «📄 Открыть таблицу» без таблицы). Скрытие — только UX, хендлер проверяет сам.
_ROW_VISIBLE_IF = {"admin_chat_reconcile": _chat_bound, "admin_settings_history": can_read_settings_history}


async def build_section_keyboard(
    token: str, admin_id: int, *, caps: set | None = None, header_code=_HEADER_UNSET,
) -> InlineKeyboardMarkup:
    """Клавиатура раздела: шапка города (если модуль городов включён) -> строки раздела в
    объявленном порядке -> «← Назад» в корень.

    Шапка рисуется ТЕМ ЖЕ способом, что в `admin_keyboard_for` (09.3): модуль выключен
    (`code is None`) — строки шапки нет вовсе, паритет с до-фазовым поведением.

    D-05 (свежее чтение прав, без кеша) остаётся значением по умолчанию: не передали `caps` —
    читаем их здесь. Вызывающий, который права УЖЕ прочитал на ЭТОТ ЖЕ рендер (`section_screen`
    решает ими, показывать раздел вообще), передаёт их готовыми: тогда гейт и рендер физически
    не могут разъехаться, а вместо двух чтений подряд остаётся одно. Параметр keyword-only —
    случайно передать третьим позиционным аргументом чужой набор прав нельзя.

    WR-05: шапка города читается ЗДЕСЬ ровно один раз на рендер и передаётся в
    `settings_toggle_rows` готовой. Прежде каждая из двух читала её сама — два независимых
    await по одному ключу внутри сборки ОДНОЙ клавиатуры, и переключение города между ними
    давало экран с шапкой одного города и тумблером регистрации другого."""
    from handlers.settings.admin_core import _ADMIN_MENU_ROWS  # ленивый шов (см. docstring модуля)
    from handlers.settings.admin_settings import settings_toggle_rows

    if caps is None:
        caps = await resolve_capabilities(admin_id)
    rows = visible_rows(token, caps, admin_id in config.ADMIN_IDS)
    if token == "amb":
        rows = _amb_rows_with_separators(rows)
        from handlers.amb.amb_panel import prepare_amb_rows  # ленивый шов: модуль без хендлеров
        rows = await prepare_amb_rows(rows, admin_id, caps)
    op_labels = {callback_data: text for text, callback_data in _ADMIN_MENU_ROWS}
    code = await admin_selected_city(admin_id) if header_code is _HEADER_UNSET else header_code
    toggles = await settings_toggle_rows(admin_id, header_code=code) if any(r[0] == "toggle" for r in rows) else {}

    buttons: list[list[InlineKeyboardButton]] = []
    if code is not None:
        label_text = ALL_CITIES_LABEL if code == ALL_CITIES else f"🏙 Город: {await city_label(code)}"
        # Раздел-источник едет в callback_data: смена города — это контекст ВСЕГО раздела, и
        # после неё менеджер должен остаться в нём, а не оказаться в корне. Голая форма
        # «admin_city_switch» (корень, стейл-клавиатуры) продолжает работать.
        buttons.append([InlineKeyboardButton(text=label_text, callback_data=f"admin_city_switch:{token}")])

    # Строка-сирота (опечатка в реестре, снесённый тумблер) должна быть НЕВИДИМОЙ, а не ронять
    # `show_admin_section` до `callback.answer()` — иначе менеджер получает вечный спиннер.
    for row in rows:
        kind = row[0]
        if kind == "op":
            label = op_labels.get(row[1])
            if label is None:
                logger.warning("Раздел %s: строка без подписи в _ADMIN_MENU_ROWS (%s) — пропущена", token, row[1])
                continue
            buttons.append([InlineKeyboardButton(text=label, callback_data=row[1])])
        elif kind == "link":
            from services.sheets.sheet_target import sheet_id as _sheet_id
            if _sheet_id():  # таблица не задана — кнопку не показываем
                buttons.append([InlineKeyboardButton(text=row[2], url=sheet_url())])
        elif kind in ("screen", "screen_admin"):
            cond = _ROW_VISIBLE_IF.get(row[1])
            if cond is not None and not await cond(admin_id):
                continue
            buttons.append([InlineKeyboardButton(text=row[2], callback_data=row[1])])
        elif kind == "toggle":
            # Проверяем НАЛИЧИЕ ключа, а не истинность: пустой список строк у существующего
            # тумблера легален (тумблер скрыт настройками) и сиротой не является.
            if row[1] not in toggles:
                logger.warning("Раздел %s: тумблер %s не объявлен в settings_toggle_rows — пропущен", token, row[1])
                continue
            if row[1] == "toggle_uni_mode":
                from handlers.settings.admin_settings import UNI_V2_NOTE, uni_controls_hidden_by_v2  # ленивый шов
                if await uni_controls_hidden_by_v2():
                    buttons.append([InlineKeyboardButton(text=UNI_V2_NOTE, callback_data="settings_group_noop")])
                    continue
            buttons.extend(toggles[row[1]])
        elif kind == "group":
            buttons.append([InlineKeyboardButton(text=section_group_label(token, row[1]), callback_data=f"settings_group:{row[1]}")])
        elif kind == "sep":
            buttons.append([InlineKeyboardButton(text=row[1], callback_data=AMB_SEPARATOR_CALLBACK)])

    # «← Назад» ведёт в существующий корень admin_menu — новых callback'ов не заводим.
    buttons.append([InlineKeyboardButton(text="← Назад", callback_data="admin_menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def is_section(token: str | None) -> bool:
    """Есть ли такой раздел. Нужен там, где токен приходит ИЗ callback_data (переключатель
    города несёт в себе раздел-источник): у стейл-кнопки в чате раздел мог быть переименован
    или убран, и такой токен должен тихо уводить в корень, а не в пустой экран."""
    return bool(token) and token in _SECTION_LABELS


async def section_screen(admin_id: int, token: str | None) -> tuple[str, InlineKeyboardMarkup] | None:
    """Пара (текст, клавиатура) экрана раздела — или `None`, если раздела нет либо в нём не
    осталось ни одной доступной строки (права отозвали между нажатием и перерисовкой).

    ОДИН предикат «раздел показуем» на весь проект: и экран раздела, и возврат из
    переключателя города спрашивают здесь, а не каждый по-своему."""
    if not is_section(token):
        return None
    caps = await resolve_capabilities(admin_id)
    if token == "amb" and "moderate_amb" not in caps:
        return None
    if not visible_rows(token, caps, admin_id in config.ADMIN_IDS):
        return None
    text_kw = {}
    if token == "apps":
        face = apps_desk_face(caps, admin_id in config.ADMIN_IDS)
        if face is not None:
            text_kw = {"label": face[0], "hint": face[1]}
    text = render_section_text(token, **text_kw)
    # Quick 260904-dq1: «🌙 Тихие часы: в очереди N» — ТОЛЬКО в разделе «📋 Заявки» и ТОЛЬКО
    # при непустой очереди. render_section_text — синхронная (снапшот-тесты), БД сюда не
    # трогает; счётчик дописывается здесь, после неё.
    if token == "apps":
        from services.comms import quiet_hours
        from handlers.settings.admin_settings_notify import pending_notify_section_text

        header_code = await admin_selected_city(admin_id)
        if "settings" in caps:
            text += "\n\n" + await pending_notify_section_text(header_code)
        pending = await quiet_hours.queued_count()
        if pending > 0:
            text += f"\n\n🌙 Тихие часы: в очереди {pending}"
        return text, await build_section_keyboard(token, admin_id, caps=caps, header_code=header_code)
    return text, await build_section_keyboard(token, admin_id, caps=caps)


@router.callback_query(F.data.startswith("admin_sec:"))
async def show_admin_section(callback: types.CallbackQuery):
    # T-20-03: токен ищется в SECTIONS точным сравнением; неизвестный — алерт и выход, в
    # сообщение пользовательская строка не форматируется никогда.
    token = callback.data.split(":", 1)[1]
    screen = await section_screen(callback.from_user.id, token)
    if screen is None:
        # T-20-04: текст не перечисляет существующие разделы — чужая раскладка не утекает.
        await callback.answer("Раздел недоступен.", show_alert=True)
        return
    text, kb = screen
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()


# Quick 260902-vth: шов «🕓 Журналы в таблицу» — регистрируется ПОСЛЕДНИМ (после всех хендлеров
# этого модуля), чтобы его строка в GOLDEN_SNAPSHOT (tests/test_refac_snapshot_260816.py)
# встала строго в хвосте, а не разъехалась порядком с уже существующими хендлерами раздела.
from handlers.sheets import admin_sheet_logs  # noqa: E402,F401

# Quick 260911-805 (W4-03, D-03): шов «🌙 Тихие часы» — импорт СРАЗУ ПОСЛЕ admin_sheet_logs
# (тот же хвостовой приём), а не в handlers/admin.py: тот модуль на своём документированном
# потолке 915 строк (см. tests/test_module_size_convention_260816.py), и вставка ещё одного
# шва-импорта туда потребовала бы поднимать потолок агрегатора-ядра ради одной строки.
from handlers.comms import admin_quiet_hours  # noqa: E402,F401

# Phase 30 (30-01, A2-08): шов «📝 Анкета» (девять тумблеров «Анкета 2.0») — импорт СРАЗУ ПОСЛЕ
# admin_quiet_hours, тот же хвостовой приём; `handlers.regform.admin_reg_form` читает
# `_toggle_module_setting` из `handlers.settings.admin_settings`, который к этому моменту импорта уже
# полностью определён (admin_settings.py импортирует этот модуль (admin_sections) последним в
# своей собственной хвостовой цепочке). Golden snapshot: tests/test_refac_snapshot_260816.py.
from handlers.regform import admin_reg_form  # noqa: E402,F401

# Квик 260913-16o: шов «подтверждение выключения модерации» — импорт СРАЗУ ПОСЛЕ admin_reg_form,
# тот же хвостовой приём; `handlers.settings.admin_settings_audit` читает `settings_return_screen` отсюда
# ленивым импортом внутри своих хендлеров (обратный порядок загрузки не важен).
from handlers.settings import admin_settings_audit  # noqa: E402,F401

# Phase 30 (30-07, A2-03): шов «📚 Справочники» — импорт СРАЗУ ПОСЛЕ admin_settings_audit, тот
# же хвостовой приём (golden snapshot: tests/test_refac_snapshot_260816.py).
from handlers.settings import admin_lookup  # noqa: E402,F401

# Квик 260914-rgq (RGQ-01): шов «📇 Список заявок» — импорт СРАЗУ ПОСЛЕ admin_lookup, тот же
# хвостовой приём (golden snapshot: tests/test_refac_snapshot_260816.py).
from handlers.applications import admin_app_list  # noqa: E402,F401

# Квик 260919-mlu (Task 3): шов «развилка при смене имени вкладки» — импорт СРАЗУ ПОСЛЕ
# admin_app_list, тот же хвостовой приём (golden snapshot: tests/test_refac_snapshot_260816.py).
from handlers.sheets import admin_sheet_tabs  # noqa: E402,F401

# Phase 31 (31-08, D-09/D-15): шов «🚫 Правила автоотказа» — импорт СРАЗУ ПОСЛЕ admin_sheet_tabs,
# тот же хвостовой приём (golden snapshot: tests/test_refac_snapshot_260816.py).
from handlers.applications import admin_reject_rules  # noqa: E402,F401

# Квик 260923 (AUTOREJ-REPORT, D-I): шов «📊 Отчётность автоотказа» — импорт СРАЗУ ПОСЛЕ
# admin_reject_rules, тот же хвостовой приём (golden snapshot: tests/test_refac_snapshot_260816.py).
from handlers.applications import admin_reject_reports  # noqa: E402,F401

# Ретро-применение правил автоотказа к поданным заявкам — тот же хвостовой приём.
from handlers.applications import admin_reject_retro  # noqa: E402,F401

# Форум-ночь п.4 (расписание форума в боте): шов «🗓 Программа форума» — импорт СРАЗУ ПОСЛЕ
# admin_reject_reports, тот же хвостовой приём (golden snapshot: tests/test_refac_snapshot_260816.py).
from handlers.forum import admin_program  # noqa: E402,F401

# Лист ожидания заявок — тот же хвостовой приём, снимок хендлеров только дописывается.
from handlers.applications import admin_waitlist  # noqa: E402,F401
from handlers import admin_interviews  # noqa: E402,F401
# «✅ Готовность к форуму»: шов чек-листа ненастроенного — импорт СРАЗУ ПОСЛЕ admin_program, тот же
# хвостовой приём (golden snapshot: tests/test_refac_snapshot_260816.py).
from handlers.settings import admin_readiness  # noqa: E402,F401
from handlers.settings import admin_settings_history  # noqa: E402,F401
