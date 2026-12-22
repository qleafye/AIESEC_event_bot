"""Phase 27 (27-05, LANG-02) — перевод делегатской анкеты чата бота НА ОТПРАВКЕ.

Один шов на весь чат: `handlers/registration.py::_safe_answer` (единственная воронка отправки
вопросов, 48 вызовов, `tests/test_registration_send_guard_260816.py`) зовёт `tr_text`/`tr_kb`
из этого модуля НАПРЯМУЮ (импорт вверху `registration.py` — цикла нет, этот модуль НЕ
импортирует `handlers.registration` на уровне модуля, только лениво внутри `say()`). Пять
остальных швов анкеты (`reg_steps`, `reg_flow`, `reg_consent`, `reg_resume`, `reg_handoff`)
зовут `say()` вместо прямого `message.answer(...)` там, где отправка идёт делегату (план
27-05, Задача 2).

`reg_engine` о языках не знает (A-03, 27-CONTEXT.md) — перевод целиком живёт здесь и в
`services/i18n/i18n.py`, ядро анкеты не тронуто.

Идентичность объекта при `lang == "ru"` — ЖЁСТКОЕ требование (как и у `services.i18n.i18n.tr`):
`tr_text`/`tr_kb` отдают ТЕ ЖЕ объекты текста/разметки, а не пересобранные копии — иначе
`test_registration_send_guard_260816.py` (сверяет объекты `is`) и golden-снимки текстов бота
ловят фазу там, где её быть не должно.

Идентичность делегата берётся из `message.chat.id` (не `from_user.id`) — тот же приём, что уже
использует `_stamp_reg_step` в `registration.py` везде по проекту: в приватном чате `chat.id`
делегата совпадает и когда сообщение прислал сам делегат, И когда это `callback.message`,
автором которого formально является бот (`callback.message.from_user` — бот, не делегат).
Это snимает необходимость в трюке подмены `from_user` (`model_copy`) ради одного только
перевода — он остаётся только там, где нужен по другим причинам (mark_reg_started и т.п.).
Для `CallbackQuery` (нет своего `.chat`) идентичность берётся из `callback.from_user.id` —
тот же tapper, что везде в проекте (`record_user_consent(callback.from_user.id, ...)`).
"""
import logging
import re

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from services.i18n import i18n as i18n_service
# REG_LABELS (подписи сводки, "🎖 Позиция в АЙСЕК") и подписи multi-клавиатуры (_multi_kb:
# "✅ "/"▫️ " + вариант) — оба ведущий-символьный префикс поверх слова, который точечный
# словарь UI_EN/tr_map никогда не матчит целиком. Та же функция, что уже решает эту задачу для
# машинного перевода контента (services/i18n/i18n_worker.py) — переиспользуем её и здесь, а не
# заводим вторую копию регулярки.
from services.i18n.i18n_glossary import split_leading_symbols
# Задача 3 (LANG-06): канонизация английской подписи варианта в русский канон ДО
# validate_answer — reg_engine сам о языках не знает (A-03), эти две функции существуют
# РЯДОМ с ним как узкий вход (план 27-04). reg_engine НЕ импортирует handlers ни при каких
# условиях — обратного цикла нет.
# UAT-фикс (стенд, lang=en, 27-05): option_pairs — тот же общий источник для ОБРАТНОЙ задачи —
# канон варианта -> подпись для показа (display_summary_value/display_value_for_step ниже).
# MULTI_CONFIG — определить, какие шаги хранят несколько канонов через ", ".join (см.
# reg_engine.validate_answer, ветка step_type == "multi") и требуют сплита перед переводом.
from domain.regform.engine import option_pairs, canonical_option, MULTI_CONFIG
from domain.regform.event_city import CONFERENCE_CITY_LABEL, FORUM_CITY_LABEL

logger = logging.getLogger(__name__)

# `_ask_step` шлёт f"{p}{prompt}", где `p` — префикс прогресса "(3/9) " (реестр
# reg_show_progress, по умолчанию пуст). Целиком такая строка в карте переводов не найдётся —
# отделяем префикс регуляркой, переводим остаток, склеиваем обратно.
_PROGRESS_RE = re.compile(r"^(\(\d+/\d+\)\s)")


