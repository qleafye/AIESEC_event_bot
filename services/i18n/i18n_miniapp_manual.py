"""Задача «делегатский интерфейс Mini App на английском» (после Phase 27) — ручной английский
для делегатских текстов, которые физически лежат ВНЕ корпуса анкеты (`services/i18n/i18n_sources.py`
::DELEGATE_GROUPS = reg_prompts/reg/party, LANG-08): группы `miniapp`/`game`/`event`, статусные
литералы `miniapp/routers/tasks.py`. `tr()` (`services/i18n/i18n.py`) ищет перевод по хешу
СОДЕРЖИМОГО (`src_hash`), а не по группе реестра — запись в `translations` с `manual=1` здесь
работает для ЛЮБОГО текста, независимо от того, видит ли его корпус/машинный воркер (план 27-03).

Почему не `domain/i18n/ui_en.py` (ярус A): тот словарь — для строк, участвующих в жёстких сравнениях
aiogram-фильтров (докстринг `domain/i18n/ui_en.py`), не для контента интерфейса. Здесь — ярус B,
записанный вручную, а не выучен машиной (`manual=1` — `services/i18n/i18n_worker.py::drain()` эти
строки не трогает, LANG-05).

Владелец (17.09, приёмка): «машинные переводы плохие» — часть строк из ГРУППЫ `reg_prompts`
(корпус анкеты) тоже уже прогнана машиной с посредственным качеством. `MANUAL_EN` НИЖЕ поэтому
включает и несколько ключевых строк анкеты, явно названных в приёмке (карточка «Образование»,
вилки города/трека, «Продолжить в чате», обзор перед отправкой) — `seed()` перезаписывает их
машинный перевод РУЧНЫМ (тот же `upsert_translation(manual=1)`, что и остальной ярус B), не
трогая при этом РЕАЛЬНУЮ правку менеджера (см. докстринг `seed()`).

Формат: RU-текст БАЙТ-В-БАЙТ (после `.strip()`, как везде — `services.i18n.i18n.src_hash`) -> EN.
Плейсхолдеры (`{count}`, `{дата}`, `{имя}`, `{город}`, `{entity}`, `{n}`, `{max}`, `{limit}`
и т.п.) переносятся ДОСЛОВНО — вызывающий код делает `.format()`/`.replace()` ПОСЛЕ `tr()`
(см. `miniapp/routers/hub.py`/`tasks.py`), значит английский текст обязан нести те же самые
токены, что и русский, иначе подстановка не сработает.
"""
from __future__ import annotations

import logging

from database.db import seed_manual_translations
from services.i18n.i18n import src_hash

logger = logging.getLogger(__name__)

# Маркер происхождения — отличает НАШ сид от настоящей ручной правки менеджера (план 27-06,
# экран правки перевода): `seed()` не перезаписывает строку, если она уже `manual=1` с ДРУГИМ
# `origin_key` (менеджер её редактировал сам через экран правки).
ORIGIN = "miniapp_manual_seed"


