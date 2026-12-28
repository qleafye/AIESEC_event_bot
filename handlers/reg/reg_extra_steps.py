"""Phase 28 (28-02, SU-01/SU-04, СкиллАп 5): шов «спроси любой шаг без своей ветки».

Почему этот шов вообще существует: `handlers/registration.py` стоит РОВНО на потолке
размера (`tests/test_module_size_convention_260816.py`) — ещё одна собственная `elif`-ветка
на каждый новый текстовый шаг вернула бы агрегатор обратно к god-файлу. Вместо этого
`_ask_step` (registration.py) получил ОДИН общий хвост-делегат: шаг без собственной ветки
(generic date/select/multi уже покрыты выше) уходит в `ask_step()` этого модуля —
универсальный показ по реестру, без единого литерала текста. Сегодня это пять новых шагов
СкиллАпа (`resume_link`/`mini_projects`/`mini_portfolio`/`mini_direction`/`case_optin`), но
общий хвост закрывает этот класс отказов навсегда — и для будущих шагов тоже.

Своего `Router` НЕТ — импортирует и декорирует напрямую `router`, определённый в
`handlers/registration.py` (13-02 приём). Импортируется В ХВОСТЕ `registration.py`, ПОСЛЕ
`reg_handoff` — обработчики регистрируются последними, золотой снимок порядка
(`tests/test_refac_snapshot_260816.py`) только дополняется, ничего не переставляется.

Обработчики ответа ниже — тот же контур «канонизировать -> validate_answer -> сохранить под
своей колонкой -> _advance», что образец шва `handlers/reg/reg_steps.py`. `resume_link` показ
получает (через `ask_step` выше), но СВОЕГО ОБРАБОТЧИКА НЕ ПОЛУЧАЕТ — обработчик ответа
(валидация ссылки) живёт в `handlers/reg/reg_resume_fork.py` (план 28-05).

Phase 28 (28-05, SU-04, deviation Rule 3): `ask_step()`/`_receive_step()` — ЕДИНСТВЕННОЕ
место, где показываются и принимаются `resume_link`/`mini_projects`/`mini_portfolio`/
`mini_direction`, независимо от того, попал ли делегат на шаг через развилку (`regfork:link`/
`regfork:mini`) или через обычный `_advance` (второй/третий мини-подшаг). Поэтому «Назад на
развилку» (A-03 CONTEXT) для этих четырёх шагов ЛОГИЧЕСКИ обязан жить здесь, а не в
`reg_resume_fork.py` — тот модуль импортируется ПОСЛЕ этого (см. хвост `registration.py`),
приклеить туда «более специфичный» обработчик `Registration.mini_projects` и рассчитывать,
что aiogram выберет его раньше уже зарегистрированного `process_mini_projects` НЕ получится:
роутер матчит хендлеры в порядке регистрации, не по специфичности фильтра. `_FORK_BACK_LABEL`
дословно совпадает с `reg_resume_fork.BACK_LABEL` (сверено, не общий импорт — тот же приём
дублирования служебных литералов, что «Пропустить»/«Отмена» уже дублируются в проекте)."""
import logging

from aiogram import Bot, types
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import ReplyKeyboardBuilder

from domain.cities import get_setting_typed_for_city
from handlers.i18n import reg_i18n
from handlers.registration import _advance, _safe_answer, router
from handlers.states import Registration
from services.registration.reg_flow_emit import ACTIVITY_STEPS, activity_event
from keyboards.builders import get_cancel_kb, get_skip_kb, get_yes_no_kb
from domain.regform.engine import STEP_TO_COLUMN, _SKIP_ALLOWED_STEPS, options, prompt, resume_mode, validate_answer

logger = logging.getLogger(__name__)