async def ctx_for(message_or_callback) -> tuple[str, dict]:
    """`(lang, tr_map)` для делегата за сообщением/колбэком. Fail-soft (D-04): любая ошибка
    (нет chat/from_user, сбой БД) -> `("ru", {})` — делегат никогда не видит ошибку из-за
    перевода."""
    try:
        chat = getattr(message_or_callback, "chat", None)
        if chat is not None:
            telegram_id = getattr(chat, "id", None)
        else:
            from_user = getattr(message_or_callback, "from_user", None)
            telegram_id = getattr(from_user, "id", None)
        if telegram_id is None:
            return "ru", {}
        return await i18n_service.context(telegram_id)
    except Exception:  # noqa: BLE001 — намеренно широкий fail-soft (D-04)
        logger.error("reg_i18n.ctx_for: сбой контекста перевода", exc_info=True)
        return "ru", {}


def tr_text(text, lang: str, tr_map: dict[str, str]):
    """Перевод текста воронки отправки. `lang == "ru"` -> ТОТ ЖЕ объект `text` (см. докстринг
    модуля). Иначе:
    1. снять префикс прогресса (если есть, `"(3/9) "`);
    2. на остатке снять ведущий эмодзи/символьный префикс (если есть, `split_leading_symbols`
       — REG_LABELS/кнопки multi-шага несут его: «🎖 Позиция в АЙСЕК», «✅ Пропустить»; точечный
       словарь `UI_EN`/`tr_map` целиком такую строку не матчит, см. докстринг модуля
       `services/i18n/i18n_glossary.py`);
    3. перевести ядро через `services.i18n.i18n.tr` (ярус A побеждает всегда, потом `tr_map`, потом
       fail-soft — русский как есть);
    4. склеить оба префикса обратно, без перевода."""
    if lang == "ru" or not isinstance(text, str) or not text:
        return text
    progress_prefix = ""
    rest = text
    match = _PROGRESS_RE.match(text)
    if match:
        progress_prefix = match.group(1)
        rest = text[len(progress_prefix):]
    symbol_prefix, core = split_leading_symbols(rest)
    translated = i18n_service.tr(core, lang, tr_map)
    # «📜 <b>История баллов</b>» режется на префикс «📜 <» и ядро «b>…», которого в карте нет.
    # Полная строка уже лежит в ручном словаре. Попавший перевод содержит эмодзи сам.
    # В UI_EN такие строки не кладём: ярус A закрыл бы правку менеджера и попал бы в EN_TO_RU.
    if translated is core and symbol_prefix:
        whole = i18n_service.tr(rest, lang, tr_map)
        if whole is not rest:
            return f"{progress_prefix}{whole}"
    if not progress_prefix and not symbol_prefix:
        return translated
    return f"{progress_prefix}{symbol_prefix}{translated}"


def _tr_button(button, lang: str, tr_map: dict[str, str]):
    """Переводит ТОЛЬКО `.text` кнопки — `callback_data`/`web_app`/`request_contact` и порядок
    не трогаются ни при каких условиях (переводится надпись, не поведение). Переиспользует
    `tr_text` (та же обработка ведущего эмодзи-префикса, что и у подписей REG_LABELS)."""
    if not isinstance(button, (KeyboardButton, InlineKeyboardButton)):
        return button
    new_text = tr_text(button.text, lang, tr_map)
    if new_text is button.text:
        return button
    return button.model_copy(update={"text": new_text})


def tr_kb(markup, lang: str, tr_map: dict[str, str]):
    """Перевод подписей клавиатуры. `lang == "ru"` или `markup is None` -> ТОТ ЖЕ объект
    (никаких пересборок). Иначе пересобрать `ReplyKeyboardMarkup`/`InlineKeyboardMarkup`,
    переведя только `text` кнопок; всё остальное (`ReplyKeyboardRemove`/`ForceReply`/т.п.) не
    трогается вовсе — эти типы не несут подписей вариантов."""
    if lang == "ru" or markup is None:
        return markup
    if isinstance(markup, ReplyKeyboardMarkup):
        new_rows = [[_tr_button(btn, lang, tr_map) for btn in row] for row in markup.keyboard]
        return markup.model_copy(update={"keyboard": new_rows})
    if isinstance(markup, InlineKeyboardMarkup):
        new_rows = [[_tr_button(btn, lang, tr_map) for btn in row] for row in markup.inline_keyboard]
        return markup.model_copy(update={"inline_keyboard": new_rows})
    return markup


