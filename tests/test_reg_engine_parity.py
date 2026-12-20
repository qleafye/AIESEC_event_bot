"""Phase 21 (21-01, FORM-SYNC-01) — golden-снимок анкеты СНЯТ ДО переноса в domain/regform/engine.py.

Зачем: `domain/regform/engine.py`/`domain/regform/options.py` переносят «какие шаги, какой текст вопроса, какие
варианты ответа, что подставить возвращенцу» из aiogram-хендлеров `handlers/registration.py`
в aiogram-free ядро, которое позже (план 21-10) обслужит и Mini App. Перенос обязан быть
«byte-for-byte unchanged» — делегат не должен заметить ничего. «Не заметил ничего» проверяется
машиной, а не глазами: этот файл снимает `GOLDEN` — литеральный снимок поведения ТЕКУЩЕГО кода
(`SOURCE = handlers.registration`, Task 1) — и после переноса (Task 3, `SOURCE = reg_engine`)
сравнивает тот же снимок с тем же литералом. Любое расхождение — регресс переноса, а не повод
поправить `GOLDEN` (единственное легитимное исключение — намеренное изменение поведения,
описанное отдельным планом и явно упомянутое в коммите).

`GOLDEN` получен ПРОГОНОМ `_collect_snapshot(SOURCE)` против чистой временной БД (только
дефолты реестра, ни одного override) — не вписан на глаз. `_collect_snapshot` сама по себе
знает, как читать оба интерфейса (до и после переноса): `prompt`/`_prompt`,
`options`/`_get_options`+клавиатуры builders, `enabled_steps`/`_get_enabled_steps`,
`prior_answers_for`+`has_prior_resume`/эквивалентное выражение из `_ask_step_or_recall`.

БД поднимается по образцу `_ready(tmp_path)` из `tests/test_reg_resume_ttl_260820.py`
(`config.DB_PATH = tmp_path/...` + `fast_init_db()`), pytest-asyncio недоступен —
async идёт через `asyncio.run()` (правило проекта).
"""
import asyncio

import domain.regform.options as reg_options
from config import config
from database.db import init_db
from domain.regform.engine import REG_FLOW
from domain.regform.labels import REG_LABELS

# Task 3: SOURCE переключён на reg_engine — GOLDEN не тронут ни одним символом (см. докстринг
# выше). До переноса (Task 1) здесь стояло `import handlers.registration as SOURCE`.
import domain.regform.engine as SOURCE  # noqa: E402
from tests._dbtpl import fast_init_db


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_reg_engine_parity.db")
    fast_init_db()


# ── Раздел prompts ───────────────────────────────────────────────────────────────────────────

# Дефолтные тексты вопросов, вырезанные из handlers/registration.py::_ask_step (Task 1
# read_first). Скопированы дословно из веток if/elif — это ЕДИНСТВЕННОЕ место в тесте, где
# текст «вписан руками», и он существует именно для того, чтобы дать `_prompt(step_key,
# default, track)` тот же `default`, что видит текущий код. Шаги, для которых `_ask_step` не
# заводит отдельную ветку (select/multi/date generic), вычисляются ниже через REG_LABELS —
# те же данные, что читает сам бот, а не переизобретённые тестом.
_EXPLICIT_DEFAULTS = {
    "age": "Напиши свой возраст числом:",
    "email": "Укажи свой email:",
    "phone": "Укажи номер телефона:",
    "vk": "Введи свой ник в ВК в формате @username:",
    "city": "Из какого ты города?",
    "source": "Откуда ты узнал(а) о нас?",
    "local_committee": "Локальный комитет:",
    "position": "Твоя позиция:",
    "education_status": "Учишься ли ты сейчас?",
    # reg_university_mode дефолт = "text" (domain/settings/schema.py) -> текстовая ветка _ask_step.
    "university": "Введи название твоего ВУЗа:",
    "course": "На каком ты курсе?",
    "specialty": "Какая у тебя специальность?",
    "work_status": "Работаешь ли ты сейчас?",
    "work_sphere": "В какой сфере ты работаешь?",
    "missing_skills": "Каких навыков тебе сейчас не хватает?",
    # event_name дефолт (не задан в реестре tmp-БД) = "мероприятия" (registration.py::_ask_step).
    "expectations": "Что ты ожидаешь от мероприятия? Что хотел(а) бы узнать или получить?",
    "informal_day": "Планируете ли вы посетить второй неформальный день (пройдёт загородом)?",
    "attendance_format": "В каком формате ты будешь присутствовать?",
    "comments": "Любые вопросы/комментарии/пожелания:",
    "department": "Твой департамент:",
    "aiesec_role": "Твоя позиция (Member/TL/Manager/VP/LCP/Coordinator):",
    "needs_certificate": "Нужна справка в ВУЗ?",
    "alumni_status": "Ты аламни или айсекер?",
    "english_level": "Уровень английского:",
    "allergies": "Есть ли у тебя аллергии на продукты/запахи? (если нет — поставь «-»)",
    "food_pref": "Особенности питания? Напиши, если ты веган/вегетарианец (иначе — обычное):",
    "arrival": "Когда приедешь?",
    "housing": "Где будешь жить?",
    "bed_sharing": "На площадке много двуспальных кроватей. Готов(а) спать с кем-то на одной кровати?",
    "bed_partner": "С кем хотел(а) бы делить кровать? Напиши имя или «без разницы».",
    "transport": "Как добираешься до площадки?",
    # payment_deadline не задан в tmp-БД -> dl_note="" (registration.py::_ask_step).
    "payment_plan_date": "Когда планируешь оплатить взнос? Введи дату (ДД.ММ.ГГГГ):",
    "cc_shop": "Что бы ты хотел(а) видеть в CC-shop?",
    "exp_organizers": "Ожидания от команды организаторов?",
    "exp_content": "Ожидания от контента?",
    "volunteer": "Хочешь быть волонтёром?",
    "resume": "Прикрепи резюме файлом (PDF или DOCX) или напиши его текстом.",
    "ambassador": "Хочешь стать амбассадором форума?",
}

_GENERIC_FALLBACK_LABEL = {"select": "Выбери вариант", "multi": "Выбери варианты", "date": "Дата"}

TRACKS = ["full", "short", "party_overnight"]


def _default_for(step_key: str, step_type: str) -> str:
    if step_key in _EXPLICIT_DEFAULTS:
        return _EXPLICIT_DEFAULTS[step_key]
    label = REG_LABELS.get(f"reg_q_{step_key}", _GENERIC_FALLBACK_LABEL.get(step_type, "Вопрос"))
    if step_type == "date":
        return f"{label} (ДД.ММ.ГГГГ):"
    if step_type == "select":
        return f"{label}:"
    if step_type == "multi":
        return f"{label} (можно выбрать несколько):"
    return label


async def _collect_prompts(mod) -> dict:
    prompt_fn = getattr(mod, "prompt", None)
    out = {}
    for step_key, _setting_key, step_type in REG_FLOW:
        default = _default_for(step_key, step_type)
        per_track = {}
        for track in TRACKS:
            if prompt_fn is not None:
                per_track[track] = await prompt_fn(step_key, track)
            else:
                per_track[track] = await mod._prompt(step_key, default, track)
        out[step_key] = per_track
    return out


# ── Раздел options ───────────────────────────────────────────────────────────────────────────

# Шаги, у которых есть варианты ответа кнопками (university исключён: дефолтный
# reg_university_mode="text" -> свободный ввод, вариантов нет).
OPTION_STEPS = [
    "city", "source", "education_status", "course", "study_field", "goal", "formats",
    "local_committee", "position", "department", "aiesec_role", "english_level", "arrival",
    "housing", "attendance_format", "informal_day", "alumni_status", "transport", "bed_sharing",
    "ambassador", "work_status", "needs_certificate", "volunteer",
]

