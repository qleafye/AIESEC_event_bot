import logging
from aiogram.types import ReplyKeyboardMarkup, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import ReplyKeyboardBuilder, InlineKeyboardBuilder
from config import config
from database.db import get_stored_lang, get_user, has_faq_for_city, has_important_today
from services.infra.timeutil import msk_now
from domain.settings.schema import get_setting_typed
from domain.cities import default_city_code, get_setting_typed_for_city, cities_module_on, normalize_city
# Квик 260912 (W5, Задача 2/3): i18n_ui_en — литеральный модуль-словарь, ни одного импорта
# проекта (инвариант), цикла тут нет. services.i18n.i18n — aiogram-free/handlers-free (см. его
# докстринг), тоже без цикла.
from domain.i18n.ui_en import MENU_EN
from services.i18n.i18n import resolve_lang
# Подписи кнопок меню — настройки; CONFERENCE_MENU_LABELS/LEGACY_MENU_TEXTS реэкспортом
# (на них ссылаются старые импорты).
from keyboards.menu_dynamic import (  # noqa: F401
    CONFERENCE_MENU_LABELS, LEGACY_MENU_TEXTS, STATIC_MENU_TEXTS, caption_for,
)
# Phase 21 (21-01, FORM-SYNC-01): литеральные списки вариантов ответа живут в корневом
# aiogram-free domain/regform/options.py — общая точка правды для бота (эти клавиатуры) и будущего
# Mini App (reg_engine.step_spec()). Сами клавиатуры (ReplyKeyboardBuilder, add_other/
# add_skip, порядок kb.adjust(...)) остаются здесь без изменений.
from domain.regform.options import (
    DEFAULT_SOURCE_OPTIONS,
    EDUCATION_STATUS_OPTIONS,
    COURSE_OPTIONS,
    DEPARTMENT_OPTIONS,
    AIESEC_ROLE_OPTIONS,
    ENGLISH_LEVEL_OPTIONS,
    ARRIVAL_OPTIONS,
    HOUSING_OPTIONS,
    POSITION_OPTIONS,
    ATTENDANCE_FORMAT_OPTIONS,
    INFORMAL_DAY_OPTIONS,
    LOCAL_COMMITTEE_OPTIONS,
    YES_NO_OPTIONS,
)

logger = logging.getLogger(__name__)

# --- Main Menu ---

MENU_BUTTONS = [
    ("menu_referral", "🔗 Моя реферальная ссылка"),
    ("menu_invites", "👥 Мои приглашённые"),
    ("menu_info", "ℹ️ Информация о форуме"),
    # D-29 (владелец 24.09): одна кнопка вместо двух — было menu_program (статичное фото) +
    # menu_schedule (интерактивная программа сессий, handlers/forum/program.py). Ключ/подпись
    # оставлены старые (уже настроены у менеджеров), интерактивная программа стала запасным
    # видом ВНУТРИ handlers/user_actions.py::show_program, когда фото не загружено. Гейт ниже
    # (program_on = фото ЕСТЬ или у города есть хоть одна сессия) — тот же приём, что раньше
    # был только у menu_schedule (`has_program_sessions_for_city`).
    ("menu_program", "📅 Программа форума"),
    # Запись на сессии и тест компетенций: подпись настраивается по городу
    # (keyboards.menu_dynamic.caption_for), здесь — дефолт для входного матчинга и реестра.
    # Вторые гейты: модуль записи включён / у города есть активный тест.
    ("menu_session_enroll", "📅 Запись на сессии"),
    ("menu_quiz", "🧭 Тест"),
    ("menu_speakers", "🗣 Спикеры"),
    ("menu_contacts", "📞 Контакты"),
    ("menu_question", "❓ Задать вопрос"),
    # Quick 260906-8uq (FAQ-01..06): рядом с «Задать вопрос» — экран готовых ответов.
    # Дополнительный гейт ниже (`has_faq_for_city`) прячет кнопку, пока в FAQ нет ни одного
    # включённого пункта, — тот же приём, что у menu_miniapp (T-19-54).
    ("menu_faq", "❓ Частые вопросы"),
    ("menu_coins", "🪙 Мои баллы"),
    ("menu_game_tasks", "🎯 Задания"),
    # Phase 19 (D-10): текстовая reply-кнопка «📱 Приложение» — НЕ web_app-кнопка (Pitfall 1:
    # KeyboardButton(web_app=...) даёт simple web view без initData, делегат не
    # аутентифицируется). Хендлер `handlers/user_actions.py::open_miniapp_button` отвечает
    # сообщением с inline web_app-кнопкой; там initData полный.
    ("menu_miniapp", "📱 Приложение"),
    # Phase 27 (27-04, LANG-01): переключатель языка анкеты в главном меню. Default этого
    # ключа — "off" (единственное исключение из конвенции menu_* default "on", см.
    # domain/settings/schema.py) И доп. гейт ниже (тот же приём, что у menu_miniapp/menu_faq):
    # кнопка не появится ни от одного включения по отдельности — нужны оба, менеджер
    # включает модуль («📝 Анкета» → «Английский язык анкеты») и саму кнопку («🔘 Кнопки
    # меню»), иначе тап по показанной, но мёртвой кнопке (модуль ещё выключен) был бы
    # нарушением «бот для людей».
    ("menu_lang", "🌐 Язык / Language"),
    # Квик 260923 (форум-чекин, D-03): личный QR одобренного делегата — та же форма записи,
    # что и у menu_miniapp выше (двойной гейт: своя видимость menu_checkin_qr + модуль
    # checkin_qr_enabled, см. get_main_menu_kb ниже).
    ("menu_checkin_qr", "🎟 Мой QR"),
    # Форум-ночь п.7 (D-XX, «❗ Важное»): список важных рассылок делегату за сегодня. Гейт
    # ниже (has_important_today) прячет кнопку, пока сегодня для этого делегата не было ни
    # одной важной рассылки — тот же приём, что у menu_faq/menu_checkin_qr.
    ("menu_important", "❗ Важное"),
    # Форум-ночь п.8 (идея №19, SOS): кнопка видна только в дни форума города — гейт ниже
    # (services.sos.is_sos_active_for_city), тот же приём, что у menu_schedule/menu_important.
    ("menu_sos", "🆘 SOS"),
    # Владелец 09.10: правка поданной анкеты прямо из чата — тот же вход, что `/start edit`.
    # Второй гейт ниже: только делегату с анкетой этого сезона, пока `edit_gate` разрешает.
    ("menu_edit_anketa", "✏️ Изменить анкету"),
]

