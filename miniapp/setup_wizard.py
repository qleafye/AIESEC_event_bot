"""Мастер первой настройки события (квик 260915-4mu, решения владельца — см. план).

Тот же слой, что `domain/settings/ops.py`: чистые структуры данных + чистые функции, БЕЗ FastAPI и
БЕЗ aiogram — весь async (чтение bot_settings через `_item_for`) остаётся в роутере
(`miniapp/routers/settings.py`). Единственный потребитель этого модуля — тот роутер; сам
файл не знает о HTTP и не знает о БД.

`STEPS` — порядок шагов из шпаргалки (`docs/ADMIN_CHEATSHEET.md`, разделы «Первая настройка
события» и «Первая настройка СкиллАп»): менеджер ведётся по нему шаг за шагом, а не читает
десять пунктов сам. Ключи полей — уже существующие ключи `SETTINGS_SCHEMA`, мастер не
изобретает новых (кроме `setup_wizard_dismissed`, см. `domain/settings/schema.py`).

`TEXTS` — подписи каркаса экрана (заголовок, «Шаг N из M», кнопки и т.п.): это интерфейсный
текст, не настройка мероприятия, поэтому НЕ уезжает в реестр `bot_settings` — двадцать
нередактируемых по смыслу строк засорили бы группу `miniapp_settings_*` (см. докстринг
плана 260915-4mu). Экран (`screens/setup.js`) не заводит ни одной русской строки сам —
только эти подписи и подписи полей из `settings/all`.
"""
from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class WizardStep:
    key: str                              # токен шага (в БД не пишется, id для фронта)
    title: str                            # подпись для менеджера
    hint: str                             # что это и зачем — одно-два предложения
    kind: str                             # "fields" | "note" | "link"
    fields: tuple[str, ...] = ()          # ключи SETTINGS_SCHEMA (порядок = порядок на экране)
    done_rule: str = "all"                # "all" — заданы все поля, "any" — хотя бы одно
    link: tuple[str, str] | None = None   # (hash, подпись кнопки) для kind == "link"
    event_types: frozenset[str] | None = None  # None = для любого типа
    requires: str | None = None           # ключ-тумблер, который должен быть "on"
    accept_default: bool = False          # значение по умолчанию тоже считается «задано»
    explicit_choice: bool = False         # «задано» = менеджер выбрал явно, даже равное дефолту
    toggles: bool = False                 # поля — тумблеры on/off: «задано» = включено (кнопки меню)


