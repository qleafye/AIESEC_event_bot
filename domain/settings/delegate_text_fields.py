"""Записи реестра для фраз и подписей кнопок делегату, которые жили литералами в коде.

Ответы экранов задач и сдачи, вопросов и FAQ, «важных рассылок», переноса заявки, «Не пришёл»,
оплаты и загрузки чека, варианты анкеты без логики по значению и подписи развилки формата —
правило «0 хардкода»: менеджер правит фразу сам на экране бота. Дефолт каждого ключа байт-в-байт
равен прежнему литералу, поэтому у делегата с пустым реестром ничего не меняется, а английский
находит тот же ручной перевод.

Корневой модуль: `domain/settings/schema.py` вливает `DELEGATE_TEXT_SCHEMA` в `SETTINGS_SCHEMA`
сразу после `UI_TEXT_SCHEMA`, `handlers/settings/admin_settings.py` дописывает `*_FIELD_ORDER` в
хвосты экранов групп; амбассадорские ключи стоят именами в `domain/settings/amb_fields.py`.
"""
from domain.settings.ui_text_fields import _button, _in_group, _text

# Всплывающее окно Telegram (callback.answer с show_alert) режет длинный текст.
_ALERT = " Это всплывающее окно — коротко: Telegram показывает до 200 символов."