# Подписи кнопок — настройки (`keyboards/menu_dynamic.py::MENU_LABEL_KEYS`), литералы выше —
# только порядок и дефолты для экрана тумблеров (совпадение с дефолтами реестра сторожит
# tests/test_menu_labels_settings.py).

# Подписи, известные без чтения БД (дефолт + английская версия, конференционные, старые с
# закэшированных клавиатур) — для синхронных сверок (сторож ввода настроек, проверка
# совпадения подписей). Хендлеры меню узнают кнопку фильтром `menu_dynamic.MenuButton`:
# он видит ещё и подписи, которые менеджер настроил.
MENU_TEXTS: dict[str, frozenset[str]] = dict(STATIC_MENU_TEXTS)

# «Дойду» / «Не дойду» — не пункт «Кнопок меню», только у одобренного. Обе языка
# лежат здесь, чтобы английская клавиатура узнавалась и тап не записался в настройку.
COMING_YES_RU = "Дойду"
COMING_NO_RU = "Не дойду"
COMING_YES_EN = "I'll come"
COMING_NO_EN = "I won't come"
MENU_TEXTS["coming_reply"] = frozenset({
    COMING_YES_RU, COMING_NO_RU, COMING_YES_EN, COMING_NO_EN,
})

# Идея №1 бэклога чек-ина (режим «день форума», services/forum/forum_day_menu.py): пока для города
# делегата идёт форум, эти четыре кнопки (если каждая и так прошла СВОЙ обычный гейт — сама
# константа НИЧЕГО не включает и не выключает) поднимаются наверх меню в этом порядке, всё
# остальное сдвигается вниз БЕЗ сокрытия (см. get_main_menu_kb).
FORUM_DAY_MENU_PRIORITY_KEYS: tuple[str, ...] = (
    "menu_checkin_qr", "menu_program", "menu_important", "menu_sos",
)

# quick-260916: inline (not reply-keyboard) caption sent alongside the delegate's welcome-back
# message to an admin — single source shared with handlers/registration.py so the literal is
# never typed twice; see ADMIN_MISC_BUTTON_TEXTS below for why it matters outside registration.
ADMIN_REREG_BUTTON_TEXT = "\U0001f504 Пройти регистрацию заново"