async def tr_for(message_or_callback, text: str) -> str:
    """Перевод одиночной строки для мест, где `_safe_answer` не участвует (`callback.answer(...)`
    всплывающие алерты и подтверждения) — тот же контекст, что `say()`, без похода в
    `registration._safe_answer` (алерты не отправляются через `message.answer`)."""
    lang, tr_map = await ctx_for(message_or_callback)
    return tr_text(text, lang, tr_map)


def tr_fmt(text, lang: str, tr_map: dict[str, str], **subs) -> str:
    """UAT-фикс 27-05 (LANG-02): перевод ШАБЛОНА (с `{step}`/`{total}`/`{count}`-плейсхолдерами)
    СНАЧАЛА, подстановка значений ПОСЛЕ — тот же порядок, что уже был применён точечно для
    `{season}` в `registration.py::cmd_start` (Quick 260906). Нарушение порядка — реальный
    класс бага, найденный стендовым UAT: код подставлял `{step}`/`{total}` в русский шаблон
    ДО перевода (`.replace` прямо в `handlers/reg/reg_resume.py`), из-за чего `src_hash`
    подставленной строки переставал совпадать с хешем исходного шаблона в `tr_map`, и делегат
    с `lang="en"` видел русскую кнопку/текст, хотя перевод шаблона в БД был.

    Подстановка — `.replace("{key}", str(value))` цепочкой, НЕ `.format()` (T-073-03-05: текст
    менеджера может содержать посторонние `{}`, `.format()` на них упал бы). Плейсхолдеры
    переживают машинный перевод сентинелами глоссария (`services/i18n/i18n_glossary.py`), поэтому
    после `tr_text` они остаются в переведённом тексте нетронутыми и годными для `.replace`."""
    translated = tr_text(text, lang, tr_map)
    if not isinstance(translated, str):
        return translated
    for key, value in subs.items():
        translated = translated.replace("{" + key + "}", str(value))
    return translated


def tr_fmt_keyed(setting_key: str, text, lang: str, tr_map: dict[str, str], **subs) -> str:
    """Как `tr_fmt`, но перевод сверяется с ключом реестра.

    Испорченный перевод (`English {typo}`) не уходит на экран: подстановка идёт
    в уже проверенный исходник. `tr_text` сам не меняется."""
    from domain.settings.template_guard import after_translation

    translated = after_translation(setting_key, text, tr_text(text, lang, tr_map))
    if not isinstance(translated, str):
        return translated
    for name, value in subs.items():
        translated = translated.replace("{" + name + "}", str(value))
    return translated


async def canonicalize(message, step_key: str, text, city_code: str | None = None):
    """Английская (или любая другая) подпись варианта -> русский канон, ДО `validate_answer`
    (LANG-06, план 27-05 Задача 3). Общая точка для пяти мест приёма ответа в чате
    (`reg_steps._thin_step`/`_store_choice`/`process_education_status`/`process_work_status`,
    `reg_flow.process_ambassador`) — вместо инлайна `option_pairs`/`canonical_option` в каждом
    (тот же контур, вынесенный в шов, а не продублированный пять раз).

    `canonical_option` вернувший `None` — сигнал «свободный ввод» (шаги с `other_allowed`
    разрешают делегату написать свой вариант): `text` возвращается КАК ЕСТЬ, не пустой строкой.
    Не-`str`/пустой `text` идёт напрямую в `canonical_option` (там же — `None` сразу для
    не-`str`), поведение не меняется, если так и было раньше."""
    lang, tr_map = await ctx_for(message)
    pairs = await option_pairs(step_key, lang, tr_map) if city_code is None else await option_pairs(step_key, lang, tr_map, city_code=city_code)
    canon = canonical_option(pairs, text)
    return canon if canon is not None else text


_MULTI_SEPARATOR = ", "  # reg_engine.validate_answer: step_type == "multi" -> ", ".join(chosen)