DELEGATE_TEXT_SCHEMA: dict[str, dict] = {
    # ── «🎪 Событие»: доступ, вопросы организаторам, FAQ, важные рассылки ──────────────────
    "not_registered_text": _text(
        "event", "🚫 Ответ незарегистрированному",
        "Ответ на кнопку меню человеку, который ещё не прошёл регистрацию.",
        "Чтобы пользоваться ботом, сначала нужно зарегистрироваться. Отправь команду /start."),
    "ask_question_text_only_text": {
        **_text(
            "event", "❓ Задать вопрос: просьба писать текстом",
            "Ответ, если вместо вопроса прислали фото, стикер или голосовое.",
            "Пожалуйста, отправь вопрос текстом."),
        "per_city": True,
    },
    "ask_question_send_failed_text": {
        **_text(
            "event", "❓ Задать вопрос: не удалось отправить",
            "Ответ, если вопрос не дошёл ни до одного организатора.",
            "Не удалось отправить вопрос, попробуйте позже."),
        "per_city": True,
    },
    "ask_question_no_recipients_text": {
        **_text(
            "event", "❓ Задать вопрос: некому отправить",
            "Ответ, если в боте ещё не назначен ни один организатор, принимающий вопросы.",
            "Администраторы не настроены."),
        "per_city": True,
    },
    "action_cancelled_text": _text(
        "event", "↩️ Ответ на «Отмена»",
        "Ответ, когда делегат отменил вопрос организаторам или сдачу задания.",
        "Действие отменено."),
    "faq_question_not_found_text": {
        **_text(
            "event", "❓ Частые вопросы: вопрос не найден",
            "Ответ на кнопку вопроса, которого уже нет в списке." + _ALERT, "Вопрос не найден."),
        "per_city": True,
    },
    "faq_question_gone_text": {
        **_text(
            "event", "❓ Частые вопросы: вопрос недоступен",
            "Ответ на кнопку вопроса, который скрыли для города делегата." + _ALERT,
            "Этот вопрос уже недоступен."),
        "per_city": True,
    },
    "faq_back_button_text": {
        **_in_group("event", _button(
            "❓ Частые вопросы: кнопка «К вопросам»",
            "Кнопка под ответом на частый вопрос — вернуться к списку.", "← К вопросам")),
        "per_city": True,
    },
    "important_today_empty_text": _text(
        "event", "❗ Важное за сегодня: пусто",
        "Ответ на кнопку «Важное за сегодня», если важных рассылок сегодня не было.",
        "Сегодня важных рассылок не было."),
    "important_today_no_text_text": _text(
        "event", "❗ Важное за сегодня: рассылка без текста",
        "Подставляется вместо текста рассылки, в которой были только фото или файл.",
        "[рассылка без текста]"),
    "important_today_header_text": _text(
        "event", "❗ Важное за сегодня: заголовок",
        "Первая строка списка важных рассылок за сегодня.", "❗ Важные рассылки за сегодня:"),
    # ── «🎮 Геймификация»: карточка задания и сдача ─────────────────────────────────────────
    "game_submit_button_text": _in_group("game", _button(
        "🎯 Задания: кнопка «Сдать»", "Кнопка на карточке задания — начать сдачу.", "📤 Сдать")),
    "game_back_button_text": _in_group("game", _button(
        "🎯 Задания: кнопка «Назад»",
        "Кнопка возврата на карточке задания и на экране рейтинга волны.", "◀️ Назад")),
    "game_task_invalid_text": _text(
        "game", "🎯 Задания: битая кнопка задания",
        "Ответ на кнопку задания из старого сообщения, которую бот не смог разобрать." + _ALERT,
        "Некорректное задание"),
    "game_task_archived_text": _text(
        "game", "🎯 Задания: задание в архиве (карточка)",
        "Ответ при открытии задания, которое убрали в архив." + _ALERT,
        "Это задание убрали в архив — сдать его больше нельзя. Загляни в «🎯 Задания», там "
        "актуальный список."),
    "game_task_archived_submit_text": _text(
        "game", "🎯 Задания: задание в архиве (сдача)",
        "Ответ на «Сдать» у задания, которое убрали в архив." + _ALERT,
        "Это задание убрали в архив — сдать его больше нельзя. Загляни в «🎯 Мои задания», там "
        "актуальный список."),
    "game_task_not_visible_text": _text(
        "game", "🎯 Задания: задание недоступно",
        "Ответ, если задание сейчас не показывается этому делегату (другая волна или роль)."
        + _ALERT, "Это задание сейчас тебе недоступно — загляни в «🎯 Задания»."),
    "game_task_not_found_text": _text(
        "game", "🎯 Задания: задание не найдено",
        "Ответ на «Сдать» у задания, которое удалили." + _ALERT, "Задание не найдено"),
    "game_task_other_city_text": _text(
        "game", "🎯 Задания: задание другого города",
        "Ответ на «Сдать» у задания, которое выдано другому городу." + _ALERT,
        "Это задание для другого города"),
    "game_submit_already_text": _text(
        "game", "🎯 Сдача: уже на проверке",
        "Ответ на «Сдать», если прошлая сдача ещё ждёт проверки." + _ALERT,
        "Уже отправлено, ожидай проверки"),
    "game_submit_limit_text": _text(
        "game", "🎯 Сдача: попытки закончились",
        "Ответ на «Сдать», когда исчерпан лимит попыток. {limit} — лимит попыток." + _ALERT,
        "Лимит попыток по этому заданию исчерпан ({limit}). Если считаешь, что это ошибка — "
        "напиши менеджеру через «❓ Задать вопрос»."),
    "game_submit_deadline_passed_text": _text(
        "game", "🎯 Сдача: срок вышел",
        "Предупреждение перед сдачей задания, у которого прошёл срок.",
        "⏰ Срок сдачи вышел. Отправить можно, но начислять баллы будет решать менеджер."),
    "game_proof_unrecognized_text": _text(
        "game", "🎯 Сдача: не понял вложение",
        "Ответ, если во время сдачи прислали стикер, голосовое или что-то другое.",
        "Не понял, пришли фото, документ, текст или ссылку."),
    "game_proof_overflow_text": _text(
        "game", "🎯 Сдача: слишком много частей",
        "Ответ, когда в одну сдачу прислали больше частей, чем можно. {max_parts} — максимум "
        "частей в сдаче.",
        "Больше {max_parts} частей в одну сдачу не влезет — нажми «✅ Готово», менеджер уже "
        "увидит присланное."),
    "game_task_gone_text": _text(
        "game", "🎯 Сдача: задание пропало",
        "Ответ на «Готово», если задание успели убрать, пока делегат собирал сдачу.",
        "Это задание больше не доступно."),
    "game_submit_race_text": _text(
        "game", "🎯 Сдача: двойное нажатие",
        "Ответ, если сдача уже ушла с другого нажатия долей секунды раньше.",
        "Уже отправлено — кто-то опередил на долю секунды. Обнови список заданий."),
    "game_proof_already_empty_text": _text(
        "game", "🎯 Сдача: удалять нечего",
        "Ответ на «Убрать последнее», когда частей в сдаче уже нет." + _ALERT, "Уже пусто"),
    "game_submit_cancelled_text": _text(
        "game", "🎯 Сдача: отменена",
        "Ответ на кнопку отмены сдачи.", "Сдача отменена, части не сохранены."),
    # ── «🤝 Амбассадоры» ─────────────────────────────────────────────────────────────────
    "wave_ended_note_text": _text(
        "amb", "🏅 Рейтинг волны: волна закончилась",
        "Строка на экране рейтинга, когда волна закончилась, а итоги ещё не объявлены.",
        "Волна закончилась — итоги готовятся."),
    "wave_rating_not_eligible_text": _text(
        "amb", "🏅 Рейтинг волны: не участник",
        "Ответ на кнопку рейтинга волны тому, кто в текущей волне не участвует." + _ALERT,
        "Рейтинг волны виден только участникам текущей волны амбассадоров."),
    "ambassador_leave_confirm_yes_button_text": _in_group("amb", _button(
        "🚪 Выход из амбассадоров: кнопка «Да»",
        "Кнопка подтверждения выхода из команды амбассадоров.", "Да, выйти")),
    "ambassador_leave_confirm_no_button_text": _in_group("amb", _button(
        "🚪 Выход из амбассадоров: кнопка «Отмена»",
        "Кнопка, которая оставляет делегата в команде амбассадоров.", "Отмена")),
    # ── «📋 Заявки»: возвращение, «Не пришёл», перенос в другой город ─────────────────────
    "returning_prev_season_fallback_text": _text(
        "reg", "🔁 Возвращение: название прошлого события",
        "Подставляется в приветствие вернувшегося делегата, если у его прошлой анкеты не "
        "записан сезон: «…в прошлом событии».", "прошлом событии"),
    "returning_update_hint_text": _text(
        "reg", "🔁 Возвращение: подсказка обновить анкету",
        "Подсказка под данными прошлой анкеты вернувшегося делегата.",
        "Нажми /start, чтобы обновить анкету."),
    "checkin_not_arrived_already_checked_text": _text(
        "reg", "🚪 «Не пришёл»: уже отмечен",
        "Ответ на «Я на месте», если делегат уже отмечен на входе. {time} — время отметки."
        + _ALERT, "Ты уже отмечен(а) на входе в {time} — всё в порядке, хорошего дня!"),
    "checkin_not_arrived_qr_button_text": _button(
        "🚪 «Не пришёл»: кнопка «Мой QR»",
        "Кнопка под ответом на «Я на месте» — показать QR для входа.", "🎟 Мой QR"),
    "regional_noshow_already_moved_text": _text(
        "reg", "🚌 Перенос в Москву: уже перенесено",
        "Ответ на кнопку переноса, если заявка уже перенесена." + _ALERT, "Уже перенесено."),
    "regional_noshow_wrong_city_text": {
        **_text(
            "reg", "🚌 Перенос в Москву: заявка в другом городе",
            "Ответ, если заявку уже перевели из города, где было предложение. "
            "Название города бот подставит сам."
            + _ALERT, "Заявка уже не в {city}."),
        "per_city": True,
    },
    "regional_noshow_confirm_question_text": {
        **_text(
            "reg", "🚌 Перенос в Москву: вопрос подтверждения",
            "Вопрос после нажатия «Перенести». {target_city} — город переноса.",
            "Перенести заявку в другой город: {target_city}? Анкету заново заполнять не нужно."),
        "per_city": True,
    },
    "regional_noshow_already_answered_text": {
        **_text(
            "reg", "🚌 Перенос в Москву: уже ответили",
            "Ответ на старую кнопку, если на предложение уже ответили отказом." + _ALERT,
            "Предложение уже отвечено."),
        "per_city": True,
    },
    "regional_noshow_no_user_text": {
        **_text(
            "reg", "🚌 Перенос в Москву: заявка не найдена",
            "Ответ, если заявку делегата не нашли." + _ALERT,
            "Не нашли твою заявку — напиши организаторам."),
        "per_city": True,
    },
    "regional_noshow_unavailable_text": {
        **_text(
            "reg", "🚌 Перенос в Москву: перенос недоступен",
            "Ответ, если заявка уже не подходит под перенос (не одобрена, сменился сезон, делегат "
            "уже отмечен на входе)." + _ALERT, "Перенос сейчас недоступен — напиши организаторам."),
        "per_city": True,
    },
    "regional_noshow_failed_text": {
        **_text(
            "reg", "🚌 Перенос в Москву: сбой переноса",
            "Ответ, если перенести заявку не получилось из-за ошибки.",
            "Не получилось перенести заявку — напиши организаторам."),
        "per_city": True,
    },
    "regional_noshow_done_text": {
        **_text(
            "reg", "🚌 Перенос в Москву: готово",
            "Ответ после успешного переноса. {target_city} — город переноса.",
            "Готово, твоя заявка теперь здесь: {target_city}. Даты и место — в меню."),
        "per_city": True,
    },
    "regional_noshow_rereview_text": {
        **_text(
            "reg", "🚌 Перенос в Москву: заявку пересмотрят",
            "Вторая строка ответа после переноса, если заявку в новом городе посмотрят заново.",
            "Заявку посмотрят ещё раз."),
        "per_city": True,
    },
    "regional_noshow_declined_text": _text(
        "reg", "🚌 Перенос в Москву: отказ",
        "Ответ на «Нет, спасибо».", "Хорошо, до встречи в следующий раз!"),
    # ── «💳 Оплата» ──────────────────────────────────────────────────────────────────────
    # Пустое поле города — общая подпись. Город уже есть в строке делегата.
    "payment_not_owed_text": _text(
        "pay", "💳 Оплата: платить не нужно",
        "Ответ на кнопку «Оплата», если делегат уже оплатил или оплата ему не нужна.",
        "Оплатили или оплата не требуется."),
    "payment_pay_later_button_text": {
        **_in_group("pay", _button(
            "💳 Оплата: кнопка «Оплачу позже»",
            "Кнопка под выбором варианта оплаты и под реквизитами.", "⏭ Оплачу позже")),
        "per_city": True,
    },
    "payment_requisites_label_text": {
        **_text(
            "pay", "💳 Оплата: подпись «Реквизиты»",
            "Подпись перед реквизитами на экране оплаты: «📋 ‹это›:».", "Реквизиты"),
        "per_city": True,
    },
    "payment_deadline_label_text": {
        **_text(
            "pay", "💳 Оплата: подпись «Дедлайн»",
            "Подпись перед датой дедлайна оплаты на экране оплаты.", "📅 Дедлайн"),
        "per_city": True,
    },
    "payment_penalties_label_text": {
        **_text(
            "pay", "💳 Оплата: подпись «Штрафы»",
            "Заголовок списка штрафов за отмену на экране оплаты.", "Штрафы за отмену"),
        "per_city": True,
    },
    "payment_option_invalid_text": {
        **_text(
            "pay", "💳 Оплата: битая кнопка варианта",
            "Ответ на кнопку варианта оплаты, которую бот не смог разобрать." + _ALERT,
            "Некорректный вариант."),
        "per_city": True,
    },
    "payment_option_gone_text": {
        **_text(
            "pay", "💳 Оплата: вариант убрали",
            "Ответ на кнопку варианта оплаты, которого больше нет в списке." + _ALERT,
            "Вариант больше не доступен."),
        "per_city": True,
    },
    "payment_option_wrong_track_text": {
        **_text(
            "pay", "💳 Оплата: вариант не для трека",
            "Ответ на кнопку варианта оплаты, который не подходит формату участия делегата."
            + _ALERT, "Этот вариант недоступен для твоего трека."),
        "per_city": True,
    },
    "payment_receipt_bad_type_text": _text(
        "pay", "🧾 Чек: не тот формат файла",
        "Ответ, если чек прислали файлом не в PDF.",
        "❌ Принимается только PDF-документ. Для скриншота используй функцию отправки фото."),
    "payment_receipt_doc_too_large_text": _text(
        "pay", "🧾 Чек: файл слишком большой",
        "Ответ, если PDF-чек больше 10 МБ.",
        "❌ Файл слишком большой (максимум 10 МБ). Пришли чек меньшего размера."),
    "payment_receipt_photo_too_large_text": _text(
        "pay", "🧾 Чек: фото слишком большое",
        "Ответ, если фото чека больше 10 МБ.",
        "❌ Изображение слишком большое (максимум 10 МБ). Пришли чек меньшего размера."),
    "payment_receipt_rate_limited_text": _text(
        "pay", "🧾 Чек: слишком часто",
        "Ответ, если чеки присылают чаще, чем бот успевает их принять.",
        "⏳ Слишком часто. Подожди пару секунд и попробуй снова."),
    "payment_receipt_invalid_text": _text(
        "pay", "🧾 Чек: прислали не чек",
        "Ответ, если на шаге загрузки чека прислали текст или стикер.",
        "❌ Отправь чек оплаты (PDF-документ или фото).\nИли /start — вернуться в меню "
        "(загрузить чек можно будет позже)."),
    # ── «🎉 Вечеринка»: подписи кнопок развилки формата при /start ─────────────────────────
    "party_track_full_label_text": {**_in_group("party", _button(
        "🎉 Развилка формата: кнопка «Полная регистрация»",
        "Первая кнопка на вопросе о формате участия.", "Полная регистрация")), "per_city": True},
    "party_track_noovernight_label_text": {**_in_group("party", _button(
        "🎉 Развилка формата: кнопка «Патики»",
        "Вторая кнопка на вопросе о формате участия — патики без ночёвки.",
        "🎉 Патики")), "per_city": True},
    "party_track_overnight_label_text": {**_in_group("party", _button(
        "🎉 Развилка формата: кнопка «Патики с ночёвкой»",
        "Третья кнопка на вопросе о формате участия — патики с ночёвкой.",
        "🎉 Патики с ночёвкой")), "per_city": True},
    "party_track_breakfast_label_text": {**_in_group("party", _button(
        "🎉 Развилка формата: кнопка «Патики с ночёвкой и завтраком»",
        "Четвёртая кнопка на вопросе о формате участия — патики с ночёвкой и завтраком.",
        "🎉 Патики с ночёвкой и завтраком")), "per_city": True},
    "party_track_elections_label_text": {**_in_group("party", _button(
        "🗳 Развилка формата: кнопка «MCP-выборы»",
        "Пятая кнопка на вопросе о формате участия — MCP-выборы.",
        "🗳 MCP-выборы")), "per_city": True},
}