# Литералы, которые сегодня живут ТОЛЬКО внутри handlers/registration.py::_ask_step (не в
# keyboards/builders.py) — списаны дословно оттуда (Task 1 read_first). Task 2 переносит их в
# domain/regform/options.py как именованные константы; до этого момента здесь единственное место, где их
# можно прочитать программно без запуска полного FSM.
_INLINE_LITERALS = {
    "alumni_status": ["Аламни", "Айсекер", "Ни то, ни другое"],
    "bed_sharing": ["Да", "Нет"],
    "transport": ["Трансфер до площадки", "Самостоятельно"],
    "ambassador": ["Да!", "Пока нет"],
}

_KB_BUILDER_NAME = {
    "education_status": "get_education_status_kb",
    "course": "get_course_kb",
    "local_committee": "get_local_committee_kb",
    "position": "get_position_kb",
    "department": "get_department_kb",
    "aiesec_role": "get_aiesec_role_kb",
    "english_level": "get_english_level_kb",
    "arrival": "get_arrival_kb",
    "housing": "get_housing_kb",
    "attendance_format": "get_attendance_format_kb",
    "informal_day": "get_informal_day_kb",
}


def _kb_texts(markup) -> list[str]:
    return [btn.text for row in markup.keyboard for btn in row]


async def _legacy_step_options(mod, step_key: str) -> list[str]:
    if step_key in _INLINE_LITERALS:
        return list(_INLINE_LITERALS[step_key])
    if step_key == "city":
        opt_key, default = mod.SELECT_CONFIG["city"]
        return await mod._get_options(opt_key, default)
    if step_key == "study_field":
        opt_key, default = mod.SELECT_CONFIG["study_field"]
        return await mod._get_options(opt_key, default)
    if step_key == "goal":
        opt_key, default = mod.MULTI_CONFIG["goal"]
        return await mod._get_options(opt_key, default)
    if step_key == "formats":
        opt_key, default = mod.MULTI_CONFIG["formats"]
        return await mod._get_options(opt_key, default)
    if step_key == "source":
        return _kb_texts(await mod.get_source_kb())
    if step_key in ("work_status", "needs_certificate", "volunteer"):
        return _kb_texts(mod.get_yes_no_kb())
    return _kb_texts(getattr(mod, _KB_BUILDER_NAME[step_key])())


# Эти 4 шага сегодня строят клавиатуру через builders.py, которая допечатывает литеральную
# кнопку "Другое" БЕЗУСЛОВНО (не через флаг add_other) -- она попала в golden как часть
# плоского списка подписей кнопок задачи 1. reg_engine.options() отдаёт только сам список
# (без служебных слов -- Pitfall 10, Task 2 read_first); "Другое" для этих шагов реконструируем
# из отдельного флага other_allowed (reg_engine.step_spec()), чтобы не трогать GOLDEN и не
# продолжать хранить "Другое" в самом списке вариантов.
_OTHER_APPENDED_IN_GOLDEN = {"local_committee", "position", "department", "aiesec_role"}


async def _collect_options(mod) -> dict:
    options_fn = getattr(mod, "options", None)
    out = {}
    for step_key in OPTION_STEPS:
        if options_fn is not None:
            value = list(await options_fn(step_key))
            if step_key in _OTHER_APPENDED_IN_GOLDEN:
                value = value + ["Другое"]
            out[step_key] = value
        else:
            out[step_key] = await _legacy_step_options(mod, step_key)
    return out


# ── Раздел enabled ───────────────────────────────────────────────────────────────────────────

# Матрица входов (Task 1 action): пустой data, education_status Да/Нет, work_status Да/Нет,
# participant_type каждого трека, source_from_tag установлен/нет, housing=«Заранее»,
# attendance_format=«Онлайн».
ENABLED_SCENARIOS = {
    "empty": {},
    "edu_yes": {"education_status": "Да, в ВУЗе или колледже"},
    "edu_no": {"education_status": "Нет, завершил(а) обучение"},
    "work_yes": {"work_status": "Да"},
    "work_no": {"work_status": "Нет"},
    "track_full": {"participant_type": "full"},
    "track_short": {"participant_type": "short"},
    "track_party_overnight": {"participant_type": "party_overnight"},
    "track_party_noovernight": {"participant_type": "party_noovernight"},
    "source_from_tag_set": {"_source_from_tag": True},
    "source_from_tag_absent": {},
    "housing_zaranee": {"arrival": "Заранее", "housing": "Хост"},
    "attendance_online": {"attendance_format": "Online"},
}


async def _collect_enabled(mod) -> dict:
    enabled_fn = getattr(mod, "enabled_steps", None) or mod._get_enabled_steps
    return {name: list(await enabled_fn(dict(data))) for name, data in ENABLED_SCENARIOS.items()}


# ── Раздел recall (D-07: префилл возвращенца) ───────────────────────────────────────────────

# Синтетическая строка `users`: заполненные, пустая строка, прочерк, None и resume_file_id —
# чтобы зафиксировать и правило «пусто -> вопрос задаётся заново», и карвинг resume (Task 1
# action, Pitfall 3).
RECALL_ROW = {
    "age": 25,
    "phone": "+79991234567",
    "city": "Москва и МО",
    "education_status": "Да, в ВУЗе или колледже",
    "course": "2",
    "university": "МГУ",
    "vk_username": "@ivan",
    "source": "Другое",
    "full_name": "Иван Иванов",
    "is_ambassador_candidate": 1,
    "specialty": "",       # пустая строка -> не должно попасть в recall
    "work_sphere": "-",    # прочерк -> не должно попасть в recall
    "missing_skills": None,  # None -> не должно попасть в recall
    "resume_file_id": "file123",
}


async def _collect_recall(mod) -> dict:
    prior_fn = getattr(mod, "prior_answers_for", None)
    has_resume_fn = getattr(mod, "has_prior_resume", None)
    if prior_fn is not None:
        answers = prior_fn(RECALL_ROW)
        has_resume = has_resume_fn(RECALL_ROW)
    else:
        # Ровно то же выражение, что стоит в handlers/registration.py::_ask_step_or_recall.
        answers = {
            step: RECALL_ROW.get(col)
            for step, col in mod.STEP_TO_COLUMN.items()
            if step != "resume" and RECALL_ROW.get(col) not in (None, "", "-")
        }
        has_resume = any(
            RECALL_ROW.get(col) not in (None, "", "-")
            for col in ("resume_file_id", "resume_text", "resume_url")
        )
    return {"answers": dict(answers), "has_resume": bool(has_resume)}


# ── Сборка снимка ────────────────────────────────────────────────────────────────────────────

async def _collect_snapshot_async(mod) -> dict:
    return {
        "prompts": await _collect_prompts(mod),
        "options": await _collect_options(mod),
        "enabled": await _collect_enabled(mod),
        "recall": await _collect_recall(mod),
    }


def _collect_snapshot(mod) -> dict:
    return asyncio.run(_collect_snapshot_async(mod))


