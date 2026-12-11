"""Phase 19 (Mini App): КОРНЕВОЙ aiogram-free модуль — переехал сюда целиком из
`domain/game/labels.py` (там остался шим-реэкспорт). Импортировать `game_labels`, НЕ
`domain.game.labels`: второй через пакетный `handlers/__init__.py` тянет aiogram.

Phase 16 (16-01, GAME-UI-01): единственный источник RU-подписей категорий/типов
подтверждения геймификации. Делегатский рендер (`handlers/user_actions.py`) — прямой
потребитель с этого коммита. `handlers/game/admin_gamification.py`'s `_proof_types_label`/
`_GAME_PROOF_LABELS` — синхронная копия для синхронных рендеров модерации
(`_render_submission_card`, чекбоксы визарда), оставлена намеренно (см. 16-03-SUMMARY).

Phase 16 (16-03, GAME-UI-03): сюда же переехал ЧИСТЫЙ рендер карточки задания
(`render_task_card_text` + `task_deadline_short`) из user_actions.py — менеджерское превью
(«👁 Как видит делегат», финальный шаг визарда) и делегатская карточка рисуются ОДНОЙ
функцией, а не двумя шаблонами, которые могут разойтись. Модуль без роутера/хендлеров.

Фейл-софт: неизвестный код категории/типа подтверждения никогда не роняет рендер —
возвращается как есть.

Phase 32 (32-04, D-25/D-27/D-28/D-24): сюда же — показ задания без срока делегату («без
срока», а не служебная метка «конца времён»), штраф за просрочку (одна формула на проект,
строка-подсказка на карточке ДО сдачи) и видимость/порядок заданий для амбассадора
(`visible_tasks_for`, `sort_tasks_for_ambassador`) — ОДНА функция каждого правила для бота и
Mini App разом, а не по копии на поверхность. Менеджерским экранам — свой синхронный
`task_deadline_admin` (без реестра, формат параметром): перевод существующих читателей на
него — планы 32-06, 32-07 и 32-14 (см. «Карту читателей» в 32-04-PLAN.md), не этот план.
"""
import html
from datetime import datetime

from database.db import GAME_CATEGORIES, GAME_PROOF_TYPES, NO_DEADLINE_AT, parse_proof_types, task_title
from services.infra.ru_plural import agree_placeholder
from services.infra.timeutil import msk_now
from domain.cities import get_setting_typed_for_city

# code (GAME_CATEGORIES) -> registry key name (game_category_label_{light,medium,hard,
# referral,special}) — один код на один ключ, порядок не важен (lookup by dict, not order).
_CATEGORY_KEY: dict[str, str] = {
    "Light": "game_category_label_light",
    "Medium": "game_category_label_medium",
    "Hard": "game_category_label_hard",
    "Referral": "game_category_label_referral",
    "Special": "game_category_label_special",
}

# Phase 17.1 (17.1-01): подписи типов подтверждения переехали из литералов в реестр —
# зеркало _CATEGORY_KEY выше (code (GAME_PROOF_TYPES) -> имя ключа game_proof_type_label_*).
# Дефолты в SETTINGS_SCHEMA байт-в-байт равны прежнему словарю PROOF_TYPE_LABELS, который
# сам был дословной копией handlers/game/admin_gamification.py::_GAME_PROOF_LABELS (админская
# копия остаётся литеральной до 16-03 — он репойнтит её сюда).
_PROOF_TYPE_KEY: dict[str, str] = {
    "photo": "game_proof_type_label_photo",
    "pdf": "game_proof_type_label_pdf",
    "text": "game_proof_type_label_text",
    "link": "game_proof_type_label_link",
}


async def category_label(code: str, city: str | None = None) -> str:
    """RU-подпись категории задания. Код не найден в _CATEGORY_KEY -> код без изменений.
    `city` — event_city человека, которому показывается подпись; без города — общее значение."""
    key = _CATEGORY_KEY.get(code)
    if key is None:
        return code
    return await get_setting_typed_for_city(key, city)


