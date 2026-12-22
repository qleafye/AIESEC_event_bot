"""Phase 27 (27-02, LANG-02/LANG-08 — ярус A) — рукописный английский служебных слов анкеты,
текстов ошибок валидации и подсказок «Пропустить»/«Другое». Корневой модуль-словарь, сосед
`domain/regform/labels.py`/`domain/regform/options.py` — литералы и никакой логики, ни одного импорта проекта.

Почему руками, а не машиной. Эти строки участвуют в жёстких сравнениях aiogram-фильтров
(`F.text == "Отмена"`, `F.text.in_({"Отмена", "/cancel"})`) и в проверках `domain/regform/engine.py`
(`_MEMBERSHIP_STEPS`, `_SKIP_TEXT_ERRORS`, `_BESPOKE_CHOICE`). Машинный перевод недетерминирован
между версиями модели движка (argos-translate-lt) — после апдейта движка перевод той же русской
строки может выйти другим словом, и фильтр «Cancel»/«Skip» в коде расклеится молча (делегат
нажмёт кнопку, а бот её не узнает). Этих строк ~50, они не меняются годами — машинный перевод
здесь ничего не экономит, а риск создаёт постоянный.

Почему латиница здесь законна. `tests/test_ru_brand_wording_260824.py` сканирует
`SETTINGS_SCHEMA`, `REG_LABELS`, `reg_options`, `miniapp/static/js/**` и три человеческих дока
на латинские «AIESEC»/«YouLead» (правило владельца, закон РФ о рекламе). Этот модуль — ИСТОЧНИК
английских текстов фазы 27, а не текст ДЛЯ РУССКОГО делегата — он вне скана намеренно, и
ослаблять `_EXEMPT_RE`/`LATIN_OWNER_BRAND_SUBSTRINGS` сторожа ради него — неправильный ход
(это ломало бы саму защиту бренда для всех остальных случаев).

Ярус B (контент менеджера: тексты вопросов, варианты ответов, экраны анкеты) сюда не входит —
он живёт в `translations` (план 27-02, `database/db.py`) и переводится машиной фоново (план 27-03).
`services/i18n/i18n.py::tr()` смотрит сначала этот словарь (`UI_EN`), потом карту `translations`,
потом отдаёт русский как есть (fail-soft, D-04).

Литералы сверены копированием из `domain/regform/engine.py` (`_CHOICE_EMPTY_ERROR`, `_CHOICE_OTHER_PROMPT`,
`_BESPOKE_CHOICE`, `_SKIP_TEXT_ERRORS`, `_MEMBERSHIP_STEPS`, `_GENERIC_FALLBACK_LABEL`,
`validate_date_range`), `handlers/reg/reg_flow.py` (кнопки подтверждения/отмены/сохранения) и
`keyboards/builders.py` (`get_cancel_kb`/`get_confirm_kb`/`get_phone_kb`/`get_skip_kb`) на дату
плана (2026-09-06) — несовпадение хотя бы на один символ (кавычку-ёлочку, точку) означает, что
`services/i18n/i18n.py::tr()` не найдёт строку в этом словаре и молча пропустит её в машинный ярус
(fail-soft, не падение — но тихий пробел, который `tests/test_i18n_core_27.py` ловит там, где
может интроспекцией, а где не может — держит явным списком с пометкой «сверено на дату плана»).
"""