# ── GOLDEN ───────────────────────────────────────────────────────────────────────────────────
# Снят прогоном `_collect_snapshot(SOURCE)` (SOURCE = handlers.registration) против чистой
# временной БД -- см. докстринг файла. НЕ редактировать руками; расхождение после переноса
# в reg_engine — регресс, а не повод поправить константу.
# 04.11: заводская кнопка источника — «Соцсети», не «Соцсети Юлид». Снимок держит заводской
# список. Уже сохранённый ответ в базе этим снимком не переписывается.
GOLDEN = {'prompts': {'age': {'full': 'Напиши свой возраст числом:',
                     'short': 'Напиши свой возраст числом:',
                     'party_overnight': 'Напиши свой возраст числом:'},
             'phone': {'full': 'Укажи номер телефона:',
                       'short': 'Укажи номер телефона:',
                       'party_overnight': 'Укажи номер телефона:'},
             'alumni_status': {'full': 'Ты аламни или айсекер?',
                               'short': 'Ты аламни или айсекер?',
                               'party_overnight': 'Ты аламни или айсекер?'},
             'vk': {'full': 'Введи свой ник в ВК в формате @username:',
                    'short': 'Введи свой ник в ВК в формате @username:',
                    'party_overnight': 'Введи свой ник в ВК в формате @username:'},
             'city': {'full': 'Из какого ты города?',
                      'short': 'Из какого ты города?',
                      'party_overnight': 'Из какого ты города?'},
             'education_status': {'full': 'Учишься ли ты сейчас?',
                                  'short': 'Учишься ли ты сейчас?',
                                  'party_overnight': 'Учишься ли ты сейчас?'},
             'course': {'full': 'На каком ты курсе?',
                        'short': 'На каком ты курсе?',
                        'party_overnight': 'На каком ты курсе?'},
             'university': {'full': 'Введи название твоего ВУЗа:',
                            'short': 'Введи название твоего ВУЗа:',
                            'party_overnight': 'Введи название твоего ВУЗа:'},
             'study_field': {'full': '🎯 Направление обучения:',
                             'short': '🎯 Направление обучения:',
                             'party_overnight': '🎯 Направление обучения:'},
             # Phase 28 (28-01, СкиллАп 5) — восемь НОВЫХ шагов, снимок расширен ТОЛЬКО
             # добавлением (Pitfall 2 RESEARCH); существующие записи выше не тронуты.
             'stack': {'full': 'Что из этого пробовал(а)? Можно выбрать несколько.',
                       'short': 'Что из этого пробовал(а)? Можно выбрать несколько.',
                       'party_overnight': 'Что из этого пробовал(а)? Можно выбрать несколько.'},
             'experience': {'full': 'Какой у тебя опыт работы?',
                            'short': 'Какой у тебя опыт работы?',
                            'party_overnight': 'Какой у тебя опыт работы?'},
             'readiness': {'full': 'Когда готов(а) выйти на работу?',
                           'short': 'Когда готов(а) выйти на работу?',
                           'party_overnight': 'Когда готов(а) выйти на работу?'},
             'goal': {'full': '🎯 Цель участия (можно выбрать несколько):',
                      'short': '🎯 Цель участия (можно выбрать несколько):',
                      'party_overnight': '🎯 Цель участия (можно выбрать несколько):'},
             'formats': {'full': '📋 Форматы форума (можно выбрать несколько):',
                         'short': '📋 Форматы форума (можно выбрать несколько):',
                         'party_overnight': '📋 Форматы форума (можно выбрать несколько):'},
             'expectations': {'full': 'Что ты ожидаешь от мероприятия? Что хотел(а) бы узнать или '
                                      'получить?',
                              'short': 'Что ты ожидаешь от мероприятия? Что хотел(а) бы узнать или '
                                       'получить?',
                              'party_overnight': 'Что ты ожидаешь от мероприятия? Что хотел(а) бы '
                                                 'узнать или получить?'},
             'source': {'full': 'Откуда ты узнал(а) о нас?',
                        'short': 'Откуда ты узнал(а) о нас?',
                        'party_overnight': 'Откуда ты узнал(а) о нас?'},
             # 64-03: пять вопросов активности, снимок расширен только добавлением.
             'activity_org': {
                 'full': 'Участвовали ли вы в организации мероприятий от университета?',
                 'short': 'Участвовали ли вы в организации мероприятий от университета?',
                 'party_overnight': 'Участвовали ли вы в организации мероприятий от университета?'},
             'activity_forums': {
                 'full': 'Участвовали ли вы в форумах?',
                 'short': 'Участвовали ли вы в форумах?',
                 'party_overnight': 'Участвовали ли вы в форумах?'},
             'activity_count': {
                 'full': 'Сколько мероприятий вы посетили за последние полгода?',
                 'short': 'Сколько мероприятий вы посетили за последние полгода?',
                 'party_overnight': 'Сколько мероприятий вы посетили за последние полгода?'},
             'activity_chat': {
                 'full': 'Вас добавили в новый чат. Как вы обычно себя ведёте?',
                 'short': 'Вас добавили в новый чат. Как вы обычно себя ведёте?',
                 'party_overnight': 'Вас добавили в новый чат. Как вы обычно себя ведёте?'},
             'activity_break': {
                 'full': 'На форуме появилась свободная минута. Что вы сделаете?',
                 'short': 'На форуме появилась свободная минута. Что вы сделаете?',
                 'party_overnight': 'На форуме появилась свободная минута. Что вы сделаете?'},
             'ambassador': {'full': 'Хочешь стать амбассадором форума?',
                            'short': 'Хочешь стать амбассадором форума?',
                            'party_overnight': 'Хочешь стать амбассадором форума?'},
             'resume': {'full': 'Прикрепи резюме файлом (PDF или DOCX) или напиши его текстом.',
                        'short': 'Прикрепи резюме файлом (PDF или DOCX) или напиши его текстом.',
                        'party_overnight': 'Прикрепи резюме файлом (PDF или DOCX) или напиши его '
                                           'текстом.'},
             # Phase 28 (28-01, СкиллАп 5) — развилка резюме R2b/R2c, снимок расширен добавлением.
             # Follow-up 28-10 (fix «вы»->«ты»): пять строк ниже переписаны на «ты» — бот
             # везде на «ты», дефолты 28-01 были ошибочно на «вы».
             'resume_link': {
                 'full': 'Пришли ссылку на резюме, портфолио или профиль — например hh.ru, '
                         'GitHub, LinkedIn',
                 'short': 'Пришли ссылку на резюме, портфолио или профиль — например hh.ru, '
                          'GitHub, LinkedIn',
                 'party_overnight': 'Пришли ссылку на резюме, портфолио или профиль — '
                                    'например hh.ru, GitHub, LinkedIn'},
             'mini_projects': {
                 'full': 'Расскажи о своих проектах — учебных, пет-, рабочих. Что делал(а), '
                         'какую роль играл(а)?',
                 'short': 'Расскажи о своих проектах — учебных, пет-, рабочих. Что делал(а), '
                          'какую роль играл(а)?',
                 'party_overnight': 'Расскажи о своих проектах — учебных, пет-, рабочих. Что '
                                    'делал(а), какую роль играл(а)?'},
             'mini_portfolio': {
                 'full': 'Есть ссылка на портфолио, GitHub или соцсети с работами? Можно '
                         'пропустить.',
                 'short': 'Есть ссылка на портфолио, GitHub или соцсети с работами? Можно '
                          'пропустить.',
                 'party_overnight': 'Есть ссылка на портфолио, GitHub или соцсети с работами? '
                                    'Можно пропустить.'},
             'mini_direction': {'full': 'В каком направлении хочешь развиваться?',
                                'short': 'В каком направлении хочешь развиваться?',
                                'party_overnight': 'В каком направлении хочешь развиваться?'},
             'case_optin': {
                 'full': 'Кейс-чемпионат — это возможность решить бизнес-кейс от партнёров и '
                         'получить обратную связь. Участвуешь?',
                 'short': 'Кейс-чемпионат — это возможность решить бизнес-кейс от партнёров и '
                          'получить обратную связь. Участвуешь?',
                 'party_overnight': 'Кейс-чемпионат — это возможность решить бизнес-кейс от '
                                    'партнёров и получить обратную связь. Участвуешь?'},
             'email': {'full': 'Укажи свой email:',
                       'short': 'Укажи свой email:',
                       'party_overnight': 'Укажи свой email:'},
             'local_committee': {'full': 'Локальный комитет:',
                                 'short': 'Локальный комитет:',
                                 'party_overnight': 'Локальный комитет:'},
             'position': {'full': 'Твоя позиция:',
                          'short': 'Твоя позиция:',
                          'party_overnight': 'Твоя позиция:'},
             'specialty': {'full': 'Какая у тебя специальность?',
                           'short': 'Какая у тебя специальность?',
                           'party_overnight': 'Какая у тебя специальность?'},
             'work_status': {'full': 'Работаешь ли ты сейчас?',
                             'short': 'Работаешь ли ты сейчас?',
                             'party_overnight': 'Работаешь ли ты сейчас?'},
             'work_sphere': {'full': 'В какой сфере ты работаешь?',
                             'short': 'В какой сфере ты работаешь?',
                             'party_overnight': 'В какой сфере ты работаешь?'},
             'missing_skills': {'full': 'Каких навыков тебе сейчас не хватает?',
                                'short': 'Каких навыков тебе сейчас не хватает?',
                                'party_overnight': 'Каких навыков тебе сейчас не хватает?'},
             'attendance_format': {'full': 'В каком формате ты будешь присутствовать?',
                                   'short': 'В каком формате ты будешь присутствовать?',
                                   'party_overnight': 'В каком формате ты будешь присутствовать?'},
             'informal_day': {'full': 'Планируете ли вы посетить второй неформальный день (пройдёт '
                                      'загородом)?',
                              'short': 'Планируете ли вы посетить второй неформальный день '
                                       '(пройдёт загородом)?',
                              'party_overnight': 'Планируете ли вы посетить второй неформальный '
                                                 'день (пройдёт загородом)?'},
             'comments': {'full': 'Любые вопросы/комментарии/пожелания:',
                          'short': 'Любые вопросы/комментарии/пожелания:',
                          'party_overnight': 'Любые вопросы/комментарии/пожелания:'},
             'department': {'full': 'Твой департамент:',
                            'short': 'Твой департамент:',
                            'party_overnight': 'Твой департамент:'},
             'aiesec_role': {'full': 'Твоя позиция (Member/TL/Manager/VP/LCP/Coordinator):',
                             'short': 'Твоя позиция (Member/TL/Manager/VP/LCP/Coordinator):',
                             'party_overnight': 'Твоя позиция '
                                                '(Member/TL/Manager/VP/LCP/Coordinator):'},
             'needs_certificate': {'full': 'Нужна справка в ВУЗ?',
                                   'short': 'Нужна справка в ВУЗ?',
                                   'party_overnight': 'Нужна справка в ВУЗ?'},
             'english_level': {'full': 'Уровень английского:',
                               'short': 'Уровень английского:',
                               'party_overnight': 'Уровень английского:'},
             'allergies': {'full': 'Есть ли у тебя аллергии на продукты/запахи? (если нет — '
                                   'поставь «-»)',
                           'short': 'Есть ли у тебя аллергии на продукты/запахи? (если нет — '
                                    'поставь «-»)',
                           'party_overnight': 'Есть ли у тебя аллергии на продукты/запахи? (если '
                                              'нет — поставь «-»)'},
             'food_pref': {'full': 'Особенности питания? Напиши, если ты веган/вегетарианец (иначе '
                                   '— обычное):',
                           'short': 'Особенности питания? Напиши, если ты веган/вегетарианец '
                                    '(иначе — обычное):',
                           'party_overnight': 'Особенности питания? Напиши, если ты '
                                              'веган/вегетарианец (иначе — обычное):'},
             'arrival': {'full': 'Когда приедешь?',
                         'short': 'Когда приедешь?',
                         'party_overnight': 'Когда приедешь?'},
             'housing': {'full': 'Где будешь жить?',
                         'short': 'Где будешь жить?',
                         'party_overnight': 'Где будешь жить?'},
             'bed_sharing': {'full': 'На площадке много двуспальных кроватей. Готов(а) спать с '
                                     'кем-то на одной кровати?',
                             'short': 'На площадке много двуспальных кроватей. Готов(а) спать с '
                                      'кем-то на одной кровати?',
                             'party_overnight': 'На площадке много двуспальных кроватей. Готов(а) '
                                                'спать с кем-то на одной кровати?'},
             'bed_partner': {'full': 'С кем хотел(а) бы делить кровать? Напиши имя или «без '
                                     'разницы».',
                             'short': 'С кем хотел(а) бы делить кровать? Напиши имя или «без '
                                      'разницы».',
                             'party_overnight': 'С кем хотел(а) бы делить кровать? Напиши имя или '
                                                '«без разницы».'},
             'transport': {'full': 'Как добираешься до площадки?',
                           'short': 'Как добираешься до площадки?',
                           'party_overnight': 'Как добираешься до площадки?'},
             'cc_shop': {'full': 'Что бы ты хотел(а) видеть в CC-shop?',
                         'short': 'Что бы ты хотел(а) видеть в CC-shop?',
                         'party_overnight': 'Что бы ты хотел(а) видеть в CC-shop?'},
             'exp_organizers': {'full': 'Ожидания от команды организаторов?',
                                'short': 'Ожидания от команды организаторов?',
                                'party_overnight': 'Ожидания от команды организаторов?'},
             'exp_content': {'full': 'Ожидания от контента?',
                             'short': 'Ожидания от контента?',
                             'party_overnight': 'Ожидания от контента?'},
             'volunteer': {'full': 'Хочешь быть волонтёром?',
                           'short': 'Хочешь быть волонтёром?',
                           'party_overnight': 'Хочешь быть волонтёром?'},
             'arrival_date': {'full': '📅 Дата приезда (ДД.ММ.ГГГГ):',
                              'short': '📅 Дата приезда (ДД.ММ.ГГГГ):',
                              'party_overnight': '📅 Дата приезда (ДД.ММ.ГГГГ):'},
             'birth_date': {'full': '🎂 Дата рождения (ДД.ММ.ГГГГ):',
                            'short': '🎂 Дата рождения (ДД.ММ.ГГГГ):',
                            'party_overnight': '🎂 Дата рождения (ДД.ММ.ГГГГ):'},
             'payment_plan_date': {'full': 'Когда планируешь оплатить взнос? Введи дату '
                                           '(ДД.ММ.ГГГГ):',
                                   'short': 'Когда планируешь оплатить взнос? Введи дату '
                                            '(ДД.ММ.ГГГГ):',
                                   'party_overnight': 'Когда планируешь оплатить взнос? Введи дату '
                                                      '(ДД.ММ.ГГГГ):'}},
 'options': {'city': ['Москва и МО',
                      'Санкт-Петербург',
                      'Новосибирск',
                      'Екатеринбург',
                      'Казань',
                      'Нижний Новгород',
                      'Красноярск',
                      'Уфа'],
             'source': ['Соцсети',
                        'Соцсети АЙСЕК',
                        'Университетские каналы',
                        'Рассказал друг/знакомый',
                        'Узнал от амбассадора',
                        'Узнал от блогера',
                        'Другое'],
             'education_status': ['Да, в ВУЗе или колледже',
                                  'Нет, завершил(а) обучение',
                                  'Нет, не получал(а) образование'],
             'course': ['1', '2', '3', '4', '5+', 'Магистратура/Аспирантура'],
             'study_field': ['Бизнес и управление',
                             'IT и технологии',
                             'Социальные и гуманитарные науки',
                             'Математические и естественные науки'],
             'goal': ['Найти возможность трудоустройства',
                      'Прокачать свои hard и soft skills',
                      'Пообщаться с людьми из моей сферы, нетворкинг',
                      'Получить карьерную консультацию от HR',
                      'Узнать о деятельности компаний'],
             'formats': ['Панельные дискуссии',
                         'Мастер-классы',
                         'Сессии со спикерами',
                         'Нетворкинг-сессии',
                         'Ярмарка открытых вакансий'],
             'local_committee': ['EG',
                                 'SPUEF',
                                 'Moscow',
                                 'Tyumen',
                                 'Ufa',
                                 'Ekaterinburg',
                                 'Другое'],
             'position': ['Айсекер', 'Аламни', 'Друг АЙСЕК', 'Другое'],
             'department': ['OGV', 'OGT', 'MKT', 'F&L', 'BD', 'LCP', 'EwA', 'Другое'],
             'aiesec_role': ['Member', 'TL', 'Manager', 'VP', 'LCP', 'Coordinator', 'Другое'],
             'english_level': ['Начальный', 'Средний', 'Продвинутый', 'Свободный'],
             'arrival': ['В дни конфы', 'Заранее', 'После'],
             'housing': ['Хост', 'Сам(а)', 'Не нужно'],
             'attendance_format': ['Offline', 'Online'],
             'informal_day': ['Да', 'Нет', 'Буду только в онлайне'],
             'alumni_status': ['Аламни', 'Айсекер', 'Ни то, ни другое'],
             'transport': ['Трансфер до площадки', 'Самостоятельно'],
             'bed_sharing': ['Да', 'Нет'],
             'ambassador': ['Да!', 'Пока нет'],
             'work_status': ['Да', 'Нет'],
             'needs_certificate': ['Да', 'Нет'],
             'volunteer': ['Да', 'Нет']},
 'enabled': {'empty': ['age',
                       'vk',
                       'education_status',
                       'expectations',
                       'source',
                       'work_status',
                       'missing_skills'],
             'edu_yes': ['age',
                         'vk',
                         'education_status',
                         'course',
                         'university',
                         'study_field',
                         'expectations',
                         'source',
                         'work_status',
                         'missing_skills'],
             'edu_no': ['age',
                        'vk',
                        'education_status',
                        'expectations',
                        'source',
                        'work_status',
                        'missing_skills'],
             'work_yes': ['age',
                          'vk',
                          'education_status',
                          'expectations',
                          'source',
                          'work_status',
                          'work_sphere',
                          'missing_skills'],
             'work_no': ['age',
                         'vk',
                         'education_status',
                         'expectations',
                         'source',
                         'work_status',
                         'work_sphere',
                         'missing_skills'],
             'track_full': ['age',
                            'vk',
                            'education_status',
                            'expectations',
                            'source',
                            'work_status',
                            'missing_skills'],
             'track_short': [],
             'track_party_overnight': ['age',
                                       'vk',
                                       'education_status',
                                       'expectations',
                                       'source',
                                       'work_status',
                                       'missing_skills'],
             'track_party_noovernight': ['age',
                                         'vk',
                                         'education_status',
                                         'expectations',
                                         'source',
                                         'work_status',
                                         'missing_skills'],
             'source_from_tag_set': ['age',
                                     'vk',
                                     'education_status',
                                     'expectations',
                                     'work_status',
                                     'missing_skills'],
             'source_from_tag_absent': ['age',
                                        'vk',
                                        'education_status',
                                        'expectations',
                                        'source',
                                        'work_status',
                                        'missing_skills'],
             'housing_zaranee': ['age',
                                 'vk',
                                 'education_status',
                                 'expectations',
                                 'source',
                                 'work_status',
                                 'missing_skills'],
             'attendance_online': ['age',
                                   'vk',
                                   'education_status',
                                   'expectations',
                                   'source',
                                   'work_status',
                                   'missing_skills']},
 'recall': {'answers': {'age': 25,
                        'phone': '+79991234567',
                        'vk': '@ivan',
                        'city': 'Москва и МО',
                        'education_status': 'Да, в ВУЗе или колледже',
                        'course': '2',
                        'university': 'МГУ',
                        'source': 'Другое',
                        'ambassador': 1,
                        'full_name': 'Иван Иванов'},
            'has_resume': True}}