async def proof_types_label(raw: str | None, city: str | None = None, *, lang="ru", tr_map=None) -> str:
    """Пустой список типов -> `game_proof_type_unspecified_text` («не важно» по умолчанию);
    иначе RU-подписи через « + », в порядке GAME_PROOF_TYPES (не порядке ввода) —
    byte-identical к admin_gamification.py's _proof_types_label для того же входа, пока
    менеджер не переопределил подписи в настройках."""
    from services.i18n.i18n import tr

    keys = [_PROOF_TYPE_KEY[c] for c in parse_proof_types(raw)] or ["game_proof_type_unspecified_text"]
    labels = [tr(await get_setting_typed_for_city(key, city), lang, tr_map or {}) for key in keys]
    return " + ".join(labels)


async def proof_required_hint(raw: str | None, city: str | None = None, *, lang="ru", tr_map=None) -> str:
    """Отказ сдать не тот тип: та же подпись, что на карточке задания."""
    from services.i18n.i18n import tr

    label = await proof_types_label(raw, city, lang=lang, tr_map=tr_map)
    return f"{tr('Нужно прислать', lang, tr_map or {})}: {label}."


def _name_token(raw) -> str | None:
    """Видимое имя. Голый номер и @номер — не имя, даже если так записан ник."""
    original = str(raw).strip() if raw is not None else ""
    if not original:
        return None
    probe = original[1:].strip() if original.startswith("@") else original
    if not probe or probe.isdigit():
        return None
    return original


def public_name_or_none(full_name, username) -> str | None:
    """Первое настоящее имя: ФИО, затем ник. None, если оба пустые или числовые."""
    for raw in (full_name, username):
        token = _name_token(raw)
        if token:
            return token
    return None


def public_participant_name(full_name, username) -> str:
    """Имя в публичном рейтинге. Пустое имя и голый номер не подменяются telegram id."""
    return public_name_or_none(full_name, username) or "Участник"


def profile_display_name(full_name, username, first_name, fallback: str) -> str:
    """Имя в профиле: то же правило, что у публичного рейтинга, затем текст реестра."""
    shown = public_name_or_none(full_name, username)
    if shown is None:
        shown = public_name_or_none(first_name, None)
    return shown or fallback