# Ключ — точный русский литерал из кода (aiogram-фильтр или текст ошибки domain/regform/engine.py),
# значение — рукописный английский. Порядок — как встречается в domain/regform/engine.py/reg_flow.py/
# keyboards/builders.py: сначала служебные слова, потом тексты ошибок валидации.
UI_EN: dict[str, str] = {
    # ── Служебные слова (aiogram-фильтры + инлайн-кнопки мастера регистрации) ──────────────
    "Готово": "Done",
    # Приёмка 09.10: заголовок кнопок развилки резюме (handlers/reg/reg_resume_fork.py::FORK_PICK_TITLE).
    "👇 Выбери способ:": "👇 Choose an option:",
    "Отмена": "Cancel",
    "Пропустить": "Skip",
    "Другое": "Other",
    "Всё верно": "Looks good",
    "Изменить": "Edit",
    "Да, отменить": "Yes, cancel",
    "Нет, продолжить": "No, continue",
    "Да": "Yes",
    "Нет": "No",
    "Сохранено": "Saved",
    "✅ Принято": "✅ Accepted",
    # Квик 260917-en (найдено при ревизии этого модуля, Rule 1 — тихий пробел): запись выше
    # НИКОГДА не совпадала — `reg_i18n.tr_text`/`tr_for` сначала отделяют ведущий эмодзи
    # (`split_leading_symbols`) и ищут в UI_EN уже голый остаток «Принято», а не «✅ Принято»
    # целиком (см. reg_flow.py::consent_renew_accept → `tr_for(callback, "✅ Принято")`).
    # Оставляем строку выше нетронутой (вдруг где-то есть прямой вызов без сплита) и добавляем
    # рабочий ключ без эмодзи.
    "Принято": "Accepted",
    # attendance_format: значения УЖЕ латиницей в русской анкете — тождественная запись, чтобы
    # обратный индекс (EN_TO_RU, план 27-05) находил канонический русский вариант при вводе.
    "Offline": "Offline",
    "Online": "Online",
    "0": "0",
    "1–2": "1–2",
    "3–5": "3–5",
    "6–10": "6–10",
    "Более 10": "More than 10",
    "Сначала читаю переписку": "I read the messages first",
    "Подключаюсь к общению": "I join the conversation",
    "Начинаю разговор": "I start a conversation",
    "Познакомлюсь с участниками": "I'll get to know other participants",
    "Проведу время в телефоне": "I'll spend time on my phone",
    # informal_day (_MEMBERSHIP_STEPS) — третий допустимый вариант ответа, не «Да»/«Нет».
    "Буду только в онлайне": "Online only",

    # ── _CHOICE_STEPS: общий текст ошибки/подсказки «Другое» на 10 choice-шагов ────────────
    "Выбери вариант на клавиатуре или напиши ответ.": "Choose an option on the keyboard or type your answer.",
    "Напиши свой вариант:": "Type your own answer:",

    # ── _BESPOKE_CHOICE: свой текст ошибки/подсказки на каждый из 5 шагов ──────────────────
    "Выбери город на клавиатуре или напиши свой.": "Choose a city on the keyboard or type your own.",
    "Напиши название своего города:": "Type the name of your city:",
    "Выбери один из вариантов или напиши свой.": "Choose one of the options or type your own.",
    "Выбери локальный комитет из списка или напиши свой.": "Choose a Local Committee from the list or type your own.",
    "Напиши название своего ЛК:": "Type the name of your LC:",
    "Выбери позицию из списка или напиши свою.": "Choose a position from the list or type your own.",
    "Напиши свою позицию:": "Type your position:",
    "Выбери ВУЗ из списка или напиши свой.": "Choose your university from the list or type your own.",
    "Напиши название своего ВУЗа:": "Type the name of your university:",

    # ── _SKIP_TEXT_ERRORS: общий текст на 10 из 11 шагов + свой у work_sphere ──────────────
    "Напиши или нажми «Пропустить».": "Type your answer or tap «Skip».",
    "Напиши сферу работы или нажми «Пропустить».": "Type your field of work or tap «Skip».",

    # ── _MEMBERSHIP_STEPS: жёсткая проверка допустимых литералов ───────────────────────────
    "Выбери «Да» или «Нет».": "Choose «Yes» or «No».",
    "Выбери один из вариантов.": "Choose one of the options.",
    "Выбери «Offline» или «Online».": "Choose «Offline» or «Online».",

    # ── _GENERIC_FALLBACK_LABEL: подпись вопроса без записи в REG_LABELS ───────────────────
    "Выбери вариант": "Choose an option",
    "Выбери варианты": "Choose options",
    "Дата": "Date",

    # ── Остальные тексты ошибок _validate_answer_core (по одному на явную ветку шага) ──────
    "Укажи ФИО полностью (минимум фамилию и имя).": "Enter your full name (at least last and first name).",
    "Укажи корректный возраст числом от 10 до 120.": "Enter a valid age as a number from 10 to 120.",
    "Укажи корректный email (например, name@example.com).": "Enter a valid email (e.g. name@example.com).",
    "Укажи номер телефона цифрами, можно с плюсом впереди, например «+79161234567», или нажми «Пропустить».": "Enter your phone number in digits, optionally starting with a plus, e.g. «+79161234567», or tap «Skip».",
    "Укажи корректный номер телефона цифрами, можно с плюсом впереди, например «+79161234567», или нажми «Пропустить».": "Enter a valid phone number in digits, optionally starting with a plus, e.g. «+79161234567», or tap «Skip».",
    "Не удалось проверить согласия. Черновик сохранён — нажми /start, чтобы продолжить.": "Couldn't check consents. Your draft is saved — tap /start to continue.",
    "Укажи номер телефона цифрами, можно с плюсом впереди, например «+79161234567».": "Enter your phone number in digits, optionally starting with a plus, e.g. «+79161234567».",
    "Укажи ник в ВК в формате @username (начинается с @, без пробелов).": "Enter your VK handle as @username (starts with @, no spaces).",
    "Напиши резюме текстом или прикрепи файл (PDF или DOCX).": "Type your resume as text or attach a file (PDF or DOCX).",
    "Выбери курс.": "Choose your year of study.",
    "Выбери «Да!» или «Пока нет».": "Choose «Yes!» or «Not yet».",
    "Выбери хотя бы один вариант.": "Choose at least one option.",
    "Формат даты: ДД.ММ.ГГГГ. Попробуй ещё раз.": "Date format: DD.MM.YYYY. Try again.",
    "Такой даты нет — проверь число и месяц.": "There is no such date — check the day and month.",

    # ── validate_date_range: тексты зашиты внутрь тела функции, недоступны интроспекцией
    # извне (см. tests/test_i18n_core_27.py — там перечислены явным списком, «сверено с
    # domain/regform/engine.py на дату плана», как и требует план) ────────────────────────────────────
    "Дата рождения не может быть в будущем. Проверь и введи ещё раз.": "Date of birth can't be in the future. Please check and re-enter.",
    # Приёмка (стенд, 17.09, живой прогон): прежняя формулировка была ближе к машинному
    # порядку слов ("Please check ... and re-enter"); переставлено на более естественное для
    # английского читателя "problem first" — не текст ошибки-фильтра, правка EN-значения
    # безопасна (докстринг модуля выше — запрет менять EN касается служебных слов в жёстких
    # сравнениях aiogram, не текстов ошибок валидации).
    "Проверь дату рождения (год выглядит неправдоподобно) и введи ещё раз.": "That year doesn't look right — please check your date of birth.",
    "Дата приезда не может быть в прошлом. Введи корректную дату.": "Arrival date can't be in the past. Enter a valid date.",
    "Проверь дату приезда (слишком далеко в будущем) и введи ещё раз.": "Please check your arrival date (too far in the future) and re-enter.",

    # ── Quick 260906 (UAT-фикс 27-05): служебные фразы чата, участвующие не в фильтре, а в
    # прямом отображении — детерминированные, короткие, не меняются годами, ровно тот же
    # довод «руками, не машиной», что у остального яруса A ──────────────────────────────────
    # process_recall_ignore (handlers/registration.py) — текст цитирует подписи кнопок
    # «✅ Оставить»/«✏️ Изменить» дословно, машинный перевод рассинхронизировал бы кавычки.
    "Нажми «✅ Оставить» или «✏️ Изменить».": "Tap «✅ Keep» or «✏️ Edit».",
    # process_consent_ignore (handlers/reg/reg_flow.py) — шаблон с {btn} НЕ статичная строка
    # (btn_text — реестровая настройка `consent_button_text`, LANG-09 её не переводит):
    # переводится ТОЛЬКО обёртка вокруг подписи кнопки, сама подпись остаётся русской и
    # подставляется в оба языка одинаково после словарного поиска.
    "Нажми кнопку «{btn}» для продолжения.": "Tap the «{btn}» button to continue.",

    # ── UAT run 2 (Quick 260906, второй проход): вторая волна находок того же класса —
    # русский экран, даже когда корпус переведён ──────────────────────────────────────────
    # _show_recall_screen (handlers/registration.py) собирает кнопки «✅ Оставить»/
    # «✏️ Изменить» голыми литералами; «Изменить» уже был в этом словаре (служебное слово
    # мастера регистрации выше), а «Оставить» — нет, из-за чего пара расходилась по языку на
    # одном экране (одна кнопка English, другая осталась русской). Ключ без эмодзи —
    # split_leading_symbols (services/i18n/i18n_glossary.py) снимает ведущий «✅ » до словарного
    # поиска, как и у всех остальных кнопок-эмодзи этого словаря.
    "Оставить": "Keep",
    # Квик 260917-en: алерт после тапа «✅ Оставить» на экране «Прошлый ответ»
    # (recall_keep, handlers/registration.py) — отдельная словоформа, найдена
    # tools/i18n_delegate_chat_audit.py. Оба ключа нужны: «✅ Оставили» (с эмодзи) — чтобы
    # tests/test_i18n_literal_corpus_guard_260906.py видел литерал зарегистрированным (тот
    # сравнивает СЫРОЙ аргумент вызова, без сплита символов); «Оставили» (без эмодзи) — чтобы
    # реальный перевод сработал (tr_text сначала отделяет эмодзи-префикс, см. пример-
    # предупреждение у «✅ Принято» выше).
    "✅ Оставили": "✅ Kept",
    "Оставили": "Kept",
    # handlers/game/game_submit_counter.py::game_counter_kb — та же пара «с эмодзи для
    # test_i18n_literal_corpus_guard_260906.py / без эмодзи для реального перевода».
    "❌ Отмена": "❌ Cancel",
    # cancel_registration_dismiss (handlers/reg/reg_flow.py) — алерт «Продолжаем» после «Нет,
    # продолжить» на экране отмены; тот же класс, что «Сохранено»/«✅ Принято» выше.
    "Продолжаем 👍": "Continuing 👍",
    # reg_resume_restart (handlers/reg/reg_resume.py) — вторая кнопка экрана подтверждения
    # «Начать заново». Пара с «Нет, продолжить» (уже в словаре) — раньше «Да, начать заново»
    # была голым литералом мимо любого перевода, и экран показывал смесь языков в одной паре
    # кнопок (тот же класс бага, что у «Оставить»/«Изменить» выше).
    "Да, начать заново": "Yes, start over",

    # ── Квик 260915-skg (P7): вход в приложение — handlers/user_actions.py::open_miniapp_button
    # переводит через reg_i18n.tr_text/tr_kb (ярус A), reply-кнопка меню уже переводилась
    # раньше (keyboards/builders.py::MENU_EN). Дефолты реестра (domain/settings/schema.py:
    # miniapp_open_text/miniapp_open_button/miniapp_disabled_text) — три дословных ключа.
    # «📱 Открыть приложение» начинается с эмодзи -> tr_text отделяет его до перевода
    # (split_leading_symbols), ключ здесь БЕЗ эмодзи (тот же приём, что «Оставить»/«Изменить»).
    "Открыть приложение": "Open the app",
    # Квик 260917-en (живая проверка 17.09): кнопка «📱 Заполнить в приложении» под приветствием
    # (handlers/registration.py::_reg_form_cta_kb) — та же причина и тот же приём, что у
    # «Открыть приложение» выше: reg_form_cta_text технически в корпусе (группа reg,
    # машинный перевод есть), но подпись короткая и постоянно на виду в UAT — рукописный
    # перевод дефолта надёжнее. Ключ без эмодзи — «📱 » снимается split_leading_symbols'ом.
    "Заполнить в приложении": "Fill in the app",
    # Не начинается с символа — переводится целиком, включая замыкающий эмодзи (tr_text не
    # отделяет замыкающие символы, только ведущие).
    "Всё о мероприятии — в одном экране. Открывай приложение 👇":
        "Everything about the event in one place. Open the app 👇",
    "Приложение временно недоступно. Всё то же самое есть в боте.":
        "The app is temporarily unavailable. Everything is also here in the bot.",

    # ── Квик 260917-en: полный чат бота на английском — служебные слова/короткие кнопки, не
    # регистровый текст (значит, машинный перевод им не нужен и не должен подменяться воркером
    # при апдейте движка — то же обоснование, что у остального яруса A выше). Экраны «🪙 Баланс»/
    # «🏆 Рейтинг»/«🎯 Задания» (handlers/user_actions.py) и «❓ Частые вопросы».
    "История": "History",
    "Рейтинг": "Rating",
    "Баланс": "Balance",
    "Позже →": "Later →",
    "Некорректное задание": "Invalid task",
    "Задание не найдено": "Task not found",
    "Это задание для другого города": "This task is for another city",
    # WR-08 (32-REVIEW.md): гейт mytask_open/mytask_submit_start — задание чужой волны/
    # только-амбассадорское для того, кто им сейчас не является.
    "Это задание сейчас тебе недоступно — загляни в «🎯 Задания».": "This task isn't available "
    "to you right now — check «🎯 Tasks».",
    "Уже отправлено, ожидай проверки": "Already submitted, awaiting review",
    "новое": "new",
    "на проверке": "under review",
    "принято": "accepted",
    "отклонено": "rejected",
    "до": "until",
    # 32-FIX-common-2 (хвост IN-06): список заданий волны в ЛС амбассадору (services/scheduler.py)
    # и метка «Волна N» на экране рейтинга (handlers/user_actions.py::_wave_rating_screen).
    "баллов": "points",
    "Волна": "Wave",
    "срок вышел, сдать ещё можно": "deadline passed, you can still submit",
    "попытка": "attempt",
    "из": "of",
    "сдано": "submitted",
    "Уже пусто": "Already empty",
    "Действие отменено.": "Action cancelled.",
    "Не понял, пришли фото, документ, текст или ссылку.": "Didn't get it — send a photo, document, text or link.",
    "Сдача отменена, части не сохранены.": "Submission cancelled, parts not saved.",
    # Ключи БЕЗ ведущего эмодзи — `tr_text` отделяет «📜 »/«🏆 »/«◀️ »/«📤 »/«← » ДО поиска в этом
    # словаре (`split_leading_symbols`), запись с эмодзи внутри ключа никогда не совпала бы
    # (см. пример-предупреждение у «✅ Принято» выше). «История»/«Рейтинг»/«Баланс» уже заведены
    # бары выше — доп. записей с эмодзи не требуется, эмодзи-префикс возвращается как есть.
    "Сдать": "Submit",
    "Назад": "Back",
    "Раньше": "Earlier",
    "К вопросам": "Back to questions",
    "Страница": "Page",
    # Квик 260917-en: пары «с эмодзи» ниже — ИСКЛЮЧИТЕЛЬНО чтобы
    # tests/test_i18n_literal_corpus_guard_260906.py видел вызов reg_i18n.tr_text("📤 Сдать", ...)
    # зарегистрированным (та проверка сравнивает СЫРОЙ литерал вызова, до сплита символов);
    # реальный перевод берёт бары-ключи выше/ниже. Без бары-версии перевод не сработал бы вовсе
    # (тот самый класс бага «✅ Принято»), без версии-с-эмодзи — только красный тест-сторож.
    "📤 Сдать": "📤 Submit",
    "◀️ Назад": "◀️ Back",
    "← Раньше": "← Earlier",
    "◀️ Баланс": "◀️ Balance",
    "📜 История": "📜 History",
    "🏆 Рейтинг": "🏆 Rating",
    "← К вопросам": "← Back to questions",
    "Вопрос не найден.": "Question not found.",
    "Этот вопрос уже недоступен.": "This question is no longer available.",

    # ── Квик 260917-en: главное меню — «ℹ️ Информация о форуме» / «📞 Контакты» (короткие
    # структурные слова экранов handlers/user_actions.py, не текст менеджера) ────────────────
    "Информация о мероприятии": "Event information",
    "Время": "Time",
    "Место": "Place",
    "Адрес": "Address",
    "Наша площадка": "Our venue",
    "Форум пройдет": "The forum will take place",
    "Конференция пройдет": "The conference will take place",
    "По всем вопросам пиши сюда": "For any questions, message here",
    "Наши группы": "Our groups",

    # ── Квик 260917-en: экраны оплаты (handlers/payment.py) — короткие структурные слова.
    # Ключи БЕЗ ведущего эмодзи: `tr_text` сначала отделяет эмодзи-префикс
    # (`split_leading_symbols`) и ищет в UI_EN уже голый остаток — запись с эмодзи внутри
    # ключа никогда не совпала бы (docstring `services/i18n/i18n_glossary.py::split_leading_symbols`).
    "Реквизиты": "Payment details",
    "Оплачу позже": "I'll pay later",
    "Дедлайн": "Deadline",
    "Штрафы за отмену": "Cancellation penalties",
    "остаток": "remaining",
    # С эмодзи — только для test_i18n_literal_corpus_guard_260906.py (см. комментарий выше
    # про «📤 Сдать»); реальный перевод берёт бары-ключ «Дедлайн» выше.
    "📅 Дедлайн": "📅 Deadline",
    "МСК": "MSK",
    "Чек получен и ждёт проверки.": "Your receipt has been received and is awaiting review.",
    "Оплата подтверждена.": "Payment has been confirmed.",
    "❌ Чек отклонён.": "❌ Receipt rejected.",
    "Причина:": "Reason:",
    "Следующий шаг: нажмите «{menu}» и пришлите новый файл или фото.": (
        "Next step: tap “{menu}” and send a new file or photo."
    ),
    "Загрузка чека через меню сейчас недоступна. Уточните дальнейшие шаги у организаторов.": (
        "Receipt upload from the menu is currently unavailable. Ask the organizers what to do next."
    ),
    "Откройте оплату заново.": "Please reopen the payment screen.",
    "Заявка или тариф изменились. Откройте оплату заново через /start.": (
        "Your application or fee has changed. Use /start to reopen the payment screen."
    ),
    "Не удалось сохранить чек. Попробуй отправить его чуть позже.": (
        "We couldn't save your receipt. Please try sending it again later."
    ),
    "Дата в заявке: {дата}": "Date in your application: {дата}",
    "Одобрена · дата в заявке: {дата}": "Approved · date in your application: {дата}",
    "Уточните актуальный срок оплаты у организаторов.": "Confirm the current payment deadline with the organizers.",
    "Для твоего тарифа участие бесплатно.": "Your ticket is free.",
    "Оплата для этого города сейчас отключена.": "Payments are currently unavailable in this city.",
    "Оплата для этой заявки сейчас недоступна.": "Payment is currently unavailable for this application.",
    "Реквизиты оплаты пока недоступны. Уточни статус у организаторов.": (
        "Payment details are currently unavailable. Ask the organizers about your status."
    ),
    "Не удалось проверить статус оплаты. Попробуй чуть позже.": (
        "We couldn't check your payment status. Please try again later."
    ),

    # ── Квик 260917-en (приёмка 17.09, п. «Согласия»): САМ текст согласия (caption/PDF) —
    # LANG-09, машинно НЕ переводится нигде в проекте, это юридический текст и остаётся так.
    # Кнопка «Согласен(-на)» — не юридический текст, а подпись UI-кнопки (то же обоснование,
    # что у остальных служебных слов яруса A выше) — до этой правки НИ ОДНА из 5 точек показа
    # (registration.py/reg_flow.py/reg_consent.py) не звала tr()/tr_text() над ней вовсе, поэтому
    # даже ручная английская редакция через экран «🌐 Английские тексты» → «📄 Согласия» не имела
    # эффекта (перевод сохранялся, но ни разу не читался). Ярус A здесь — не подмена ручной
    # редакции консента (та жива и обязательна для caption/PDF), а гарантия, что у ОДНОЙ короткой
    # служебной надписи английский текст правильный сразу, без обязательного шага менеджера.
    "Согласен(-на)": "I agree",

    # ── Квик 260917-en (живая проверка 17.09, доп. находка «а»): машинный перевод дал «All
    # right, start registering..» — двойная точка (артефакт движка) и неестественная фраза;
    # короткая, детерминированная, не меняется годами — тот же довод, что у остального яруса A.
    # `handlers/registration.py::_start_registration_flow` (сразу после согласий/до ФИО).
    "Отлично, начинаем регистрацию.": "Great, let's start your application.",
    # Приёмка 09.10: «Изменить» на сводке (handlers/reg/reg_flow.py::start_confirm_edit) и пропуск
    # на экране «Прошлый ответ» (handlers/i18n/reg_i18n.py::display_value_for_step).
    "Давай поправим ответы — пройдём по ним по очереди.": "Let's fix your answers — we'll go through them one by one.",
    "Нажми «Всё верно», чтобы отправить анкету, или «Изменить», чтобы поправить ответы.": "Tap «Looks good» to submit the form, or «Edit» to change your answers.",
    "не указан": "not specified",
    "Отлично, ты пришёл по приглашению друга. Начинаем регистрацию.":
        "Great, you're here through a friend's invite. Let's start your application.",

    # ── Квик 260917-en (живая проверка 17.09, находка «б»): НАЗВАНИЕ документа согласия
    # (`reg_engine.DEFAULT_CONSENTS`), не юридический текст самого согласия — тот остаётся
    # русским всегда (LANG-09). Переводится через `handlers/registration.py::_ask_step` и
    # `handlers/reg/reg_consent.py::_send_renew_card` с ПУСТЫМ tr_map — только точное совпадение
    # с этим литералом; менеджерский override (`reg_prompt_consent_personal_data`) с реальным
    # легальным текстом сюда не попадёт и останется непереведённым намеренно.
    "Согласие на обработку персональных данных": "Consent to personal data processing",
    # Сезонный гейт игры/монет в чате (23.09): делегату прошлого сезона.
    "Нажми /start, чтобы обновить анкету.": "Tap /start to update your application.",
}

