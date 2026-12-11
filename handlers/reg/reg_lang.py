"""Phase 27 (27-04, LANG-01) — выбор языка делегатской анкеты кнопками: экран на /start,
переключатель в главном меню, запись `users.lang`.

D-06 («бот для людей»): язык НИКОГДА не угадывается молча по `language_code` клиента Telegram
и не спрашивается кодом — только двумя кнопками с человеческими подписями. `resolve_lang`
(`services/i18n/i18n.py`) отдаёт `"ask"`, когда клиент не на русском и выбор ещё не сохранён; этот
шов — единственное место, которое показывает экран выбора и пишет ответ в `users.lang`.

Язык **никогда не хранится в FSM** — только `users.lang`: `MemoryStorage` сбрасывается
перезапуском бота, и делегат посреди анкеты откатился бы на русский без предупреждения (в
проекте уже был инцидент с рестартом посреди регистрации, см. память владельца). Единственное,
что этот шов кладёт в FSM, — RAW-строка deep-link аргументов `/start` (`_DEEPLINK_RESUME_KEY`),
на время между показом экрана и тапом по кнопке: `cmd_start` вызывает `offer_language` ДО того,
как разбирает `args` на город/трек/реферера/метку, и без этой временной подстраховки delegate,
пришедший по рекламной ссылке с не-русским клиентом, терял бы атрибуцию кампании, ответив на
вопрос о языке. Это не язык — атрибуция кампании и так уже кладётся в FSM в нескольких других
местах этого файла (rereg-баннер, восстановление трека) тем же приёмом.

Регистрирует хендлеры на общий `router` владельца (`handlers.registration`), импортируется из
его хвоста, как reg_consent/reg_resume/reg_handoff.
"""
import logging
from types import SimpleNamespace

from aiogram import Bot, F, types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database.db import get_stored_lang, get_user, set_user_lang
from domain.settings.schema import get_setting_typed
from services.i18n.i18n import delegate_lang
from handlers.registration import router
# Задача 1 (смена языка из меню): keyboards.builders хендлеры не импортирует на уровне модуля
# (докстринг handlers/__init__.py) -- обратного цикла нет, импорт статический.
# Кнопка «🌐 Язык» узнаётся фильтром MenuButton по любой актуальной подписи (настройка),
# дефолту и английской версии.
from keyboards.builders import get_main_menu_kb
from keyboards.menu_dynamic import MenuButton

logger = logging.getLogger(__name__)

LANG_PICK_PREFIX = "lang_pick:"
LANG_MENU_BUTTON_TEXT = "🌐 Язык / Language"

# Двуязычный текст НАМЕРЕННО (не перевод друг друга) — в момент показа язык делегата ещё не
# известен (иначе вопроса бы не было), показывать текст на угаданном языке значило бы то самое
# угадывание, которое D-06 запрещает.
_LANG_PICK_TEXT = "Выберите язык анкеты / Choose the form language"
# Кнопка «🌐 Язык» из меню у того, кто анкету уже подал: речь о языке бота, не анкеты
# (приёмка 01.10 — одобренному делегату предлагали «язык анкеты»).
_LANG_PICK_TEXT_SUBMITTED = "Выберите язык / Choose language"
_LANG_CONFIRM = {"ru": "✅ Русский язык выбран.", "en": "✅ English selected."}

# Транзитный ключ FSM — ТОЛЬКО raw-строка deep-link аргументов /start на время экрана выбора
# языка (см. докстринг модуля). Не путать с языком — тот живёт исключительно в users.lang.
_DEEPLINK_RESUME_KEY = "_deeplink_resume_args"

# Находка живой приёмки стенда YL26 (ночь 10-11.09): экран выбора языка из `/start` — пауза
# ВНУТРИ воронки регистрации, её обязаны продолжить (реинвоук `cmd_start`, deep-link
# атрибуция). Экран из главного меню — самостоятельное действие человека, который уже
# где-то находится (в т.ч. зарегистрированный делегат вне анкеты); реинвоук `cmd_start` в
# этом случае выбрасывал его на `offer_resume` («у тебя есть незаконченная анкета») из-за
# висящего `kind="edit"` черновика. Третий сегмент callback_data несёт это происхождение,
# закрытым множеством — как и код языка (T-27-04-02), он приходит от клиента.
_ORIGINS = ("start", "menu")
_ORIGIN_DEFAULT = "menu"


def _lang_pick_kb(origin: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🇷🇺 Русский", callback_data=f"{LANG_PICK_PREFIX}ru:{origin}"),
        InlineKeyboardButton(text="🇬🇧 English", callback_data=f"{LANG_PICK_PREFIX}en:{origin}"),
    ]])


