"""Подписи анкеты — корневой модуль без aiogram (Phase 19, Mini App).

Перенос из `handlers/reg/reg_schema.py` (значения байт-в-байт, не копия: `reg_schema`
реэкспортирует ЭТИ объекты, тест `tests/test_miniapp_labels_drift.py` сверяет `is`).
Причина выноса: пакетный `handlers/__init__.py` при импорте любого `handlers.x` тянет
`registration, user_actions, admin, payment`, то есть aiogram, — а веб-процесс Mini App
обязан оставаться aiogram-free (D-01). Соседи по корню — `domain/settings/schema.py`, `domain/cities.py`.

Здесь только литеральные словари — никакой логики, никаких импортов проекта.
"""

# Подписи вопросов анкеты: ключ реестра reg_q_* -> человеческая подпись (с эмодзи).
REG_LABELS = {
    # ФИО спрашивается ВНЕ REG_FLOW (в чате — `_ask_full_name` до движка шагов, в приложении —
    # первым шагом спеки, `reg_engine.form_spec(ask_full_name=True)`), поэтому у него нет
    # тумблера в админке — но подпись шага нужна обеим поверхностям (`reg_engine.label_for`).
    "reg_q_full_name": "\U0001faaa ФИО",
    "reg_q_age": "\U0001f382 Возраст",
    "reg_q_vk": "\U0001f535 ВК",
    "reg_q_email": "\U0001f4e7 Email",
    "reg_q_phone": "\U0001f4f1 Телефон",
    "reg_q_city": "\U0001f3d9 Город",
    "reg_q_source": "\U0001f4e2 Источник",
    "reg_q_lc": "\U0001f3e2 Лок. комитет",
    "reg_q_position": "\U0001f454 Позиция",
    "reg_q_education": "\U0001f393 Образование",
    "reg_q_university": "\U0001f3eb ВУЗ",
    "reg_q_course": "\U0001f4d6 Курс",
    "reg_q_specialty": "\U0001f4dd Специальность",
    "reg_q_work": "\U0001f4bc Работа",
    "reg_q_work_sphere": "\U0001f3ed Сфера работы",
    "reg_q_skills": "\U0001f4a1 Навыки",
    "reg_q_expectations": "\U0001f4ac Ожидания (общие)",
    "reg_q_informal_day": "\U0001f3d5 Неформальный день",
    "reg_q_attendance": "\U0001f4cd Формат",
    "reg_q_comments": "\U0001f4ac Доп. комментарии",
    "reg_q_department": "🏢 Департамент",
    "reg_q_aiesec_role": "🎖 Позиция в АЙСЕК",
    "reg_q_certificate": "📄 Справка в ВУЗ",
    "reg_q_alumni_status": "🎓 Аламни/айсекер",
    "reg_q_english": "🇬🇧 Англ. язык",
    "reg_q_allergies": "🤧 Аллергии",
    "reg_q_food": "🥗 Питание",
    "reg_q_arrival": "🚌 Приезд",
    "reg_q_housing": "🏠 Проживание",
    "reg_q_bed_sharing": "🛏 Общая кровать",
    "reg_q_bed_partner": "🛏 Сосед по кровати",
    "reg_q_transport": "🚗 Трансфер",
    "reg_q_payment_date": "💳 Дата оплаты",
    "reg_q_cc_shop": "🛍 CC-shop",
    "reg_q_exp_organizers": "💬 Ожидания: организация",
    "reg_q_exp_content": "💬 Ожидания: контент",
    "reg_q_volunteer": "🙋 Волонтёр",
    "reg_q_arrival_date": "📅 Дата приезда",
    "reg_q_birth_date": "🎂 Дата рождения",
    "reg_q_study_field": "🎯 Направление обучения",
    "reg_q_goal": "🎯 Цель участия",
    "reg_q_formats": "📋 Форматы форума",
    "reg_q_ambassador": "🧡 Амбассадор",
    "reg_q_resume": "\U0001f4c4 Резюме",
    # Phase 28 (28-01, SU-01/SU-04, СкиллАп 5) — восемь новых шагов, ТОЛЬКО добавлением в
    # конец словаря (порядок вставки = снимок test_miniapp_labels_drift).
    "reg_q_stack": "🧰 Стек и инструменты",
    "reg_q_experience": "💼 Опыт работы",
    "reg_q_readiness": "🚀 Готовность к работе",
    "reg_q_resume_link": "🔗 Резюме ссылкой",
    "reg_q_mini_projects": "🧩 Проекты",
    "reg_q_mini_portfolio": "🖼 Портфолио",
    "reg_q_mini_direction": "🧭 Направление развития",
    "reg_q_case_optin": "🏆 Кейс-чемпионат",
    # 64-03: пять вопросов активности. Только в конец словаря — порядок вставки
    # сверяет test_miniapp_labels_drift. Порядок вопроса в анкете задаёт REG_FLOW.
    "reg_q_activity_org": "🎪 Организация мероприятий",
    "reg_q_activity_forums": "🎤 Форумы",
    "reg_q_activity_count": "📊 Мероприятия за полгода",
    "reg_q_activity_chat": "💬 Новый чат",
    "reg_q_activity_break": "⏱ Свободная минута",
}

# Статус заявки делегата (модерация) -> подпись. Значения совпадают со
# списком значений выпадашки в services.sheets.sheets.STATUS_LABELS.
# Приёмка 09.10: подписи, которые видит делегат в анкете приложения (над полем, в списке
# вопросов, в сводке), там, где админская подпись служебная — «(общие)» отличает вопрос от
# варианта для отдельного трека и делегату ничего не говорит. Ключи — те же, что REG_LABELS.
DELEGATE_LABELS = {
    "reg_q_expectations": "\U0001f4ac Ожидания",
}

STATUS_LABELS = {
    "pending": "Новая", "approved": "Одобрена", "rejected": "Отклонена",
    "waitlist": "Лист ожидания",
}

# Статус оплаты (users.payment_status) -> подпись. Единственный источник: рассылки
# (`handlers/comms/admin_broadcasts.py`) и профиль Mini App читают отсюда.
PAYMENT_STATUS_LABELS = {
    "not_paid": "Не оплатил", "overdue": "Просрочил",
    "receipt_sent": "Чек на проверке", "paid": "Оплатил",
}

__all__ = ["REG_LABELS", "STATUS_LABELS", "PAYMENT_STATUS_LABELS"]