# Порядок — из шпаргалки; вставка СкиллАп (13–16) идёт после общих текстов и до таблицы
# (план 260915-4mu, комментарий под таблицей шагов: «допустимо поднять сразу после menu,
# если удобнее по шпаргалке — но группа идёт слитно и в этом же внутреннем порядке»).
STEPS: tuple[WizardStep, ...] = (
    WizardStep(
        key="event_type",
        title="🎭 Тип события",
        hint=("Первый шаг — от него зависит состав дальнейших шагов. «Форум» выключит оплату и "
              "согласия, «Конференция» включит их и вопрос о ЛК, «Форум СкиллАп» применит весь "
              "пресет СкиллАп (анкету, догонялку, тексты амбассадоров). Всё можно поправить потом."),
        kind="fields",
        fields=("event_type",),
        # 10.10: дефолт event_type = "forum". Неявный дефолт шаг не закрывает (менеджер выбирает
        # тип сам, как было при пустом дефолте), явно выбранный «Форум» — закрывает.
        explicit_choice=True,
    ),
    WizardStep(
        key="botfather",
        title="🤖 Имя и описание бота",
        hint=("Имя бота и что человек видит до /start и в профиле — бот поставит это в Телеграм "
              "сам. Аватар ставится в боте: /admin tools → 🎪 Событие → 🖼 Аватар бота."),
        kind="fields",
        fields=("bot_name", "bot_description", "bot_short_description"),
        done_rule="any",
    ),
    WizardStep(
        key="event_cities",
        title="🏙 Города проведения форума",
        hint=(
            "Здесь вы решаете, куда участники могут зарегистрироваться. "
            "Когда выбор включён, один открытый город подставляется автоматически, "
            "из нескольких участник выбирает сам. Если все города закрыты, приём остановлен.\n\n"
            "Добавить город или поставить набор на паузу можно в боте через "
            "/admin tools → Управление → Города мероприятия. Для паузы выключите сам город. "
            "Отключение модуля убирает проверку города и даты закрытия."
        ),
        kind="fields",
        fields=("event_city_enabled",),
        explicit_choice=True,
    ),
    WizardStep(
        key="event_info",
        title="🎪 Информация о событии",
        hint=(
            "«🗓 Дата» — видимый текст в информации о событии. Можно указать несколько дней. "
            "В шаге «Сезон и дата начала» задайте первый день форума для QR и меню дня."
        ),
        kind="fields",
        fields=("event_name", "event_date", "event_time", "event_place_name", "event_place_address"),
    ),
    WizardStep(
        key="contacts",
        title="📞 Контакты оргкомитета",
        hint="Хотя бы один способ связаться с оргкомитетом — покажется делегату в разделе «Контакты».",
        kind="fields",
        fields=("contact_person", "contact_vk", "contact_tg"),
        done_rule="any",
    ),
    WizardStep(
        key="welcome",
        title="💬 Приветствие",
        hint="Текст и фото, которые делегат увидит при первом /start.",
        kind="fields",
        fields=("start_text", "start"),
    ),
    WizardStep(
        key="menu",
        title="📋 Главное меню",
        hint="Хотя бы один раздел меню — программа, спикеры, контакты, вопросы или рефералка.",
        kind="fields",
        fields=(
            "menu_info", "menu_program", "menu_speakers", "menu_contacts",
            "menu_question", "menu_faq", "menu_referral", "menu_invites",
        ),
        done_rule="any",
        # Приёмка 10.10: значение «off» тоже непустое, и выключенная кнопка числилась «задано».
        # Строка поля — «включена/выключена», шаг закрыт, если включена хотя бы одна кнопка.
        toggles=True,
    ),
    WizardStep(
        key="reg_prompts",
        title="📝 Вопросы анкеты",
        hint=(
            "Выберите короткую или полную анкету и проверьте вопросы. "
            "В разделе «Заявки» настройте модерацию и уведомления. До публикации ссылки пройдите "
            "контрольную регистрацию и проверьте заявку в панели и в подключённой таблице."
        ),
        kind="link",
        link=("#/settings/form", "Открыть раздел 📝 Анкета"),
    ),
    WizardStep(
        key="texts_after",
        title="✉️ Тексты после подачи заявки",
        hint="Что делегат увидит сразу после отправки анкеты, при одобрении и при отклонении.",
        kind="fields",
        fields=("reg_complete_text", "approve_text", "reject_text"),
    ),
    WizardStep(
        key="season",
        title="🎉 Сезон и дата начала",
        hint=(
            "Название сезона сохранится в новых заявках. Если включены города, выберите город в шапке. "
            "В поле «🗓 Дата начала форума» укажите первый день в формате ДД.ММ.ГГГГ. "
            "По нему бот рассчитывает возраст, показывает QR, SOS и меню дня."
        ),
        kind="fields",
        fields=("event_season", "forum_date"),
    ),
    # Конференция (национальный съезд АЙСЕК): делегаты — члены организации, поэтому вместо
    # вуза важнее, от какого ЛК человек. Вопрос уже есть в анкете, по умолчанию выключен.
    WizardStep(
        key="conf_lc",
        title="🏢 Конференция: локальный комитет",
        hint=(
            "Делегаты конференции — члены АЙСЕК. Вопрос «Локальный комитет» включается "
            "вместе с типом «Конференция» — по нему в заявке и таблице видно, от какого ЛК "
            "человек. Выключите, если ЛК не нужен."
        ),
        kind="fields",
        fields=("reg_q_lc",),
        event_types=frozenset({"conference"}),
    ),
    WizardStep(
        key="countdown",
        title="⏳ Дата отсчёта до мероприятия",
        hint=(
            "Укажите дату в формате ДД.ММ.ГГГГ. На главной странице приложения участники увидят, "
            "сколько дней осталось до события. При переносе проверьте также дату в информации о событии и дату начала форума."
        ),
        kind="fields",
        fields=("miniapp_hub_countdown_date",),
        # Таймер живёт только в приложении и правится только там: без приложения шаг не закрыть.
        requires="miniapp_enabled",
    ),
    WizardStep(
        key="cities",
        title="🏠 Анкета · Из какого ты города?",
        hint=(
            "Это вопрос о городе проживания участника. Ответ не меняет место проведения форума. "
            "Список задаёт только варианты ответа. "
            "Если подходит стандартный список, оставьте поле пустым."
        ),
        kind="fields",
        fields=("reg_q_city", "city_options"),
        done_rule="any",
        explicit_choice=True,
    ),
    WizardStep(
        key="consent",
        title="🧾 Согласия",
        hint="Список согласий и текст кнопки. PDF самих согласий грузятся в боте: /admin tools → 📝 Анкета → «🧾 PDF согласий».",
        kind="fields",
        fields=("consent_list", "consent_version", "consent_button_text"),
        requires="consent_enabled",
    ),
    WizardStep(
        key="payment",
        title="💳 Оплата",
        hint="Тарифы, реквизиты и дедлайн оплаты для делегата.",
        kind="fields",
        fields=("payment_options", "payment_requisites", "payment_deadline"),
        requires="payment_enabled",
    ),
    WizardStep(
        key="su_options",
        title="🎓 СкиллАп: направления и стек",
        hint="Пресет включит списки направлений, стека, опыта, готовности и статуса образования.",
        kind="fields",
        fields=("stack_options", "experience_options", "readiness_options", "education_status_options"),
        event_types=frozenset({"skillup"}),
    ),
    WizardStep(
        key="su_score",
        title="🎓 СкиллАп: скоринг",
        hint="Пресет включит правила скоринга. Задайте хотя бы одно.",
        kind="fields",
        fields=(
            "score_it_fields", "score_senior_statuses", "score_readiness_counts",
            "score_experience_counts", "score_course_from", "score_stack_from",
        ),
        done_rule="any",
        event_types=frozenset({"skillup"}),
    ),
    WizardStep(
        key="su_resume",
        title="🎓 СкиллАп: резюме",
        hint="Пресет включит проверку ссылок на резюме по списку доменов.",
        kind="fields",
        fields=("reg_resume_link_whitelist",),
        event_types=frozenset({"skillup"}),
    ),
    WizardStep(
        key="su_rebuild",
        title="🎓 СкиллАп: пересборка таблицы",
        hint="После применения пресета пересоберите таблицу под новую анкету: /admin tools → 📊 Данные → «♻️ Пересобрать таблицу».",
        kind="note",
        event_types=frozenset({"skillup"}),
    ),
    # Квик 260919-mlu: шаг был `kind="fields"` с полем `main_sheet_tab`. Имена вкладок больше
    # не правятся из приложения (settings_ops.EXCLUDED_KEYS) — перед записью надо спросить,
    # переименовать ли существующий лист, иначе строки остаются в брошенной вкладке, а этой
    # развилки в вебе нет. Шаг стал подсказкой со ссылкой на экран бота — ровно как соседние
    # `roles` и `su_rebuild`, которые тоже живут только в боте.
    WizardStep(
        key="sheet",
        title="📊 Вкладка таблицы",
        hint=(
            "Если нужна синхронизация, откройте /admin tools → Данные → «🔗 Какая таблица» "
            "и проверьте, что выбрана таблица нового сезона. Названия листов задаются в «📄 Вкладки таблицы». "
            "Без подключения таблицы заявки сохраняются в базе бота."
        ),
        kind="note",
    ),
    WizardStep(
        key="roles",
        title="🔧 Роли и доступы команды",
        hint="Кто в команде что видит и может менять — свой раздел в боте: /admin tools → 🔧 Управление.",
        kind="note",
    ),
    WizardStep(
        key="theme",
        title="🎨 Оформление приложения",
        hint="По умолчанию стоит тема «АЙСЕК — классика». Можно сменить её, добавить лого или акцентный цвет.",
        kind="fields",
        fields=("miniapp_theme_preset", "miniapp_logo", "miniapp_accent"),
        done_rule="any",
        # Тема «АЙСЕК — классика» по умолчанию — законный выбор, шаг не висит «не задано».
        accept_default=True,
        requires="miniapp_enabled",
    ),
    WizardStep(
        key="registration_close",
        title="🔒 Когда закрыть регистрацию в городе",
        hint=(
            "Выберите город и задайте дату в формате ДД.ММ.ГГГГ. "
            "Приём закончится в 00:00 этого дня по Москве. Чтобы принимать заявки по 10 марта "
            "включительно, укажите 11.03.2027. Сохранение меняет срок сразу."
        ),
        kind="fields",
        fields=("city_reg_close_date",),
        requires="event_city_enabled",
    ),
    WizardStep(
        key="readiness",
        title="✅ Готовность города",
        hint=(
            "Мастер регистрацию не открывает. Проверьте город в шапке /admin tools и нажмите «Готовность к форуму». "
            "Кнопка «Исправить» ведёт к настройке. Включённый город без даты закрытия уже принимает заявки. "
            "Перед включением города задайте дату закрытия. Если подключена внешняя форма «Регистрация», "
            "отправьте из неё учебную заявку."
        ),
        kind="note",
    ),
)