# UAT-фикс (стенд, lang=en, 27-05): _build_summary переводит ЛЕЙБЛЫ (`tr_text` на строку
# REG_LABELS/_SUMMARY_FIELD_LABELS), но ЗНАЧЕНИЯ closed-option шагов (город/образование/цель
# участия/...) хранятся русским каноном и раньше уходили в сводку как есть — та же дыра, что
# LANG-06 уже закрыла на ВВОДЕ (canonicalize выше), теперь закрыта и на ВЫВОДЕ. Метка сводки ->
# step_key: единственная точка, где составной label (`reg_engine._SUMMARY_FIELD_LABELS` +
# «Работа»/«Амбассадор», добавленные `summary_fields` построчно) знает, из какого шага он взят —
# summary_fields() отдаёт голые (label, value) без этой информации (T-21-03, движок не знает
# про язык/показ), поэтому связка ведётся здесь, а не в reg_engine.
_SUMMARY_OPTION_STEP_BY_LABEL = {
    "Город": "city",
    "Источник": "source",
    "Лок. комитет": "local_committee",
    "Позиция": "position",
    "Образование": "education_status",
    "ВУЗ": "university",
    "Направление обучения": "study_field",
    "Неформальный день": "informal_day",
    "Формат": "attendance_format",
    "Департамент": "department",
    "Позиция АЙСЕК": "aiesec_role",
    "Аламни/айсекер": "alumni_status",
    "Справка в ВУЗ": "needs_certificate",
    "Английский": "english_level",
    "Приезд": "arrival",
    "Проживание": "housing",
    "Общая кровать": "bed_sharing",
    "Трансфер": "transport",
    "Волонтёр": "volunteer",
    "Цель участия": "goal",
    "Форматы форума": "formats",
    # "Работа" хранит РОВНО "Да"/"Нет" (bool -> литерал, см. reg_engine.summary_fields) — тот же
    # канон, что YES_NO_OPTIONS шага work_status, поэтому option_pairs его тоже переводит.
    "Работа": "work_status",
}

# "Амбассадор"/"Резюме" — синтетические литералы `summary_fields()` (bool -> "Да" без "Нет"-ветки,
# факт вложения файла), НЕ канон варианта шага: AMBASSADOR_OPTIONS = ["Да!", "Пока нет"], "Да"
# среди них не встречается, option_pairs("ambassador", ...) его не найдёт. Переводятся напрямую
# через tr_text (ярус A: "Да"/"Нет" там уже есть) — безопасно ИМЕННО потому, что оба литерала
# синтезированы кодом (bool/факт вложения), никогда не пришли свободным текстом от делегата.
# Значение города события — подпись из реестра (в корпусе через `city_texts`).
_SUMMARY_LITERAL_LABELS = {"Амбассадор", "Резюме", FORUM_CITY_LABEL, CONFERENCE_CITY_LABEL}


async def summary_value_maps(lang: str, tr_map: dict[str, str], city_code: str | None = None) -> dict[str, dict[str, str]]:
    """`{step_key: {канон_ru: подпись}}` для всех closed-option полей сводки — считается ОДИН
    раз за рендер (`_advance`, перед `_build_summary`), не по шагу внутри цикла: `option_pairs`
    читает реестровые option-листы (city_options/source_options/...) через БД, N чтений на
    рендер сводки того же класса проблемы, которую уже решает `load_map` для меток (докстринг
    `services/i18n/i18n.py::load_map`). `lang == "ru"` -> пустой словарь без единого чтения."""
    if lang == "ru":
        return {}
    maps: dict[str, dict[str, str]] = {}
    for step_key in set(_SUMMARY_OPTION_STEP_BY_LABEL.values()):
        pairs = await option_pairs(step_key, lang, tr_map) if city_code is None else await option_pairs(step_key, lang, tr_map, city_code=city_code)
        if pairs:
            maps[step_key] = dict(pairs)
    return maps