# ── Хаб, статус заявки, оплата (miniapp_hub_*, reg_status_*, group=miniapp/reg_prompts) ────
_HUB_STATUS = {
    "Твой баланс": "Your balance",
    "монет": "coins",
    "{done} из {total} заданий сдано": "{done} of {total} tasks done",
    "{days} дней до форума": "{days} days to the forum",
    "Следующее": "Up next",
    "Разделы": "Sections",
    "⏳ Анкета на проверке": "⏳ Application under review",
    "Заявку получили. Ответ придёт сюда же, в чат с ботом, обычно за {days} дн.": (
        "We got your application. The answer will come right here, in the chat with the bot — "
        "usually within {days} days."
    ),
    "❌ Заявка отклонена": "❌ Application rejected",
    "Решение организаторов пришло в чат с ботом. Анкету можно поправить и подать заново.": (
        "The organizers' decision is in the chat with the bot. You can fix the form and submit "
        "it again."
    ),
    "Подать заново": "Submit again",
    "Причина: {reason}": "Reason: {reason}",
    "Активные задания": "Active tasks",
    "Твоё место": "Your place",
    "из {total}": "of {total}",
    # ── reg_status_* (обзор экрана #/status, группа reg_prompts — тоже перезаписываем ──────
    "Заявка на проверке": "Application under review",
    "Мы получили твою заявку": "We got your application",
    "Обычно отвечаем за день. Напишем сюда же, в чат, — следить за экраном не нужно.": (
        "We usually reply within a day. We'll write right here, in the chat — no need to watch "
        "the screen."
    ),
    "Заявка отклонена": "Application rejected",
    "В этот раз не получилось": "It didn't work out this time",
    "Это не навсегда: можно поправить анкету и подать её заново.": (
        "It's not forever — you can fix the form and submit it again."
    ),
    "Заявка одобрена": "Application approved",
    "Ты в деле, {имя}!": "You're in, {имя}!",
    "Осталось оплатить участие — и увидимся {дата} в {город}.": (
        "All that's left is to pay for participation — see you {дата} in {город}."
    ),
    # Заводской набор под бесплатное участие (`default_free` в реестре, модуль оплаты выключен).
    "Ждём тебя {дата} в {город}.": "See you {дата} in {город}.",
    "Следи за новостями в боте": "Follow the news in the bot",
    "Программу и детали пришлём сюда же, в чат.": (
        "We'll send the programme and details right here, in the chat."
    ),
    "Позови друзей": "Invite your friends",
    "Поделись своей ссылкой-приглашением из бота.": "Share your invite link from the bot.",
    "После одобрения — детали": "After approval — the details",
    "Программу и организационные детали пришлём в чат.": (
        "We'll send the programme and logistics details to the chat."
    ),
    "Что дальше": "What's next",
    "Изменить анкету": "Edit application",
    "Оплатить участие": "Pay for participation",
    "Причина": "Reason",
    "Что поправить": "What to fix",
    "Остальные ответы сохранены": "The rest of your answers are saved",
    "Поправить и подать заново": "Fix and submit again",
    "Отклонена · поправь и подай снова": "Rejected · fix and submit again",
    "Одобрена · оплати до {дата}": "Approved · pay by {дата}",
    "Оплата до {дата}": "Payment due {дата}",
    "Срок истёк": "Deadline passed",
    "Чек всё ещё можно отправить через «Оплата» в меню бота.": (
        "You can still send your receipt from Payment in the bot menu."
    ),
    "Чек на проверке": "Receipt under review",
    "Оплатил": "Paid",
    "Чек получен и ожидает проверки.": "We received your receipt. It is awaiting review.",
    "Оплата подтверждена. Дополнительных действий по оплате нет.": (
        "Payment confirmed. No further payment action is required."
    ),
    "Если в меню бота есть «{menu}», откройте этот раздел.": (
        "If you see “{menu}” in the bot’s menu, open it."
    ),
    "Напомним за 3 дня и за день до срока.": "We'll remind you 3 days and 1 day before the deadline.",
}

# ── Задания (game_*, miniapp_task_*) ────────────────────────────────────────────────────────
_TASKS = {
    "Пришли скриншот/фото:": "Send a screenshot/photo:",
    "Пришли файл (PDF):": "Send a file (PDF):",
    "Напиши текстом:": "Write it as text:",
    "Пришли ссылку:": "Send a link:",
    "Пришли подтверждение:": "Send proof:",
    "Когда всё прислал — нажми «✅ Готово».": "Once you've sent everything, tap «✅ Done».",
    "✅ Готово": "✅ Done",
    "Сначала пришли хотя бы одну часть — фото, файл, текст или ссылку.": (
        "First send at least one part — a photo, file, text, or link."
    ),
    "Принято! Менеджер проверит и начислит монеты.": "Accepted! A manager will review it and award coins.",
    "Частей: {count} · {breakdown}": "Parts: {count} · {breakdown}",
    "🗑 Убрать последнее": "🗑 Remove last",
    "Лёгкое": "Easy",
    "Среднее": "Medium",
    "Сложное": "Hard",
    "Реферальное": "Referral",
    "Особое": "Special",
    "Активных заданий сейчас нет. Загляни попозже!": "No active tasks right now. Check back later!",
    "стр. {page}/{total}": "page {page}/{total}",
    "Статус: {status}": "Status: {status}",
    "📷 Скриншот/фото": "📷 Screenshot/photo",
    "📄 PDF": "📄 PDF",
    "✍️ Текст": "✍️ Text",
    "🔗 Ссылка": "🔗 Link",
    "не важно": "any type",
    "⏰ Срок вышел — отправить можно, монеты решит менеджер": (
        "⏰ Deadline passed — you can still submit, a manager will decide on the coins"
    ),
    "Что сделать": "What to do",
    "Нужно прислать": "What to send",
    "На присланном должно быть видно, что задание выполнено.": (
        "Whatever you send should clearly show the task is done."
    ),
    "осталось {days} дн.": "{days} days left",
    "менеджер, обычно за день": "a manager, usually within a day",
    "на проверке": "under review",
    "принято (+{n}🪙)": "accepted (+{n}🪙)",
    "новое": "new",
    "новое · попытка {n} из {limit}": "new · attempt {n} of {limit}",
}