def task_deadline(task: dict) -> datetime | None:
    """`deadline_at` строкой -> naive-датой по Москве, как её и вводил менеджер, или `None`
    (дедлайна нет / строку не разобрать). Единственный разбор этого поля в модуле —
    `task_deadline_short` и `sort_tasks_for_delegate` зовут его, а не strptime по копии.

    Phase 32 (32-04, D-27): `deadline_at`, равная служебной метке `NO_DEADLINE_AT` (задание
    без собственного дедлайна), тоже даёт `None` — так задание «без срока» никогда не
    считается просроченным и автоматически встаёт в хвост открытых у `sort_tasks_for_delegate`
    (группа 0, ключ `_NO_DEADLINE` = `datetime.max`, дальше всех настоящих дат)."""
    if task.get("deadline_at") == NO_DEADLINE_AT:
        return None
    try:
        return datetime.strptime(task["deadline_at"], "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, KeyError):
        return None


def task_has_deadline(task: dict) -> bool:
    """Phase 32 (32-04, D-27): единственный предикат «у задания есть срок» на весь проект —
    напоминания (план 32-08), штраф (`penalty_hint_line` ниже, план 32-07) и визард (план
    32-12) зовут его, а не сравнивают `deadline_at` со строкой сами."""
    return task_deadline(task) is not None


def task_deadline_short(task: dict) -> tuple[str, bool]:
    """(dd.mm display, is_overdue) — shared by the delegate list line, the delegate card and
    the manager preview. Quick 260819-gtl: short dd.mm date (CONTEXT.md decision 3), not the
    full dd.mm.yyyy hh:mm. Moved here verbatim from user_actions.py in 16-03.

    Квик 260919-m9x: «сейчас» — московское (`services.infra.timeutil.msk_now`), а не
    `datetime.now()`. Дедлайн менеджер вводит по Москве, а контейнер на проде живёт в UTC:
    задание «до 23:59» считалось открытым ещё три часа, до 02:59 МСК следующих суток —
    расходилось и со строкой «срок вышел», и с обратным отсчётом дней в приложении, который
    уже считался по Москве (`miniapp/routers/tasks.py::_deadline_days_left`).

    Phase 32 (32-04, D-27): задание без срока (метка `NO_DEADLINE_AT`) даёт `("", False)` —
    пустую строку, не сырую служебную метку; поведение для разбираемой даты и для мусора
    (строка есть, но не парсится, или поля нет вовсе) не меняется."""
    if task.get("deadline_at") == NO_DEADLINE_AT:
        return "", False
    dt = task_deadline(task)
    if dt is None:
        return str(task.get("deadline_at") or "—"), False
    return dt.strftime("%d.%m"), dt <= msk_now()


async def task_deadline_text(task: dict, city: str | None = None) -> str:
    """Phase 32 (32-04, D-27): срок ДЕЛЕГАТУ человеческими словами — короткая дата (как и
    раньше), а при отсутствии срока текст из реестра `game_task_no_deadline_text` («без
    срока» по умолчанию) вместо пустой строки/служебной метки. Единственное место, где текст
    показа срока делегату подставляется из реестра — карточка (`render_task_card_text`) и
    любой будущий делегатский экран зовут эту функцию, а не собирают строку сами."""
    short, _overdue = task_deadline_short(task)
    if short:
        return short
    return await get_setting_typed_for_city("game_task_no_deadline_text", city)


def task_deadline_admin(task: dict, fmt: str = "%d.%m %H:%M") -> str:
    """Phase 32 (32-04, D-27): срок МЕНЕДЖЕРУ — синхронная, реестра не читает (менеджерские
    экраны проекта собираются литералами модуля, та же граница, что у бейджа
    `handlers/game/game_review_render.py`). Формат приходит параметром: бот печатает
    `%d.%m %H:%M`, веб-редактор Mini App — `%d.%m.%Y %H:%M`. Срока нет -> литерал «без срока»;
    строку разобрать не удалось -> прежний фейл-софт (значение как есть, `—` для пустого) —
    byte-identical копия `_game_task_deadline_display` (`handlers/game/admin_gamification.py`) для
    ветки успешного разбора. Единственный помощник, которым менеджерским экранам разрешено
    печатать срок — приватные копии удаляют планы 32-07 и 32-14, дальше собственный
    `strptime` по `deadline_at` запрещён структурным сторожем плана 32-14."""
    raw = task.get("deadline_at")
    if raw == NO_DEADLINE_AT:
        return "без срока"
    try:
        return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").strftime(fmt)
    except (TypeError, ValueError):
        return str(raw or "—")


# Сортировочный «конец времён» для задания без дедлайна: такое задание не просрочено
# никогда, и в группе открытых оно должно стоять последним, а не первым.
_NO_DEADLINE = datetime.max


def sort_tasks_for_delegate(tasks: list[dict]) -> list[dict]:
    """Порядок делегатского списка заданий: сначала ОТКРЫТЫЕ (срок не вышел) — ближайший
    дедлайн выше, потом ПРОСРОЧЕННЫЕ — свежие выше. Чистая функция: ни БД, ни реестра,
    исходный список не меняется (общая для бота и Mini App, как и весь этот модуль).

    Зачем (квик 260919-m9x): `database.db.list_active_tasks` отдаёт `ORDER BY deadline_at
    ASC`, дедлайн мягкий (A-05), архивируют задания руками — поэтому наверху делегатского
    списка стояли самые старые, августовские задания, а свежее уезжало на вторую страницу
    (в боте страница — шесть штук). На проде это стоило 200 сдач, ушедших в задания с
    истёкшим дедлайном, из которых 195 менеджер отклонил руками."""
    def key(task: dict):
        dt = task_deadline(task)
        if dt is None:
            return (0, _NO_DEADLINE, task.get("id") or 0)
        if dt <= msk_now():
            # Просроченные — вторая группа; внутри неё свежие выше (обратный порядок даты).
            return (1, -dt.timestamp(), task.get("id") or 0)
        return (0, dt, task.get("id") or 0)

    # Две группы сравниваются только между собой (ключ начинается с номера группы), поэтому
    # разнотипные вторые элементы (datetime у открытых, float у просроченных) не встречаются.
    return sorted(tasks, key=key)


def fill_template(template: str, **subs) -> str:
    """Подстановка в шаблон, который правит менеджер (T-073-03-05, тот же приём, что
    `handlers/i18n/reg_i18n.py::tr_fmt`) — `.replace("{key}", str(value))` цепочкой, НЕ
    `.format()`. Менеджерский текст может содержать посторонний `{`/`}` (случайно набранный
    символ, скопированная ссылка вида `{id}`), на котором `.format()` поднимает `KeyError`/
    `IndexError`/`ValueError` и роняет всю отправку; лишний неизвестный `{плейсхолдер}`
    остаётся в тексте как есть, а не превращается в исключение.

    Тексты игры и волн несут «{coins} баллов»: слово сразу за числовым плейсхолдером получает
    форму под его значение (`agree_placeholder`: «1 балл», «22 балла») — до подстановки, так что
    название задания или имя в подставленных значениях не трогаются."""
    for key, value in subs.items():
        template = agree_placeholder(template, key, value)
    for key, value in subs.items():
        template = template.replace("{" + key + "}", str(value))
    return template


def penalized_coins(coins: int, percent: int) -> int:
    """Phase 32 (32-04, D-25/D-35): единственная формула штрафа за сдачу после дедлайна на
    весь проект — карточка задания (`penalty_hint_line` ниже) и одобрение сдачи (план 32-07)
    считают ОДНО и то же, тест сравнивает обе точки (T-32-04-04). `percent` вне 0..100
    приводится к границам (защита от опечатки в настройке, D-35 — «один процент на
    событие»); результат округляется ВНИЗ (`coins - coins * percent // 100`), чтобы делегат
    никогда не получил больше обещанного, и не может уйти в минус."""
    percent = max(0, min(100, percent))
    return max(0, coins - coins * percent // 100)


async def penalty_hint_line(task: dict, city: str | None = None) -> str | None:
    """Phase 32 (32-04, D-25): строка штрафа ДО сдачи — «после дедлайна — 70 баллов вместо
    100». `None`, если у задания нет срока (штраф без дедлайна бессмыслен) ИЛИ
    `game_late_penalty_percent` равен 0 — на событиях без штрафа (дефолт на каждом живом
    событии) карточка не меняется вовсе."""
    if not task_has_deadline(task):
        return None
    percent = await get_setting_typed_for_city("game_late_penalty_percent", city)
    if not percent:
        return None
    dt = task_deadline(task)
    coins = task["coins"]
    penalized = penalized_coins(coins, percent)
    template = await get_setting_typed_for_city("game_task_penalty_hint_text", city)
    return fill_template(template, deadline=dt.strftime("%d.%m %H:%M"), penalized=penalized, coins=coins)


async def render_task_card_text(
    task: dict, status_line: str, attempt: int | None, city: str | None = None,
    *, lang="ru", tr_map=None,
) -> str:
    """Phase 16 (16-01, GAME-UI-01): the task CARD shown when a delegate taps a task's button
    on the list -- title, RU category/coins/deadline, a composed status/attempt line, a
    proof-type hint, and the full description in a `<blockquote expandable>` (HTML-escaped
    BEFORE wrapping -- T-16-01-03). Caller truncates the RESULT for a photo caption's 1024-char
    limit (this function itself targets the no-photo/plain-message path, no ceiling of its
    own). `attempt` is accepted for interface parity with the caller (pre-composed into
    `status_line` already, not re-derived here). Accepts a real `game_tasks` row OR a
    task-shaped dict (the wizard preview builds one from FSM data before anything is saved).
    Moved here verbatim from user_actions.py in 16-03 (GAME-UI-03).

    Phase 32 (32-04, D-25/D-27): деталь дедлайна на второй строке получает ветку «без срока»
    (вместо «до {дата}» — просто текст `task_deadline_text`, без «до»); сразу под ней —
    строка штрафа `penalty_hint_line`, когда та не `None`. При проценте штрафа 0 и наличии
    срока вторая строка и остальной рендер байт-в-байт равны поведению до этого плана."""
    title = html.escape(task_title(task))
    category = await category_label(task["category"], city)
    deadline, overdue = task_deadline_short(task)
    if deadline:
        deadline_line = f"{category} · {task['coins']}🪙 · до {deadline}"
    else:
        deadline_line = f"{category} · {task['coins']}🪙 · {await task_deadline_text(task, city)}"
    lines = [f"<b>{title}</b>", deadline_line]
    if overdue:
        # A-05 (созвон 13.08): дедлайн мягкий, сдача разрешена, решение по коинам остаётся за
        # менеджером. Phase 17.1 (17.1-01): сама формулировка — в реестре.
        lines.append(await get_setting_typed_for_city("game_task_overdue_hint_text", city))
    penalty_line = await penalty_hint_line(task, city)
    if penalty_line is not None:
        lines.append(penalty_line)
    status_label = await get_setting_typed_for_city("game_task_detail_status_label", city)
    lines.append(status_label.format(status=status_line))
    from services.i18n.i18n import tr

    proof_label = tr("Нужно прислать", lang, tr_map or {})
    proof_types = await proof_types_label(task.get("proof_type"), city, lang=lang, tr_map=tr_map)
    lines.append(f"{proof_label}: {proof_types}")
    lines.append("")
    lines.append(f"<blockquote expandable>{html.escape(str(task['text']))}</blockquote>")
    return "\n".join(lines)


def visible_tasks_for(
    tasks: list[dict], *, is_ambassador: bool, eligible_wave_ids: set[int],
    open_wave_ids: set[int] | None = None,
) -> list[dict]:
    """Phase 32 (32-04, D-28/D-31/D-38): единственное правило видимости задания на весь
    проект — бот (`handlers/user_actions.py`) и Mini App (`miniapp/routers/tasks.py`) зовут
    ЭТУ функцию, а не пишут фильтр в экране (T-32-04-01: вторая копия правила была бы дырой).

    Задание с `audience == "ambassadors"` не отдаётся не-амбассадору (D-28); `audience`,
    равный `None`/пустой строке, читается как «всем» (у существующих заданий колонка
    пуста). Задание с непустым `wave_id` не отдаётся амбассадору, для которого эта волна
    недоступна (`wave_id not in eligible_wave_ids`) — D-31 «вступил посреди волны, участвует
    только в заданиях вне волн», то же правило автоматически закрывает вернувшегося (D-38).
    Всё остальное отдаётся. Исходный список не меняется — только фильтрует, состав не
    сортирует (сортировка — `sort_tasks_for_ambassador`).

    Фикс находки CR-03 (32-REVIEW.md): у НЕ-амбассадора задание `audience="all"`, привязанное
    к волне, раньше отдавалось всегда — черновик/будущая/уже закрытая волна утекала кому
    угодно. Новый необязательный `open_wave_ids` (по умолчанию `None` — прежнее поведение)
    сужает такое задание до волн, которые прямо сейчас идут (`services.amb.ambassador_waves.
    wave_open`), той же формой множества id, что и `eligible_wave_ids`. `None` — сознательный
    сохранённый пробел: Mini App (`miniapp/routers/tasks.py`/`submissions.py`) пока не
    передаёт этот параметр вовсе (см. отчёт фиксера находки — какую правку туда нужно
    добавить, чтобы закрыть пробел и там); бот (`handlers/user_actions.py`) передаёт его
    всегда, поэтому там пробел закрыт полностью."""
    result = []
    for task in tasks:
        audience = task.get("audience") or "all"
        if audience == "ambassadors" and not is_ambassador:
            continue
        wave_id = task.get("wave_id")
        if wave_id:
            if is_ambassador:
                if wave_id not in eligible_wave_ids:
                    continue
            elif open_wave_ids is not None and wave_id not in open_wave_ids:
                continue
        result.append(task)
    return result


async def task_visible_to(user: dict | None, task: dict) -> bool:
    """WR-08 (32-REVIEW.md): ОДНО ЗАДАНИЕ — та же проверка, что и `visible_tasks_for` на
    списке, для точек входа по голому `task_id` (карточка/начало сдачи), которые раньше
    перепроверяли только архив и город: вышедший из амбассадоров (D-32) со старым сообщением
    списка на руках мог открыть и сдать амбассадорское задание или задание волны напрямую,
    минуя список вовсе. Ленивые импорты (`database.db.list_waves` через `services.
    ambassador_waves.wave_visibility_ids`, `cities`) — этот модуль корневой для Mini App,
    таскать их на уровень модуля незачем ни боту, ни веб-процессу."""
    from domain.cities import cities_module_on, city_scope, normalize_city
    from services.amb.ambassador_waves import wave_visibility_ids

    is_ambassador = bool(user and user.get("is_ambassador"))
    cities_on = await cities_module_on()
    code = normalize_city(user.get("event_city") if user else None) if cities_on else None
    wave_ids, open_ids = await wave_visibility_ids(
        user, city_scope=city_scope(code) if cities_on else None,
    )
    return bool(visible_tasks_for(
        [task], is_ambassador=is_ambassador, eligible_wave_ids=wave_ids, open_wave_ids=open_ids,
    ))


# D-02: «путь» — предпочтение ПОРЯДКА показа, а не новое поле задания (у задания уже есть
# `category` — заводить вторую ось означало бы два источника правды, которые может развести
# правка одного без другого). "invite" поднимает категорию Referral (задания «пригласи»),
# "content" — все остальные категории; путь, которого нет в словаре (в т.ч. `None` — «не
# выбран»), не участвует в сортировке вовсе (D-24).
_PATH_CATEGORIES: dict[str, tuple[str, ...]] = {
    "invite": ("Referral",),
    "content": tuple(c for c in GAME_CATEGORIES if c != "Referral"),
}


def sort_tasks_for_ambassador(
    tasks: list[dict], *, is_ambassador: bool, path: str | None,
) -> list[dict]:
    """Phase 32 (32-04, D-24/D-28): второй чистый пересорт ПОВЕРХ `sort_tasks_for_delegate`
    (порядок по сроку сохраняется внутри каждой группы) — единственный для бота и Mini App.
    У амбассадора задания `audience == "ambassadors"` поднимаются в начало отдельным блоком
    независимо от пути (D-28); внутри каждого блока первыми идут задания выбранного пути —
    `path` меняет ТОЛЬКО порядок, не состав и не баллы (D-02, D-24). Путь можно не выбирать:
    `path=None` не меняет порядок вовсе (у не-амбассадора без пути результат байт-в-байт
    равен `sort_tasks_for_delegate`). Перестановка, а не фильтр — состав как множество `id`
    на входе и выходе совпадает."""
    ordered = sort_tasks_for_delegate(tasks)
    if not is_ambassador and path is None:
        return ordered
    path_categories = _PATH_CATEGORIES.get(path, ())

    def block_key(task: dict) -> int:
        audience = task.get("audience") or "all"
        return 0 if (is_ambassador and audience == "ambassadors") else 1

    def path_key(task: dict) -> int:
        if not path_categories:
            return 0
        return 0 if task.get("category") in path_categories else 1

    # sorted() стабильна: внутри одинаковых (block_key, path_key) порядок из `ordered`
    # (по сроку) сохраняется.
    return sorted(ordered, key=lambda t: (block_key(t), path_key(t)))


def ambassador_block_index(tasks: list[dict]) -> int:
    """Phase 32 (32-04, D-28): сколько первых элементов УЖЕ ОТСОРТИРОВАННОГО
    (`sort_tasks_for_ambassador`) списка относятся к амбассадорскому блоку — экрану нужно
    знать, куда вставить заголовок `ambassador_block_header_text`. Ноль, если блока нет."""
    count = 0
    for task in tasks:
        if (task.get("audience") or "all") == "ambassadors":
            count += 1
        else:
            break
    return count


__all__ = [
    "ambassador_block_index",
    "category_label",
    "fill_template",
    "penalized_coins",
    "penalty_hint_line",
    "proof_types_label",
    "render_task_card_text",
    "sort_tasks_for_ambassador",
    "sort_tasks_for_delegate",
    "task_deadline",
    "task_deadline_admin",
    "task_deadline_short",
    "task_deadline_text",
    "task_has_deadline",
    "task_visible_to",
    "visible_tasks_for",
]