# Обратный индекс, построенный из UI_EN (не второй словарь руками) — нужен плану 27-05 для
# канонизации ввода (LANG-06): делегат мог получить английскую кнопку, а сохранить в БД
# обязаны русский канон. Коллизия (два разных русских литерала дали один и тот же английский)
# должна упасть здесь, на импорте модуля, а не тихо потерять один из вариантов в 27-05 —
# `assert` ниже перечисляет конфликтующие пары, чтобы разработчик сразу увидел, что
# исправлять в UI_EN, а не искал баг в канонизации.
EN_TO_RU: dict[str, str] = {}
_collisions: dict[str, list[str]] = {}
for _ru, _en in UI_EN.items():
    if _en in EN_TO_RU and EN_TO_RU[_en] != _ru:
        _collisions.setdefault(_en, [EN_TO_RU[_en]]).append(_ru)
    else:
        EN_TO_RU[_en] = _ru
if _collisions:
    raise AssertionError(
        "UI_EN: несколько русских литералов дали один английский (обратный индекс "
        f"неоднозначен): {_collisions!r}"
    )
del _collisions, _ru, _en

# Множества для фильтров aiogram — выведены из словаря, а не выписаны заново (несовпадение
# c UI_EN тут же стало бы невозможным по построению).
CANCEL_WORDS = frozenset({"Отмена", UI_EN["Отмена"], "/cancel"})
CONFIRM_WORDS = frozenset({"Всё верно", UI_EN["Всё верно"]})
EDIT_WORDS = frozenset({"Изменить", UI_EN["Изменить"]})
DONE_WORDS = frozenset({"Готово", UI_EN["Готово"]})
SKIP_WORDS = frozenset({"Пропустить", UI_EN["Пропустить"]})
OTHER_WORDS = frozenset({"Другое", UI_EN["Другое"]})
YES_WORDS = frozenset({"Да", UI_EN["Да"]})
NO_WORDS = frozenset({"Нет", UI_EN["Нет"]})