# ── Монеты и рейтинг ─────────────────────────────────────────────────────────────────────
_COINS = {
    "вручную": "manually",
    "задание": "task",
    "Пока не было ни одной операции.": "No transactions yet.",
    "🏆 Рейтинг по монетам": "🏆 Coin leaderboard",
    "Пока ни у кого нет монет.": "Nobody has coins yet.",
    "Твоё место: {rank} · баланс: {balance}": "Your place: {rank} · balance: {balance}",
    "📜 История монет": "📜 Coin history",
}

# ── FAQ, профиль, финальный экран анкеты, ошибки ────────────────────────────────────────────
_MISC = {
    "Пока здесь пусто. Напиши свой вопрос — ответим и добавим сюда.": (
        "Nothing here yet. Ask your question — we'll answer and add it here."
    ),
    "Контакты": "Contacts",
    "Анкета": "Application",
    "{filled} из {total} вопросов": "{filled} of {total} questions",
    "Отправлена {date}": "Submitted {date}",
    "изменена {date}": "edited {date}",
    "одобрена {date}": "approved {date}",
    "Анкету видит только менеджер АЙСЕК. Город и трек после одобрения не меняются.": (
        "Only an AIESEC manager sees your application. City and track can't be changed after "
        "approval."
    ),
    "Привет!": "Hi!",
    "Приводи друзей в АЙСЕК": "Bring friends to AIESEC",
    "Каждый, кто зарегистрируется по твоей ссылке, будет засчитан тебе как приглашённый.": (
        "Everyone who signs up with your link will be counted as invited by you."
    ),
    "Позови своих. Дадим личную ссылку: трое по ней пройдут отбор, и у тебя гарантированный разбор резюме с рекрутером. Считаем только тех, кто прошёл отбор, так что зови тех, кому форум правда нужен.": (
        "Invite your people. We'll give you a personal link: once three people who used it "
        "pass selection, you get a guaranteed resume review with a recruiter. We only count "
        "those who pass selection, so invite people who really need the forum."
    ),
    "Хочу свою ссылку": "I want my own link",
    "Позже": "Later",
    "Твоя ссылка": "Your link",
    "Скопировать": "Copy",
    "Скопировано": "Copied",
    "На главную": "Home",
    "Файл больше 20 МБ — пришлите его через бота.": "File is larger than 20 MB — send it via the bot.",
    "Этот файл не получилось отправить. Сделайте скриншот или сохраните как JPG — или сдайте задание в чате с ботом, прикрепив файлом.": "This file couldn't be sent. Take a screenshot or save it as JPG — or submit the task in the chat with the bot, attaching it as a file.",
    "Не удалось загрузить «{name}» — попробуйте ещё раз.": "Couldn't upload «{name}» — please try again.",
    "Обложка должна быть картинкой — файл другого типа не подойдёт.": (
        "The cover must be an image — other file types won't work."
    ),
    "Не удалось загрузить данные. Проверьте связь и нажмите «Повторить».": (
        "Couldn't load the data. Check your connection and tap «Retry»."
    ),
    "Повторить": "Retry",
    "{n} {операция|операции|операций}": "{n} {operation|operations|operations}",
    "Не дошло до сервера. Проверьте связь и попробуйте ещё раз.": (
        "Didn't reach the server. Check your connection and try again."
    ),
    "Задание уже отправлено и ждёт проверки — решение придёт в бот.": (
        "The task has already been submitted and is awaiting review — the decision will come to "
        "the bot."
    ),
    "Это задание уже принято.": "This task has already been accepted.",
    "Попытки по этому заданию закончились. Напишите менеджеру, если это ошибка.": (
        "You're out of attempts for this task. Message a manager if this looks wrong."
    ),
    # Онбординг главного экрана
    "Делаешь задания — получаешь монеты.": "Complete tasks — earn coins.",
    "Погнали": "Let's go",
    "Как это работает": "How it works",
    "Заполни анкету — 14 вопросов, минут на пять. Черновик сохраняется сам.; "
    "Делай задания — сторис, фото, знакомства с делегатами из других городов.; "
    "Копи монеты — на форуме обменяешь их в CC-shop.": (
        "Fill out the application — 14 questions, about five minutes. Your draft saves itself.; "
        "Complete tasks — stories, photos, meeting delegates from other cities.; "
        "Collect coins — trade them in at the CC-shop during the forum."
    ),
    # D-29: подпись вычисляемого раздела «📅 Программа» (miniapp/routers/page.py::
    # COMPUTED_SECTION_LABELS) — не в реестре, машинная очередь её не видит.
    "📅 Программа": "📅 Schedule",
    "📞 Контакты": "📞 Contacts",
    # Магазин баллов: подпись вычисляемого раздела «🛍 Магазин» (page.py::COMPUTED_SECTION_LABELS)
    # и тексты экрана (ключи miniapp_shop_*, miniapp/routers/shop.py).
    "🛍 Магазин": "🛍 Shop",
    "Магазин сейчас закрыт — загляни позже.": "The shop is closed right now — check back later.",
    "Товаров пока нет — загляни позже.": "No items yet — check back later.",
    "На счету: {balance} баллов": "Balance: {balance} points",
    "{price} баллов": "{price} points",
    "Осталось {n}": "{n} left",
    "Закончился": "Sold out",
    "Ты уже взял(а) максимум — {n} в одни руки": "You've already taken the maximum — {n} per person",
    "Не хватает {n}": "{n} short",
    "Взять": "Take",
    "Забронировать": "Reserve",
    "Да, списать": "Yes, deduct",
    "Да, списать за бронь": "Yes, deduct for the reservation",
    "Не надо": "No, thanks",
    "Взять товар здесь пока нельзя — подходи к стойке магазина на мероприятии и покажи свой QR.": "You can't take items here yet — come to the shop desk at the event and show your QR.",
    "Забронировано: «{title}». Код выдачи — {code}. Покажи QR или назови код на стойке магазина.": "Reserved: «{title}». Pickup code — {code}. Show the QR or tell the code at the shop desk.",
    "Мои брони": "My reservations",
    "Код выдачи: {code}": "Pickup code: {code}",
    "Показать QR": "Show QR",
    "Отменить бронь": "Cancel reservation",
    "Да, отменить бронь": "Yes, cancel the reservation",
    # miniapp/routers/program.py::_RETRY_TEXT — сбой чтения города делегата (503 retry).
    "Не удалось загрузить программу. Обновите экран через минуту.": (
        "Couldn't load the schedule. Refresh the screen in a minute."
    ),
}