def display_summary_value(label: str, value, lang: str, tr_map: dict[str, str],
                           value_maps: dict[str, dict[str, str]] | None):
    """Значение строки сводки для показа: канон варианта -> переведённая подпись
    (`summary_value_maps` уже посчитана, здесь только словарные обращения — синхронно, без
    похода в БД). `lang == "ru"` или не-строка/пустое значение -> `value` без изменений (даты,
    числа, свободный ввод). Шаги без готовой карты (нет в `value_maps`, включая ЛЮБОЙ шаг без
    вариантов) — значение возвращается как есть: это либо свободный ввод, который трогать
    нельзя, либо непереведённый шаг (fail-soft, D-04)."""
    if lang == "ru" or not isinstance(value, str) or not value:
        return value
    if label in _SUMMARY_LITERAL_LABELS:
        return tr_text(value, lang, tr_map)
    step_key = _SUMMARY_OPTION_STEP_BY_LABEL.get(label)
    by_canon = (value_maps or {}).get(step_key) if step_key else None
    if not by_canon:
        return value
    if step_key in MULTI_CONFIG:
        parts = value.split(_MULTI_SEPARATOR)
        return _MULTI_SEPARATOR.join(by_canon.get(part, part) for part in parts)
    return by_canon.get(value, value)


async def display_value_for_step(step_key: str, value, lang: str, tr_map: dict[str, str], city_code: str | None = None):
    """Тот же перевод канон -> подпись, что `display_summary_value`, но для ОДНОГО шага сразу
    (экран «Прошлый ответ» — `_show_recall_screen`, один вызов на экран, поход в БД внутри
    `option_pairs` не нужно объединять с чем-либо ещё). `step_key` берётся напрямую из вызова
    (в отличие от сводки, здесь не нужна карта label -> step_key).

    Приёмка 09.10: пропуск («-», правка со сводки) показывается словами «не указан»."""
    if value == "-":
        return tr_text("не указан", lang, tr_map)
    if lang == "ru" or not isinstance(value, str) or not value:
        return value
    pairs = await option_pairs(step_key, lang, tr_map) if city_code is None else await option_pairs(step_key, lang, tr_map, city_code=city_code)
    if not pairs:
        return value
    by_canon = dict(pairs)
    if step_key in MULTI_CONFIG:
        parts = value.split(_MULTI_SEPARATOR)
        return _MULTI_SEPARATOR.join(by_canon.get(part, part) for part in parts)
    return by_canon.get(value, value)


async def say(message, text, **kwargs):
    """Обёртка для швов анкеты (`reg_steps`/`reg_flow`/`reg_consent`/`reg_resume`/
    `reg_handoff`) — замена прямому `message.answer(...)`/`callback.message.answer(...)` там,
    где отправка идёт делегату. Получает контекст по `message` (см. `ctx_for` — работает и для
    `callback.message`, идентичность через `chat.id`), переводит текст и `reply_markup`, зовёт
    `registration._safe_answer` (тот же HTML-фолбэк + обрезка + «никогда не поднимает
    исключение», что и у прямых вопросов анкеты).

    Ленивый импорт `registration` ВНУТРИ функции — `registration.py` импортирует этот модуль
    на уровне модуля (нужен `_safe_answer`/`_build_summary`), статический импорт в обратную
    сторону дал бы цикл."""
    lang, tr_map = await ctx_for(message)
    text = tr_text(text, lang, tr_map)
    if "reply_markup" in kwargs and kwargs["reply_markup"] is not None:
        kwargs["reply_markup"] = tr_kb(kwargs["reply_markup"], lang, tr_map)
    from handlers import registration

    return await registration._safe_answer(message, text, **kwargs)


async def echo_choice(message, values) -> None:
    """Приёмка 09.10: выбор инлайн-кнопкой (подсказка ВУЗа, «Готово» в мультивыборе) гасит
    кнопки, и в переписке не оставалось, что выбрано, — ответ всплывал только в сводке. Теперь
    каждое значение строкой «✅ …» (вариант переводится по отдельности). Разметки в строке нет —
    уходит без parse_mode и без экранирования: запасной путь `_safe_answer` (повтор без
    parse_mode) иначе показал бы «&amp;» буквально. Пустой список — ничего не отправляется."""
    lang, tr_map = await ctx_for(message)
    lines = [f"✅ {tr_text(v, lang, tr_map)}" for v in values if v not in (None, "")]
    if not lines:
        return
    from handlers import registration

    await registration._safe_answer(message, "\n".join(lines), parse_mode=None)