async def _show_lang_picker(message: types.Message, state: FSMContext, raw_args: str | None) -> bool:
    """Общий хвост показа экрана выбора для обеих ветвей `offer_language` ("on"/"everyone") —
    сохранить deep-link атрибуцию (см. докстринг модуля) и отрисовать те же две кнопки."""
    if await _submitted_without_lang(message.from_user.id):
        return False
    if raw_args:
        await state.update_data(**{_DEEPLINK_RESUME_KEY: raw_args})
    await message.answer(_LANG_PICK_TEXT, reply_markup=_lang_pick_kb("start"))
    return True


_SUBMITTED_STATUSES = ("approved", "pending")


async def _submitted_without_lang(telegram_id: int) -> bool:
    """Анкета подана (одобрена или ждёт решения), а `users.lang` пуст. Fail-soft: ошибка
    чтения — `False`, поведение экрана прежнее."""
    try:
        user = await get_user(telegram_id)
    except Exception:
        logger.warning("offer_language: не прочитали анкету %s", telegram_id, exc_info=True)
        return False
    if not user or user.get("lang") in ("ru", "en"):
        return False
    return user.get("status") in _SUBMITTED_STATUSES


async def offer_language(message: types.Message, state: FSMContext, raw_args: str | None = None) -> bool:
    """Вызывается из `cmd_start` ДО первого делегатского текста (party-closed/приветствие/
    город/вилка трека ниже). `delegate_lang_ask_on_start` — три положения:

    - `"off"` — вопроса нет никогда.
    - `"on"` — module on + `resolve_lang(...) == "ask"` (клиент не на русском, выбор ещё не
      сохранён).
    - `"everyone"` (правка 15.09, сеть безопасности владельца: клиентский `language_code`
      ненадёжен — часть делегатов держит клиент не на том языке, каким реально пишет) —
      module on + `users.lang` ещё не сохранён -> экран ВСЕГДА, даже если `language_code`
      уже "ru"; `resolve_lang`/`delegate_lang` в этой ветке не участвуют вовсе (их ступень 3
      «клиент ru -> тихо ru» — как раз то, что этот режим обходит).

    В обоих режимах экрана НЕТ, если анкета уже подана (одобрен/ждёт решения), а язык не
    сохранён (`_submitted_without_lang`, приёмка 01.10): импортированные делегаты прошлого
    сезона и все, кто подал до модуля языка, иначе упирались бы в «язык анкеты» перед меню на
    каждом /start. Для них русский по умолчанию; в users.lang ничего не пишем (выбор за
    делегатом — кнопка «🌐 Язык» в меню), рендер без lang и так русский (C1 в i18n.tr).

    Иначе `False` без единого сообщения, поток `cmd_start` не меняется ни на шаг.

    `raw_args` — сырая строка `command.args` исходного /start (deep-link) — сохраняется в FSM
    ТОЛЬКО на время ожидания тапа (см. докстринг модуля), чтобы `lang_pick_choose` мог
    реинвокнуть `cmd_start` с той же атрибуцией кампании, как если бы вопроса о языке не было.

    Возвращает `True`, если экран показан (вызывающий обязан `return` немедленно)."""
    mode = await get_setting_typed("delegate_lang_ask_on_start")
    if mode == "off":
        return False
    # getattr, не прямой атрибут: множество Fake-message в существующих тестах (написанных до
    # этого плана) не заводят `language_code` вовсе — прямой доступ уронил бы их AttributeError,
    # хотя они никакого отношения к языку не имеют. Тот же fail-soft принцип, что везде в этом
    # файле: отсутствие данных — "ru", никогда не исключение.
    language_code = getattr(message.from_user, "language_code", None)

    if mode == "everyone":
        # C2/персист "ru" здесь НЕ делаем (в отличие от ветки "on" ниже): в этом режиме
        # делегат выбирает явно кнопкой, молчаливо закреплять "ru" по клиенту нечего — это и
        # есть то самое угадывание, от которого владелец просит сеть безопасности.
        module_on = await get_setting_typed("delegate_lang_enabled") == "on"
        stored = None
        if module_on:
            stored = await get_stored_lang(message.from_user.id)
        logger.info(
            "offer_language: uid=%s language_code=%r mode=%s module_on=%s stored=%r",
            message.from_user.id, language_code, mode, module_on, stored,
        )
        if not module_on or stored in ("ru", "en"):
            return False
        return await _show_lang_picker(message, state, raw_args)

    # mode == "on" (и любое незнакомое значение — fail-soft на дефолт): прежнее поведение
    # байт-в-байт, вопрос только не-русским клиентам.
    lang = await delegate_lang(message.from_user.id, language_code)
    # Диагностика приёмки 15.09 («английский клиент, а экрана выбора нет»): без этой строки
    # по логу не отличить «клиент прислал ru» от «модуль/тумблер выключен».
    logger.info("offer_language: uid=%s language_code=%r mode=%s -> %s", message.from_user.id, language_code, mode, lang)
    if lang != "ask":
        if lang == "ru":
            # Сеть безопасности — C1 в services/i18n/i18n.py::tr (переводим строго при lang=="en"),
            # это лишь избавляет от повторной резолюции "ask" на каждом рендере: без сохранения
            # users.lang следующий же context() без language_code опять упрётся в ступень 4
            # resolve_lang. Пишем только когда модуль включён (иначе delegate_lang дал бы "ru"
            # и при выключенном модуле, ступень 1 -- запись означала бы явный выбор, которого
            # не было) и только если явного выбора ещё нет (не затираем "🌐 Язык" делегата).
            # Ограничение: сюда не дойти, если mode != "on" (выходы выше) -- тогда резолюция
            # просто повторяется на каждом рендере, это ожидаемо. Только эта ветка ("on")
            # персистит "ru" молча — в "everyone" делегат выбирает явно, нечего закреплять.
            try:
                if await get_setting_typed("delegate_lang_enabled") == "on":
                    if not await get_stored_lang(message.from_user.id):
                        await set_user_lang(message.from_user.id, "ru")
            except Exception:
                logger.warning(
                    "offer_language: не удалось закрепить ru для %s",
                    message.from_user.id, exc_info=True,
                )
        return False
    return await _show_lang_picker(message, state, raw_args)