def _options(label: str, question: str, defaults: list[str]) -> dict:
    standard = "\n".join(defaults)
    return {
        "type": "list", "group": "reg", "label": label,
        "prompt": (
            f"Варианты-кнопки для вопроса «{question}» — каждый на отдельной строке. "
            f"Стандартный список:\n{standard}\n\nПусто = стандартный список."
        ),
        "default": None,
        "per_city": True,
    }


# Варианты анкеты без логики по значению (дефолты — domain/regform/options.py, там же живут
# ключи ручного английского перевода). Списки, от которых зависит ход анкеты, — в коде.
DELEGATE_TEXT_SCHEMA.update({
    "local_committee_options": _options(
        "🏢 Локальные комитеты (варианты)", "Локальный комитет",
        ["EG", "SPUEF", "Moscow", "Tyumen", "Ufa", "Ekaterinburg"]),
    "position_options": _options(
        "🎖 Позиции в АЙСЕК (варианты)", "Позиция", ["Айсекер", "Аламни", "Друг АЙСЕК"]),
    "department_options": _options(
        "🧩 Департаменты (варианты)", "Департамент",
        ["OGV", "OGT", "MKT", "F&L", "BD", "LCP", "EwA"]),
    "aiesec_role_options": _options(
        "👤 Роли в АЙСЕК (варианты)", "Роль в АЙСЕК",
        ["Member", "TL", "Manager", "VP", "LCP", "Coordinator"]),
    "english_level_options": _options(
        "🇬🇧 Уровни английского (варианты)", "Уровень английского",
        ["Начальный", "Средний", "Продвинутый", "Свободный"]),
    "housing_options": _options(
        "🏠 Проживание (варианты)", "Проживание", ["Хост", "Сам(а)", "Не нужно"]),
    "transport_options": _options(
        "🚌 Трансфер (варианты)", "Как доберёшься", ["Трансфер до площадки", "Самостоятельно"]),
})