# quick-260916: captions that LOOK like a button tap but have no downstream `F.text` handler
# (e.g. the admin-rereg button above is inline-only — a callback_query, never a text message).
# Kept separate from `all_menu_button_texts()`: an admin settings guard that sees one of THESE
# strings can only refuse to save it and explain, never "let the real handler run".
ADMIN_MISC_BUTTON_TEXTS: frozenset[str] = frozenset({ADMIN_REREG_BUTTON_TEXT})


def all_menu_button_texts() -> frozenset[str]:
    """Every caption the persistent main-menu reply keyboard can show right now, RU+EN,
    flattened into one set. Single source of truth used both to BUILD the keyboard (via
    MENU_TEXTS above) and to GUARD against silently saving a stray button tap as free text
    elsewhere (handlers/settings/admin_settings.py::settings_edit_value) — the admin's reply keyboard
    stays the main menu while they type a setting value (settings edit never sends its own
    reply keyboard), so a habitual tap on e.g. "🪙 Мои монеты" sends its caption here as a
    normal text message."""
    texts: set[str] = set()
    for values in MENU_TEXTS.values():
        texts |= set(values)
    return frozenset(texts)


async def get_main_menu_kb(telegram_id: int | None = None) -> ReplyKeyboardMarkup:
    # Квик 260912 (W5, Задача 3): lang_module_on резолвится ПЕРВЫМ (раньше жил ниже, рядом с
    # miniapp_on/faq_on) — он нужен, чтобы решить, требуется ли единый `get_user` ниже, наравне
    # с cities_module_on(). Каждый резолв — в своём try/except, тот же fail-soft идиом, что и
    # остальные в этой функции: сбой чтения значит «нет перевода/города», меню цело.
    lang_module_on = False
    try:
        lang_module_on = await get_setting_typed("delegate_lang_enabled") == "on"
    except Exception as e:
        logger.error(f"get_main_menu_kb: delegate_lang_enabled resolve failed: {e}")
        lang_module_on = False

    cities_on = False
    try:
        cities_on = await cities_module_on()
    except Exception as e:
        logger.error(f"get_main_menu_kb: cities_module_on resolve failed: {e}")
        cities_on = False

    # Один `get_user` на ВСЕ резолвы ниже (город + язык + делегация вуза) — не три отдельных
    # чтения. Нет telegram_id (legacy-тесты, зовущие get_main_menu_kb() голым) — `get_user`
    # не зовётся вовсе. Делегации вузов (D-08): раньше чтение шло только при включённых
    # городах/языке; теперь всегда при telegram_id — иначе гейт игры ниже не узнал бы делегата.
    user = None
    if telegram_id is not None:
        try:
            user = await get_user(telegram_id)
        except Exception as e:
            logger.error(f"get_main_menu_kb: get_user failed for {telegram_id}: {e}")
            user = None

    # Делегации вузов (D-08): по умолчанию без игры — у делегата вуза кнопки монет/заданий
    # прячутся, пока менеджер не включил «🎮 Геймификация для делегатов». Рейтинг чата не
    # трогаем. Fail-soft: сбой чтения = кнопки на месте, меню важнее гейта.
    game_hidden = False
    try:
        if user and user.get("delegation"):
            game_hidden = (await get_setting_typed("delegation_game_enabled")) != "on"
    except Exception as e:
        logger.error(f"get_main_menu_kb: delegation game gate resolve failed: {e}")
        game_hidden = False

    # Phase 09.2 (B): city resolve failure must not break the menu -- buttons matter more than
    # the city, so it fails soft to code=None (global values), same idiom as
    # handlers/user_actions.py::show_game_tasks.
    code = None
    try:
        if cities_on:
            code = normalize_city(user.get("event_city") if user else None)
    except Exception as e:
        logger.error(f"get_main_menu_kb: city resolve failed for {telegram_id}: {e}")
        code = None

    # Квик 260912 (W5, Задача 3): язык делегата резолвится ровно как везде в проекте --
    # `services.i18n.i18n.resolve_lang`, `language_code` клиента здесь намеренно не передаётся
    # (D-06 уже отработал на /start, здесь ничего не угадываем повторно). Исход "ask"
    # (модуль включён, выбор ещё не сохранён) трактуется как "ru" -- то же самое, что и любая
    # ошибка резолюции: меню важнее языка.
    lang = "ru"
    try:
        if lang_module_on:
            stored_lang = user.get("lang") if user else None
            # До подачи анкеты выбор лежит в reg_started, не в users.
            if stored_lang not in ("ru", "en") and telegram_id is not None:
                stored_lang = await get_stored_lang(telegram_id)
            if resolve_lang(True, stored_lang, None) == "en":
                lang = "en"
    except Exception as e:
        logger.error(f"get_main_menu_kb: lang resolve failed for {telegram_id}: {e}")
        lang = "ru"

    # Phase 19 (D-10, WR-05): miniapp_enabled resolved ONCE before the loop (same idiom as the
    # city code above) -- a single extra DB read per menu render, not one per button. Fail-soft:
    # a read failure means "no button", never a broken menu.
    miniapp_on = False
    try:
        # Выключенное приложение закрыто делегатам — у персонала кнопка остаётся.
        from services.access.miniapp_access import miniapp_open_for
        miniapp_on = await miniapp_open_for(telegram_id)
        # «Только менеджерам»: пункта в меню нет ни у кого — менеджеру хватает кнопки меню чата и /admin.
        if miniapp_on and await get_setting_typed("miniapp_staff_only") == "on":
            miniapp_on = False
    except Exception as e:
        logger.error(f"get_main_menu_kb: miniapp_enabled resolve failed: {e}")
        miniapp_on = False

    # Quick 260906-8uq (FAQ-01..06, T-19-54 idiom): one extra read before the loop -- fail-soft
    # (a read error means "no button", never a broken menu), same shape as miniapp_on above.
    faq_on = False
    try:
        faq_on = await has_faq_for_city(code)
    except Exception as e:
        logger.error(f"get_main_menu_kb: has_faq_for_city resolve failed for {telegram_id}: {e}")
        faq_on = False

    # Квик 260923 (форум-чекин, D-03): checkin_qr_enabled — тот же приём, что и miniapp_on
    # выше (одно чтение до цикла, fail-soft к False). Проверка «одобрена ли заявка» здесь
    # НЕ делается — это гейт клика (handlers/user_actions.py::ensure_registered), не гейт
    # видимости кнопки, тот же баланс "лишнее чтение user" vs "менеджер выключил", что у
    # прочих module-флагов этой функции.
    checkin_qr_on = False
    try:
        checkin_qr_on = await get_setting_typed("checkin_qr_enabled") == "on"
    except Exception as e:
        logger.error(f"get_main_menu_kb: checkin_qr_enabled resolve failed: {e}")
        checkin_qr_on = False

    # Тип события — одно чтение до цикла, fail-soft к форумным подписям.
    conference = False
    try:
        conference = await get_setting_typed("event_type") == "conference"
    except Exception as e:
        logger.error(f"get_main_menu_kb: event_type resolve failed: {e}")
        conference = False

    # D-29 (объединённая кнопка «📅 Программа форума»): кнопка видна, пока есть ЧТО показать —
    # фото (СВОЙ per_city файл ИЛИ общий, «если загружено») ИЛИ у города делегата есть хотя бы
    # одна сессия программы (запасной текстовый вид). `code` — `None`, когда модуль городов
    # выключен (см. выше), но у сессий/фото «нет города» не бывает — `has_program_content`
    # сама резолвит `default_city_code()` (тот же однocity-фоллбэк, что использует админский
    # экран `handlers/forum/admin_program.py._resolve_city_for_screen`). Одна проверка вместо двух
    # независимых — см. `services.forum.program.has_program_content` docstring.
    program_photo_on = False
    try:
        from services.forum.program import has_program_content
        program_photo_on = await has_program_content(code)
    except Exception as e:
        logger.error(f"get_main_menu_kb: has_program_content resolve failed: {e}")
        program_photo_on = False

    schedule_on = program_photo_on

    # Форум-ночь п.7 («❗ Важное»): кнопка только пока сегодня БЫЛА хоть одна важная рассылка
    # этому делегату (database.db.has_important_today) — тот же приём, что у schedule_on выше.
    # Нет telegram_id (легаси-вызов без аргумента) -> нечего проверять, кнопки не будет.
    important_on = False
    if telegram_id is not None:
        try:
            important_on = await has_important_today(telegram_id, msk_now().strftime("%Y-%m-%d"))
        except Exception as e:
            logger.error(f"get_main_menu_kb: has_important_today resolve failed for {telegram_id}: {e}")
            important_on = False

    # Форум-ночь п.8 (идея №19, SOS): кнопка только в дни форума города — тот же приём, что
    # schedule_on выше (единственное чтение до цикла, fail-soft к False, город без фолбэка на
    # default_city_code() не бывает — SOS привязывается к конкретному чату конкретного города).
    sos_on = False
    try:
        sos_city = code if code is not None else default_city_code()
        from services.sos import is_sos_active_for_city
        sos_on = await is_sos_active_for_city(sos_city)
    except Exception as e:
        logger.error(f"get_main_menu_kb: is_sos_active_for_city resolve failed for {telegram_id}: {e}")
        sos_on = False

    # Идея №1 бэклога чек-ина (режим «день форума»): тот же приём, что sos_on выше — одно
    # чтение до цикла, fail-soft к False (сбой резолва = обычный порядок меню, кнопки важнее
    # раскладки). Ничего не прячет и не показывает сама по себе — только переставляет ниже
    # уже собранный список кнопок, прошедших свои обычные гейты.
    forum_day_on = False
    try:
        forum_day_city = code if code is not None else default_city_code()
        from services.forum.forum_day_menu import is_forum_day_menu_active_for_city
        forum_day_on = await is_forum_day_menu_active_for_city(forum_day_city)
    except Exception as e:
        logger.error(f"get_main_menu_kb: is_forum_day_menu_active_for_city resolve failed for {telegram_id}: {e}")
        forum_day_on = False

    # Запись на сессии / тест: вторые гейты, одно чтение до цикла, fail-soft к «скрыть».
    enroll_on = False
    quiz_on = False
    try:
        enroll_city = code if code is not None else default_city_code()
        from services.forum.session_enroll import module_enabled as _enroll_enabled
        enroll_on = await _enroll_enabled(enroll_city)
        from database.quiz_db import active_quiz_for_city
        quiz_on = await active_quiz_for_city(enroll_city) is not None
    except Exception as e:
        logger.error(f"get_main_menu_kb: enroll/quiz gates resolve failed for {telegram_id}: {e}")

    # «✏️ Изменить анкету»: анкета этого сезона подана и не отклонена, и правило правки
    # (reg_edit_policy.edit_gate, тот же гейт, что у `/start edit`) её сейчас разрешает.
    edit_on = False
    try:
        import domain.regform.engine as reg_engine
        _season = await get_setting_typed("event_season") or None
        # Тот же сезон, что сверяет ветка правки в cmd_start, иначе кнопка ведёт в пустое меню.
        if ((user.get("season") or None) == _season
                and reg_engine.has_submitted_anketa(user, _season)):
            from services.registration import reg_edit_policy
            edit_on, _ = await reg_edit_policy.edit_gate(user)
    except Exception as e:
        logger.error(f"get_main_menu_kb: edit gate resolve failed for {telegram_id}: {e}")
        edit_on = False

    # Подписи кнопок — настройки по городу (keyboards/menu_dynamic.caption_for). Город для
    # подписи — тот же фолбэк, что у гейтов записи/теста выше; EN — рукописный MENU_EN для
    # стандартных подписей и ручной перевод менеджера для своих (машинный не берём: его не
    # узнал бы фильтр нажатий, services/bot/menu_labels.py).
    try:
        label_city = code if code is not None else default_city_code()
    except Exception as e:
        logger.error(f"get_main_menu_kb: label city resolve failed: {e}")
        label_city = None
    en_map: dict[str, str] = {}
    if lang == "en":
        from services.bot.menu_labels import manual_en_map
        en_map = await manual_en_map()

    collected: list[tuple[str, str]] = []
    for key, _default_text in MENU_BUTTONS:
        # menu_* is a registry `enum` key (options ["on","off"], default "on") -- the enum
        # branch of `_parse_setting` is `raw if raw else default`, so an unset/empty stored
        # value resolves to "on" exactly like the old `val is None or val == "on"` idiom;
        # any other stored value (including junk) resolves to itself and fails the `== "on"`
        # check, hiding the button exactly as before.
        val = await get_setting_typed_for_city(key, code)
        if val == "on":
            # Phase 19 (D-10, T-19-54): menu_miniapp needs TWO extra gates on top of the
            # ordinary menu toggle — the app itself must be enabled, and a public URL must be
            # configured (empty URL means no entry points exist at all, Pitfall 10). Every
            # other button is untouched by this branch.
            if key == "menu_miniapp" and not (miniapp_on and config.DASHBOARD_PUBLIC_URL):
                continue
            # Quick 260906-8uq: пустой FAQ (ни одного включённого пункта, ни общего, ни
            # своего города) — кнопки нет; появляется сама, как только менеджер завёл первый
            # пункт (has_faq_for_city).
            if key == "menu_faq" and not faq_on:
                continue
            # Делегации вузов (D-08): по умолчанию без игры — делегат вуза не видит монеты и
            # задания, пока тумблер выключен; рейтинг чата не трогаем (см. game_hidden выше).
            if key in ("menu_coins", "menu_game_tasks") and game_hidden:
                continue
            # D-29: вторая половина гейта — сама кнопка value=="on" (уже проверено выше)
            # недостаточна, пока нет ни фото программы, ни хотя бы одной сессии в ней.
            if key == "menu_program" and not (program_photo_on or schedule_on):
                continue
            # Phase 27 (27-04): вторая половина гейта — сама кнопка value=="on" (проверено
            # выше общей веткой `if val == "on"`) недостаточна, пока не включён модуль.
            if key == "menu_lang" and not lang_module_on:
                continue
            # Квик 260923 (форум-чекин, D-03): вторая половина гейта — сама кнопка value=="on"
            # недостаточна, пока менеджер не включил модуль checkin_qr_enabled.
            if key == "menu_checkin_qr" and not checkin_qr_on:
                continue
            # Форум-ночь п.7: вторая половина гейта — сама кнопка value=="on" недостаточна,
            # пока сегодня не было ни одной важной рассылки этому делегату.
            if key == "menu_important" and not important_on:
                continue
            # Форум-ночь п.8 (SOS): вторая половина гейта — сама кнопка value=="on"
            # недостаточна вне дней форума города.
            if key == "menu_sos" and not sos_on:
                continue
            if key == "menu_session_enroll" and not enroll_on:
                continue
            if key == "menu_quiz" and not quiz_on:
                continue
            if key == "menu_edit_anketa" and not edit_on:
                continue
            collected.append((key, await caption_for(
                key, label_city, lang, conference=conference, en_map=en_map)))

    # Идея №1 бэклога чек-ина: в режиме «день форума» четыре приоритетные кнопки (та из них,
    # что вообще прошла свой гейт выше) поднимаются наверх в фиксированном порядке
    # FORUM_DAY_MENU_PRIORITY_KEYS, остальные остаются в прежнем взаимном порядке следом —
    # сдвиг вниз, не скрытие. Вне режима (форум не сегодня, тумблер выключен, сбой резолва)
    # `collected` не трогается — порядок меню байт-в-байт прежний.
    if forum_day_on:
        priority_rank = {k: i for i, k in enumerate(FORUM_DAY_MENU_PRIORITY_KEYS)}
        priority = sorted(
            (item for item in collected if item[0] in priority_rank),
            key=lambda item: priority_rank[item[0]],
        )
        rest = [item for item in collected if item[0] not in priority_rank]
        collected = priority + rest

    kb = ReplyKeyboardBuilder()
    for _key, resolved_text in collected:
        kb.button(text=resolved_text)
    # Persistent "upload receipt" entry — only while the user still owes one.
    # Lazy import avoids a circular import (payment imports get_main_menu_kb); fail-soft.
    if telegram_id is not None:
        try:
            from handlers.payment import should_offer_receipt_upload
            if await should_offer_receipt_upload(telegram_id):
                kb.button(text=await caption_for(
                    "menu_payment", label_city, lang, en_map=en_map))
        except Exception:
            pass
    # «Дойду» / «Не дойду» — только одобренному. Неодобренному кнопок нет.
    # add_user не пишет status: колонка по умолчанию approved, поэтому свежий
    # делегат эти две кнопки видит.
    if user and user.get("status") == "approved":
        if lang == "en":
            kb.button(text=COMING_YES_EN)
            kb.button(text=COMING_NO_EN)
        else:
            kb.button(text=COMING_YES_RU)
            kb.button(text=COMING_NO_RU)
    # Запись на интервью — не пункт «Кнопок меню»: кнопка есть только у того,
    # кому services.interviews.eligible уже разрешает записаться.
    try:
        if user is not None:
            from services.interviews import eligible as _interview_eligible
            if await _interview_eligible(user) is None:
                from services.comms.broadcast_interview import PICK_LABEL
                kb.button(text=PICK_LABEL)
    except Exception as e:
        logger.error(f"get_main_menu_kb: interview button resolve failed: {e}")
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True)