# Шаги, у которых бот показывает пояснение менеджера ПЕРЕД клавиатурой «Да»/«Нет»
# (28-UI-SPEC.md §5) — сегодня только кейс-чемпионат, ключ per_city (domain/settings/schema.py, 28-01).
_STEP_DESCRIPTION_SETTING = {
    "case_optin": "reg_case_optin_description_text",
}

# Phase 28 (28-05, SU-04, A-03 CONTEXT): четыре шага развилки резюме — reply-кнопка «Назад»
# добавляется к их обычной клавиатуре (skip/cancel), см. `_fork_branch_kb`. Литерал должен
# дословно совпадать с `handlers.reg.reg_resume_fork.BACK_LABEL`.
_FORK_BACK_STEPS = {"resume_link", "mini_projects", "mini_portfolio", "mini_direction"}
_FORK_BACK_LABEL = "⬅️ Назад"

# 64-03: закрытый выбор без «Другое» и без «Пропустить». Клавиатура — литералы options().
_ACTIVITY_STEPS = frozenset(ACTIVITY_STEPS)


def _fork_branch_kb(step_key: str):
    """Клавиатура текстового подшага развилки резюме (28-UI-SPEC.md §3) — «Пропустить»
    (только `mini_portfolio`, уже в `_SKIP_ALLOWED_STEPS`) + reply-кнопка «Назад», ведущая на
    R1 (не на предыдущий вопрос анкеты — A-03 CONTEXT)."""
    kb = ReplyKeyboardBuilder()
    if step_key in _SKIP_ALLOWED_STEPS:
        kb.button(text="Пропустить")
    kb.button(text=_FORK_BACK_LABEL)
    kb.adjust(1)
    return kb.as_markup(resize_keyboard=True, one_time_keyboard=True)


async def ask_step(step_key: str, message: types.Message, state: FSMContext,
                    progress_prefix: str, participant_type: str | None,
                    city_code: str | None) -> None:
    """Универсальный показ шага без собственной ветки в `_ask_step` — полностью по реестру
    (`reg_engine.prompt`/`_SKIP_ALLOWED_STEPS`), без единого литерала текста.

    Fail-soft (T-28-02-01): шага без объявленного `State` в `Registration` быть не может (все
    пять заведены в этом же плане), но опечатка в реестре не должна вешать анкету колом —
    отсутствие логируется, и шаг молча пропускается через `_advance` (следующий вопрос вместо
    вечного «висит без ответа»)."""
    text = f"{progress_prefix}{await prompt(step_key, participant_type, city_code)}"
    if step_key in _STEP_DESCRIPTION_SETTING:
        description = await get_setting_typed_for_city(_STEP_DESCRIPTION_SETTING[step_key], city_code)
        if description:
            text = f"{text}\n\n{description}"
        kb = get_yes_no_kb()
    elif step_key in _FORK_BACK_STEPS and await resume_mode(city_code) != "mini":
        # В режиме «Без резюме — только мини-анкета» развилки нет — «Назад» к ней не рисуем.
        kb = _fork_branch_kb(step_key)
    elif step_key in _SKIP_ALLOWED_STEPS:
        kb = get_skip_kb()
    elif step_key in _ACTIVITY_STEPS:
        from handlers.registration import _reply_kb
        kb = _reply_kb(await options(step_key, city_code))
    else:
        kb = get_cancel_kb()

    target_state = getattr(Registration, step_key, None)
    if target_state is None:
        logger.error(
            f"reg_extra_steps.ask_step: нет состояния Registration.{step_key} — шаг пропущен"
        )
        await _advance(step_key, message, state, bot=None)
        return

    sent = await _safe_answer(message, text, reply_markup=kb)
    await state.set_state(target_state)
    if sent is not None and step_key in _ACTIVITY_STEPS and city_code == "spb":
        await activity_event(message.chat.id, step_key, await state.get_data())