# Подписи каркаса экрана (не bot_settings — см. докстринг файла). Плейсхолдеры {n}/{m}/
# {done}/{total} подставляет роутер/фронт по месту, JS ни одной строки не заводит сам.
TEXTS: dict[str, str] = {
    "title": "🚀 Первая настройка",
    "full_mode_text": "Настроить бота с нуля",
    "city_mode_text": "Настроить город форума",
    "choose_city_text": "Выберите город проведения форума",
    "unsaved_text": "Сначала сохраните изменения или пропустите шаг.",
    "full_hint": "Тип события, профиль, сезон и команда общие для бота. Для местных настроек выберите город. Вход в мастер ничего не сбрасывает.",
    "city_hint": "Здесь меняются настройки выбранного города. Общие значения действуют, пока вы не зададите свои.",
    "no_cities": "Сначала добавьте города и включите выбор города в боте через /admin tools → Управление → Города мероприятия.",
    "residence_label": "Спрашивать в полной анкете",
    "options_label": "Ответы на вопрос о городе проживания",
    "options_help": "Вводите по одному городу и нажимайте Enter. Можно вставить весь список через запятую, например «Москва, Санкт-Петербург, Казань».",
    "chat_options_help": "«Добавить пункт» — один город за сообщение. Для «Заменить список целиком» отправьте все города одним сообщением, каждый с новой строки.\n\nМосква\nСанкт-Петербург\nКазань",

    "tile_label": "🚀 Первая настройка",
    "step_of_text": "Шаг {n} из {m}",
    "progress_note_text": "{done} из {total} готово",
    "next_text": "Дальше",
    "save_next_text": "Сохранить и дальше",
    "save_continue_text": "Сохранить и продолжить",
    "proposed_forum_text": "Предложено: Форум",
    "preset_forum_text": "«Форум» выключит оплату и согласия. Потом это можно включить обратно.",
    "preset_conference_text": "«Конференция» включит оплату, согласия и вопрос о локальном комитете.",
    "preset_custom_text": "«Вручную» само ничего не включает и не выключает.",
    "preset_skillup_text": "«Форум СкиллАп» применит анкету, догонялку и тексты амбассадоров.",
    "cancel_save_text": "Не сохранять",
    "skip_text": "Пропустить",
    "back_text": "Назад",
    "done_text": "Готово",
    "all_steps_text": "Все шаги",
    "value_set_text": "задано",
    "value_default_text": "не задано",
    "value_on_text": "включена",
    "value_off_text": "выключена",
    "open_section_text": "Открыть раздел",
    "hide_tile_text": "Скрыть плитку",
    "hide_return_text": (
        "Плитка пропадёт с дома. Вернуть её: Настройки, раздел «Редкое», "
        "«Закрыть сезон», затем «Вернуть первую настройку». Заявки и люди останутся."
    ),
    "error_toast_text": "Не получилось сохранить — попробуйте ещё раз.",
}