# --- Почему включённая кнопка меню сейчас не видна делегату ---
#
# Один реестр на ВСЕ кнопки со вторым гейтом в `get_main_menu_kb` выше (`if key == ... and
# not ...: continue`): экран «🔘 Кнопки меню» (handlers/regform/admin_reg_config.py) пишет рядом с
# включённой кнопкой «сейчас скрыта: <причина>». Функция получает город (None — общие
# значения) и возвращает причину словами или None (кнопка видна). Новый гейт без записи здесь
# роняет tests/test_admin_checkin_labels_260924.py::test_every_menu_gate_has_hidden_reason.

async def _hidden_miniapp(code: str | None) -> str | None:
    if await get_setting_typed("miniapp_enabled") != "on":
        return "выключено приложение (Mini App) — делегаты кнопку не видят, менеджерам она видна"
    if await get_setting_typed("miniapp_staff_only") == "on":
        return "приложение только для менеджеров — делегаты кнопку не видят"
    if not config.DASHBOARD_PUBLIC_URL:
        return "у приложения не задан адрес — нужен разработчик"
    return None


async def _hidden_faq(code: str | None) -> str | None:
    if await has_faq_for_city(code):
        return None
    return "нет ни одного включённого вопроса в «❓ Частые вопросы»"


async def _hidden_program(code: str | None) -> str | None:
    from services.forum.program import has_program_content  # то же правило, что у делегата
    if await has_program_content(code):
        return None
    return "не загружено фото программы и нет ни одной сессии"