# Приёмка 09.10 (C12): двуязычно по той же причине, что и сам экран выбора — язык ещё не известен.
_LANG_FIRST_ALERT = "Сначала выберите язык анкеты / Choose the form language first"


async def lang_first_gate(callback: types.CallbackQuery, state: FSMContext) -> bool:
    """Приёмка 09.10 (C12): кнопки городов и экран языка оказались в чате одновременно, и тап по
    городу продолжил анкету мимо выбора языка. Тап по городу, пока язык ещё нужно спросить
    (те же правила, что у `/start` — `offer_language`), анкету не продолжает: кнопки города
    гаснут, приходит экран выбора языка, а после выбора `/start` идёт обычным путём, снова к
    городу. `True` — экран показан, вызывающий обязан выйти. Сбой проверки — `False`, тап
    работает как раньше."""
    tap_message = callback.message.model_copy(update={"from_user": callback.from_user})
    try:
        shown = await offer_language(tap_message, state)
    except Exception:
        logger.warning("lang_first_gate: проверка языка не удалась для %s", callback.from_user.id, exc_info=True)
        return False
    if shown:
        await callback.answer(_LANG_FIRST_ALERT)
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
    return shown


@router.message(MenuButton("menu_lang"))
async def menu_lang_open(message: types.Message) -> None:
    """Переключатель в главном меню — делегат сам просит сменить язык в ЛЮБОЙ момент, поэтому
    `delegate_lang_ask_on_start` (решает, спрашивать ли САМИМ на /start) здесь не гейтит: только
    `delegate_lang_enabled` (кнопка и так не рисуется в меню при выключенном модуле —
    `keyboards/builders.py::get_main_menu_kb` — но старое сообщение в чате должно молчать, если
    менеджер выключил модуль ПОСЛЕ того, как кнопка уже была отправлена делегату)."""
    if await get_setting_typed("delegate_lang_enabled") != "on":
        return
    submitted = await get_user(message.from_user.id) is not None
    text = _LANG_PICK_TEXT_SUBMITTED if submitted else _LANG_PICK_TEXT
    await message.answer(text, reply_markup=_lang_pick_kb("menu"))