# ── Первые экраны анкеты (согласия/город/трек/образование), обзор перед отправкой ──────────
_FORM_INTRO = {
    "Выбери город мероприятия:": "Choose the event city:",
    "Выбери формат участия:": "Choose your participation format:",
    "Продолжить в чате": "Continue in chat",
    "💬 Анкета сейчас открыта в чате с ботом. Можно продолжить там или забрать её сюда.": (
        "💬 The application is currently open in the chat with the bot. You can continue there "
        "or bring it back here."
    ),
    "📱 Забрать сюда": "📱 Bring it here",
    "Дальше": "Next",
    "Назад": "Back",
    "Где и на чём учишься": "Where and what you're studying",
    "Сейчас учусь здесь": "Currently studying here",
    "Уже не учусь здесь": "No longer studying here",
    "Выключи, если уже закончил(а)": "Turn off if you've already graduated",
    "Включи, если ещё студент(ка)": "Turn on if you're still a student",
    "Хорошо — про учёбу больше не спросим.": "Got it — we won't ask about studies anymore.",
    "Начни вводить название — подскажем. Подойдёт и сокращение.": (
        "Start typing the name — we'll suggest options. An abbreviation works too."
    ),
    "Впиши {entity} сам — менеджер увидит его как есть.": (
        "Type your own {entity} — the manager will see it exactly as you wrote it."
    ),
    "Другой {entity}": "Other {entity}",
    # Квик 260923-p37 (D-09): закрытие регистрации на город по дате — RU дефолты реестра
    # (city_reg_closed_text/city_reg_all_closed_text) байт-в-байт, {city} переносится дословно.
    "Регистрация на {city} закрыта. Можно зарегистрироваться на другой форум:": (
        "Registration for {city} is closed. You can register for another forum:"
    ),
    "Регистрация закрыта.": "Registration is closed.",
}