async def _hidden_lang(code: str | None) -> str | None:
    if await get_setting_typed("delegate_lang_enabled") == "on":
        return None
    return "выключен английский язык анкеты — «📝 Анкета» → «🌐 Английский язык анкеты»"


async def _hidden_checkin_qr(code: str | None) -> str | None:
    if await get_setting_typed("checkin_qr_enabled") == "on":
        return None
    return "выключен QR для входа на форум — «🎪 Форум: функции»"


async def _hidden_important(code: str | None) -> str | None:
    from database.db import has_any_important_today
    if await has_any_important_today(msk_now().strftime("%Y-%m-%d")):
        return None
    return "видна делегату только в день, когда ему пришла важная рассылка; сегодня их не было"


async def _hidden_sos(code: str | None) -> str | None:
    from services.sos import is_sos_active_for_city
    from services.applications.reject_rules import forum_date_for
    sos_city = code if code is not None else default_city_code()
    if await is_sos_active_for_city(sos_city):
        return None
    date_str = await forum_date_for(sos_city)
    if date_str is None:
        return "не задана дата форума"
    return f"видна только в дни форума, начало {date_str}"


async def _hidden_session_enroll(code: str | None) -> str | None:
    from services.forum.session_enroll import module_enabled
    if await module_enabled(code if code is not None else default_city_code()):
        return None
    return "модуль записи на сессии выключен"