# ── Квик 260912 (W5, Задача 2) — подписи плиток главного меню ──────────────────────────────
#
# ОТДЕЛЬНЫЙ словарь, НЕ часть UI_EN. `EN_TO_RU` выше собирается из `UI_EN` автоматически и
# служит ТРЕТЬИМ ярусом `reg_engine.canonical_option` — fallback'ом, не ограниченным
# вариантами ТЕКУЩЕГО шага анкеты (`domain/regform/engine.py:353-378`). Если бы подпись меню лежала в
# `UI_EN`, запись «Payment → Оплата» означала бы, что делегат, написавший «Payment» свободным
# текстом в ОТВЕТ НА ЛЮБОЙ choice-шаг анкеты (город, позиция, что угодно), получил бы в БД
# канон «Оплата» — подмену ответа делегата подписью меню. Подписи меню в канонизацию ответов
# попадать не должны вовсе, поэтому им отдельный словарь.
#
# Ключ — ПОЛНАЯ русская подпись плитки С ведущим эмодзи (без `split_leading_symbols`: здесь
# перевод точечный, по словарю, а не через `services.i18n.i18n.tr()`, который снимает префикс сам).
# Эмодзи в значении — БЕЗ ИЗМЕНЕНИЙ, включая вариационные селекторы («ℹ️», «❓») — иначе входной
# матчинг (`keyboards.builders.MENU_TEXTS`) разойдётся на невидимом символе.
#
# `menu_lang` («🌐 Язык / Language») сюда не входит — подпись уже двуязычна по построению
# (`handlers/reg/reg_lang.py::LANG_MENU_BUTTON_TEXT`). «💳 Оплата» — литерал `keyboards.builders
# .get_main_menu_kb` (кнопка «загрузить чек», не запись `MENU_BUTTONS`), добавлена отдельно.
MENU_EN: dict[str, str] = {
    "🔗 Моя реферальная ссылка": "🔗 My referral link",
    "👥 Мои приглашённые": "👥 My invitees",
    "ℹ️ Информация о форуме": "ℹ️ Forum info",
    "📅 Программа форума": "📅 Forum schedule",
    "ℹ️ О конференции": "ℹ️ Conference info",
    "📅 Программа конференции": "📅 Conference schedule",
    "🗣 Спикеры": "🗣 Speakers",
    "📞 Контакты": "📞 Contacts",
    "❓ Задать вопрос": "❓ Ask a question",
    "❓ Частые вопросы": "❓ FAQ",
    "🪙 Мои баллы": "🪙 My points",
    "🎯 Задания": "🎯 Tasks",
    "📱 Приложение": "📱 App",
    "💳 Оплата": "💳 Payment",
    "🎟 Мой QR": "🎟 My QR",
    # Форум-ночь п.7 (D-XX, «❗ Важное»): список важных рассылок делегату за сегодня.
    "❗ Важное": "❗ Important",
    "📅 Запись на сессии": "📅 Session sign-up",
    "🧭 Тест": "🧭 Quiz",
    # Форум-ночь п.8 (идея №19, SOS): «SOS» — интернациональное слово, пишется одинаково
    # в русском и английском, поэтому перевод — тождественное отображение. Запись всё
    # равно нужна явно (а не через MENU_EN.get(text, text) по умолчанию) — иначе
    # test_menu_en_keys_match_menu_buttons_minus_lang_plus_payment считает кнопку
    # непереведённой (структурная проверка «каждая кнопка меню явно объявлена в MENU_EN»,
    # тот же принцип, что у остальных 15 пунктов).
    "🆘 SOS": "🆘 SOS",
    "✏️ Изменить анкету": "✏️ Edit application",
}