# Приёмка 17.09 (второй прогон): тексты, добавленные в тот же день параллельными правками —
# реф-ссылка в хабе и пояснение под ней, подписи кнопок резюме, подсказки выбора, счётчики.
_ACCEPTANCE_260917 = {
    "Эту ссылку всегда можно найти по кнопке «{section}» — в чате с ботом и в приложении (в приложении — после одобрения заявки).":
        "You can always find this link under «{section}» — in the bot chat and in the app (in the app, once your application is approved).",
    "🔗 Моя реферальная ссылка": "🔗 My referral link",
    "Приглашено по твоей ссылке: {count}": "Invited with your link: {count}",
    "Загрузить файл": "Upload a file",
    "Написать текстом": "Type it instead",
    "Отметь хотя бы один вариант.": "Pick at least one option.",
    "Выбери от {min} до {max}.": "Pick from {min} to {max}.",
    "Впереди ещё вопросов: {n}": "Questions left: {n}",
    "Нажми на вариант — сразу перейдём к следующему вопросу.": "Tap an option — we'll move on to the next question right away.",
    "Открыть ссылку": "Open link",
    "Выбери вариант": "Choose an option",
    "Файл PDF или DOCX до 10 МБ, либо напиши текстом ниже.": "A PDF or DOCX file up to 10 MB, or type it below.",
    "Файл PDF или DOCX до 10 МБ, ссылка на резюме или «нет резюме» — как удобнее.": "A PDF or DOCX file up to 10 MB, a link to your CV, or «no CV» — whatever works for you.",
    "Формат ДД.ММ.ГГГГ, например «15.03.2007».": "Format DD.MM.YYYY, for example «15.03.2007».",
    "Коротко, текстом.": "Briefly, in text.",
    "{filled} из {total} заполнено, пропущено необязательных: {skipped}.": "{filled} of {total} answered, optional skipped: {skipped}.",
    "Напиши дату рождения в формате ДД.ММ.ГГГГ, например 15.03.2007": "Enter your date of birth as DD.MM.YYYY, for example 15.03.2007",
}

# Нейтральные дефолты 09.10 («форум» в дефолтах уезжал делегату конференции); прежние RU-ключи
# выше оставлены — у менеджера мог сохраниться старый дефолт дословно.
_NEUTRAL_261009 = {
    "{days} дней до старта": "{days} days to go",
    "Заполни анкету — 14 вопросов, минут на пять. Черновик сохраняется сам.; "
    "Делай задания — сторис, фото, знакомства с делегатами из других городов.; "
    "Копи монеты — на мероприятии обменяешь их на призы.": (
        "Fill out the application — 14 questions, about five minutes. Your draft saves itself.; "
        "Complete tasks — stories, photos, meeting delegates from other cities.; "
        "Collect coins — trade them for prizes at the event."
    ),
    "Регистрация на {city} закрыта. Можно выбрать другой город:": (
        "Registration for {city} is closed. You can choose another city:"
    ),
}

# Валюта в дефолтах — «баллы» / «points» (10.10); прежние RU-ключи с «монетами» оставлены —
# у менеджера мог сохраниться старый дефолт дословно.
_POINTS_261010 = {
    "баллов": "points",
    "Принято! Менеджер проверит и начислит баллы.": "Accepted! A manager will review it and award points.",
    "⏰ Срок вышел — отправить можно, баллы решит менеджер": (
        "⏰ Deadline passed — you can still submit, a manager will decide on the points"
    ),
    "Пока ни у кого нет баллов.": "Nobody has points yet.",
    "Делаешь задания — получаешь баллы.": "Complete tasks — earn points.",
    "Заполни анкету — 14 вопросов, минут на пять. Черновик сохраняется сам.; "
    "Делай задания — сторис, фото, знакомства с делегатами из других городов.; "
    "Копи баллы — на мероприятии обменяешь их на призы.": (
        "Fill out the application — 14 questions, about five minutes. Your draft saves itself.; "
        "Complete tasks — stories, photos, meeting delegates from other cities.; "
        "Collect points — trade them for prizes at the event."
    ),
}