async def _hidden_quiz(code: str | None) -> str | None:
    from database.quiz_db import active_quiz_for_city
    if await active_quiz_for_city(code if code is not None else default_city_code()):
        return None
    return "тест не включён или в нём нет вопросов"


async def _hidden_edit_anketa(code: str | None) -> str | None:
    if await get_setting_typed_for_city("reg_edit_policy", code) == "never":
        return "правка анкеты запрещена — «📋 Заявки» → «✏️ Правка анкеты делегатом»"
    return None


MENU_HIDDEN_REASONS = {
    "menu_edit_anketa": _hidden_edit_anketa,
    "menu_session_enroll": _hidden_session_enroll,
    "menu_quiz": _hidden_quiz,
    "menu_miniapp": _hidden_miniapp,
    "menu_faq": _hidden_faq,
    "menu_program": _hidden_program,
    "menu_lang": _hidden_lang,
    "menu_checkin_qr": _hidden_checkin_qr,
    "menu_important": _hidden_important,
    "menu_sos": _hidden_sos,
}


async def menu_hidden_reason(key: str, code: str | None) -> str | None:
    """Причина, по которой включённая кнопка `key` сейчас не видна делегату (None — видна
    или у кнопки нет второго гейта). Fail-soft: сбой чтения — без пометки, экран цел."""
    fn = MENU_HIDDEN_REASONS.get(key)
    if fn is None:
        return None
    try:
        return await fn(code)
    except Exception as e:
        logger.error(f"menu_hidden_reason: {key} resolve failed: {e}")
        return None