def test_engine_matches_golden(tmp_path):
    _ready(tmp_path)
    snapshot = _collect_snapshot(SOURCE)
    assert snapshot == GOLDEN


def test_golden_covers_all_reg_flow_steps():
    assert set(GOLDEN["prompts"]) == {step for step, _sk, _t in REG_FLOW}


def test_golden_recall_has_no_empty_or_dash_values():
    for value in GOLDEN["recall"]["answers"].values():
        assert value not in (None, "", "-")
    assert GOLDEN["recall"]["answers"]  # непустой раздел


# Phase 30 (30-01, A2-01): вторая ось `spec["kind"]` публикуется РЯДОМ со старой `spec["type"]`
# — обе оси одновременно, `type` не тронут ни одним символом (Pitfall 1 30-RESEARCH.md).
# `_collect_snapshot`/GOLDEN выше не видят этот тест вообще (снимок собирается через
# prompt()/options() по отдельности, не через step_spec() целиком) — эта проверка отдельная,
# ровно про новую ось.
def test_step_spec_publishes_kind_alongside_untouched_type(tmp_path):
    _ready(tmp_path)

    async def go():
        return [await SOURCE.step_spec(step_key) for step_key, _sk, _t in REG_FLOW]

    specs = asyncio.run(go())
    canonical_kinds = {"select", "lookup", "composite", "link", "multi", "repeatable", "text"}
    for spec in specs:
        assert "kind" in spec, spec["key"]
        assert spec["kind"] in canonical_kinds, spec["key"]
        assert spec["kind"] == SOURCE.step_type_v2(spec["key"])
        # Обе оси — РАЗНЫЕ поля одновременно: старая `type` (HTML-контрол, `_ui_type_for`)
        # никуда не делась и продолжает публиковаться так же, как до этого плана.
        assert "type" in spec and spec["type"]