# Экран «🎪 Событие».
EVENT_FIELD_ORDER = [
    "not_registered_text", "ask_question_text_only_text", "ask_question_send_failed_text",
    "ask_question_no_recipients_text", "action_cancelled_text", "faq_question_not_found_text",
    "faq_question_gone_text", "faq_back_button_text", "important_today_empty_text",
    "important_today_no_text_text", "important_today_header_text",
]
# Экран «🎮 Геймификация».
GAME_FIELD_ORDER = [
    "game_submit_button_text", "game_back_button_text", "game_task_invalid_text",
    "game_task_archived_text", "game_task_archived_submit_text", "game_task_not_visible_text",
    "game_task_not_found_text", "game_task_other_city_text", "game_submit_already_text",
    "game_submit_limit_text", "game_submit_deadline_passed_text", "game_proof_unrecognized_text",
    "game_proof_overflow_text", "game_task_gone_text", "game_submit_race_text",
    "game_proof_already_empty_text", "game_submit_cancelled_text",
]
# Экран «📝 Регистрация» — рядом со списком статусов образования.
REG_OPTIONS_FIELD_ORDER = [
    "local_committee_options", "position_options", "department_options", "aiesec_role_options",
    "english_level_options", "housing_options", "transport_options",
]
# Экран «📋 Заявки» — после кнопок фоновых сообщений.
APPS_FIELD_ORDER = [
    "returning_prev_season_fallback_text", "returning_update_hint_text",
    "checkin_not_arrived_already_checked_text", "checkin_not_arrived_qr_button_text",
    "regional_noshow_confirm_question_text", "regional_noshow_done_text",
    "regional_noshow_rereview_text", "regional_noshow_declined_text",
    "regional_noshow_already_moved_text", "regional_noshow_already_answered_text",
    "regional_noshow_wrong_city_text", "regional_noshow_no_user_text",
    "regional_noshow_unavailable_text", "regional_noshow_failed_text",
]
# Экран «💳 Оплата».
PAY_FIELD_ORDER = [
    "payment_not_owed_text", "payment_pay_later_button_text", "payment_requisites_label_text",
    "payment_deadline_label_text", "payment_penalties_label_text", "payment_option_invalid_text",
    "payment_option_gone_text", "payment_option_wrong_track_text",
    "payment_receipt_bad_type_text", "payment_receipt_doc_too_large_text",
    "payment_receipt_photo_too_large_text", "payment_receipt_rate_limited_text",
    "payment_receipt_invalid_text",
]
# Экран «🎉 Вечеринка» — после вопроса развилки.
PARTY_FIELD_ORDER = [
    "party_track_full_label_text", "party_track_noovernight_label_text",
    "party_track_overnight_label_text", "party_track_breakfast_label_text",
    "party_track_elections_label_text",
]
# Экран «🤝 Амбассадоры» — порядок задан именами в domain/settings/amb_fields.py.
AMB_KEYS = [
    "wave_ended_note_text", "wave_rating_not_eligible_text",
    "ambassador_leave_confirm_yes_button_text", "ambassador_leave_confirm_no_button_text",
]