# --- Registration Keyboards ---

def get_yes_no_kb() -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()
    for opt in YES_NO_OPTIONS:
        kb.button(text=opt)
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)

async def get_source_kb(city_code: str | None = None) -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()
    # REG-02: read through the registry accessor. The registry's list default is None
    # (not DEFAULT_SOURCE_OPTIONS), so the empty->DEFAULT_SOURCE_OPTIONS fallback guard is
    # kept here to preserve exact pre-migration behavior (T-06-11).
    items = await get_setting_typed_for_city("source_options", city_code)
    if not items:
        items = DEFAULT_SOURCE_OPTIONS
    for item in items:
        kb.button(text=item)
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)

def get_education_status_kb(options: list[str] | None = None) -> ReplyKeyboardMarkup:
    """Phase 28 (28-01, R-A3 CONTEXT): `options=None` строит прежние три кнопки байт-в-байт
    (D-06) — вызывающий (handlers/registration.py) передаёт `await reg_engine.options(
    "education_status")`, который сам резолвит реестровый `education_status_options` с
    фолбэком на `EDUCATION_STATUS_OPTIONS`."""
    kb = ReplyKeyboardBuilder()
    for opt in (options if options is not None else EDUCATION_STATUS_OPTIONS):
        kb.button(text=opt)
    kb.adjust(1)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)