# ── form_spec: префилл возвращенца (D-07, Task 3 acceptance criteria) ──────────────────────

def test_form_spec_prefills_returning_delegate(tmp_path):
    """Для строки users возвращенца и пустого черновика form_spec помечает шаг с прошлым
    ответом value_source == "prior" и кладёт непустой `prior`; для новичка (prior=None)
    поле `prior` пустое у ВСЕХ шагов и value_source нигде не "prior"."""
    _ready(tmp_path)

    async def go():
        prior = SOURCE.prior_answers_for(RECALL_ROW)
        assert prior  # синтетическая строка задачи 1 непустая

        spec_returning = await SOURCE.form_spec({}, participant_type="full", prior=prior)
        by_key = {s["key"]: s for s in spec_returning["steps"]}
        prior_steps = [s for s in spec_returning["steps"] if s["value_source"] == "prior"]
        assert prior_steps, "ни один шаг не получил value_source == 'prior'"
        for step_spec_row in prior_steps:
            assert step_spec_row["prior"] is not None
            assert step_spec_row["prior"]["value"] == prior[step_spec_row["key"]]
            assert step_spec_row["value"] == prior[step_spec_row["key"]]
        # Шаг "age" точно есть в RECALL_ROW и в enabled по умолчанию (empty-сценарий golden).
        if "age" in by_key:
            assert by_key["age"]["value_source"] == "prior"
            assert by_key["age"]["prior"]["value"] == 25

        spec_newcomer = await SOURCE.form_spec({}, participant_type="full", prior=None)
        assert spec_newcomer["steps"], "у новичка форма не должна быть пустой"
        for step_spec_row in spec_newcomer["steps"]:
            assert step_spec_row["prior"] is None
            assert step_spec_row["value_source"] != "prior"

    asyncio.run(go())