# UAT-9 (261211-cub): хром делегатских экранов и подписи плиток. Не UI_EN — короткие
# слова оттуда попадают в EN_TO_RU и переписывают свободный ответ анкеты.
_UAT9_261211 = {
    "Ещё": "More",
    "Ещё разделы": "More sections",
    "Загрузка…": "Loading…",
    "Не получилось открыть экран. Попробуйте ещё раз.": "Couldn't open this screen. Please try again.",
    "Сервер не ответил — попробуйте позже": "The server didn't respond — try again later",
    "Открыть в Телеграме": "Open in Telegram",
    "Закрыть": "Close",
    "Откройте через бота": "Open via the bot",
    "Сессия истекла": "Session expired",
    "Нет доступа": "No access",
    "Приложение выключено": "The app is off",
    "Раздел пока недоступен": "This section isn't available yet",
    "Этот экран ещё не подключён. Всё то же самое есть в боте.": (
        "This screen isn't connected yet. The same things are in the bot."
    ),
    "Сначала пройдите регистрацию в боте": "Register in the bot first",
    "Организаторы пока не открыли программу": "The organisers haven't opened the schedule yet",
    "Раздел доступен сотрудникам с соответствующим правом": (
        "This section is for staff with the matching permission"
    ),
    "Разделы откроются после новой анкеты. Обновите анкету, чтобы снова открыть задания, баллы и рейтинг.": (
        "Sections open again after a new application. Update your application to reopen tasks, "
        "points and the leaderboard."
    ),
    "Обновить анкету": "Update application",
    "Обновить": "Refresh",
    "Показать ещё ({n})": "Show more ({n})",
    "{rank}-й из {total}": "#{rank} of {total}",
    "{rank}-й": "#{rank}",
    "Ты пока не в рейтинге": "You're not on the leaderboard yet",
    "Ты {rank}-й": "You're #{rank}",
    "Лидер рейтинга": "You're in the lead",
    "ещё ": " ",
    " {unit} до {place}-го места": " more {unit} to place #{place}",
    "ещё {n} участников": "{n} more participants",
    "попытка {n} из {limit}": "attempt {n} of {limit}",
    "попытка {n}": "attempt {n}",
    "до {when}": "until {when}",
    "просрочено": "overdue",
    "Всего заданий: {n}": "Tasks in total: {n}",
    "пока без места": "no place yet",
    "ты {rank}-й": "you're #{rank}",
    "{n} активных": "{n} active",
    "срок вышел": "deadline passed",
    "Анкета пока пустая.": "The application is empty for now.",
    "Делегат": "Delegate",
    "Менеджер": "Manager",
    "🎯 Задания": "🎯 Tasks",
    "🪙 Баллы": "🪙 Points",
    "🏆 Рейтинг": "🏆 Leaderboard",
    "👤 Профиль": "👤 Profile",
    "📝 Анкета": "📝 Application",
    "❓ Частые вопросы": "❓ FAQ",
    "🎮 Проверка сдач": "🎮 Review submissions",
    "🗂 Задания (менеджер)": "🗂 Tasks (manager)",
    "📊 Статистика": "📊 Statistics",
    "⚙️ Настройки": "⚙️ Settings",
    "🗂 Отбор заявок": "🗂 Applications",
    "❓ Вопросы делегатов": "❓ Delegate questions",
    "🎫 Сканер (чек-ин)": "🎫 Scanner (check-in)",
}

MANUAL_EN: dict[str, str] = {
    **_HUB_STATUS, **_TASKS, **_COINS, **_MISC, **_FORM_INTRO, **_ACCEPTANCE_260917,
    **_NEUTRAL_261009, **_POINTS_261010, **_UAT9_261211,
}


async def seed(lang: str = "en") -> dict:
    """Пишет `MANUAL_EN` в `translations` с `manual=1` — идемпотентно, безопасно звать на
    каждом старте бота (план подсказывает именно так, следом за `seed_cities_if_empty()` в
    `main.py`). Пропускает строку, если в базе на неё уже есть `manual=1` перевод НЕ с нашим
    `origin_key` (значит менеджер отредактировал её сам через будущий экран правки, план 27-06
    — эта функция не имеет права затирать чужую ручную работу, LANG-05 действует и для сида).

    Возвращает `{"applied": N, "skipped_manager_edit": M}` — для лога старта."""
    [result] = await seed_manual_translations(lang, [(MANUAL_EN, ORIGIN)], src_hash)
    applied, skipped = result["applied"], result["skipped_manager_edit"]
    if skipped:
        logger.info(
            "i18n_miniapp_manual.seed: пропущено %d строк — уже отредактированы менеджером", skipped,
        )
    return {"applied": applied, "skipped_manager_edit": skipped}