def visible_steps(event_type: str | None, flags: dict[str, bool]) -> list[WizardStep]:
    """Шаги, видимые для текущего типа события и текущих тумблеров модулей — порядок
    исходного кортежа `STEPS` сохраняется, ничего не пересортировывается."""
    out: list[WizardStep] = []
    for step in STEPS:
        if step.event_types is not None and event_type not in step.event_types:
            continue
        if step.requires and not flags.get(step.requires):
            continue
        out.append(step)
    return out


def step_numbers(steps: list[WizardStep]) -> dict[str, tuple[int, int]]:
    """«Шаг n из m» — только по шагам с полями, тот же знаменатель, что у «{done} из {total}
    готово» (приёмка 10.10: рядом стояли «из 11» и «Шаг 6 из 14»). Подсказки (`note`/`link`)
    номера не получают."""
    counted = [s.key for s in steps if s.kind == "fields"]
    return {key: (i, len(counted)) for i, key in enumerate(counted, start=1)}


def step_done(step: WizardStep, filled: dict[str, bool]) -> bool:
    """«Пройден» ли шаг: `note`/`link` — никогда (в прогресс не идут), `fields` — по
    `done_rule` ("all" — все поля шага заданы, "any" — хотя бы одно)."""
    if step.kind != "fields":
        return False
    if not step.fields:
        return False
    values = [bool(filled.get(key)) for key in step.fields]
    if step.done_rule == "any":
        return any(values)
    return all(values)


def city_steps(steps: list[WizardStep]) -> list[WizardStep]:
    """Повторная настройка одного города. Исключаем все общие поля, включая пресеты."""
    from domain.settings.schema import SETTINGS_SCHEMA

    result = []
    for step in steps:
        if step.key in ("reg_prompts", "readiness"):
            result.append(step)
            continue
        fields = tuple(key for key in step.fields if SETTINGS_SCHEMA[key].get("per_city"))
        if not fields:
            continue
        if step.key == "season":
            step = replace(step, title="🗓 Дата начала форума",
                           hint="Первый день форума в этом городе в формате ДД.ММ.ГГГГ. От него зависят QR, SOS и меню дня.")
        elif step.key == "welcome":
            step = replace(step, hint="Текст приветствия для этого города. Фото общее для всех городов.")
        elif step.key == "event_info":
            step = replace(step, title="🎪 Даты и площадка", hint="Укажите даты для участников, время, название и адрес площадки.")
        result.append(replace(step, fields=fields))
    return result