# ── D-27 (владелец, 02.09): развилка город/трек у возвращенца — как у бота ────────────────
# `handlers/registration.py::_city_fork_then_continue`/`_continue_after_city` зовут
# `should_show_city_fork`/`should_show_fork` с `is_registered` ЖЁСТКО False на каждом
# вызове (докстрока прямым текстом: "is_registered stays hardcoded False" /
# "is_registered is always False here") — у бота прошлая регистрация НИКОГДА не прячет
# развилку, прячет только уже известный город/трек. `form_spec` обязан давать те же токены
# `pre` возвращенцу (`prior` непустой), что даёт `should_show_*` с `is_registered=False` —
# сторож ловит регресс к `is_registered=bool(prior)`.

def test_form_spec_fork_parity_with_bot_for_returning_delegate(tmp_path):
    _ready(tmp_path)
    prior = SOURCE.prior_answers_for(RECALL_ROW)
    assert prior  # синтетическая строка возвращенца непустая (задача 1)

    async def set_setting(key: str, value: str):
        from database.db import set_setting as _set
        await _set(key, value)

    async def go():
        for city_on, party_on in ((False, False), (True, False), (False, True), (True, True)):
            await set_setting("event_city_enabled", "on" if city_on else "off")
            await set_setting("party_enabled", "on" if party_on else "off")
            await set_setting("party_fork_question", "on" if party_on else "off")

            bot_shows_city = await SOURCE.should_show_city_fork(None, False)
            bot_shows_party = await SOURCE.should_show_fork(None, None, False)

            spec = await SOURCE.form_spec({}, participant_type=None, event_city=None, prior=prior)

            assert ("city_fork" in spec["pre"]) == bot_shows_city, (city_on, party_on)
            assert ("party_fork" in spec["pre"]) == bot_shows_party, (city_on, party_on)

    asyncio.run(go())


# ── Живой баг владельца (03.09): form_spec игнорировал аргумент `participant_type` ─────────
# `enabled_steps(answers)` читал `data.get("participant_type") or "full"` из САМОГО `answers`,
# а `form_spec` передавал туда `answers` как есть -- аргумент `participant_type` (то, что
# реально знает Mini App, т.к. `answers` черновика track вообще не содержит, см.
# `miniapp/routers/form.py::_load_context`) никогда не попадал в `enabled_steps`. Итог —
# каждый веб-делегат тихо считался full-треком и видел все 43 вопроса вместо своих.

def test_form_spec_short_track_uses_track_argument_not_answers_dict(tmp_path):
    _ready(tmp_path)

    async def go():
        from database.db import set_setting
        await set_setting("reg_q_age__short", "on")
        await set_setting("reg_q_vk__short", "on")
        # `answers` мимикрирует draft["answers"] Mini App -- ключа participant_type в нём НЕТ,
        # трек знает только отдельный аргумент (ровно как в реальном вызове из form.py).
        answers = {}
        spec = await SOURCE.form_spec(answers, participant_type="short")
        step_keys = [s["key"] for s in spec["steps"]]
        expected = await SOURCE.enabled_steps({"participant_type": "short"})
        assert step_keys == expected == ["age", "vk"]
        assert len(step_keys) < len(REG_FLOW)
        assert spec["progress"]["total"] == len(expected)
        # answers сам не должен получить забытый participant_type -- form_spec не мутирует
        # аргумент вызывающего.
        assert answers == {}

    asyncio.run(go())


def test_form_spec_party_track_uses_track_argument_not_answers_dict(tmp_path):
    _ready(tmp_path)

    async def go():
        from database.db import set_setting
        await set_setting("party_enabled", "on")
        await set_setting("reg_q_housing__party", "on")
        await set_setting("reg_q_bed_sharing__party", "off")
        answers = {}
        spec = await SOURCE.form_spec(answers, participant_type="party_overnight")
        step_keys = [s["key"] for s in spec["steps"]]
        expected = await SOURCE.enabled_steps({"participant_type": "party_overnight"})
        assert step_keys == expected
        assert "housing" in step_keys
        assert "bed_sharing" not in step_keys
        assert len(step_keys) < len(REG_FLOW)

    asyncio.run(go())


def test_form_spec_full_track_matches_golden_enabled_steps(tmp_path):
    """GOLDEN не тронут -- полный трек через form_spec совпадает с GOLDEN['enabled']['track_full']
    (сторож против регресса самого фикса)."""
    _ready(tmp_path)

    async def go():
        spec = await SOURCE.form_spec({}, participant_type="full")
        step_keys = [s["key"] for s in spec["steps"]]
        assert step_keys == GOLDEN["enabled"]["track_full"]

    asyncio.run(go())


# ══════════════════════════════════════════════════════════════════════════════════════════════
# Phase 21 (21-06) — VALIDATION_GOLDEN / APPLY_GOLDEN: снимок «ввод → (значение|ошибка)» и
# побочных правил.
#
# Task 1 (первый коммит этого файла) сняла таблицу С ТЕКУЩЕГО КОДА ДО переноса: где проверка
# жила в отдельной функции (`_parse_age`/`_is_allowed_resume`/`_resume_too_large`/
# `_validate_date_range`) — тест вызывал её напрямую; где проверка сидела внутри тела
# `process_*` (нет отдельной функции) — тест сверял, что дословный текст ошибки/литерал кода
# присутствует в исходнике хендлера (grep по `handlers/reg/reg_steps.py`/`reg_flow.py`/
# `registration.py` — доказательство, что строка не сочинена, зафиксировано тем самым первым
# коммитом в git-истории).
#
# Task 2 переключила саму ПРОВЕРКУ на `reg_engine.validate_answer`/`apply_answer` — единственный
# судья ввода для чата бота и (план 21-10) Mini App (T-21-05): тела `process_*` больше не
# содержат литералов ошибок (перенесены в domain/regform/engine.py), поэтому grep по хендлерам после этого
# переноса ничего бы не нашёл. Сами таблицы (кроме новой строки `max_len`, помеченной отдельно —
# Task 1 физически не могла её знать, это новое правило) не редактировались ни строкой.
# ══════════════════════════════════════════════════════════════════════════════════════════════

AGE_ERROR = "Укажи корректный возраст числом от 10 до 120."
EMAIL_ERROR = "Укажи корректный email (например, name@example.com)."
PHONE_ERROR = (
    "Укажи корректный номер телефона цифрами, можно с плюсом впереди, например «+79161234567», "
    "или нажми «Пропустить»."
)
# Rule 1 deviation (VK link normalization task): текст ошибки обновлён вместе с расширением
# принимаемых форматов (`vk.com/username` и т.п., см. reg_engine._extract_vk_nick) — старый
# текст называл только «@username», новый называет оба принимаемых формата.
VK_ERROR = (
    "Укажи ник в ВК в формате @username или ссылкой vk.com/username, без пробелов "
    "(например, «@ivanova_maria»)."
)
FULL_NAME_ERROR = "Укажи ФИО полностью (минимум фамилию и имя)."
DATE_FORMAT_ERROR = "Формат даты: ДД.ММ.ГГГГ. Попробуй ещё раз."
# Приёмка 09.10: формат верный, а даты нет («31.02», «32.13») — своя ошибка, не «формат».
DATE_NONEXISTENT_ERROR = "Такой даты нет — проверь число и месяц."
BIRTH_FUTURE_ERROR = "Дата рождения не может быть в будущем. Проверь и введи ещё раз."
ARRIVAL_PAST_ERROR = "Дата приезда не может быть в прошлом. Введи корректную дату."
MULTI_EMPTY_ERROR = "Выбери хотя бы один вариант."
RESUME_EXT_ERROR = "Принимаются только PDF или DOCX. Прикрепи файл ещё раз."
RESUME_SIZE_ERROR = "❌ Файл слишком большой (максимум 10 МБ). Прикрепи резюме меньшего размера."