async def _receive_step(step_key: str, message: types.Message, state: FSMContext, bot: Bot) -> None:
    """Общий контур приёма для четырёх шагов ниже: канонизировать -> `validate_answer` ->
    сохранить под своей колонкой (`STEP_TO_COLUMN`) -> `_advance`. `case_optin` — жёсткие
    «Да»/«Нет» через `reg_engine._MEMBERSHIP_STEPS` (валидатор сам объясняет, что нажать);
    `mini_portfolio` — «Пропустить» уже понимает `validate_answer` (шаг в
    `_SKIP_ALLOWED_STEPS`, пустое значение станет «-»).

    Phase 28 (28-05, SU-04): reply-кнопка «Назад» (`_FORK_BACK_LABEL`) проверяется ПЕРВОЙ,
    до канонизации/валидации — иначе трижды переведённый/канонизированный литерал ушёл бы в
    `validate_answer` как обычный свободный текст мини-профиля (T-28-05-03 наоборот: там, где
    свободный текст СТАНОВИТСЯ значением — «Назад» просто обязан не стать текстом ответа)."""
    if step_key in _FORK_BACK_STEPS and message.text == _FORK_BACK_LABEL:
        data = await state.get_data()
        if await resume_mode(data.get("event_city")) == "mini":
            # Старая клавиатура после смены режима: развилки нет, задаём этот же вопрос заново.
            from handlers.registration import _progress
            from handlers.reg.reg_resume_fork import _renumber  # ленивый шов, как ниже
            prefix = await _progress(*await _renumber(step_key, state, data))
            await ask_step(step_key, message, state, prefix,
                           data.get("participant_type") or "full", data.get("event_city"))
            return
        from handlers.reg import reg_resume_fork  # ленивый шов (цикл импортов) — единая точка «Назад»
        await reg_resume_fork.back_to_fork(message, state)
        return
    data = await state.get_data()
    canon = await reg_i18n.canonicalize(message, step_key, message.text, data.get("event_city"))
    column = STEP_TO_COLUMN.get(step_key, step_key)
    value, err = validate_answer(step_key, canon, saved=data.get(column))
    if err:
        if step_key in _ACTIVITY_STEPS and data.get("event_city") == "spb":
            await activity_event(message.chat.id, step_key, data, invalid=True)
        await reg_i18n.say(message, err)
        return
    await state.update_data(**{STEP_TO_COLUMN.get(step_key, step_key): value})
    await _advance(step_key, message, state, bot)


@router.message(Registration.mini_projects)
async def process_mini_projects(message: types.Message, state: FSMContext, bot: Bot):
    await _receive_step("mini_projects", message, state, bot)


@router.message(Registration.mini_portfolio)
async def process_mini_portfolio(message: types.Message, state: FSMContext, bot: Bot):
    await _receive_step("mini_portfolio", message, state, bot)


@router.message(Registration.mini_direction)
async def process_mini_direction(message: types.Message, state: FSMContext, bot: Bot):
    await _receive_step("mini_direction", message, state, bot)


@router.message(Registration.case_optin)
async def process_case_optin(message: types.Message, state: FSMContext, bot: Bot):
    await _receive_step("case_optin", message, state, bot)


@router.message(Registration.activity_org)
async def process_activity_org(message: types.Message, state: FSMContext, bot: Bot):
    await _receive_step("activity_org", message, state, bot)


@router.message(Registration.activity_forums)
async def process_activity_forums(message: types.Message, state: FSMContext, bot: Bot):
    await _receive_step("activity_forums", message, state, bot)


@router.message(Registration.activity_count)
async def process_activity_count(message: types.Message, state: FSMContext, bot: Bot):
    await _receive_step("activity_count", message, state, bot)


@router.message(Registration.activity_chat)
async def process_activity_chat(message: types.Message, state: FSMContext, bot: Bot):
    await _receive_step("activity_chat", message, state, bot)


@router.message(Registration.activity_break)
async def process_activity_break(message: types.Message, state: FSMContext, bot: Bot):
    await _receive_step("activity_break", message, state, bot)