@router.callback_query(F.data.startswith("lang_pick:"))
async def lang_pick_choose(callback: types.CallbackQuery, state: FSMContext, bot: Bot) -> None:
    """T-27-04-02: закрытое множество `{"ru", "en"}` — токен приходит из НАШИХ ЖЕ кнопок,
    но приходит от клиента, поэтому проверяется как недоверенный ввод. Незнакомый код — алерт
    и выход, `set_user_lang` не зовётся вовсе (второй рубеж — сам `set_user_lang` тоже отверг
    бы чужое значение, но здесь дешевле остановиться до похода в БД).

    Второй сегмент payload (origin, тем же приёмом закрытого множества) решает, ПРОДОЛЖАТЬ ли
    воронку `/start` или нет — см. докстринг `_ORIGINS` выше. Экран из `/start` — пауза внутри
    воронки, которую делегат обязан продолжить (реинвоук `cmd_start` с восстановленной
    deep-link атрибуцией). Экран из меню — самостоятельное действие уже находящегося где-то
    делегата: реинвоук `cmd_start` здесь выбрасывал зарегистрированного делегата на экран
    «У тебя есть незаконченная анкета» из-за висящего `kind="edit"` черновика (находка живой
    приёмки стенда YL26, ночь 10-11.09) — поэтому ветка `"menu"` `cmd_start` не зовёт никогда.
    Легаси-payload без разделителя (старое сообщение `lang_pick:ru`, висящее в чате с прошлой
    версии бота) и незнакомый origin при валидном коде деградируют в `_ORIGIN_DEFAULT`
    ("menu") — консервативный исход, не рвущий анкету."""
    payload = callback.data[len(LANG_PICK_PREFIX):]
    code, _sep, origin_raw = payload.partition(":")
    if code not in ("ru", "en"):
        await callback.answer()
        return
    origin = origin_raw if origin_raw in _ORIGINS else _ORIGIN_DEFAULT

    # T-27-04-02/докстринг модуля: язык — ТОЛЬКО users.lang, никогда FSM.
    await set_user_lang(callback.from_user.id, code)

    # Квик 260917-en (приёмка 17.09, п.1): физическая кнопка меню чата (иконка рядом со
    # скрепкой) — отдельная точка входа от инлайн-кнопки «Открыть приложение» под сообщением
    # (handlers/user_actions.py::open_miniapp_button, уже переводится). Telegram хранит её
    # per-chat — обновляем сразу на выбранном языке, и на «start», и на «menu» (оба origin
    # меняют users.lang одинаково выше). Fail-soft: недоступный Telegram не должен ронять
    # выбор языка — тот уже сохранён в БД строкой выше.
    #
    # Ленивый импорт: admin_miniapp.py регистрирует свои хендлеры НА ИМПОРТЕ (декораторы
    # общего router'а владельца) — статический импорт здесь сдвинул бы момент этой регистрации
    # раньше обычного (reg_lang грузится из хвоста registration.py) и расходился бы с золотым
    # снимком порядка хендлеров (tests/test_refac_snapshot_260816.py).
    try:
        from handlers.settings.admin_miniapp import sync_chat_menu_button
        await sync_chat_menu_button(bot, chat_id=callback.from_user.id, lang=code)
    except Exception:
        logger.warning("lang_pick_choose: sync_chat_menu_button failed for %s", callback.from_user.id, exc_info=True)

    if origin == "start":
        await callback.answer(_LANG_CONFIRM[code])
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        data = await state.get_data()
        raw_args = data.get(_DEEPLINK_RESUME_KEY) if data else None
        if raw_args:
            await state.update_data(**{_DEEPLINK_RESUME_KEY: None})
        # Продолжаем ТОТ ЖЕ путь, что был бы без вопроса о языке — реинвоук cmd_start тем же
        # приёмом подмены from_user, что party_pick (T-05-01 deviation): callback.message.from_user
        # — это бот, а не тапнувший делегат. command — облегчённый дубль CommandObject (только
        # .args, единственное поле, которое читает cmd_start) с восстановленной deep-link строкой.
        tap_message = callback.message.model_copy(update={"from_user": callback.from_user})
        command = SimpleNamespace(args=raw_args) if raw_args else None
        from handlers.registration import cmd_start
        await cmd_start(tap_message, state, bot, command=command)
        return

    # origin == "menu": та же зачистка инлайн-разметки под экраном выбора, что и в ветке
    # "start", но БЕЗ реинвоука cmd_start ни при каких условиях.
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    if await state.get_state() is not None:
        # Делегат посреди анкеты (или другого FSM-шага) — только подтверждение, ни одного
        # нового сообщения и никакой подмены текущей клавиатуры ответа.
        await callback.answer(_LANG_CONFIRM[code])
        return
    # Свободное меню: тост и сразу клавиатура на выбранном языке.
    await callback.answer(_LANG_CONFIRM[code])
    await callback.message.answer(
        _LANG_CONFIRM[code], reply_markup=await get_main_menu_kb(callback.from_user.id),
    )