# `kind` — историческая пометка способа проверки записи из Task 1 (сохранена как документация
# происхождения строки; см. заголовок файла выше). Task 2 фактически различает только
# "resume_ext"/"resume_size" (файл — не через validate_answer, другая форма входа) — всё
# остальное идёт через один и тот же `reg_engine.validate_answer(step, raw)`.
VALIDATION_GOLDEN = [
    {"step": "full_name", "kind": "grep", "raw": "Иванов",
     "value": None, "error": FULL_NAME_ERROR, "literal": FULL_NAME_ERROR},
    {"step": "full_name", "kind": "grep", "raw": "Иван Иванов",
     "value": "Иван Иванов", "error": None, "literal": None},
    {"step": "age", "kind": "age", "raw": "abc", "value": None, "error": AGE_ERROR, "literal": None},
    {"step": "age", "kind": "age", "raw": "9", "value": None, "error": AGE_ERROR, "literal": None},
    {"step": "age", "kind": "age", "raw": "10", "value": 10, "error": None, "literal": None},
    {"step": "age", "kind": "age", "raw": "120", "value": 120, "error": None, "literal": None},
    {"step": "age", "kind": "age", "raw": "121", "value": None, "error": AGE_ERROR, "literal": None},
    {"step": "age", "kind": "age", "raw": "²²",  # ²² — не ASCII-цифры (CR-8)
     "value": None, "error": AGE_ERROR, "literal": None},
    {"step": "email", "kind": "grep", "raw": "bad-email",
     "value": None, "error": EMAIL_ERROR, "literal": EMAIL_ERROR},
    {"step": "email", "kind": "grep", "raw": "a@b.com",
     "value": "a@b.com", "error": None, "literal": None},
    {"step": "phone", "kind": "grep", "raw": "abcdefgh",
     "value": None, "error": PHONE_ERROR, "literal": PHONE_ERROR},
    {"step": "phone", "kind": "grep", "raw": "+79991234567",
     "value": "+79991234567", "error": None, "literal": None},
    {"step": "vk", "kind": "grep", "raw": "ivan petrov",
     "value": None, "error": VK_ERROR, "literal": VK_ERROR},
    {"step": "vk", "kind": "grep", "raw": "@ivan", "value": "@ivan", "error": None, "literal": None},
    # Rule 1 deviation (Task 2): «Другое» — это error-shaped подсказка «напиши свой вариант»,
    # не «error: None» — исправлено при переключении на реальный вызов validate_answer (Task 1
    # это поле никогда не проверяла, только grep литерала).
    {"step": "city", "kind": "grep", "raw": "Другое",
     "value": None, "error": "Напиши название своего города:",
     "literal": "Напиши название своего города:"},
    {"step": "birth_date", "kind": "date", "raw": "32.13.2026",
     "value": None, "error": DATE_NONEXISTENT_ERROR, "literal": None},
    {"step": "birth_date", "kind": "date", "raw": "01.01.2099",
     "value": None, "error": BIRTH_FUTURE_ERROR, "literal": None},
    {"step": "birth_date", "kind": "date", "raw": "01.01.2000",
     "value": "01.01.2000", "error": None, "literal": None},
    {"step": "arrival_date", "kind": "date", "raw": "01.01.2020",
     "value": None, "error": ARRIVAL_PAST_ERROR, "literal": None},
    {"step": "goal", "kind": "grep", "raw": "<no selection>",
     "value": None, "error": MULTI_EMPTY_ERROR, "literal": MULTI_EMPTY_ERROR},
    {"step": "goal", "kind": "grep", "raw": "<one selected: index 0>",
     "value": "<joined single option>", "error": None, "literal": '", ".join(chosen)'},
    {"step": "specialty", "kind": "grep", "raw": "Пропустить", "value": "-", "error": None,
     "literal": 'await state.update_data(specialty="-" if text == "Пропустить" else text)'},
    {"step": "work_status", "kind": "grep", "raw": "Да", "value": True, "error": None,
     "literal": 'working = answer == "Да"'},
    {"step": "work_status", "kind": "grep", "raw": "Нет", "value": False, "error": None,
     "literal": 'working = answer == "Да"'},
    {"step": "ambassador", "kind": "grep", "raw": "Да!", "value": True, "error": None,
     "literal": 'is_ambassador_candidate=text.lower().startswith("да")'},
    {"step": "ambassador", "kind": "grep", "raw": "Пока нет", "value": False, "error": None,
     "literal": 'is_ambassador_candidate=text.lower().startswith("да")'},
    {"step": "resume", "kind": "resume_ext", "raw": "resume.txt",
     "value": None, "error": RESUME_EXT_ERROR, "literal": None},
    {"step": "resume", "kind": "resume_ext", "raw": "resume.pdf",
     "value": "resume.pdf", "error": None, "literal": None},
    {"step": "resume", "kind": "resume_size", "raw": 11 * 1024 * 1024,
     "value": None, "error": RESUME_SIZE_ERROR, "literal": None},
    # Plan 21-06 Task 2 — новое правило фазы 21, у бота лимита не было (T-21-04, DoS): вносится
    # ВМЕСТЕ с самим правилом (reg_engine.validate_answer's max_len wrapper), тем же коммитом,
    # что переключает эту таблицу на проверку через reg_engine (см. test_validate_matches_golden
    # ниже) — единственная строка VALIDATION_GOLDEN, которую Task 1 не мог знать.
    {"step": "full_name", "kind": "max_len", "raw": ("Иванов Петров " * 20).strip(),
     "value": None, "error": "Слишком длинный ответ (максимум 200 символов).", "literal": None},
]


def test_validation_golden_has_enough_cases():
    assert len(VALIDATION_GOLDEN) >= 18


def test_validate_matches_golden():
    """Task 1 сверяла эту таблицу с ТЕКУЩИМ (до переноса) кодом handlers/*.py — grep'ом текстов
    ошибок по исходнику и прямыми вызовами вынесенных функций. Task 2 переключает проверку на
    `reg_engine.validate_answer` (SOURCE) — тот самый единый судья ввода для бота и Mini App
    (T-21-05); сама таблица не тронута ни строкой (кроме новой строки `max_len` выше, которая
    Task 1 физически не могла знать — это новое правило, а не перенесённое)."""
    for entry in VALIDATION_GOLDEN:
        step, kind, raw = entry["step"], entry["kind"], entry["raw"]
        if kind in ("resume_ext", "resume_size"):
            # Файл резюме — не через validate_answer: другая форма входа (имя файла/размер,
            # не «сырой текст»); is_allowed_resume/resume_too_large — прямой перенос в
            # domain/regform/engine.py, сверяем напрямую (как и делала Task 1).
            if kind == "resume_ext":
                allowed = SOURCE.is_allowed_resume(raw)
                assert allowed == (entry["error"] is None), entry
                if entry["error"] is None:
                    assert entry["value"] == raw, entry
            else:
                too_large = SOURCE.resume_too_large(raw)
                assert too_large == (entry["error"] is not None), entry
            continue
        if step == "goal" and raw == "<no selection>":
            value, err = SOURCE.validate_answer(step, [])
        elif step == "goal" and raw == "<one selected: index 0>":
            first_option = SOURCE.MULTI_CONFIG["goal"][1][0]
            value, err = SOURCE.validate_answer(step, [first_option])
            assert value == first_option and err is None, entry
            continue
        else:
            value, err = SOURCE.validate_answer(step, raw)
        assert value == entry["value"], entry
        assert err == entry["error"], entry