def get_local_committee_kb(options: list[str] | None = None) -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()  # options — список из реестра (reg_engine.options), None — стандартный
    for lc in (options if options is not None else LOCAL_COMMITTEE_OPTIONS):
        kb.button(text=lc)
    kb.button(text="Другое")
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)


# --- Conference (RusCo) reg-flow keyboards ---

def get_department_kb(options: list[str] | None = None) -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()  # options — список из реестра (reg_engine.options), None — стандартный
    for d in (options if options is not None else DEPARTMENT_OPTIONS):
        kb.button(text=d)
    kb.button(text="Другое")
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)


def get_aiesec_role_kb(options: list[str] | None = None) -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()  # options — список из реестра (reg_engine.options), None — стандартный
    for r in (options if options is not None else AIESEC_ROLE_OPTIONS):
        kb.button(text=r)
    kb.button(text="Другое")
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)


def get_english_level_kb(options: list[str] | None = None) -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()  # options — список из реестра (reg_engine.options), None — стандартный
    for lvl in (options if options is not None else ENGLISH_LEVEL_OPTIONS):
        kb.button(text=lvl)
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)


def get_arrival_kb() -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()
    for a in ARRIVAL_OPTIONS:
        kb.button(text=a)
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)


def get_housing_kb(options: list[str] | None = None) -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()  # options — список из реестра (reg_engine.options), None — стандартный
    for h in (options if options is not None else HOUSING_OPTIONS):
        kb.button(text=h)
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)

def get_position_kb(options: list[str] | None = None) -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()  # options — список из реестра (reg_engine.options), None — стандартный
    for pos in (options if options is not None else POSITION_OPTIONS):
        kb.button(text=pos)
    kb.button(text="Другое")
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)

def get_attendance_format_kb() -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()
    for opt in ATTENDANCE_FORMAT_OPTIONS:
        kb.button(text=opt)
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)

def get_informal_day_kb() -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()
    for opt in INFORMAL_DAY_OPTIONS:
        kb.button(text=opt)
    kb.adjust(2, 1)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)

def get_course_kb() -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()
    for opt in COURSE_OPTIONS:
        kb.button(text=opt)
    kb.adjust(3, 2, 1)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)

# --- Info & Misc ---

def get_info_submenu_kb() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Дата и время", callback_data="info_date")
    builder.button(text="Место проведения", callback_data="info_place")
    builder.adjust(1)
    return builder.as_markup()

def _normalize_url(raw: str) -> str | None:
    """WR-04: admin contact settings are free text — a bare "@channel" or "vk.com/x" (no
    scheme) makes Telegram reject the whole message with BUTTON_URL_INVALID. Normalize to a
    valid URL; return None when there's nothing usable so the button is simply omitted."""
    if not raw or not raw.strip():
        return None
    raw = raw.strip()
    if raw.startswith(("http://", "https://", "tg://")):
        return raw
    if raw.startswith("@"):
        return f"https://t.me/{raw[1:]}"
    return f"https://{raw}"


def get_socials_kb(tg_url: str, vk_url: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    tg = _normalize_url(tg_url)
    vk = _normalize_url(vk_url)
    if tg:
        builder.button(text="Группа в Telegram", url=tg)
    if vk:
        builder.button(text="Группа во ВКонтакте", url=vk)
    return builder.as_markup()

def get_cancel_kb() -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()
    kb.button(text="Отмена")
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)

def get_confirm_kb() -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()
    kb.button(text="Всё верно")
    kb.button(text="Изменить")
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)

def get_phone_kb() -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()
    kb.button(text="\U0001f4f1 Поделиться контактом", request_contact=True)
    kb.button(text="Пропустить")
    kb.adjust(1)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)

def get_skip_kb() -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()
    kb.button(text="Пропустить")
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)