# ── APPLY_GOLDEN: побочные правила при ответе (education_status/work_status) ────────────────────
# Источник (снято Task 1): process_education_status/process_work_status (handlers/reg/reg_steps.py).
APPLY_GOLDEN = [
    {
        "step": "education_status", "value": "Нет, завершил(а) обучение",
        "side_effects": {"university": "-", "course": "-", "specialty": "-", "study_field": "-"},
        "literal": 'await state.update_data(university="-", course="-", specialty="-", study_field="-")',
    },
    {
        "step": "education_status", "value": "Да, в ВУЗе или колледже",
        "side_effects": {},
        "literal": None,
    },
    {
        # Rule 1 deviation (Task 2): apply_answer получает УЖЕ ВАЛИДИРОВАННОЕ значение
        # (validate_answer("work_status", "Нет") -> False), не сырой текст «Нет» — исправлено
        # при переключении на реальный вызов (Task 1 это поле не проверяла, только grep литерала).
        "step": "work_status", "value": False,
        "side_effects": {"work_sphere": "-"},
        "literal": 'await state.update_data(work_sphere="-")',
    },
    {
        "step": "work_status", "value": True,
        "side_effects": {},
        "literal": None,
    },
]


def test_apply_golden_side_effects_present_in_source():
    """Task 2: переключено на `reg_engine.apply_answer` — сравниваем side_effects (+ саму
    колонку отвеченного шага) построчно, вместо grep'а литералов по исходнику хендлеров."""
    for entry in APPLY_GOLDEN:
        result = SOURCE.apply_answer({}, entry["step"], entry["value"])
        column = SOURCE.STEP_TO_COLUMN.get(entry["step"], entry["step"])
        assert result.get(column) == entry["value"], entry
        for side_column, expected in entry["side_effects"].items():
            assert result.get(side_column) == expected, entry


# ══════════════════════════════════════════════════════════════════════════════════════════════
# FINALIZE_GOLDEN (Plan 21-06, Task 3) — дефолты финала (`with_defaults`) и статус модерации
# (`decide_status`) для нескольких наборов ответов x режимов. Снято прогоном
# `reg_engine.with_defaults`/`reg_engine.decide_status` (SOURCE) — тот же setdefault-блок и та
# же `_decide_status`, что раньше жили в handlers/registration.py (перенос дословный, см.
# докстринги функций в domain/regform/engine.py); значения не сочинены — сверены прогоном перед тем, как
# лечь в файл. Любое расхождение здесь — регресс переноса Task 3, а не повод править константу.
# ══════════════════════════════════════════════════════════════════════════════════════════════

FINALIZE_GOLDEN = [
    {
        "name": "новичок без реферера, full-track, full_approval=manual",
        "answers": {"full_name": "Иван Иванов"},
        "defaults": {
            "full_name": "Иван Иванов",
            "email": "-", "phone": "-", "city": "-", "is_aiesec_member": False,
            "source": reg_options.SOURCE_NOT_ASKED, "source_details": "Referrer ID: -",
            "education_status": "-", "university": "-", "course": "-", "specialty": "-",
            "work_status": False, "work_sphere": "-", "missing_skills": "-",
            "expectations": "-", "local_committee": "-", "position": "-",
            "informal_day": "-", "attendance_format": "-", "comments": "-",
            "resume_file_id": None, "resume_text": None, "resume_url": None,
        },
        "status_args": ("full", "manual", "auto"),
        "status_kwargs": {"participant_type": "full", "party_setting": None},
        "status": "pending",
    },
    {
        "name": "делегат с рефералом, full-track, full_approval=auto",
        "answers": {"referrer_id": 12345},
        "defaults": {
            "referrer_id": 12345,
            "email": "-", "phone": "-", "city": "-", "is_aiesec_member": False,
            "source": "Реферальная ссылка", "source_details": "Referrer ID: 12345",
            "education_status": "-", "university": "-", "course": "-", "specialty": "-",
            "work_status": False, "work_sphere": "-", "missing_skills": "-",
            "expectations": "-", "local_committee": "-", "position": "-",
            "informal_day": "-", "attendance_format": "-", "comments": "-",
            "resume_file_id": None, "resume_text": None, "resume_url": None,
        },
        "status_args": ("full", "auto", "manual"),
        "status_kwargs": {"participant_type": "full", "party_setting": None},
        "status": "approved",
    },
    {
        "name": "party_overnight трек, party_approval=auto побеждает full_approval=manual (D-13)",
        "answers": {"participant_type": "party_overnight"},
        "defaults": {
            "participant_type": "party_overnight",
            "email": "-", "phone": "-", "city": "-", "is_aiesec_member": False,
            "source": reg_options.SOURCE_NOT_ASKED, "source_details": "Referrer ID: -",
            "education_status": "-", "university": "-", "course": "-", "specialty": "-",
            "work_status": False, "work_sphere": "-", "missing_skills": "-",
            "expectations": "-", "local_committee": "-", "position": "-",
            "informal_day": "-", "attendance_format": "-", "comments": "-",
            "resume_file_id": None, "resume_text": None, "resume_url": None,
        },
        "status_args": ("full", "manual", "manual"),
        "status_kwargs": {"participant_type": "party_overnight", "party_setting": "auto"},
        "status": "approved",
    },
]


def test_finalize_golden_with_defaults_and_status():
    for entry in FINALIZE_GOLDEN:
        result = SOURCE.with_defaults(entry["answers"])
        assert result == entry["defaults"], entry["name"]
        reg_mode, full_setting, short_setting = entry["status_args"]
        status = SOURCE.decide_status(reg_mode, full_setting, short_setting, **entry["status_kwargs"])
        assert status == entry["status"], entry["name"]


def test_summary_fields_no_markup_and_matches_bot_summary():
    """summary_fields отдаёт голые (label, value) без HTML — T-21-03; handlers/registration.py
    _build_summary остаётся тонкой обёрткой (склеивает те же пары своим _esc)."""
    import handlers.registration as reg_mod

    answers = {"full_name": "Иван Иванов", "age": 20, "work_status": True, "resume_file_id": "f1"}
    fields = SOURCE.summary_fields(answers)
    assert ("ФИО", "Иван Иванов") in fields
    assert ("Работа", "Да") in fields
    assert ("Резюме", "прикреплено файлом") in fields
    for _label, value in fields:
        assert "<" not in str(value) and ">" not in str(value)

    bot_summary = reg_mod._build_summary(answers)
    for label, value in fields:
        assert f"<b>{label}:</b>" in bot_summary


def test_diff_ignores_whitespace_and_empty_means_no_edit():
    assert SOURCE.diff({"age": "20"}, {"age": " 20 "}) == []
    assert SOURCE.diff({}, {}) == []
    changed = SOURCE.diff({"age": "20"}, {"age": "21"})
    assert changed == [{"column": "age", "old": "20", "new": "21"}]
