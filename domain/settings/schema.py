"""SETTINGS_SCHEMA registry (REG-01/REG-02/REG-03, Phase 6 plan 06-01).

Single source of truth for `bot_settings` key metadata (type/group/label/prompt/default)
that both the admin UI and downstream consumers read from — the whole point of this
module is to remove the "coordination tax" of editing 4 scattered files (SETTINGS_FIELDS,
SETTINGS_GROUPS, PHOTO_FIELDS/FILE_FIELDS, and each ad-hoc consumer's own parse) every
time a setting is added or changed. Adding/editing a setting should require editing only
one entry in SETTINGS_SCHEMA.

Design (D-01..D-08, see .planning/phases/06-settings-schema-registry/06-CONTEXT.md):
- D-01: lives in its own top-level module — imports ONLY `database.db.get_setting`
  (one-directional dependency, no import of handlers.* — avoids import cycles).
- D-02: plain dict-by-key (`SETTINGS_SCHEMA = {key: {...}}`) — O(1) lookup, no dataclass
  (project convention: domain entities are plain dicts, see docs/CONVENTIONS.md).
- D-03/D-04: type-driven parse dispatch. `type` taxonomy: toggle/int/list/date/text/enum/
  photo/file. An optional per-entry `"parse"` callable overrides the type-branch for rare
  special cases (exception, not the rule).
- D-05/D-08: `get_setting_typed(key)` is a thin async accessor — raw read via the existing
  `get_setting` (unchanged, D-07) then dispatch through the PURE sync `_parse_setting(key,
  raw)` helper, which is the unit-test surface (no DB, no async).

This plan (06-01) populates ONLY the `event` group (D-11 pilot: 10 text/enum keys + the
photo/file keys rendered on the event sub-screen) — later waves add reg/pay/party/consent/
toggle groups. Unmigrated keys simply are not present in SETTINGS_SCHEMA yet; `_parse_setting`
fails-soft (returns raw unchanged) for any key it doesn't recognize, so coexistence with the
legacy literal tables in handlers/admin.py holds throughout the incremental migration.
"""
from datetime import datetime

import shared.chat_score as chat_score
from shared.staff_access import NEW_ROLES

from database.db import get_setting, DEFAULT_CONSENT_VERSION
from domain.regform.labels import REG_LABELS
from domain.settings.amb_interest import AMB_INTEREST_SCHEMA as _AMB_INTEREST_SCHEMA

# Палитра карточки QR (ключи qr_card_*_color): код -> подпись кнопки. HEX — в
# services/forum/qr_card_theme.py::PALETTE (те же коды, сторож tests/test_qr_card_theme_261028.py).
_QR_CARD_PALETTE_LABELS = {
    "blue": "Синий АЙСЕК", "orange": "Оранжевый", "red": "Красный", "yellow": "Жёлтый",
    "teal": "Бирюзовый", "green": "Зелёный", "purple": "Фиолетовый", "dark": "Тёмный",
    "white": "Белый",
    "natco_wine": "NatCo · бордовый",
    "natco_gold": "NatCo · золотой",
    "natco_cream": "NatCo · кремовый",
    "natco_navy": "NatCo · тёмно-синий",
}

class _AllCapabilitiesDefault(list):
    """Дефолт `role_caps_owner`: тот же набор, что `ALL_CAPABILITIES`, без второй копии кодов.

    Читается при первом обращении. Этот модуль грузится раньше бота (бот импортирует реестр),
    поэтому на уровне модуля списка прав ещё нет.
    """

    def _fill(self):
        if getattr(self, "_filled", False):
            return
        try:
            from domain.access.capabilities import ALL_CAPABILITIES
        except ImportError:
            return
        self.extend(ALL_CAPABILITIES)
        self._filled = True

    def __bool__(self):
        return True

    def __iter__(self):
        self._fill()
        return super().__iter__()

    def __len__(self):
        self._fill()
        return super().__len__()

    def __eq__(self, other):
        self._fill()
        return list.__eq__(self, other)

    def __getitem__(self, item):
        self._fill()
        return super().__getitem__(item)

    def __repr__(self):
        self._fill()
        return super().__repr__()


# REG-01: event-group entries — labels/prompts copied byte-for-byte from the pre-migration
# literal SETTINGS_FIELDS/PHOTO_FIELDS/FILE_FIELDS tables (handlers/admin.py) so the render
# snapshot test proves zero drift. Order of the text/enum keys matches the pre-migration
# SETTINGS_GROUPS "event" row (handlers/admin.py:398-401) — later consumers rely on this
# insertion order being preserved (dict iteration order) when filtering by group/type.
SETTINGS_SCHEMA = {
    # Phase 09.2 (A): the per_city flag below means this value can be overridden
    # per event-city. Override storage key is `{key}__city__{code}` (the registry key +
    # `cities.PER_CITY_SEP` + a code from `cities.city_codes()`); the resolver is
    # `cities.get_setting_for_city`/`get_setting_typed_for_city`. Absence of the flag means
    # this setting stays global-only — SETTINGS_SCHEMA is the single source of truth for
    # what can be overridden by city (CONTEXT A); nothing else may decide this.
    "event_date": {
        "type": "text", "group": "event", "label": "🗓 Дата",
        "prompt": (
            "Дата мероприятия — в свободной форме, как удобно читать делегату (например "
            "«12–13 сентября 2026»). Показывается в разделе «Информация о форуме» и в "
            "приветствии /start."
        ),
        "default": None,
        "per_city": True,
    },
    # Phase 31 (31-03, D-30): машинная дата начала форума — ОТДЕЛЬНО от `event_date` выше.
    # `event_date` — свободный текст для делегата («12–13 сентября 2026»), его не трогаем.
    # `forum_date` — тип "date_only" (единственный день, без времени), по нему бот считает
    # возраст делегата НА ФОРУМЕ (правила автоотказа, план 31-08+) и годится фазе 32.
    "forum_date": {
        "type": "date_only", "group": "event", "label": "🗓 Дата начала форума",
        "prompt": (
            "Дата начала форума в формате ДД.ММ.ГГГГ, без времени. Например: 15.10.2026.\n\n"
            "Эта дата включает городу форумные функции: QR-пропуск накануне и утром, кнопку "
            "«🆘 SOS» и меню дня форума, шпаргалку волонтёрам, отчёт дня и опрос неявившихся. "
            "Без даты у города всё это не работает.\n\n"
            "Ещё по ней бот считает, сколько делегату будет лет НА ФОРУМЕ — от неё зависят "
            "правила автоотказа по возрасту."
        ),
        "default": None,
        "per_city": True,
    },
    "forum_time": {
        "type": "text", "group": "event", "label": "🕙 Начало в календаре",
        "prompt": (
            "Во сколько начинается форум в файле календаря, который делегат получает "
            "после одобрения. Укажите часы и минуты, например 12:30.\n\n"
            "Без начала в файле будет только дата. Текст для участников не задаёт часы."
        ),
        "default": None,
        "per_city": True,
        "format": "time",
    },
    "forum_end_time": {
        "type": "text", "group": "event", "label": "🕙 Конец в календаре",
        "prompt": (
            "Во сколько форум заканчивается в тот же день, в файле календаря. "
            "Укажите часы и минуты, например 20:00.\n\n"
            "Если конец неизвестен или не позже начала, в файле будет только начало."
        ),
        "default": None,
        "per_city": True,
        "format": "time",
    },
    "forum_timezone": {
        "type": "text", "group": "event", "label": "🌍 Пояс календаря",
        "prompt": (
            "Часовой пояс файла календаря. Например: <code>Europe/Moscow</code>.\n\n"
            "Пусто — в файле будет Europe/Moscow. Это не сдвиг QR от Москвы."
        ),
        "default": None,
        "per_city": True,
    },
    # Форум-ночь п.8 (идея №19, SOS): сколько дней после `forum_date` кнопка «🆘 SOS» видна
    # делегату (services.sos.is_sos_active_for_city) — включая сам день начала. Дефолт 2:
    # большинство форумов идут 1-2 дня (память «Forum plan deck»: «Москва 30-31.10»).
    # 25.09: по факту это ДЛИНА ФОРУМА — от неё же считают меню «день форума», отчёт дня,
    # опрос неявившихся и срок временных ролей. Ключ прежний (живые БД), подпись — по смыслу.
    "sos_active_days": {
        "type": "int", "group": "event", "label": "🗓 Сколько дней идёт форум",
        "prompt": (
            "Сколько дней идёт форум, считая день начала.\n\n"
            "1 — однодневный форум, 2 — форум 12–13 сентября 2026.\n\n"
            "От этого числа зависят кнопка «🆘 SOS», меню дня форума, отчёт за день и опрос "
            "тех, кто не пришёл."
        ),
        "default": 2,
        "per_city": True,
    },
    # Форум-ночь п.8 (идея №19, SOS): через сколько минут без «🙋 Беру» карточка эскалирует
    # (повтор в чат оргов + личное уведомление менеджерам города, услуга services.sos).
    "sos_escalation_minutes": {
        "type": "int", "group": "event", "label": "🆘 SOS: эскалация без «Беру» (мин)",
        "prompt": (
            "Если за столько минут никто не нажал «🙋 Беру» под карточкой SOS — бот повторит "
            "напоминание в чат оргов и лично предупредит менеджеров города.\n\n"
            "В МИНУТАХ, например: 5."
        ),
        "default": 5,
        "min": 1,  # 0 — повтор напоминания без паузы, каждую проверку
        "per_city": True,
    },
    # Идея №1 бэклога чек-ина (`.planning/IDEAS-CHECKIN-BACKLOG-260924.md`): режим «день
    # форума» главного меню делегата (services/forum/forum_day_menu.py, keyboards/builders.py::
    # get_main_menu_kb) — на время форума города наверх меню поднимаются «🎟 Мой QR»/
    # «📅 Программа»/«❗ Важное»/«🆘 SOS» (каждая — только если её СОБСТВЕННЫЙ гейт и так её
    # показывает), остальное сдвигается вниз, не прячется. Дефолт "off" — фича не должна
    # включиться сама на существующих городах без явного решения менеджера (тот же довод,
    # что у reg_form_v2_enabled/menu_lang: молчаливая смена вида меню — не то поведение,
    # которого ждёт менеджер после апдейта бота).
    "forum_day_menu_enabled": {
        "type": "enum", "group": "toggles", "label": "📱 Меню «день форума»",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    # Окно активности начинается ВЕЧЕРОМ НАКАНУНЕ forum_date (делегаты обычно заезжают
    # накануне) и заканчивается концом последнего дня форума — та же длительность, что
    # считает services.sos.is_sos_active_for_city через sos_active_days (отдельного ключа
    # «дата окончания форума» в реестре нет, заводить его ради одной этой фичи излишне —
    # sos_active_days уже решает тот же вопрос «сколько дней идёт форум» для того же города).
    "forum_day_menu_start_time": {
        "type": "text", "group": "system", "label": "📱 Меню «день форума»: во сколько накануне",
        "prompt": (
            "Во сколько ВЕЧЕРОМ НАКАНУНЕ форума меню делегата становится форумным (QR/"
            "Программа/Важное/SOS наверху). Формат <code>ЧЧ:ММ</code>, например "
            "<code>18:00</code>. Время московское.\n\n"
            "Нужна заданная «🗓 Дата начала форума» — без неё режим не включится."
        ),
        "default": "18:00",
        "format": "time",
        "per_city": True,
    },
    "event_time": {
        "type": "text", "group": "event", "label": "⌚ Время",
        "prompt": (
            "Время для участников. Укажите, например, «12:30–20:00» или «13:00, сбор с 12:00». "
            "Часы для файла задайте отдельно в полях «Начало в календаре» и «Конец в календаре»."
        ),
        "default": None,
        "per_city": True,
    },
    "event_place_name": {
        "type": "text", "group": "event", "label": "📍 Место",
        "prompt": (
            "Название площадки (например «Экспоцентр, павильон 2»). Показывается делегату в "
            "разделе «Информация о форуме» вместе с адресом."
        ),
        "default": None,
        "per_city": True,
    },
    "event_place_address": {
        "type": "text", "group": "event", "label": "📫 Адрес",
        "prompt": (
            "Адрес площадки — как делегату проще доехать (например «Москва, "
            "Краснопресненская наб., 14»). Показывается вместе с названием площадки."
        ),
        "default": None,
        "per_city": True,
    },
    "contact_person": {
        "type": "text", "group": "event", "label": "👤 Контакт",
        "prompt": (
            "Юзернейм контактного лица оргкомитета, например @username. Показывается "
            "делегату в разделе «📞 Контакты», если он ещё не задан там же."
        ),
        "default": None,
        "per_city": True,
    },
    "contact_vk": {
        "type": "text", "group": "event", "label": "🔵 VK",
        "prompt": (
            "Ссылка на группу ВКонтакте, например https://vk.com/aiesec_ru. Показывается "
            "делегату в разделе «📞 Контакты»."
        ),
        "default": None,
        "per_city": True,
    },
    "contact_tg": {
        "type": "text", "group": "event", "label": "🔹 TG",
        "prompt": (
            "Ссылка на Telegram-канал, например https://t.me/aiesec_ru. Показывается "
            "делегату в разделе «📞 Контакты»."
        ),
        "default": None,
        "per_city": True,
    },
    "start_text": {
        "type": "text", "group": "event", "label": "💬 Приветствие",
        "prompt": (
            "Приветствие, которое человек видит при первом /start. Например: «Привет! Это бот"
            " регистрации на мероприятие — нажми «Начать», анкета займёт 5 минут». Поддерживается "
            "HTML-разметка (жирный, курсив, ссылки)."
        ),
        "default": (
            "Привет! \U0001f44b\n\n"
            "Это бот мероприятия. Зарегистрируйся, чтобы получить доступ ко всей информации."
        ),
        "per_city": True,
    },
    "start_text_registered": {
        "type": "text", "group": "event", "label": "🔁 Приветствие вернувшимся",
        "prompt": (
            "Текст, который увидит уже зарегистрированный участник, когда снова нажмёт "
            "/start (поддерживается HTML-разметка).\n\nЕсли не задать — бот пришлёт короткое "
            "приветствие для вернувшихся с указанием на меню. Обычное приветствие для новичков "
            "правится отдельно, полем «💬 Приветствие»."
        ),
        "default": "С возвращением! Ты уже зарегистрирован(а) — всё нужное в меню ниже \U0001f447",
        "per_city": True,
    },
    "event_name": {
        "type": "text", "group": "event", "label": "🎪 Название мероприятия",
        "prompt": (
            "Как мероприятие называется — показывается в шапке дашборда и приложения. "
            "Например: «Форум'26»."
        ),
        "default": None,
    },
    # Quick 260924-4qf: разведено с event_name (именительный, шапки дашборда/Mini App) — прод
    # SkillUp вписал в event_name родительный падеж по старой подсказке, и шапка показала
    # «форума SkillUp 5». Этот ключ — только для подстановки в вопрос анкеты «Что ты ожидаешь
    # от …?» (reg_engine._default_prompt_text), не per_city, как event_name.
    "event_name_genitive": {
        "type": "text", "group": "event", "label": "🎪 Название в родительном падеже",
        "prompt": (
            "Название мероприятия в родительном падеже — подставляется во фразы вида «Что ты "
            "ожидаешь от …?». Например: «форума». Если не "
            "задать — бот возьмёт обычное название."
        ),
        "default": None,
    },
    # Phase 07.3 (A): event_season is deliberately NOT per_city — a season is one entity
    # shared across all cities of an event, not scoped per city like start_text_registered.
    "event_season": {
        "type": "text", "group": "event", "label": "🎉 Сезон события",
        "prompt": (
            "Название текущего сезона — им помечаются все новые регистрации.\n\n"
            "Например: Форум'26\n\n"
            "Пока не задано — бот работает как раньше: прошлыми считаются только "
            "отклонённые заявки."
        ),
        "default": None,
    },
    # Phase 07.3 (A): start_text_returning is also NOT per_city — a global banner for
    # returning delegates, unlike per-city start_text_registered.
    # 09.10: имя бота — тоже из админки (services/bot/bot_profile.py). В отличие от описания
    # применяется ДО записи: отказ Telegram (лимит частоты) — ошибка экрана правки.
    "bot_name": {
        "type": "text", "group": "event", "label": "🤖 Имя бота",
        "prompt": (
            "Как бот называется в Telegram — в списке чатов и в шапке переписки. Например:\n"
            "«Форум'26 · регистрация»\n\nДо 64 символов. Применяется сразу после сохранения. "
            "Telegram разрешает менять имя лишь несколько раз подряд — если откажет, бот "
            "скажет, через сколько попробовать снова.\n\nЕсли очистить поле, имя в Telegram "
            "останется последним заданным."
        ),
        "default": None,
    },
    "bot_description": {
        "type": "text", "group": "event", "label": "🪪 Описание бота (до /start)",
        "prompt": (
            "Текст, который человек видит в пустом чате с ботом ДО нажатия «Старт» — что это "
            "за бот и куда ещё подписаться. Например:\n«Бот регистрации на Форум'26. "
            "Новости — t.me/канал_форума, ВК — vk.com/группа_форума»\n\nДо 512 "
            "символов, обычным текстом без разметки (ссылки Telegram сделает кликабельными сам). Применяется "
            "сразу после сохранения."
        ),
        "default": None,
    },
    "bot_short_description": {
        "type": "text", "group": "event", "label": "🪪 Строка «О боте» в профиле",
        "prompt": (
            "Короткая строка в профиле бота и в превью, когда ссылкой на бота делятся. "
            "Например: «Регистрация на форум · новости t.me/канал_форума»\n\nДо 120 "
            "символов, обычным текстом без разметки. Применяется сразу после сохранения."
        ),
        "default": None,
    },
    "start_text_returning": {
        "type": "text", "group": "event", "label": "🔄 Приветствие делегату прошлого сезона",
        "prompt": (
            "Текст для того, кто уже был с нами на прошлом событии и снова нажал /start "
            "(поддерживается HTML). Подстановка {season} даст название его прошлого "
            "сезона.\n\nЕсли не задать — бот пришлёт текст по умолчанию."
        ),
        "default": (
            "С возвращением! Ты уже был(а) с нами на {season}. Давай обновим анкету — "
            "большинство ответов уже заполнено, останется только подтвердить \U0001f447"
        ),
    },
    # Приёмка 09.10 (D3): отклонённый в ТЕКУЩЕМ сезоне раньше получал баннер возвращенца выше
    # («Ты уже был(а) с нами на <текущий сезон>»). Свой текст, сезон не называется; под ним —
    # та же кнопка «🚀 Обновить анкету» с подписью start_returning_cta_text. Если повторная
    # подача запрещена (reg_resubmit_after_reject = нельзя), вместо него — reg_resubmit_closed_text.
    "start_text_rejected": {
        "type": "text", "group": "event", "label": "🔄 Приветствие после отказа",
        "prompt": (
            "Текст для того, чью заявку в этом сезоне отклонили, когда он снова нажимает /start "
            "(поддерживается HTML). Под ним бот покажет кнопку «🚀 Обновить анкету». Если "
            "«🔁 Повторная подача после отказа» стоит в положении «нельзя», вместо этого "
            "текста делегат увидит «🔁 Повторная подача закрыта: текст делегату».\n\nЕсли не задать — бот пришлёт текст по умолчанию."
        ),
        "default": (
            "Твоя заявка в этом сезоне отклонена. Это не навсегда: анкету можно поправить "
            "и подать заново \U0001f447"
        ),
    },
    # Phase 17.1 (17.1-02): recall/возвращение — три текста, которые прошлый делегат видит
    # чаще всего: CTA под баннером /start и два экрана «прошлый ответ» в анкете. Как и
    # start_text_returning выше — НЕ per_city (сезон и возврат — сущности события, не города).
    # Дефолт непустой (идиома 16-01: консьюмер читает через get_setting_typed, без `or`).
    "start_returning_cta_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "🔄 Кнопка «Обновить анкету»: подпись",
        "prompt": (
            "Короткое сообщение под приветствием делегата прошлого сезона — над кнопкой "
            "«🚀 Обновить анкету». Поддерживается HTML."
        ),
        "default": "Хочешь участвовать снова? Обновим анкету — прошлые ответы предложу оставить.",
    },
    "recall_resume_prompt_text": {
        "type": "text", "group": "event", "label": "📎 Прошлое резюме: вопрос",
        "prompt": (
            "Что видит делегат прошлого сезона на шаге «резюме», если у нас уже есть его "
            "файл: под текстом кнопки «📎 Оставить прошлое резюме» / «📤 Загрузить новое». "
            "Само резюме не показывается — только факт, что оно есть."
        ),
        "default": (
            "У нас есть твоё резюме с прошлой регистрации. "
            "Оставить его или прислать новое?"
        ),
    },
    # Пустое поле города — общий текст. Город уже лежит в данных анкеты.
    "recall_generic_prompt_text": {
        "type": "text", "group": "event", "label": "🔁 Прошлый ответ: экран «оставить/изменить»",
        "prompt": (
            "Экран для делегата прошлого сезона на каждом вопросе анкеты, где сохранился его "
            "прошлый ответ: под текстом кнопки «✅ Оставить» / «✏️ Изменить».\n\n"
            "Подставляются:\n{label} — название вопроса (например «Университет»)\n"
            "{display} — его прошлый ответ\n\nСлова в фигурных скобках не удалять — иначе делегат не "
            "поймёт, о каком вопросе речь. Поддерживается HTML."
        ),
        "default": "<b>{label}</b>\n\nПрошлый ответ: <b>{display}</b>\n\nОставить или изменить?",
        "per_city": True,
    },
    # Phase 17.1 (17.1-03): empty-state'ы информационных кнопок меню и оба экрана «❓ Задать
    # вопрос» (handlers/user_actions.py) — раньше литералы. Живут в «🎪 Событие/Медиа» рядом с
    # фото программы/спикеров и контактами, к которым относятся; вопрос организаторам —
    # тот же «канал связи с оргами», что и контакты. НЕ per_city (сосед contact_person —
    # per_city, но empty-state один на всё событие; захотят по городам — отдельным решением).
    # Дефолты байт-в-байт равны прежним литералам; консьюмеры читают get_setting_typed.
    "program_empty_text": {
        "type": "text", "group": "event", "label": "📅 Программа: ещё не загружена",
        "prompt": (
            "Что видит делегат по кнопке «📅 Программа форума», пока фото программы не "
            "загружено (нет ни в настройках, ни в файлах бота). Поддерживается HTML."
        ),
        "default": "Программа ещё не загружена.",
    },
    "speakers_empty_text": {
        "type": "text", "group": "event", "label": "🗣 Спикеры: ещё не загружены",
        "prompt": (
            "Что видит делегат по кнопке «🗣 Спикеры», пока фото спикеров не загружено. "
            "Поддерживается HTML."
        ),
        "default": "Список спикеров формируется и скоро появится здесь.",
    },
    "contacts_empty_text": {
        "type": "text", "group": "event", "label": "📞 Контакты: не указаны",
        "prompt": (
            "Что видит делегат по кнопке «📞 Контакты», пока не заполнены ни «👤 Контакт», "
            "ни «🔵 VK», ни «🔹 TG» (для его города или глобально). Поддерживается HTML."
        ),
        "default": "Контакты пока не указаны. Обратитесь к организаторам.",
    },
    "ask_question_prompt_text": {
        "type": "text", "group": "event", "label": "❓ Задать вопрос: приглашение",
        "prompt": (
            "Что видит делегат по кнопке «❓ Задать вопрос» — приглашение написать вопрос "
            "(ниже кнопка «Отмена»). Поддерживается HTML."
        ),
        "default": "Напиши свой вопрос, и мы передадим его организаторам.",
    },
    "ask_question_sent_text": {
        "type": "text", "group": "event", "label": "❓ Задать вопрос: отправлен",
        "prompt": (
            "Подтверждение делегату после того, как его вопрос ушёл менеджерам. "
            "Поддерживается HTML."
        ),
        "default": "Твой вопрос отправлен!",
        "per_city": True,
    },
    # D-31 (24.09, «SOS без категорий»): «🆘 SOS» публикует карточку МГНОВЕННО — без вопроса
    # «что случилось» и без кнопок категорий (`sos_category_prompt_text`/`sos_details_prompt_text`/
    # `sos_location_prompt_text`/`sos_already_open_text` сняты из реестра целиком вместе с
    # категорийным визардом, `handlers/forum/sos.py`). Тексты ниже — тот же сосед, что ask_question_*
    # выше (group "event", тот же корпус машинного перевода — 27-01/D-25).
    "sos_sent_text": {
        "type": "text", "group": "event", "label": "🆘 SOS: сигнал отправлен",
        "prompt": (
            "Подтверждение делегату СРАЗУ после отправки SOS (карточка уже ушла оргкомитету) — "
            "приглашает дописать подробности текстом/фото/геопозицией, ничего не спрашивая."
        ),
        "default": (
            "🆘 Сигнал отправлен оргкомитету — с тобой свяжутся. Напиши, что случилось, "
            "пришли фото или геопозицию — всё уйдёт им."
        ),
        "per_city": True,
    },
    "sos_done_text": {
        "type": "text", "group": "event", "label": "🆘 SOS: дописывание завершено",
        "prompt": "Что видит делегат после «Готово» — сессия «дописываю SOS» закрыта.",
        "default": "Принято. Если понадобится снова — жми «🆘 SOS».",
    },
    "sos_resolved_notify_text": {
        "type": "text", "group": "event", "label": "🆘 SOS: оргкомитет отметил решённым",
        "prompt": (
            "Что бот пишет делегату, когда орг нажал «✅ Решено» под карточкой его SOS. Если "
            "делегат в этот момент ещё дописывал подробности — режим дозаписи закрывается, "
            "его следующие сообщения в чат оргов уже не уходят."
        ),
        "default": "Оргкомитет отметил вопрос решённым. Снова нужна помощь — жми «🆘 SOS».",
    },
    "sos_collecting_expired_text": {
        "type": "text", "group": "event", "label": "🆘 SOS: сессия дозаписи истекла",
        "prompt": (
            "Что видит делегат, если пишет в режиме «дописываю SOS» после того, как окно "
            "(«🆘 SOS: сколько ждать дозапись») уже истекло — сессия закрыта молча, без "
            "действия делегата."
        ),
        "default": "Сессия SOS закрыта по времени. Если всё ещё нужна помощь — нажми «🆘 SOS» снова.",
    },
    # Ревью 24.09 (находка 1): карточка не дошла НИКУДА (ни в привязанный чат, ни фоллбэком
    # в личку) — делегат должен получить не пустое «получили», а честный ответ + запасной
    # способ дойти до оргов; бот в фоне ставит одну повторную попытку доставки
    # (`services.sos.schedule_delivery_retry`). Город уже есть у созданной заявки.
    # Пустое поле города значит общий текст.
    "sos_delivery_failed_text": {
        "type": "text", "group": "event", "label": "🆘 SOS: не получилось передать",
        "prompt": (
            "Что видит делегат, если карточку SOS не удалось передать оргкомитету НИ ОДНИМ "
            "способом (ни в чат, ни в личку менеджерам) — редкий случай, но делегат не должен "
            "остаться с пустым «получили». Бот в фоне попробует передать карточку ещё раз."
        ),
        "default": (
            "Не получилось передать SOS оргкомитету. Подойди к стойке регистрации или к "
            "любому человеку в форме оргкомитета."
        ),
        "per_city": True,
    },
    # Ревью 24.09 (находка 1): экстренный контакт (например, телефон), который бот добавляет
    # к тексту выше — per_city (у разных городов форума разный дежурный номер). Реестр не
    # содержал готового телефонного поля контактов (contact_person/contact_vk/contact_tg —
    # юзернейм/ссылки, не номер) — заведён отдельным ключом по указанию находки. Пустое
    # значение -> строка просто не добавляется (см. handlers/forum/sos.py::_finalize_sos).
    "sos_fallback_contact_text": {
        "type": "text", "group": "event", "label": "🆘 SOS: экстренный контакт (если не доставлено)",
        "prompt": (
            "Телефон или другой способ связи, который бот покажет делегату, ТОЛЬКО если "
            "карточку SOS не удалось передать оргкомитету ни одним способом. Например: "
            "«Экстренный телефон: +7 999 000-00-00».\n\nОставьте пустым, если такого контакта "
            "нет — бот покажет только текст выше, без контакта."
        ),
        "default": None,
        "per_city": True,
    },
    # Ревью 24.09 (находка 3) + D-31: делегат снова жмёт «🆘 SOS», пока предыдущий свой же SOS
    # ещё свежий (`sos_reopen_window_minutes`) — вместо новой заявки бот предлагает дополнить
    # СУЩЕСТВУЮЩИЙ SOS (handlers/forum/sos.py::sos_start), тем же режимом «дописываю SOS».
    # {claim_status} — «взял(а) ИМЯ» либо «ещё не взяли» (services.sos.claim_status_label). НЕ
    # per_city: этот текст читается без города.
    "sos_recent_followup_text": {
        "type": "text", "group": "event", "label": "🆘 SOS: уже есть открытый — дополнить",
        "prompt": (
            "Что видит делегат, если снова жмёт «🆘 SOS», пока его предыдущий SOS свежий "
            "(младше «🆘 SOS: окно повторного открытия»). Подстановка {claim_status} — кто "
            "взял заявку («взял(а) Имя» / «ещё не взяли»). Следующее сообщение делегата уйдёт "
            "дополнением к прежней заявке — плейсхолдер не убирать."
        ),
        "default": "Сигнал уже у оргкомитета ({claim_status}). Напиши, что случилось — дополню.",
    },
    # Ревью 24.09 (находка 3): порог «свежести» открытого SOS выше — per_city, тот же довод,
    # что sos_active_days/sos_escalation_minutes (форумы городов идут в разные дни).
    "sos_reopen_window_minutes": {
        "type": "int", "group": "event", "label": "🆘 SOS: окно повторного открытия (мин)",
        "prompt": (
            "Пока прошлый SOS делегата младше стольки минут — повторное нажатие «🆘 SOS» "
            "предложит дополнить его, а не откроет новый (не даёт продублировать заявку, но "
            "не блокирует совсем — после этого окна новый SOS уже разрешён).\n\n"
            "В МИНУТАХ, например: 10."
        ),
        "default": 10,
        "per_city": True,
    },
    # Ревью 24.09 (находка 3): напоминание тому, кто нажал «🙋 Беру», но не отметил «✅ Решено»
    # — per_city, тот же довод, что sos_escalation_minutes.
    "sos_claimed_remind_minutes": {
        "type": "int", "group": "event", "label": "🆘 SOS: напоминание взявшему (мин)",
        "prompt": (
            "Если заявку взяли в работу («🙋 Беру»), но за столько минут не отметили «✅ "
            "Решено» — бот лично напомнит взявшему. Дальше ещё два напоминания — через час и "
            "через три часа, после третьего бот сообщит менеджерам и больше не напоминает. "
            "Ночью (в тихие часы) и после дней форума напоминаний нет.\n\n"
            "В МИНУТАХ, например: 20."
        ),
        "default": 20,
        "per_city": True,
    },
    # Стенд 25.09: напоминание взявшему шло каждые 20 мин бесконечно, ночью тоже. Теперь
    # лесенка из трёх напоминаний (services.sos.CLAIMED_REMIND_DELAYS_MINUTES) и одно
    # сообщение менеджерам после третьего — оба текста правятся здесь.
    "sos_claimed_remind_text": {
        "type": "text", "group": "event", "label": "🆘 SOS: напоминание взявшему",
        "prompt": (
            "Что бот пишет в личку тому, кто нажал «🙋 Беру», но долго не отмечает «✅ Решено». "
            "Подстановки: {id} — номер заявки, {minutes} — сколько минут она у него в работе. "
            "Например: «SOS #{id} у тебя в работе {minutes} мин.»"
        ),
        "default": (
            "⏰ SOS #{id} у тебя в работе {minutes} мин. без отметки «✅ Решено» — если уже "
            "разобрался(лась), не забудь нажать её под карточкой."
        ),
        "per_city": True,
    },
    "sos_claimed_escalation_text": {
        "type": "text", "group": "event", "label": "🆘 SOS: взяли, но не решили — менеджерам",
        "prompt": (
            "Что получают менеджеры (и чат SOS), когда взявший заявку не отметил «✅ Решено» "
            "после трёх напоминаний. Подстановки: {id} — номер заявки, {who} — кто взял, "
            "{minutes} — сколько минут заявка в работе. Под текстом бот приложит карточку заявки."
        ),
        "default": (
            "⏰ SOS #{id} в работе у {who} уже {minutes} мин. без отметки «✅ Решено» — "
            "три напоминания остались без ответа."
        ),
        "per_city": True,
    },
    # D-31 («SOS без категорий»): сколько ждать, пока делегат в режиме «дописываю SOS»
    # (`SosReport.collecting`) пришлёт текст/фото/геопозицию, прежде чем сессия закроется САМА
    # (без «Готово» от делегата) — per_city, тот же довод, что sos_escalation_minutes.
    "sos_collecting_timeout_minutes": {
        "type": "int", "group": "event", "label": "🆘 SOS: сколько ждать дозапись (мин)",
        "prompt": (
            "После мгновенной карточки делегат может дописать подробности "
            "(текст/фото/геопозиция) — если за столько минут ничего не прислал, режим "
            "«дописываю SOS» закрывается сам (тот же эффект, что и кнопка «Готово»).\n\n"
            "В МИНУТАХ, например: 30."
        ),
        "default": 30,
        "per_city": True,
    },
    # Форум-ночь п.9 (идея №15 бэклога чек-ина, D-24): «⭐ Отзыв о сессии одним тапом» —
    # мастер-тумблер (дефолт «off» — менеджер включает сам, CLAUDE.md: «бот для людей»),
    # задержка после конца сессии и три текста самого экрана. Все per_city, тот же довод, что
    # sos_active_days/sos_escalation_minutes выше — форумы городов идут в разные дни.
    "session_feedback_enabled": {
        "type": "enum", "group": "event", "label": "⭐ Отзыв о сессии одним тапом",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "session_feedback_delay_minutes": {
        "type": "int", "group": "event", "label": "⭐ Отзыв о сессии: задержка после конца (мин)",
        "prompt": (
            "Через сколько минут после конца сессии делегатам, отмеченным на ней, уходит "
            "просьба оценить её.\n\n"
            "В МИНУТАХ, например: 10."
        ),
        "default": 10,
        "per_city": True,
    },
    "session_feedback_prompt_text": {
        "type": "text", "group": "event", "label": "⭐ Отзыв о сессии: вопрос",
        "prompt": (
            "Вопрос под кнопками оценки 1–5. Подстановка {title} — название сессии, "
            "плейсхолдер не убирать."
        ),
        "default": "Как тебе «{title}»?",
        "per_city": True,
    },
    "session_feedback_thanks_text": {
        "type": "text", "group": "event", "label": "⭐ Отзыв о сессии: спасибо",
        "prompt": "Что видит делегат сразу после оценки, с кнопкой «✍️ Написать».",
        "default": "Спасибо! Хочешь добавить пару слов?",
    },
    "session_feedback_comment_hint_text": {
        "type": "text", "group": "event", "label": "⭐ Отзыв о сессии: приглашение к комментарию",
        "prompt": "Что видит делегат после нажатия «✍️ Написать» — приглашение прислать текст.",
        "default": "✍️ Напиши комментарий следующим сообщением.",
    },
    "session_feedback_comment_saved_text": {
        "type": "text", "group": "event", "label": "⭐ Отзыв о сессии: комментарий сохранён",
        "prompt": "Подтверждение делегату после того, как его комментарий сохранён.",
        "default": "Спасибо, записал!",
    },
    # Запись на сессии и тест компетенций к форуму: ключи заведены до кода, который их читает
    # (сторож реестра). Тексты — group event (автокорпус перевода), per_city; в общие тумблеры
    # и порядок событийных полей не входят — их правит экран модуля программы.
    "session_enroll_enabled": {
        "type": "enum", "group": "event", "label": "📅 Запись на сессии",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "session_enroll_quiz_offer": {
        "type": "enum", "group": "event", "label": "🧭 Предлагать тест перед записью",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "session_enroll_common_optional": {
        "type": "enum", "group": "event", "label": "🏛 Запись на общие сессии",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "session_enroll_quiz_offer_text": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: предложение пройти тест",
        "prompt": (
            "Первый экран записи, если у города есть тест: предложение пройти его или сразу записаться.\n\nПример: Перед записью можешь пройти короткий тест. Можно пропустить."
        ),
        "default": (
            "Перед записью можешь пройти короткий тест: узнаешь уровень своих компетенций и поймёшь, "
            "какие сессии прокачают тебя сильнее. Займёт пару минут. Можно пропустить и сразу перейти к записи."
        ),
        "per_city": True,
    },
    "session_enroll_quiz_offer_go_button": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: кнопка «Пройти тест»",
        "prompt": "Подпись кнопки, которая открывает тест.\n\nПример: 🧭 Пройти тест",
        "default": "🧭 Пройти тест",
        "per_city": True,
    },
    "session_enroll_quiz_offer_skip_button": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: кнопка «Сразу к записи»",
        "prompt": "Подпись кнопки, которая пропускает тест и открывает запись.\n\nПример: ➡️ Сразу к записи",
        "default": "➡️ Сразу к записи",
        "per_city": True,
    },
    "session_enroll_deadline": {
        "type": "date", "format": "datetime", "group": "event",
        "label": "⏳ Запись на сессии закрывается",
        "prompt": (
            "Когда закрыть запись — по местному времени города, формат ДД.ММ.ГГГГ ЧЧ:ММ.\n\n"
            "Пример: 28.10.2026 23:59\n\n"
            "«-» — без даты: запись открыта, пока не закроете сессии вручную."
        ),
        "default": None,
        "per_city": True,
    },
    "session_enroll_menu_label": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: кнопка меню",
        "prompt": (
            "Подпись кнопки в главном меню делегата.\n\nПример: 📅 Запись на сессии"
        ),
        "default": "📅 Запись на сессии",
        "per_city": True,
    },
    "session_enroll_intro_text": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: вступление",
        "prompt": (
            "Первый экран записи: что делать делегату.\n\nПример: Выбери трек — его сессии будут отмечены первыми. Можно смешать треки и выбрать сессии из разных."
        ),
        "default": "Выбери трек — его сессии будут отмечены первыми. Можно смешать треки и выбрать сессии из разных.",
        "per_city": True,
    },
    "session_enroll_mix_button": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: кнопка «Смешать»",
        "prompt": (
            "Подпись кнопки, которая даёт выбирать сессии из разных треков.\n\nПример: 🔀 Смешать треки"
        ),
        "default": "🔀 Смешать треки",
        "per_city": True,
    },
    "session_enroll_slot_text": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: заголовок слота",
        "prompt": (
            "Заголовок экрана с сессиями одного времени.\n\nПример: {day}, {time}. Выбери одну сессию:\n\nПодстановки: {day} — день форума; {time} — время слота. Скобки бот заменит сам."
        ),
        "default": "{day}, {time}. Выбери одну сессию:",
        "per_city": True,
        "placeholders": {"day": "день форума", "time": "время слота"},
    },
    "session_enroll_session_line": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: строка сессии в слоте",
        "prompt": (
            "Как бот описывает каждую сессию над кнопками выбора. Пустое поле (нет спикера, компетенций) бот уберёт вместе с разделителем.\n\nПример: • <b>{title}</b> — {speaker}\nТрек: {track} · {competencies}\n\nПодстановки: {title} — название сессии; {speaker} — спикер; {track} — трек; {competencies} — компетенции сессии через запятую. Скобки бот заменит сам."
        ),
        "default": "• <b>{title}</b> — {speaker}\nТрек: {track} · {competencies}",
        "per_city": True,
        "placeholders": {"title": "название сессии", "speaker": "спикер", "track": "трек",
                         "competencies": "компетенции сессии"},
    },
    "session_enroll_next_button": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: кнопка «Дальше»",
        "prompt": (
            "Подпись кнопки перехода к следующему времени.\n\nПример: Дальше ➡️"
        ),
        "default": "Дальше ➡️",
        "per_city": True,
    },
    "session_enroll_clear_button": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: кнопка «Снять выбор»",
        "prompt": (
            "Подпись кнопки, снимающей выбор в слоте.\n\nПример: ✖️ Снять выбор"
        ),
        "default": "✖️ Снять выбор",
        "per_city": True,
    },
    "session_enroll_closed_label": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: пометка «закрыта»",
        "prompt": (
            "Пометка рядом с сессией, на которую запись закрыта.\n\nПример: 🔒 запись закрыта"
        ),
        "default": "🔒 запись закрыта",
        "per_city": True,
    },
    "session_enroll_full_label": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: пометка «мест нет»",
        "prompt": (
            "Пометка рядом с сессией без свободных мест.\n\nПример: 🔒 мест нет"
        ),
        "default": "🔒 мест нет",
        "per_city": True,
    },
    "session_enroll_schedule_title": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: заголовок расписания",
        "prompt": (
            "Заголовок экрана с выбранными сессиями.\n\nПример: 🗓 Моё расписание"
        ),
        "default": "🗓 Моё расписание",
        "per_city": True,
    },
    "session_enroll_schedule_empty": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: пустое расписание",
        "prompt": (
            "Что видит делегат, пока ничего не выбрано.\n\nПример: Ты пока не выбрал ни одной сессии."
        ),
        "default": "Ты пока не выбрал ни одной сессии.",
        "per_city": True,
    },
    "session_enroll_common_label": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: пометка общей сессии",
        "prompt": (
            "Пометка у сессий без записи — они для всех делегатов.\n\nПример: для всех"
        ),
        "default": "для всех",
        "per_city": True,
    },
    "session_enroll_common_note": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: про общие сессии",
        "prompt": (
            "Что видит делегат про общие сессии (открытие, закрытие и другие для всех): на экране выбора трека и над списком общих сессий. Показывается, только если включена запись на общие сессии.\n\nПример: 🏛 Общие сессии — открытие, закрытие и другие для всех. Записываться на них не обязательно, прийти можно и так. Но отметь, на какие точно придёшь — так мы поймём, сколько людей ждать в зале."
        ),
        "default": (
            "🏛 Общие сессии — открытие, закрытие и другие для всех. Записываться на них не обязательно, "
            "прийти можно и так. Но отметь, на какие точно придёшь — так мы поймём, сколько людей ждать в зале."
        ),
        "per_city": True,
    },
    "session_enroll_common_button": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: кнопка «Общие сессии»",
        "prompt": "Подпись кнопки, которая открывает список общих сессий.\n\nПример: 🏛 Общие сессии",
        "default": "🏛 Общие сессии",
        "per_city": True,
    },
    "session_enroll_back_button": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: кнопка «К выбору трека»",
        "prompt": "Подпись кнопки возврата со списка общих сессий к выбору трека.\n\nПример: ← К выбору трека",
        "default": "← К выбору трека",
        "per_city": True,
    },
    "session_enroll_change_button": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: кнопка «Изменить»",
        "prompt": (
            "Подпись кнопки изменения расписания.\n\nПример: ✏️ Изменить"
        ),
        "default": "✏️ Изменить",
        "per_city": True,
    },
    "session_enroll_confirm_button": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: кнопка «Подтвердить»",
        "prompt": (
            "Подпись кнопки подтверждения расписания.\n\nПример: ✅ Подтвердить"
        ),
        "default": "✅ Подтвердить",
        "per_city": True,
    },
    "session_enroll_confirmed_text": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: расписание подтверждено",
        "prompt": (
            "Что видит делегат после подтверждения.\n\nПример: Готово, расписание подтверждено! Поменять выбор можно до {deadline}.\n\nПодстановки: {deadline} — дата закрытия записи. Скобки бот заменит сам."
        ),
        "default": "Готово, расписание подтверждено! Поменять выбор можно до {deadline}.",
        "per_city": True,
        "placeholders": {"deadline": "дата закрытия записи"},
    },
    "session_enroll_replace_question": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: вопрос о замене",
        "prompt": (
            "Вопрос, когда делегат выбирает вторую сессию в то же время.\n\nПример: Ты уже записан на «{old}» в это время. Поменять на «{new}»?\n\nПодстановки: {old} — название прежней сессии; {new} — название новой сессии. Скобки бот заменит сам."
        ),
        "default": "Ты уже записан на «{old}» в это время. Поменять на «{new}»?",
        "per_city": True,
        "placeholders": {"old": "название прежней сессии", "new": "название новой сессии"},
    },
    "session_enroll_replace_yes": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: кнопка «Да, поменять»",
        "prompt": (
            "Подпись кнопки согласия на замену.\n\nПример: Да, поменять"
        ),
        "default": "Да, поменять",
        "per_city": True,
    },
    "session_enroll_replace_no": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: кнопка «Оставить»",
        "prompt": (
            "Подпись кнопки отказа от замены.\n\nПример: Оставить как было"
        ),
        "default": "Оставить как было",
        "per_city": True,
    },
    "session_enroll_err_closed": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: ошибка «запись закрыта»",
        "prompt": (
            "Что видит делегат, нажав на сессию с закрытой записью.\n\nПример: Запись на «{title}» закрыта — выбери другую сессию.\n\nПодстановки: {title} — название сессии. Скобки бот заменит сам."
        ),
        "default": "Запись на «{title}» закрыта — выбери другую сессию.",
        "per_city": True,
        "placeholders": {"title": "название сессии"},
    },
    "session_enroll_err_full": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: ошибка «мест нет»",
        "prompt": (
            "Что видит делегат, нажав на сессию без мест.\n\nПример: На «{title}» мест больше нет — выбери другую сессию.\n\nПодстановки: {title} — название сессии. Скобки бот заменит сам."
        ),
        "default": "На «{title}» мест больше нет — выбери другую сессию.",
        "per_city": True,
        "placeholders": {"title": "название сессии"},
    },
    "session_enroll_err_deadline": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: ошибка «срок вышел»",
        "prompt": (
            "Что видит делегат после даты закрытия записи.\n\nПример: Запись на сессии закрылась {deadline}. Расписание можно посмотреть, а менять уже нельзя.\n\nПодстановки: {deadline} — дата закрытия записи. Скобки бот заменит сам."
        ),
        "default": "Запись на сессии закрылась {deadline}. Расписание можно посмотреть, а менять уже нельзя.",
        "per_city": True,
        "placeholders": {"deadline": "дата закрытия записи"},
    },
    "session_enroll_not_approved_text": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: заявка не одобрена",
        "prompt": (
            "Что видит делегат, чья заявка ещё не одобрена.\n\nПример: Запись на сессии откроется, когда твою заявку одобрят."
        ),
        "default": "Запись на сессии откроется, когда твою заявку одобрят.",
        "per_city": True,
    },
    "session_enroll_disabled_text": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: запись выключена",
        "prompt": (
            "Что видит делегат, если запись выключена.\n\nПример: Запись на сессии сейчас недоступна."
        ),
        "default": "Запись на сессии сейчас недоступна.",
        "per_city": True,
    },
    "session_enroll_no_sessions_text": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: сессий нет",
        "prompt": (
            "Что видит делегат, если для записи нет сессий.\n\nПример: Сессий для записи пока нет — загляни позже."
        ),
        "default": "Сессий для записи пока нет — загляни позже.",
        "per_city": True,
    },
    "session_enroll_unavailable_text": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: сессия недоступна",
        "prompt": (
            "Что видит делегат, если сессия удалена, без трека или не из его города.\n\nПример: Эта сессия больше недоступна — обнови список."
        ),
        "default": "Эта сессия больше недоступна — обнови список.",
        "per_city": True,
    },
    "session_enroll_scan_error_text": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: сканер, не получилось",
        "prompt": (
            "Что видит волонтёр, если запись на месте не получилась и других причин нет.\n\nПример: Не получилось записать — попробуйте ещё раз"
        ),
        "default": "Не получилось записать — попробуйте ещё раз",
        "per_city": True,
    },
    "session_enroll_scan_other_text": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: сканер, записан на другую",
        "prompt": (
            "Строка у волонтёра: делегат записан на другую сессию в это время.\n\nПример: Записан на «{title}»\n\nПодстановки: {title} — название сессии. Скобки бот заменит сам."
        ),
        "default": "Записан на «{title}»",
        "per_city": True,
        "placeholders": {"title": "название сессии"},
    },
    "session_enroll_scan_none_text": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: сканер, не записан",
        "prompt": (
            "Строка у волонтёра: делегат не записан ни на одну сессию в это время.\n\nПример: Не записан на сессию в это время"
        ),
        "default": "Не записан на сессию в это время",
        "per_city": True,
    },
    "session_enroll_scan_rebook_button": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: сканер, «Перезаписать»",
        "prompt": (
            "Подпись кнопки у волонтёра.\n\nПример: Перезаписать на эту"
        ),
        "default": "Перезаписать на эту",
        "per_city": True,
    },
    "session_enroll_scan_book_button": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: сканер, «Записать»",
        "prompt": (
            "Подпись кнопки у волонтёра.\n\nПример: Записать на эту"
        ),
        "default": "Записать на эту",
        "per_city": True,
    },
    "session_enroll_scan_done_text": {
        "type": "text", "group": "event", "label": "📅 Запись на сессии: сканер, готово",
        "prompt": (
            "Подтверждение волонтёру после записи на месте.\n\nПример: Записали на «{title}»\n\nПодстановки: {title} — название сессии. Скобки бот заменит сам."
        ),
        "default": "Записали на «{title}»",
        "per_city": True,
        "placeholders": {"title": "название сессии"},
    },
    # Напоминания о сессиях делегату (services/forum/session_remind.py): за N минут — только
    # записанным на эту сессию. Утром у кого есть запись — своё расписание, остальные получают
    # одно сообщение со списком дня. Старый выбор «всем одобренным» отправку больше не меняет.
    # Всё per_city (форумы идут в разные дни и часовые пояса), оба тумблера по умолчанию
    # выключены. Правятся кнопками с экрана «⏰ Напоминания о сессиях»
    # (handlers/forum/admin_session_remind.py).
    "session_remind_enabled": {
        "type": "enum", "group": "event", "label": "⏰ Напоминание о сессии за N минут",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "session_remind_minutes": {
        "type": "int", "group": "event", "label": "⏰ Напоминание о сессии: за сколько минут",
        "prompt": (
            "За сколько минут до начала сессии записанному делегату придёт личное напоминание.\n\n"
            "В МИНУТАХ, например: 10."
        ),
        "default": 10,
        "per_city": True,
    },
    "session_remind_audience": {
        "type": "enum", "group": "event", "label": "⏰ Кому присылать напоминание",
        "options": ["approved", "enrolled"],
        "option_labels": {
            "approved": "Всем одобренным",
            "enrolled": "Только записанным на сессию",
        },
        "prompt": (
            "Раньше здесь выбирали, кому слать напоминание. Теперь это не выбор.\n\n"
            "За N минут сообщение уходит только тем, кто записан на эту сессию и одобрен. "
            "Утром у кого есть своя запись — его расписание. Кто ничего не выбрал — одно "
            "сообщение со списком дня.\n\n"
            "Сохранённое значение ни на что не влияет."
        ),
        "default": "enrolled",
        "per_city": True,
    },
    "session_remind_text": {
        "type": "text", "group": "event", "label": "⏰ Напоминание о сессии: текст",
        "prompt": (
            "Личное сообщение делегату перед сессией. Пустое поле (нет зала, нет компетенции) бот "
            "уберёт вместе со строкой.\n\nПример: ⏰ Через {minutes} мин начнётся твоя сессия «{title}»\n"
            "🕒 {start}\n🏛 Зал «{hall}»\n🎯 На сессии получишь компетенцию: {competencies}\n\n"
            "Подстановки: {minutes} — за сколько минут; {title} — название сессии; {start} — время "
            "начала; {hall} — зал; {competencies} — компетенции сессии. Скобки бот заменит сам."
        ),
        "default": (
            "⏰ Через {minutes} мин начнётся твоя сессия «{title}»\n🕒 {start}\n🏛 Зал «{hall}»\n"
            "🎯 На сессии получишь компетенцию: {competencies}"
        ),
        "per_city": True,
        "placeholders": {"minutes": "за сколько минут", "title": "название сессии",
                         "start": "время начала", "hall": "зал", "competencies": "компетенции сессии"},
    },
    "session_morning_enabled": {
        "type": "enum", "group": "event", "label": "☀️ Утром — программа на день",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "session_morning_time": {
        "type": "text", "group": "event", "label": "☀️ Программа на день: во сколько",
        "prompt": (
            "Во сколько утром в каждый день программы присылать делегатам их расписание. "
            "Формат <code>ЧЧ:ММ</code>, например <code>08:30</code>. Время — по часовому поясу города."
        ),
        "default": "08:30",
        "format": "time",
        "per_city": True,
    },
    "session_morning_head": {
        "type": "text", "group": "event", "label": "☀️ Программа на день: шапка",
        "prompt": (
            "Первая строка утреннего сообщения, под ней бот сам перечисляет сессии дня.\n\n"
            "Пример: ☀️ Доброе утро! Твоя программа на сегодня:"
        ),
        "default": "☀️ Доброе утро! Твоя программа на сегодня:",
        "per_city": True,
    },
    "session_morning_overview_head": {
        "type": "text", "group": "event", "label": "☀️ Сегодня на форуме: шапка",
        "prompt": (
            "Первая строка утреннего сообщения тем, кто не записался ни на одну сессию этого дня. "
            "Под ней бот сам перечисляет сессии дня.\n\n"
            "Пример: ☀️ Сегодня на мероприятии:"
        ),
        "default": "☀️ Сегодня на мероприятии:",
        "per_city": True,
    },
    "quiz_menu_label": {
        "type": "text", "group": "event", "label": "🧭 Тест: кнопка меню",
        "prompt": (
            "Подпись кнопки в главном меню делегата.\n\nПример: 🧭 Тест"
        ),
        "default": "🧭 Тест",
        "per_city": True,
    },
    "quiz_start_button": {
        "type": "text", "group": "event", "label": "🧭 Тест: кнопка «Начать»",
        "prompt": (
            "Подпись кнопки старта.\n\nПример: ▶️ Начать тест"
        ),
        "default": "▶️ Начать тест",
        "per_city": True,
    },
    "quiz_question_header": {
        "type": "text", "group": "event", "label": "🧭 Тест: заголовок вопроса",
        "prompt": (
            "Строка над текстом вопроса.\n\nПример: Вопрос {n} из {total}\n\nПодстановки: {n} — номер вопроса; {total} — всего вопросов. Скобки бот заменит сам."
        ),
        "default": "Вопрос {n} из {total}",
        "per_city": True,
        "placeholders": {"n": "номер вопроса", "total": "всего вопросов"},
    },
    "quiz_resume_text": {
        "type": "text", "group": "event", "label": "🧭 Тест: продолжение",
        "prompt": (
            "Что видит делегат, вернувшись к начатому тесту.\n\nПример: Продолжаем с вопроса {n} из {total}.\n\nПодстановки: {n} — номер вопроса; {total} — всего вопросов. Скобки бот заменит сам."
        ),
        "default": "Продолжаем с вопроса {n} из {total}.",
        "per_city": True,
        "placeholders": {"n": "номер вопроса", "total": "всего вопросов"},
    },
    "quiz_restarted_text": {
        "type": "text", "group": "event", "label": "🧭 Тест: тест обновили",
        "prompt": (
            "Что видит делегат, если тест изменили, пока он проходил.\n\nПример: Мы обновили тест — начнём сначала."
        ),
        "default": "Мы обновили тест — начнём сначала.",
        "per_city": True,
    },
    "quiz_result_header": {
        "type": "text", "group": "event", "label": "🧭 Тест: заголовок результата",
        "prompt": (
            "Строка над списком результатов.\n\nПример: Твой результат по компетенциям:"
        ),
        "default": "Твой результат по компетенциям:",
        "per_city": True,
    },
    "quiz_result_line": {
        "type": "text", "group": "event", "label": "🧭 Тест: строка результата",
        "prompt": (
            "Одна строка результата.\n\nПример: {competency}: {percent}% · {level}\n\nПодстановки: {competency} — название компетенции; {percent} — процент баллов по компетенции; {level} — уровень делегата. Скобки бот заменит сам."
        ),
        "default": "{competency}: {percent}% · {level}",
        "per_city": True,
        "placeholders": {"competency": "название компетенции", "level": "уровень делегата",
                         "percent": "процент по компетенции"},
    },
    "quiz_no_level_label": {
        "type": "text", "group": "event", "label": "🧭 Тест: «без уровня»",
        "prompt": (
            "Что стоит вместо уровня, если он не определён.\n\nПример: пока без уровня"
        ),
        "default": "пока без уровня",
        "per_city": True,
    },
    "quiz_choose_sessions_button": {
        "type": "text", "group": "event", "label": "🧭 Тест: кнопка «Выбрать сессии»",
        "prompt": (
            "Подпись кнопки перехода к записи на сессии.\n\nПример: 📅 Выбрать сессии"
        ),
        "default": "📅 Выбрать сессии",
        "per_city": True,
    },
    "quiz_my_result_button": {
        "type": "text", "group": "event", "label": "🧭 Тест: кнопка «Мой результат»",
        "prompt": (
            "Подпись кнопки.\n\nПример: 📊 Мой результат"
        ),
        "default": "📊 Мой результат",
        "per_city": True,
    },
    "quiz_retake_button": {
        "type": "text", "group": "event", "label": "🧭 Тест: кнопка «Пройти заново»",
        "prompt": (
            "Подпись кнопки.\n\nПример: 🔁 Пройти заново"
        ),
        "default": "🔁 Пройти заново",
        "per_city": True,
    },
    "quiz_disabled_text": {
        "type": "text", "group": "event", "label": "🧭 Тест: тест выключен",
        "prompt": (
            "Что видит делегат, если тест выключен.\n\nПример: Тест сейчас недоступен."
        ),
        "default": "Тест сейчас недоступен.",
        "per_city": True,
    },
    "quiz_not_approved_text": {
        "type": "text", "group": "event", "label": "🧭 Тест: заявка не одобрена",
        "prompt": (
            "Что видит делегат, чья заявка ещё не одобрена.\n\nПример: Тест откроется, когда твою заявку одобрят."
        ),
        "default": "Тест откроется, когда твою заявку одобрят.",
        "per_city": True,
    },
    "quiz_no_result_text": {
        "type": "text", "group": "event", "label": "🧭 Тест: нет результата",
        "prompt": (
            "Что видит делегат, который не проходил тест.\n\nПример: Ты ещё не проходил тест."
        ),
        "default": "Ты ещё не проходил тест.",
        "per_city": True,
    },
    "quiz_points_max": {
        "type": "int", "group": "event", "label": "🧭 Тест: максимум баллов за вариант",
        "prompt": (
            "Сколько баллов максимум можно дать варианту ответа в тесте: кнопки баллов "
            "идут от 0 до этого числа.\n\nЧислом от 1 до 10, например: 5"
        ),
        "default": 5, "min": 1, "max": 10,
        # 10.10: у каждого города свой тест — и своё число; экран теста открыт менеджеру города,
        # общее значение он менял бы и чужим городам.
        "per_city": True,
    },
    # Quick 260906-8uq (FAQ-01..06): экран «❓ Частые вопросы» показывается делегату ПЕРЕД
    # формой «Задать вопрос» — три текста рядом с двумя выше (та же группа «event», тот же
    # смысловой сосед).
    "faq_intro_text": {
        "type": "text", "group": "event", "label": "❓ Частые вопросы: вступление",
        "prompt": (
            "Текст над списком вопросов на экране «❓ Частые вопросы». Поддерживается HTML."
        ),
        "default": "Собрали ответы на частые вопросы — может, твой уже здесь:",
        "per_city": True,
    },
    "faq_empty_text": {
        "type": "text", "group": "event", "label": "❓ Частые вопросы: пока пусто",
        "prompt": (
            "Что видит делегат по кнопке «❓ Частые вопросы» и на экране «Задать вопрос», "
            "пока в FAQ нет ни одного включённого пункта. Поддерживается HTML."
        ),
        "default": "Пока здесь пусто. Напиши свой вопрос — ответим и добавим сюда.",
        "per_city": True,
    },
    "faq_ask_button_text": {
        "type": "text", "group": "event", "label": "❓ Частые вопросы: подпись кнопки «Спросить менеджера»",
        "prompt": (
            "Подпись кнопки под списком FAQ (и на пустом экране FAQ), которая открывает форму "
            "«Задать вопрос» — обычный текст кнопки, разметка не поддерживается."
        ),
        "default": "Не нашёл ответ — спросить менеджера",
        "per_city": True,
    },
    "poll_intro_text": {
        "type": "text", "group": "event", "label": "📊 Опрос: сообщение перед опросом",
        "prompt": (
            "Текст, который делегат получает ПЕРЕД каждым опросом из раздела «📊 Опросы» "
            "(например: «Помоги нам — ответь на короткий опрос 👇»). Поддерживается HTML."
            "\n\nОставьте пустым — бот пришлёт только сам опрос, без вступления."
        ),
        "default": "",
    },
    # Подсказка менеджеру (не делегату — отсюда `admin` в ключе: он не попадает в корпус
    # перевода делегата) — где смотреть итоги: мастер опроса, отчёт об отправке, карточки.
    "poll_results_admin_hint_text": {
        "type": "text", "group": "event", "label": "📊 Опрос: где смотреть итоги (для менеджера)",
        "prompt": (
            "Строка, которую менеджер видит в мастере опроса, в отчёте об отправке и в карточке "
            "опроса — где смотреть итоги. Обычный текст, например: «Итоги: в боте → 📊 Опросы "
            "и на дашборде (🎪 Статистика форума → «Опросы»)»."
            "\n\nОставьте пустым — строка не показывается."
        ),
        "default": "Итоги: в боте → 📊 Опросы и на дашборде (🎪 Статистика форума → «Опросы»)",
    },
    "event_type": {
        "type": "enum", "group": "event", "label": "🎭 Тип события",
        # Phase 28 (28-10, SU-11): четвёртый вариант "skillup" — применяет ВЕСЬ пресет
        # «СкиллАп» (reg_presets.apply_reg_preset), не только модули оплаты/согласий, как
        # forum/conference. Подтверждение — свой текст skillup_preset_confirm_text
        # (dangerous_confirm_key в domain/settings/ops.py различает направление по next_value).
        "options": ["forum", "conference", "custom", "skillup"],
        # UAT 07.09 (T-d6t, деривация плана — грепом планировщика этот ключ был пропущен, но
        # правило то же): Mini App рисует эти 4 варианта чипами (settingSpec: ≤4 -> choice-chips)
        # — без подписи показывала бы код. Ввод текстом в боте (prompt ниже) отдельная, более
        # старая, проблема этого ключа — не трогаем в рамках этого фикса.
        "option_labels": {
            "forum": "Форум", "conference": "Конференция", "custom": "Вручную",
            "skillup": "Форум СкиллАп",
        },
        "prompt": (
            "Какое у вас событие?\n"
            "Форум, Конференция — бот сам включит нужные модули\n"
            "Вручную — модули настраиваю сам\n"
            "Форум СкиллАп — включит всю анкету направления и скоринг пресетом «🎓 Форум "
            "СкиллАп»\n\n"
            "Для форума и конференции бот сам включит/выключит модули оплаты и согласий — "
            "потом можно поправить кнопками выше."
        ),
        # 10.10: пусто и раньше вело себя как форум (все читатели сравнивают с "conference"/
        # "skillup"); дефолт делает это видимым — «Сейчас: Форум (по умолчанию)». Мастер первой
        # настройки шаг типа по дефолту не засчитывает (accept_default=False) — спросит, как раньше.
        "default": "forum",
    },
    # Photo/file entries rendered on the event sub-screen (handlers/admin.py PHOTO_FIELDS/
    # FILE_FIELDS). Registry key is the derived-key PREFIX, not the actual bot_settings row
    # (f"{prefix}_photo_file_id" / f"{prefix}_doc_file_id") — the upload-flow and lookup
    # mechanics stay special-cased outside the registry (D-10). Metadata only here.
    "program": {
        "type": "photo", "group": "event", "label": "📅 Программа",
        "prompt": (
            "Отправьте фото программы (можно с подписью) — оно появится делегату по кнопке "
            "«📅 Программа форума»."
        ),
        "default": None,
    },
    # D-29 (FORUM-CHECKIN.md, «Решения владельца 24.09»): что показывать делегату по кнопке
    # «📅 Программа» в Mini App — таблица сессий бота или то же фото, что в чате. per_city
    # (у городов разная готовность программы к моменту запуска приложения), но НЕ photo/file —
    # это выбор ВИДА экрана, а не сам медиа-файл (`tests/test_settings_percity_resolver.py::
    # test_no_per_city_key_is_photo_or_file_type` запрещает per_city на photo/file типах, само
    # фото читается сырым composite-ключом в `services/forum/program.py`, D-10, мимо этого резолвера).
    # `default` здесь — статичный запасной вариант ТОЛЬКО для реестра/веб-редактора настроек;
    # реальный резолвер (`services.forum.program.resolve_program_view`) отличает «не задано вовсе» от
    # «задано» по сырому значению и достраивает дефолт по наличию сессий (таблица, если они
    # заведены, иначе фото) — статичный "table" здесь этого решения не переопределяет.
    "program_miniapp_view": {
        "type": "enum", "group": "event", "label": "🗓 Программа в приложении",
        "options": ["table", "photo"],
        "option_labels": {"table": "🗓 Таблица сессий", "photo": "🖼 Фото"},
        "prompt": None, "default": "table",
        "per_city": True,
    },
    "speakers": {
        "type": "photo", "group": "event", "label": "🗣 Спикеры",
        "prompt": (
            "Отправьте одно фото со всеми спикерами (можно с подписью) — оно появится "
            "делегату по кнопке «🗣 Спикеры»."
        ),
        "default": None,
    },
    "start": {
        "type": "photo", "group": "event", "label": "💬 Фото приветствия",
        "prompt": (
            "Отправьте фото для приветственного сообщения — оно уйдёт вместе с текстом "
            "«💬 Приветствие» при первом /start."
        ),
        "default": None,
    },
    "venue": {
        "type": "photo", "group": "event", "label": "🏢 Площадка",
        "prompt": (
            "Отправьте фото площадки (можно с подписью) — оно появится вместе с адресом в "
            "разделе «Информация о форуме»."
        ),
        "default": None,
    },
    "reg_bonus": {
        "type": "file", "group": "event", "label": "🎁 Бонус за регистрацию",
        "prompt": (
            "Отправьте файл или фото бонуса (можно с подписью) — бот пришлёт его делегату "
            "сразу после отправки анкеты, пока включён тумблер «🎁 Бонус за регистрацию»."
        ),
        "default": None,
    },
    "checklist": {
        "type": "file", "group": "event", "label": "📋 Чек-лист",
        "prompt": (
            "Пришлите PDF или документ. Делегат получит его после одобрения и после краткой "
            "анкеты, если заявка уже одобрена. Пусто — файл не уйдёт."
        ),
        "default": None,
    },

    # ── REG-01/REG-03 (06-02): "reg" group ("📝 Регистрация") ──────────────────────────
    # Labels/prompts copied byte-for-byte from the pre-migration literal SETTINGS_FIELDS
    # tuples (handlers/admin.py). pending_reminder_interval's default is pinned to 1800 to
    # match services/comms/reminders.py::DEFAULT_INTERVAL (T-06-07, proven byte-for-byte by
    # test_parse_equivalence_int).
    "source_options": {
        "type": "list", "group": "reg", "label": "📢 Источники",
        "prompt": (
            "Варианты ответа на вопрос «Откуда узнал(-а) о нас» — каждый с новой строки.\n\n"
            "Пусто = стандартный список («Соцсети АЙСЕК», «Университетские каналы» и т.п.)."
        ),
        "default": None,
        "per_city": True,
    },
    "reg_complete_text": {
        "type": "text", "group": "reg", "label": "✅ После регистрации",
        "prompt": (
            "Текст, который участник увидит СРАЗУ после отправки анкеты (например "
            "«Поздравляем, заявка принята! Рассмотрим за 2-3 дня»). Поддерживается HTML."
        ),
        "default": (
            "Поздравляем, твоя заявка принята!\n\n"
            "Мы рассмотрим её в течение 2-3 дней и напишем сюда. "
            "Следи за обновлениями, впереди много интересного.\n\n"
            "Если у тебя возникнут вопросы — не стесняйся задавать их нам!"
        ),
        "per_city": True,
    },
    # Канал после новой заявки. Группа "apps": и бот («📋 Заявки»), и веб кладут
    # ключи на экран заявок, рядом с текстом «сразу после анкеты».
    "reg_channel_enabled": {
        "type": "enum", "group": "apps", "label": "📣 Канал после заявки",
        "options": ["off", "on"],
        "prompt": (
            "Кнопка публичного Telegram-канала сразу после новой заявки. "
            "Выключено — кнопки нет. Правка и отказ её не показывают."
        ),
        "default": "off",
        "per_city": True,
    },
    "reg_channel_label": {
        "type": "text", "group": "apps", "label": "📣 Канал: подпись кнопки",
        "prompt": (
            "Текст на кнопке канала после новой заявки. Не длиннее 64 символов. "
            "Например: «Наш канал»."
        ),
        "default": "Наш канал",
        "per_city": True,
    },
    "reg_channel_url": {
        "type": "text", "group": "apps", "label": "📣 Канал: ссылка",
        "format": "tg_public_channel",
        "prompt": (
            "Публичная ссылка на Telegram-канал, например "
            "https://t.me/futurewave_career. Приглашения t.me/+… и другие сайты "
            "не подходят. Пустое поле и «нет» стирают только эту запись. "
            "У города пустая запись не выключает кнопку: если общий канал включён, "
            "город снова показывает общую ссылку. Чтобы кнопки не было у города, "
            "поставьте «Канал после заявки» в «Выключено» для этого города. "
            "«-» сбрасывает поле."
        ),
        "default": "",
        "per_city": True,
    },
    # Город может задать свой основной текст. Тексты вечеринки и автоприёма тоже
    # городские: пустое поле города значит общий текст этого трека.
    "approve_text": {
        "type": "text", "group": "reg", "label": "🎉 После одобрения",
        "prompt": (
            "Отдельный текст, который участник увидит, когда менеджер ОДОБРИТ заявку. "
            "Поддерживается HTML."
        ),
        "default": "Твоя заявка одобрена! Добро пожаловать 🎉",
        "per_city": True,
    },
    "checklist_text": {
        "type": "text", "group": "reg", "label": "📋 Текст чек-листа",
        "prompt": (
            "Обычный текст. Делегат получит его после одобрения и после краткой анкеты, "
            "если заявка уже одобрена. Пусто — этот текст не уйдёт. "
            "Файл кладётся отдельно, кнопкой «📋 Чек-лист» в разделе события."
        ),
        "default": None,
    },
    "reject_text": {
        "type": "text", "group": "reg", "label": "🚫 При отклонении",
        "prompt": (
            "Текст, который участник увидит, когда менеджер ОТКЛОНИТ заявку (перед "
            "указанной менеджером причиной). Оставьте пустым — стандартный «К сожалению, "
            "твоя заявка отклонена.»"
        ),
        "default": "К сожалению, твоя заявка отклонена.",
        "per_city": True,
    },
    # Phase 31 (31-03, D-18): текст «заявку пересмотрят» — делегат видит его, когда менеджер
    # вернул заявку из журнала автоотказов на обычную модерацию (план 31-08+). Рядом с
    # reject_text — обе ветки одного смыслового блока «делегат узнаёт, что решил менеджер по
    # заявке». Реестр НЕ заводит второго ключа с причиной отказа (D-21) — тексты сработавших
    # правил просто добавляются к существующему reject_text, отдельного места под них нет и
    # не будет.
    "reject_rules_return_text": {
        "type": "text", "group": "reg", "label": "🔄 При возврате заявки на пересмотр",
        "prompt": (
            "Текст, который делегат увидит, когда менеджер вернул его заявку из журнала "
            "автоотказов на обычную модерацию (правила автоотказа больше не мешают — решение "
            "принимает человек). Оставьте пустым — стандартный текст."
        ),
        "default": "Твою заявку вернули на обычную модерацию — её посмотрит менеджер.",
        "per_city": True,
    },
    # Phase 17.1 (17.1-01): гейт «заявка ещё на модерации» — сосед reject_text выше уже был
    # ключом, а pending-ветка того же `_gate_decision` оставалась литералом в
    # handlers/user_actions.py::ensure_registered. Здесь `default` непустой (в отличие от
    # reject_text с default=None + `or "..."` в коде): консьюмер читает через
    # get_setting_typed, идиома 16-01.
    "pending_gate_text": {
        "type": "text", "group": "reg", "label": "⏳ Заявка на рассмотрении",
        "prompt": (
            "Что видит участник, который уже подал заявку, но её ещё не одобрили, когда "
            "жмёт любую кнопку меню. Поддерживается HTML."
        ),
        "default": "⏳ Твоя заявка на рассмотрении. Доступ откроется после одобрения.",
        "per_city": True,
    },
    "waitlist_delegate_text": {
        "type": "text", "group": "reg", "label": "📋 Текст: лист ожидания",
        "prompt": (
            "Что видит участник, которого положили в лист ожидания, а не отклонили. "
            "Это не отказ: место может освободиться. Поддерживается HTML."
        ),
        "default": "Ты в листе ожидания. Мы напишем, если освободится место.",
    },
    "waitlist_heading_text": {
        "type": "text", "group": "reg", "label": "📋 Заголовок: лист ожидания",
        "prompt": "Короткий заголовок экрана для участника в листе ожидания.",
        "default": "Лист ожидания", "per_city": True,
    },
    "interview_reminder_text": {
        "type": "text", "group": "reg", "label": "🗓 Напоминание об интервью",
        "prompt": (
            "Текст за 2 часа до интервью. {when} — дата и время. Поддерживается HTML.\n\n"
            "Пример: Напоминание: интервью {when}. До встречи."
        ),
        "default": "Напоминание: интервью {when}. До встречи.",
    },
    "interview_booked_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "🗓 Текст: записан на интервью",
        "prompt": "Что видит участник после записи. {when} — дата и время.",
        "default": "Ты записан на интервью {when}.",
    },
    "interview_moved_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "🗓 Текст: интервью перенесено",
        "prompt": "Что видит участник после переноса. {when} — новое время.",
        "default": "Интервью перенесено на {when}.",
    },
    "interview_full_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "🗓 Текст: время интервью занято",
        "prompt": "Что видит участник, если на это время мест больше нет.",
        "default": "Это время уже занято.",
    },
    "interview_closed_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "🗓 Текст: запись на интервью закрыта",
        "prompt": "Что видит участник, когда окно записи уже закончилось.",
        "default": "Запись закрыта.",
    },
    "interview_reschedule_spent_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "🗓 Текст: перенос интервью уже использован",
        "prompt": "Что видит участник, если перенести время ещё раз уже нельзя.",
        "default": "Перенести можно было один раз.",
    },
    "interview_slot_cancelled_text": {
        "type": "text", "group": "reg", "label": "🗓 Текст: время интервью отменили",
        "prompt": (
            "Что уходит записанным, когда менеджер удалил это время. "
            "{when} — дата и время. Поддерживается HTML."
        ),
        "default": (
            "Время интервью {when} отменили. Выбери другое, если запись ещё открыта."
        ),
    },
    "consent_broadcast_thanks_text": {
        "type": "text", "group": "reg", "label": "📸 Ответ на кнопку согласия",
        "prompt": "Что видит участник, когда нажал кнопку согласия в рассылке.",
        "default": "Принято. Спасибо.",
    },
    "consent_broadcast_stale_text": {
        "type": "text", "group": "reg", "label": "📸 Кнопка согласия устарела",
        "prompt": "Что видит участник, если кнопка согласия в письме уже не действует.",
        "default": "Эта кнопка больше не действует.",
    },
    "pending_reminder_interval": {
        "type": "int", "group": "reg", "label": "🕒 Как часто присылать сводку о заявках",
        "min": 1,
        "prompt": (
            "Как часто бот присылает менеджерам сводку «Заявок в ожидании: N» (режим "
            "«🕒 Сводкой по таймеру»).\n\nЧисло секунд — выберите из примеров:\n900 — раз в 15 минут\n"
            "1800 — раз в 30 минут (по умолчанию)\n3600 — раз в час\n10800 — раз в 3 часа\n\n"
            "Меняется сразу, перезапуск не нужен."
        ),
        "default": 1800,
    },
    # Quick 260819 (schema-completeness): «догонялка» брошенных анкет (services/scheduler.py::
    # nudge_incomplete_registrations). Дефолты = прежние литералы в коде (120 минут /
    # DEFAULT_NUDGE_TEXT); читаются джобой при КАЖДОМ прогоне — правка применяется без
    # перезапуска. Тумблер nudge_enabled — в "toggles" ниже; интервал сканирования — в "system".
    "nudge_after_minutes": {
        "type": "int", "group": "reg", "label": "⏰ Догонялка: через сколько минут",
        "prompt": (
            "Сколько минут молчания участника ждать, прежде чем напомнить ему о незавершённой "
            "анкете (одно напоминание на человека).\n\nВ МИНУТАХ. Примеры:\n"
            "120 = 2 часа (по умолчанию)\n60 = 1 час\n1440 = сутки"
        ),
        "default": 120,
        "per_city": True,
    },
    # Quick 260820-rms: окно, в котором бот считает вернувшегося человека тем же самым, кто
    # бросил анкету — и подставляет его прежний город/трек молча, без вопроса. Строка
    # reg_started не истекает сама (её читают «Незавершённые» и догонялка), поэтому без окна
    # делегат, вернувшийся через две недели, навсегда оставался приписан к городу, выбранному
    # в тот раз, и экран выбора города ему больше не показывался.
    "reg_resume_ttl_hours": {
        "type": "int", "group": "reg", "label": "⏳ Продолжить анкету: сколько часов помнить",
        "prompt": (
            "Человек начал анкету, бросил и вернулся. Сколько часов бот молча продолжает с "
            "его прежним городом и форматом участия, а не спрашивает заново.\n\n"
            "В ЧАСАХ. Примеры:\n24 = сутки (по умолчанию)\n2 = только в рамках вечера\n"
            "720 = месяц\n\nПозже этого срока бот спросит город заново — прежние ответы "
            "никуда не денутся."
        ),
        "default": 24,
    },
    "nudge_text": {
        "type": "text", "group": "reg", "label": "⏰ Догонялка: текст напоминания",
        "prompt": (
            "Текст, который получит человек, начавший регистрацию и бросивший её.\n\n"
            "Пример:\n👋 Ты начал(а) регистрацию, но не закончил(а). Осталось вопросов: "
            "{remaining} — нажми кнопку ниже, это пара минут.\n\n"
            "Можно вставить {remaining} — бот подставит, сколько вопросов осталось этому "
            "делегату."
        ),
        "default": (
            "👋 Ты начал(а) регистрацию, но не закончил(а). "
            "Нажми кнопку ниже или отправь /start — это займёт пару минут."
        ),
        "per_city": True,
        "rare": True,
    },
    # Phase 28 (28-09, SU-09, T-28-09-04): человеческое слово вместо числа в {remaining},
    # когда черновик не прочитался или остаток посчитать не удалось — делегат не должен
    # получить сообщение с фигурными скобками ни при каком сбое. Группа "apps" (не "reg") —
    # рядом с прочими текстами гейта «Заявки», физически тот же приём, что у nudge_text выше
    # (_APPS_FIELD_ORDER, не смена схемы-группы физического места).
    "nudge_remaining_fallback_text": {
        "type": "text", "group": "apps", "label": "⏰ Догонялка: слово вместо числа при сбое",
        "prompt": (
            "Когда бот не может посчитать, сколько вопросов осталось конкретному делегату "
            "(черновик анкеты не найден), в текст догонялки вместо числа подставится это "
            "слово.\n\nПример: несколько"
        ),
        "default": "несколько",
        "per_city": True,
    },
    "city_options": {
        "type": "list", "group": "reg", "label": "🏙 Города (варианты)",
        "prompt": (
            "Варианты ответа на вопрос анкеты «Из какого ты города?». Этот список не влияет на выбор города форума.\n\n"
            "При замене всего списка в чате отправьте по одному городу на строке. В приложении нажимайте Enter после каждого города.\n\nМосква\nСанкт-Петербург\nКазань"
        ),
        "default": None,
        "per_city": True,
    },
    "study_field_options": {
        "type": "list", "group": "reg", "label": "🎯 Направления обучения (варианты)",
        "prompt": (
            "Варианты-кнопки для вопроса «Направление обучения». Каждый — на отдельной "
            "строке.\n\nПусто = стандартный список."
        ),
        "default": None,
        "per_city": True,
    },
    "goal_options": {
        "type": "list", "group": "reg", "label": "🎯 Цель участия (варианты)",
        "prompt": (
            "Варианты для вопроса «Цель участия» — участник сможет выбрать несколько. "
            "Каждый — на отдельной строке.\n\nПусто = стандартный список."
        ),
        "default": None,
        "per_city": True,
    },
    "formats_options": {
        "type": "list", "group": "reg", "label": "📋 Форматы форума (варианты)",
        "prompt": (
            "Варианты для вопроса «Форматы форума» — выбор нескольких. Каждый — на "
            "отдельной строке.\n\nПусто = стандартный список."
        ),
        "default": None,
        "per_city": True,
    },
    "university_options": {
        "type": "list", "group": "reg", "label": "🏫 Список ВУЗов",
        "prompt": (
            "ВУЗы-кнопки для режима «выбор из базы». Каждый ВУЗ — на отдельной строке.\n\n"
            "Кнопка «Другое» добавится сама. Пусто = свободный ввод: делегат напишет вуз сам."
        ),
        "default": None,
        "per_city": True,
    },
    # Phase 28 (28-01, SU-01/SU-08, СкиллАп 5, R-A3 CONTEXT): четыре редактируемых списка
    # вариантов — менеджер правит стек/опыт/готовность/статусы образования кнопками, без
    # разработчика (D-01). Пусто = стандартный список, byte-for-byte (D-06).
    "stack_options": {
        "type": "list", "group": "reg", "label": "🧰 Стек (варианты)",
        "prompt": (
            "Варианты-кнопки для вопроса «Стек» — каждый на отдельной строке. Например:\n"
            "Python\n"
            "Figma\n\n"
            "Пусто = стандартный список."
        ),
        "default": None,
        "per_city": True,
    },
    "experience_options": {
        "type": "list", "group": "reg", "label": "💼 Опыт (варианты)",
        "prompt": (
            "Варианты-кнопки для вопроса «Опыт» — каждый на отдельной строке. Например:\n"
            "Нет опыта\n"
            "Стажировка\n\n"
            "Пусто = стандартный список."
        ),
        "default": None,
        "per_city": True,
    },
    "readiness_options": {
        "type": "list", "group": "reg", "label": "🚀 Готовность (варианты)",
        "prompt": (
            "Варианты-кнопки для вопроса «Готовность» — каждый на отдельной строке. Например:\n"
            "Готов(а) сейчас\n"
            "Через 3–6 месяцев\n\n"
            "Пусто = стандартный список."
        ),
        "default": None,
        "per_city": True,
    },
    "education_status_options": {
        "type": "list", "group": "reg", "label": "🎓 Статусы образования (варианты)",
        "prompt": (
            "Варианты-кнопки для вопроса «Образование» — каждый на отдельной строке. "
            "Например:\n"
            "Да, бакалавриат\n"
            "Нет, уже закончил(а)\n\n"
            "Пусто = стандартный список."
        ),
        "default": None,
        "per_city": True,
    },
    # Phase 28 (28-01, SU-03, R-A3 CONTEXT): множество статусов, при которых `course`/
    # `university`/`specialty`/`study_field` считаются условными по «учится» — пусто = прежнее
    # правило `startswith("Да")` байт-в-байт (D-06, reg_engine.is_studying).
    "edu_studying_statuses": {
        "type": "list", "group": "reg", "label": "🎓 Кто считается учащимся",
        "prompt": (
            "Статусы образования (из списка выше), при которых человек считается учащимся — "
            "каждый на отдельной строке. Пусто = как раньше (все статусы, начинающиеся с «Да»)."
        ),
        "default": None,
        "per_city": True,
    },
    # Phase 28 (28-01, SU-08, СкиллАп 5): пояснение под заголовком экрана кейс-чемпионата
    # (Body-роль, не Label) — per_city, как остальные тексты, обращённые к делегату.
    "reg_case_optin_description_text": {
        "type": "text", "group": "reg", "label": "🏆 Кейс-чемпионат: пояснение",
        "prompt": "Текст-пояснение под вопросом «Участвуешь в кейс-чемпионате?».",
        "default": (
            "Финал — очно на мероприятии, командами по 3–4 человека. Опыт не нужен, важно "
            "желание пробовать."
        ),
        "per_city": True,
    },
    # Phase 28 (28-03, SU-02, A-06 CONTEXT): один ключ на мультивыбор с лимитом — int, пусто/0
    # = без лимита (D-06 «дефолт не меняем», пресет «СкиллАп» — план 28-11 — впишет числа
    # stack→5/goal→2, здесь остаётся прежнее поведение для YL/РилТолка). Не `per_city`
    # (28-UI-SPEC.md таблица новых ключей): менеджер задаёт число одно на все города.
    "reg_multi_max_goal": {
        "type": "int", "group": "reg", "label": "🎯 Максимум вариантов: Цель участия",
        "prompt": (
            "Сколько вариантов может отметить делегат. Например: 2. Оставьте пустым — "
            "без ограничения."
        ),
        "default": None,
    },
    "reg_multi_max_stack": {
        "type": "int", "group": "reg", "label": "🧰 Максимум вариантов: Стек",
        "prompt": (
            "Сколько вариантов может отметить делегат. Например: 5. Оставьте пустым — "
            "без ограничения."
        ),
        "default": None,
    },
    # Phase 30 (30-04, A2-05, T-30-10): максимум блоков `repeatable` — В ОТЛИЧИЕ от
    # `reg_multi_max_*` выше дефолт ОБЯЗАН быть конкретным числом, не `None` («без
    # ограничения» на JSON-список делегата — DoS, не просто визуал). Ключ назван по
    # `reg_repeatable_max_{step_key}` (`reg_engine.repeatable_max`) — второй repeatable-шаг
    # будущей фазы заведёт себе такой же ключ по этому же шаблону имени.
    "reg_repeatable_max_mini_portfolio": {
        "type": "int", "group": "reg", "label": "➕ Максимум блоков: Портфолио",
        "prompt": (
            "Сколько блоков «Название + описание» может добавить делегат. Например: 5."
        ),
        "default": 5,
    },
    # Phase 28 (28-03, SU-02): тексты лимита мультивыбора — подстановка ТОЛЬКО `.replace`
    # (`{max}`/`{selected}`), не `.format` (текст менеджера может содержать посторонние
    # фигурные скобки, T-073-03-05). Подсказка формата и счётчик — per_city: город шага
    # уже есть в `step_spec`. Ошибка превышения остаётся общей: чат и правка черновика
    # читают её без этого города.
    "reg_multi_limit_hint_text": {
        "type": "text", "group": "reg", "label": "📝 Мультивыбор: подсказка лимита",
        "prompt": (
            "Подсказка под подписью поля с лимитом выбора. Подставляется {max} — например "
            "«Можно выбрать до {max}.»"
        ),
        "default": "Можно выбрать до {max}.",
        "per_city": True,
    },
    # Приёмка 17.09 (находка 3): подсказка «сколько нужно выбрать» ДО первого тапа —
    # `reg_engine.multi_requirement_hint`, одна и та же строка в приложении (дописана в
    # `spec.help`) и в чате (дописана к тексту вопроса). Два ключа, не один с условной
    # частью — менеджер редактирует каждую формулировку отдельно (за/без лимита звучат
    # по-разному по-русски, склеивать `.replace` было бы хрупко).
    "reg_multi_min_hint_text": {
        "type": "text", "group": "reg", "label": "📝 Мультивыбор: нужен минимум (без лимита)",
        "prompt": (
            "Подсказка до выбора на обязательном мультивыборе БЕЗ настроенного максимума — "
            "например «Отметь хотя бы один вариант.»"
        ),
        "default": "Отметь хотя бы один вариант.",
        "per_city": True,
    },
    "reg_multi_min_max_hint_text": {
        "type": "text", "group": "reg", "label": "📝 Мультивыбор: нужно от — до (с лимитом)",
        "prompt": (
            "Подсказка до выбора на обязательном мультивыборе С настроенным максимумом — "
            "заменяет отдельную подсказку лимита. Подставляются {min} и {max} — например "
            "«Выбери от {min} до {max}.»"
        ),
        "default": "Выбери от {min} до {max}.",
        "per_city": True,
    },
    "reg_form_multi_pick_min_text": {
        "type": "text", "group": "reg_prompts", "label": "👉 «Выбери минимум» (выбор нескольких)",
        "prompt": (
            "Текст неактивной кнопки «Дальше» в приложении, пока в вопросе с выбором "
            "нескольких вариантов не набран минимум. Вместо {min} бот подставит минимум. "
            "Например: «Выбери минимум {min}»."
        ),
        "default": "Выбери минимум {min}",
        "per_city": True,
    },
    "reg_multi_limit_counter_text": {
        "type": "text", "group": "reg", "label": "📝 Мультивыбор: счётчик выбранного",
        "prompt": (
            "Текст счётчика над чекбоксами в приложении. Подставляются {selected} и {max} — "
            "например «Выбрано {selected} из {max}»"
        ),
        "default": "Выбрано {selected} из {max}",
        "per_city": True,
    },
    "reg_multi_limit_error_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📝 Мультивыбор: ошибка превышения лимита",
        "prompt": (
            "Текст при попытке выбрать больше, чем разрешено. Подставляется {max} — "
            "например «Можно выбрать не больше {max} вариантов.»"
        ),
        "default": "Можно выбрать не больше {max} вариантов.",
    },
    # Phase 28 (28-04, SU-04, СкиллАп 5, D-01/D-02/D-04): развилка резюме — вайтлист доменов
    # ссылки + подписи трёх кнопок R1 + маркеры/ошибка формата R2b + «Пропустить» второго
    # мини-подшага. Дефолты дословно из Copywriting Contract 28-UI-SPEC.md. Подписи
    # четырёх кнопок — per_city: шаг анкеты и чат читают их через
    # resume_fork_options(event_city). Вопрос ветки «текстом» и ошибка формата
    # ссылки остаются общими.
    "reg_resume_link_whitelist": {
        "type": "list", "group": "reg", "label": "🔗 Проверенные сайты для ссылки на резюме",
        "prompt": (
            "Домены, которые считаются проверенными (hh.ru, github.com и т.п.) — каждый на "
            "отдельной строке, без http://. Ссылки на другие сайты тоже принимаются, просто "
            "без пометки «проверено». Пусто = стандартный список."
        ),
        "default": None,
    },
    "reg_resume_fork_file_label": {
        "type": "text", "group": "reg", "label": "📎 Развилка резюме: кнопка «Файл»",
        "prompt": "Подпись первой кнопки на экране «Как пришлёте резюме?».",
        "default": "📎 Загрузить файл",
        "per_city": True,
    },
    "reg_resume_fork_link_label": {
        "type": "text", "group": "reg", "label": "🔗 Развилка резюме: кнопка «Ссылка»",
        "prompt": "Подпись второй кнопки на экране «Как пришлёте резюме?».",
        "default": "🔗 Дать ссылку",
        "per_city": True,
    },
    # Владелец 17.09: четвёртый вариант развилки — свободный текст об опыте вместо файла/ссылки.
    "reg_resume_fork_text_label": {
        "type": "text", "group": "reg", "label": "✍️ Развилка резюме: кнопка «Текстом»",
        "prompt": "Подпись третьей кнопки на экране «Как пришлёте резюме?».",
        "default": "✍️ Написать текстом",
        "per_city": True,
    },
    "reg_resume_fork_text_prompt_text": {
        "type": "text", "group": "reg", "label": "✍️ Развилка резюме: вопрос «Опиши опыт текстом»",
        "prompt": "Текст вопроса, который делегат видит после тапа по кнопке «Написать текстом».",
        "default": (
            "Опиши свой опыт текстом: где работаешь или учишься, какие проекты, стажировки "
            "или волонтёрство есть, какие задачи решал(а) и каких результатов добился(ась) — "
            "коротко."
        ),
    },
    "reg_resume_fork_text_invalid_text": {
        "type": "text", "group": "reg", "label": "✍️ Развилка резюме: ошибка «пришли текстом»",
        "prompt": "Текст, если на ветке «Написать текстом» делегат прислал не текст (стикер/фото/файл).",
        "default": "Опиши опыт текстом ответом в чате.",
        "per_city": True,
    },
    "reg_resume_fork_none_label": {
        "type": "text", "group": "reg", "label": "🙅 Развилка резюме: кнопка «Нет резюме»",
        "prompt": "Подпись четвёртой кнопки на экране «Как пришлёте резюме?».",
        "default": "🙅 У меня нет резюме",
        "per_city": True,
    },
    "reg_resume_mini_only_notice_text": {
        "type": "text", "group": "reg", "per_city": True,
        "label": "🖨 Режим «Только мини-анкета»: напоминание про резюме",
        "prompt": (
            "Показывается в режиме резюме «Без резюме — только мини-анкета», перед первым "
            "вопросом мини-анкеты (проекты). Пустое значение — не показывать."
        ),
        "default": "Просим иметь резюме с собой на мероприятии в распечатанном виде.",
    },
    "reg_resume_link_whitelist_hint_text": {
        "type": "text", "group": "reg", "label": "🔗 Ссылка на резюме: маркер «сайт проверенный»",
        "prompt": (
            "Подсказка под полем ссылки, когда домен есть в списке проверенных. "
            "Подставляется {domain}."
        ),
        "default": "{domain} — сайт из списка проверенных",
        "per_city": True,
    },
    "reg_resume_link_other_hint_text": {
        "type": "text", "group": "reg", "label": "🔗 Ссылка на резюме: маркер «другой сайт»",
        "prompt": "Подсказка под полем ссылки, когда домен не из списка проверенных.",
        "default": "Личный сайт — тоже подойдёт",
        "per_city": True,
    },
    "reg_resume_link_invalid_text": {
        "type": "text", "group": "reg", "label": "🔗 Ссылка на резюме: ошибка формата",
        "prompt": "Текст ошибки, если делегат прислал не ссылку целиком.",
        "default": "Пришли ссылку целиком, начиная с http:// или https://",
    },
    "reg_mini_portfolio_skip_label": {
        "type": "text", "group": "reg", "label": "🖼 Мини-профиль: кнопка «Пропустить»",
        "prompt": "Подпись кнопки-пропуска второго подшага мини-профиля (портфолио).",
        "default": "Пропустить",
        "per_city": True,
    },
    # Phase 28 (28-05, SU-04): свободный текст мимо трёх кнопок развилки резюме больше не
    # записывается молча как резюме (T-28-05-03) — делегат получает эту подсказку вместо тихой
    # записи текста способом, которого не выбирал.
    "reg_resume_fork_pick_hint_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📎 Развилка резюме: подсказка «выбери кнопкой»",
        "prompt": (
            "Текст для делегата, приславшего свободный текст вместо тапа по одной из трёх "
            "кнопок экрана «Как пришлёте резюме?»."
        ),
        "default": "Выбери способ кнопкой выше ⬆️ — в том числе если хочешь написать об опыте текстом.",
    },
    # Phase 17.1 (17.1-03, schema-completeness): ключи, которые handlers/registration.py
    # давно читал из bot_settings, но которых не было в реестре — менеджер их не видел в UI и
    # мог поменять только через разработчика. Дефолты байт-в-байт равны прежним литералам /
    # DEFAULT_CITY_FORK_TEXT (registration.py теперь берёт константу отсюда). Поведение чтения
    # не меняется: `get_setting(k) or DEFAULT` -> get_setting_typed(k) (текст: None -> дефолт;
    # «-» в админке удаляет ключ, пустую строку Telegram прислать не даёт).
    "city_fork_text": {
        "type": "text", "group": "reg", "label": "🏙 Выбор города: вопрос",
        "prompt": (
            "Экран выбора города мероприятия при /start (когда включён «🏙 Выбор города "
            "мероприятия» и городов больше одного) — текст над кнопками городов."
        ),
        "default": "Выбери город мероприятия:",
    },
    # Квик 260923-p37 (CITY-REG-CLOSE, D-01/D-05): закрытие регистрации на город по дате —
    # сразу после «🏙 Выбор города: вопрос» (тот же экран «📝 Регистрация», D-01 требует
    # соседства). Все три per_city — дата ставится «для города», как и любой другой
    # переопределяемый ключ; без выбранного города правка меняет ГЛОБАЛЬНОЕ значение
    # (закроет все города сразу — это явно написано в prompt, чтобы менеджер не удивился).
    "city_reg_close_date": {
        "type": "date_only", "group": "reg", "label": "🔒 Город: регистрация закрывается",
        "prompt": (
            "Дата закрытия регистрации на город в формате ДД.ММ.ГГГГ, например 01.10.2026.\n\n"
            "С 00:00 этого дня по Москве город пропадает из выбора при /start, а старые ссылки "
            "на него предлагают другие открытые форумы — уже зарегистрированных делегатов это "
            "не касается.\n\n"
            "Дату ставят ДЛЯ КОНКРЕТНОГО ГОРОДА через «Для города…» — без выбранного города "
            "дата закроет ВСЕ города сразу. «-» убирает дату (город снова открыт)."
        ),
        "default": None,
        "per_city": True,
    },
    "city_reg_closed_text": {
        "type": "text", "group": "reg", "label": "🔒 Город закрыт: текст",
        "prompt": (
            "Что видит человек по ссылке на закрытый (по дате или выключенный) город. "
            "Название города бот подставит сам. Под текстом бот сам добавит кнопки "
            "открытых городов, отдельно рисовать их не нужно."
        ),
        "default": "Регистрация на {city} закрыта. Можно выбрать другой город:",
        "per_city": True,
    },
    "city_reg_all_closed_text": {
        "type": "text", "group": "reg", "label": "🔒 Все города закрыты: текст",
        "prompt": (
            "Что видит человек, если открытых городов не осталось вовсе (все закрыты по дате "
            "или выключены) — кнопок под этим текстом не будет."
        ),
        "default": "Регистрация закрыта.",
        "per_city": True,
    },
    "delegation_close_date": {
        "type": "date_only", "group": "reg", "label": "🏫 Делегации: приём закрывается",
        "prompt": (
            "День, с которого новые ответы формы делегаций больше не делают человека "
            "делегатом. Формат ДД.ММ.ГГГГ, например 20.09.2026.\n\n"
            "Этот день должен быть раньше даты «🔒 Город: регистрация закрывается» того же "
            "города. С 00:00 по Москве экран делегаций пишет, что приём закрыт. Личная "
            "анкета закрывается своей датой и этой настройкой не трогается.\n\n"
            "Дату ставят для конкретного города. «-» снова открывает приём делегаций."
        ),
        "default": None,
        "per_city": True,
    },
    # Предотбор (VERIF-01/02): тексты гейта по списку отобранных. Консьюмер html.escape'ит их
    # перед отправкой (как и раньше) — поэтому НЕ в HTML_SETTINGS и без «Поддерживается HTML».
    # Пустое поле города — общий текст. Город берётся из уже разобранной ссылки /start
    # city_<код>. Без ссылки город ещё не известен, читается общее.
    "preselect_no_username_text": {
        "type": "text", "group": "reg", "label": "🎯 Предотбор: нет @username",
        "prompt": (
            "Что видит человек без @username при включённом предотборе (проверить его по "
            "списку отобранных нельзя). Обычный текст, без разметки."
        ),
        "default": (
            "Чтобы продолжить, задайте @username в настройках Telegram и снова отправьте /start."
        ),
        "per_city": True,
    },
    "preselect_fail_text": {
        "type": "text", "group": "reg", "label": "🎯 Предотбор: не прошёл",
        "prompt": (
            "Что видит человек, которого нет в списке отобранных (вкладка «🎯 Отобранные»). "
            "Ниже бот добавит ссылку из «🎯 Предотбор: ссылка», если она задана. Обычный "
            "текст, без разметки."
        ),
        "default": "Отбор не пройден.",
        "per_city": True,
    },
    "preselect_link": {
        "type": "text", "group": "reg", "label": "🎯 Предотбор: ссылка",
        "prompt": (
            "Куда отправить не прошедшего отбор — ссылка на канал/сайт (например "
            "https://t.me/aiesec_ru). Пусто — без ссылки, только текст."
        ),
        "default": None,
        "per_city": True,
    },
    # ── Phase 21 Plan 02 (FORM-SYNC-04, D-25): 30 текстов анкеты Mini App + догонялки в
    # группе «📝 Регистрация» — тексты обращены к делегату отмечены per_city (закрытый список
    # из 9 ключей, ровно совпадающий с колонкой per_city «да» в UI-SPEC § Copywriting
    # Contract). Имена — с префиксом reg_form_*/reg_resume_* (не miniapp_form_* из UI-SPEC):
    # префикс miniapp_ у КАЖДОГО ключа обязан иметь group == "miniapp"
    # (tests/test_miniapp_registry.py), а D-25 требует группу "reg" — конфликт снят именем.
    # Плейсхолдеры ({step}/{total}/{count}/{date}) подставляются потребителем ТОЛЬКО через
    # .replace — .format падает на любой фигурной скобке в тексте менеджера (Pitfall 11).
    "reg_form_cta_text": {
        "type": "text", "group": "reg", "label": "📱 Кнопка «Заполнить в приложении»",
        "prompt": (
            "Подпись кнопки под приветствием бота — появляется ОДИН раз, рядом с «Начать», и "
            "открывает анкету в приложении. Например: «📱 Заполнить в приложении»."
        ),
        "default": "📱 Заполнить в приложении",
        "per_city": True,
    },
    "reg_resume_continue_label": {
        "type": "text", "group": "reg", "label": "▶️ Кнопка «Продолжить с шага N»",
        "prompt": (
            "Кнопка на экране «есть незаконченная анкета» при /start. Подстановки {step} "
            "(номер шага) и {total} (всего шагов) подставляются автоматически."
        ),
        "default": "▶️ Продолжить с шага {step} из {total}",
        "per_city": True,
    },
    # Приёмка 10.10: все шаги пройдены — «Продолжить» ведёт на сводку, а не на шаг N из N.
    "reg_resume_review_label": {
        "type": "text", "group": "reg", "label": "▶️ Кнопка «К проверке ответов»",
        "prompt": (
            "Та же кнопка на экране «есть незаконченная анкета», когда делегат уже ответил на "
            "все вопросы и осталось только проверить ответы и отправить."
        ),
        "default": "▶️ К проверке ответов",
        "per_city": True,
    },
    "reg_resume_restart_label": {
        "type": "text", "group": "reg", "label": "🔄 Кнопка «Начать заново»",
        "prompt": "Вторая кнопка на том же экране — рядом с «Продолжить с шага N».",
        "default": "🔄 Начать заново",
        "per_city": True,
    },
    "reg_resume_restart_confirm_text": {
        "type": "text", "group": "reg", "label": "❓ Подтверждение «Начать заново»",
        "prompt": (
            "Текст подтверждения перед тем, как стереть черновик анкеты. Подстановка "
            "{count} — сколько ответов уже дано, подставляется автоматически. "
            "Поддерживается HTML."
        ),
        "default": "Пропадут уже введённые ответы ({count}). Начать анкету заново?",
        "per_city": True,
    },
    # Квик 260919-u7e (находка #3): молчание бота после рестарта посреди анкеты — FSM
    # (MemoryStorage) теряется, а живой reg_drafts остаётся. Текст-«мостик» перед тем же
    # экраном «Продолжить/Заново» (offer_resume), что и /start, когда делегат отвечает боту
    # после рестарта без единого сообщения в ответ.
    "reg_resume_after_restart_text": {
        "type": "text", "group": "reg", "label": "🔄 После рестарта бота — анкета сохранена",
        "prompt": (
            "Показывается делегату, если он написал боту (или нажал старую кнопку анкеты) "
            "после того, как бот перезапускался посреди его регистрации — прогресс не потерян, "
            "ниже сразу идёт обычный экран «Продолжить/Заново»."
        ),
        "default": "🔄 Бот перезапускался, но твоя анкета сохранена — продолжим?",
    },
    "reg_sync_from_app_text": {
        "type": "text", "group": "reg", "label": "📲 Подхватили ответы из приложения",
        "prompt": (
            "Разовая строка в чате, когда делегат вернулся в бота после правок в "
            "приложении — бот сообщает, что подхватил новые ответы. Поддерживается HTML."
        ),
        "default": "📲 Подхватил ответы, которые ты ввёл(а) в приложении.",
    },
    # Quick 260904-3vm (эстафета вместо двустороннего синхрона, решение владельца 04.09):
    # анкета в каждый момент открыта РОВНО в одном месте. Ни один из пяти ключей не per_city —
    # это тексты механики перехода между поверхностями, а не сценарий события (та же причина,
    # что у reg_form_conflict_text/reg_form_no_draft_text рядом).
    "reg_handoff_held_by_app_text": {
        "type": "text", "group": "reg", "label": "📱 Анкета сейчас в приложении",
        "prompt": (
            "Что отвечает бот, если делегат пишет текст в чат, пока анкета открыта в "
            "приложении — бот не принимает этот текст как ответ на вопрос, а показывает "
            "кнопку возврата в чат."
        ),
        "default": "📱 Анкета сейчас открыта в приложении. Продолжить здесь, в чате?",
    },
    "reg_handoff_to_bot_label": {
        "type": "text", "group": "reg", "label": "✍️ Кнопка «Продолжить в чате»",
        "prompt": "Подпись кнопки под сообщением выше — забирает анкету обратно в чат.",
        "default": "✍️ Продолжить в чате",
    },
    "reg_handoff_to_app_text": {
        "type": "text", "group": "reg", "label": "📱 Анкету забрали в приложение",
        "prompt": (
            "Уведомление делегату в чат сразу после того, как анкету открыли/забрали в "
            "приложении (кнопка «Заполнить в приложении» или «Забрать сюда»)."
        ),
        "default": (
            "📱 Анкета открыта в приложении — заполняй там. Захочешь вернуться в чат, "
            "просто напиши мне, и я предложу продолжить здесь."
        ),
    },
    "reg_handoff_resumed_text": {
        "type": "text", "group": "reg", "label": "✍️ Вернулись в чат",
        "prompt": "Разовая строка перед следующим вопросом — когда делегат забрал анкету обратно в чат.",
        "default": "✍️ Возвращаемся в чат. Вот твой вопрос:",
    },
    "reg_already_submitted_text": {
        "type": "text", "group": "reg", "label": "✅ Анкета уже отправлена",
        "prompt": (
            "Ответ бота на любой текст делегата ПОСЛЕ того, как анкета этого сезона уже "
            "подана (например, отправлена из приложения, а бот об этом ещё не знал)."
        ),
        "default": "✅ Анкета уже отправлена — мы её получили. Ответ придёт сюда, в чат.",
    },
    "menu_refreshed_text": {
        "type": "text", "group": "reg", "label": "👇 Ответ на непонятное сообщение",
        "prompt": (
            "Ответ делегату с поданной анкетой, когда бот не понял сообщение — например, он "
            "нажал кнопку старого меню после переименования. Вместе с ним бот присылает "
            "актуальное меню. Не чаще раза в 10 минут на человека."
        ),
        "default": "Не понял 🙂 Меню обновилось — выбери кнопку ниже 👇",
    },
    "reg_form_conflict_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "🔀 Уведомление о слиянии ответов",
        "prompt": (
            "Всплывающая подсказка в приложении, когда часть полей обновилась из чата "
            "бота — делегат менял анкету параллельно в двух местах."
        ),
        "default": "Ответы обновились из чата — некоторые поля мы обновили автоматически.",
    },
    "reg_form_not_set_text": {
        "type": "text", "group": "reg", "label": "➖ Надпись у незаполненного поля",
        "prompt": (
            "Что видит делегат в приложении в обзоре анкеты напротив вопроса, на который "
            "ещё нет ответа."
        ),
        "default": "Не заполнено",
        "per_city": True,
    },
    # UAT 21-12 находка 2: экран мастера показывал прогресс числом «N/M» без подписи — литерал
    # прямо в JS (нарушает D-25/«ни одного текста в JS»), и только когда включён тумблер
    # `reg_show_progress` (дефолт off — это отдельный, уже существующий переключатель
    # менеджера, не трогается). Подстановки {step}/{total} — тем же приёмом `.replace`, что
    # у reg_resume_continue_label (Pitfall 11: .format падает на «{» в тексте менеджера).
    "reg_form_progress_text": {
        "type": "text", "group": "reg", "label": "📊 Подпись прогресса анкеты",
        "prompt": (
            "Подпись над прогресс-баром мастера в приложении, когда включён тумблер «📊 "
            "Прогресс-бар анкеты». Подстановки {step} (номер шага) и {total} (всего шагов) "
            "подставляются автоматически."
        ),
        "default": "Шаг {step} из {total}",
        "per_city": True,
    },
    "reg_form_submit_cta_text": {
        "type": "text", "group": "reg", "label": "✅ Кнопка «Отправить анкету»",
        "prompt": "Кнопка на последнем шаге приложения — для НОВОЙ анкеты (первая подача).",
        "default": "✅ Отправить анкету",
        "per_city": True,
    },
    "reg_form_edit_submit_cta_text": {
        "type": "text", "group": "reg", "label": "💾 Кнопка «Отправить изменения»",
        "prompt": (
            "Кнопка на последнем шаге приложения — в режиме ПРАВКИ уже поданной анкеты."
        ),
        "default": "💾 Отправить изменения",
        "per_city": True,
    },
    "reg_form_cancel_changes_text": {
        "type": "text", "group": "reg", "label": "↩️ Кнопка «Отменить изменения»",
        "prompt": (
            "Кнопка в обзоре правки анкеты — сбрасывает несохранённые правки до последней "
            "отправленной версии."
        ),
        "default": "↩️ Отменить изменения",
        "per_city": True,
    },
    "reg_form_cancel_changes_confirm_text": {
        "type": "text", "group": "reg", "label": "❓ Подтверждение «Отменить изменения»",
        "prompt": (
            "Текст всплывающего подтверждения перед сбросом несохранённых правок анкеты."
        ),
        "default": (
            "Несохранённые правки пропадут, анкета вернётся к последней отправленной "
            "версии. Отменить изменения?"
        ),
        "per_city": True,
    },
    "reg_form_continue_in_chat_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "💬 Кнопка «Продолжить в чате»",
        "prompt": (
            "Кнопка на КАЖДОМ шаге мастера в приложении — переключает делегата обратно в "
            "чат с ботом на том же вопросе."
        ),
        # Phase 23.1 (UI-REDESIGN-04): дефолт без эмодзи-иконки — кнопку и так рисует
        # icon("message-circle"), эмодзи в подписи дублировал бы её. Уже сохранённые
        # менеджером значения не трогаются.
        "default": "Продолжить в чате",
    },
    "reg_form_held_by_bot_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "💬 Анкета сейчас в чате",
        "prompt": (
            "Плита в приложении, когда анкету держит чат с ботом — приложение предлагает "
            "продолжить там или забрать анкету себе."
        ),
        "default": "💬 Анкета сейчас открыта в чате с ботом. Можно продолжить там или забрать её сюда.",
    },
    "reg_form_takeover_cta_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📱 Кнопка «Забрать сюда»",
        "prompt": "Кнопка на плите выше — забирает анкету из чата в приложение.",
        "default": "📱 Забрать сюда",
    },
    "reg_form_consent_required_text": {
        "type": "text", "group": "reg", "label": "⚠️ Не подтверждены согласия",
        "prompt": (
            "Ошибка на экране согласий в приложении, если делегат жмёт «Дальше» без галочки, "
            "и при отправке анкеты без подписанных согласий (приложение вернёт делегата к "
            "экрану согласий)."
        ),
        "default": "Чтобы продолжить, поставь галочку согласия.",
        "per_city": True,
    },
    "reg_form_no_draft_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "🗒️ Нет черновика для отправки",
        "prompt": (
            "Ошибка при попытке отправить анкету из приложения, когда черновика правки "
            "вообще не существует (обзор не подтянул ни одной правки перед отправкой) — "
            "отличается от «уже отправляется» (гонка с чатом)."
        ),
        "default": "Правки не сохранились — откройте поле ещё раз и попробуйте снова.",
    },
    "reg_form_resume_upload_button_text": {
        "type": "text", "group": "reg", "label": "📎 Кнопка «Загрузить файл» (резюме)",
        "prompt": (
            "Подпись рядом с иконкой загрузки на шаге «Резюме» в приложении — живая приёмка "
            "16.09 нашла кнопку без подписи (делегат не понимал, что это загрузка файла)."
        ),
        "default": "Загрузить файл",
        "per_city": True,
    },
    "reg_form_resume_text_button_text": {
        "type": "text", "group": "reg", "label": "✍️ Кнопка «Написать текстом» (резюме)",
        "prompt": (
            "Подпись рядом с иконкой-карандашом на шаге «Резюме» в приложении — переключает "
            "поле на текстовый ответ вместо файла."
        ),
        "default": "Написать текстом",
        "per_city": True,
    },
    "reg_form_resume_too_large_text": {
        "type": "text", "group": "reg", "label": "📦 Резюме слишком большое",
        "prompt": "Ошибка загрузки резюме в приложении, когда файл больше 10 МБ.",
        "default": "Файл больше 10 МБ — сожмите или пришлите ссылку в описании.",
        "per_city": True,
    },
    "reg_form_resume_wrong_type_text": {
        "type": "text", "group": "reg", "label": "📄 Неверный формат резюме",
        "prompt": (
            "Ответ делегату (в приложении и в чате), когда файл резюме не PDF и не DOCX. "
            "{formats} заменится списком форматов."
        ),
        "default": (
            "Этот формат не подойдёт — резюме принимается файлом {formats}. Сохрани документ как "
            "PDF (в Word: «Файл → Сохранить как → PDF») и загрузи снова."
        ),
        "per_city": True,
    },
    "reg_form_resume_text_only_text": {
        "type": "text", "group": "reg", "label": "📝 Резюме только текстом",
        "prompt": (
            "Ответ делегату, когда в его городе резюме принимается только текстом, а он "
            "присылает файл."
        ),
        "default": "Здесь резюме принимается текстом — напиши коротко в ответном сообщении.",
        "per_city": True,
    },
    "reg_form_resume_upload_error_text": {
        "type": "text", "group": "reg", "label": "⚠️ Резюме не загрузилось (общая ошибка)",
        "prompt": (
            "Показывается, когда загрузка резюме файлом в приложении оборвалась не из-за "
            "формата или размера (обрыв связи, сервер недоступен). Для неверного формата и "
            "слишком большого файла — свои тексты выше."
        ),
        "default": "Не удалось загрузить файл — попробуй ещё раз или пришли резюме текстом.",
        "per_city": True,
    },
    # Квик 27.09: гарды резюме в приложении
    "reg_form_resume_fork_code_error_text": {
        "type": "text", "group": "reg", "label": "⚠️ Резюме: вместо ответа пришла кнопка",
        "prompt": (
            "Показывается в приложении, если вместо резюме пришло название кнопки выбора "
            "(«файл», «ссылка», «текстом», «нет резюме») — так бывает при сбое старой версии "
            "приложения. Текст просит делегата выбрать вариант ещё раз."
        ),
        "default": "Выбери вариант резюме кнопкой ещё раз: приложи файл, дай ссылку или напиши о себе текстом.",
        "per_city": True,
    },
    "reg_form_resume_file_missing_text": {
        "type": "text", "group": "reg", "label": "⚠️ Резюме: файл не успел загрузиться",
        "prompt": (
            "Показывается при отправке анкеты в приложении, если делегат выбрал резюме "
            "файлом, но файл до сервера так и не доехал. Делегата вернёт на вопрос о резюме."
        ),
        "default": "Файл резюме ещё не загрузился — прикрепи его ещё раз.",
        "per_city": True,
    },
    "reg_form_resume_other_way_text": {
        "type": "text", "group": "reg", "label": "↩️ Резюме: кнопка «Другой способ»",
        "prompt": (
            "Подпись кнопки под вопросом «Резюме» при правке анкеты в приложении, когда "
            "делегат уже выбрал «Файл» или «Текстом». Возвращает кнопки выбора способа, "
            "остальные правки анкеты не сбрасываются."
        ),
        "default": "Выбрать другой способ",
        "per_city": True,
    },
    "reg_form_resume_no_chat_text": {
        "type": "text", "group": "reg", "label": "⚠️ Резюме: нет чата с ботом",
        "prompt": (
            "Показывается, когда делегат грузит резюме файлом в приложении, но ни разу не "
            "открывал чат с ботом (или заблокировал его): файл хранится в этом чате, и без "
            "него загрузка невозможна. Подскажи, что сделать, и про ответ текстом."
        ),
        "default": "Чтобы загрузить файл, открой чат с ботом и нажми /start — или напиши о себе текстом.",
        "per_city": True,
    },
    "reg_form_share_contact_text": {
        "type": "text", "group": "reg", "label": "📱 Кнопка «Поделиться номером»",
        "prompt": (
            "Подпись кнопки на шаге телефона в приложении — по ней Telegram передаёт номер "
            "делегата одним касанием. В старой версии Telegram и вне Telegram кнопки нет — "
            "только ручной ввод."
        ),
        "default": "📱 Поделиться номером",
        "per_city": True,
    },
    "reg_form_prior_answer_badge_text": {
        "type": "text", "group": "reg", "label": "🕓 Метка «из прошлой анкеты»",
        "prompt": (
            "Короткая подпись-бейдж рядом с полем, которое приложение заранее заполнило "
            "ответом из прошлой анкеты делегата-возвращенца."
        ),
        "default": "из прошлой анкеты",
        "per_city": True,
    },
    "reg_form_updated_in_chat_badge_text": {
        "type": "text", "group": "reg", "label": "🔄 Метка «обновлено в чате»",
        "prompt": (
            "Короткая подпись-бейдж рядом с полем, которое приложение перерисовало "
            "значением, введённым делегатом только что в чате бота."
        ),
        "default": "обновлено в чате",
        "per_city": True,
    },
    "reg_form_complete_heading_text": {
        "type": "text", "group": "reg", "label": "🎉 Заголовок «Заявка принята»",
        "prompt": "Заголовок экрана в приложении сразу после отправки НОВОЙ анкеты."
        " Этот же текст бот присылает делегату в чат.",
        "default": "Заявка принята",
        "per_city": True,
    },
    "reg_form_complete_body_text": {
        "type": "text", "group": "reg", "label": "🎉 Текст «Заявка принята»",
        "prompt": "Текст под заголовком того же экрана — сразу после отправки новой анкеты."
        " Этот же текст бот присылает делегату в чат.",
        "default": "Спасибо! Мы всё получили — подробности пришли в чат с ботом.",
        "per_city": True,
    },
    "reg_form_edited_heading_text": {
        "type": "text", "group": "reg", "label": "✏️ Заголовок «Изменения отправлены»",
        "prompt": (
            "Заголовок экрана в приложении после правки уже одобренной анкеты — "
            "показывается, когда тумблер «Изменённая анкета — снова на модерацию» "
            "ВЫКЛЮЧЕН и статус остаётся прежним."
            " Этот же текст бот присылает делегату в чат."
        ),
        "default": "Изменения отправлены",
        "per_city": True,
    },
    "reg_form_edited_pending_heading_text": {
        "type": "text", "group": "reg", "label": "🕓 Заголовок «Анкета снова на проверке»",
        "prompt": (
            "Заголовок того же экрана — показывается, когда тумблер «Изменённая анкета — "
            "снова на модерацию» ВКЛЮЧЁН, и правка вернула заявку в статус ожидания."
            " Этот же текст бот присылает делегату в чат."
        ),
        "default": "Анкета снова на проверке",
        "per_city": True,
    },
    "reg_form_resubmit_heading_text": {
        "type": "text", "group": "reg", "label": "🔁 Заголовок «Заявка отправлена заново»",
        "prompt": "Заголовок экрана в приложении после повторной подачи ОТКЛОНЁННОЙ анкеты."
        " Этот же текст бот присылает делегату в чат.",
        "default": "Заявка отправлена заново",
        "per_city": True,
    },
    "reg_form_closed_text": {
        "type": "text", "group": "reg", "label": "🚪 Регистрация закрыта (в приложении)",
        "prompt": (
            "Экран в приложении, когда регистрация закрыта тумблером или режимом города — "
            "новую анкету начать нельзя, кнопки продолжить нет. Поддерживается HTML."
        ),
        "default": (
            "Регистрация сейчас закрыта. Как только менеджер её откроет — анкета появится "
            "здесь снова."
        ),
        "per_city": True,
    },
    "reg_form_rejected_banner_text": {
        "type": "text", "group": "reg", "label": "🚫 Баннер «Заявку отклонили»",
        "prompt": (
            "Баннер над обзором правки анкеты для делегата, чью заявку отклонили — "
            "приглашает поправить ответы и отправить заново."
        ),
        "default": "Заявку отклонили. Можно поправить ответы и отправить ещё раз.",
        "per_city": True,
    },
    "reg_form_profile_edit_cta_text": {
        "type": "text", "group": "reg", "label": "✏️ Кнопка «Изменить анкету» в профиле",
        "prompt": (
            "Кнопка в профиле делегата внутри приложения — открывает анкету на точечную "
            "правку."
        ),
        # Phase 23.1 (UI-REDESIGN-04): дефолт без эмодзи-иконки — кнопку рисует
        # icon("pen-line") в screens/profile.js, эмодзи в подписи дублировал бы её.
        # Уже сохранённые менеджером значения не трогаются.
        "default": "Изменить анкету",
        "per_city": True,
    },
    # Phase 23.1 (UI-REDESIGN-04): подписи экрана мастера по макетам 03.09 — плита шага,
    # список вопросов, кнопки «дальше»/«назад» вместо стрелки без подписи.
    "reg_form_questions_eyebrow": {
        "type": "text", "group": "reg", "label": "📋 Надзаголовок списка вопросов",
        "prompt": (
            "Надзаголовок над списком вопросов анкеты в приложении — виден и в мастере "
            "(под полем ответа), и в обзоре точечной правки."
        ),
        "default": "Вопросы анкеты",
        "per_city": True,
    },
    "reg_form_more_questions_text": {
        "type": "text", "group": "reg", "label": "📋 Строка «сколько ещё впереди»",
        "prompt": (
            "Строка под списком вопросов в мастере, когда впереди есть ещё не показанные "
            "вопросы. Подстановка {n} — сколько вопросов осталось до конца анкеты (вместе с "
            "показанными в списке), подставляется автоматически. Формулировка НЕ должна зависеть от склонения числа (число может "
            "быть любым — 1, 2 или 11) — избегай слова, которое надо склонять по {n}."
        ),
        "default": "Впереди ещё вопросов: {n}",
        "per_city": True,
    },
    "reg_form_draft_saved_text": {
        "type": "text", "group": "reg", "label": "💾 Пометка «черновик сохранён»",
        "prompt": (
            "Мелкая пометка справа от полосы прогресса мастера — видна, когда черновик "
            "анкеты уже существует (после первого ответа)."
        ),
        "default": "Черновик сохранён",
        "per_city": True,
    },
    "reg_form_next_cta_text": {
        "type": "text", "group": "reg", "label": "➡️ Кнопка «дальше» в мастере",
        "prompt": "Кнопка перехода к следующему вопросу мастера в приложении.",
        "default": "Дальше",
        "per_city": True,
    },
    "reg_form_back_cta_text": {
        "type": "text", "group": "reg", "label": "⬅️ Кнопка «назад» в мастере",
        "prompt": (
            "Кнопка перехода к предыдущему вопросу мастера в приложении — видна начиная "
            "со второго шага."
        ),
        "default": "Назад",
        "per_city": True,
    },
    # УАТ 10-11.09 (квик 260911-2kb, пункт 3): пустой ввод на необязательных шагах не проходит
    # validate_answer (нужен буквально "-"), а слово "Пропустить" из UI отправить нечем — делегат
    # в приложении упирался в тупик там, где в чате бота кнопка "Пропустить" есть всегда.
    "reg_form_skip_cta_text": {
        "type": "text", "group": "reg", "label": "⏭ Кнопка «пропустить» в мастере",
        "prompt": (
            "Кнопка пропуска необязательного вопроса в приложении. В чате такая кнопка есть "
            "всегда."
        ),
        "default": "Пропустить",
        "per_city": True,
    },
    "reg_edited_admin_label": {
        "type": "text", "group": "reg", "label": "✏️ Пометка «Изменена» менеджеру",
        "prompt": (
            "Пометка в карточке заявки бота для менеджера, когда делегат поправил уже "
            "поданную анкету. Подстановка {date} — дата правки, подставляется автоматически."
        ),
        "default": "✏️ Изменена {date}",
    },
    "reg_resubmit_admin_label": {
        "type": "text", "group": "reg", "label": "🔁 Пометка «Повторная подача» менеджеру",
        "prompt": (
            "Пометка в карточке заявки бота для менеджера, когда отклонённый делегат подал "
            "анкету заново."
        ),
        "default": "🔁 Повторная подача",
    },
    # Quick 260904-liz: пометка в карточке повторно поданной заявки о причине прошлого отказа —
    # менеджер разбирал повторную заявку без памяти о том, за что отказал в прошлый раз.
    "reg_prev_reject_admin_label": {
        "type": "text", "group": "reg", "label": "🚫 Пометка «Ранее отклонена» менеджеру",
        "prompt": (
            "Пометка в карточке заявки бота для менеджера, когда отклонённый делегат подал "
            "анкету заново. Подстановка {reason} — причина прошлого отказа. Если причины нет, "
            "пометка не показывается вовсе."
        ),
        "default": "🚫 Ранее отклонена: {reason}",
    },
    "reg_edit_history_button_label": {
        "type": "text", "group": "reg", "label": "🕓 Кнопка «История» в карточке заявки",
        "prompt": (
            "Подпись кнопки в карточке заявки бота, которая открывает менеджеру историю "
            "правок анкеты."
        ),
        "default": "🕓 История",
    },
    "reg_nudge_chat_button_text": {
        "type": "text", "group": "reg", "label": "💬 Догонялка: кнопка «в чате»",
        "prompt": (
            "Первая из двух кнопок в сообщении-догонялке брошенной анкеты — "
            "продолжить в чате с ботом. Текст самой догонялки не меняется, это подпись "
            "кнопки."
        ),
        "default": "💬 Продолжить в чате",
    },
    "reg_nudge_app_button_text": {
        "type": "text", "group": "reg", "label": "📱 Догонялка: кнопка «в приложении»",
        "prompt": (
            "Вторая кнопка в сообщении-догонялке — продолжить в приложении; показывается, "
            "только если раздел «📝 Анкета» включён."
        ),
        "default": "📱 Продолжить в приложении",
        "per_city": True,
    },
    # Phase 21 Plan 02 (FORM-SYNC-05, D-12): правка одобренной анкеты по умолчанию НЕ снимает
    # заявку с одобрения — включает менеджер осознанно. Экран-тумблер подключает план 21-07.
    "toggle_reg_edit_remoderation": {
        "type": "enum", "group": "reg", "label": "Изменённая анкета — снова на модерацию",
        "options": ["on", "off"],
        "prompt": (
            "Выключено (по умолчанию): делегат поправил уже одобренную анкету — статус "
            "остаётся «Одобрена», в карточке заявки появляется пометка «✏️ Изменена». "
            "Включено: правка возвращает заявку в статус «Ждёт проверки» и уходит "
            "уведомление модераторам по городу — как о новой заявке."
        ),
        "default": "off",
    },
    # Phase 27 (27-03, LANG-04/LANG-10): выбор драйвера машинного перевода делегатской
    # анкеты. Служебный ключ — в SETTINGS_GROUPS/_REG_FIELD_ORDER намеренно НЕ добавляется
    # (тот же приём, что у toggle_reg_edit_remoderation выше: живёт в реестре ради
    # get_setting_typed/валидации/дефолта, но не для повседневной настройки менеджером —
    # переключение делает разработчик/план 27-06 напрямую). Дефолт "embedded" — решение
    # владельца на чекпоинте 27-01 (модель грузится только пока очередь непуста и
    # выгружается сразу после — см. services/i18n/i18n_engine.py::EmbeddedArgosDriver.unload).
    "delegate_lang_driver": {
        "type": "enum", "group": "reg", "label": "Драйвер перевода анкеты (служебное)",
        "options": ["embedded", "http"],
        "option_labels": {"embedded": "Встроенный (офлайн)", "http": "Внешний сервис (HTTP)"},
        "prompt": None,
        "default": "embedded",
    },
    # HTTP-фоллбэк для delegate_lang_driver="http" — адрес сайдкара LibreTranslate
    # (docker-compose.yml, профиль "i18n", НЕ поднимается по умолчанию). Правило владельца
    # 18.08: настройки живут внутри бота, не в .env — даже для служебного значения.
    "delegate_lang_http_url": {
        "type": "text", "group": "reg", "label": "Адрес HTTP-драйвера перевода (служебное)",
        "prompt": None,
        "default": "http://libretranslate:5000",
    },
    # НЕ в реестре намеренно (служебные значения bot_settings, менеджеру их не редактировать):
    #   sheet_header_schema  — снимок заголовков вкладки регистраций, пишет reg_schema.py при
    #                          смене состава вопросов (JSON, читает registration.py при синке);
    #   preselect_manual_ids — ручные исключения предотбора по telegram_id (задаются
    #                          разработчиком/командой, а не в «⚙️ Настройки»);
    #   start_photo_file_id  — file_id, который пишет фото-визард настроек (регистрируется
    #                          через префикс "start" типа photo выше, а не отдельным ключом).
    # ── Quick 260815-3hw: "sheets" group ("📄 Вкладки таблицы") ─────────────────────────
    # CLAUDE.md «бот для людей» — все имена вкладок Google-таблицы (раньше размазанные
    # между .env, хардкодом в коде и парой уже-реестровых ключей) собраны в одну группу,
    # чтобы менеджер переименовывал любую вкладку кнопкой, без разработчика. Дефолты — БУКВА
    # В БУКВУ старые хардкоды (short_sheet_tab/party_sheet_tab физически переехали сюда из
    # reg/party ниже по файлу, а не продублированы — единственный источник правды один).
    # Какая Google-таблица у события (services/sheets/sheet_target.py — единственный резолвер). Пусто —
    # бот берёт таблицу, заданную при установке (`GOOGLE_SHEET_ID` в .env), прод живёт как раньше.
    # Правится ТОЛЬКО экраном «📊 Данные → 🔗 Какая таблица» (handlers/sheets/admin_sheet_target.py) и
    # только суперадмином: там ввод ссылкой, проверка доступа сервисного аккаунта и сброс кэша
    # листа. В вебе и на экранах групп ключа нет (settings_ops.EXCLUDED_KEYS, `_SHEETS_FIELD_ORDER`
    # его не содержит) — обычная перезапись в обход проверки увела бы запись в недоступный файл.
    "google_sheet_id": {
        "type": "text", "group": "sheets", "label": "🔗 Google-таблица события",
        "prompt": (
            "Пришлите ссылку на Google-таблицу события — скопируйте её из адресной строки "
            "браузера, например:\nhttps://docs.google.com/spreadsheets/d/1AbC…/edit\n\n"
            "Бот сам проверит, что может в неё писать."
        ),
        "default": None,
        "pile": "service",
    },
    # main_sheet_tab имеет `default: None` НАМЕРЕННО: реестровый дефолт подменил бы 4-ступенчатую
    # цепочку резолва в services/sheets/sheets.py::_get_sheet (bot_settings -> .env -> legacy-пин ->
    # RuntimeError, инцидент 058def0) — non-None дефолт здесь сделал бы .env вечно недостижимым.
    "main_sheet_tab": {
        "type": "text", "group": "sheets", "label": "📄 Основная (регистрации)",
        "prompt": (
            "Название основной вкладки Google-таблицы, куда пишутся обычные регистрации. "
            "Например: «Регистрации».\n\n"
            "Если вкладки с таким именем ещё нет — бот создаст новую при первой "
            "синхронизации.\n\n"
            "Оставьте пустым — бот возьмёт вкладку, заданную при установке бота."
        ),
        "default": None,
    },
    "short_sheet_tab": {
        "type": "text", "group": "sheets", "label": "⚡ Краткая форма (акция)",
        "prompt": (
            "Название вкладки в Google-таблице, куда пишутся заявки краткой формы "
            "(отдельно от основной). Если такой вкладки в таблице нет — бот создаст новую с "
            "этим именем.\n\nОставьте пустым — будет «Краткая»."
        ),
        "default": "Краткая",
    },
    "party_sheet_tab": {
        "type": "text", "group": "sheets", "label": "🎉 Вечеринка (Party)",
        "prompt": (
            "Название вкладки в Google-таблице, куда пишутся вечеринковые заявки (отдельно "
            "от основной). Если такой вкладки в таблице нет — бот создаст новую с этим именем."
            "\n\nОставьте пустым — будет «Party»."
        ),
        "default": "Party",
    },
    "incomplete_sheet_tab": {
        "type": "text", "group": "sheets", "label": "📝 Незавершённые анкеты",
        "prompt": (
            "Название вкладки, куда бот выгружает анкеты, которые начали заполнять, но не "
            "закончили. Если такой вкладки в таблице нет — бот создаст новую с этим именем."
            "\n\nОставьте пустым — будет «Незавершённые»."
        ),
        "default": "Незавершённые",
    },
    "polls_sheet_tab": {
        "type": "text", "group": "sheets", "label": "📊 Опросы",
        "prompt": (
            "Название вкладки, куда бот выгружает результаты опросов (кнопка «📄 В таблицу» "
            "в карточке опроса). Если такой вкладки в таблице нет — бот создаст новую."
            "\n\nОставьте пустым — будет «Опросы»."
        ),
        "default": "Опросы",
    },
    "game_matrix_tab": {
        "type": "text", "group": "sheets", "label": "🎮 Гейма (матрица)",
        "prompt": (
            "Название вкладки с матрицей «участники × задания» геймификации. Если такой "
            "вкладки в таблице нет — бот создаст новую с этим именем.\n\nОставьте пустым — "
            "будет «Гейма»."
        ),
        "default": "Гейма",
    },
    "game_history_tab": {
        "type": "text", "group": "sheets", "label": "🕓 История сдач",
        "prompt": (
            "Название вкладки с историей всех сдач заданий геймификации. Если такой вкладки "
            "в таблице нет — бот создаст новую с этим именем.\n\nОставьте пустым — будет "
            "«История сдач»."
        ),
        "default": "История сдач",
    },
    "game_coins_log_tab": {
        "type": "text", "group": "sheets", "label": "🪙 Журнал баллов",
        "prompt": (
            "Название вкладки, где каждое начисление и списание баллов — отдельной строкой: "
            "кому, сколько, откуда (чат, вручную, перенос, задание), кто начислил и за что. "
            "Бот пересобирает её целиком из своей базы — заметки, вписанные руками, пропадут. "
            "Если такой вкладки в таблице нет — бот создаст новую с этим именем.\n\n"
            "Оставьте пустым — будет «Журнал баллов»."
        ),
        "default": "Журнал баллов",
    },
    "shop_sheet_tab": {
        "type": "text", "group": "sheets", "label": "🛍 Магазин (выдачи)",
        "prompt": (
            "Название вкладки, куда бот складывает выдачи магазина: кто, что взял, "
            "сколько баллов и выдано ли. Бот пересобирает её целиком из своей базы — "
            "заметки, вписанные руками, пропадут. Если такой вкладки в таблице нет — "
            "бот создаст новую с этим именем.\n\n"
            "Оставьте пустым — будет «Магазин»."
        ),
        "default": "Магазин",
    },
    "preselect_tab": {
        "type": "text", "group": "sheets", "label": "🎯 Отобранные (предотбор)",
        "prompt": (
            "Название вкладки со списком @username, кого пускать в бота при включённом "
            "предотборе. Бот только ЧИТАЕТ эту вкладку, не создаёт и не пишет в неё."
            "\n\nОставьте пустым — будет «Отобранные»."
        ),
        "default": "Отобранные",
    },
    "city_tab_suffix__short": {
        "type": "text", "group": "sheets", "label": "🏙 Приписка: краткая форма",
        "prompt": (
            "Что бот добавляет к названию города для вкладки краткой формы этого города. "
            "Например: «Акция» → у Санкт-Петербурга вкладка «СПб Акция». Пробел бот добавит "
            "сам.\n\nОставьте пустым — будет «Акция»."
        ),
        "default": " Акция",
    },
    "city_tab_suffix__party": {
        "type": "text", "group": "sheets", "label": "🏙 Приписка: вечеринка",
        "prompt": (
            "Что бот добавляет к названию города для вечеринковой вкладки этого города. "
            "Например: «Party» → у Санкт-Петербурга вкладка «СПб Party». Пробел бот добавит "
            "сам.\n\nОставьте пустым — будет «Party»."
        ),
        "default": " Party",
    },
    "city_tab_suffix__incomplete": {
        "type": "text", "group": "sheets", "label": "🏙 Приписка: незавершённые",
        "prompt": (
            "Что бот добавляет к названию города для вкладки незавершённых анкет этого "
            "города. Например: «Незавершённые» → у Санкт-Петербурга вкладка «СПб "
            "Незавершённые». Пробел бот добавит сам.\n\nОставьте пустым — будет "
            "«Незавершённые»."
        ),
        "default": " Незавершённые",
    },
    "city_tab_suffix__game": {
        "type": "text", "group": "sheets", "label": "🏙 Приписка: гейма (матрица)",
        "prompt": (
            "Что бот добавляет к названию города для вкладки геймификации этого города "
            "(матрица «участники × задания» только по этому городу). Например: «Гейма» → у "
            "Санкт-Петербурга вкладка «СПб Гейма». Пробел бот добавит сам.\n\nОставьте "
            "пустым — будет «Гейма»."
        ),
        "default": " Гейма",
    },
    "city_tab_suffix__game_history": {
        "type": "text", "group": "sheets", "label": "🏙 Приписка: история сдач",
        "prompt": (
            "Что бот добавляет к названию города для вкладки с историей сдач заданий этого "
            "города. Например: «История сдач» → у Санкт-Петербурга вкладка «СПб История "
            "сдач». Пробел бот добавит сам.\n\nОставьте пустым — будет «История сдач»."
        ),
        "default": " История сдач",
    },
    "city_tab_suffix__game_coins_log": {
        "type": "text", "group": "sheets", "label": "🏙 Приписка: журнал баллов",
        "prompt": (
            "Что бот добавляет к названию города для вкладки с журналом баллов этого города. "
            "Например: «Журнал баллов» → у Санкт-Петербурга вкладка «СПб Журнал баллов». "
            "Пробел бот добавит сам.\n\nОставьте пустым — будет «Журнал баллов»."
        ),
        "default": " Журнал баллов",
    },
    # Quick 260902-vth: журналы правок анкеты и вопросов делегатов — листы В ТОЙ ЖЕ таблице
    # заявок (решение владельца), не отдельная таблица. Пересборка ЦЕЛИКОМ (sync_named_worksheet,
    # clear+update), не append по событию — обрыв прокси даёт «лист не обновился», а не молча
    # потерянную строку (память проекта sheet-append-no-retry-on-proxy-drop).
    "history_sheet_tab": {
        "type": "text", "group": "sheets", "label": "🕓 История правок",
        "prompt": (
            "Название вкладки с журналом правок уже поданных анкет (кто что менял и когда). "
            "Если такой вкладки в таблице нет — бот создаст новую с этим именем."
            "\n\nОставьте пустым — будет «История правок»."
        ),
        "default": "История правок",
    },
    # Ночь 10.10 (бэклог «🛠», P1): порог «🔒 залип» был зашит — 30 минут
    # (services/comms/questions.py::STUCK_AFTER_MINUTES — теперь только дефолт). Экраны вопросов
    # читают значение при каждой отрисовке — новое действует сразу.
    "question_stuck_minutes": {
        "type": "int", "group": "apps", "label": "❓ Вопрос «🔒 залип»: через сколько минут",
        "prompt": (
            "Через сколько минут вопрос, который менеджер взял в работу, но так и не ответил, "
            "получает в журнале пометку «🔒 залип» — чтобы его подхватил кто-то другой.\n\n"
            "В МИНУТАХ, от 1 до 1440. Примеры:\n30 = полчаса (по умолчанию)\n60 = час\n\n"
            "Новое значение действует сразу."
        ),
        "default": 30, "min": 1, "max": 1440,
    },
    "questions_sheet_tab": {
        "type": "text", "group": "sheets", "label": "❓ Вопросы делегатов",
        "prompt": (
            "Название вкладки с вопросами, которые делегаты задают боту («❓ Задать вопрос»). "
            "Если такой вкладки в таблице нет — бот создаст новую с этим именем."
            "\n\nОставьте пустым — будет «Вопросы»."
        ),
        "default": "Вопросы",
    },
    # Запись на сессии программы: две общие вкладки (город — колонкой), блок отдельный от
    # вкладок геймы. Бот перезаписывает их целиком из базы (services/forum/enroll_sheets.py).
    "enroll_sessions_tab": {
        "type": "text", "group": "sheets", "label": "📅 Записи на сессии (по сессиям)",
        "prompt": (
            "Название вкладки, где по каждой сессии с треком видно: сколько записалось, "
            "сколько мест и сколько свободно. Бот перезаписывает её целиком из базы. "
            "Если такой вкладки в таблице нет — бот создаст новую с этим именем."
            "\n\nОставьте пустым — будет «Записи на сессии»."
        ),
        "default": "Записи на сессии",
    },
    "enroll_people_tab": {
        "type": "text", "group": "sheets", "label": "👥 Кто куда записан",
        "prompt": (
            "Название вкладки со списком записей: кто на какую сессию записался и когда. "
            "Бот перезаписывает её целиком из базы. "
            "Если такой вкладки в таблице нет — бот создаст новую с этим именем."
            "\n\nОставьте пустым — будет «Кто куда записан»."
        ),
        "default": "Кто куда записан",
    },
    # Тип "enum" on/off, НЕ "toggle" — toggle-тип зарезервирован за reg_q_*
    # (REG_DEFAULTS/пресет автоматически переписывают только toggle-ключи, см. комментарий у
    # event_city_enabled ниже); enum — та же форма, что payment_enabled/consent_enabled.
    "sheet_logs_autosync": {
        "type": "enum", "group": "sheets", "label": "🔄 Обновлять журналы автоматически",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    # Quick 260919-mlu: массовый значок «это вкладка бота» — экран «📄 Вкладки таблицы»
    # приписывает его сразу ко всем вкладкам бота кнопкой (settings_ops.plan_prefix_renames),
    # это не переименование по одной. Дефолт — сам значок с пробелом, чтобы «Незавершённые»
    # стало «🤖 Незавершённые», а не «🤖Незавершённые».
    "sheet_tab_bot_prefix": {
        "type": "text", "group": "sheets", "label": "🤖 Префикс вкладок бота",
        "prompt": (
            "Что бот припишет в начало имён своих вкладок, чтобы их было видно среди "
            "ручных. Пробел после значка бот добавит сам.\n\nПример: 🤖 → «🤖 Заявки»."
            "\n\nОставьте пустым — префикс не используется."
        ),
        "default": "🤖 ",
    },

    # ── REG-01/REG-03 (06-02): "pay" group ("💳 Оплата") ────────────────────────────────
    "payment_options": {
        "type": "list", "group": "pay", "label": "💳 Варианты оплаты",
        "prompt": (
            "Варианты участия (билеты/тарифы), каждый — отдельной строкой:\nНазвание | "
            "Цена\n\nПример:\nПолный билет|5000\nСтудент|3000\n\nЦена 0 = бесплатно. Если "
            "вариант один — участник его не выбирает, сразу видит реквизиты.\n\n"
            "Если тариф не для всех, допишите третье поле: кому он виден, через запятую — "
            "«полная регистрация», «Патики», «Патики с ночёвкой», «Патики с ночёвкой и "
            "завтраком», «MCP-выборы». Без третьего поля тариф видят все. Пример тарифа "
            "только для вечеринки:\nВход на вечеринку|1000|с ночёвкой, без ночёвки"
        ),
        "default": None,
        "per_city": True,
    },
    "payment_requisites": {
        "type": "text", "group": "pay", "label": "💰 Реквизиты оплаты",
        "prompt": (
            "Общие реквизиты: банк, номер карты, ФИО получателя. Показываются, если для "
            "ЛК участника не задана своя карта (см. «💳 Реквизиты по ЛК»). Обычный текст."
        ),
        "default": None,
        "per_city": True,
    },
    "payment_requisites_by_lc": {
        "type": "list", "group": "pay", "label": "💳 Реквизиты по ЛК",
        "prompt": (
            "Своя карта для каждого ЛК — каждый комитет собирает на свои реквизиты.\n\n"
            "Каждый ЛК — отдельной строкой в формате:\nНазвание ЛК | реквизиты\n\n"
            "Название ЛК должно совпадать с кнопкой в вопросе про ЛК (EG, SPUEF, Moscow, "
            "Tyumen, Ufa, Ekaterinburg).\n\nПример:\nMoscow | Сбер 1234 5678 9012 3456, "
            "Иван И.\nSPUEF | Тинькофф 9876 5432, Пётр П.\n\nЕсли ЛК участника нет в списке "
            "— покажутся общие «💰 Реквизиты оплаты»."
        ),
        "default": None,
        "per_city": True,
    },
    "payment_deadline": {
        "type": "date", "format": "datetime", "group": "pay", "label": "📅 Дедлайн оплаты",
        "prompt": (
            "Крайний срок оплаты по московскому времени (МСК) в формате ДД.ММ.ГГГГ ЧЧ:ММ."
            "\n\nПример: 15.08.2026 23:59"
            "\n\nПо этому сроку бот сам пришлёт участнику напоминания. За сколько дней — "
            "задаётся в настройках «⏰ Первое напоминание об оплате, за сколько дней» и "
            "«⏰ Второе напоминание об оплате, за сколько дней»; по умолчанию за 3 дня и за 1 день."
        ),
        "default": None,
        "per_city": True,
    },
    "payment_reminder_first_days": {
        "type": "int", "group": "pay", "label": "⏰ Первое напоминание об оплате, за сколько дней",
        "prompt": (
            "За сколько дней до дедлайна оплаты бот напомнит делегату. Например, 3 — "
            "напоминание придёт за три дня. 0 — не напоминать."
            "\n\nПервое напоминание должно приходить раньше второго — ставьте здесь число "
            "больше, чем во втором."
        ),
        "default": 3,
        "allow_zero": True,
        "per_city": True,
    },
    "payment_reminder_second_days": {
        "type": "int", "group": "pay", "label": "⏰ Второе напоминание об оплате, за сколько дней",
        "prompt": (
            "За сколько дней до дедлайна оплаты бот напомнит делегату второй раз. Например, "
            "1 — напоминание придёт за день. 0 — не напоминать."
            "\n\nВторое напоминание должно приходить позже первого — ставьте здесь число "
            "меньше, чем в первом."
        ),
        "default": 1,
        "allow_zero": True,
        "per_city": True,
    },
    "payment_reminder_text": {
        "type": "text", "group": "pay", "label": "⏰ Текст напоминания об оплате",
        "prompt": (
            "Текст, который бот шлёт участнику перед дедлайном оплаты — в сроки из настроек "
            "«⏰ Первое напоминание об оплате, за сколько дней» и "
            "«⏰ Второе напоминание об оплате, за сколько дней»."
            "\n\nЕсли очистить поле, вернётся текст по умолчанию."
        ),
        "default": (
            "⏰ Напоминание об оплате участия!\n\n"
            "Срок оплаты истекает скоро. Загрузи чек оплаты через бота."
        ),
        "per_city": True,
    },
    "payment_overdue_text": {
        "type": "text", "group": "pay", "label": "⌛ Текст «оплата просрочена»",
        "prompt": (
            "Финальный пинг участнику, когда дедлайн оплаты прошёл, а чек так и не "
            "загружен.\n\nЕсли очистить поле, вернётся текст по умолчанию."
        ),
        "default": (
            "⚠️ Срок оплаты участия истёк.\n\n"
            "Если ты ещё планируешь участвовать — загрузи чек через бота "
            "(кнопка «💳 Оплата» в меню) или свяжись с организатором."
        ),
        "per_city": True,
    },
    "penalty_schedule": {
        "type": "list", "group": "pay", "label": "⚠️ Штрафы за отмену",
        "prompt": (
            "Необязательно. Каждая строка: дата | сумма возврата/остатка.\n\nПример:\n"
            "01.08.2026|3000\n10.08.2026|0\n\nОставьте пустым (отправьте «-»), если "
            "штрафов нет."
        ),
        "default": None,
        "per_city": True,
    },
    # Phase 17.1 (17.1-02): делегатские экраны платёжного потока (handlers/payment.py) —
    # раньше литералы, менеджер не мог их поменять. Дефолты байт-в-байт равны прежним
    # литералам; консьюмеры читают через get_setting_typed (дефолт непустой, идиома 16-01).
    # Подстановка плейсхолдеров — цепочкой .replace, как у coins_manual_notify_text: текст
    # менеджера может содержать посторонние {}, на которых .format упал бы.
    "payment_option_picker_header_text": {
        "type": "text", "group": "pay", "label": "💳 Выбор варианта: заголовок",
        "prompt": (
            "Первая строка экрана выбора варианта участия (когда вариантов больше одного). "
            "Ниже бот сам добавит реквизиты, если они заданы. Поддерживается HTML."
        ),
        "default": "💳 Выбери вариант участия:",
        "per_city": True,
    },
    "payment_details_template_text": {
        "type": "text", "group": "pay", "label": "💰 Экран оплаты: шаблон",
        "prompt": (
            "Сообщение с суммой и реквизитами, которое делегат получает после одобрения "
            "(или после выбора варианта).\n\n"
            "Подставляются:\n{option} — название варианта участия\n{amount} — сумма в рублях "
            "(без знака ₽)\n{requisites} — блок «📋 Реквизиты: …» с пустой строкой после него "
            "(или ничего, если реквизиты не заданы)\n{deadline} — блок «📅 Дедлайн: …» с пустой "
            "строкой после него (или ничего, если дедлайн не задан)\n{penalties} — блок "
            "«⚠️ Штрафы за отмену: …» с пустой строкой после него (или ничего, если штрафов "
            "нет)\n\nБлоки {requisites}/{deadline}/{penalties} бот собирает сам из настроек "
            "«💰 Реквизиты оплаты», «📅 Дедлайн оплаты», «⚠️ Штрафы за отмену» — тут задаётся "
            "только их место в сообщении. Слова в фигурных скобках лучше не удалять: без {amount} и "
            "{requisites} делегат не поймёт, сколько и куда платить. Поддерживается HTML."
        ),
        "default": (
            "💰 <b>Оплата участия</b>\n\nВариант: {option}\nСумма: {amount} ₽\n\n"
            "{requisites}{deadline}{penalties}📎 Загрузи чек оплаты (PDF-документ или скриншот)."
        ),
        "per_city": True,
    },
    "payment_pay_later_text": {
        "type": "text", "group": "pay", "label": "⏭ «Оплачу позже»: ответ",
        "prompt": (
            "Первая строка ответа на кнопку «⏭ Оплачу позже». Ниже бот сам добавит реквизиты "
            "(если заданы) и подсказку про кнопку «💳 Оплата» в меню. Поддерживается HTML."
        ),
        "default": "Ок! Оплатишь позже.",
        "per_city": True,
    },
    "payment_pay_later_menu_hint_text": {
        "type": "text", "group": "pay", "label": "⏭ «Оплачу позже»: подсказка про меню",
        "prompt": (
            "Последняя строка ответа на кнопку «⏭ Оплачу позже» — где потом искать оплату. "
            "Поддерживается HTML."
        ),
        "default": "Кнопка «💳 Оплата» будет в меню, пока чек не отправлен.",
        "per_city": True,
    },
    "payment_receipt_received_text": {
        "type": "text", "group": "pay", "label": "✅ Чек получен: подтверждение",
        "prompt": (
            "Что видит делегат сразу после того, как прислал чек (PDF или скриншот). "
            "Поддерживается HTML."
        ),
        "default": "✅ Чек получен! Менеджер проверит его в ближайшее время.",
        "per_city": True,
    },

    # ── REG-01/REG-03 (06-02): "party" group ("🎉 Party") ───────────────────────────────
    # party_closed_text carries a non-None `default` — this is the exact string that used to
    # live in handlers/admin.py::_SETTINGS_DISPLAY_DEFAULTS (T-06-06); moving it here is what
    # lets admin.py derive that dict from the registry instead of a separate literal table.
    # party_sheet_tab moved OUT of this group to "sheets" (quick 260815-3hw) — see above.
    # Ссылка вечеринки и ссылка города — разные токены /start и вместе не приходят.
    # На экране «вечеринка закрыта» города нет, текст остаётся общим.
    "party_closed_text": {
        "type": "text", "group": "party", "label": "🎉 Текст «вечеринка закрыта»",
        "prompt": (
            "Текст, который увидит гость по вечеринковой пригласительной ссылке, пока трек "
            "«🎉 Трек вечеринки» выключен. Показывается вместе с кнопкой «Перейти к полной "
            "регистрации».\n\nОставьте пустым — будет стандартный текст."
        ),
        "default": "Регистрация на вечеринку сейчас закрыта.",
    },
    # Пустое поле города — общий текст вечеринки. Пустой общий текст падает в основной
    # текст одобрения этого города, затем в стандарт.
    "approve_text__party": {
        "type": "text", "group": "party", "label": "🎉 После одобрения (Party)",
        "prompt": (
            "Текст, который увидит PARTY-делегат при одобрении заявки (переопределяет "
            "общий «🎉 После одобрения» только для трека Party). Оставьте пустым или "
            "отправьте «-» — party-делегат получит общий текст «🎉 После одобрения». "
            "Поддерживается HTML."
        ),
        "default": None,
        "per_city": True,
    },
    # Автоприём — свой текст, не «прошёл отбор». Пустое поле города — общий текст
    # автоприёма. Пусты оба — стандарт автоприёма, не основной текст одобрения.
    "approve_text__auto": {
        "type": "text", "group": "reg", "label": "✅ После автоприёма (без модерации)",
        "prompt": (
            "Что видит участник, когда заявку принимают сразу, без проверки менеджером "
            "(например, короткая форма с автоодобрением)."
        ),
        "default": "Заявка принята ✅ Всё получили — ждём тебя!",
        "per_city": True,
    },

    # Phase 17.1 (17.1-03, schema-completeness): развилка формата при /start
    # (party_fork_question=on) — читалась из bot_settings, но в реестре не была. Дефолт
    # байт-в-байт равен прежнему DEFAULT_PARTY_FORK_TEXT (registration.py берёт его отсюда).
    "party_fork_text": {
        "type": "text", "group": "party", "label": "🔀 Развилка формата: вопрос",
        "prompt": (
            "Экран выбора формата участия при /start (когда включены «🎉 Трек вечеринки» и "
            "«🔀 Вопрос-развилка формата») — текст над кнопками «Полная регистрация», "
            "«Патики», «Патики с ночёвкой», «Патики с ночёвкой и завтраком», «MCP-выборы»."
        ),
        "default": "Выбери формат участия:",
    },

    # ── REG-01/REG-03 (06-02): "consent" group ("📋 Согласия") ──────────────────────────
    "consent_button_text": {
        "type": "text", "group": "consent", "label": "✅ Текст кнопки согласия",
        "prompt": "Надпись на кнопке согласия (по умолчанию «Согласен(-на)»).",
        "default": None,
        "per_city": True,
    },
    "consent_list": {
        "type": "list", "group": "consent", "label": "📋 Список согласий",
        "prompt": (
            "Согласия, которые участник примет до ввода ФИО.\n\nКаждое согласие — "
            "отдельной строкой в формате:\nВидимое название | короткий_ключ_латиницей\n\n"
            "Ключ нужен, чтобы привязать к согласию PDF. Пример (две строки):\nСогласие на "
            "обработку данных|data\nПолитика конфиденциальности|policy\n\nЕсли на телефоне "
            "Enter отправляет сообщение и несколько строк ввести не получается — раздели "
            "согласия точкой с запятой «;» в одну строку:\nСогласие на обработку "
            "данных|data; Политика конфиденциальности|policy\n\nПосле сохранения загрузите "
            "PDF в разделе «🧾 PDF согласий»."
        ),
        "default": None,
        "per_city": True,
    },
    "consent_broadcast_list": {
        "type": "list", "group": "consent", "label": "📸 Согласия только для рассылки",
        "prompt": (
            "Каждая строка — как в списке согласий: «Видимое название | ключ».\n"
            "Эти согласия анкета не задаёт. Кнопка с таким названием появится в рассылке.\n"
            "Пример одной строки: Согласие на съёмку | photo"
        ),
        "default": None,
        "per_city": True,
    },
    # Quick 260822 (версионирование согласий): какую редакцию текста/PDF подписывает
    # делегат. Пишется в аудит-таблицу при каждой подписи (database.db.record_user_consent);
    # менеджер поднимает её руками, когда правит consent_list или перезаливает PDF.
    "consent_version": {
        "type": "text", "group": "consent", "label": "🔖 Версия согласия",
        "prompt": (
            "Метка редакции согласия — например 2026-08 или v2. Меняйте её при правке "
            "текста или PDF согласия: так в заявке видно, кто подписал старую редакцию."
        ),
        "default": DEFAULT_CONSENT_VERSION,
        "per_city": True,
    },
    "consent_recollect_text": {
        "type": "text", "group": "consent", "label": "🔁 Текст просьбы пересогласиться",
        "prompt": (
            "Сообщение делегату перед повторным показом согласия, когда редакция "
            "изменилась (показывается, если включено «Просить пересогласие»)."
        ),
        "default": (
            "Мы обновили текст согласия на обработку данных. Пожалуйста, прочитайте "
            "его ещё раз и подтвердите."
        ),
        "per_city": True,
    },

    # ── REG-01/REG-02 (06-04, D-06/D-12): "reg_questions" group — every reg_q_* toggle.
    # Labels copied byte-for-byte from handlers/registration.py::REG_LABELS (cannot import
    # that module here — registration.py imports SETTINGS_SCHEMA, so the reverse import would
    # cycle, T-06-14). Defaults copied byte-for-byte from the pre-migration REG_DEFAULTS
    # literal (handlers/registration.py:197-241) — verified count 43 (not 44, see 06-04
    # SUMMARY deviation note). handlers/registration.py::REG_DEFAULTS is now DERIVED from
    # these entries (a comprehension filtering type == "toggle"), not the other way round.
    "reg_q_age": {"type": "toggle", "group": "reg_questions", "label": "🎂 Возраст", "prompt": None, "default": "on", "per_city": True},
    "reg_q_vk": {"type": "toggle", "group": "reg_questions", "label": "🔵 ВК", "prompt": None, "default": "on", "per_city": True},
    "reg_q_email": {"type": "toggle", "group": "reg_questions", "label": "📧 Email", "prompt": None, "default": "off", "per_city": True},
    "reg_q_phone": {"type": "toggle", "group": "reg_questions", "label": "📱 Телефон", "prompt": None, "default": "off", "per_city": True},
    "reg_q_city": {"type": "toggle", "group": "reg_questions", "label": "🏙 Город", "prompt": None, "default": "off", "per_city": True},
    "reg_q_source": {"type": "toggle", "group": "reg_questions", "label": "📢 Источник", "prompt": None, "default": "on", "per_city": True},
    "reg_q_lc": {"type": "toggle", "group": "reg_questions", "label": "🏢 Лок. комитет", "prompt": None, "default": "off", "per_city": True},
    "reg_q_position": {"type": "toggle", "group": "reg_questions", "label": "👔 Позиция", "prompt": None, "default": "off", "per_city": True},
    "reg_q_education": {"type": "toggle", "group": "reg_questions", "label": "🎓 Образование", "prompt": None, "default": "on", "per_city": True},
    "reg_q_university": {"type": "toggle", "group": "reg_questions", "label": "🏫 ВУЗ", "prompt": None, "default": "on", "per_city": True},
    "reg_q_course": {"type": "toggle", "group": "reg_questions", "label": "📖 Курс", "prompt": None, "default": "on", "per_city": True},
    "reg_q_study_field": {"type": "toggle", "group": "reg_questions", "label": "🎯 Направление обучения", "prompt": None, "default": "on", "per_city": True},
    "reg_q_specialty": {"type": "toggle", "group": "reg_questions", "label": "📝 Специальность", "prompt": None, "default": "off", "per_city": True},
    "reg_q_work": {"type": "toggle", "group": "reg_questions", "label": "💼 Работа", "prompt": None, "default": "on", "per_city": True},
    "reg_q_work_sphere": {"type": "toggle", "group": "reg_questions", "label": "🏭 Сфера работы", "prompt": None, "default": "on", "per_city": True},
    "reg_q_skills": {"type": "toggle", "group": "reg_questions", "label": "💡 Навыки", "prompt": None, "default": "on", "per_city": True},
    "reg_q_expectations": {"type": "toggle", "group": "reg_questions", "label": "💬 Ожидания (общие)", "prompt": None, "default": "on", "per_city": True},
    "reg_q_attendance": {"type": "toggle", "group": "reg_questions", "label": "📍 Формат", "prompt": None, "default": "off", "per_city": True},
    "reg_q_informal_day": {"type": "toggle", "group": "reg_questions", "label": "🏕 Неформальный день", "prompt": None, "default": "off", "per_city": True},
    "reg_q_comments": {"type": "toggle", "group": "reg_questions", "label": "💬 Доп. комментарии", "prompt": None, "default": "off", "per_city": True},
    "reg_q_department": {"type": "toggle", "group": "reg_questions", "label": "🏢 Департамент", "prompt": None, "default": "off", "per_city": True},
    "reg_q_aiesec_role": {"type": "toggle", "group": "reg_questions", "label": "🎖 Позиция в АЙСЕК", "prompt": None, "default": "off", "per_city": True},
    "reg_q_certificate": {"type": "toggle", "group": "reg_questions", "label": "📄 Справка в ВУЗ", "prompt": None, "default": "off", "per_city": True},
    "reg_q_alumni_status": {"type": "toggle", "group": "reg_questions", "label": "🎓 Аламни/айсекер", "prompt": None, "default": "off", "per_city": True},
    "reg_q_english": {"type": "toggle", "group": "reg_questions", "label": "🇬🇧 Англ. язык", "prompt": None, "default": "off", "per_city": True},
    "reg_q_allergies": {"type": "toggle", "group": "reg_questions", "label": "🤧 Аллергии", "prompt": None, "default": "off", "per_city": True},
    "reg_q_food": {"type": "toggle", "group": "reg_questions", "label": "🥗 Питание", "prompt": None, "default": "off", "per_city": True},
    "reg_q_arrival": {"type": "toggle", "group": "reg_questions", "label": "🚌 Приезд", "prompt": None, "default": "off", "per_city": True},
    "reg_q_housing": {"type": "toggle", "group": "reg_questions", "label": "🏠 Проживание", "prompt": None, "default": "off", "per_city": True},
    "reg_q_bed_sharing": {"type": "toggle", "group": "reg_questions", "label": "🛏 Общая кровать", "prompt": None, "default": "off", "per_city": True},
    "reg_q_bed_partner": {"type": "toggle", "group": "reg_questions", "label": "🛏 Сосед по кровати", "prompt": None, "default": "off", "per_city": True},
    "reg_q_transport": {"type": "toggle", "group": "reg_questions", "label": "🚗 Трансфер", "prompt": None, "default": "off", "per_city": True},
    "reg_q_payment_date": {"type": "toggle", "group": "reg_questions", "label": "💳 Дата оплаты", "prompt": None, "default": "off", "per_city": True},
    "reg_q_cc_shop": {"type": "toggle", "group": "reg_questions", "label": "🛍 CC-shop", "prompt": None, "default": "off", "per_city": True},
    "reg_q_exp_organizers": {"type": "toggle", "group": "reg_questions", "label": "💬 Ожидания: организация", "prompt": None, "default": "off", "per_city": True},
    "reg_q_exp_content": {"type": "toggle", "group": "reg_questions", "label": "💬 Ожидания: контент", "prompt": None, "default": "off", "per_city": True},
    "reg_q_volunteer": {"type": "toggle", "group": "reg_questions", "label": "🙋 Волонтёр", "prompt": None, "default": "off", "per_city": True},
    "reg_q_arrival_date": {"type": "toggle", "group": "reg_questions", "label": "📅 Дата приезда", "prompt": None, "default": "off", "per_city": True},
    "reg_q_birth_date": {"type": "toggle", "group": "reg_questions", "label": "🎂 Дата рождения", "prompt": None, "default": "off", "per_city": True},
    "reg_q_goal": {"type": "toggle", "group": "reg_questions", "label": "🎯 Цель участия", "prompt": None, "default": "off", "per_city": True},
    "reg_q_formats": {"type": "toggle", "group": "reg_questions", "label": "📋 Форматы форума", "prompt": None, "default": "off", "per_city": True},
    # 64-03: пять независимых вопросов активности, сразу перед амбассадором, default OFF.
    "reg_q_activity_org": {"type": "toggle", "group": "reg_questions", "label": "🎪 Организация мероприятий", "prompt": None, "default": "off", "per_city": True},
    "reg_q_activity_forums": {"type": "toggle", "group": "reg_questions", "label": "🎤 Форумы", "prompt": None, "default": "off", "per_city": True},
    "reg_q_activity_count": {"type": "toggle", "group": "reg_questions", "label": "📊 Мероприятия за полгода", "prompt": None, "default": "off", "per_city": True},
    "reg_q_activity_chat": {"type": "toggle", "group": "reg_questions", "label": "💬 Новый чат", "prompt": None, "default": "off", "per_city": True},
    "reg_q_activity_break": {"type": "toggle", "group": "reg_questions", "label": "⏱ Свободная минута", "prompt": None, "default": "off", "per_city": True},
    "reg_q_ambassador": {"type": "toggle", "group": "reg_questions", "label": "🧡 Амбассадор", "prompt": None, "default": "off", "per_city": True},
    "reg_q_resume": {"type": "toggle", "group": "reg_questions", "label": "📄 Резюме", "prompt": None, "default": "off", "per_city": True},
    # Phase 28 (28-01, SU-01/SU-04, СкиллАп 5): восемь новых тумблеров вопросов, default OFF
    # (D-06) — менеджер включает пресетом «СкиллАп» или вручную.
    "reg_q_stack": {"type": "toggle", "group": "reg_questions", "label": "🧰 Стек и инструменты", "prompt": None, "default": "off", "per_city": True},
    "reg_q_experience": {"type": "toggle", "group": "reg_questions", "label": "💼 Опыт работы", "prompt": None, "default": "off", "per_city": True},
    "reg_q_readiness": {"type": "toggle", "group": "reg_questions", "label": "🚀 Готовность к работе", "prompt": None, "default": "off", "per_city": True},
    "reg_q_resume_link": {"type": "toggle", "group": "reg_questions", "label": "🔗 Резюме ссылкой", "prompt": None, "default": "off", "per_city": True},
    "reg_q_mini_projects": {"type": "toggle", "group": "reg_questions", "label": "🧩 Проекты", "prompt": None, "default": "off", "per_city": True},
    "reg_q_mini_portfolio": {"type": "toggle", "group": "reg_questions", "label": "🖼 Портфолио", "prompt": None, "default": "off", "per_city": True},
    "reg_q_mini_direction": {"type": "toggle", "group": "reg_questions", "label": "🧭 Направление развития", "prompt": None, "default": "off", "per_city": True},
    "reg_q_case_optin": {"type": "toggle", "group": "reg_questions", "label": "🏆 Кейс-чемпионат", "prompt": None, "default": "off", "per_city": True},

    # ── REG-01 (06-04, D-12): "toggles" group — feature-switch enums. Consumer read-sites
    # (handlers/admin.py, handlers/registration.py, handlers/payment.py, services/scheduler.py)
    # are NOT wired in this plan — that is 06-05 (admin) / 06-06 (registration/payment/
    # scheduler). Defaults verified byte-for-byte from those live call sites (06-04-PLAN.md
    # interfaces table); type is "enum" (not "toggle") so get_setting_typed returns the exact
    # resolved STRING the existing `!= "on"`/`== "on"`/string-comparison call sites depend on
    # (D-15's `raw if raw else default` falsy->default branch reproduces the live
    # `get_setting(k) or "<default>"` idiom byte-for-byte, incl. empty-string).
    "party_enabled": {
        "type": "enum", "group": "toggles", "label": "🎉 Трек вечеринки",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    "party_fork_question": {
        "type": "enum", "group": "toggles", "label": "🔀 Вопрос-развилка формата",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    "reg_bonus_enabled": {
        "type": "enum", "group": "toggles", "label": "🎁 Бонус за регистрацию",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    "payment_enabled": {
        "type": "enum", "group": "toggles", "label": "💳 Модуль оплаты",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "consent_enabled": {
        "type": "enum", "group": "toggles", "label": "📋 Модуль согласий",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "payment_reminders_enabled": {
        "type": "enum", "group": "toggles", "label": "⏰ Автонапоминания об оплате",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    # Quick 260819 (schema-completeness): два фоновых напоминания, раньше читались только
    # через `get_setting(...) != "off"` (дефолт on) и менеджеру были недоступны. Enum on/off
    # (не toggle — см. комментарий у menu_* ниже), кнопки — на лендинге «⚙️ Настройки».
    "pending_reminder_enabled": {
        "type": "enum", "group": "toggles", "label": "📋 Сводка о заявках в ожидании",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "nudge_enabled": {
        "type": "enum", "group": "toggles", "label": "⏰ Догонялка брошенных анкет",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    # Quick 260904-dq1: «🌙 Тихие часы» — не будить делегата ночью решением по заявке/сдачей
    # задания/напоминанием. Тумблер может отличаться у города. Часы «с» и «до» как были
    # городскими. Пустое поле города значит общий тумблер. Выключенный модуль городов читает
    # общее и человека в базе не ищет. Дефолт OFF: включённая фича не должна ничего
    # задерживать, пока менеджер сам не решит её включить.
    "quiet_hours_enabled": {
        "type": "enum", "group": "toggles", "label": "🌙 Тихие часы",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    # Phase 28 (28-08, SU-08): порядок очереди заявок — по умолчанию OFF (байт-в-байт прежний
    # ORDER BY registration_date, telegram_id); включённый тумблер отдаёт заявки с высоким
    # баллом первыми (database.db.get_pending_users(order_by_score=True)). Enum on/off (не
    # toggle) — та же форма, что у quiet_hours_enabled/nudge_enabled выше.
    "apps_queue_sort_by_score": {
        "type": "enum", "group": "toggles",
        "label": "🧮 Очередь заявок: сначала с высоким баллом",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    # Phase 27 (27-02, LANG-01): английский язык делегатской анкеты — модуль целиком.
    # Дефолт OFF ОБЯЗАТЕЛЕН (A-05, 27-CONTEXT.md): при выключенном модуле поведение бота
    # обязано быть байт-в-байт прежним — это условие прохождения golden-снимков
    # (tests/test_reg_engine_parity.py, tests/test_refac_snapshot_260816.py). Дефолты
    # включаются менеджером кнопкой (раздел «📝 Анкета»), код "on"/"off" ему не показывается.
    "delegate_lang_enabled": {
        "type": "enum", "group": "toggles", "label": "🌐 Английский язык анкеты",
        "options": ["on", "off"], "default": "off",
        "prompt": (
            "Включает английский язык для делегатской анкеты и текстов после подачи "
            "(тексты вопросов, варианты ответов, служебные слова). Пока перевод конкретного "
            "текста ещё не готов — делегат видит русский (перевод не мешает регистрации). "
            "Админка и заявки в карточке модерации остаются русскими всегда."
        ),
    },
    # Phase 27 (27-02, LANG-01): спрашивать язык только у тех делегатов, чей клиент Telegram
    # не на русском (resolve_lang в services/i18n/i18n.py) — не молчаливое переключение по
    # language_code (часть российских делегатов держит клиент на английском). Дефолт ON:
    # если менеджер включил модуль, разумно по умолчанию сразу предлагать выбор.
    # Правка 15.09 (владелец, сеть безопасности): третье положение "everyone" — спрашивать
    # ВСЕХ делегатов при первом /start, независимо от language_code клиента (он ненадёжен —
    # часть делегатов держит клиент не на том языке, каким реально пишет). `option_labels` —
    # тот же приём, что у `game_submit_notify_mode` выше: подписи рендерятся сами, менеджеру
    # код варианта не показывается ни в боте, ни в Mini App.
    "delegate_lang_ask_on_start": {
        "type": "enum", "group": "toggles", "label": "🌐 Спрашивать язык при старте",
        "options": ["off", "on", "everyone"],
        "option_labels": {
            "off": "Не спрашивать",
            "on": "Только нерусским клиентам",
            "everyone": "Всем при первом /start",
        },
        "default": "on",
        "prompt": (
            "Работает, только пока модуль «Английский язык анкеты» включён. Три положения:\n\n"
            "«Не спрашивать» — все начинают анкету на русском, язык можно сменить позже "
            "(переключатель в меню).\n"
            "«Только нерусским клиентам» — вопрос кнопками при первом /start показывается "
            "только делегатам, чей Telegram-клиент не на русском.\n"
            "«Всем при первом /start» — вопрос кнопками показывается КАЖДОМУ новому делегату "
            "при первом /start, даже если клиент на русском (сеть безопасности: клиентский "
            "язык не всегда совпадает с языком, на котором реально пишет человек)."
        ),
    },
    # Quick 260822: гейт пересогласия. Дефолт OFF — поведение /start для уже
    # зарегистрированных не меняется, пока менеджер не включит тумблер в «📋 Согласия».
    "consent_recollect_enabled": {
        "type": "enum", "group": "toggles", "label": "🔁 Просить пересогласие при новой редакции",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "edu_conditional": {
        "type": "enum", "group": "toggles", "label": "🎓 Условный вопрос об образовании",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "reg_show_progress": {
        "type": "enum", "group": "toggles", "label": "📊 Прогресс-бар анкеты",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    "reg_university_mode": {
        "type": "enum", "group": "toggles", "label": "🏫 Режим выбора ВУЗа",
        "options": ["text", "list"],
        "option_labels": {"text": "Свободный ввод", "list": "Список из реестра"},
        "prompt": None, "default": "text",
    },
    "reg_resume_mode": {
        "type": "enum", "group": "toggles", "label": "📄 Резюме",
        # Phase 28 (28-04, SU-04): третье значение "fork" — развилка «файл / ссылка / нет
        # резюме» (D-06: дефолт не тронут, "fork" только добавлен в конец списка вариантов).
        "options": ["file_or_text", "text_only", "fork", "mini"],
        "option_labels": {
            "file_or_text": "Файл или текст", "text_only": "Только текст",
            "fork": "Спросить, как удобнее", "mini": "Без резюме — только мини-анкета",
        },
        "prompt": None,
        "default": "file_or_text", "per_city": True,
    },
    # Квик 260911-w2m: можно ли делегату вообще редактировать уже ПОДАННУЮ анкету — три
    # положения, дефолт "always" = сегодняшнее поведение байт-в-байт, пока менеджер сам не
    # переключил (`services/registration/reg_edit_policy.py` — единственное место, где живёт правило).
    # Отклонённый делегат под этот гейт не попадает вовсе ни при одном положении:
    # `reg_engine.has_submitted_anketa` ложна для status == "rejected" — правка отклонённой
    # заявки технически не отличима от первичной подачи (D-10 повторной подачи), второй
    # трактовки статуса здесь не заводим.
    "reg_edit_policy": {
        "type": "enum", "group": "toggles", "label": "✏️ Правка анкеты делегатом",
        "options": ["always", "until_decision", "never"],
        "option_labels": {
            "always": "всегда можно", "until_decision": "только до решения", "never": "нельзя",
        },
        "prompt": None, "default": "always",
        # Правка 260922-wrg (владелец): по городам — та же лестница cities.get_setting_typed_
        # for_city, что у registration_mode/reg_resume_mode; переключатель в админке (шапка =
        # город) правит только этот город, шапка = «все города»/модуль выключен — общее
        # значение байт-в-байт.
        "per_city": True,
    },
    # Квик 260922-wrg (задача 1): можно ли отклонённому делегату подать анкету ЗАНОВО в этом
    # же сезоне — два положения, дефолт "allow" = сегодняшнее поведение байт-в-байт. Гейтит
    # ТОЛЬКО status == "rejected" ТЕКУЩЕГО сезона (`services/reg_edit_policy.resubmit_gate` +
    # `reg_engine.is_past_season_row`); отклонённый/одобренный ПРОШЛОГО сезона — обычный
    # возвращенец, этот тумблер его не касается ни при каком положении. reg_edit_policy выше
    # не меняется этим ключом.
    "reg_resubmit_after_reject": {
        "type": "enum", "group": "toggles", "label": "🔁 Повторная подача после отказа",
        "options": ["allow", "deny"],
        "option_labels": {"allow": "можно", "deny": "нельзя"},
        "prompt": None, "default": "allow",
        # Правка 260922-wrg (владелец): по городам, тот же приём, что у соседа reg_edit_policy
        # выше — читается через cities.get_setting_typed_for_city(key, event_city делегата).
        "per_city": True,
    },
    # Phase 28 (28-06, SU-05/SU-06/SU-07): три тумблера реф-механики СкиллАпа — все дефолт off
    # (D-06: YL/РилТолк байт-в-байт, пресет «СкиллАп» включает нужные).
    "reg_skip_source_for_referred": {
        "type": "enum", "group": "toggles",
        "label": "🔗 Не спрашивать «Откуда узнал» у пришедших по ссылке",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "reg_referrer_must_be_ambassador": {
        "type": "enum", "group": "toggles", "label": "🧡 Засчитывать только амбассадоров",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    "reg_offer_ref_link": {
        "type": "enum", "group": "toggles", "label": "🎁 Предлагать свою ссылку после анкеты",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    # Phase 28 (28-09, SU-10, D-05): имя файла резюме в облаке — дефолт "off" ("ФИО + ник +
    # ID + дата", прежнее поведение байт-в-байт); "on" — "только ID + дата" (без ФИО и ника,
    # T-28-09-02). Читает `services/registration/reg_finalize.py::_resume_filename_mode` (Pitfall 4: сама
    # `_resume_file_stem` в реестр не ходит).
    "resume_filename_short_mode": {
        "type": "enum", "group": "toggles",
        "label": "📄 Имя файла резюме: только ID и дата",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    # Phase 30 (30-01, A2-08): девять тумблеров «Анкета 2.0» — раздел «📝 Анкета» (артборд 13,
    # 30-UI-SPEC.md). Дефолт КАЖДОГО — "off" (правило оркестратора: при всех дефолтах делегат
    # видит сегодняшнюю анкету байт-в-байт — GOLDEN tests/test_reg_engine_parity.py и
    # tests/test_refac_snapshot_260816.py это проверяют). Подписи/пояснения — дословно из
    # принятого макета (30-UI-SPEC.md § «Экран менеджера "Анкета мероприятия"»), кодовых имён
    # ключей менеджер нигде не видит. Правила деградации самих типов при выключенном элементе
    # живут в `reg_engine.degrade_kind` — единственном месте (T-30-02), а не здесь.
    "reg_form_v2_enabled": {
        "type": "enum", "group": "toggles", "label": "🆕 Новая анкета",
        "options": ["on", "off"],
        "option_labels": {"on": "Новая анкета", "off": "Старая анкета"},
        "default": "off",
        "prompt": (
            "Мастер-тумблер всей «Анкеты 2.0»: «Старая анкета» — сегодняшний вид без "
            "изменений, «Новая анкета» — плитки, чипы, карточки и экран статуса этой фазы. "
            "Сломается — вернёшь одним нажатием, ответы делегатов останутся на месте."
        ),
    },
    "reg_form_chips": {
        "type": "enum", "group": "toggles", "label": "🧩 Чипы частых значений",
        "options": ["on", "off"], "default": "off",
        "prompt": "Восемь популярных ответов сразу под вопросом.",
        "per_city": True,
    },
    "reg_form_lookup_search": {
        "type": "enum", "group": "toggles", "label": "🔎 Поиск в справочнике",
        "options": ["on", "off"], "default": "off",
        "prompt": "Города и ВУЗы ищутся по первым буквам.",
        "per_city": True,
    },
    "reg_form_edu_card": {
        "type": "enum", "group": "toggles", "label": "🎓 Образование одним экраном",
        "options": ["on", "off"], "default": "off",
        "prompt": "ВУЗ, курс и программа вместо четырёх вопросов.",
        "per_city": True,
    },
    "reg_form_repeatable": {
        "type": "enum", "group": "toggles", "label": "➕ Повторяемые блоки",
        "options": ["on", "off"], "default": "off",
        "prompt": "«Добавить ещё проект» в опыте и портфолио.",
        "per_city": True,
    },
    "reg_form_limit_counter": {
        "type": "enum", "group": "toggles", "label": "🔢 Счётчик лимита в заголовке",
        "options": ["on", "off"], "default": "off",
        "prompt": "«Навыки 0/3» вместо ошибки при четвёртом выборе.",
        "per_city": True,
    },
    "reg_form_status_screen": {
        "type": "enum", "group": "toggles",
        "label": "📶 Экран статуса заявки во всю ширину",
        "options": ["on", "off"], "default": "off",
        "prompt": "Вместо строчки «Анкета: одобрена» в профиле.",
        "per_city": True,
    },
    "reg_form_header_settings": {
        "type": "enum", "group": "toggles", "label": "⚙️ Настройки в шапке анкеты",
        "options": ["on", "off"], "default": "off",
        "prompt": "Тема, язык и вибрация — выбирает делегат.",
        "per_city": True,
    },
    "reg_form_haptics": {
        "type": "enum", "group": "toggles", "label": "📳 Вибрация",
        "options": ["on", "off"], "default": "off",
        "prompt": "Короткий отклик на выбор и на ошибку.",
        "per_city": True,
    },
    # Phase 30 (30-07, A2-08, 30-UI-SPEC.md § «Экран менеджера "Анкета мероприятия"», артборд
    # 13): человеческие подписи/пояснения экрана менеджера Mini App для девяти тумблеров выше
    # — отдельные ключи-подписи, НЕ сами настройки (те заведены планом 30-01 и не трогаются
    # здесь). Группа `reg_prompts` (не `toggles`) — это тексты, а не булевы значения; группа
    # уже маршрутизируется в раздел «form» (`domain/settings/ops.py::SECTION_GROUPS`), второй
    # регистрации раздела не требуется. Дефолты — дословно из принятого макета. `per_city` не
    # указан (= False, `bool(entry.get("per_city"))` в domain/settings/ops.py) — это тексты
    # менеджерского экрана настроек, не тексты, которые видит делегат по городам. Читает
    # `miniapp/routers/page.py::FORM_V2_TEXT_KEYS` → `screens/settings.js` (та же схема
    # публикации, что подписи обзора/поповера плана 30-05, второй копии механизма не заводим).
    "reg_form_v2_master_label_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "🆕 Подпись мастер-тумблера (новая анкета)",
        "prompt": "Заголовок сегмента «Старая анкета» / «Новая анкета» на экране менеджера.",
        "default": "Новая анкета",
    },
    "reg_form_v2_master_hint_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "🆕 Пояснение мастер-тумблера (новая анкета)",
        "prompt": "Строка риска под сегментом «Старая/Новая анкета».",
        "default": "Сломается — вернёшь одним нажатием, ответы делегатов останутся на месте.",
    },
    "reg_form_chips_label_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "🧩 Подпись строки «Чипы» (новая анкета)",
        "prompt": "Название строки-тумблера «Чипы частых значений» на экране менеджера.",
        "default": "Чипы частых значений",
    },
    "reg_form_chips_hint_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "🧩 Пояснение строки «Чипы» (новая анкета)",
        "prompt": "Одна строка «что это даёт» под названием строки-тумблера.",
        "default": "Восемь популярных ответов сразу под вопросом",
    },
    "reg_form_lookup_search_label_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "🔎 Подпись строки «Поиск в справочнике» (новая анкета)",
        "prompt": "Название строки-тумблера «Поиск в справочнике» на экране менеджера.",
        "default": "Поиск в справочнике",
    },
    "reg_form_lookup_search_hint_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "🔎 Пояснение строки «Поиск в справочнике» (новая анкета)",
        "prompt": "Одна строка «что это даёт» под названием строки-тумблера.",
        "default": "Города и ВУЗы ищутся по первым буквам",
    },
    "reg_form_edu_card_label_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "🎓 Подпись строки «Образование одним экраном» (новая анкета)",
        "prompt": "Название строки-тумблера «Образование одним экраном» на экране менеджера.",
        "default": "Образование одним экраном",
    },
    "reg_form_edu_card_hint_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "🎓 Пояснение строки «Образование одним экраном» (новая анкета)",
        "prompt": "Одна строка «что это даёт» под названием строки-тумблера.",
        "default": "ВУЗ, курс и программа вместо четырёх вопросов",
    },
    "reg_form_repeatable_label_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "➕ Подпись строки «Повторяемые блоки» (новая анкета)",
        "prompt": "Название строки-тумблера «Повторяемые блоки» на экране менеджера.",
        "default": "Повторяемые блоки",
    },
    "reg_form_repeatable_hint_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "➕ Пояснение строки «Повторяемые блоки» (новая анкета)",
        "prompt": "Одна строка «что это даёт» под названием строки-тумблера.",
        "default": "«Добавить ещё проект» в опыте и портфолио",
    },
    "reg_form_limit_counter_label_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "🔢 Подпись строки «Счётчик лимита» (новая анкета)",
        "prompt": "Название строки-тумблера «Счётчик лимита в заголовке» на экране менеджера.",
        "default": "Счётчик лимита в заголовке",
    },
    "reg_form_limit_counter_hint_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "🔢 Пояснение строки «Счётчик лимита» (новая анкета)",
        "prompt": "Одна строка «что это даёт» под названием строки-тумблера.",
        "default": "«Навыки 0/3» вместо ошибки при четвёртом выборе",
    },
    "reg_form_status_screen_label_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "📶 Подпись строки «Экран статуса» (новая анкета)",
        "prompt": "Название строки-тумблера «Экран статуса заявки во всю ширину» на экране менеджера.",
        "default": "Экран статуса заявки во всю ширину",
    },
    "reg_form_status_screen_hint_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "📶 Пояснение строки «Экран статуса» (новая анкета)",
        "prompt": "Одна строка «что это даёт» под названием строки-тумблера.",
        "default": "Вместо строчки «Анкета: одобрена» в профиле",
    },
    "reg_form_header_settings_label_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "⚙️ Подпись строки «Настройки в шапке» (новая анкета)",
        "prompt": "Название строки-тумблера «Настройки в шапке анкеты» на экране менеджера.",
        "default": "Настройки в шапке анкеты",
    },
    "reg_form_header_settings_hint_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "⚙️ Пояснение строки «Настройки в шапке» (новая анкета)",
        "prompt": "Одна строка «что это даёт» под названием строки-тумблера.",
        "default": "Тема, язык и вибрация — выбирает делегат",
    },
    "reg_form_haptics_label_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "📳 Подпись строки «Вибрация» (новая анкета, экран менеджера)",
        "prompt": "Название строки-тумблера «Вибрация» на экране менеджера.",
        "default": "Вибрация",
    },
    "reg_form_haptics_hint_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "📳 Пояснение строки «Вибрация» (новая анкета, экран менеджера)",
        "prompt": "Одна строка «что это даёт» под названием строки-тумблера.",
        "default": "Короткий отклик на выбор и на ошибку",
    },
    "reg_form_manager_title_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "📝 Заголовок экрана «Анкета мероприятия»",
        "prompt": "Заголовок экрана менеджера «Анкета мероприятия».",
        "default": "Анкета мероприятия",
    },
    "reg_form_manager_subtitle_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "📝 Подзаголовок экрана «Анкета мероприятия»",
        "prompt": "Подзаголовок под заголовком экрана менеджера.",
        "default": "Выбери, какой анкетой собираешь заявки. Переключается на ходу, без перезапуска бота.",
    },
    "reg_form_manager_included_eyebrow_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "📝 Надпись «Что включено» (экран «Анкета мероприятия»)",
        "prompt": "Строка над списком из восьми тумблеров.",
        "default": "Что включено в новой анкете",
    },
    "reg_form_manager_degrade_note_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "📝 Общая подсказка деградации (экран «Анкета мероприятия»)",
        "prompt": "Подсказка внизу списка тумблеров — что происходит при выключении элемента.",
        "default": (
            "Выключишь элемент — шаг не сломается, а упростится: вместо чипов останется "
            "поиск, вместо поиска — список, вместо списка — обычный ввод."
        ),
    },
    "reg_form_manager_preview_button_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts",
        "label": "📝 Кнопка предпросмотра (экран «Анкета мероприятия»)",
        "prompt": "Вторичная кнопка внизу экрана менеджера — открывает анкету глазами делегата.",
        "default": "Посмотреть анкету глазами делегата",
    },
    # Phase 30 (30-07, задача 4, A2-03, 30-CONTEXT.md § «Решения оркестратора», п.2): три
    # атрибута списка-справочника (чипы/поиск/свой вариант) — ключи-спутники `university_
    # options`/`city_options` (существующие списки `type: "list"`), НЕ десятый тумблер группы
    # «📝 Анкета» (это явное решение оркестратора). Дефолт каждого — `"on"`: сегодняшнее
    # поведение (chips/search — часть визуала новой анкеты, которая и так вся выключена
    # мастер-тумблером; other_allowed — university/city УЖЕ в `_OTHER_ALLOWED_STEPS`
    # `domain/regform/engine.py`, дефолт сохраняет разрешённость «Другое»). Атрибуты читаются ТОЛЬКО при
    # включённой новой анкете (`reg_form_v2_enabled`) — старый путь их не видит.
    "university_options_chips_enabled": {
        "type": "enum", "group": "toggles", "label": "🏫 Чипы у списка ВУЗов (новая анкета)",
        "options": ["on", "off"], "default": "on",
        "prompt": "Топ-8 частых ВУЗов чипами над полем поиска (только в новой анкете).",
    },
    "university_options_search_enabled": {
        "type": "enum", "group": "toggles", "label": "🏫 Поиск у списка ВУЗов (новая анкета)",
        "options": ["on", "off"], "default": "on",
        "prompt": "Поиск по первым буквам вместо статичного списка (только в новой анкете).",
    },
    "university_options_other_allowed": {
        "type": "enum", "group": "toggles",
        "label": "🏫 Разрешить свой вариант ВУЗа (новая анкета)",
        "options": ["on", "off"], "default": "on",
        "prompt": (
            "Выключено — делегат обязан выбрать ВУЗ из справочника, свободный текст "
            "заблокирован (только в новой анкете)."
        ),
    },
    "city_options_chips_enabled": {
        "type": "enum", "group": "toggles", "label": "🏙 Чипы у списка городов (новая анкета)",
        "options": ["on", "off"], "default": "on",
        "prompt": "Топ-8 частых городов чипами над полем поиска (только в новой анкете).",
    },
    "city_options_search_enabled": {
        "type": "enum", "group": "toggles", "label": "🏙 Поиск у списка городов (новая анкета)",
        "options": ["on", "off"], "default": "on",
        "prompt": "Поиск по первым буквам вместо статичного списка (только в новой анкете).",
    },
    "city_options_other_allowed": {
        "type": "enum", "group": "toggles",
        "label": "🏙 Разрешить свой вариант города (новая анкета)",
        "options": ["on", "off"], "default": "on",
        "prompt": (
            "Выключено — делегат обязан выбрать город из справочника, свободный текст "
            "заблокирован (только в новой анкете)."
        ),
    },
    # Phase 30 (30-03, A2-02/A2-03/A2-06, 30-UI-SPEC.md § Copywriting Contract): тексты новых
    # типов шага (select/lookup/multi/link/phone), которые видит делегат в новой анкете.
    # Публикуются в `spec["v2_texts"]` (`domain/regform/engine.py::_v2_texts_for`), читает
    # `form_types.js`. Дефолты — дословно из принятого макета, `per_city` — колонка-в-колонку
    # из таблицы UI-SPEC. Группа `reg_prompts` уже маршрутизируется в раздел «📝 Анкета»
    # (`domain/settings/ops.py::SECTION_GROUPS`), второй регистрации раздела не требуется.
    "reg_form_optional_badge_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "🏷 Бейдж «необязательно» (новая анкета)",
        "prompt": "Подпись рядом с лейблом любого необязательного поля новой анкеты.",
        "default": "необязательно",
    },
    "reg_form_skip_button_text": {
        "type": "text", "group": "reg_prompts", "label": "⏭ Кнопка «Пропустить» (приложение)",
        "prompt": (
            "Главная кнопка шага в приложении, когда необязательный вопрос оставлен пустым "
            "(выбор нескольких вариантов, ссылка, список блоков вроде «Проекты»). Например: "
            "«Пропустить»."
        ),
        "default": "Пропустить",
        "per_city": True,
    },
    "reg_form_own_option_text": {
        "type": "text", "group": "reg_prompts", "label": "✍️ Подсказка «впиши сам» (справочник)",
        "prompt": (
            "Подсказка в приложении, когда делегат не нашёл свой город или ВУЗ в списке и "
            "вписывает его сам. Вместо {entity} бот подставит «город» или «ВУЗ». Например: "
            "«Впиши {entity} сам — менеджер увидит его как есть»."
        ),
        "default": "Впиши {entity} сам — менеджер увидит его как есть.",
    },
    "reg_form_own_chip_text": {
        "type": "text", "group": "reg_prompts", "label": "🏷 Кнопка «Другой …» (справочник)",
        "prompt": (
            "Кнопка «свой вариант» рядом с самыми частыми городами/ВУЗами в приложении. "
            "Вместо {entity} бот подставит «город» или «ВУЗ». Например: «Другой {entity}»."
        ),
        "default": "Другой {entity}",
    },
    "reg_form_pick_option_text": {
        "type": "text", "group": "reg_prompts", "label": "👉 «Выбери вариант» (один вариант)",
        "prompt": (
            "Текст неактивной кнопки «Дальше» в приложении, пока в вопросе с одним вариантом "
            "ответа ничего не выбрано. Например: «Выбери вариант»."
        ),
        "default": "Выбери вариант",
    },
    "reg_form_selection_visible_note_text": {
        "type": "text", "group": "reg_prompts", "label": "📝 Подсказка под вариантами ответа",
        "prompt": (
            "Строка под вариантами ответа в приложении — объясняет, что нажатие на вариант "
            "сразу отправляет ответ и открывает следующий вопрос. Например: «Нажми на вариант"
            " — сразу перейдём к следующему вопросу»."
        ),
        "default": "Нажми на вариант — сразу перейдём к следующему вопросу.",
        "per_city": True,
    },
    "reg_lookup_hint_default_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "🔎 Подсказка под полем поиска (справочник)",
        "prompt": "Показывается, пока поле поиска справочника пусто.",
        "default": "Начни вводить название — подскажем. Подойдёт и сокращение.",
    },
    # Приёмка 09.10: ответ на поиск в чате повторял подсказку «Начни вводить…» над кнопками
    # совпадений — делегат не понимал, что это уже результаты.
    "reg_lookup_found_title_text": {
        "type": "text", "group": "reg_prompts", "label": "🔎 Заголовок «нашли» (справочник)",
        "prompt": "Строка над кнопками найденных городов/ВУЗов в чате. Например: «Нашли — выбери:».",
        "default": "Нашли — выбери:",
    },
    "reg_lookup_empty_title_text": {
        "type": "text", "group": "reg_prompts", "label": "🔎 Заголовок «ничего не нашли» (справочник)",
        "prompt": (
            "Заголовок в приложении, когда поиск по списку городов/ВУЗов ничего не нашёл. "
            "Вместо {query} бот подставит то, что ввёл делегат. Например: «Ничего не нашли по"
            " запросу «{query}»»."
        ),
        "default": "Ничего не нашли по запросу «{query}»",
    },
    "reg_lookup_normalized_note_text": {
        "type": "text", "group": "reg_prompts", "label": "🔎 Подсказка про единое написание (справочник)",
        "prompt": "Строка под списком результатов справочника.",
        "default": (
            "Справочник грузит менеджер один раз. Название приходит нормализованным — "
            "«СПбГАСУ» и «спбгасу» не попадут в таблицу двумя разными строками."
        ),
        "per_city": True,
    },
    "reg_multi_limit_hint_zero_text": {
        "type": "text", "group": "reg_prompts", "label": "🔢 Подсказка лимита: 0 выбрано (выбор нескольких)",
        "prompt": (
            "Подсказка под вопросом с выбором нескольких вариантов, пока ничего не выбрано. "
            "Вместо {max} бот подставит, сколько можно выбрать. Например: «Выбрано 0 из "
            "{max}.» Обязательный ли вопрос — делегату говорит отдельная подсказка над "
            "вариантами."
        ),
        "default": "Выбрано 0 из {max}.",
        "per_city": True,
    },
    "reg_multi_limit_hint_mid_text": {
        "type": "text", "group": "reg_prompts", "label": "🔢 Подсказка лимита: частично (выбор нескольких)",
        "prompt": (
            "Подсказка под вопросом с выбором нескольких вариантов, когда выбрана часть. Бот "
            "подставит: {n} — сколько выбрано, {max} — сколько можно всего, {left} — сколько "
            "ещё можно добавить. Например: «Выбрано {n} из {max}. Можно добавить ещё {left}.»"
        ),
        "default": "Выбрано {n} из {max}. Можно добавить ещё {left}.",
        "per_city": True,
    },
    "reg_multi_limit_hint_max_text": {
        "type": "text", "group": "reg_prompts", "label": "🔢 Подсказка лимита: максимум (выбор нескольких)",
        "prompt": (
            "Подсказка под вопросом с выбором нескольких вариантов, когда выбран максимум. "
            "Бот подставит: {n} — сколько выбрано, {max} — сколько можно всего. Например: "
            "«Выбрано {n} из {max}. Больше не нужно — сними лишнее, чтобы поменять.»"
        ),
        "default": "Выбрано {n} из {max}. Больше не нужно — сними лишнее, чтобы поменять.",
        "per_city": True,
    },
    "reg_link_recognized_text": {
        "type": "text", "group": "reg_prompts", "label": "🔗 «Ссылка распознана» (ссылка, приложение)",
        "prompt": "Строка-подтверждение под полем ссылки после успешного распознавания формата.",
        "default": "Профиль узнали — ссылка рабочая", "per_city": True,
    },
    "reg_link_recognized_chat_text": {
        "type": "text", "group": "reg_prompts", "label": "🔗 «Ссылка сохранена» (ссылка, чат)",
        "prompt": "Реплика бота в чате после получения и распознавания ссылки.",
        "default": "Ссылку сохранили ✅",
    },
    "reg_link_resume_hint_text": {
        "type": "text", "group": "reg_prompts", "label": "🔗 Подсказка под полем «Резюме ссылкой»",
        "prompt": "Строка под полем ссылки на резюме.",
        "default": "Подойдёт любая открытая ссылка: резюме, портфолио, профиль на сайте вакансий.",
        "per_city": True,
    },
    "reg_link_or_file_eyebrow_text": {
        "type": "text", "group": "reg_prompts", "label": "🔗 Разделитель «Или файлом»",
        "prompt": "Надпись между карточкой ссылок и дропзоной резюме.",
        "default": "Или файлом",
    },
    "reg_phone_share_button_text": {
        "type": "text", "group": "reg_prompts", "label": "📱 Кнопка «Поделиться номером»",
        "prompt": "Вторая кнопка под полем телефона — Telegram передаёт номер сам.",
        "default": "Поделиться номером из Телеграма", "per_city": True,
    },
    "reg_phone_share_hint_text": {
        "type": "text", "group": "reg_prompts",
        "label": "📱 Подсказка под кнопкой «Поделиться номером»",
        "prompt": "Строка под кнопкой «Поделиться номером».",
        "default": "Телеграм подставит номер сам — вводить руками не нужно.", "per_city": True,
    },
    # Пояснения к вариантам select-плитки (30-UI-SPEC.md § «1. select») — заведены сегодня
    # ТОЛЬКО для `alumni_status` (макет рисует пример именно для него, `domain/regform/engine.py::
    # _OPTION_HINT_KEYS`); остальные девятнадцать select-шагов пояснений в макете не
    # получили — тиражировать текст, которого никто не написал, не станем.
    "reg_option_hint__alumni_status__alumni": {
        "type": "text", "group": "reg_prompts", "label": "💬 Пояснение к варианту «Аламни»",
        "prompt": (
            "Пояснение мелким текстом под вариантом «Аламни» в вопросе про статус в АЙСЕК "
            "(приложение). Например: «Был(а) в АЙСЕК раньше»."
        ),
        "default": "Был(а) в АЙСЕК раньше", "per_city": True,
    },
    "reg_option_hint__alumni_status__aiesecer": {
        "type": "text", "group": "reg_prompts", "label": "💬 Пояснение к варианту «Айсекер»",
        "prompt": (
            "Пояснение мелким текстом под вариантом «Айсекер» в вопросе про статус в АЙСЕК "
            "(приложение). Например: «Сейчас в команде»."
        ),
        "default": "Сейчас в команде", "per_city": True,
    },
    "reg_option_hint__alumni_status__neither": {
        "type": "text", "group": "reg_prompts",
        "label": "💬 Пояснение к варианту «Ни то, ни другое»",
        "prompt": (
            "Пояснение мелким текстом под вариантом «Ни то, ни другое» в вопросе про статус в"
            " АЙСЕК (приложение). Например: «Пришёл(ла) к нам впервые»."
        ),
        "default": "Пришёл(ла) к нам впервые", "per_city": True,
    },
    # Phase 30 (30-04, A2-04, 30-UI-SPEC.md § «composite "Образование"»): тексты составной
    # карточки. Публикуются в `spec["v2_texts"]` (`domain/regform/engine.py::_v2_texts_for`), читает
    # `form_types.js`. Чат-ключи (`_chat_*`) заводятся здесь для плана 30-06 (30-04-PLAN.md
    # `<action>`: «чат-ключи заводятся здесь, а используются планом 30-06 — так план 30-06 не
    # трогает реестр»).
    "reg_composite_edu_subtitle_text": {
        "type": "text", "group": "reg_prompts", "label": "🎓 Подзаголовок карточки (образование)",
        "prompt": (
            "Подзаголовок на карточке вопроса «Образование» в приложении. Например: «Где и на"
            " чём учишься»."
        ),
        "default": "Где и на чём учишься", "per_city": True,
    },
    "reg_composite_edu_toggle_on_label": {
        "type": "text", "group": "reg_prompts", "label": "🎓 Тумблер «учусь» — заголовок (вкл)",
        "prompt": "Заголовок тумблера «Сейчас учусь здесь», когда он включён.",
        "default": "Сейчас учусь здесь", "per_city": True,
    },
    "reg_composite_edu_toggle_off_label": {
        "type": "text", "group": "reg_prompts", "label": "🎓 Тумблер «учусь» — заголовок (выкл)",
        "prompt": "Заголовок тумблера «Сейчас учусь здесь», когда он выключен.",
        "default": "Уже не учусь здесь", "per_city": True,
    },
    "reg_composite_edu_toggle_on_hint": {
        "type": "text", "group": "reg_prompts", "label": "🎓 Тумблер «учусь» — подпись (вкл)",
        "prompt": "Подпись под тумблером, когда он включён.",
        "default": "Выключи, если уже закончил(а)", "per_city": True,
    },
    "reg_composite_edu_toggle_off_hint": {
        "type": "text", "group": "reg_prompts", "label": "🎓 Тумблер «учусь» — подпись (выкл)",
        "prompt": "Подпись под тумблером, когда он выключен.",
        "default": "Включи, если ещё студент(ка)", "per_city": True,
    },
    "reg_composite_edu_done_hint_text": {
        "type": "text", "group": "reg_prompts", "label": "🎓 Пояснение в свёрнутой карточке",
        "prompt": (
            "Строка в карточке «Образование» в приложении, когда делегат выключил «Сейчас "
            "учусь здесь», — появляется вместо вопросов про ВУЗ, курс и программу. Например: "
            "«Хорошо — про учёбу больше не спросим»."
        ),
        "default": "Хорошо — про учёбу больше не спросим.",
        "per_city": True,
    },
    "reg_composite_toggle_note_text": {
        "type": "text", "group": "reg_prompts", "label": "🎓 Сноска под карточкой (образование)",
        "prompt": (
            "Необязательная сноска мелким текстом под карточкой «Образование» в приложении. "
            "Например: «Если учишься в двух местах — укажи основное». Пусто (по умолчанию) — "
            "сноски нет."
        ),
        "default": "",
        "per_city": True,
    },
    "reg_repeatable_add_button_text": {
        "type": "text", "group": "reg_prompts", "label": "➕ Кнопка «Добавить ещё» (шаблон)",
        "prompt": (
            "Кнопка добавления ещё одного блока в вопросах-списках (проекты, опыт и т.п.). "
            "Вместо {noun} бот подставит, что добавляется, — например «проект». Например: «+ "
            "Добавить ещё {noun}»."
        ),
        "default": "+ Добавить ещё {noun}", "per_city": True,
    },
    "reg_composite_chat_check_heading_text": {
        "type": "text", "group": "reg_prompts", "label": "🎓 Заголовок сводки (образование, чат)",
        "prompt": (
            "Заголовок сводки ответов про образование в чате — делегат проверяет их, прежде "
            "чем идти дальше. Например: «Проверь образование»."
        ),
        "default": "Проверь образование",
        "per_city": True,
    },
    "reg_composite_chat_confirm_button_text": {
        "type": "text", "group": "reg_prompts", "label": "🎓 Кнопка «Всё верно» (образование, чат)",
        "prompt": (
            "Кнопка под сводкой «Проверь образование» в чате — делегат подтверждает, что всё "
            "верно. Например: «Всё верно»."
        ),
        "default": "Всё верно",
        "per_city": True,
    },
    "reg_composite_chat_fix_button_text": {
        "type": "text", "group": "reg_prompts", "label": "🎓 Кнопка «Исправить» (образование, чат)",
        "prompt": (
            "Кнопка под сводкой «Проверь образование» в чате — вернуться и поправить ответы. "
            "Например: «Исправить»."
        ),
        "default": "Исправить",
        "per_city": True,
    },
    # Phase 30 (30-04, A2-05, 30-UI-SPEC.md § «repeatable»): тексты повторяемого блока —
    # первый потребитель «Опыт и проекты» (`mini_portfolio`). Чат-ключи для плана 30-06.
    "reg_repeatable_item_label_text": {
        "type": "text", "group": "reg_prompts", "label": "➕ Заголовок блока (список блоков)",
        "prompt": (
            "Заголовок каждого добавленного блока (проект, опыт) в приложении. Вместо {n} бот"
            " подставит номер блока. Например: «Проект {n}»."
        ),
        "default": "Проект {n}", "per_city": True,
    },
    "reg_repeatable_edit_action_text": {
        "type": "text", "group": "reg_prompts", "label": "➕ Ссылка «Изменить» (список блоков)",
        "prompt": (
            "Ссылка в заголовке каждого добавленного блока (проект, опыт) в приложении — "
            "открывает его правку. Например: «Изменить»."
        ),
        "default": "Изменить",
        "per_city": True,
    },
    "reg_repeatable_chat_parity_note_text": {
        "type": "text", "group": "reg_prompts", "label": "➕ Сноска про чат (список блоков)",
        "prompt": (
            "Сноска мелким текстом под добавленными блоками (проекты, опыт) в приложении — "
            "напоминает, что в чате этот вопрос тоже можно пройти. Например: «В чате тот же "
            "шаг спрашивает «Добавить ещё? Да / Готово»»."
        ),
        "default": (
            "В чате тот же шаг спрашивает «Добавить ещё? Да / Готово» — способ ответить есть "
            "на любой поверхности."
        ),
        "per_city": True,
    },
    "reg_repeatable_chat_prompt_text": {
        "type": "text", "group": "reg_prompts", "label": "➕ «Добавить ещё?» (список блоков, чат)",
        "prompt": (
            "Вопрос бота в чате после каждого добавленного блока (проект, опыт) — добавить ли"
            " ещё. Например: «Добавить ещё?»"
        ),
        "default": "Добавить ещё?",
    },
    "reg_repeatable_chat_yes_button_text": {
        "type": "text", "group": "reg_prompts", "label": "➕ Кнопка «Да» (список блоков, чат)",
        "prompt": (
            "Кнопка под вопросом «Добавить ещё?» в чате — добавить ещё один блок. Например: "
            "«Да»."
        ),
        "default": "Да",
    },
    "reg_repeatable_chat_done_button_text": {
        "type": "text", "group": "reg_prompts", "label": "➕ Кнопка «Готово» (список блоков, чат)",
        "prompt": (
            "Кнопка под вопросом «Добавить ещё?» в чате — закончить список и перейти дальше. "
            "Например: «Готово»."
        ),
        "default": "Готово",
    },
    # Phase 30 (30-06, A2-05): два под-вопроса на блок в чате — «Название проекта?» →
    # «Опиши коротко» (30-CONTEXT.md § «Решения по итогам 30-RESEARCH.md», п.1). Ключей под эти
    # два вопроса не заводили планы 30-01/30-04 (там только «Добавить ещё?»/кнопки) — заводим
    # здесь, вместе с чат-хендлером, который их первым читает (Rule 2).
    "reg_repeatable_chat_title_prompt_text": {
        "type": "text", "group": "reg_prompts", "label": "➕ «Название» (список блоков, чат)",
        "prompt": (
            "Первый вопрос бота в чате про каждый блок — его название. Вместо {noun} бот "
            "подставит, что это за блок, — например «проект». Например: «Как называется этот "
            "{noun}?»"
        ),
        "default": "Как называется этот {noun}?",
    },
    "reg_repeatable_chat_description_prompt_text": {
        "type": "text", "group": "reg_prompts", "label": "➕ «Опиши коротко» (список блоков, чат)",
        "prompt": (
            "Второй вопрос бота в чате про каждый блок — короткое описание своими словами. "
            "Например: «Опиши коротко.»"
        ),
        "default": "Опиши коротко.",
    },
    # Phase 30 (30-05, задача 1, A2-07, 30-UI-SPEC.md § «Обзор перед отправкой»): группировка
    # ответов по трём разделам и свёртка пропущенного необязательного — постоянное поведение
    # обзора новой анкеты (без отдельных тумблеров, решение оркестратора 12.09).
    "reg_review_eyebrow_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "👀 Надпись над обзором",
        "prompt": (
            "Маленькая надпись над заголовком экрана проверки анкеты перед отправкой "
            "(приложение). Например: «Почти всё»."
        ),
        "default": "Почти всё",
    },
    "reg_review_title_text": {
        "type": "text", "group": "reg_prompts", "label": "👀 Заголовок обзора",
        "prompt": "Заголовок экрана обзора перед отправкой.",
        "default": "Проверь перед отправкой", "per_city": True,
    },
    "reg_review_summary_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "👀 Счётчик заполненности",
        "prompt": (
            "Строка на экране проверки анкеты перед отправкой. Бот подставит числа: {filled} "
            "— заполнено вопросов, {total} — всего, {skipped} — пропущено необязательных. "
            "Например: «{filled} из {total} заполнено, пропущено необязательных: {skipped}.»"
        ),
        "default": "{filled} из {total} заполнено, пропущено необязательных: {skipped}.",
    },
    "reg_review_group_about_text": {
        "type": "text", "group": "reg_prompts", "label": "👀 Название группы 1 (обзор)",
        "prompt": "Название первой группы шагов на обзоре.",
        "default": "О тебе", "per_city": True,
    },
    "reg_review_group_study_text": {
        "type": "text", "group": "reg_prompts", "label": "👀 Название группы 2 (обзор)",
        "prompt": "Название второй группы шагов на обзоре.",
        "default": "Учёба и опыт", "per_city": True,
    },
    "reg_review_group_event_text": {
        "type": "text", "group": "reg_prompts", "label": "👀 Название группы 3 (обзор)",
        "prompt": "Название третьей группы шагов на обзоре — для конференций правится на «Конференция».",
        "default": "Мероприятие", "per_city": True,
    },
    "reg_review_skipped_prefix_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "👀 Свёрнутая строка пропущенного",
        "prompt": (
            "Строка на экране проверки анкеты со списком пропущенных необязательных вопросов."
            " Вместо {list} бот подставит их названия через запятую. Например: «Пропущено "
            "необязательное: {list}»."
        ),
        "default": "Пропущено необязательное: {list}",
    },
    "reg_review_fill_action_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "👀 Действие «Заполнить»",
        "prompt": "Действие в свёрнутой строке — открывает первый пропущенный шаг.",
        "default": "Заполнить",
    },
    "reg_review_submit_button_text": {
        "type": "text", "group": "reg_prompts", "label": "👀 Кнопка отправки анкеты",
        "prompt": "Главная кнопка экрана обзора.",
        "default": "Отправить заявку", "per_city": True,
    },
    # Phase 30 (30-05, задача 1, A2-07, 30-UI-SPEC.md § «Экран статуса заявки»): три состояния —
    # на проверке / одобрена / отклонена. Причина отказа НЕ заводится ключом — рендерится
    # дословно из `users.reject_reason` (решение владельца №5, 30-CONTEXT.md), без подписи
    # менеджера; под текстом причины — только дата решения, форматированием фронта.
    "reg_status_review_badge_text": {
        "type": "text", "group": "reg_prompts", "label": "📨 Бейдж «на проверке» (статус)",
        "prompt": "Бейдж на плите экрана статуса, состояние «на проверке».",
        "default": "Заявка на проверке", "per_city": True,
    },
    "reg_status_review_title_text": {
        "type": "text", "group": "reg_prompts", "label": "📨 Заголовок «на проверке» (статус)",
        "prompt": (
            "Заголовок экрана заявки в приложении, пока анкета на проверке. Например: «Мы "
            "получили твою заявку»."
        ),
        "default": "Мы получили твою заявку", "per_city": True,
    },
    "reg_status_review_body_text": {
        "type": "text", "group": "reg_prompts", "label": "📨 Тело «на проверке» (статус)",
        "prompt": "Тело плиты экрана статуса, состояние «на проверке».",
        "default": "Обычно отвечаем за день. Напишем сюда же, в чат, — следить за экраном не нужно.",
        "per_city": True,
    },
    "reg_status_next_eyebrow_text": {
        "type": "text", "group": "reg_prompts", "label": "📨 Надпись «Что дальше» (статус)",
        "prompt": (
            "Маленькая надпись над списком «Что дальше» на экране заявки — и пока анкета на "
            "проверке, и после одобрения. Например: «Что дальше»."
        ),
        "default": "Что дальше", "per_city": True,
    },
    "reg_status_review_step1_title_text": {
        "type": "text", "group": "reg_prompts", "label": "📨 Шаг 1 заголовок (на проверке)",
        "prompt": "Заголовок первого шага «Что дальше», состояние «на проверке».",
        "default": "Менеджер читает анкету", "per_city": True,
    },
    "reg_status_review_step1_body_text": {
        "type": "text", "group": "reg_prompts", "label": "📨 Шаг 1 текст (на проверке)",
        "prompt": "Текст первого шага «Что дальше», состояние «на проверке».",
        "default": "Если чего-то не хватит — напишет в чат.", "per_city": True,
    },
    "reg_status_review_step2_title_text": {
        "type": "text", "group": "reg_prompts", "label": "📨 Шаг 2 заголовок (на проверке)",
        "prompt": "Заголовок второго шага «Что дальше», состояние «на проверке».",
        "default": "Придёт ответ в чат", "per_city": True,
    },
    "reg_status_review_step2_body_text": {
        "type": "text", "group": "reg_prompts", "label": "📨 Шаг 2 текст (на проверке)",
        "prompt": "Текст второго шага «Что дальше», состояние «на проверке».",
        "default": "Одобрение или отказ с причиной.", "per_city": True,
    },
    "reg_status_review_step3_title_text": {
        "type": "text", "group": "reg_prompts", "label": "📨 Шаг 3 заголовок (на проверке)",
        "prompt": "Заголовок третьего шага «Что дальше», состояние «на проверке».",
        "default": "После одобрения — оплата", "per_city": True,
        # Модуль оплаты выключен и своего текста нет — делегат видит этот вариант.
        "default_free": "После одобрения — детали",
    },
    "reg_status_review_step3_body_text": {
        "type": "text", "group": "reg_prompts", "label": "📨 Шаг 3 текст (на проверке)",
        "prompt": "Текст третьего шага «Что дальше», состояние «на проверке».",
        "default": "Тариф зависит от трека, реквизиты пришлём.", "per_city": True,
        # Модуль оплаты выключен и своего текста нет — делегат видит этот вариант.
        "default_free": "Программу и организационные детали пришлём в чат.",
    },
    "reg_status_edit_button_text": {
        "type": "text", "group": "reg_prompts", "label": "📨 Кнопка «Изменить анкету» (статус)",
        "prompt": "Вторичная кнопка экрана статуса — только пока разрешена правка после отправки.",
        "default": "Изменить анкету", "per_city": True,
    },
    "reg_status_approved_badge_text": {
        "type": "text", "group": "reg_prompts", "label": "✅ Бейдж «одобрена» (статус)",
        "prompt": "Бейдж на плите экрана статуса, состояние «одобрена».",
        "default": "Заявка одобрена", "per_city": True,
    },
    "reg_status_approved_title_text": {
        "type": "text", "group": "reg_prompts", "label": "✅ Заголовок «одобрена» (статус)",
        "prompt": (
            "Заголовок экрана заявки в приложении после одобрения. Вместо {имя} бот подставит"
            " имя делегата. Например: «Ты в деле, {имя}!»"
        ),
        "default": "Ты в деле, {имя}!", "per_city": True,
    },
    "reg_status_approved_body_text": {
        "type": "text", "group": "reg_prompts", "label": "✅ Тело «одобрена» (статус)",
        "prompt": "Тело плиты экрана статуса, состояние «одобрена». {дата}/{город} — из данных мероприятия.",
        "default": "Осталось оплатить участие — и увидимся {дата} в {город}.", "per_city": True,
        # Модуль оплаты выключен и своего текста нет — делегат видит этот вариант.
        "default_free": "Ждём тебя {дата} в {город}.",
    },
    "reg_status_payment_due_label_text": {
        "type": "text", "group": "reg_prompts", "label": "✅ Заголовок карточки оплаты (статус)",
        "prompt": "Заголовок карточки оплаты — {дата} подставляет срок из платёжного модуля.",
        "default": "Оплата до {дата}", "per_city": True,
    },
    "reg_status_payment_reminder_note_text": {
        "type": "text", "group": "reg_prompts", "label": "✅ Подсказка под суммой (статус)",
        "prompt": "Подсказка под суммой в карточке оплаты.",
        "default": "Напомним за 3 дня и за день до срока.", "per_city": True,
    },
    "reg_status_approved_step1_title_text": {
        "type": "text", "group": "reg_prompts", "label": "✅ Шаг 1 заголовок (одобрена)",
        "prompt": "Заголовок первого шага «Что дальше», состояние «одобрена».",
        "default": "Оплати участие", "per_city": True,
        # Модуль оплаты выключен и своего текста нет — делегат видит этот вариант.
        "default_free": "Следи за новостями в боте",
    },
    "reg_status_approved_step1_body_text": {
        "type": "text", "group": "reg_prompts", "label": "✅ Шаг 1 текст (одобрена)",
        "prompt": "Текст первого шага «Что дальше», состояние «одобрена».",
        "default": "Реквизиты и чек — в одном экране.", "per_city": True,
        # Модуль оплаты выключен и своего текста нет — делегат видит этот вариант.
        "default_free": "Программу и детали пришлём сюда же, в чат.",
    },
    "reg_status_approved_step2_title_text": {
        "type": "text", "group": "reg_prompts", "label": "✅ Шаг 2 заголовок (одобрена)",
        "prompt": "Заголовок второго шага «Что дальше», состояние «одобрена».",
        "default": "Пришли чек", "per_city": True,
        # Модуль оплаты выключен и своего текста нет — делегат видит этот вариант.
        "default_free": "Позови друзей",
    },
    "reg_status_approved_step2_body_text": {
        "type": "text", "group": "reg_prompts", "label": "✅ Шаг 2 текст (одобрена)",
        "prompt": "Текст второго шага «Что дальше», состояние «одобрена».",
        "default": "Менеджер подтвердит за день.", "per_city": True,
        # Модуль оплаты выключен и своего текста нет — делегат видит этот вариант.
        "default_free": "Поделись своей ссылкой-приглашением из бота.",
    },
    "reg_status_approved_step3_title_text": {
        "type": "text", "group": "reg_prompts", "label": "✅ Шаг 3 заголовок (одобрена)",
        "prompt": "Заголовок третьего шага «Что дальше», состояние «одобрена».",
        "default": "Собирай баллы до старта", "per_city": True,
    },
    "reg_status_approved_step3_body_text": {
        "type": "text", "group": "reg_prompts", "label": "✅ Шаг 3 текст (одобрена)",
        "prompt": "Текст третьего шага «Что дальше», состояние «одобрена».",
        "default": "Задания уже открыты.", "per_city": True,
    },
    "reg_status_pay_button_text": {
        "type": "text", "group": "reg_prompts", "label": "✅ Главная кнопка (одобрена)",
        "prompt": "Главная кнопка экрана статуса, состояние «одобрена».",
        "default": "Оплатить участие", "per_city": True,
    },
    "reg_status_rejected_badge_text": {
        "type": "text", "group": "reg_prompts", "label": "🚫 Бейдж «отклонена» (статус)",
        "prompt": "Бейдж на плите экрана статуса, состояние «отклонена».",
        "default": "Заявка отклонена", "per_city": True,
    },
    "reg_status_rejected_title_text": {
        "type": "text", "group": "reg_prompts", "label": "🚫 Заголовок «отклонена» (статус)",
        "prompt": (
            "Заголовок экрана заявки в приложении после отказа. Например: «В этот раз не "
            "получилось»."
        ),
        "default": "В этот раз не получилось", "per_city": True,
    },
    "reg_status_rejected_body_text": {
        "type": "text", "group": "reg_prompts", "label": "🚫 Тело «отклонена» (статус)",
        "prompt": "Тело плиты экрана статуса, состояние «отклонена».",
        "default": "Это не навсегда: можно поправить анкету и подать её заново.", "per_city": True,
    },
    "reg_status_reason_eyebrow_text": {
        "type": "text", "group": "reg_prompts", "label": "🚫 Надпись «Причина» (статус)",
        "prompt": (
            "Маленькая надпись над причиной отказа на экране заявки. Саму причину делегат "
            "видит дословно — как её написал менеджер при отказе. Например: «Причина»."
        ),
        "default": "Причина", "per_city": True,
    },
    "reg_status_fix_eyebrow_text": {
        "type": "text", "group": "reg_prompts", "label": "🚫 Надпись «Что поправить» (статус)",
        "prompt": (
            "Маленькая надпись над списком того, что делегату нужно поправить в заявке. "
            "Например: «Что поправить»."
        ),
        "default": "Что поправить", "per_city": True,
    },
    "reg_status_saved_answers_label_text": {
        "type": "text", "group": "reg_prompts", "label": "🚫 «Остальные ответы сохранены» (статус)",
        "prompt": "Строка-подтверждение под списком проблемных полей.",
        "default": "Остальные ответы сохранены", "per_city": True,
    },
    "reg_status_resubmit_button_text": {
        "type": "text", "group": "reg_prompts", "label": "🚫 Главная кнопка (отклонена)",
        "prompt": "Главная кнопка экрана статуса, состояние «отклонена».",
        "default": "Поправить и подать заново", "per_city": True,
    },
    # Phase 30 (30-05, задача 1, A2-07, 30-UI-SPEC.md § «Плита статуса на хабе»): короткая
    # плита-ссылка на #/status, та же плита, что hub hero (30-CONTEXT.md решение оркестратора
    # п.1 — точное место подтверждается на первом UAT, план не блокирует).
    "reg_status_tile_review_text": {
        "type": "text", "group": "reg_prompts", "label": "🏠 Плита хаба «на проверке»",
        "prompt": "Однострочный текст плиты статуса на хабе, состояние «на проверке».",
        "default": "Заявка на проверке", "per_city": True,
    },
    "reg_status_tile_approved_text": {
        "type": "text", "group": "reg_prompts", "label": "🏠 Плита хаба «одобрена»",
        "prompt": "Текст плиты статуса на хабе, состояние «одобрена». {дата} подставляет срок оплаты.",
        "default": "Одобрена · оплати до {дата}", "per_city": True,
    },
    "reg_status_tile_rejected_text": {
        "type": "text", "group": "reg_prompts", "label": "🏠 Плита хаба «отклонена»",
        "prompt": "Текст плиты статуса на хабе, состояние «отклонена».",
        "default": "Отклонена · поправь и подай снова", "per_city": True,
    },
    # Phase 30 (30-05, задача 1, A2-07, 30-UI-SPEC.md § «Настройки в шапке анкеты»): поповер
    # темы/языка/вибрации — клиентские override поверх системной темы/тумблера менеджера,
    # в БД не пишутся (кроме языка — существующий механизм фазы 27, `users.lang`).
    "reg_header_settings_theme_label_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "⚙️ Заголовок группы «Оформление»",
        "prompt": "Заголовок группы сегментов темы в поповере настроек шапки анкеты.",
        "default": "Оформление",
    },
    "reg_header_settings_theme_auto_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "⚙️ Сегмент темы «Как в Телеграме»",
        "prompt": (
            "Вариант оформления в меню настроек приложения — светлая или тёмная тема, как в "
            "самом Telegram. Например: «Как в Телеграме»."
        ),
        "default": "Как в Телеграме",
    },
    "reg_header_settings_theme_dark_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "⚙️ Сегмент темы «Тёмная»",
        "prompt": "Опция 2 сегмента темы.",
        "default": "Тёмная",
    },
    "reg_header_settings_theme_light_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "⚙️ Сегмент темы «Светлая»",
        "prompt": "Опция 3 сегмента темы.",
        "default": "Светлая",
    },
    "reg_header_settings_lang_label_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "⚙️ Заголовок группы «Язык анкеты»",
        "prompt": (
            "Заголовок выбора языка в меню настроек приложения — виден, только когда включён "
            "английский язык анкеты. Например: «Язык анкеты»."
        ),
        "default": "Язык анкеты",
    },
    "reg_header_settings_haptics_label_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "⚙️ Заголовок группы «Вибрация»",
        "prompt": "Заголовок группы вибрации в поповере настроек шапки анкеты.",
        "default": "Вибрация",
    },
    "reg_header_settings_haptics_on_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "⚙️ Сегмент вибрации «Вкл»",
        "prompt": (
            "Кнопка «вибрация включена» в меню настроек приложения. Например: «Вкл»."
        ),
        "default": "Вкл",
    },
    "reg_header_settings_haptics_off_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "⚙️ Сегмент вибрации «Выкл»",
        "prompt": (
            "Кнопка «вибрация выключена» в меню настроек приложения. Например: «Выкл»."
        ),
        "default": "Выкл",
    },
    "reg_header_settings_scope_note_text": {
        "per_city": True,
        "type": "text", "group": "reg_prompts", "label": "⚙️ Пояснение внизу поповера настроек",
        "prompt": "Пояснение внизу поповера настроек шапки анкеты.",
        "default": (
            "Меняет только эту анкету у тебя. На ответы и на то, что видит менеджер, не влияет."
        ),
    },
    "registration_mode": {
        "type": "enum", "group": "toggles", "label": "📝 Форма регистрации",
        "options": ["short", "full"],
        # Слово в слово с handlers/settings/admin_settings.py::_enum_human_label (сейчас читает отсюда).
        "option_labels": {"short": "⚡ Краткая", "full": "📋 Полная"},
        "prompt": None, "default": "short",
        "per_city": True,
    },
    "pending_notify_mode": {
        "type": "enum", "group": "toggles", "label": "🔔 О новых заявках",
        "options": ["instant", "batched"],
        "option_labels": {"instant": "О каждой", "batched": "Сводкой по таймеру"},
        "prompt": None, "default": "batched",
        "per_city": True,
    },
    "full_approval": {
        "type": "enum", "group": "toggles", "label": "✅ Модерация (полная форма)",
        "options": ["manual", "auto"],
        "option_labels": {"manual": "Вручную", "auto": "Автоматически"},
        "prompt": None, "default": "manual",
        "per_city": True,
    },
    "short_approval": {
        "type": "enum", "group": "toggles", "label": "✅ Модерация (краткая форма)",
        "options": ["manual", "auto"],
        "option_labels": {"manual": "Вручную", "auto": "Автоматически"},
        "prompt": None, "default": "auto",
        "per_city": True,
    },
    "party_approval": {
        "type": "enum", "group": "toggles", "label": "✅ Модерация вечеринки",
        "options": ["manual", "auto"],
        "option_labels": {"manual": "Вручную", "auto": "Автоматически"},
        "prompt": None, "default": "manual",
        "per_city": True,
    },
    # Phase 07.1 (CITY-01): master gate for the city-selection screen/deep-links. Type
    # "enum" (NOT "toggle" — REG_DEFAULTS/preset auto-overwrite only "toggle"-typed keys,
    # see handlers/registration.py REG_DEFAULTS + handlers/admin.py preset loop). Default
    # "off" — deploying this plan changes nothing for anyone; a manager flips it on later.
    "event_city_enabled": {
        "type": "enum", "group": "toggles", "label": "🏙 Выбор города мероприятия",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    # Phase 17.1 (17.1-03, schema-completeness): гейт предотбора по Google-таблице
    # (VERIF-01/02). Тип "enum" on/off, НЕ "toggle" — по той же причине, что и
    # event_city_enabled выше (toggle-тип зарезервирован за reg_q_* и переписывается пресетом).
    # Дефолт "off" = прежний `get_setting("preselect_enabled") or "off"`. Кнопка-переключатель
    # на лендинге настроек — `toggle_preselect_enabled` (handlers/settings/admin_settings.py).
    "preselect_enabled": {
        "type": "enum", "group": "toggles", "label": "🎯 Предотбор по таблице",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },

    # Правка 15.09 (владелец, «привязка через личку админа»): главный тумблер учёта чата
    # делегатов. Дефолт "off" — пока менеджер не включил его и не привязал чат, поведение
    # бота не меняется ничем. Кнопка-переключатель — строка ("toggle", …) раздела
    # «🔧 Управление» (`toggle_chat_tracking_enabled`, `handlers/settings/admin_settings.py`); экран
    # «💬 Чат» снесён целиком, привязка чата теперь идёт через личку (`handlers/chat/group_chat.py`).
    "chat_tracking_enabled": {
        "type": "enum", "group": "toggles", "label": "💬 Учёт чата делегатов",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },

    # Phase 8 (ROLE-02, D-09/D-10): role -> capability matrix + per-role kill switch.
    # `role_caps_<role>` is `type: "list"` (one capability per line, or `;`-separated —
    # same idiom as source_options/city_options); the `_parse_setting` list branch already
    # returns `list(default)` on empty raw, so no new parsing machinery is needed.
    # `role_<role>_enabled` is `type: "enum"` (NOT "toggle") — byte-identical to
    # payment_enabled/consent_enabled/party_enabled, so it plugs into the existing generic
    # `_toggle_module_setting` helper (reads get_setting_typed(key) == "on") with zero
    # conversion at the call site (see 08-01-PLAN.md Task 2 discretion note).
    # Quick 260813: экран «✏️ Права роли» — чекбоксы (handlers/access/admin_roles.py::show_role_caps),
    # не набор кода текстом. Этот prompt здесь не показывается ни в одном живом экране (ключ
    # исключён из редактируемых в Mini App и в общем settings_edit — своя поверхность правки),
    # оставлен человекочитаемым на случай ручного просмотра реестра.
    **{
        f"role_caps_{role}": {
            "type": "list", "group": "roles", "label": f"Права роли {meta['label']}",
            "prompt": "Выберите действия на экране «Роли и доступы».",
            "default": list(meta["default_caps"]),
        } for role, meta in NEW_ROLES.items()
    },
    **{
        f"role_{role}_enabled": {
            "type": "enum", "group": "roles", "label": f"Роль «{meta['label']}»",
            "options": ["on", "off"], "prompt": None, "default": "on",
        } for role, meta in NEW_ROLES.items()
    },
    "role_caps_reg_manager": {
        "type": "list", "group": "roles", "label": "🛂 Права роли: Менеджер регистраций",
        "prompt": (
            "Отмечайте права галочками в боте: 🔧 Управление → «👥 Роли и доступы» → "
            "«✏️ Права роли: 🛂 Менеджер регистраций»."
        ),
        "default": ["moderate_reg", "moderate_receipts"],
    },
    "role_caps_game_manager": {
        "type": "list", "group": "roles", "label": "🎮 Права роли: Менеджер геймификации",
        "prompt": (
            "Отмечайте права галочками в боте: 🔧 Управление → «👥 Роли и доступы» → "
            "«✏️ Права роли: 🎮 Менеджер геймификации»."
        ),
        "default": ["moderate_game"],
    },
    # Quick 260919 (ln7): третья роль — 📊 Менеджер статистики, единственное право «stats».
    "role_caps_stats_manager": {
        "type": "list", "group": "roles", "label": "📊 Права роли: Менеджер статистики",
        "prompt": (
            "Отмечайте права галочками в боте: 🔧 Управление → «👥 Роли и доступы» → "
            "«✏️ Права роли: 📊 Менеджер статистики»."
        ),
        "default": ["stats"],
    },
    "role_reg_manager_enabled": {
        "type": "enum", "group": "roles", "label": "🛂 Роль «Менеджер регистраций»",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "role_game_manager_enabled": {
        "type": "enum", "group": "roles", "label": "🎮 Роль «Менеджер геймификации»",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "role_stats_manager_enabled": {
        "type": "enum", "group": "roles", "label": "📊 Роль «Менеджер статистики»",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    # Идея №5 бэклога чек-ина: роль «Волонтёр форума» — держит ровно `checkin`, тот же формат
    # реестра, что у трёх ролей выше (список прав + отдельный тумблер «роль вкл/выкл»).
    "role_caps_volunteer": {
        "type": "list", "group": "roles", "label": "🎗 Права роли: Волонтёр форума",
        "prompt": (
            "Отмечайте права галочками в боте: 🔧 Управление → «👥 Роли и доступы» → "
            "«✏️ Права роли: 🎗 Волонтёр форума»."
        ),
        "default": ["checkin"],
    },
    "role_volunteer_enabled": {
        "type": "enum", "group": "roles", "label": "🎗 Роль «Волонтёр форума»",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "role_caps_reg_volunteer": {
        "type": "list", "group": "roles", "label": "🎗 Права роли: Волонтёр регистрации",
        "prompt": (
            "Отмечайте права галочками в боте: 🔧 Управление → «👥 Роли и доступы» → "
            "«✏️ Права роли: 🎗 Волонтёр регистрации»."
        ),
        "default": ["checkin", "checkin_approve"],
    },
    "role_reg_volunteer_enabled": {
        "type": "enum", "group": "roles", "label": "🎗 Роль «Волонтёр регистрации»",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    # Роль маркетолога: только ссылки с метками и счётчики заявок по ним (handlers/access/admin_caps.py).
    "role_caps_marketing_manager": {
        "type": "list", "group": "roles", "label": "📣 Права роли: Маркетинг (метки)",
        "prompt": (
            "Отмечайте права галочками в боте: 🔧 Управление → «👥 Роли и доступы» → "
            "«✏️ Права роли: 📣 Маркетинг (метки)»."
        ),
        "default": ["source_links"],
    },
    "role_marketing_manager_enabled": {
        "type": "enum", "group": "roles", "label": "📣 Роль «Маркетинг (метки)»",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    # Второй владелец: все права админки. Дефолт — ссылка на ALL_CAPABILITIES, не второй список.
    "role_caps_owner": {
        "type": "list", "group": "roles", "label": "👑 Права роли: Второй владелец",
        "prompt": (
            "Отмечайте права галочками в боте: 🔧 Управление → «👥 Роли и доступы» → "
            "«✏️ Права роли: 👑 Второй владелец»."
        ),
        "default": _AllCapabilitiesDefault(),
    },
    "role_owner_enabled": {
        "type": "enum", "group": "roles", "label": "👑 Роль «Второй владелец»",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },

    # ── Phase 09.1 (A): "game" group ("🎮 Геймификация") ────────────────────────────────
    # Every text the free-form submission flow shows a delegate/manager, editable without
    # touching code (CLAUDE.md «мы делаем фулл редактируемого бота»). Defaults are byte-for-
    # byte the literals that used to live in handlers/user_actions.py (_GS_PROOF_PROMPTS +
    # the hardcoded "Принято!.." string) -- moving them here is a no-op for existing behavior.
    "game_proof_prompt_photo": {
        "type": "text", "group": "game", "label": "🎮 Промпт: фото/скрин",
        "prompt": (
            "Что увидит делегат, если задание просит только фото/скрин (единственный "
            "отмеченный тип подтверждения). Оставьте пустым — вернётся текст по умолчанию."
        ),
        "default": "Пришли скриншот/фото:",
        "per_city": True,
    },
    "game_proof_prompt_pdf": {
        "type": "text", "group": "game", "label": "🎮 Промпт: файл",
        "prompt": (
            "Что увидит делегат, если задание просит только файл (единственный отмеченный "
            "тип подтверждения). Оставьте пустым — вернётся текст по умолчанию."
        ),
        "default": "Пришли файл (PDF):",
        "per_city": True,
    },
    "game_proof_prompt_text": {
        "type": "text", "group": "game", "label": "🎮 Промпт: текст",
        "prompt": (
            "Что увидит делегат, если задание просит только текст (единственный отмеченный "
            "тип подтверждения). Оставьте пустым — вернётся текст по умолчанию."
        ),
        "default": "Напиши текстом:",
        "per_city": True,
    },
    "game_proof_prompt_link": {
        "type": "text", "group": "game", "label": "🎮 Промпт: ссылка",
        "prompt": (
            "Что увидит делегат, если задание просит только ссылку (единственный отмеченный "
            "тип подтверждения). Оставьте пустым — вернётся текст по умолчанию."
        ),
        "default": "Пришли ссылку:",
        "per_city": True,
    },
    "game_proof_prompt_any": {
        "type": "text", "group": "game", "label": "🎮 Промпт: несколько типов / не важно",
        "prompt": (
            "Что увидит делегат, если задание не сужает тип подтверждения (ни одного "
            "отмеченного типа) или просит сразу несколько. Оставьте пустым — вернётся "
            "текст по умолчанию."
        ),
        "default": "Пришли подтверждение:",
        "per_city": True,
    },
    "game_proof_done_hint": {
        "type": "text", "group": "game", "label": "🎮 Подсказка «жми Готово»",
        "prompt": (
            "Строка, которая всегда добавляется в конец промпта сдачи — объясняет "
            "делегату, что финализирует сдачу только кнопка «✅ Готово», не таймаут."
        ),
        "default": "Когда всё прислал — нажми «✅ Готово».",
        "per_city": True,
    },
    "game_proof_done_button": {
        "type": "text", "group": "game", "label": "🎮 Подпись кнопки «Готово»",
        "prompt": "Текст инлайн-кнопки, которой делегат финализирует сдачу.",
        "default": "✅ Готово",
        "per_city": True,
    },
    "game_proof_empty_hint": {
        "type": "text", "group": "game", "label": "🎮 Подсказка: пустая сдача",
        "prompt": (
            "Всплывающая подсказка, если делегат жмёт «Готово» до того, как прислал "
            "хоть одну часть — единственная серверная валидация сдачи."
        ),
        "default": "Сначала пришли хотя бы одну часть — фото, файл, текст или ссылку.",
        "per_city": True,
    },
    "game_submit_accepted_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "game", "label": "🎮 Текст «Принято!»",
        "prompt": "Что увидит делегат сразу после успешной финализации сдачи.",
        "default": "Принято! Менеджер проверит и начислит баллы.",
        "per_city": True,
    },
    # Phase 16 (16-02, GAME-UI-02): Экран 3 -- одно служебное сообщение-счётчик сдачи,
    # редактируемое на каждую часть, и кнопка «Убрать последнее» на нём.
    "game_proof_collected_template": {
        "type": "text", "group": "game", "label": "🎮 Счётчик сдачи: шаблон",
        "prompt": (
            "Служебное сообщение под просьбой прислать выполнение задания — бот обновляет его"
            " на каждую присланную часть. Подставляются: {count} — сколько частей уже "
            "собрано, {breakdown} — разбивка по видам (например «📸2 ✍️1»). Пример: «Частей: "
            "{count} · {breakdown}»."
        ),
        "default": "Частей: {count} · {breakdown}",
        "per_city": True,
    },
    "game_proof_remove_last_button": {
        "type": "text", "group": "game", "label": "🎮 Кнопка «Убрать последнее»",
        "prompt": (
            "Текст инлайн-кнопки на счётчике сдачи, которой делегат убирает последнюю "
            "присланную часть из черновика (до нажатия «✅ Готово»)."
        ),
        "default": "🗑 Убрать последнее",
        "per_city": True,
    },

    # Phase 14 (GAME-10): resubmit-limit after rejection, int precedent =
    # pending_reminder_interval above.
    "game_resubmit_limit": {
        "type": "int", "group": "game", "label": "🔁 Лимит перезаливов после отклонения",
        "prompt": (
            "Сколько раз делегат может переотправить сдачу после отклонения по ОДНОМУ "
            "заданию. Счёт ведётся по паре «задание + делегат».\n\n"
            "Примеры:\n0 = без лимита (по умолчанию)\n"
            "2 = после двух отклонений бот попросит делегата написать менеджеру\n\n"
            "Меняется на лету, перезапуск не нужен."
        ),
        "default": 0,
        "per_city": True,
    },

    # Quick 260819-gtl (CONTEXT.md decision 8): title/photo wizard step prompts — new keys,
    # same group "game". Old tasks (title IS NULL) fall back to task_title()'s auto-derived
    # first line, never these prompts (prompts are shown only while CREATING/editing a task).
    "game_task_title_prompt": {
        "type": "text", "group": "game", "label": "🎮 Промпт: название задания",
        "prompt": (
            "Первый шаг визарда создания задания — просит короткое название (1–60 символов, "
            "переносы строк заменяются на пробел)."
        ),
        "default": "Название задания (коротко, до 60 символов):",
        "per_city": True,
    },
    "game_task_photo_prompt": {
        "type": "text", "group": "game", "label": "🎮 Промпт: фото-обложка задания",
        "prompt": (
            "Шаг визарда после описания задания — просит фото-обложку или пропуск. "
            "Показывается и при создании, и при замене фото у существующего задания."
        ),
        "default": "📷 Пришли фото-обложку или нажми ⏭ Пропустить.",
        "per_city": True,
    },

    # Phase 16 (16-03, GAME-UI-03): менеджерские экраны заданий — заголовок превью «как видит
    # делегат» (карточка правки существующего задания), заголовок и кнопка публикации на
    # финальном шаге визарда создания.
    "game_task_preview_intro": {
        "type": "text", "group": "game", "label": "🎮 Превью задания: заголовок",
        "prompt": (
            "Первая строка экрана «👁 Как видит делегат» в карточке правки задания — под ней "
            "идёт карточка задания ровно в том виде, в каком её увидит делегат."
        ),
        "default": "👁 Так увидит делегат в списке заданий:",
        "per_city": True,
    },
    "game_wizard_preview_title": {
        "type": "text", "group": "game", "label": "🎮 Визард: заголовок превью",
        "prompt": (
            "Первая строка финального шага создания задания (перед карточкой «как увидит "
            "делегат» и кнопкой публикации). Поддерживается HTML."
        ),
        "default": "👁 <b>Так увидит делегат</b>",
        "per_city": True,
    },
    "game_wizard_publish_btn": {
        "type": "text", "group": "game", "label": "🎮 Визард: кнопка публикации",
        "prompt": "Подпись кнопки, которой менеджер публикует новое задание на финальном шаге.",
        "default": "✅ Опубликовать",
        "per_city": True,
    },

    # Phase 16 (16-01, GAME-UI-01): RU-подписи категорий (единственный источник —
    # domain/game/labels.py::category_label; коды GAME_CATEGORIES в БД не меняются) + тексты
    # редизайна экранов «🎯 Задания»/«🪙 Баланс».
    "game_category_label_light": {
        "type": "text", "group": "game", "label": "🎮 Категория «Light» (RU)",
        "prompt": "Как категория «Light» подписывается делегату в списке заданий и карточке.",
        "default": "Лёгкое",
        "per_city": True,
    },
    "game_category_label_medium": {
        "type": "text", "group": "game", "label": "🎮 Категория «Medium» (RU)",
        "prompt": "Как категория «Medium» подписывается делегату в списке заданий и карточке.",
        "default": "Среднее",
        "per_city": True,
    },
    "game_category_label_hard": {
        "type": "text", "group": "game", "label": "🎮 Категория «Hard» (RU)",
        "prompt": "Как категория «Hard» подписывается делегату в списке заданий и карточке.",
        "default": "Сложное",
        "per_city": True,
    },
    "game_category_label_referral": {
        "type": "text", "group": "game", "label": "🎮 Категория «Referral» (RU)",
        "prompt": "Как категория «Referral» подписывается делегату в списке заданий и карточке.",
        "default": "Реферальное",
        "per_city": True,
    },
    "game_category_label_special": {
        "type": "text", "group": "game", "label": "🎮 Категория «Special» (RU)",
        "prompt": "Как категория «Special» подписывается делегату в списке заданий и карточке.",
        "default": "Особое",
        "per_city": True,
    },
    "game_task_list_empty": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "game", "label": "🎮 Список заданий: пусто",
        "prompt": "Что видит делегат в «🎯 Задания», если активных заданий сейчас нет.",
        "default": "Активных заданий сейчас нет. Загляни попозже!",
        "per_city": True,
    },
    "game_task_list_page_label": {
        "type": "text", "group": "game", "label": "🎮 Список заданий: подпись страницы",
        "prompt": (
            "Заголовок страницы списка заданий, когда заданий больше одной страницы.\n\n"
            "Подставляются:\n{page} — номер текущей страницы\n{total} — всего страниц\n\n"
            "Слова в фигурных скобках не удалять — бот сам подставит значения."
        ),
        "default": "стр. {page}/{total}",
        "per_city": True,
    },
    "game_task_detail_status_label": {
        "type": "text", "group": "game", "label": "🎮 Карточка задания: статус",
        "prompt": (
            "Строка статуса в карточке задания.\n\n"
            "Подставляется:\n"
            "{status} — готовая фраза статуса на русском (включая «· попытка K из N», если "
            "применимо)\n\n"
            "Слово в фигурных скобках не удалять."
        ),
        "default": "Статус: {status}",
        "per_city": True,
    },
    "balance_screen_header": {
        "type": "text", "group": "game", "label": "🪙 Баланс: заголовок",
        "prompt": (
            "Заголовок экрана «🪙 Баланс».\n\nПодставляются:\n{balance} — текущий баланс\n"
            "{rank} — место в общем рейтинге («—», если у делегата ещё нет ни одной операции)\n"
            "{total} — сколько всего человек в рейтинге\n\nСлова в фигурных скобках не удалять."
        ),
        "default": "🪙 Баланс: {balance} баллов\nМесто в общем рейтинге: {rank} из {total}",
        "per_city": True,
    },
    "balance_history_empty": {
        "type": "text", "group": "game", "label": "🪙 Баланс: пустая история",
        "prompt": "Что видит делегат на экране баланса, если у него ещё не было ни одной операции.",
        "default": "Пока не было ни одной операции.",
        "per_city": True,
    },
    "balance_source_manual_label": {
        "type": "text", "group": "game", "label": "🪙 Баланс: подпись источника «вручную»",
        "prompt": "Подпись источника операции в истории баланса, когда причина не указана и баллы начислены/списаны вручную менеджером.",
        "default": "вручную",
        "per_city": True,
    },
    "balance_source_task_label": {
        "type": "text", "group": "game", "label": "🪙 Баланс: подпись источника «задание»",
        "prompt": "Подпись источника операции в истории баланса, когда причина не указана и баллы начислены за задание.",
        "default": "задание",
        "per_city": True,
    },
    # Phase 32 (32-06, D-36): третий источник монет рядом с manual/task — авто-начисление
    # амбассадору за одобренного приглашённого (claim_referral_credit, план 32-01).
    "balance_source_referral_label": {
        "type": "text", "group": "game", "label": "🪙 Баланс: подпись источника «приглашённый»",
        "prompt": "Подпись источника операции в истории баланса, когда баллы начислены автоматически за одобренного приглашённого амбассадором.",
        "default": "за приглашённого",
        "per_city": True,
    },

    # Phase 17.1 (17.1-01): экраны «🏆 Рейтинг», «📜 История монет» и рефералка — последние
    # делегатские тексты монетного блока, остававшиеся литералами в handlers/user_actions.py.
    # Группа та же, "game": менеджер правит весь монетный блок в одном месте.
    # Phase 17.1 (17.1-01): RU-подписи типов подтверждения — зеркально game_category_label_*
    # выше (единственный источник — domain/game/labels.py::proof_types_label; коды
    # GAME_PROOF_TYPES в БД не меняются). Админская копия
    # handlers/game/admin_gamification.py::_proof_types_label остаётся литеральной до 16-03,
    # который репойнтит её на game_labels (не в скоупе).
    "game_proof_type_label_photo": {
        "type": "text", "group": "game", "label": "🎮 Тип подтверждения «фото» (RU)",
        "prompt": "Как тип подтверждения «фото/скриншот» подписывается делегату в карточке задания.",
        "default": "📷 Скриншот/фото",
        "per_city": True,
    },
    "game_proof_type_label_pdf": {
        "type": "text", "group": "game", "label": "🎮 Тип подтверждения «PDF» (RU)",
        "prompt": "Как тип подтверждения «PDF-файл» подписывается делегату в карточке задания.",
        "default": "📄 PDF",
        "per_city": True,
    },
    "game_proof_type_label_text": {
        "type": "text", "group": "game", "label": "🎮 Тип подтверждения «текст» (RU)",
        "prompt": "Как тип подтверждения «текст» подписывается делегату в карточке задания.",
        "default": "✍️ Текст",
        "per_city": True,
    },
    "game_proof_type_label_link": {
        "type": "text", "group": "game", "label": "🎮 Тип подтверждения «ссылка» (RU)",
        "prompt": "Как тип подтверждения «ссылка» подписывается делегату в карточке задания.",
        "default": "🔗 Ссылка",
        "per_city": True,
    },
    "game_proof_type_unspecified_text": {
        "type": "text", "group": "game", "label": "🎮 Тип подтверждения не задан",
        "prompt": (
            "Что стоит в строке «Нужно прислать: …», если у задания не выбран ни один тип "
            "подтверждения (принимается что угодно)."
        ),
        "default": "не важно",
        "per_city": True,
    },
    "game_task_overdue_hint_text": {
        "type": "text", "group": "game", "label": "⏰ Карточка задания: срок вышел",
        "prompt": (
            "Строка в карточке задания, когда дедлайн уже прошёл. Дедлайн мягкий: сдать "
            "задание всё ещё можно, решение по баллам остаётся за менеджером."
        ),
        "default": "⏰ Срок вышел — отправить можно, баллы решит менеджер",
        "per_city": True,
    },
    # Магазин баллов: бронь делегатом («Взять», код выдачи, «🎫 Мои брони», уведомления со стойки).
    "shop_take_button_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: кнопка «Забронировать»",
        "prompt": "Кнопка брони под витриной. Баллы — стоимость брони, списываются сейчас, на стойке повторно не списываются.\n\nПодставляются:\n{title} — товар\n{price} — цена в баллах",
        "default": "🛒 Забронировать: {title} · {price}",
        "placeholders": {"title": "товар", "price": "цена в баллах"},
        "per_city": True,
    },
    "shop_reserve_hint_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: подсказка про бронь",
        "prompt": "Строка внизу витрины, когда включена «Бронь делегатом».",
        "default": "«Забронировать» списывает стоимость брони сейчас — на стойке повторно не спишем. Выдача без брони списывает баллы при выдаче. Код и QR — в «🎫 Мои брони».",
        "per_city": True,
    },
    "shop_hours_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: часы работы",
        "prompt": (
            "Строка на витрине у делегата: до скольки открыт шоп и где он. "
            "Пусто — строку не показываем.\n\n"
            "Пример: Юлид-шоп открыт 10:00–18:00, 1 этаж у гардероба."
        ),
        "default": "",
        "per_city": True,
    },
    "shop_take_confirm_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: подтверждение брони",
        "prompt": "Вопрос перед списанием баллов за товар.\n\nПодставляются:\n{title} — товар\n{price} — цена в баллах\n{left} — сколько баллов останется",
        "default": "Бронь «{title}»: спишем {price} баллов сейчас — это стоимость брони, не оплата на стойке.\nОстанется {left}. На стойке повторно не спишем.",
        "placeholders": {"price": "цена в баллах", "title": "товар", "left": "сколько баллов останется"},
        "per_city": True,
    },
    "shop_take_confirm_button_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: кнопка «Да, списать»",
        "prompt": "Кнопка, которой делегат подтверждает бронь и списание баллов.",
        "default": "✅ Да, списать за бронь",
        "per_city": True,
    },
    "shop_reserved_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: бронь оформлена",
        "prompt": "Сообщение после брони, под ним приходит QR. Поддерживается HTML.\n\nПодставляются:\n{title} — товар\n{code} — код выдачи\n{price} — списано баллов\n{balance} — осталось на счету",
        "default": "✅ Забронировано: «{title}»\nКод выдачи: <b>{code}</b>\nСписано {price} баллов, на счету {balance}.\n\nПокажи QR ниже или назови код на стойке магазина.",
        "placeholders": {"title": "товар", "code": "код выдачи брони", "price": "цена в баллах", "balance": "баланс после операции"},
        "per_city": True,
    },
    "shop_my_reservations_button_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: кнопка «Мои брони»",
        "prompt": "Кнопка на витрине и на экране «🪙 Мои баллы», пока у делегата есть действующие брони.",
        "default": "🎫 Мои брони",
        "per_city": True,
    },
    "shop_my_reservations_header_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: заголовок «Мои брони»",
        "prompt": "Первая строка экрана со списком броней делегата. Поддерживается HTML.",
        "default": "🎫 <b>Мои брони</b>",
        "per_city": True,
    },
    "shop_my_reservations_empty_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: броней нет",
        "prompt": "Что видит делегат на экране «🎫 Мои брони», когда действующих броней нет.",
        "default": "Действующих броней нет.",
        "per_city": True,
    },
    "shop_reservation_qr_button_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: кнопка QR брони",
        "prompt": "Кнопка в «🎫 Мои брони» — прислать QR брони ещё раз.\n\nПодставляется:\n{code} — код выдачи",
        "default": "🔳 QR {code}",
        "placeholders": {"code": "код выдачи брони"},
        "per_city": True,
    },
    "shop_reservation_cancel_button_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: кнопка отмены брони",
        "prompt": "Кнопка в «🎫 Мои брони» — отменить бронь.\n\nПодставляется:\n{code} — код выдачи",
        "default": "✖ Отменить {code}",
        "placeholders": {"code": "код выдачи брони"},
        "per_city": True,
    },
    "shop_cancel_confirm_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: подтверждение отмены брони",
        "prompt": "Вопрос перед отменой брони делегатом.\n\nПодставляются:\n{title} — товар\n{code} — код выдачи\n{price} — сколько баллов вернём",
        "default": "Отменить бронь «{title}» (код {code})?\n\nВернём {price} баллов, товар вернётся на витрину, код перестанет работать.",
        "placeholders": {"title": "товар", "code": "код выдачи брони", "price": "цена в баллах"},
        "per_city": True,
    },
    "shop_cancel_confirm_button_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: кнопка «Да, отменить бронь»",
        "prompt": "Кнопка, которой делегат подтверждает отмену брони.",
        "default": "↩️ Да, отменить бронь",
        "per_city": True,
    },
    "shop_cancel_keep_button_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: кнопка «Не отменять»",
        "prompt": "Кнопка, которой делегат передумал отменять бронь.",
        "default": "Не отменять",
        "per_city": True,
    },
    "shop_cancelled_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: бронь отменена",
        "prompt": "Сообщение делегату после отмены брони.\n\nПодставляются:\n{title} — товар\n{price} — сколько баллов вернули\n{balance} — на счету после возврата",
        "default": "↩️ Бронь «{title}» отменена, {price} баллов вернулись. На счету: {balance}.",
        "placeholders": {"title": "товар", "price": "цена в баллах", "balance": "баланс после операции"},
        "per_city": True,
    },
    "shop_reservation_gone_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: бронь уже неактуальна",
        "prompt": "Всплывающее сообщение, когда делегат жмёт кнопку брони, которую уже выдали или отменили.",
        "default": "Эта бронь уже выдана или отменена.",
        "per_city": True,
    },
    "shop_reservation_qr_footer_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: подпись на QR брони",
        "prompt": "Строка внизу картинки QR брони.",
        "default": "Покажи этот QR на стойке магазина",
        "per_city": True,
    },
    "shop_issued_notify_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: уведомление «бронь выдана»",
        "prompt": "Сообщение делегату, когда на стойке выдали его бронь.\n\nПодставляются:\n{shop} — название магазина\n{code} — код выдачи\n{title} — товар",
        "default": "🛍 {shop}: по брони {code} выдали «{title}».",
        "placeholders": {"shop": "название магазина", "code": "код выдачи брони", "title": "товар"},
        "per_city": True,
    },
    "shop_cancelled_by_staff_notify_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: уведомление «бронь отменили на стойке»",
        "prompt": "Сообщение делегату, когда менеджер отменил его бронь.\n\nПодставляются:\n{shop} — название магазина\n{code} — код выдачи\n{title} — товар\n{price} — сколько баллов вернули\n{balance} — на счету после возврата",
        "default": "🛍 {shop}: бронь {code} «{title}» отменили на стойке, {price} баллов вернулись. На счету: {balance}.",
        "placeholders": {"shop": "название магазина", "code": "код выдачи брони", "title": "товар", "price": "цена в баллах", "balance": "баланс после операции"},
        "per_city": True,
    },
    # Магазин баллов: фото товаров альбомом на витрине в чате.
    "shop_photos_button_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: кнопка «Фото товаров»",
        "prompt": "Кнопка на витрине: прислать фото товаров альбомом. Видна, пока витрина открыта и хотя бы у одного товара есть фото.\n\nПример: 🖼 Фото товаров",
        "default": "🖼 Фото товаров",
        "per_city": True,
    },
    "shop_photo_caption_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: подпись к фото товара",
        "prompt": "Подпись под каждым фото в альбоме товаров.\n\nПодставляются:\n{title} — товар\n{price} — цена в баллах\n\nПример: {title} — {price} баллов",
        "placeholders": {"title": "товар", "price": "цена в баллах"},
        "default": "{title} — {price} баллов",
        "per_city": True,
    },
    "shop_photos_failed_text": {
        "type": "text", "group": "game", "label": "🛍 Магазин: фото не загрузились",
        "prompt": "Всплывающее сообщение, если Телеграм не принял альбом с фото товаров.",
        "default": "Фото сейчас не загрузились — попробуй ещё раз через минуту.",
        "per_city": True,
    },
    "leaderboard_header_text": {
        "type": "text", "group": "game", "label": "🏆 Рейтинг: заголовок",
        "prompt": "Первая строка экрана «🏆 Рейтинг» (и команды /рейтинг). Поддерживается HTML.",
        "default": "🏆 <b>Рейтинг по баллам</b>",
        "per_city": True,
    },
    "leaderboard_empty_text": {
        "type": "text", "group": "game", "label": "🏆 Рейтинг: пусто",
        "prompt": "Что видит делегат в рейтинге, пока ни у кого нет баллов.",
        "default": "Пока ни у кого нет баллов.",
        "per_city": True,
    },
    "leaderboard_rank_line_text": {
        "type": "text", "group": "game", "label": "🏆 Рейтинг: строка «твоё место»",
        "prompt": (
            "Последняя строка экрана рейтинга — про самого делегата.\n\n"
            "Подставляются:\n{rank} — его место («—», если у него ещё нет баллов)\n"
            "{balance} — его баланс\n{total} — сколько всего человек в рейтинге («—», если "
            "баллов нет ни у кого)\n\nСлова в фигурных скобках не удалять — бот сам подставит значения. "
            "Поддерживается HTML."
        ),
        "default": "Твоё место: <b>{rank}</b> · баланс: <b>{balance}</b>",
        "per_city": True,
    },
    "balance_history_header_text": {
        "type": "text", "group": "game", "label": "📜 История баллов: заголовок",
        "prompt": (
            "Первая строка экрана «📜 История» (открывается с экрана «🪙 Баланс»). "
            "Поддерживается HTML."
        ),
        "default": "📜 <b>История баллов</b>",
        "per_city": True,
    },
    "referral_link_prompt_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🔗 Реферальная ссылка: текст",
        "prompt": (
            "Что видит делегат по кнопке «🔗 Моя реферальная ссылка».\n\n"
            "Подставляется:\n{link} — его личная ссылка-приглашение\n\n"
            "Слово в фигурных скобках не удалять — иначе делегат не увидит саму ссылку."
        ),
        "default": "Отправь эту ссылку друзьям, чтобы пригласить их с собой!\n\n{link}",
        "per_city": True,
    },
    "referral_list_header_text": {
        "type": "text", "group": "amb", "label": "👥 Приглашённые: заголовок списка",
        "prompt": (
            "Заголовок над списком приглашённых (кнопка «👥 Мои приглашённые»).\n\n"
            "Подставляется:\n{count} — сколько человек пришло по ссылке\n\n"
            "Слово в фигурных скобках не удалять. Поддерживается HTML."
        ),
        "default": "👥 <b>Твои приглашённые ({count}):</b>",
        "per_city": True,
    },
    "referral_list_empty_text": {
        "type": "text", "group": "amb", "label": "👥 Приглашённые: пусто",
        "prompt": (
            "Что видит делегат по кнопке «👥 Мои приглашённые», пока по его ссылке никто "
            "не зарегистрировался.\n\nПодставляется:\n{link} — его личная ссылка-приглашение\n\n"
            "Слово в фигурных скобках не удалять — иначе делегату нечего будет переслать друзьям."
        ),
        "default": (
            "Пока никто не зарегистрировался по твоей ссылке.\n\n"
            "Поделись ей с друзьями:\n{link}"
        ),
        "per_city": True,
    },
    "amb_invite_threshold": {
        "type": "int", "group": "amb", "label": "👥 Порог приглашённых",
        "prompt": (
            "Сколько человек должны завершить анкету по ссылке этого делегата.\n\n"
            "Пример: 5"
        ),
        "min": 1,
        "default": 5,
        "per_city": True,
    },
    "amb_invite_threshold_with_count_text": {
        "type": "text", "group": "amb",
        "label": "👥 Текст: сколько завершили и сколько осталось",
        "prompt": (
            "Строка на «Моя ссылка», если число приглашённых на экране ещё не показано.\n\n"
            "Подставляются:\n"
            "{count} — сколько человек завершили анкету\n"
            "{threshold} — порог\n"
            "{left} — сколько ещё не хватает\n\n"
            "Слова в фигурных скобках не удалять."
        ),
        "default": "По твоей ссылке анкету завершили: {count}. До порога {threshold} осталось {left}.",
        "per_city": True,
    },
    "amb_invite_threshold_done_with_count_text": {
        "type": "text", "group": "amb",
        "label": "👥 Текст: сколько завершили, порог пройден",
        "prompt": (
            "Та же строка, когда порог уже набран, а число приглашённых на экране ещё не показано.\n\n"
            "Подставляются:\n"
            "{count} — сколько человек завершили анкету\n"
            "{threshold} — порог\n\n"
            "Слова в фигурных скобках не удалять."
        ),
        "default": "По твоей ссылке анкету завершили: {count}. Порог {threshold} уже пройден.",
        "per_city": True,
    },
    "amb_invite_threshold_left_text": {
        "type": "text", "group": "amb",
        "label": "👥 Текст: сколько осталось до порога",
        "prompt": (
            "Короткая строка, если число приглашённых на экране уже есть.\n\n"
            "Подставляются:\n"
            "{threshold} — порог\n"
            "{left} — сколько ещё не хватает\n\n"
            "Слова в фигурных скобках не удалять."
        ),
        "default": "До порога {threshold} осталось {left}.",
        "per_city": True,
    },
    "amb_invite_threshold_done_text": {
        "type": "text", "group": "amb",
        "label": "👥 Текст: порог приглашённых пройден",
        "prompt": (
            "Короткая строка, когда порог уже набран и число приглашённых на экране уже есть.\n\n"
            "Подставляется:\n{threshold} — порог\n\n"
            "Слово в фигурных скобках не удалять."
        ),
        "default": "Порог {threshold} уже пройден.",
        "per_city": True,
    },

    # Phase 14 (GAME-09): текст уведомления делегату после ручного начисления/списания монет
    # (кнопочный визард «🪙 Монеты вручную» и /coins). Нейтрален к знаку -- тем же текстом
    # сообщается и о списании. `.replace` подстановка (не `.format`) -- см. _notify_manual_coins.
    "coins_manual_notify_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "game", "label": "🪙 Сообщение делегату о ручных баллах",
        "prompt": (
            "Что получит делегат сразу после того, как менеджер вручную начислит или спишет "
            "баллы (кнопка «🪙 Баллы вручную» или команда /coins).\n\n"
            "Подставляются:\n"
            "{delta} — сумма со знаком (например «+5» или «−3»)\n"
            "{reason} — причина, которую написал менеджер\n"
            "{balance} — новый баланс делегата после операции\n\n"
            "Сообщение уходит сразу после подтверждения операции."
        ),
        "default": "🪙 Баланс изменён: {delta} баллов.\nПричина: {reason}\nТекущий баланс: {balance}",
        "per_city": True,
    },
    # Phase 16 (16-04, GAME-UI-03, Экран 8): quick-pick сумм на шаге «Сколько монет?» --
    # разбирается fail-soft (не-числа пропускаются), свободный ввод остаётся всегда.
    "coins_manual_amount_presets": {
        "type": "text", "group": "game", "label": "🪙 Быстрые суммы (через запятую)",
        "prompt": (
            "Числа через запятую — доступны как кнопки быстрого выбора суммы при начислении/"
            "списании баллов вручную. Знак (+/-) добавляется автоматически по уже выбранному "
            "действию.\n\nПример: 5,10,20"
        ),
        "default": "5,10,20",
        "per_city": True,
    },
    # Quick 260822: уведомления менеджеру о сдачах — каждую отдельно или дайджестом по окну
    # тишины. Enum без текстового ввода: на экране «🎮 Геймификация» это тумблер
    # (handlers/game/admin_gamification.py::toggle_game_submit_notify), ключ в _GAME_FIELD_ORDER
    # НЕ входит — менеджер не должен печатать код варианта. Подписи вариантов — рядом, в
    # GAME_SUBMIT_NOTIFY_MODE_LABELS (единственный источник для тумблера и алерта).
    "game_submit_notify_mode": {
        "type": "enum", "group": "game", "label": "📥 Уведомления о сдачах",
        "options": ["each", "digest"],
        # Слово в слово с GAME_SUBMIT_NOTIFY_MODE_LABELS ниже (третий потребитель тех же
        # подписей — services/game_digest.py читает свою карту напрямую, эта не заменяет её).
        "option_labels": {"each": "Каждую сдачу отдельно", "digest": "Пачкой (дайджест)"},
        "prompt": None,
        "default": "each",
        "per_city": True,
    },
    "game_submit_digest_minutes": {
        "type": "int", "group": "game", "label": "📥 Дайджест сдач: окно тишины (мин)",
        "min": 1,
        "prompt": (
            "Через сколько минут тишины слать сводку о новых сдачах, например 15.\n\n"
            "Работает только в режиме «Пачкой (дайджест)»: каждая новая сдача откладывает "
            "отправку ещё на столько минут, сводка уходит, когда поток стихает."
        ),
        "default": 15,
        "per_city": True,
    },

    # ── Phase 32 (32-02, D-21/D-35/D-18/D-29): амбассадорский слой — числа и тумблеры.
    # Дефолты 0/0 обязательны (D-21/D-35): на уже работающих событиях (РилТолк, СкиллАп, прод
    # Юлида) обновление не должно молча начислить ни одного балла и не должно молча оштрафовать
    # ни одну сдачу — менеджер задаёт числа осознанно. Рекомендованные значения (30%, «≈задание
    # средней категории») — только в тексте подсказки, не в default.
    "ambassador_referral_coins": {
        "type": "int", "group": "amb", "label": "🤝 Баллы за приглашённого",
        "prompt": (
            "За КАЖДУЮ одобренную заявку приглашённого амбассадор получает столько баллов. "
            "Начисление разовое и не снимается, если приглашённому потом откажут.\n\n"
            "Примеры:\n0 = не начислять (по умолчанию)\n50 = 50 баллов за одобренного\n\n"
            "Рекомендация — примерно столько же, сколько стоит задание средней категории.\n\n"
            "Меняется на лету, перезапуск не нужен."
        ),
        "default": 0,
        "per_city": True,
    },
    "game_late_penalty_percent": {
        "type": "int", "group": "game", "label": "⏰ Штраф за сдачу после дедлайна, %",
        "prompt": (
            "На сколько процентов уменьшается награда, если сдача пришла после дедлайна. "
            "Штраф фиксированный и не зависит от того, насколько поздно сдали.\n\n"
            "Примеры:\n0 = без штрафа (по умолчанию)\n30 = обычная практика (за задание на "
            "100 баллов делегат получит 70)\n\n"
            "Менеджер видит итоговую сумму на карточке проверки до того, как нажмёт "
            "«Одобрить».\n\nМеняется на лету, перезапуск не нужен."
        ),
        "default": 0,
        "per_city": True,
    },
    "wave_prize_places": {
        "type": "int", "group": "amb", "label": "🏅 Призовых мест в волне",
        "prompt": (
            "Сколько первых мест считаются призовыми при объявлении итогов волны. У "
            "конкретной волны можно задать своё число.\n\nПримеры:\n3 = призовые «топ-3» "
            "(по умолчанию)\n5 = пять призовых мест\n\n"
            "Обычно призовых мест 10–20% от активных амбассадоров — если сделать их слишком "
            "много, победа перестаёт что-то значить.\n\nМеняется на лету, перезапуск не нужен."
        ),
        "default": 3,
        "per_city": True,
    },
    # Тумблер «одной кнопкой» (D-29, must_haves): редактируется дедикейтед-хендлером
    # `toggle_wave_rating_show_names` (handlers/settings/admin_settings.py), а НЕ через общий ввод
    # текста «пришлите значение» — CLAUDE.md запрещает просить менеджера печатать код
    # положения («on»/«off»). Поэтому ключ НЕ входит в `_GAME_FIELD_ORDER` (тот же приём, что
    # у `game_submit_notify_mode` выше); `prompt` здесь — источник совета «когда выключать»,
    # который подставляется в алерт кнопки.
    "wave_rating_show_names": {
        "type": "enum", "group": "amb", "label": "🏅 Показывать имена в рейтинге волны",
        "options": ["on", "off"],
        "prompt": (
            "Включено — амбассадор видит топ с именами и своё место. Выключено — только "
            "своё место и отрыв от призового.\n\n"
            "Выключайте для маленьких волн или если участники жалуются на давление рейтинга."
        ),
        "default": "on",
        "per_city": True,
    },

    # ── Ступени амбассадоров СкиллАп (квалифицированная амбассадорка): засчитываются только
    # приглашённые, ПРОШЕДШИЕ ОТБОР. Выключено по умолчанию — на остальных событиях бот ведёт
    # себя как раньше. Тумблер правится кнопкой на экране «🎓 Ступени амбассадоров», поэтому
    # в `_GAME_FIELD_ORDER` его нет (тот же приём, что у `wave_rating_show_names`).
    "amb_qualified_program": {
        "type": "enum", "group": "amb", "label": "🎓 Ступени амбассадоров",
        "options": ["on", "off"],
        "prompt": (
            "Включено — амбассадору засчитываются только приглашённые, прошедшие отбор, и за "
            "пороги он получает ступени: подтверждённый статус, разбор резюме, нетворкинг. "
            "Каждая ступень приходит ему сообщением.\n\n"
            "Выключено — ступеней нет, бот работает как раньше."
        ),
        "default": "off",
        "per_city": True,
    },
    "amb_tier1_threshold": {
        "type": "int", "group": "amb", "label": "🎓 Ступень 1: сколько прошедших отбор",
        "prompt": (
            "Сколько приглашённых должны пройти отбор, чтобы амбассадор получил первую ступень "
            "(статус подтверждён, сертификат после форума).\n\n"
            "Примеры:\n1 = с первого одобренного (по умолчанию)\n2 = со второго"
        ),
        "min": 1,
        "default": 1,
        "per_city": True,
    },
    "amb_tier2_threshold": {
        "type": "int", "group": "amb", "label": "🎓 Ступень 2 (разбор резюме): сколько прошедших",
        "prompt": (
            "Сколько приглашённых должны пройти отбор для гарантированного разбора резюме "
            "с рекрутером.\n\nПримеры:\n3 = трое (по умолчанию)\n5 = пятеро"
        ),
        "min": 1,
        "default": 3,
        "per_city": True,
    },
    "amb_tier3_threshold": {
        "type": "int", "group": "amb", "label": "🎓 Ступень 3 (нетворкинг): сколько прошедших",
        "prompt": (
            "Сколько приглашённых должны пройти отбор для приглашения на закрытый нетворкинг "
            "со спикерами и партнёрами.\n\nПримеры:\n7 = семеро (по умолчанию)\n10 = десять"
        ),
        "min": 1,
        "default": 7,
        "per_city": True,
    },
    "amb_o2o_quota": {
        "type": "int", "group": "amb", "label": "🎓 Ступень 2: сколько наград",
        "prompt": (
            "Квота награды второй ступени: сколько амбассадоров получат эту награду. Награды "
            "раздаются по времени достижения ступени, остальные попадают в лист ожидания. "
            "Действует, когда включено «🎓 Ступень 2: ограничить число наград».\n\n"
            "Не путать с «🎁 Мест в команде амбассадоров» — то про число амбассадоров в команде, "
            "а не про награду ступени.\n\n"
            "Примеры:\n15 = пятнадцать наград\n20 = двадцать\n"
            "0 = наград нет, все дошедшие до второй ступени попадут в лист ожидания"
        ),
        # 0 здесь — осмысленное «наград нет», а не «вернуть 15» (общее правило int ниже).
        "allow_zero": True,
        "default": 15,
        "per_city": True,
    },
    "amb_count_deadline": {
        "type": "text", "format": "msk_datetime", "group": "amb",
        "label": "🎓 До какого момента выдаём ступени",
        "prompt": (
            "Формат ГГГГ-ММ-ДД ЧЧ:ММ по Москве. Пример: 2026-11-14 23:59.\n\n"
            "После этого момента новые ступени не выдаются, а прогресс амбассадор видит "
            "по-прежнему.\n\n"
            "Пусто или «нет» — без дедлайна (так по умолчанию)."
        ),
        "default": "",
        "per_city": True,
    },
    "amb_tier1_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎓 Текст: ступень 1",
        "prompt": (
            "Сообщение амбассадору, когда набрано нужное число прошедших отбор для первой ступени.\n\n"
            "Подставляется:\n{left} — сколько ещё прошедших отбор нужно до следующей ступени\n\n"
            "Слова в фигурных скобках не удалять. Имён приглашённых в тексте быть не должно. "
            "Поддерживается HTML."
        ),
        "default": (
            "Твой первый приглашённый прошёл отбор — это первая ступень! До следующей "
            "осталось {left}."
        ),
        "per_city": True,
    },
    "amb_tier2_granted_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎓 Текст: ступень 2, награда есть",
        "prompt": (
            "Сообщение амбассадору, когда он дошёл до второй ступени и награда ему досталась.\n\n"
            "Поддерживается HTML."
        ),
        "default": (
            "Ты дошёл до второй ступени — твои приглашённые прошли отбор. Награда за тобой, "
            "детали пришлём в личку."
        ),
        "per_city": True,
    },
    "amb_tier2_waitlist_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎓 Текст: ступень 2, лист ожидания",
        "prompt": (
            "Сообщение амбассадору, когда он дошёл до второй ступени, но награды уже "
            "разобрали.\n\nПоддерживается HTML."
        ),
        "default": (
            "Ты дошёл до второй ступени, спасибо. Награды этой ступени уже разобрали, ты в "
            "листе ожидания и первым получишь место, если кто-то откажется."
        ),
        "per_city": True,
    },
    "amb_tier3_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎓 Текст: ступень 3",
        "prompt": (
            "Сообщение амбассадору, когда он дошёл до третьей ступени.\n\n"
            "Поддерживается HTML."
        ),
        "default": (
            "Ты дошёл до третьей ступени — спасибо, что приводишь к нам людей! Детали "
            "награды напишем в личку."
        ),
        "per_city": True,
    },
    # Обобщённые ступени 1–5: число ступеней, галочка «только с одобренной заявкой», квота на
    # любой ступени. Ступень 2 и следующий шаг 2/3 живут под прежними ключами (карта tier_key в
    # shared/amb_tier_keys.py), чтобы сохранённые значения стеков не терялись. Правятся экраном ступеней,
    # в `_GAME_FIELD_ORDER` их нет.
    "amb_tiers_count": {
        "type": "int", "group": "amb", "label": "🎓 Сколько ступеней (от 1 до 5)",
        "prompt": (
            "Сколько ступеней у амбассадоров: от 1 до 5. У каждой свой порог «за N прошедших "
            "отбор», свой текст и, если нужно, своя квота.\n\nПримеры:\n3 = три ступени "
            "(по умолчанию)\n5 = пять"
        ),
        "min": 1,
        "max": 5,
        "default": 3,
        "per_city": True,
    },
    "amb_tiers_require_approved": {
        "type": "enum", "group": "amb",
        "label": "🎓 Ступени только амбассадору с одобренной заявкой",
        "options": ["on", "off"],
        "prompt": (
            "Включено (по умолчанию) — ступени получает только амбассадор, которого самого "
            "одобрили на это событие.\n\nВыключено — достаточно быть амбассадором, одобрение "
            "собственной заявки не требуется."
        ),
        "default": "on",
        "per_city": True,
    },
    "amb_tier4_threshold": {
        "type": "int", "group": "amb", "label": "🎓 Ступень 4: сколько прошедших отбор",
        "prompt": (
            "Сколько приглашённых должны пройти отбор, чтобы амбассадор получил ступень 4. "
            "Число должно быть больше, чем у предыдущей ступени.\n\n"
            "Примеры:\n10 = по умолчанию\n13 = на три больше"
        ),
        "min": 1,
        "default": 10,
        "per_city": True,
    },
    "amb_tier5_threshold": {
        "type": "int", "group": "amb", "label": "🎓 Ступень 5: сколько прошедших отбор",
        "prompt": (
            "Сколько приглашённых должны пройти отбор, чтобы амбассадор получил ступень 5. "
            "Число должно быть больше, чем у предыдущей ступени.\n\n"
            "Примеры:\n15 = по умолчанию\n18 = на три больше"
        ),
        "min": 1,
        "default": 15,
        "per_city": True,
    },
    "amb_tier1_quota_on": {
        "type": "enum", "group": "amb", "label": "🎓 Ступень 1: ограничить число наград",
        "options": ["on", "off"],
        "prompt": (
            "Включено — награду ступени 1 получат не больше N амбассадоров (N задаёте ниже), "
            "остальные попадут в лист ожидания.\n\nВыключено — награда без ограничения."
        ),
        "default": "off",
        "per_city": True,
    },
    "amb_tier2_quota_on": {
        "type": "enum", "group": "amb", "label": "🎓 Ступень 2: ограничить число наград",
        "options": ["on", "off"],
        "prompt": (
            "Включено — награду ступени 2 получат не больше N амбассадоров (N задаёте ниже), "
            "остальные попадут в лист ожидания.\n\nВыключено — награда без ограничения."
        ),
        "default": "off",
        "per_city": True,
    },
    "amb_tier3_quota_on": {
        "type": "enum", "group": "amb", "label": "🎓 Ступень 3: ограничить число наград",
        "options": ["on", "off"],
        "prompt": (
            "Включено — награду ступени 3 получат не больше N амбассадоров (N задаёте ниже), "
            "остальные попадут в лист ожидания.\n\nВыключено — награда без ограничения."
        ),
        "default": "off",
        "per_city": True,
    },
    "amb_tier4_quota_on": {
        "type": "enum", "group": "amb", "label": "🎓 Ступень 4: ограничить число наград",
        "options": ["on", "off"],
        "prompt": (
            "Включено — награду ступени 4 получат не больше N амбассадоров (N задаёте ниже), "
            "остальные попадут в лист ожидания.\n\nВыключено — награда без ограничения."
        ),
        "default": "off",
        "per_city": True,
    },
    "amb_tier5_quota_on": {
        "type": "enum", "group": "amb", "label": "🎓 Ступень 5: ограничить число наград",
        "options": ["on", "off"],
        "prompt": (
            "Включено — награду ступени 5 получат не больше N амбассадоров (N задаёте ниже), "
            "остальные попадут в лист ожидания.\n\nВыключено — награда без ограничения."
        ),
        "default": "off",
        "per_city": True,
    },
    "amb_tier1_quota": {
        "type": "int", "group": "amb", "label": "🎓 Ступень 1: сколько наград",
        "prompt": (
            "Квота награды ступени 1: сколько амбассадоров получат эту награду. Действует, "
            "когда включено «🎓 Ступень 1: ограничить число наград».\n\n"
            "Не путать с «🎁 Мест в команде амбассадоров» — то про число амбассадоров в "
            "команде, а не про награду ступени.\n\n"
            "Примеры:\n15 = пятнадцать наград\n0 = наград нет, все в лист ожидания"
        ),
        "allow_zero": True,
        "default": 15,
        "per_city": True,
    },
    "amb_tier3_quota": {
        "type": "int", "group": "amb", "label": "🎓 Ступень 3: сколько наград",
        "prompt": (
            "Квота награды ступени 3: сколько амбассадоров получат эту награду. Действует, "
            "когда включено «🎓 Ступень 3: ограничить число наград».\n\n"
            "Не путать с «🎁 Мест в команде амбассадоров» — то про число амбассадоров в "
            "команде, а не про награду ступени.\n\n"
            "Примеры:\n15 = пятнадцать наград\n0 = наград нет, все в лист ожидания"
        ),
        "allow_zero": True,
        "default": 15,
        "per_city": True,
    },
    "amb_tier4_quota": {
        "type": "int", "group": "amb", "label": "🎓 Ступень 4: сколько наград",
        "prompt": (
            "Квота награды ступени 4: сколько амбассадоров получат эту награду. Действует, "
            "когда включено «🎓 Ступень 4: ограничить число наград».\n\n"
            "Не путать с «🎁 Мест в команде амбассадоров» — то про число амбассадоров в "
            "команде, а не про награду ступени.\n\n"
            "Примеры:\n15 = пятнадцать наград\n0 = наград нет, все в лист ожидания"
        ),
        "allow_zero": True,
        "default": 15,
        "per_city": True,
    },
    "amb_tier5_quota": {
        "type": "int", "group": "amb", "label": "🎓 Ступень 5: сколько наград",
        "prompt": (
            "Квота награды ступени 5: сколько амбассадоров получат эту награду. Действует, "
            "когда включено «🎓 Ступень 5: ограничить число наград».\n\n"
            "Не путать с «🎁 Мест в команде амбассадоров» — то про число амбассадоров в "
            "команде, а не про награду ступени.\n\n"
            "Примеры:\n15 = пятнадцать наград\n0 = наград нет, все в лист ожидания"
        ),
        "allow_zero": True,
        "default": 15,
        "per_city": True,
    },
    "amb_tier1_waitlist_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎓 Текст: ступень 1, мест нет — лист ожидания",
        "prompt": (
            "Сообщение амбассадору, когда он дошёл до ступени 1, но награды уже разобрали.\n\n"
            "Поддерживается HTML."
        ),
        "default": (
            "Ты дошёл до ступени 1, спасибо. Награды этой ступени уже разобрали, ты в листе "
            "ожидания и первым получишь место, если кто-то откажется."
        ),
        "per_city": True,
    },
    "amb_tier3_waitlist_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎓 Текст: ступень 3, мест нет — лист ожидания",
        "prompt": (
            "Сообщение амбассадору, когда он дошёл до ступени 3, но награды уже разобрали.\n\n"
            "Поддерживается HTML."
        ),
        "default": (
            "Ты дошёл до ступени 3, спасибо. Награды этой ступени уже разобрали, ты в листе "
            "ожидания и первым получишь место, если кто-то откажется."
        ),
        "per_city": True,
    },
    "amb_tier4_waitlist_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎓 Текст: ступень 4, мест нет — лист ожидания",
        "prompt": (
            "Сообщение амбассадору, когда он дошёл до ступени 4, но награды уже разобрали.\n\n"
            "Поддерживается HTML."
        ),
        "default": (
            "Ты дошёл до ступени 4, спасибо. Награды этой ступени уже разобрали, ты в листе "
            "ожидания и первым получишь место, если кто-то откажется."
        ),
        "per_city": True,
    },
    "amb_tier5_waitlist_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎓 Текст: ступень 5, мест нет — лист ожидания",
        "prompt": (
            "Сообщение амбассадору, когда он дошёл до ступени 5, но награды уже разобрали.\n\n"
            "Поддерживается HTML."
        ),
        "default": (
            "Ты дошёл до ступени 5, спасибо. Награды этой ступени уже разобрали, ты в листе "
            "ожидания и первым получишь место, если кто-то откажется."
        ),
        "per_city": True,
    },
    "amb_tier4_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎓 Текст: ступень 4",
        "prompt": (
            "Сообщение амбассадору, когда он дошёл до ступени 4.\n\nПоддерживается HTML."
        ),
        "default": (
            "Ты дошёл до ступени 4 — спасибо, что приводишь к нам людей! Детали награды "
            "напишем в личку."
        ),
        "per_city": True,
    },
    "amb_tier5_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎓 Текст: ступень 5",
        "prompt": (
            "Сообщение амбассадору, когда он дошёл до ступени 5.\n\nПоддерживается HTML."
        ),
        "default": (
            "Ты дошёл до ступени 5 — спасибо, что приводишь к нам людей! Детали награды "
            "напишем в личку."
        ),
        "per_city": True,
    },
    "amb_tier1_next_label": {
        "type": "text", "group": "amb", "label": "🎓 Текст: сколько до ступени 1",
        "prompt": (
            "Подставляется в прогресс, пока не достигнута ступень 1.\n\nПусто — эту ступень в строке прогресса не называть, показывать следующую.\n\n"
            "{n} — сколько ещё прошедших отбор нужно. Пример: До ступени 1: {n}"
        ),
        "default": "",
        "per_city": True,
    },
    "amb_tier4_next_label": {
        "type": "text", "group": "amb", "label": "🎓 Текст: сколько до ступени 4",
        "prompt": (
            "Подставляется в прогресс, пока не достигнута ступень 4.\n\n"
            "{n} — сколько ещё прошедших отбор нужно. Пример: До ступени 4: {n}"
        ),
        "default": "До ступени 4: {n}",
        "per_city": True,
    },
    "amb_tier5_next_label": {
        "type": "text", "group": "amb", "label": "🎓 Текст: сколько до ступени 5",
        "prompt": (
            "Подставляется в прогресс, пока не достигнута ступень 5.\n\n"
            "{n} — сколько ещё прошедших отбор нужно. Пример: До ступени 5: {n}"
        ),
        "default": "До ступени 5: {n}",
        "per_city": True,
    },
    # Экраны амбассадора: прогресс цифрами и скрытие имён приглашённых (services/amb/amb_progress.py).
    # Тумблер скрытия правится кнопкой на экране «🎓 Ступени амбассадоров», в `_GAME_FIELD_ORDER`
    # его нет — как у `amb_qualified_program`.
    "amb_hide_invitee_names": {
        "type": "enum", "group": "amb", "label": "🙈 Скрывать имена приглашённых от амбассадора",
        "options": ["on", "off"],
        "prompt": (
            "Включено — в «Мои приглашённые» амбассадор видит только цифры: сколько всего "
            "пришло по ссылке, сколько на рассмотрении, сколько прошли отбор. В истории баллов "
            "вместо имени — «Приглашённый №1», «Приглашённый №2».\n\n"
            "Выключено — имена видны, как раньше."
        ),
        "default": "off",
        "per_city": True,
    },
    "amb_progress_text": {
        "type": "text", "group": "amb", "label": "🎓 Текст: прогресс амбассадора",
        "prompt": (
            "Строка на экране «Моя ссылка» и в приложении, когда включены ступени "
            "амбассадоров.\n\nПодставляются:\n{total} — сколько всего пришло по ссылке\n"
            "{qualified} — сколько прошли отбор\n{next_step} — сколько осталось до следующей "
            "награды (тексты ниже)\n\nСлова в фигурных скобках не удалять."
        ),
        "default": "По твоей ссылке: {total}. Прошли отбор: {qualified}. {next_step}",
        "per_city": True,
    },
    "amb_next_step_o2o_text": {
        "type": "text", "group": "amb", "label": "🎓 Текст: сколько до ступени 2",
        "prompt": (
            "Подставляется в прогресс, пока не достигнута ступень 2.\n\n"
            "{n} — сколько ещё прошедших отбор нужно. Пример: До ступени 2: {n}"
        ),
        "default": "До ступени 2: {n}",
        "per_city": True,
    },
    "amb_next_step_networking_text": {
        "type": "text", "group": "amb", "label": "🎓 Текст: сколько до ступени 3",
        "prompt": (
            "Подставляется в прогресс, пока не достигнута ступень 3.\n\n"
            "{n} — сколько ещё прошедших отбор нужно. Пример: До ступени 3: {n}"
        ),
        "default": "До ступени 3: {n}",
        "per_city": True,
    },
    "amb_next_step_done_text": {
        "type": "text", "group": "amb", "label": "🎓 Текст: все ступени пройдены",
        "prompt": "Подставляется в прогресс, когда амбассадор получил все ступени.",
        "default": "Все ступени твои",
        "per_city": True,
    },
    "amb_invitees_counts_text": {
        "type": "text", "group": "amb", "label": "🙈 Текст: «Мои приглашённые» без имён",
        "prompt": (
            "Что видит амбассадор в «Мои приглашённые», когда имена скрыты.\n\n"
            "Подставляются:\n{total} — всего по ссылке\n{pending} — на рассмотрении\n"
            "{qualified} — прошли отбор\n\nСлова в фигурных скобках не удалять."
        ),
        "default": "Всего по твоей ссылке: {total}\nНа рассмотрении: {pending}\nПрошли отбор: {qualified}",
        "per_city": True,
    },
    "amb_invitee_masked_label_text": {
        "type": "text", "group": "amb", "label": "🙈 Текст: приглашённый без имени в истории баллов",
        "prompt": (
            "Подпись строки начисления за приглашённого, когда имена скрыты.\n\n"
            "{n} — порядковый номер приглашённого. Пример: Приглашённый №{n}"
        ),
        "default": "Приглашённый №{n}",
        "per_city": True,
    },
    "amb_referral_reversal_reason_text": {
        "type": "text", "group": "amb", "label": "↩️ Текст: списание баллов при исключении приглашённого",
        "prompt": (
            "Причина строки в истории баллов амбассадора, когда менеджер исключил приглашённого "
            "из зачёта (накрутка) и баллы списаны.\n\n{name} — имя приглашённого. "
            "Пример: Снят с зачёта приглашённый: {name}"
        ),
        "default": "Снят с зачёта приглашённый: {name}",
        "per_city": True,
    },
    # Владелец 09.10: при «✅ Взять» кандидата дозачитываются баллы за приглашённых, одобренных
    # пока он был кандидатом (services/amb_status.take), — одной строкой истории монет.
    "amb_referral_catchup_reason_text": {
        "type": "text", "group": "amb",
        "label": "➕ Текст: баллы за приглашённых до вступления в команду",
        "prompt": (
            "Причина строки в истории баллов, когда менеджер взял кандидата в команду и ему "
            "начислены баллы за приглашённых, которых одобрили, пока он был кандидатом.\n\n"
            "{count} — сколько таких приглашённых. Пример: За приглашённых до вступления: {count}"
        ),
        "default": "За приглашённых до вступления: {count}",
        "per_city": True,
    },
    "amb_referral_restore_reason_text": {
        "type": "text", "group": "amb", "label": "↪️ Текст: возврат баллов при возврате приглашённого в зачёт",
        "prompt": (
            "Причина строки в истории баллов амбассадора, когда менеджер вернул приглашённого "
            "в зачёт и баллы возвращены.\n\n{name} — имя приглашённого. "
            "Пример: Возвращён в зачёт приглашённый: {name}"
        ),
        "default": "Возвращён в зачёт приглашённый: {name}",
        "per_city": True,
    },

    # ── Вход в команду амбассадоров: режим, лимит мест («пакетов») и тексты делегату. Правила
    # живут в services/amb/amb_status.py (одна точка для бота, Mini App и анкеты). Дефолты дают
    # прежнее поведение: вступление сразу по кнопке, без лимита. Режим и лимит правятся кнопками
    # экрана «🤝 Амбассадоры», поэтому в `_GAME_FIELD_ORDER` их нет (приём `wave_rating_show_names`).
    # Главный тумблер отбора. Выключен (по умолчанию) — режим входа и лимит не читаются,
    # «🔄 Новый сезон» статусы не трогает, кандидаты ни на что не влияют. Раздел в корне
    # остаётся. Правится кнопкой, поэтому в список полей группы не входит.
    "amb_team_selection_enabled": {
        "type": "enum", "group": "amb",
        "label": "🤝 Отбор амбассадоров (раздел, лимит мест, кандидаты)",
        "options": ["on", "off"],
        "prompt": (
            "Включено — можно выбрать, как "
            "становятся амбассадорами (сразу по кнопке или отбором менеджера), задать лимит мест "
            "(пакетов) и вести список кандидатов. «🔄 Новый сезон» тогда сбрасывает статусы "
            "амбассадоров.\n\n"
            "Выключено (по умолчанию) — как раньше: делегат становится амбассадором сразу по "
            "кнопке «Хочу свою ссылку», без лимита и без кандидатов."
        ),
        "default": "off",
        "per_city": True,
    },
    # Баллы и место на «Моя ссылка» не привязаны к отбору. Нет строки в bot_settings —
    # видимость как у отбора (services/amb/amb_screen.show_link_stats), Юлид не меняется.
    # Кнопка пульта, в список полей группы не входит.
    "amb_show_link_stats": {
        "type": "enum", "group": "amb",
        "label": "📊 Показывать баллы и место в волне на «Моя ссылка»",
        "options": ["on", "off"],
        "prompt": (
            "Включено — амбассадор видит на «Моя ссылка» свои баллы за приглашённых и место "
            "в идущей волне.\n\n"
            "Выключено — этих строк нет. Баллы и волна при этом не стираются.\n\n"
            "Если значение ещё не сохраняли, строки видны только при включённом отборе в команду."
        ),
        "default": "off",
        "per_city": True,
    },
    # 64-02: фильтр «да» в анкете. Определения — domain/settings/amb_interest.py.
    **_AMB_INTEREST_SCHEMA,
    "amb_join_mode": {
        "type": "enum", "group": "amb", "label": "🚪 Как становятся амбассадорами",
        "options": ["instant", "selection"],
        "option_labels": {"instant": "⚡ Сразу по кнопке", "selection": "🗳 Отбор менеджером"},
        "prompt": (
            "⚡ Сразу по кнопке — делегат жмёт «Хочу свою ссылку» и сразу попадает в команду. "
            "Ответ «да» на вопрос анкеты в этом режиме в команду не принимает — после анкеты "
            "делегат увидит ту же кнопку.\n\n"
            "🗳 Отбор менеджером — кнопка и ответ «да» в анкете делают делегата кандидатом, а в "
            "команду его берёте "
            "вы кнопкой «Взять» в списке кандидатов. Выбирайте отбор, когда мест мало: например, "
            "на форуме всего 17 пакетов амбассадора."
        ),
        "default": "instant",
        "per_city": True,
    },
    "amb_slots_limit": {
        "type": "int", "group": "amb", "label": "🎁 Мест в команде амбассадоров (пакетов)",
        "prompt": (
            "Сколько амбассадоров получат место в команде (и пакет амбассадора).\n\n"
            "Примеры:\n17 = семнадцать мест\n0 = без лимита (по умолчанию)\n\n"
            "Место занимает только амбассадор с одобренной заявкой на форум. Когда места "
            "заполнены, кнопка «Хочу свою ссылку» и вопрос анкеты прячутся сами, "
            "освободилось место — появляются снова."
        ),
        # 0 — осмысленное «без лимита», а не «вернуть дефолт».
        "allow_zero": True,
        "default": 0,
        "per_city": True,
    },
    "amb_candidate_ack_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🗳 Текст: заявка в амбассадоры принята",
        "prompt": (
            "Ответ делегату в режиме отбора, когда он попросился в команду амбассадоров "
            "(кнопкой или ответом «да» в анкете)."
        ),
        "default": (
            "Заявка в команду амбассадоров принята! Менеджер свяжется с тобой. А ссылка уже "
            "твоя — можешь делиться ею прямо сейчас."
        ),
        "per_city": True,
    },
    "amb_status_candidate_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🗳 Текст: статус кандидата на «Моя ссылка»",
        "prompt": "Строка на экране «Моя ссылка» у делегата, чья заявка в амбассадоры ещё рассматривается.",
        "default": "🕓 Твоя заявка в команду амбассадоров рассматривается.",
        "per_city": True,
    },
    "amb_slots_full_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎁 Текст: места в команде заняты",
        "prompt": (
            "Ответ делегату, если он попросился в команду, когда все места уже заняты, и строка "
            "на «Моя ссылка» у того, кому отказали."
        ),
        "default": (
            "Места в команде амбассадоров уже заняты, но мы всё равно тебя очень ждём — "
            "следи за новостями!"
        ),
        "per_city": True,
    },
    "amb_status_pack_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎁 Текст: «пакет за тобой» на «Моя ссылка»",
        "prompt": (
            "Строка на экране «Моя ссылка» у амбассадора, за которым закреплён пакет. "
            "Показывается только на событиях с лимитом мест."
        ),
        "default": "🎁 Ты в команде амбассадоров — пакет амбассадора за тобой.",
        "per_city": True,
    },
    "amb_status_no_pack_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎁 Текст: «без пакета» на «Моя ссылка»",
        "prompt": (
            "Строка на экране «Моя ссылка» у амбассадора, за которым пакета пока нет. "
            "Показывается только на событиях с лимитом мест."
        ),
        "default": (
            "Ты в команде амбассадоров. Пакет амбассадора закрепляется за теми, чья заявка "
            "одобрена, пока есть места."
        ),
        "per_city": True,
    },
    "amb_referral_points_text": {
        "type": "text", "group": "amb", "label": "💰 Текст: баллы за приглашённых на «Моя ссылка»",
        "prompt": (
            "Строка на экране «Моя ссылка» у амбассадора: сколько баллов он получил за "
            "приглашённых.\n\nПодставляется:\n{points} — сумма баллов\n\n"
            "Слова в фигурных скобках не удалять."
        ),
        "default": "💰 Баллы за приглашённых: {points}",
        "per_city": True,
    },
    "amb_wave_place_text": {
        "type": "text", "group": "amb", "label": "🌊 Текст: место в волне на «Моя ссылка»",
        "prompt": (
            "Строка на экране «Моя ссылка» у амбассадора, пока идёт волна и он в ней участвует."
            "\n\nПодставляются:\n{wave} — название волны («Волна 2»)\n{place} — его место\n"
            "{total} — сколько всего участников\n\nСлова в фигурных скобках не удалять."
        ),
        "default": "🌊 {wave}: ты на {place} месте из {total}",
        "per_city": True,
    },
    "amb_taken_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🎉 Текст: тебя взяли в амбассадоры",
        "prompt": (
            "Сообщение делегату, которого вы взяли в команду кнопкой «Взять».\n\n"
            "{link} — его ссылка для приглашений. Слово в фигурных скобках не удалять."
        ),
        "default": (
            "🎉 Ты в команде амбассадоров! Вот твоя ссылка для приглашений: {link}\n"
            "Всё про задания и прогресс — в разделе «Моя ссылка»."
        ),
        "per_city": True,
    },
    "amb_removed_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "👋 Текст: выведен из команды амбассадоров",
        "prompt": "Сообщение человеку, которого вы вывели из команды амбассадоров.",
        "default": (
            "Ты больше не в команде амбассадоров. Спасибо за помощь! Твоя ссылка "
            "для приглашений продолжает работать, а баллы остаются за тобой."
        ),
        "per_city": True,
    },
    "amb_decline_all_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🙏 Текст: вежливый отказ кандидатам",
        "prompt": (
            "Сообщение всем кандидатам, которых не взяли, — уходит по кнопке «Вежливо отказать "
            "всем оставшимся», когда состав команды финальный."
        ),
        "default": (
            "Спасибо, что откликнулся! Места в команде амбассадоров уже заняты, но мы всё равно "
            "тебя очень ждём — следи за новостями."
        ),
        "per_city": True,
    },

    # Phase 32 (32-02, D-04): делегатские тексты волн — русские дефолты из «Message Patterns»
    # доменного исследования (32-RESEARCH-DOMAIN.md), бренды кириллицей, мало эмодзи. Группа
    # `game` целиком входит в `DELEGATE_GROUPS` (services/i18n/i18n_sources.py) — переводятся
    # автоматически, кроме `wave_end_manager_text` ниже (явно исключён в _ADMIN_ONLY_GAME_KEYS).
    "wave_start_message_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🌊 Старт волны: текст",
        "prompt": (
            "ЛС каждому амбассадору при старте волны.\n\nПодставляются:\n{wave} — номер "
            "волны (просто число, например 2 — слово «Волна» уже есть в тексте по умолчанию)"
            "\n{ends} — дата окончания\n{intro} — вводный текст волны, если "
            "менеджер его задал (иначе пустая строка)\n{tasks} — список заданий волны "
            "(каждое отдельной строкой)\n\nСлова в фигурных скобках не удалять. Поддерживается HTML."
        ),
        "default": (
            "Волна {wave} началась и продлится до {ends}.\n{intro}\n\nЗадания волны:\n{tasks}"
            "\n\nСдать можно и позже дедлайна — баллов будет меньше."
        ),
        "per_city": True,
    },
    "wave_start_button_text": {
        "type": "text", "group": "amb", "label": "🌊 Старт волны: кнопка",
        "prompt": "Подпись кнопки под сообщением о старте волны — ведёт в список заданий.",
        "default": "Открыть задания",
        "per_city": True,
    },
    "wave_deadline_reminder_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🌊 Напоминание о дедлайне",
        "prompt": (
            "Уходит перед дедлайном (за сколько — «🌊 Напоминание о дедлайне: за сколько часов», "
            "по умолчанию за сутки), только тем, кто ещё не сдал задание.\n\nПодставляются:\n"
            "{task} — название задания\n{coins} — сколько баллов задание стоит\n"
            "{deadline} — дата и время дедлайна\n\nСлова в фигурных скобках не удалять. Поддерживается HTML."
        ),
        "default": (
            "Скоро дедлайн ({deadline}), а у тебя ещё не сдано: «{task}» ({coins} баллов). "
            "Успей сдать до дедлайна, чтобы получить баллы."
        ),
        "per_city": True,
    },
    # Ссылка на чат города для подстановки {chat} в тексты геймы и волн (domain/settings/city_chat.py).
    # Бот ссылку на чат не хранит (chat_tracking знает только id и название) — её задаёт менеджер.
    "delegate_chat_link": {
        "type": "text", "group": "amb", "per_city": True, "format": "tg_link",
        "label": "💬 Ссылка на чат города",
        "prompt": (
            "Ссылка-приглашение в чат делегатов города — бот вставит её вместо {chat} в сообщения "
            "геймы и волн. Пришлите ссылку вида https://t.me/+AbCdEf123 или @yulid_msk. «нет» — "
            "убрать ссылку. Ссылка своя у каждого города — выберите город в шапке админки."
        ),
        "default": "",
    },
    # Ночь 10.10 (бэклог «🛠», P1): срок напоминания был зашит — 24 ч. Новое значение
    # переставляет уже стоящие напоминания сразу (services/scheduler.py::on_setting_written).
    "wave_deadline_reminder_hours": {
        "type": "int", "group": "amb", "label": "🌊 Напоминание о дедлайне: за сколько часов",
        "prompt": (
            "За сколько часов до дедлайна задания напомнить тем, кто ещё не сдал.\n\n"
            "В ЧАСАХ, от 1 до 168. Примеры:\n24 = за сутки (по умолчанию)\n3 = за три часа\n"
            "48 = за двое суток\n\nНовое значение действует сразу и для уже заведённых заданий."
        ),
        "default": 24, "min": 1, "max": 168,
        "per_city": True,
    },
    "wave_results_announce_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🌊 Итоги волны: объявление всем",
        "prompt": (
            "Уходит всем амбассадорам волны после объявления итогов.\n\nПодставляются:\n"
            "{wave} — номер волны (просто число, например 2 — слово «Волна» уже есть в "
            "тексте по умолчанию)\n{winners} — призёры волны (имена)\n"
            "{place} — место ЭТОГО амбассадора\n{total} — сколько всего было активных\n"
            "{points} — сколько баллов набрал этот амбассадор за волну\n\n"
            "Слова в фигурных скобках не удалять. Поддерживается HTML."
        ),
        "default": (
            "Волна {wave} завершена. Призёры: {winners} — поздравляем!\n"
            "Твоё место — {place}-е из {total}, {points} баллов за волну."
        ),
        "per_city": True,
    },
    "wave_results_winner_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🌊 Итоги волны: поздравление призёру",
        "prompt": (
            "Отдельное ЛС только призёрам (по числу призовых мест волны — при равенстве "
            "баллов на границе призёров может оказаться больше, чем самих мест).\n\n"
            "Подставляются:\n"
            "{wave} — номер волны (просто число, например 2 — слово «Волна» уже есть в тексте"
            " по умолчанию)\n"
            "{place} — место призёра\n"
            "{points} — баллы за волну\n"
            "{prize} — текст приза (настройка «🌊 Приз: текст в итогах» ниже)\n\n"
            "Слова в фигурных скобках не удалять. Поддерживается HTML."
        ),
        "default": (
            "Ты среди призёров волны {wave} — {place}-е место, {points} баллов!\n{prize}"
            "\nСпасибо за работу в этой волне."
        ),
        "per_city": True,
    },
    "wave_results_prize_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🌊 Приз: текст в итогах",
        "prompt": (
            "Сам текст приза, который подставляется в сообщение призёру (вместо {prize} "
            "выше). Это ТОЛЬКО текст: бот сам ничего не начисляет за место. Если приз "
            "материальный — его вручает менеджер лично, а этот текст просто анонс. Например: "
            "«худи АЙСЕК и проходка на афтепати»."
        ),
        "default": "Твой приз найдёт тебя отдельно — считай это счастливым билетом 🎟",
        "per_city": True,
    },
    "wave_rating_header_text": {
        "type": "text", "group": "amb", "label": "🌊 Рейтинг волны: заголовок",
        "prompt": "Первая строка экрана рейтинга ТЕКУЩЕЙ волны. Поддерживается HTML.",
        "default": "🏅 <b>Рейтинг волны</b>",
        "per_city": True,
    },
    "wave_rating_own_line_text": {
        "type": "text", "group": "amb", "label": "🌊 Рейтинг волны: строка «твоё место»",
        "prompt": (
            "Строка про самого амбассадора на экране рейтинга волны — показывается всегда, "
            "даже когда «Показывать имена в рейтинге волны» выключено.\n\nПодставляются:\n"
            "{rank} — его место\n{total} — сколько всего активных в волне\n"
            "{place} — призовое место, до которого считается отрыв\n"
            "{gap} — сколько баллов не хватает до призового места (0, если уже в призах)\n\n"
            "Слова в фигурных скобках не удалять."
        ),
        "default": "Ты {rank}-й из {total}. До призового места ({place}-е) — {gap} баллов.",
        "per_city": True,
    },
    "wave_rating_closed_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🌊 Рейтинг волны: волна не идёт",
        "prompt": "Что видит амбассадор на экране рейтинга волны, пока активной волны нет.",
        "default": "Сейчас нет активной волны амбассадоров — рейтинг появится, когда волна начнётся.",
        "per_city": True,
    },
    "ambassador_block_header_text": {
        "type": "text", "group": "amb", "label": "🤝 Амбассадорский блок: заголовок",
        "prompt": "Заголовок раздела заданий амбассадоров (отдельно от обычных заданий волны).",
        "default": "Задания амбассадоров",
        "per_city": True,
    },
    "game_task_no_deadline_text": {
        "type": "text", "group": "game", "label": "🌊 Карточка задания: без срока",
        "prompt": "Что показывается вместо даты у задания без собственного дедлайна.",
        "default": "без срока",
        "per_city": True,
    },
    "game_task_penalty_hint_text": {
        "type": "text", "group": "game", "label": "🌊 Карточка задания: строка штрафа",
        "prompt": (
            "Строка на карточке задания про штраф за просрочку — только у заданий, у которых "
            "включён штраф.\n\nПодставляются:\n{deadline} — дата и время дедлайна\n"
            "{penalized} — сумма баллов ПОСЛЕ штрафа\n{coins} — полная сумма баллов задания\n\n"
            "Слова в фигурных скобках не удалять."
        ),
        "default": (
            "После дедлайна ({deadline}) — {penalized} баллов вместо {coins}. Штраф "
            "фиксированный, не зависит от того, насколько поздно."
        ),
        "per_city": True,
    },
    "ambassador_path_prompt_text": {
        "type": "text", "group": "amb", "label": "🤝 Путь амбассадора: вопрос",
        "prompt": "Вопрос, каким путём амбассадор хочет приносить пользу (выбор кнопками).",
        "default": "Как тебе больше нравится помогать как амбассадору?",
        "per_city": True,
    },
    "ambassador_path_label_invite": {
        "type": "text", "group": "amb", "label": "🤝 Путь: «Зову людей»",
        "prompt": "Подпись кнопки-варианта «зову людей на мероприятие».",
        "default": "Зову людей",
        "per_city": True,
    },
    "ambassador_path_label_content": {
        "type": "text", "group": "amb", "label": "🤝 Путь: «Делаю контент»",
        "prompt": "Подпись кнопки-варианта «делаю контент для соцсетей».",
        "default": "Делаю контент",
        "per_city": True,
    },
    "ambassador_path_label_none": {
        "type": "text", "group": "amb", "label": "🤝 Путь: «Пока не выбрал»",
        "prompt": "Подпись кнопки-варианта «пока не определился с путём».",
        "default": "Пока не выбрал",
        "per_city": True,
    },
    "ambassador_leave_button_text": {
        "type": "text", "group": "amb", "label": "🤝 Кнопка «Перестать быть амбассадором»",
        "prompt": "Подпись кнопки выхода из амбассадорского блока.",
        "default": "Перестать быть амбассадором",
        "per_city": True,
    },
    "ambassador_leave_confirm_text": {
        "type": "text", "group": "amb", "label": "🤝 Выход из амбассадоров: подтверждение",
        "prompt": (
            "Экран подтверждения перед выходом из амбассадоров — прямо перечисляет, что "
            "пропадёт, а что останется."
        ),
        "default": (
            "Точно хочешь перестать быть амбассадором?\n\nРассылки волны прекратятся, из "
            "рейтинга текущей волны ты исчезнешь, а уже набранные баллы останутся."
        ),
        "per_city": True,
    },
    "ambassador_leave_done_text": {
        "per_city": True,  # по городам + {chat} — domain/settings/city_chat.py
        "type": "text", "group": "amb", "label": "🤝 Выход из амбассадоров: готово",
        "prompt": "Что видит делегат сразу после подтверждённого выхода из амбассадоров.",
        "default": "Готово — ты больше не амбассадор. Спасибо за работу!",
        "per_city": True,
    },
    # Менеджерский текст (НЕ делегатский) — см. services/i18n/i18n_sources.py::_ADMIN_ONLY_GAME_KEYS.
    "wave_end_manager_text": {
        "type": "text", "group": "amb", "label": "🌊 Конец волны: сообщение менеджеру",
        "prompt": (
            "Уходит менеджеру, когда волна закончилась — до объявления итогов делегатам.\n\n"
            "Подставляются:\n"
            "{wave} — номер волны (просто число, например 2 — слово «Волна» уже есть в тексте"
            " по умолчанию)\n"
            "{top} — предварительный топ по уже проверенным сдачам\n"
            "{pending} — сколько сдач ещё не проверено\n\n"
            "Слова в фигурных скобках не удалять. Поддерживается HTML."
        ),
        "default": (
            "Волна {wave} закончилась. Топ: {top}. На проверке ещё {pending} сдач — итог "
            "может измениться, если проверить их сейчас."
        ),
        "per_city": True,
    },

    # ── Phase 14 (CFG-01): group "system" — тайминги прокси переехали из .env. Оба значения
    # читаются ОДИН раз в конструкторе FailoverAiohttpSession (services/infra/proxy_session.py) —
    # правка тут применяется только после перезапуска бота (14-RESEARCH.md, Pitfall 5,
    # решение (a): переносим, но честно пишем об этом менеджеру в prompt).
    "proxy_recheck_seconds": {
        "type": "int", "group": "system", "label": "⏱ Возврат на основной прокси",
        "prompt": (
            "Сколько секунд бот сидит на резервном прокси, прежде чем снова попробовать "
            "вернуться на основной канал.\n\nВ СЕКУНДАХ. Примеры:\n"
            "600 = 10 минут (по умолчанию)\n1800 = 30 минут\n\n"
            "⚠️ Применяется только после перезапуска бота."
        ),
        "default": 600,
    },
    "proxy_connect_timeout": {
        "type": "int", "group": "system", "label": "⏱ Таймаут подключения к прокси",
        "prompt": (
            "Сколько секунд бот ждёт УСТАНОВКИ соединения с прокси (не ответа Telegram), "
            "прежде чем считать канал мёртвым и переключиться на резерв.\n\n"
            "В СЕКУНДАХ. Примеры:\n5 = пять секунд на установку соединения (по умолчанию)\n"
            "0 = без ограничения (как было раньше — мёртвый канал вешает бота на 20-90 сек)\n\n"
            "⚠️ Применяется только после перезапуска бота."
        ),
        "default": 5,
    },
    # Квик 260919 (аудит прода, «прокси-шторм» 08.09/15.09): резервный канал был мёртв весь
    # сентябрь, и бот дёргался между каналами на КАЖДОЙ сетевой ошибке — 12 переключений за
    # 55 секунд, алерт при этом слался через ту же упавшую сессию и не доходил (см. докстринг
    # services/infra/proxy_session.py). Ключ читается ОДИН раз в конструкторе FailoverAiohttpSession,
    # как и пара выше — правка применяется после перезапуска.
    "proxy_switch_dwell_seconds": {
        "type": "int", "group": "system", "label": "⏱ Прокси: пауза между переключениями",
        "prompt": (
            "Сколько секунд бот держится на канале, ПРЕЖДЕ чем признать его мёртвым и уйти "
            "дальше — но только если канал уже доказал, что работает (был хотя бы один "
            "успешный запрос), или это основной канал. Резервный канал, который ещё ни разу "
            "не сработал, бот бросает сразу при первой же ошибке — держаться за непроверенный "
            "резерв незачем, это только добавляет тишины для делегатов.\n\n"
            "В СЕКУНДАХ. Примеры:\n30 = полминуты (по умолчанию)\n60 = минута\n\n"
            "⚠️ Применяется только после перезапуска бота."
        ),
        "default": 30,
    },
    # Quick 260819 (schema-completeness): интервалы фоновых джоб планировщика
    # (services/scheduler.py::init_scheduler). Дефолты = прежние литералы `_int_or_default(...)`.
    # В отличие от прокси-таймингов выше, применяются сразу: хук записи настройки
    # `services.scheduler.on_setting_written` перепланирует джобу.
    "nudge_scan_minutes": {
        "type": "int", "group": "system", "label": "⏱ Догонялка: как часто проверять",
        "prompt": (
            "Как часто бот ищет брошенные анкеты, чтобы напомнить о них.\n\nВ МИНУТАХ. "
            "Примеры:\n15 = каждые 15 минут (по умолчанию)\n60 = раз в час\n\n"
            "Новое значение действует сразу."
        ),
        "default": 15,
    },
    "allowlist_refresh_minutes": {
        "type": "int", "group": "system", "label": "⏱ Предотбор: обновление списка из таблицы",
        "prompt": (
            "Как часто бот перечитывает вкладку предотбора из Google-таблицы.\n\nВ МИНУТАХ. "
            "Примеры:\n60 = раз в час (по умолчанию)\n15 = каждые 15 минут\n\n"
            "Новое значение действует сразу."
        ),
        "default": 60,
    },
    "incomplete_sync_hours": {
        # Квик 260923 (AUTOREJ-REPORT, D-F): ключ и default НЕ меняются — вкладка автоотказов
        # (auto_reject_sheet_tab ниже) обновляется в ТОЙ ЖЕ каденции, отдельного интервала под
        # неё не заводим. Подпись расширена на обе вкладки, чтобы менеджер не искал вторую
        # настройку, которой нет.
        "type": "int", "group": "system", "label": "⏱ Вкладки «Незавершённые» и автоотказов: автообновление",
        "prompt": (
            "Как часто бот сам обновляет вкладку незавершённых регистраций и вкладку "
            "автоотказов (если задана) в таблице.\n\n"
            "В ЧАСАХ. Примеры:\n2 = раз в два часа (по умолчанию)\n1 = каждый час\n\n"
            "Новое значение действует сразу."
        ),
        "default": 2,
    },
    # Quick 260907-4ai (P0 SkillUp5): если облако было недоступно в момент отправки анкеты,
    # бот сам повторяет выгрузку файла — эта настройка задаёт частоту проверки очереди.
    "resume_retry_minutes": {
        "type": "int", "group": "system", "label": "☁️ Повтор выгрузки резюме в облако",
        "prompt": (
            "Если облако было недоступно в момент отправки анкеты, бот сам повторит "
            "выгрузку файла — здесь настраивается, как часто он проверяет очередь.\n\n"
            "В МИНУТАХ. Примеры:\n10 = каждые 10 минут (по умолчанию)\n30 = реже\n\n"
            "Новое значение действует сразу."
        ),
        "default": 10,
    },
    # Квик 260911-mx6: сеялка состояний приёмки — тестер одной командой /uat ставит СВОЙ
    # аккаунт в нужное состояние без ручного заполнения анкеты. Дефолт тумблера ВЫКЛ
    # обязателен: операция необратимо стирает данные, менеджер включает её осознанно и
    # только на время приёмки.
    "uat_seed_enabled": {
        "type": "enum", "group": "system", "label": "🧪 Сеялка состояний /uat",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    "uat_seed_testers": {
        "type": "list", "group": "system", "label": "🧪 Кто может пользоваться /uat",
        "prompt": (
            "Кто может пользоваться командой /uat — по одному на строку ИЛИ через «;» "
            "(на телефоне Enter отправляет сообщение раньше, чем допишете список).\n\n"
            "Можно «@ник», можно числовой id, например:\n@qleafye; 873278697\n\n"
            "⚠️ Вне приёмки список стоит очистить, а тумблер «Сеялка состояний /uat» "
            "выключить."
        ),
        "default": None,
    },

    # Квик 260914-rgr (RGR-01..07, D-3/D-11): чат делегатов. Интервал сверки — в «🔧 Система»
    # рядом с прочими интервалами джоб (как allowlist_refresh_minutes выше). Сами ключи
    # привязки (id/название чата) РЕГИСТРИРУЮТСЯ в реестре (правило проекта «ключи настроек —
    # в реестре»), но в `_SYSTEM_FIELD_ORDER` (handlers/settings/admin_settings.py) НЕ добавляются:
    # значение пишет сам бот при добавлении его в группу, экрана ручного ввода id у менеджера
    # не появляется — «бот для людей», id руками не вводим.
    "chat_refresh_minutes": {
        "type": "int", "group": "system", "label": "⏱ Чат делегатов: как часто сверять состав",
        "prompt": (
            "Как часто бот сверяет состав чата делегатов с Telegram (кто реально состоит, "
            "кто вышел) — отдельно от событий вступления/выхода, которые бот ловит сразу.\n\n"
            "В МИНУТАХ. Примеры:\n360 = раз в 6 часов (по умолчанию)\n60 = каждый час\n\n"
            "Новое значение действует сразу."
        ),
        "default": 360,
    },
    "delegate_chat_id": {
        "type": "text", "group": "system", "label": "💬 Чат делегатов (id)",
        "prompt": (
            "Значение пишет сам бот, когда его добавляют в группу администратором — "
            "руками менять не нужно."
        ),
        "default": "",
    },
    "delegate_chat_title": {
        "type": "text", "group": "system", "label": "💬 Чат делегатов (название)",
        "prompt": (
            "Значение пишет сам бот, когда его добавляют в группу администратором — "
            "руками менять не нужно."
        ),
        "default": "",
    },
    # Форум-ночь п.8 (идея №19, SOS): та же форма, что delegate_chat_id/delegate_chat_title
    # выше — composite per-city вариант собирает cities.per_city_key напрямую (services/sos.py),
    # эти два ключа per_city НЕ несут (см. её докстринг, D-7 chat_tracking).
    "sos_chat_id": {
        "type": "text", "group": "system", "label": "🆘 Чат SOS (id)",
        "prompt": (
            "Значение пишет сам бот при привязке чата SOS (раздел «🆘 SOS» → «🔗 Привязать чат "
            "SOS») — руками менять не нужно."
        ),
        "default": "",
    },
    "sos_chat_title": {
        "type": "text", "group": "system", "label": "🆘 Чат SOS (название)",
        "prompt": (
            "Значение пишет сам бот при привязке чата SOS — руками менять не нужно."
        ),
        "default": "",
    },

    # ── Phase 09.2 (B): group "menu" — тумблеры кнопок главного меню ────────────────────
    # Source of these 9 keys/labels: keyboards/builders.py::MENU_BUTTONS (copied byte-for-
    # byte, emoji included). Deliberately `type: "enum"`, options ["on", "off"], NOT
    # `type: "toggle"`. Reason: `reg_engine.REG_DEFAULTS` is derived from SETTINGS_SCHEMA by
    # filtering `type == "toggle" and group == "reg_questions"`, and `reg_presets.
    # apply_reg_preset` unconditionally sweeps EVERY REG_DEFAULTS key on every tap of an
    # event-type preset (forum/conference/skillup/…), writing "on"/"off" to each. If menu_*
    # were "toggle"-typed AND group "reg_questions", tapping any preset in the admin UI would
    # silently force every menu button off (none of them match a reg_q_* preset name). This is
    # the SAME established workaround already used by payment_enabled/consent_enabled/
    # role_reg_manager_enabled/event_city_enabled — all documented "NOT toggle" for the exact
    # same reason. (Two keys — `reg_scoring_enabled`/`reject_rules_enabled` — take the OTHER
    # valid escape hatch instead: stay `type: "toggle"` for the manager-facing UI, group
    # "apps" keeps them out of REG_DEFAULTS, and `reg_engine.MODULE_SWITCH_TOGGLES` is the
    # explicit allowlist a preset may still opt one of them into — see their entries below and
    # `reg_presets.apply_reg_preset`.)
    # `per_city: True` — Phase 09.2 (A): kept as an editable, per-city-overridable setting,
    # same mechanism as any other per_city key. Consumers (get_main_menu_kb, the admin
    # "🔘 Кнопки главного меню" screen) are NOT migrated in this plan — they stay on raw
    # get_setting reads until plans 09.2-03/09.2-06; registry and raw reads coexist by
    # design during incremental migration (Phase 6 invariant).
    "menu_referral": {
        "type": "enum", "group": "menu", "label": "🔗 Моя реферальная ссылка",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "menu_invites": {
        "type": "enum", "group": "menu", "label": "👥 Мои приглашённые",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "menu_info": {
        "type": "enum", "group": "menu", "label": "ℹ️ Информация о форуме",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    # D-29 (владелец 24.09, FORUM-CHECKIN.md): одна кнопка вместо двух — интерактивная
    # программа сессий/залов (handlers/forum/program.py, был отдельный ключ menu_schedule) стала
    # запасным видом ВНУТРИ этой же кнопки, когда фото не загружено. Кнопка рисуется, пока
    # есть фото ИЛИ у города делегата есть хотя бы одна сессия (`database.db.
    # has_program_sessions_for_city`, keyboards/builders.py::get_main_menu_kb).
    "menu_program": {
        "type": "enum", "group": "menu", "label": "📅 Программа форума",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "menu_speakers": {
        "type": "enum", "group": "menu", "label": "🗣 Спикеры",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "menu_contacts": {
        "type": "enum", "group": "menu", "label": "📞 Контакты",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "menu_question": {
        "type": "enum", "group": "menu", "label": "❓ Задать вопрос",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    # Quick 260906-8uq (FAQ-01..06): форма записи ДОСЛОВНО как у соседних кнопок меню — экран
    # «🔘 Кнопки меню» и пер-городные резолверы подхватывают её автоматически по группе `menu`.
    # Сама кнопка рисуется только пока в FAQ есть хотя бы один включённый пункт
    # (`database.db.has_faq_for_city`, keyboards/builders.py::get_main_menu_kb).
    "menu_faq": {
        "type": "enum", "group": "menu", "label": "❓ Частые вопросы",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "menu_coins": {
        "type": "enum", "group": "menu", "label": "🪙 Мои баллы",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "menu_game_tasks": {
        "type": "enum", "group": "menu", "label": "🎯 Задания",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    # Phase 19 (D-10): текстовая reply-кнопка «📱 Приложение» рядом с «🎯 Задания». Форма
    # записи ОБЯЗАНА совпадать с menu_game_tasks — экран «🔘 Кнопки меню» и пер-городные
    # резолверы подхватывают кнопку по группе `menu` автоматически. Сама кнопка рисуется
    # только при включённом тумблере miniapp_enabled (точки входа — план 19-08).
    "menu_miniapp": {
        "type": "enum", "group": "menu", "label": "📱 Приложение",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    # Phase 27 (27-04, LANG-01): переключатель языка анкеты в главном меню. Форма записи —
    # та же группа/тип/опции, что у прочих menu_* (экран «🔘 Кнопки меню» и пер-городные
    # резолверы подхватывают её автоматически по группе `menu`), но `default: "off"` —
    # ЕДИНСТВЕННОЕ отступление от конвенции menu_* default "on" в этом файле (см.
    # `tests/test_settings_percity_resolver.py::_MENU_DEFAULT_OVERRIDES`). Причина: кнопка не
    # должна «внезапно появиться» у всех событий в момент, когда план 27 просто попадает в
    # прод, — её включает менеджер explicitly, ПОСЛЕ того как включил сам модуль
    # (`delegate_lang_enabled`, group="toggles" выше) и увидел, что перевод анкеты готов.
    # `keyboards/builders.py::get_main_menu_kb` дополнительно гейтит эту кнопку модулем (тот
    # же приём, что у menu_miniapp/miniapp_enabled) — value=="on" здесь одной не достаточно.
    "menu_lang": {
        "type": "enum", "group": "menu", "label": "🌐 Язык / Language",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },

    # ── Phase 15 (15-02, D-19): экран «📊 Дашборд» — тумблеры блоков веб-дашборда. Только
    # чекбоксы фиксированного набора (CLAUDE.md «бот для людей» — кодовые значения ключей
    # менеджеру не показываем, текстовый ввод не просим). Own group "dashboard" — эти ключи
    # намеренно НЕ добавлены в handlers.settings.admin_settings.SETTINGS_FIELDS/SETTINGS_GROUPS: у них
    # свой отдельный экран (handlers/settings/admin_dashboard.py), попадание в «Прочие» дало бы вторую
    # конкурирующую поверхность правки (тот же принцип, что применён к role_caps_* в Phase 8).
    # Блоки страницы слушаются города страницы. «Источники» и «UTM» общие:
    # сравнение событий города не держит.
    #
    # Дефолты "on" у всех блоков, КРОМЕ dashboard_block_game — "off". Глобального тумблера
    # самого модуля геймификации в реестре нет (есть только per_city пункт меню
    # menu_game_tasks), поэтому D-12 «гейма показывается только при включённом модуле»
    # реализуется этим явным менеджерским тумблером плюс проверкой наличия данных на стороне
    # дашборда — а не выдуманным новым флагом модуля.
    "dashboard_block_funnel": {
        "type": "enum", "group": "dashboard", "label": "🪜 Воронка",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "dashboard_block_dynamics": {
        "type": "enum", "group": "dashboard", "label": "📈 Динамика по дням",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "dashboard_block_universities": {
        "type": "enum", "group": "dashboard", "label": "🏫 ВУЗы",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "dashboard_block_sources": {
        "type": "enum", "group": "dashboard", "label": "📢 Источники",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "dashboard_block_courses": {
        "type": "enum", "group": "dashboard", "label": "📖 Курсы",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "dashboard_block_study_fields": {
        "type": "enum", "group": "dashboard", "label": "🎯 Направления",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "dashboard_block_dropout": {
        "type": "enum", "group": "dashboard", "label": "🚪 Где бросают",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "dashboard_block_utm": {
        "type": "enum", "group": "dashboard", "label": "🔗 Показывать метки кампаний (UTM) на дашборде",
        "options": ["on", "off"], "default": "on",
        "prompt": "Создать ссылку можно в чате бота через /admin → «Ссылки с метками» → «Новая ссылка».",
    },
    "dashboard_block_months": {
        "type": "enum", "group": "dashboard", "label": "📅 По месяцам",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "dashboard_block_game": {
        "type": "enum", "group": "dashboard", "label": "🎮 Гейма",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    # Phase 32 (32-02, D-04): блок появляется, только когда менеджер его включил (дефолт
    # "off" — как у dashboard_block_game); срез данных строит план 32-09. Как и остальные
    # dashboard_block_*, намеренно НЕ в handlers.settings.admin_settings._GAME_FIELD_ORDER — у ключей
    # группы dashboard свой экран (handlers/settings/admin_dashboard.py).
    "dashboard_block_ambassadors": {
        "type": "enum", "group": "dashboard", "label": "🏅 Амбассадоры",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "dashboard_block_referrals": {
        "type": "enum", "group": "dashboard", "label": "🔗 Рефералы",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    # Делегации вузов: таблица «вуз → ЦА в форме / в боте / пришли». По умолчанию выключен —
    # блок нужен только на событии, где подключена форма делегаций.
    "dashboard_block_delegations": {
        "type": "enum", "group": "dashboard", "label": "🏫 Делегации",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "dashboard_block_it3plus": {
        "type": "enum", "group": "dashboard", "label": "💻 В IT от 3 лет",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "dashboard_block_case_optin": {
        "type": "enum", "group": "dashboard", "label": "🧩 Хотят в кейс",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    # Итоги опросов и анкет на странице «🎪 Статистика форума» (раздел «Опросы»). Включён
    # по умолчанию — менеджер не находил итоги вне бота; выключается, если раздел не нужен.
    "dashboard_block_polls": {
        "type": "enum", "group": "dashboard", "label": "📊 Опросы (страница форума)",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    # Квик 260921: своя иконка вкладки браузера дашборда статистики — НЕ `miniapp_logo`
    # (лого в шапке Mini App, отдельный ключ/поверхность). Загружается документом (PNG/ICO,
    # НЕ фото — Telegram пережимает фото в JPEG) с экрана «🎭 Пресеты и ручки оформления»
    # (handlers/settings/admin_miniapp_theme.py), тексты/правила — shared/favicon.py. Резолвер
    # порядка favicon -> miniapp_logo -> статика АЙСЕК — dashboard/main.py::_favicon_url.
    "dashboard_favicon": {
        "type": "file", "group": "dashboard", "label": "🔖 Иконка вкладки дашборда",
        "prompt": None, "default": None,
    },

    # ── Phase 19 (D-06): экран «🎨 Оформление» Mini App — тумблеры, оформление, чекбоксы
    # разделов и тексты, которых нет в группах game/menu. Own group "miniapp": как и
    # dashboard_block_*, эти ключи НЕ добавляются в handlers.settings.admin_settings.SETTINGS_FIELDS/
    # SETTINGS_GROUPS — у них своя поверхность правки (план 19-08), иначе они всплыли бы в
    # «📦 Прочие» второй конкурирующей поверхностью. per_city нет — приложение одно на стек.
    #
    # Дефолт miniapp_enabled — "off": новая поверхность включается менеджером осознанно.
    # Все miniapp_section_* по умолчанию "on". Тексты экранов бота (game_*/menu_*) здесь НЕ
    # дублируются — экраны читают существующие ключи (правило Phase 17.1: 0 хардкода).
    # Выключено — закрыто только делегатам: персонал входит всегда (services/access/miniapp_access.py).
    "miniapp_enabled": {
        "type": "enum", "group": "miniapp", "label": "📱 Mini App включён",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    "miniapp_staff_only": {
        "type": "enum", "group": "miniapp", "label": "🔒 Только менеджерам",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    "miniapp_accent": {
        "type": "text", "group": "miniapp", "label": "🎨 Цвет акцента",
        "prompt": (
            "Цвет акцента приложения в формате HEX: решётка и шесть символов после неё, "
            "например #037EF3. Базовый синий АЙСЕК — #037EF3."
        ),
        "default": "#037EF3",
    },
    "miniapp_logo": {
        "type": "photo", "group": "miniapp", "label": "🖼 Лого мероприятия",
        "prompt": "Отправьте фото логотипа — оно появится в шапке приложения.",
        "default": None,
    },
    # Quick 260915-4mw (ANIM-01..06): дефолт "auto" = сегодняшнее поведение приложения — ключ
    # заводится, ничего не переключая молча. Варианта «принудительно full» НЕТ намеренно: он
    # снял бы защиту слабых Android в Telegram WebView (motion.js::resolveMotionTier, авто-
    # понижение на слабых ядрах) — менеджер может только ОСЛАБИТЬ движение, никогда не усилить
    # его выше того, что уже посчитала автологика. Ключ читает клиент через
    # `_shell_context()::motion_setting` -> `<body data-motion-setting>` (см. miniapp/routers/
    # page.py) — CSS/JS решают уровень раньше первой отрисовки, самому /app/api/me для этого
    # ходить не нужно.
    "miniapp_motion": {
        "type": "enum", "group": "miniapp", "label": "✨ Анимации приложения",
        "options": ["auto", "micro", "off"],
        "option_labels": {
            "auto": "Авто — по устройству", "micro": "Только лёгкие", "off": "Выключить",
        },
        "prompt": None, "default": "auto",
    },
    # Разделы-чекбоксы: по одному на экран приложения (делегат + менеджер).
    "miniapp_section_tasks": {
        "type": "enum", "group": "miniapp", "label": "🎯 Задания",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "miniapp_section_coins": {
        "type": "enum", "group": "miniapp", "label": "🪙 Баллы",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "miniapp_section_leaderboard": {
        "type": "enum", "group": "miniapp", "label": "🏆 Рейтинг",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "miniapp_section_profile": {
        "type": "enum", "group": "miniapp", "label": "👤 Профиль",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "miniapp_section_review": {
        "type": "enum", "group": "miniapp", "label": "🎮 Проверка сдач",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "miniapp_section_admin_tasks": {
        "type": "enum", "group": "miniapp", "label": "🗂 Задания (менеджер)",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "miniapp_section_stats": {
        "type": "enum", "group": "miniapp", "label": "📊 Статистика",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "miniapp_section_settings": {
        "type": "enum", "group": "miniapp", "label": "⚙️ Настройки",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    # Phase 21 Plan 02 (FORM-SYNC-05, D-08): раздел анкеты делегата. Label едет в
    # body.dataset.sectionLabels и становится подписью плитки хаба — отдельного ключа
    # плитки не заводим (miniapp/routers/page.py:62).
    "miniapp_section_form": {
        "type": "enum", "group": "miniapp", "label": "📝 Анкета",
        "options": ["on", "off"], "prompt": (
            "Выключено — исчезают: плитка «📝 Анкета» в хабе, кнопка «Заполнить в "
            "приложении» после приветствия бота, «✏️ Изменить анкету» в профиле, кнопка "
            "приложения в догонялке брошенных анкет."
        ), "default": "on",
    },
    # Quick 260906-8uq (FAQ-05): раздел делегата «❓ Частые вопросы» — рядом с остальными
    # делегатскими разделами (после "form", до "review", как в miniapp/deps.py::SECTIONS).
    "miniapp_section_faq": {
        "type": "enum", "group": "miniapp", "label": "❓ Частые вопросы",
        "options": ["on", "off"], "prompt": (
            "Выключено — исчезают плитка «❓ Частые вопросы» в приложении делегата и сам экран"
            " с вопросами."
        ), "default": "on",
    },
    # Phase 23 (APP-TINDER-01, D-09/D-13): раздел отбора заявок менеджера — «тиндер» карточек.
    "miniapp_section_applications": {
        "type": "enum", "group": "miniapp", "label": "🗂 Отбор заявок",
        "options": ["on", "off"], "prompt": (
            "Выключено — исчезают плитка «🗂 Отбор заявок» в приложении менеджера и сам экран "
            "отбора."
        ), "default": "on",
    },
    # Quick 260904-2cj (QJRN-01..04): раздел журнала вопросов делегатов менеджера.
    "miniapp_section_questions": {
        "type": "enum", "group": "miniapp", "label": "❓ Вопросы делегатов",
        "options": ["on", "off"], "prompt": (
            "Выключено — исчезают плитка «❓ Вопросы делегатов» в приложении менеджера и сам "
            "экран вопросов."
        ), "default": "on",
    },
    # Phase 12 (FORUM-CHECKIN.md, D-08): раздел «Сканер» менеджера — отметка на форуме.
    "miniapp_section_checkin": {
        "type": "enum", "group": "miniapp", "label": "🎫 Сканер (чек-ин)",
        "options": ["on", "off"], "prompt": (
            "Выключено — исчезают плитка «🎫 Сканер» в приложении менеджера и сам экран "
            "сканера. Право «✅ Чек-ин» у людей остаётся — скрывается только вход в сканер из "
            "приложения."
        ), "default": "on",
    },
    "miniapp_empty_questions": {
        "type": "text", "group": "miniapp", "label": "❓ Пустой журнал вопросов",
        "prompt": "Текст, когда вопросов делегатов пока нет (например: «Вопросов пока нет.»).",
        "default": "Вопросов пока нет.",
    },
    "miniapp_questions_answer_button": {
        "type": "text", "group": "miniapp", "label": "❓ Кнопка «Отправить ответ»",
        "prompt": "Подпись кнопки отправки ответа делегату под раскрытым вопросом.",
        "default": "Отправить ответ",
    },
    "miniapp_questions_sent_toast": {
        "type": "text", "group": "miniapp", "label": "❓ Тост «Ответ отправлен»",
        "prompt": "Текст тоста сразу после того, как ответ ушёл делегату.",
        "default": "Ответ отправлен",
    },
    # Quick 260904-kk6 (Q2): плейсхолдер и подпись кнопки-тоггла формы ответа — раньше были
    # литералами в questions.js (плейсхолдер) и иконкой без подписи для скринридера (тоггл).
    "miniapp_questions_answer_placeholder": {
        "type": "text", "group": "miniapp", "label": "❓ Подсказка в пустом поле ответа",
        "prompt": "Серый текст-подсказка в пустом поле ответа делегату (например: «Ответ делегату»).",
        "default": "Ответ делегату",
    },
    "miniapp_questions_answer_toggle_label": {
        "type": "text", "group": "miniapp", "label": "❓ Кнопка «Ответить на вопрос»",
        "prompt": (
            "Подпись кнопки-иконки, которая раскрывает форму ответа под вопросом — её слышит "
            "менеджер со скринридером, на экране показана только иконка."
        ),
        "default": "Ответить",
    },
    # Quick 260906-8uq (FAQ-06): кнопка «В FAQ» под отвеченным вопросом журнала в приложении —
    # симметрично боту (задача 4), но без полноценного экрана правки (follow-up, not_in_scope).
    "miniapp_questions_to_faq_button": {
        "type": "text", "group": "miniapp", "label": "❓ Кнопка «В FAQ»",
        "prompt": "Подпись кнопки, которая кладёт отвеченный вопрос в FAQ.",
        "default": "❓ В FAQ",
    },
    "miniapp_questions_to_faq_saved_toast": {
        "type": "text", "group": "miniapp", "label": "❓ Тост «Пункт добавлен в FAQ»",
        "prompt": "Текст тоста сразу после того, как пункт сохранён в FAQ.",
        "default": "Добавлено в FAQ",
    },
    # Тексты, специфичные для Mini App (человеческие дефолты — менеджер может не трогать).
    "miniapp_open_text": {
        "type": "text", "group": "miniapp", "label": "💬 Сообщение с кнопкой приложения",
        "prompt": (
            "Текст сообщения, которое бот присылает вместе с кнопкой «Открыть приложение» "
            "(например: «Задания, баллы и рейтинг — в одном экране», если на событии есть геймификация)."
        ),
        "default": "Всё о мероприятии — в одном экране. Открывай приложение 👇",
    },
    "miniapp_open_button": {
        "type": "text", "group": "miniapp", "label": "🔘 Подпись кнопки приложения",
        "prompt": "Подпись кнопки, открывающей приложение (например: «📱 Открыть приложение»).",
        "default": "📱 Открыть приложение",
    },
    "miniapp_open_in_bot_text": {
        "type": "text", "group": "miniapp", "label": "🤖 Экран «откройте через бота»",
        "prompt": (
            "Текст, который видит человек, открывший приложение не из Telegram "
            "(например: «Это приложение открывается из бота — нажмите кнопку ниже»)."
        ),
        "default": (
            "Это приложение открывается из бота. Нажмите «📱 Приложение» в меню бота — "
            "и всё заработает."
        ),
    },
    "miniapp_login_button": {
        "type": "text", "group": "miniapp", "label": "🔑 Кнопка входа для менеджеров",
        "prompt": "Подпись кнопки запасного входа через Telegram (например: «Войти через Telegram»).",
        "default": "Войти через Telegram",
    },
    "miniapp_login_hint": {
        "type": "text", "group": "miniapp", "label": "ℹ️ Пояснение под кнопкой входа",
        "prompt": (
            "Короткое пояснение под кнопкой входа: для кого она и что сделать после "
            "(например: «Вход для менеджеров. После входа вернитесь на адрес приложения»)."
        ),
        "default": (
            "Вход для менеджеров. После входа вернитесь на адрес приложения — оно откроется "
            "в обычном браузере."
        ),
    },
    "miniapp_session_expired_text": {
        "type": "text", "group": "miniapp", "label": "⏳ Сессия истекла",
        "prompt": "Текст при истёкшей сессии (например: «Сессия истекла — откройте приложение заново»).",
        "default": "Сессия истекла — откройте приложение заново.",
    },
    "miniapp_disabled_text": {
        "type": "text", "group": "miniapp", "label": "🚧 Приложение выключено",
        "prompt": "Текст, когда приложение выключено тумблером (например: «Приложение временно недоступно»).",
        "default": "Приложение временно недоступно. Всё то же самое есть в боте.",
    },
    "miniapp_no_access_text": {
        "type": "text", "group": "miniapp", "label": "⛔ Нет доступа",
        "prompt": "Текст, когда раздел недоступен или выключен (например: «Этот раздел вам недоступен»).",
        "default": "Этот раздел сейчас недоступен.",
    },
    "miniapp_upload_too_large_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "📦 Файл слишком большой",
        "prompt": "Текст при файле больше 20 МБ (например: «Файл больше 20 МБ — пришлите его через бота»).",
        "default": "Файл больше 20 МБ — пришлите его через бота.",
    },
    # Квик 27.09: отказ Telegram по файлу сдачи
    "miniapp_upload_file_rejected_text": {
        "type": "text", "group": "miniapp", "label": "🖼 Файл не принят Telegram",
        "prompt": "Текст, когда Telegram не принял файл сдачи задания (например, фото в формате "
                  "HEIC или повреждённый файл). Подскажите, что сделать вместо этого.",
        "default": "Этот файл не получилось отправить. Сделайте скриншот или сохраните как JPG — "
                   "или сдайте задание в чате с ботом, прикрепив файлом.",
    },
    "miniapp_upload_failed_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "📡 Файл не загрузился (обрыв связи)",
        "prompt": "Текст, когда файл сдачи не дошёл до сервера или Telegram недоступен. "
                  "{name} заменится на имя файла (например: «Не удалось загрузить «{name}» — "
                  "попробуйте ещё раз»).",
        "default": "Не удалось загрузить «{name}» — попробуйте ещё раз.",
    },
    "miniapp_upload_cover_not_image_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🖼 Обложка задания — не картинка",
        "prompt": "Текст, когда в обложку задания выбрали не картинку (например: «Обложка должна "
                  "быть картинкой»).",
        "default": "Обложка должна быть картинкой — файл другого типа не подойдёт.",
    },
    # Quick 260911-5ij (W2): пять текстов состояний — доставляются во фронт-оболочку через
    # data-screen-texts (page.py::SCREEN_TEXT_KEYS), а не хардкодятся в JS. Первые два красят
    # общую обёртку первичной загрузки экрана (guardedRender в ui.js), последние три — гейт
    # экрана сдачи по task.can_submit.
    "miniapp_load_error_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "⚠️ Текст «не удалось загрузить»",
        "prompt": (
            "Текст, когда экран приложения не смог загрузиться (обрыв связи или ошибка "
            "сервера) — виден делегату вместо пустого экрана."
        ),
        "default": "Не удалось загрузить данные. Проверьте связь и нажмите «Повторить».",
    },
    "miniapp_retry_button": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🔁 Кнопка «Повторить»",
        "prompt": "Подпись кнопки повторной загрузки экрана после ошибки.",
        "default": "Повторить",
    },
    # Квик 12.09 (UI-аудит, пункт 3): шестой ключ SCREEN_TEXT_KEYS — обрыв сети на любом шаге
    # анкеты (не только на первичной загрузке экрана, как miniapp_load_error_text выше) раньше
    # давал пустую плашку (12 мест в screens/form.js звали errorText(err, "")).
    # Приёмка 10.10: счётчик операций на главной был литералом «N операций» — «4 операций».
    "miniapp_coins_ops_count_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🪙 Счётчик операций с баллами на главной",
        "prompt": (
            "Подпись у раздела баллов на главной приложения. «{n}» подставится числом операций. "
            "Три формы слова через «|» в фигурных скобках ({операция|операции|операций}) "
            "подставятся сами по числу — 1/2-4/остальное."
        ),
        "default": "{n} {операция|операции|операций}",
    },
    "miniapp_network_error_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "📡 Текст «нет связи» в приложении",
        "prompt": (
            "Текст, когда запрос из приложения не дошёл до сервера (обрыв сети на любом шаге "
            "анкеты) — виден делегату вместо пустой плашки."
        ),
        "default": "Не дошло до сервера. Проверьте связь и попробуйте ещё раз.",
    },
    "miniapp_submit_pending_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🕓 Текст «сдача уже на проверке»",
        "prompt": (
            "Текст на экране сдачи, если по заданию уже есть ответ на проверке — форма ответа "
            "не показывается."
        ),
        "default": "Задание уже отправлено и ждёт проверки — решение придёт в бот.",
    },
    "miniapp_submit_approved_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "✅ Текст «задание уже принято»",
        "prompt": "Текст на экране сдачи, если задание уже принято — форма ответа не показывается.",
        "default": "Это задание уже принято.",
    },
    "miniapp_submit_limit_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🚫 Текст «попытки закончились»",
        "prompt": (
            "Текст на экране сдачи, если попытки по заданию закончились (лимит пересдач "
            "исчерпан) — форма ответа не показывается."
        ),
        "default": "Попытки по этому заданию закончились. Напишите менеджеру, если это ошибка.",
    },
    "miniapp_profile_edit_hint": {
        "type": "text", "group": "miniapp", "label": "✏️ Подсказка «Изменить — в боте»",
        "prompt": "Подсказка у кнопки «Изменить — в боте» в профиле (например: «Анкета правится в боте»).",
        "default": "Анкета правится в боте — кнопка откроет нужный шаг.",
    },
    "miniapp_upload_caption_delegate": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "📎 Подпись копии сдачи",
        "prompt": "Подпись файла, который бот пересылает делегату как копию сдачи (например: «копия сдачи»).",
        "default": "копия сдачи",
    },
    "miniapp_upload_caption_staff": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "📎 Подпись файла менеджера",
        "prompt": "Подпись файла, загруженного менеджером из приложения (например: «загружено из приложения»).",
        "default": "загружено из приложения",
    },
    # Quick 260904-8o3 Task 2 (E3): менеджер, который сам одобренный делегат, по
    # `is_staff_upload` всегда «делегат» — ассет оформления настроек грузится с ЯВНЫМ
    # контекстом (`target=settings_asset`), поэтому у него собственный ключ подписи, а не
    # caption_staff (тот остаётся для обложек заданий, moderate_game).
    "miniapp_upload_caption_settings": {
        "type": "text", "group": "miniapp", "label": "🎨 Подпись ассета оформления",
        "prompt": (
            "Подпись файла, загруженного менеджером в настройках оформления Mini App "
            "(например: «Файл сохранён — можно выбрать его в настройках оформления»)."
        ),
        "default": "🎨 Файл сохранён — можно выбрать его в настройках оформления.",
    },
    # Phase 21 Plan 02 (FORM-SYNC-05, Pattern 5): подпись копии резюме, которую бот шлёт
    # делегату в чат после загрузки резюме через приложение — третьей рядом с caption_delegate/
    # caption_staff выше (та же тройка подписей загрузки Mini App).
    "miniapp_upload_caption_resume": {
        "type": "text", "group": "miniapp", "label": "📎 Подпись копии резюме",
        "prompt": "Подпись файла-копии резюме, которую бот присылает делегату в чат (например: «📎 Резюме получено»).",
        "default": "📎 Резюме получено",
    },
    "miniapp_confirm_disable_text": {
        "type": "text", "group": "miniapp", "label": "⚠️ Подтверждение: выключить приложение",
        "prompt": (
            "Текст второго тапа при выключении Mini App — что именно пропадёт (например: "
            "«Выключить приложение для делегатов? Менеджеры по-прежнему смогут им пользоваться»)."
        ),
        "default": (
            "Выключить приложение для делегатов? Оно исчезнет у всех делегатов, а менеджеры "
            "по-прежнему смогут им пользоваться — сканер, первая настройка, настройки."
        ),
    },
    "miniapp_confirm_staff_only_text": {
        "type": "text", "group": "miniapp", "label": "⚠️ Подтверждение: скрыть от делегатов",
        "prompt": (
            "Текст второго тапа при включении «Только менеджерам» — что именно пропадёт "
            "(например: «Скрыть приложение от делегатов?»)."
        ),
        "default": (
            "Скрыть приложение от делегатов? Оно останется доступным только менеджерам, "
            "делегаты увидят его снова, когда вы выключите этот тумблер."
        ),
    },

    # ── Phase 19.1 Plan 02 (D-03/D-04/D-07/D-08/D-15/D-16/D-18): ручки пресетов оформления —
    # shared/web_theme.py разрешает их в CSS-переменные, «🎨 Оформление» бота их выставляет (план
    # 19.1-07). miniapp_accent НЕ дублируется новым ключом — существующий ключ остаётся
    # «акцентом» ради миграции уже настроенных стендов (UI-SPEC).
    "miniapp_theme_preset": {
        "type": "enum", "group": "miniapp", "label": "🎭 Пресет оформления",
        "options": ["bluebook", "youlead", "realtalk", "custom"],
        # Слово в слово с handlers/settings/admin_miniapp_theme.py::_PRESET_LABELS + кнопка «Своя»
        # (custom — единственный вариант вне web_theme.PRESETS, сторож
        # tests/test_ru_brand_wording_260824.py:88 держит это соответствие).
        "option_labels": {
            "bluebook": "АЙСЕК — классика", "youlead": "Юлид", "realtalk": "РилТолк",
            "custom": "Своя",
        },
        "prompt": None, "default": "bluebook",
    },
    "miniapp_theme_secondary": {
        "type": "text", "group": "miniapp", "label": "🎨 Вторичный цвет",
        "prompt": (
            "Вторичный цвет оформления в формате HEX: решётка и шесть символов после неё, "
            "например #F48924."
        ),
        "default": "#F48924",
    },
    "miniapp_theme_bg": {
        "type": "text", "group": "miniapp", "label": "🎨 Цвет фона",
        "prompt": (
            "Цвет фона приложения в формате HEX: решётка и шесть символов после неё, "
            "например #F3F4F7."
        ),
        "default": "#F3F4F7",
    },
    "miniapp_theme_heading_font": {
        "type": "enum", "group": "miniapp", "label": "🔤 Шрифт заголовков",
        "options": ["raleway", "raleway_italic", "lato"],
        # Слово в слово с handlers/settings/admin_miniapp_theme.py::_FONT_LABELS, порядок тот же.
        "option_labels": {
            "raleway": "Raleway — строгий", "raleway_italic": "Raleway курсив — игривый",
            "lato": "Lato — нейтральный",
        },
        "prompt": None, "default": "raleway",
    },
    "miniapp_theme_playful_tone": {
        "type": "enum", "group": "miniapp", "label": "😄 Игривый тон текстов",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    "miniapp_theme_pattern_enabled": {
        "type": "enum", "group": "miniapp", "label": "✨ Бренд-паттерн на фоне",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    "miniapp_theme_pattern": {
        "type": "photo", "group": "miniapp", "label": "🖼 Паттерн плиты",
        "prompt": (
            "Отправьте картинку фирменного паттерна — она ляжет фоном синей плиты на "
            "экранах приложения. Без неё используется паттерн выбранного набора "
            "оформления: «Юлид» — фирменный, «АЙСЕК — классика» — без паттерна."
        ),
        "default": None,
    },
    # Оформление карточки QR делегата (services/forum/qr_card_theme.py, экран «🎨 Оформление» →
    # «🎟 Карточка QR»). Общие на событие, не по городам. Дефолты = карточка «как была»: синий фон,
    # белый заголовок, оранжевая плашка, встроенное лого АЙСЕК, все элементы включены.
    # Палитра одна на три цветовых ключа, порядок кнопок = порядок options.
    "qr_card_bg_color": {
        "type": "enum", "group": "miniapp", "label": "🎟 Карточка QR: фон",
        "options": list(_QR_CARD_PALETTE_LABELS), "option_labels": dict(_QR_CARD_PALETTE_LABELS),
        "prompt": None, "default": "blue",
    },
    "qr_card_text_color": {
        "type": "enum", "group": "miniapp", "label": "🎟 Карточка QR: цвет заголовка",
        "options": list(_QR_CARD_PALETTE_LABELS), "option_labels": dict(_QR_CARD_PALETTE_LABELS),
        "prompt": None, "default": "white",
    },
    "qr_card_accent_color": {
        "type": "enum", "group": "miniapp", "label": "🎟 Карточка QR: цвет плашки",
        "options": list(_QR_CARD_PALETTE_LABELS), "option_labels": dict(_QR_CARD_PALETTE_LABELS),
        "prompt": None, "default": "orange",
    },
    "qr_card_bg_image": {
        "type": "photo", "group": "miniapp", "label": "🎟 Карточка QR: картинка фона",
        "prompt": (
            "Отправьте картинку фона карточки QR — фото или файлом PNG/JPEG. Она растянется на "
            "всю карточку за белым блоком с кодом, лишнее по краям обрежется. Без неё фон — "
            "выбранный цвет."
        ),
        "default": None,
    },
    "qr_card_logo": {
        "type": "photo", "group": "miniapp", "label": "🎟 Карточка QR: своё лого",
        "prompt": (
            "Отправьте лого для карточки QR — оно встанет в левый верхний угол над заголовком. "
            "Лого с прозрачным фоном присылайте файлом PNG (фото Telegram прозрачность "
            "теряет). Без своего лого — белое лого АЙСЕК."
        ),
        "default": None,
    },
    "qr_card_show_watermark": {
        "type": "enum", "group": "miniapp", "label": "🎟 Карточка QR: надписи на фоне",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "qr_card_show_logo": {
        "type": "enum", "group": "miniapp", "label": "🎟 Карточка QR: лого",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "qr_card_show_city": {
        "type": "enum", "group": "miniapp", "label": "🎟 Карточка QR: город под именем",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "qr_card_show_footer": {
        "type": "enum", "group": "miniapp", "label": "🎟 Карточка QR: плашка-подсказка",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "miniapp_logo_dark": {
        "type": "photo", "group": "miniapp", "label": "🌙 Лого для тёмной темы",
        "prompt": (
            "Отправьте фото логотипа для тёмной темы — необязательно, без него используется "
            "обычное лого."
        ),
        "default": None,
    },
    "miniapp_cover": {
        "type": "photo", "group": "miniapp", "label": "🖼 Обложка приложения",
        "prompt": "Отправьте фото обложки — она появится на приветственном экране.",
        "default": None,
    },
    "miniapp_cover_dark": {
        "type": "photo", "group": "miniapp", "label": "🌙 Обложка для тёмной темы",
        "prompt": (
            "Отправьте фото обложки для тёмной темы — необязательно, без него используется "
            "обычная обложка."
        ),
        "default": None,
    },
    "miniapp_sticker_empty": {
        "type": "photo", "group": "miniapp", "label": "🖼 Стикер «пусто»",
        "prompt": "Отправьте стикер/картинку для пустых списков (заданий, баллов и т.п.).",
        "default": None,
    },
    "miniapp_sticker_success": {
        "type": "photo", "group": "miniapp", "label": "🖼 Стикер «успех»",
        "prompt": "Отправьте стикер/картинку для экрана успеха (сдача принята и т.п.).",
        "default": None,
    },
    "miniapp_sticker_error": {
        "type": "photo", "group": "miniapp", "label": "🖼 Стикер «ошибка»",
        "prompt": "Отправьте стикер/картинку для экрана ошибки.",
        "default": None,
    },
    "miniapp_sticker_top1": {
        "type": "photo", "group": "miniapp", "label": "🖼 Стикер «топ-1»",
        "prompt": "Отправьте стикер/картинку для делегата на первом месте рейтинга.",
        "default": None,
    },
    "miniapp_coin_icon": {
        "type": "photo", "group": "miniapp", "label": "🪙 Своя иконка монеты",
        "prompt": (
            "Отправьте свою иконку монеты — необязательно, без неё используется иконка "
            "пресета."
        ),
        "default": None,
    },
    "miniapp_onboarding_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "👋 Текст приветственного экрана",
        "prompt": (
            "Слоган под заголовком на первом открытии приложения (например: «Делаешь задания "
            "— получаешь баллы.»)."
        ),
        "default": "Делаешь задания — получаешь баллы.",
    },
    "miniapp_onboarding_cta": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "👋 Кнопка приветственного экрана",
        "prompt": "Подпись кнопки на приветственном экране (например: «Погнали»).",
        "default": "Погнали",
    },
    # Phase 23.1 (UI-REDESIGN-03): привет-экран — герой, заголовок и шаги «как это работает»
    "miniapp_onboarding_hero": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "👋 Заголовок приветственного экрана",
        "prompt": "Крупный курсивный заголовок на первом экране приложения (например: «Привет!»).",
        "default": "Привет!",
    },
    "miniapp_onboarding_steps_title": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "👋 Надзаголовок «Как это работает»",
        "prompt": (
            "Надпись над списком шагов на приветственном экране (например: «Как это работает»)."
        ),
        "default": "Как это работает",
    },
    "miniapp_onboarding_steps": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "👋 Шаги «Как это работает»",
        "prompt": (
            "Три шага приветственного экрана. Каждый шаг с новой мысли, шаги разделяйте точкой "
            "с запятой; внутри шага заголовок и пояснение разделяйте тире с пробелами. Пример: "
            "Заполни анкету — 14 вопросов, минут на пять.; Делай задания — сторис и фото."
        ),
        "default": (
            "Заполни анкету — 14 вопросов, минут на пять. Черновик сохраняется сам.; "
            "Делай задания — сторис, фото, знакомства с делегатами из других городов.; "
            "Копи баллы — на мероприятии обменяешь их на призы."
        ),
    },
    # Phase 23.1 (UI-REDESIGN-02): тексты хаба делегата — плита, факты, надзаголовки, якорь
    "miniapp_hub_balance_eyebrow": {
        "type": "text", "group": "miniapp", "label": "🏷 Надзаголовок баланса в хабе",
        "prompt": "Надпись над числом баллов на первом экране приложения (например: «Твой баланс»).",
        "default": "Твой баланс",
        "per_city": True,
    },
    "miniapp_hub_balance_unit": {
        "type": "text", "group": "miniapp", "label": "🪙 Подпись единицы баланса в хабе",
        "prompt": "Слово после числа баллов на первом экране приложения (например: «баллов»).",
        "default": "баллов",
        "per_city": True,
    },
    "miniapp_hub_tasks_fact_text": {
        "type": "text", "group": "miniapp", "label": "🎯 Факт «заданий сдано» в хабе",
        "prompt": (
            "Строка «сколько заданий сдано» на первом экране приложения. Обязаны быть обе "
            "подстановки {done} (сдано) и {total} (всего активных заданий) — они заменяются "
            "числами автоматически, например: «{done} из {total} заданий сдано»."
        ),
        "default": "{done} из {total} заданий сдано",
        "per_city": True,
    },
    "miniapp_hub_days_fact_text": {
        "type": "text", "group": "miniapp", "label": "🗓 Факт «дней до старта» в хабе",
        "prompt": (
            "Строка обратного отсчёта до форума на первом экране приложения. Обязана быть "
            "подстановка {days} (сколько дней осталось) — заменяется числом автоматически, "
            "например: «{days} дней до старта»."
        ),
        "default": "{days} дней до старта",
        "per_city": True,
    },
    "miniapp_hub_countdown_date": {
        "type": "text", "group": "miniapp", "label": "🗓 Дата отсчёта до мероприятия",
        "prompt": (
            "Дата начала события в формате ДД.ММ.ГГГГ, например 12.09.2026 — из неё считается "
            "«сколько дней осталось» на главном экране приложения. Пусто — строки с обратным "
            "отсчётом не будет."
        ),
        "default": None,
        "per_city": True,
    },
    "miniapp_hub_next_eyebrow": {
        "type": "text", "group": "miniapp", "label": "🏷 Надзаголовок «Следующее» в хабе",
        "prompt": (
            "Надпись над карточкой ближайшего задания на первом экране приложения (например: "
            "«Следующее»)."
        ),
        "default": "Следующее",
        "per_city": True,
    },
    "miniapp_hub_sections_eyebrow": {
        "type": "text", "group": "miniapp", "label": "🏷 Надзаголовок «Разделы» в хабе",
        "prompt": "Надпись над списком разделов на первом экране приложения (например: «Разделы»).",
        "default": "Разделы",
        "per_city": True,
    },
    # Quick 260904-aup (UAT D3): плита «Анкета на проверке / заявка отклонена» над плитками
    # хаба (`GET /app/api/hub/status`) — до этого делегат, отправивший анкету, видел почти
    # пустой хаб с одной плиткой «Анкета» и не понимал, что происходит.
    "miniapp_hub_pending_heading_text": {
        "type": "text", "group": "miniapp", "label": "⏳ Заголовок «Анкета на проверке» в хабе",
        "prompt": "Заголовок плиты, которую видит делегат дома, пока его заявка на рассмотрении.",
        "default": "⏳ Анкета на проверке",
        "per_city": True,
    },
    "miniapp_hub_pending_body_text": {
        "type": "text", "group": "miniapp", "label": "⏳ Текст «Анкета на проверке» в хабе",
        "prompt": (
            "Текст под заголовком «Анкета на проверке». Обязана быть подстановка {days} — "
            "заменяется числом дней из настройки «⏳ Анкета на проверке: обычно за сколько "
            "дней ответ» ниже, например: «Заявку получили, ответ придёт сюда же, в чат с "
            "ботом, обычно за {days} дн.»"
        ),
        "default": "Заявку получили. Ответ придёт сюда же, в чат с ботом, обычно за {days} дн.",
        "per_city": True,
    },
    "miniapp_hub_pending_days": {
        "type": "int", "group": "miniapp", "label": "⏳ Анкета на проверке: обычно за сколько дней ответ",
        "prompt": (
            "Через сколько дней делегат обычно получает решение по заявке — подставляется в "
            "текст «Анкета на проверке» выше вместо {days}. В ДНЯХ, например: 3."
        ),
        "default": 3,
        "per_city": True,
    },
    "miniapp_hub_rejected_heading_text": {
        "type": "text", "group": "miniapp", "label": "❌ Заголовок «Заявка отклонена» в хабе",
        "prompt": "Заголовок плиты, которую видит делегат дома, если его заявку отклонили.",
        "default": "❌ Заявка отклонена",
        "per_city": True,
    },
    "miniapp_hub_rejected_body_text": {
        "type": "text", "group": "miniapp", "label": "❌ Текст «Заявка отклонена» в хабе",
        "prompt": "Текст под заголовком «Заявка отклонена» — решение организаторов уже пришло в чат.",
        "default": "Решение организаторов пришло в чат с ботом. Анкету можно поправить и подать заново.",
        "per_city": True,
    },
    "miniapp_hub_rejected_cta_text": {
        "type": "text", "group": "miniapp", "label": "❌ Кнопка «Подать заново» в хабе",
        "prompt": "Подпись кнопки на плите «Заявка отклонена», ведущей на экран анкеты.",
        "default": "Подать заново",
        "per_city": True,
    },
    # Quick 260904-liz: строка причины отказа на плите «Заявка отклонена» — до этой правки
    # делегат видел только «решение пришло в чат» и не понимал, что поправить в анкете.
    "miniapp_hub_rejected_reason_text": {
        "type": "text", "group": "miniapp", "label": "❌ Строка «Причина» на плите «Заявка отклонена»",
        "prompt": (
            "Строка с причиной отказа на плите «Заявка отклонена» в приложении делегата. "
            "Обязательна подстановка {reason} — вместо неё встанет причина, которую менеджер "
            "написал при отказе. Если причины нет (старый отказ), строка не показывается вовсе."
        ),
        "default": "Причина: {reason}",
        "per_city": True,
    },
    # Приёмка 17.09 (п.1): постоянное место реф-ссылки в хабе делегата (`GET /app/api/hub` ->
    # `referral`) — до этого ссылку можно было увидеть только один раз, на терминальном
    # экране анкеты («Хочу свою ссылку»), или в чате кнопкой «🔗 Моя реферальная ссылка»
    # (`keyboards/builders.py::MENU_BUTTONS`). Правило видимости — ТО ЖЕ, что у этой кнопки:
    # тумблер `menu_referral` (per_city) + одобренная заявка (сам маршрут уже требует
    # `delegate_gate`, аналог `ensure_registered`). Заголовок блока и подпись кнопки
    # «Скопировать» переиспользуют существующие ключи финального экрана анкеты
    # (`miniapp_form_ambassador_copy_button_text`/`_copied_toast_text`) — второй набор тех
    # же по смыслу текстов не заводится.
    "miniapp_hub_referral_label_text": {
        "type": "text", "group": "miniapp", "label": "🔗 Подпись раздела «Моя реферальная ссылка»",
        "prompt": (
            "Подпись постоянного места реф-ссылки на первом экране приложения — то же слово, "
            "что видит делегат в чате на кнопке «🔗 Моя реферальная ссылка»."
        ),
        "default": "🔗 Моя реферальная ссылка",
        "per_city": True,
    },
    "miniapp_hub_referral_invites_text": {
        "type": "text", "group": "miniapp", "label": "🔗 Число приглашённых рядом со ссылкой",
        "prompt": (
            "Строка под ссылкой — сколько человек уже пришло по ней (второй тумблер "
            "«👥 Мои приглашённые» должен быть включён, иначе строки не будет). Обязательна "
            "подстановка {count} — вместо неё встанет число."
        ),
        "default": "Приглашено по твоей ссылке: {count}",
        "per_city": True,
    },
    # Quick 260903 (дашборд из хаба менеджера): подпись плитки «Дашборд» в хабе менеджера —
    # сам адрес НЕ здесь. `config.DASHBOARD_PUBLIC_URL`/`cfg.public_url` остаются деплойным
    # значением (D-05/D-19, handlers/admin.py:332, handlers/settings/admin_dashboard.py) — заводить
    # второй bot_settings-ключ для того же адреса значило бы держать URL в двух местах,
    # которые могут разойтись. Плитка появляется в хабе сама, когда адрес задан при деплое.
    "miniapp_tile_dashboard_label": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🏷 Подпись плитки «Дашборд» в хабе менеджера",
        "prompt": (
            "Текст на плитке, которая открывает веб-дашборд из хаба менеджера мини-приложения "
            "(например: «📊 Дашборд»)."
        ),
        "default": "📊 Дашборд",
    },
    # Phase 23.1 (UI-REDESIGN-05): подписи профиля делегата по макету 04-profile.png
    "miniapp_profile_contacts_eyebrow": {
        "type": "text", "group": "miniapp", "label": "👤 Надзаголовок «контакты»",
        "prompt": "Надпись над разделом контактов в профиле делегата (например: «Контакты»).",
        "default": "Контакты",
        "per_city": True,
    },
    "miniapp_profile_form_eyebrow": {
        "type": "text", "group": "miniapp", "label": "📝 Надзаголовок «анкета»",
        "prompt": "Надпись над разделом ответов анкеты в профиле делегата (например: «Анкета»).",
        "default": "Анкета",
        "per_city": True,
    },
    "miniapp_profile_form_progress_text": {
        "type": "text", "group": "miniapp", "label": "📝 Строка заполненности анкеты",
        "prompt": (
            "Строка «сколько вопросов анкеты заполнено» в профиле делегата. Обязаны быть обе "
            "подстановки {filled} (заполнено) и {total} (всего вопросов) — заменяются числами "
            "автоматически, например: «{filled} из {total} вопросов»."
        ),
        "default": "{filled} из {total} вопросов",
        "per_city": True,
    },
    "miniapp_profile_submitted_text": {
        "type": "text", "group": "miniapp", "label": "📝 Пометка «отправлена»",
        "prompt": (
            "Пометка даты подачи анкеты в профиле делегата. Обязана быть подстановка {date} — "
            "заменяется датой автоматически, например: «Отправлена {date}»."
        ),
        "default": "Отправлена {date}",
        "per_city": True,
    },
    "miniapp_profile_edited_text": {
        "type": "text", "group": "miniapp", "label": "📝 Пометка «изменена»",
        "prompt": (
            "Пометка даты правки анкеты в профиле делегата — дописывается к пометке подачи "
            "через « · », только если анкету правили. Обязана быть подстановка {date} — "
            "заменяется датой автоматически, например: «изменена {date}»."
        ),
        "default": "изменена {date}",
        "per_city": True,
    },
    # D-10 (23.1-CONTEXT.md O-2): дата одобрения заявки — третий, необязательный фрагмент той
    # же строки (после «Отправлена…»/«изменена…»), только если заявка уже одобрена.
    "miniapp_profile_approved_text": {
        "type": "text", "group": "miniapp", "label": "📝 Пометка «одобрена»",
        "prompt": (
            "Пометка даты одобрения заявки в профиле делегата — дописывается к пометке подачи "
            "через « · », только если заявка уже одобрена. Обязана быть подстановка {date} — "
            "заменяется датой автоматически, например: «одобрена {date}»."
        ),
        "default": "одобрена {date}",
        "per_city": True,
    },
    "miniapp_profile_privacy_note": {
        "type": "text", "group": "miniapp", "label": "🔒 Заметка о приватности анкеты",
        "prompt": (
            "Короткая заметка о приватности под анкетой в профиле делегата (например: «Анкету "
            "видит только менеджер АЙСЕК.»)."
        ),
        "default": (
            "Анкету видит только менеджер АЙСЕК. Город и трек после одобрения не меняются."
        ),
        "per_city": True,
    },
    # Quick 260904-aup Task 3 (UAT D10): имя в плите профиля у делегата БЕЗ поданной анкеты
    # (`users.full_name` тогда пуст) — фолбэк, когда даже first_name из Telegram недоступен
    # (cookie-вход дашборда его не несёт).
    "miniapp_profile_greeting_fallback_text": {
        "type": "text", "group": "miniapp", "label": "👋 Имя-заглушка в плите профиля",
        "prompt": (
            "Что печатать в плите профиля, если у делегата ещё нет анкеты и Telegram не отдал "
            "имя (например: «Привет!»)."
        ),
        "default": "Привет!",
        "per_city": True,
    },
    # Phase 23.1 (UI-REDESIGN-06): подписи карточки задания по макету 05-task.png
    "miniapp_task_todo_eyebrow": {
        "type": "text", "group": "miniapp", "label": "🎯 Надзаголовок «что сделать»",
        "prompt": "Надпись над описанием задания на его карточке (например: «Что сделать»).",
        "default": "Что сделать",
        "per_city": True,
    },
    "miniapp_task_proof_eyebrow": {
        "type": "text", "group": "miniapp", "label": "📎 Надзаголовок «нужно прислать»",
        "prompt": (
            "Надпись над блоком «что прислать в подтверждение» на карточке задания (например: "
            "«Нужно прислать»)."
        ),
        "default": "Нужно прислать",
        "per_city": True,
    },
    "miniapp_task_proof_note": {
        "type": "text", "group": "miniapp", "label": "📎 Пояснение к блоку «нужно прислать»",
        "prompt": (
            "Короткое пояснение под блоком «что прислать» на карточке задания (например: «На "
            "присланном должно быть видно, что задание выполнено.»)."
        ),
        "default": "На присланном должно быть видно, что задание выполнено.",
        "per_city": True,
    },
    "miniapp_task_deadline_left_text": {
        "type": "text", "group": "miniapp", "label": "⏳ Строка «сколько осталось»",
        "prompt": (
            "Строка «сколько дней осталось до дедлайна» на карточке задания. Обязана быть "
            "подстановка {days} — заменяется числом автоматически, например: «осталось {days} "
            "дн.»."
        ),
        "default": "осталось {days} дн.",
        "per_city": True,
    },
    "miniapp_task_review_note": {
        "type": "text", "group": "miniapp", "label": "🔍 Пометка «кто и как быстро проверяет»",
        "prompt": (
            "Короткая пометка, кто и как быстро проверяет сдачу, на карточке задания "
            "(например: «менеджер, обычно за день»)."
        ),
        "default": "менеджер, обычно за день",
        "per_city": True,
    },
    # Phase 23.1 (UI-REDESIGN-06): подписи плит списочных экранов — задания/монеты/рейтинг
    "miniapp_tasks_plate_eyebrow": {
        "type": "text", "group": "miniapp", "label": "🎯 Надзаголовок плиты заданий",
        "prompt": "Надпись над числом активных заданий на экране «Задания» (например: «Активные задания»).",
        "default": "Активные задания",
        "per_city": True,
    },
    "miniapp_leaderboard_plate_eyebrow": {
        "type": "text", "group": "miniapp", "label": "🏆 Надзаголовок плиты рейтинга",
        "prompt": "Надпись над своим местом на экране «Рейтинг» (например: «Твоё место»).",
        "default": "Твоё место",
        "per_city": True,
    },
    "miniapp_leaderboard_plate_unit": {
        "type": "text", "group": "miniapp", "label": "🏆 Подпись под местом в рейтинге",
        "prompt": (
            "Строка под своим местом на экране «Рейтинг». Обязана быть подстановка {total} "
            "(сколько всего участников) — заменяется числом автоматически, например: "
            "«из {total}»."
        ),
        "default": "из {total}",
        "per_city": True,
    },
    # Магазин баллов: экран «🛍 Магазин» делегата (miniapp/routers/shop.py).
    "miniapp_shop_closed_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: витрина закрыта",
        "prompt": "Что видит делегат на экране «Магазин», если витрину скрыли, пока экран был открыт.",
        "default": "Магазин сейчас закрыт — загляни позже.",
    },
    "miniapp_shop_empty_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: товаров нет",
        "prompt": "Текст на экране «Магазин», когда на витрине нет ни одного товара.",
        "default": "Товаров пока нет — загляни позже.",
    },
    "miniapp_shop_balance_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: баланс",
        "prompt": "Строка с балансом вверху экрана «Магазин».\n\nПодставляется:\n{balance} — баллов на счету\n\nПример: На счету: {balance} баллов",
        "placeholders": {"balance": "баллов на счету"},
        "default": "На счету: {balance} баллов",
    },
    "miniapp_shop_price_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: цена товара",
        "prompt": "Цена на карточке товара.\n\nПодставляется:\n{price} — цена в баллах\n\nПример: {price} баллов",
        "placeholders": {"price": "цена в баллах"},
        "default": "{price} баллов",
    },
    "miniapp_shop_stock_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: остаток товара",
        "prompt": "Сколько штук осталось — на карточке товара с ограниченным количеством.\n\nПодставляется:\n{n} — сколько осталось\n\nПример: Осталось {n}",
        "placeholders": {"n": "сколько осталось"},
        "default": "Осталось {n}",
    },
    "miniapp_shop_sold_out_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: товар закончился",
        "prompt": "Пометка на карточке товара, который закончился.",
        "default": "Закончился",
    },
    "miniapp_shop_limit_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: лимит в одни руки исчерпан",
        "prompt": "Пометка на карточке, когда делегат уже взял максимум этого товара.\n\nПодставляется:\n{n} — лимит в одни руки\n\nПример: Ты уже взял(а) максимум — {n} в одни руки",
        "placeholders": {"n": "лимит в одни руки"},
        "default": "Ты уже взял(а) максимум — {n} в одни руки",
    },
    "miniapp_shop_short_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: не хватает баллов",
        "prompt": "Пометка на карточке, когда баллов меньше цены.\n\nПодставляется:\n{n} — сколько баллов не хватает\n\nПример: Не хватает {n}",
        "placeholders": {"n": "сколько баллов не хватает"},
        "default": "Не хватает {n}",
    },
    "miniapp_shop_take_button_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: кнопка «Забронировать»",
        "prompt": "Кнопка брони на карточке товара. Баллы списываются сейчас — это стоимость брони, не оплата на стойке.",
        "default": "Забронировать",
    },
    "miniapp_shop_take_yes_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: кнопка «Да, списать за бронь»",
        "prompt": "Кнопка в подтверждении брони — списывает стоимость брони сейчас, на стойке повторно не списываем.",
        "default": "Да, списать за бронь",
    },
    "miniapp_shop_cancel_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: кнопка «Не надо»",
        "prompt": "Кнопка в подтверждении брони — передумал брать.",
        "default": "Не надо",
    },
    "miniapp_shop_reserve_off_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: бронь выключена",
        "prompt": "Подсказка на экране «Магазин», пока «Бронь делегатом» выключена.",
        "default": "Взять товар здесь пока нельзя — подходи к стойке магазина на мероприятии и покажи свой QR.",
    },
    "miniapp_shop_reserved_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: бронь оформлена",
        "prompt": "Сообщение после брони в приложении.\n\nПодставляются:\n{title} — товар\n{code} — код выдачи",
        "placeholders": {"title": "товар", "code": "код выдачи брони"},
        "default": "Забронировано: «{title}». Код выдачи — {code}. Покажи QR или назови код на стойке магазина.",
    },
    "miniapp_shop_my_title_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: заголовок «Мои брони»",
        "prompt": "Заголовок блока броней делегата на экране «Магазин».",
        "default": "Мои брони",
    },
    "miniapp_shop_code_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: код выдачи брони",
        "prompt": "Строка под названием брони.\n\nПодставляется:\n{code} — код выдачи\n\nПример: Код выдачи: {code}",
        "placeholders": {"code": "код выдачи брони"},
        "default": "Код выдачи: {code}",
    },
    "miniapp_shop_qr_button_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: кнопка «Показать QR»",
        "prompt": "Кнопка у брони — показать QR для стойки.",
        "default": "Показать QR",
    },
    "miniapp_shop_cancel_button_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: кнопка «Отменить бронь»",
        "prompt": "Кнопка у брони — отменить её и вернуть баллы.",
        "default": "Отменить бронь",
    },
    "miniapp_shop_cancel_yes_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: кнопка «Да, отменить бронь»",
        "prompt": "Кнопка в подтверждении отмены брони.",
        "default": "Да, отменить бронь",
    },
    "miniapp_shop_keep_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🛍 Магазин: кнопка «Не отменять»",
        "prompt": "Кнопка в подтверждении отмены брони — оставить бронь.",
        "default": "Не отменять",
    },
    "miniapp_empty_admin_tasks": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Пустой список активных заданий",
        "prompt": "Текст, когда у менеджера ещё нет активных заданий (например: «Заданий пока нет.»).",
        "default": "Заданий пока нет.",
    },
    "miniapp_empty_admin_tasks_archived": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Пустой архив заданий",
        "prompt": "Текст, когда архив заданий менеджера пуст (например: «Архив пуст.»).",
        "default": "Архив пуст.",
    },
    "miniapp_empty_admin_coins": {
        "type": "text", "group": "miniapp", "label": "🪙 Пустой журнал баллов",
        "prompt": (
            "Текст, когда журнал ручных операций с баллами пуст (например: «Ручных операций "
            "пока не было.»)."
        ),
        "default": "Ручных операций пока не было.",
    },
    "miniapp_empty_review": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🔍 Пустая очередь проверки",
        "prompt": (
            "Текст, когда сдач на проверку нет вообще (например: «Сдач на проверке нет.»)."
        ),
        "default": "Сдач на проверке нет.",
    },
    "miniapp_empty_review_skipped": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🔍 Очередь проверки: всё пропущено",
        "prompt": (
            "Текст, когда менеджер пропустил все сдачи в очереди (сами сдачи остались). "
            "«{count}» подставится числом оставшихся сдач (например: «Пропущено всё — "
            "осталось {count}.»)."
        ),
        "default": "Пропущено всё — осталось {count}.",
    },

    # ── Phase 23 Plan 01 (APP-TINDER-01, D-05/D-06/D-08): надписи экрана «🗂 Отбор заявок»
    # Mini App — карточка-«тиндер», undo-тост, шторка причины отказа, фильтры-чипы. Правило
    # 0-хардкода (CLAUDE.md): ни одного русского литерала в JS.
    "miniapp_empty_applications": {
        "type": "text", "group": "miniapp", "label": "🗂 Пустая очередь заявок",
        "prompt": "Текст, когда заявок на модерации нет вообще (например: «Заявок на модерации нет.»).",
        "default": "Заявок на модерации нет.", "per_city": True,
    },
    "miniapp_empty_applications_skipped": {
        "type": "text", "group": "miniapp", "label": "🗂 Очередь заявок: всё пропущено",
        "prompt": (
            "Текст, когда менеджер пропустил все заявки в очереди (сами заявки остались). "
            "«{count}» подставится числом оставшихся заявок (например: «Пропущено всё — "
            "осталось {count}.»)."
        ),
        "default": "Пропущено всё — осталось {count}.", "per_city": True,
    },
    "miniapp_empty_applications_filtered": {
        "type": "text", "group": "miniapp", "label": "🗂 Заявок нет по фильтру",
        "prompt": "Текст, когда по включённому фильтру (трек/«изменённые») заявок нет (например: «По этому фильтру заявок нет — снимите фильтр.»).",
        "default": "По этому фильтру заявок нет — снимите фильтр.", "per_city": True,
    },
    "miniapp_applications_filters_label": {
        "type": "text", "group": "miniapp", "label": "🗂 Заголовок фильтров заявок",
        "default": "Фильтры", "per_city": True,
    },
    "miniapp_applications_reset_filters": {
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка сброса фильтров заявок",
        "default": "Сбросить фильтры", "per_city": True,
    },
    "miniapp_applications_resume_heading": {
        "type": "text", "group": "miniapp", "label": "🗂 Заголовок резюме в заявке",
        "default": "Резюме", "per_city": True,
    },
    "miniapp_applications_resume_unavailable": {
        "type": "text", "group": "miniapp", "label": "🗂 Резюме недоступно",
        "default": "В анкете указано резюме, но открыть его не удалось.", "per_city": True,
    },
    "miniapp_applications_previous_button": {
        "type": "text", "group": "miniapp", "label": "🗂 Возврат к предыдущей заявке",
        "default": "Предыдущая заявка", "per_city": True,
    },
    "miniapp_applications_show_all": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка «Показать всё»",
        "prompt": "Подпись кнопки, которая разворачивает остальные ответы анкеты. Вместо {count} появится число скрытых ответов.",
        "default": "Остальные ответы ({count})",
    },
    # Quick 260904-kk6 (D17): та же кнопка в раскрытом состоянии — до этой правки подпись не
    # менялась обратно на «Показать всё» после сворачивания.
    "miniapp_applications_hide_all": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка «Свернуть»",
        "prompt": "Подпись той же кнопки карточки заявки, когда остальные ответы анкеты уже развёрнуты (нажатие сворачивает их обратно).",
        "default": "Свернуть",
    },
    "miniapp_applications_undo_button": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка «Отменить»",
        "prompt": "Подпись кнопки отмены в тосте после решения по заявке.",
        "default": "Отменить",
    },
    "miniapp_applications_approved_toast": {
        "type": "text", "group": "miniapp", "label": "🗂 Тост «Принято»",
        "prompt": "Текст тоста сразу после одобрения заявки.",
        "default": "Принято",
    },
    "miniapp_applications_rejected_toast": {
        "type": "text", "group": "miniapp", "label": "🗂 Тост «Отклонено»",
        "prompt": "Текст тоста сразу после отклонения заявки.",
        "default": "Отклонено",
    },
    "miniapp_applications_undone_toast": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Тост «Отменено»",
        "prompt": "Текст тоста после того, как менеджер нажал «Отменить» и заявка вернулась в очередь.",
        "default": "Отменено — заявка вернулась в очередь.",
    },
    "miniapp_applications_approve_all_confirm": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Подтверждение «Принять всех»",
        "prompt": (
            "Текст подтверждения массового одобрения в приложении. Вместо {count} бот "
            "подставит число заявок, название города допишется отдельной строкой — как в "
            "боте. Например: «Одобрить все {count} заявок? Отменить будет нельзя.»"
        ),
        "default": "Одобрить все {count} заявок? Отменить будет нельзя.",
    },
    "miniapp_applications_reject_no_reason": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка «Отклонить без причины»",
        "prompt": "Подпись кнопки отказа без указания причины в шторке отказа.",
        "default": "Отклонить без причины",
    },
    "miniapp_applications_reject_own_reason": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка «Своя причина»",
        "prompt": "Подпись кнопки, которая открывает поле произвольного текста причины отказа.",
        "default": "Своя причина",
    },
    # Phase 30 (30-05, задача 1, решение владельца №5, 30-CONTEXT.md): вторая половина решения —
    # менеджер видит прямо у поля, что этот текст дословно уедет делегату (`users.reject_reason`
    # → 30-UI-SPEC.md § «Экран статуса заявки», карточка причины без подписи менеджера). Один
    # ключ на ОБЕ поверхности: placeholder текстового поля в шторке отказа Mini App
    # (`miniapp/routers/page.py::APPLICATIONS_TEXT_KEYS`, `screens/applications.js`) и приписка
    # к тому же вопросу в чате бота (`handlers/applications/admin_moderation.py::appr_reject_start`) — вторым
    # источником текста не заводим, менеджер правит подсказку один раз для обеих.
    "miniapp_applications_reject_hint_text": {
        "type": "text", "group": "miniapp", "label": "🗂 Подсказка у поля причины отказа",
        "prompt": (
            "Серая подсказка в поле причины отказа в приложении; в боте та же строка "
            "дописывается к вопросу о причине. Причину потом увидит делегат. Например: «Это "
            "увидит делегат — без грубостей и личных данных»."
        ),
        "default": "Это увидит делегат — без грубостей и личных данных.",
    },
    # Квик 260904-7e7 (D18): шторка отказа стала модальным низовым листом — своя кнопка отмены.
    "miniapp_applications_reject_cancel": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка «Отмена» в шторке отказа",
        "prompt": "Подпись кнопки закрытия шторки отказа без выбора причины.",
        "default": "Отмена",
    },
    # Найдено планом 23-05 (D-25): экрану «🗂 Отбор заявок» не хватало ещё шести подписей —
    # без них пришлось бы либо хардкодить текст в JS, либо не подписывать кнопку вовсе.
    "miniapp_applications_approve_button": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка «Принять»",
        "prompt": (
            "Подпись кнопки принятия заявки в приложении (свайп вправо делает то же самое). "
            "На компьютере видна на кнопке, на телефоне её зачитывает экранный диктор. "
            "Например: «Принять»."
        ),
        "default": "Принять",
    },
    "miniapp_applications_reject_button": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка «Отклонить»",
        "prompt": (
            "Подпись кнопки отказа в приложении (свайп влево открывает то же окно причины). "
            "На компьютере видна на кнопке, на телефоне её зачитывает экранный диктор. "
            "Например: «Отклонить»."
        ),
        "default": "Отклонить",
    },
    "miniapp_applications_next_button": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка «Дальше»",
        "prompt": (
            "Подпись кнопки, которая открывает следующую заявку и ничего по текущей не решает. "
            "Свайп вправо по-прежнему принимает заявку."
        ),
        "default": "Пропустить заявку",
    },
    "miniapp_applications_restart_button": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка «С начала»",
        "prompt": (
            "Подпись кнопки, когда все заявки в очереди пролистаны. "
            "Возвращает к первой, решения не отменяет."
        ),
        "default": "С начала",
    },
    "miniapp_applications_resume_open": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка «Открыть резюме»",
        "prompt": "Подпись кнопки, которая открывает приложенный файл резюме.",
        "default": "Открыть резюме",
    },
    # Приёмка 17.09 (п.2): развилка резюме R2b (СкиллАп 5) — делегат дал ссылку вместо файла;
    # отдельная подпись, «Открыть резюме» неточно называет чужую ссылку-профиль.
    "miniapp_applications_resume_open_link": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка «Открыть ссылку»",
        "prompt": "Подпись кнопки, которая открывает ссылку резюме (делегат дал ссылку вместо файла).",
        "default": "Открыть ссылку",
    },
    "miniapp_applications_resume_none": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Текст «Резюме не приложено»",
        "prompt": "Текст на месте резюме, если делегат его не приложил (и текстом не ответил).",
        "default": "Резюме не приложено",
    },
    "miniapp_applications_history_label": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Заголовок «История правок»",
        "prompt": "Заголовок свёрнутого блока истории правок анкеты на карточке заявки.",
        "default": "История правок",
    },
    # Task 3 (D-07): «Принять всех N» и честное «отменить уже нельзя» вместо молчания.
    "miniapp_applications_approve_all_button": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Кнопка «Принять всех N»",
        "prompt": "Подпись кнопки массового одобрения в шапке очереди. «{count}» подставится числом заявок в очереди.",
        "default": "Принять всех {count}",
    },
    "miniapp_applications_undo_too_late": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🗂 Текст «Отменить уже нельзя»",
        "prompt": "Спокойный текст, когда менеджер нажал «Отменить», но окно уже истекло (эффекты решения уже ушли делегату) — план 23-05.",
        "default": "Решение уже отправлено делегату — отменить нельзя.",
    },
    "miniapp_applications_filter_all": {
        "type": "text", "group": "miniapp", "label": "🗂 Фильтр «Все»",
        "prompt": "Подпись чипа-фильтра «без фильтра по треку».",
        "default": "Все", "per_city": True,
    },
    # Task 3 (D-08): три подписи трек-чипов — API 23-04 отдавал только chips.all/changed.
    "miniapp_applications_filter_full": {
        "type": "text", "group": "miniapp", "label": "🗂 Фильтр «Полный трек»",
        "prompt": "Подпись чипа-фильтра «только заявки полного трека».",
        "default": "Полный", "per_city": True,
    },
    "miniapp_applications_filter_party": {
        "type": "text", "group": "miniapp", "label": "🗂 Фильтр «Вечеринка»",
        "prompt": "Подпись чипа-фильтра «только заявки трека вечеринки».",
        "default": "Вечеринка", "per_city": True,
    },
    "miniapp_applications_filter_short": {
        "type": "text", "group": "miniapp", "label": "🗂 Фильтр «Краткая анкета»",
        "prompt": "Подпись чипа-фильтра «только заявки краткой анкеты (акция)».",
        "default": "Краткая", "per_city": True,
    },
    "miniapp_applications_filter_changed": {
        "type": "text", "group": "miniapp", "label": "🗂 Фильтр «Изменённые»",
        "prompt": "Подпись чипа-фильтра «только изменённые/повторные заявки».",
        "default": "Изменённые", "per_city": True,
    },
    # Правила автоотказа: чип «только помеченные правилами» (D-20) — точная копия соседа выше.
    "miniapp_applications_filter_flagged": {
        "type": "text", "group": "miniapp", "label": "🗂 Фильтр «Помечены правилом»",
        "prompt": "Подпись чипа-фильтра «только заявки, помеченные правилом автоотказа».",
        "default": "Помечены правилом", "per_city": True,
    },

    # ── Phase 22 Plan 02 (WEB-SET-02/03, D-15, 22-UI-SPEC § Copywriting Contract): надписи
    # веб-экрана «⚙️ Настройки» Mini App — правило 0-хардкода (Phase 17.1), тот же паттерн, что
    # miniapp_confirm_disable_text выше. Подписи редактора читаются по выбранному городу.
    # Подписи/подсказки самих настроек здесь не дублируются — их
    # рендерит экран из существующего label/prompt каждого ключа (D-06).
    "miniapp_settings_search_placeholder_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🔍 Подсказка в строке поиска настроек",
        "prompt": (
            "Подсказка в пустой строке поиска настроек. Держите короткой — поле шириной "
            "с экран телефона обрезает длинный текст на середине слова."
        ),
        # Квик 12.09 (UI-аудит, пункт 10): прежний дефолт («Найти настройку — например,
        # «приветствие» или «дедлайн»») резался на 390px-экране на середине слова.
        "default": "Найти настройку…",
    },
    "miniapp_settings_search_count_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🔍 Счётчик результатов поиска настроек",
        "prompt": (
            "Строка под поиском настроек. «{shown}» — сколько показано сейчас, «{total}» — "
            "сколько всего настроек."
        ),
        "default": "Показано {shown} из {total}",
    },
    # Квик 12.09 (UI-аудит, пункт 4): счётчик в шапке карточки группы настроек — был голым
    # числом (String(group.items.length)), 22-UI-SPEC §Typography требует «N из M». «{total}» —
    # тумблеры раздела + items всех групп раздела (тумблеры подняты НАД карточками групп).
    "miniapp_settings_group_count_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🔢 Счётчик в заголовке группы настроек",
        "prompt": (
            "Шапка карточки группы настроек. «{shown}» — настроек в этой группе, «{total}» — "
            "всего настроек в разделе."
        ),
        "default": "{shown} здесь · {total} в разделе",
    },
    "miniapp_settings_search_empty_heading_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🔍 Заголовок пустого поиска настроек",
        "prompt": "Заголовок, когда поиск по настройкам ничего не нашёл.",
        "default": "Ничего не нашлось",
    },
    "miniapp_settings_search_empty_body_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🔍 Текст пустого поиска настроек",
        "prompt": "Пояснение под заголовком пустого поиска настроек.",
        "default": "Ищу по названию, подсказке и известным словам. Новое слово находится, если оно есть в этих полях.",
    },
    "miniapp_settings_search_suggest_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🔍 Подсказка похожих слов поиска настроек",
        "prompt": (
            "Строка под пустым результатом поиска настроек, если нашлись близкие слова. "
            "«{suggestions}» подставится списком предложенных слов."
        ),
        "default": "Возможно, вы имели в виду: {suggestions}",
    },
    "miniapp_settings_value_default_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🏷 Маркер поля «по умолчанию»",
        "prompt": "Маркер состояния поля настройки, когда оно не менялось.",
        "default": "по умолчанию",
    },
    "miniapp_settings_value_set_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🏷 Маркер поля «задано»",
        "prompt": "Маркер состояния поля настройки, когда менеджер задал своё значение.",
        "default": "задано",
    },
    "miniapp_settings_value_not_set_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🏷 Маркер поля «не задано»",
        "prompt": "Маркер-плейсхолдер поля настройки, у которого нет ни своего, ни дефолтного значения.",
        "default": "не задано",
    },
    "miniapp_settings_reset_default_label_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🔄 Кнопка «Сбросить к умолчанию»",
        "prompt": "Подпись кнопки сброса поля настройки к значению по умолчанию.",
        "default": "Сбросить к умолчанию",
    },
    "miniapp_settings_reset_default_confirm_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🔄 Подтверждение сброса поля настройки",
        "prompt": (
            "Подтверждение, когда менеджер сбрасывает поле настройки к значению по умолчанию."
            " Вместо {default} подставится это значение. Например: «Значение вернётся к "
            "«{default}». Сбросить?»"
        ),
        "default": "Значение вернётся к «{default}». Сбросить?",
    },
    "miniapp_settings_reset_city_label_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🏙 Кнопка «Как везде» (сброс города)",
        "prompt": "Подпись кнопки сброса переопределения настройки для выбранного города.",
        "default": "Как везде",
    },
    "miniapp_settings_city_own_badge_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🏙 Маркер «своё значение города»",
        "prompt": "Маркер поля настройки, когда у выбранного города есть переопределение.",
        "default": "✏️ своё",
    },
    "miniapp_settings_city_default_badge_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🏙 Маркер «как везде»",
        "prompt": "Маркер поля настройки, когда у выбранного города нет своего переопределения.",
        "default": "как везде",
    },
    "miniapp_settings_city_override_count_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🏙 Счётчик переопределений по городам",
        "prompt": (
            "Маркер поля настройки при виде «все города» — «{count}» подставится числом "
            "городов со своим значением."
        ),
        "default": "🏙 {count}",
    },
    "miniapp_settings_city_override_list_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🏙 Список городов с переопределением",
        "prompt": (
            "Разворачивается по тапу на счётчик переопределений. «{cities}» подставится "
            "перечнем городов через запятую."
        ),
        "default": "Переопределено для: {cities}",
    },
    "miniapp_settings_preview_button_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "👁 Кнопка превью текста настройки",
        "prompt": "Кнопка под текстовым полем настройки с плейсхолдерами — открывает превью.",
        "default": "👁 Показать как увидит делегат",
    },
    "miniapp_settings_preview_heading_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "👁 Заголовок панели превью",
        "prompt": "Заголовок панели, показывающей текст настройки как его увидит делегат.",
        "default": "Так увидит делегат",
    },
    # Quick 260904-8o3 Task 3 (E5/E6): живая мини-плита в группе «🎨 Оформление» — реагирует на
    # смену пресета/паттерна/шрифта ДО сохранения (POST /app/api/admin/theme/preview).
    "miniapp_settings_theme_preview_heading_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🎨 Заголовок превью оформления",
        "prompt": "Заголовок над мини-плитой предпросмотра оформления в настройках.",
        "default": "Как это увидит делегат",
    },
    "miniapp_settings_theme_preview_eyebrow_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🎨 Надзаголовок мини-плиты превью",
        "prompt": "Маленькая подпись над числом на мини-плите предпросмотра (например: «Твой баланс»).",
        "default": "Твой баланс",
    },
    "miniapp_settings_theme_preview_sub_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🎨 Подпись под числом мини-плиты превью",
        "prompt": "Подпись под числом-образцом на мини-плите предпросмотра оформления.",
        "default": "баллов на счету",
    },
    "miniapp_settings_batch_bar_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "💾 Кнопка «Сохранить N изменений»",
        "prompt": (
            "Плавающая кнопка сохранения правок настроек. «{count}» подставится числом "
            "несохранённых изменений. Три формы слова через «|» в фигурных скобках "
            "({изменение|изменения|изменений}) подставятся сами по числу — 1/2-4/остальное."
        ),
        "default": "Сохранить {count} {изменение|изменения|изменений}",
    },
    "miniapp_settings_batch_discard_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "💾 Кнопка «Отменить правки»",
        "prompt": "Вторая кнопка панели сохранения — сбрасывает несохранённые правки настроек.",
        "default": "Отменить правки",
    },
    "miniapp_settings_diff_heading_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "💾 Заголовок диалога проверки изменений",
        "prompt": "Заголовок диалога, который показывает список правок настроек перед сохранением.",
        "default": "Проверьте изменения",
    },
    "miniapp_settings_diff_was_label_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "💾 Метка «Было» в диалоге изменений",
        "prompt": "Метка старого значения в строке диалога проверки изменений.",
        "default": "Было",
    },
    "miniapp_settings_diff_will_label_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "💾 Метка «Станет» в диалоге изменений",
        "prompt": "Метка нового значения в строке диалога проверки изменений.",
        "default": "Станет",
    },
    "miniapp_settings_diff_confirm_cta_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "💾 Кнопка подтверждения обычного сохранения",
        "prompt": "Кнопка подтверждения диалога изменений, когда в пачке нет опасных пунктов.",
        "default": "💾 Сохранить изменения",
    },
    "miniapp_settings_diff_confirm_dangerous_cta_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "💾 Кнопка подтверждения с опасным пунктом",
        "prompt": "Кнопка подтверждения диалога изменений, когда в пачке есть хотя бы один опасный пункт.",
        "default": "Да, сохранить",
    },
    "miniapp_settings_saved_toast_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "💾 Тост «Сохранено»",
        "prompt": "Тост после успешного пакетного сохранения настроек.",
        "default": "Сохранено",
    },
    "miniapp_settings_error_toast_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "💾 Тост ошибки сохранения",
        "prompt": "Тост при ошибке пакетного сохранения настроек, не привязанной к конкретному полю.",
        "default": "Не получилось сохранить — попробуйте ещё раз.",
    },
    "miniapp_settings_stale_badge_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "⚠️ Маркер «изменено в боте»",
        "prompt": (
            "Маркер поля настройки, чьё значение поменяли в боте, пока менеджер правил его "
            "в приложении."
        ),
        "default": "Изменено в боте",
    },
    "miniapp_settings_stale_current_value_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "⚠️ Актуальное значение из бота",
        "prompt": (
            "Строка под полем настройки, которое уже поменяли в боте, пока было открыто "
            "приложение. Вместо {value} подставится текущее значение. Например: «Сейчас: "
            "{value}»."
        ),
        "default": "Сейчас: {value}",
    },
    "miniapp_settings_stale_overwrite_label_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "⚠️ Кнопка «Перезаписать»",
        "prompt": "Кнопка в диалоге изменений — принять правку менеджера поверх значения из бота.",
        "default": "Перезаписать",
    },
    "miniapp_settings_stale_keep_label_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "⚠️ Кнопка «Оставить как в боте»",
        "prompt": "Кнопка в диалоге изменений — отменить локальную правку этого поля.",
        "default": "Оставить как в боте",
    },
    # Phase 28 (28-08, SU-08, A5): чекбокс-пикер `list` + `options_from_step` — подпись,
    # которую менеджер выбрал РАНЬШЕ, но которой уже нет в текущем списке вариантов вопроса
    # (28-UI-SPEC §8: «варианта больше нет», отдельной строкой-чипом с крестиком, значение не
    # теряется молча). Один текст на все ключи `options_from_step` — то же, что
    # `miniapp_settings_stale_badge_text` выше делает для другого вида «устарело».
    "miniapp_settings_option_gone_text": {
        "type": "text", "group": "miniapp", "label": "⚠️ Пропавший вариант списка",
        "prompt": (
            "Пометка у сохранённого варианта, который пропал из текущего списка вопроса "
            "анкеты (чекбокс-пикеры вроде «🧮 Правила балла»)."
        ),
        "default": "Варианта больше нет",
    },
    "miniapp_settings_sheets_needs_confirm_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "📄 Подтверждение режима вкладки таблицы",
        "prompt": (
            "Пункт в окне подтверждения, когда менеджер меняет название вкладки таблицы, а "
            "вкладка с таким именем уже есть. Бот подставит: {tab} — имя вкладки, {rows} — "
            "сколько в ней строк, {consequence} — что произойдёт с этими строками. Например: "
            "«Вкладка «{tab}» уже существует, в ней {rows} строк. {consequence}»"
        ),
        "default": "Вкладка «{tab}» уже существует, в ней {rows} строк. {consequence}",
    },
    "miniapp_settings_upload_413_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "📎 Ошибка загрузки: файл слишком большой",
        "prompt": (
            "Ошибка в настройках приложения, когда загружаемое фото или файл больше "
            "допустимого размера. Например: «Файл больше 20 МБ — уменьшите размер и "
            "попробуйте снова»."
        ),
        "default": "Файл больше 20 МБ — уменьшите размер и попробуйте снова.",
    },
    "miniapp_settings_upload_offline_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "📎 Ошибка загрузки: нет соединения",
        "prompt": (
            "Ошибка в настройках приложения, когда при загрузке фото или файла пропал "
            "интернет. Например: «Нет соединения — проверьте интернет и попробуйте снова»."
        ),
        "default": "Нет соединения — проверьте интернет и попробуйте снова.",
    },
    "miniapp_settings_upload_wrong_type_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "📎 Ошибка загрузки: не тот тип файла",
        "prompt": (
            "Ошибка в настройках приложения, когда загружен файл неподходящего вида "
            "(например, документ вместо фото). Например: «Этот тип файла не подходит для "
            "этого поля»."
        ),
        "default": "Этот тип файла не подходит для этого поля.",
    },
    "miniapp_settings_forbidden_text": {
        "type": "text", "group": "miniapp", "label": "⛔ Экран «нет прав» на настройках",
        "prompt": (
            "Сообщение в настройках приложения, когда у менеджера нет права «⚙️ Настройки» "
            "или он выбрал не свой город. Например: «Недостаточно прав для этого действия — "
            "обратитесь к тому, кто настраивал ваш доступ»."
        ),
        "default": "Недостаточно прав для этого действия — обратитесь к тому, кто настраивал ваш доступ.",
    },
    "miniapp_settings_loading_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "⏳ Текст загрузки экрана настроек",
        "prompt": "Индикатор при первичной загрузке списка настроек.",
        "default": "Загружаем настройки…",
    },
    "miniapp_settings_load_error_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "⚠️ Ошибка загрузки экрана настроек",
        "prompt": "Ошибка первичной загрузки списка настроек, рядом кнопка «Повторить».",
        "default": "Не удалось загрузить настройки — попробуйте ещё раз.",
    },
    "miniapp_settings_dangerous_saved_toast_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "⚡ Тост мгновенного сохранения опасного тумблера",
        "prompt": (
            "Тост после сохранения опасного тумблера тапом (сохраняется сразу, вне общего "
            "сохранения — отличается от обычного тоста «Сохранено»)."
        ),
        "default": "Сохранено сразу — это изменение применяется без общего сохранения.",
    },

    # ── Phase 22 Plan 02 (WEB-SET-02/03, план 22-01 `settings_ops.dangerous_confirm_key`):
    # тексты подтверждения для опасных ключей, у которых сегодня в боте нет подтверждения
    # вовсе — правило «подтверждение называет реальный ущерб» (CLAUDE.md), формулировкой в
    # духе miniapp_confirm_disable_text выше.
    "miniapp_settings_confirm_reg_mode_text": {
        "type": "text", "group": "miniapp", "label": "⚠️ Подтверждение: смена режима регистрации",
        "prompt": (
            "Текст подтверждения смены режима анкеты — какая форма перестанет открываться "
            "делегатам."
        ),
        "default": (
            "Сменить режим регистрации? Делегаты, которые ещё не отправили анкету, увидят "
            "другую форму — часть уже заполненных полей может исчезнуть с экрана."
        ),
    },
    "miniapp_settings_confirm_approval_mode_text": {
        "type": "text", "group": "miniapp", "label": "⚠️ Подтверждение: смена модерации заявок",
        "prompt": (
            "Текст подтверждения переключения модерации заявок — начнут ли заявки одобряться "
            "автоматически."
        ),
        "default": (
            "Сменить режим модерации? Новые заявки начнут одобряться автоматически (или, "
            "наоборот, перестанут) — уже поданные заявки это не тронет."
        ),
    },
    "miniapp_settings_confirm_event_type_text": {
        "type": "text", "group": "miniapp", "label": "⚠️ Подтверждение: смена типа события",
        "prompt": (
            "Текст подтверждения смены типа события — пресет включит/выключит модули оплаты "
            "и согласий."
        ),
        "default": (
            "Сменить тип события? Пресет переключит модули «Оплата» и «Согласия» (для "
            "конференции ещё включит вопрос «Локальный комитет») — часть настроенных текстов "
            "и вопросов может стать недоступна делегатам."
        ),
    },
    # Phase 28 (28-10, SU-11, 28-UI-SPEC.md «Copywriting Contract»): подтверждение
    # применения пресета «🎓 Форум СкиллАп» — своё, отдельное от общего
    # miniapp_settings_confirm_event_type_text (dangerous_confirm_key различает направление
    # по next_value == "skillup"), потому что пресет меняет не два модуля, а десятки
    # тумблеров вопросов/скоринга/резюме/догонялки разом — менеджер должен увидеть это
    # человеческим языком (D-01), а не общей фразой про «Оплату»/«Согласия».
    "skillup_preset_confirm_text": {
        "type": "text", "group": "miniapp", "label": "⚠️ Подтверждение: пресет «СкиллАп»",
        "prompt": (
            "Текст подтверждения применения пресета «🎓 Форум СкиллАп» — что именно "
            "включится, показывается перед применением и в боте, и в веб-настройках."
        ),
        "default": (
            "Пресет «СкиллАп» включит вопросы о направлении, стеке и опыте, резюме на выбор "
            "(файл, ссылка или текст), не будет спрашивать «Откуда узнал» у пришедших по "
            "ссылке приглашения, в конце анкеты предложит личную ссылку для друзей, напомнит "
            "тем, кто бросил анкету, и включит другие настройки события.\n\n"
            "Награды амбассадорам пресет не обещает и ступени не включает — настройте сами:\n"
            "• текст предложения ссылки — в настройках приложения: «🔧 Управление» → "
            "«🎨 Приложение» → «🎁 Текст предложения реф-ссылки»;\n"
            "• ступени, пороги, награды и их тексты — «🤝 Амбассадоры» → «🎓 Ступени "
            "амбассадоров» → «🪜 Лестница ступеней»; включает их кнопка «🎓 Программа» на "
            "том же экране. Пока отбор амбассадоров выключен, «🎓 Ступени амбассадоров» "
            "лежат в «🎮 Геймификации».\n\nПрименить?"
        ),
    },

    # ── Phase 22 Plan 07 (D-16, владелец 03.09: «стартовый экран из плиток по разделам»):
    # стартовый экран настроек — два ряда плиток разделов (`sections[].tier` считает
    # `settings_ops.SETTINGS_MAIN_SECTIONS`, роутер ничего не решает сам) + подпись счётчика
    # на плитке. Подписи разделов/групп на плитках — существующие `section.label` из
    # `SECTION_GROUPS` (T-19-45), новых кодов человеку не показываем.
    "miniapp_settings_row_main_label": {
        "type": "text", "group": "miniapp", "label": "🧩 Заголовок ряда плиток «Нужно менеджеру»",
        "prompt": "Заголовок первого ряда плиток разделов на стартовом экране настроек.",
        "default": "Нужно менеджеру",
    },
    "miniapp_settings_row_rare_label": {
        "type": "text", "group": "miniapp", "label": "🧩 Заголовок ряда плиток «Реже»",
        "prompt": "Заголовок второго ряда плиток разделов на стартовом экране настроек.",
        "default": "Реже",
    },
    "miniapp_settings_tile_count_text": {
        "type": "text", "group": "miniapp", "label": "🧩 Счётчик настроек на плитке раздела",
        "prompt": (
            "Подпись под названием раздела на плитке. «{n}» подставится числом настроек в "
            "разделе. Три формы слова через «|» в фигурных скобках "
            "({настройка|настройки|настроек}) подставятся сами по числу — 1/2-4/остальное."
        ),
        "default": "{n} {настройка|настройки|настроек}",
    },

    # ── Phase 22 Plan 07 (D-17 Task 3, владелец 03.09: «одна строка на вопрос, три
    # маленьких тумблера вместо трёх отдельных строк») — заголовки трёх колонок матрицы
    # «трек × вопрос» на экране «📋 Вопросы регистрации».
    "miniapp_settings_reg_matrix_full_label_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🧩 Матрица вопросов: колонка «Полная»",
        "prompt": "Заголовок колонки полной формы регистрации в матрице вопросов анкеты.",
        "default": "Полная",
    },
    "miniapp_settings_reg_matrix_party_label_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🧩 Матрица вопросов: колонка «Party»",
        "prompt": "Заголовок колонки трека вечеринки в матрице вопросов анкеты.",
        "default": "Вечеринка",
    },
    "miniapp_settings_reg_matrix_short_label_text": {
        "per_city": True,
        "type": "text", "group": "miniapp", "label": "🧩 Матрица вопросов: колонка «Краткая»",
        "prompt": "Заголовок колонки краткой формы регистрации в матрице вопросов анкеты.",
        "default": "Короткая",
    },

    # ── Phase 28 (28-06, SU-07): финальный экран — блок «Хочу свою ссылку»/«Позже» (тумблер
    # reg_offer_ref_link, группа toggles, дефолт off). Own group "miniapp" — те же причины, что
    # у соседей выше (dashboard_block_*/miniapp_hub_*): самоописательные подписи для поиска,
    # синонимы не требуются (tests/test_settings_synonyms.py, SEARCH_SELF_DESCRIBING). Дефолты —
    # дословно из «Copywriting Contract» 28-UI-SPEC.md, бренд «АЙСЕК» кириллицей (D-07). Ссылка
    # (`https://t.me/<bot>?start=amb_<id>`) НЕ заводит свой ключ — по решению владельца это
    # единственный «сырой URL без обёрточного текста» (OQ-1).
    "miniapp_form_ambassador_offer_heading_text": {
        "type": "text", "group": "miniapp", "label": "🎁 Заголовок предложения реф-ссылки",
        "prompt": "Заголовок блока-предложения на финальном экране анкеты (бот и приложение).",
        "default": "Приводи друзей в АЙСЕК", "per_city": True,
    },
    "miniapp_form_ambassador_offer_body_text": {
        "type": "text", "group": "miniapp", "label": "🎁 Текст предложения реф-ссылки",
        "prompt": "Текст под заголовком того же блока-предложения.",
        "default": "Каждый, кто зарегистрируется по твоей ссылке, будет засчитан тебе как приглашённый.",
        "per_city": True,
    },
    "miniapp_form_ambassador_cta_text": {
        "type": "text", "group": "miniapp", "label": "🎁 Кнопка «Хочу свою ссылку»",
        "prompt": "Подпись кнопки-согласия на финальном экране (бот и приложение).",
        "default": "Хочу свою ссылку",
        "per_city": True,
    },
    "miniapp_form_ambassador_later_text": {
        "type": "text", "group": "miniapp", "label": "🎁 Кнопка «Позже»",
        "prompt": "Подпись кнопки-отказа на финальном экране (бот и приложение).",
        "default": "Позже",
        "per_city": True,
    },
    "miniapp_form_ambassador_link_heading_text": {
        "type": "text", "group": "miniapp", "label": "🎁 Заголовок «Твоя ссылка»",
        "prompt": "Заголовок блока со ссылкой после тапа «Хочу свою ссылку» (только приложение).",
        "default": "Твоя ссылка",
        "per_city": True,
    },
    "miniapp_form_ambassador_copy_button_text": {
        "type": "text", "group": "miniapp", "label": "🎁 Кнопка «Скопировать»",
        "prompt": "Подпись кнопки копирования ссылки (только приложение).",
        "default": "Скопировать",
        "per_city": True,
    },
    "miniapp_form_ambassador_copied_toast_text": {
        "type": "text", "group": "miniapp", "label": "🎁 Подтверждение «Скопировано»",
        "prompt": "Краткое подтверждение рядом с кнопкой «Скопировать» (только приложение).",
        "default": "Скопировано",
        "per_city": True,
    },
    # Приёмка 17.09 (п.2): делегат тапал «Хочу свою ссылку» и видел голый URL без контекста —
    # непонятно, что с ним делать, если не скопировать прямо сейчас. Пояснение — ГДЕ ссылку
    # реально можно найти потом: кнопка меню «🔗 Моя реферальная ссылка» в чате
    # (`handlers/user_actions.py::my_referral_link`, работает всегда, без гейта по статусу
    # заявки) И постоянное место в приложении (`GET /app/api/hub` -> `referral`, доступно
    # ТОЛЬКО одобренному делегату — `delegate_gate`), подпись раздела там — `{section}`,
    # плейсхолдер подставляется тем же ключом `miniapp_hub_referral_label_text`, второй
    # литерал названия раздела не заводим. Показывается на обеих поверхностях (чат
    # `reg_ambassador.regamb_want`, приложение `miniapp/routers/form.py::draft_ambassador`)
    # сразу после самой ссылки, БЕЗ гейта по одобрению у себя (та же логика, что у ссылки
    # выше) — оговорка «после одобрения» относится к разделу приложения, не к самому тексту.
    "miniapp_form_ambassador_link_note_text": {
        "type": "text", "group": "miniapp", "label": "🎁 Пояснение под ссылкой",
        "prompt": (
            "Короткая строка сразу под ссылкой — где её найти потом (бот и приложение). "
            "Подставляется:\n{section} — подпись раздела приложения (та же, что на плите "
            "«🔗 Моя реферальная ссылка»)\n\nСлово в фигурных скобках не удалять — иначе фраза про "
            "приложение не соберётся."
        ),
        "default": (
            "Эту ссылку всегда можно найти по кнопке «{section}» — в чате с ботом и в "
            "приложении (в приложении — после одобрения заявки)."
        ),
        "per_city": True,
    },
    # Квик 12.09 (UI-аудит, пункт 2): кнопка выхода на терминальном экране «Заявка принята»
    # была одной иконкой без подписи и без aria-label. Город анкеты на этом экране уже известен.
    "miniapp_form_complete_home_cta_text": {
        "type": "text", "group": "miniapp", "label": "🏁 Кнопка выхода на экране «Заявка принята»",
        "prompt": "Подпись кнопки выхода на хаб на терминальном экране анкеты (только приложение).",
        "default": "На главную",
        "per_city": True,
    },

    # Квик 260915-4mu: мастер первой настройки (`miniapp/setup_wizard.py`) сам ничего в
    # bot_settings не хранит — единственное исключение прямо в решении владельца (план,
    # п.6): тумблер «скрыть плитку» на хабе менеджера. Own group "miniapp" (самоописательная
    # подпись, синонимы не нужны — tests/test_settings_synonyms.py), пишется тем же
    # settings/batch, что и остальные ключи, отдельного пути записи мастер не заводит.
    "setup_wizard_dismissed": {
        "type": "enum", "group": "miniapp", "options": ["on", "off"],
        "label": "🚀 Мастер первой настройки: скрыть плитку",
        "prompt": (
            "«включено» — плитка «🚀 Первая настройка» в приложении больше не показывается. "
            "Сам мастер остаётся доступен по прямой ссылке из хаба."
        ),
        "default": "off",
        "per_city": True,
    },
    # Карточка итога сезона. В «Редком» ключа нет: он в EXCLUDED_KEYS, пишет только POST.
    "season_recap_dismissed": {
        "type": "enum", "group": "miniapp", "options": ["on", "off"],
        "label": "Итог сезона: служебный флаг скрытия",
        "prompt": (
            "«включено» — карточка итога сезона в приложении больше не показывается. "
            "Заявки и люди при этом остаются."
        ),
        "default": "off",
        "per_city": True,
    },

    # ── Quick 260902-tzh: «🧾 Поля карточки заявки» — какие ответы анкеты показывать
    # менеджеру в карточке отбора и до какой длины обрезать длинный ответ. Own group "apps"
    # (как dashboard/miniapp выше): свой экран `handlers/applications/admin_modcard.py`, эти два ключа
    # НЕ добавляются в handlers.settings.admin_settings.SETTINGS_FIELDS/SETTINGS_GROUPS — второй
    # конкурирующей поверхности правки не заводим. Дефолт modcard_fields ПОВТОРЯЕТ
    # moderation_card.DEFAULT_CARD_STEPS литералом (import domain.regform.moderation_card as moderation_card сюда даёт цикл:
    # moderation_card -> reg_engine -> settings_schema) — дрейф закрыт сторожем
    # test_registry_default_matches_service_default.
    # Quick 260906-6xe: `type: "multi"` — набор закрыт (43 шага `moderation_card.CARD_STEPS`),
    # веб рисует чекбоксы с подписями вместо кодов (CLAUDE.md: кодов человеку не показываем).
    # `options_ref` — строка "модуль:атрибут", а не импорт `moderation_card` на уровне модуля
    # (тот же цикл, что и с дефолтом выше) и не литерал 43 подписей копией (гарантированный
    # дрейф) — карта читается лениво, в момент вызова `multi_options`/`multi_labels`.
    # `empty_value` — сентинел бота (`moderation_card.EMPTY_SENTINEL`): пустой набор из веба
    # обязан писаться так же, как снятие всех тумблеров в боте, а не пустой строкой (которую
    # `_parse_setting` читал бы обратно как дефолтные 20 вопросов).
    "modcard_fields": {
        "type": "multi", "group": "apps", "label": "🧾 Поля карточки заявки",
        "options_ref": "domain.regform.moderation_card:CARD_STEPS",
        "empty_value": "—",
        "prompt": (
            "Какие ответы анкеты видит менеджер в карточке заявки. Один набор и для "
            "карточки в чате, и для карточки в приложении."
        ),
        "default": [
            "age", "city", "education_status", "university", "course", "local_committee",
            "position", "alumni_status", "aiesec_role", "source", "work_sphere",
            "english_level", "attendance_format", "goal", "expectations", "exp_organizers",
            "exp_content", "missing_skills", "volunteer", "resume",
        ],
    },
    "modcard_answer_limit": {
        "type": "int", "group": "apps", "label": "✂️ Длина ответа в карточке",
        "prompt": (
            "Отмечайте кнопкой готовый вариант в боте: ⚙️ /admin → 📋 Заявки → 🧾 Поля "
            "карточки заявки"
        ),
        "default": 300,
    },

    # Phase 28 (28-07, SU-08, A-04, СкиллАп 5): автоскоринг заявки — веса ТЗ §3.6 жёсткие
    # (2/2/1/1/1, зашиты в reg_engine.compute_score), а множества/пороги правит менеджер.
    # `options_from_step` — новый атрибут ключа (читают пикеры плана 28-08: бот-экран по
    # образцу admin_modcard.py и веб-чекбоксы form.js); сам движок использует значение как
    # обычный список подписей через reg_engine.option_list_for. Пустой список = «этот пункт
    # никому не начисляется» (D-06) — до 28-08 менеджер правит эти четыре ключа тем же общим
    # текстовым редактором списков, что и *_options (список каждый пункт с новой строки).
    "score_it_fields": {
        "type": "list", "group": "apps", "label": "🧮 Балл: IT-направления",
        "options_from_step": "study_field",
        "prompt": (
            "Направления обучения (из списка вопроса «Направление обучения»), которые "
            "считаются IT — каждое с новой строки. Пусто = ни одно направление не даёт балл "
            "этим пунктом (стек всё ещё может дать его отдельно)."
        ),
        "default": None,
        "per_city": True,
    },
    "score_senior_statuses": {
        "type": "list", "group": "apps", "label": "🧮 Балл: старшие статусы образования",
        "options_from_step": "education_status",
        "prompt": (
            "Статусы образования (из списка вопроса «Образование»), которые считаются "
            "«старшими» — каждый с новой строки. Пусто = ни один статус не даёт балл этим "
            "пунктом (курс всё ещё может дать его отдельно)."
        ),
        "default": None,
        "per_city": True,
    },
    "score_readiness_counts": {
        "type": "list", "group": "apps", "label": "🧮 Балл: какая готовность засчитывается",
        "options_from_step": "readiness",
        "prompt": (
            "Варианты готовности выйти на работу (из списка вопроса «Готовность»), за "
            "которые начисляется балл — каждый с новой строки. Пусто = баллов за готовность "
            "не начисляется."
        ),
        "default": None,
        "per_city": True,
    },
    "score_experience_counts": {
        "type": "list", "group": "apps", "label": "🧮 Балл: какой опыт засчитывается",
        "options_from_step": "experience",
        "prompt": (
            "Варианты опыта работы (из списка вопроса «Опыт»), за которые начисляется балл — "
            "каждый с новой строки. Пусто = баллов за опыт не начисляется."
        ),
        "default": None,
        "per_city": True,
    },
    "score_course_from": {
        "type": "int", "group": "apps", "label": "🧮 Балл: курс от",
        "prompt": "С какого курса засчитывать балл за старшинство. Например: 3.",
        "default": 3,
        "per_city": True,
    },
    "score_stack_from": {
        "type": "int", "group": "apps", "label": "🧮 Балл: сколько пунктов стека засчитывать",
        "prompt": (
            "Сколько пунктов «Стека» нужно отметить делегату, чтобы засчитать направление "
            "как IT. Например: 2."
        ),
        "default": 2,
        "per_city": True,
    },
    # Phase 28 (28-07, SU-08, A-04, СкиллАп 5): ГЛАВНЫЙ выключатель автоскоринга — type
    # "toggle" для однокнопочного вида в админке (как reg_q_*), но group НАРОЧНО "apps", а
    # не "reg_questions": группа "reg_questions" зарезервирована `settings_ops.
    # reg_question_track_base` и веб-матрицей «трек × вопрос» (miniapp/routers/settings.py::
    # _reg_questions_matrix) СТРОГО за ключами с парным REG_FLOW-шагом — у этого ключа
    # своего вопроса анкеты нет (обнаружено `tests/test_web_settings_parity.py`).
    # Quick 260921: та же group "apps" ЕЩЁ и держит ключ вне `reg_engine.REG_DEFAULTS`
    # (фильтр там — `type == "toggle" and group == "reg_questions"`), поэтому пресет типа
    # события (`reg_presets.apply_reg_preset`) не выключает его молча наравне с вопросами
    # анкеты; ключ явно перечислен в `reg_engine.MODULE_SWITCH_TOGGLES` — единственный
    # преднамеренный способ преста включить его ("skillup"). Гейт столбцов листа «Балл»/«IT
    # 3+» (handlers/reg_schema.SHEET_COLUMNS) всё равно резолвится через тот же
    # `is_step_enabled_for_track` → `_is_step_enabled`, что и reg_q_* — тот читает дефолт из
    # SETTINGS_SCHEMA напрямую, не из REG_DEFAULTS, поэтому default "off" ниже соблюдается
    # (D-06 — при "off" ширина листа YL/РилТолка не меняется). Тумблер и пороги балла
    # (score_* выше) могут отличаться у города. Пустое поле города — общее значение.
    "reg_scoring_enabled": {
        "type": "toggle", "group": "apps", "label": "🧮 Автоматический балл заявки",
        "prompt": None, "default": "off",
        "per_city": True,
    },
    # Кнопка «В лист ожидания» на заявке в очереди. Группа apps, не toggles: тумблер живёт
    # в разделе «📋 Заявки», а не на общем лендинге настроек. Default off — Юлид не меняется.
    "apps_waitlist_enabled": {
        "type": "enum", "group": "apps", "label": "📋 Лист ожидания",
        "options": ["on", "off"],
        "prompt": (
            "Кнопка «📋 В лист ожидания» на заявке в очереди. Участник увидит "
            "«Лист ожидания», а не отказ. Заявку потом можно одобрить или отклонить. "
            "Выключено — кнопки нет, и событие выглядит как раньше."
        ),
        "default": "off",
    },
    "interview_booking_enabled": {
        "type": "enum", "group": "apps", "label": "🗓 Интервью: запись",
        "options": ["on", "off"],
        "prompt": (
            "Запись на интервью для тех, кто отметил кейс-чемпионат. "
            "Выключено — записаться нельзя, и напоминания не уходят."
        ),
        "default": "off",
    },
    "interview_slot_cap": {
        "type": "int", "group": "apps", "label": "🗓 Человек на одно время",
        "prompt": "Сколько человек может выбрать одно и то же время.\n\nПример: 6",
        "min": 1,
        "default": 1,
    },
    "interview_window_start": {
        "type": "date", "format": "datetime", "group": "apps",
        "label": "🗓 Запись на интервью открыта с",
        "prompt": (
            "С какого момента можно записываться, по Москве. Формат ДД.ММ.ГГГГ ЧЧ:ММ.\n\n"
            "Пример: 28.10.2026 10:00"
        ),
        "default": None,
    },
    "interview_window_end": {
        "type": "date", "format": "datetime", "group": "apps",
        "label": "🗓 Запись на интервью закрыта",
        "prompt": (
            "До какого момента можно записываться, по Москве. Формат ДД.ММ.ГГГГ ЧЧ:ММ.\n\n"
            "Пример: 28.10.2026 18:00"
        ),
        "default": None,
    },

    # Phase 31 (31-03, D-15): ГЛАВНЫЙ рубильник правил автоотказа — одной кнопкой выключает
    # оценку ВСЕХ правил сразу (состояние каждого отдельного правила при этом сохраняется).
    # Default НАРОЧНО "off" — на РилТолке и СкиллАпе, где менеджер правила не завёл и модуль
    # не включал, ничего не меняется (та же конвенция, что у reg_scoring_enabled выше). Кнопка
    # тумблера живёт на экране «Правила автоотказа» (план 31-08) — НЕ здесь, поэтому своего
    # toggle_* хендлера в admin_settings.py у этого ключа нет и не будет (правило файла: экран
    # уже под потолком размера, а тумблер логически принадлежит экрану правил, не общим
    # настройкам заявок). Quick 260921: group "apps" (та же причина, что у reg_scoring_enabled
    # выше) держит ключ вне `reg_engine.REG_DEFAULTS`, значит вне зоны сноса пресетом типа
    # события — ключ в явном `reg_engine.MODULE_SWITCH_TOGGLES`, ни один пресет сегодня не
    # включает его через "on" список, поэтому применение любого пресета его не трогает вовсе.
    # Пустое поле города остаётся общим значением.
    "reject_rules_enabled": {
        "type": "toggle", "group": "apps", "label": "🚫 Правила автоотказа",
        "prompt": None, "default": "off", "per_city": True,
    },

    # Квик 260923 (AUTOREJ-REPORT, D-E/D-I): имя вкладки таблицы, куда бот сам выгружает всех,
    # кого отсеяли правила автоотказа — полная перезапись, живые (не возвращённые) записи со
    # status='rejected' (`services/scheduler.py::sync_auto_reject_sheet_job`). Пустое значение
    # (default) — вкладка НЕ ведётся и не создаётся: событие без модуля автоотказа не получает
    # лишней вкладки в своей таблице. Правится ТОЛЬКО с экрана «🚫 Правила автоотказа» →
    # «📊 Отчётность» (handlers/applications/admin_reject_reports.py) — в _APPS_FIELD_ORDER ключ НЕ входит
    # (тот же приём, что у reject_rules_enabled выше: экран уже под потолком размера, а этот
    # ключ логически принадлежит новому маленькому экрану отчётности, не общим настройкам).
    "auto_reject_sheet_tab": {
        "type": "text", "group": "apps", "label": "📄 Вкладка автоотказов в таблице",
        "prompt": (
            "Как назвать вкладку таблицы, куда бот сам выгружает всех, кого отсеяли правила "
            "автоотказа. Например: 🤖 Автоотказы.\n\n"
            "Пустое значение — вкладка не ведётся.\n\n"
            "Если переименуете вкладку в самой таблице — поменяйте и здесь, иначе бот создаст "
            "новую."
        ),
        "default": "",
    },

    # ── Делегации вузов на Москву ─────────────────────────────────────────────────────────
    # Делегаты регистрируются не анкетой бота, а внешней формой (подключение из «📝 Внешние
    # формы»); бот сам оценивает, кто целевая аудитория, и превращает опознанного по нику
    # человека в одобренного участника. Все ключи модуля правятся с экрана «🏫 Делегации»
    # собственными кнопками (право «заявки»), а не общим редактором настроек — поэтому в
    # _APPS_FIELD_ORDER их нет. Группа "apps" (служебные ключи и тумблер — административная
    # поверхность); тексты, которые читает ДЕЛЕГАТ, — в группе "reg", чтобы попасть в корпус
    # перевода (services/i18n_sources.DELEGATE_GROUPS; рукописный EN —
    # services/i18n_form_manual._REGISTRY_TEXTS_EN, сторож покрытия требует пары).
    #
    # Служебные ключи: id подключённой формы делегаций и qkey её ключевых вопросов. Менеджер
    # их никогда не набирает — выбирает форму и вопросы кнопками (подписи вопросов, не коды);
    # в веб-настройках скрыты (settings_ops.EXCLUDED_KEYS), иначе человеку показали бы код.
    "delegation_form_id": {
        "type": "text", "group": "apps", "label": "🏫 Форма делегаций (служебный)",
        "prompt": None, "default": None,
    },
    # Указатели форм регистрации и амбассадоров — тот же служебный приём, что у формы
    # делегаций: менеджер не набирает id, в порядок полей общего экрана ключи не входят.
    "registration_form_id": {
        "type": "text", "group": "apps", "label": "📝 Форма регистрации (служебный)",
        "prompt": None, "default": None,
    },
    "ambassador_form_id": {
        "type": "text", "group": "apps", "label": "🤝 Форма амбассадоров (служебный)",
        "prompt": None, "default": None,
    },
    "delegation_q_fullname": {
        "type": "text", "group": "apps", "label": "🏫 Вопрос формы: ФИО (служебный)",
        "prompt": None, "default": None,
    },
    "delegation_q_university": {
        "type": "text", "group": "apps", "label": "🏫 Вопрос формы: вуз (служебный)",
        "prompt": None, "default": None,
    },
    "delegation_q_course": {
        "type": "text", "group": "apps", "label": "🏫 Вопрос формы: курс (служебный)",
        "prompt": None, "default": None,
    },
    "delegation_q_email": {
        "type": "text", "group": "apps", "label": "🏫 Вопрос формы: почта (служебный)",
        "prompt": None, "default": None,
    },
    # Делегации включены для формы с этим id. Пусто = выключено: выключение пишет '' (строку
    # не удаляем — миграция старта не должна включить модуль обратно), смена формы выключает.
    "delegation_armed_form_id": {
        "type": "text", "group": "apps",
        "label": "🏫 Делегации включены для формы (служебный)",
        "prompt": None, "default": None,
    },
    # Дата отсечки ЦА: кто заполнил форму ДО неё — целевая аудитория при любом курсе, кто
    # после — по списку курсов не ЦА ниже. Дефолт 23.09.2026 = «ответы после 22.09 23:59 МСК»
    # (правило автоотказа прода по курсу заведено 22.09 вечером).
    # ВНИМАНИЕ читателям: `_parse_setting` для "date_only" разбирает ТОЛЬКО строку из БД;
    # при незаполненном ключе (raw None) ветка падает в default и возвращает его КАК ЕСТЬ —
    # строку "23.09.2026", а при заполненном — `datetime`. Потребитель обязан принимать оба
    # вида (services/delegations_course — `_cutoff_dt`).
    "delegation_ta_cutoff": {
        "type": "date_only", "group": "apps", "label": "📅 Делегации: дата отсечки ЦА",
        "prompt": (
            "Дата в формате ДД.ММ.ГГГГ, например 23.09.2026. Кто заполнил форму ДО этой даты — "
            "целевая аудитория при любом курсе; кто после — по списку курсов не ЦА."
        ),
        "default": "23.09.2026",
    },
    # Курсы, которые после даты отсечки НЕ целевая аудитория. Варианты — из вопроса анкеты
    # «Курс» (reg_options.COURSE_OPTIONS), чекбоксами; дефолт ["1", "2"] = значения правила
    # автоотказа прода «Курс из списка».
    "delegation_not_ta_courses": {
        "type": "list", "group": "apps", "label": "🎓 Делегации: курсы не ЦА",
        "options_from_step": "course",
        "prompt": (
            "Отметьте курсы, которые НЕ целевая аудитория форума (после даты отсечки). "
            "Остальные курсы, магистратура и аспирантура — ЦА."
        ),
        "default": ["1", "2"],
    },
    # Тумблер геймификации для делегатов: по умолчанию ВЫКЛ (просьба команды форума — в боте
    # без игры). Рейтинг чата от него не зависит. Переключается кнопкой на экране делегаций.
    "delegation_game_enabled": {
        "type": "enum", "group": "apps", "label": "🎮 Геймификация для делегатов",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    # Предупреждать менеджеров заявок, если форма с вопросом про вуз подключена, а делегации
    # выключены дольше суток. Включено по умолчанию — иначе делегаты молча получают автоотказ;
    # выключают, если форма с вузом не про делегации.
    "delegation_off_alert": {
        "type": "enum", "group": "apps", "label": "🔔 Напоминать о выключенных делегациях",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    # Тексты делегату. {university} — вуз ровно так, как он написан в форме.
    "delegation_welcome_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "🏫 Текст делегату: ты в списке делегации",
        "prompt": (
            "Сообщение человеку, которого бот нашёл в списке делегации по нику: анкету "
            "заполнять не нужно, заявка уже одобрена. {university} заменится на вуз из формы, "
            "{event} — на название мероприятия. Например: «Привет! Ты в списке делегации "
            "{university} на {event} 🎉»"
        ),
        "default": (
            "Привет! Ты в списке делегации {university} на {event} 🎉\n\n"
            "Анкету заполнять не нужно — заявка уже одобрена. Ниже меню участника: там будет "
            "QR на вход и все новости мероприятия."
        ),
    },
    # Внешняя форма «📝 Регистрация»: ответ формы стал заявкой — человеку одно сообщение.
    "ext_reg_pending_text": {
        "type": "text", "group": "reg", "label": "📝 Текст: заявка из внешней формы получена",
        "prompt": (
            "Сообщение человеку, чей ответ во внешней форме с назначением «📝 Регистрация» стал "
            "заявкой: анкету в боте заполнять не нужно. {event} заменится на название "
            "мероприятия. Например: «Привет! Твоя заявка на {event} пришла из формы 🙌»"
        ),
        "default": (
            "Привет! Твоя заявка на {event} пришла из формы 🙌\n\n"
            "Анкету в боте заполнять не нужно. Как только заявку рассмотрят, я напишу сюда."
        ),
    },
    "delegation_welcome_existing_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "🏫 Текст делегату с анкетой: ты в делегации",
        "prompt": (
            "Сообщение человеку, который уже заполнил анкету в боте и при этом есть в списке "
            "делегации. {university} заменится на вуз из формы."
        ),
        "default": (
            "Ты в списке делегации {university} — спасибо, что с нами! Заявка одобрена, меню "
            "участника ниже."
        ),
    },
    "delegation_game_off_text": {
        "type": "text", "group": "reg", "label": "🏫 Текст делегату: игра выключена",
        "prompt": (
            "Что видит делегат вуза по кнопкам заданий и баллов, пока тумблер «🎮 Геймификация "
            "для делегатов» выключен."
        ),
        "default": (
            "Задания и баллы для делегаций вузов здесь выключены. Всё остальное — "
            "программа, QR на вход, новости — работает как обычно."
        ),
    },

    # Phase 23 Plan 01 (APP-TINDER-01, D-05): шаблоны причин отказа для шторки отказа Mini App
    # (и карточки бота, паритет). Own group "apps" — правится ОБЩИМ списочным редактором
    # (handlers/settings/admin_settings_lists.py: ➕ добавить / 🗑 удалить / ✏️ заменить целиком), нового
    # экрана бота не заводим — достаточно попадания в _APPS_FIELD_ORDER.
    "reject_reason_templates": {
        "type": "list", "group": "apps", "label": "✍️ Причины отказа",
        "prompt": (
            "Готовые причины отказа — менеджер выбирает их кнопкой, когда отклоняет заявку. "
            "Каждая с новой строки. Например:\n"
            "Анкета заполнена не полностью\n"
            "Мест на это мероприятие уже нет"
        ),
        "default": [
            "Анкета заполнена не полностью",
            "Не подходит по критериям участия",
            "Мест на это мероприятие уже нет",
            "Заявка-дубликат",
        ],
    },

    # Quick 260904-dq1: «с»/«до» тихих часов — per_city (часы тишины у Владивостока и Москвы
    # разные), время московское, как везде в боте (см. services/comms/quiet_hours.py). Метка
    # "format": "time" — новая необязательная мета, читает domain/settings/validation.py.
    "quiet_hours_start": {
        "type": "text", "group": "apps", "label": "🌙 Тихие часы: с",
        "prompt": (
            "С какого часа не слать делегату решения по заявке, результаты проверки заданий "
            "и напоминания — они дождутся конца тихих часов. Формат <code>ЧЧ:ММ</code>, "
            "например <code>22:00</code>. Время — по часам города делегата («🕐 Часовой пояс»); без этой настройки — московское."
        ),
        "default": "22:00",
        "per_city": True,
        "format": "time",
    },
    "quiet_hours_end": {
        "type": "text", "group": "apps", "label": "🌙 Тихие часы: до",
        "prompt": (
            "До какого часа держится тишина — после него отложенные уведомления уходят "
            "делегату. Формат <code>ЧЧ:ММ</code>, например <code>09:00</code>. Время "
            "— по часам города делегата («🕐 Часовой пояс»); без этой настройки — московское."
        ),
        "default": "09:00",
        "per_city": True,
        "format": "time",
    },
    # БЕЗ per_city: приписка адресована МЕНЕДЖЕРУ (не делегату), один текст на событие.
    "quiet_hours_manager_notice_text": {
        "type": "text", "group": "apps", "label": "🌙 Приписка менеджеру о тихих часах",
        "prompt": (
            "Что менеджер увидит рядом со своим решением ночью, если оно отложено до конца "
            "тихих часов. Подстановка <code>{time}</code> — время конца окна по городу "
            "делегата (например «09:00»)."
        ),
        "default": "🌙 делегат узнает в {time}",
    },
    # Квик 260911-w2m: текст делегату, когда положение "reg_edit_policy" запрещает правку
    # ЕМУ ПРЯМО СЕЙЧАС — три места показа (профиль приложения вместо кнопки «✏️ Изменить
    # анкету», экран анкеты вместо мастера/обзора, ответ бота на вход в правку из чата),
    # появляется только при закрытой правке. Сам тумблер положения — group "toggles", живёт
    # в settings_toggle_rows/admin_sections.SECTIONS, не в _APPS_FIELD_ORDER (см. handlers/
    # admin_settings.py).
    "reg_edit_closed_text": {
        "type": "text", "group": "apps", "label": "✏️ Правка закрыта: текст делегату",
        "prompt": (
            "Что увидит делегат вместо кнопки «Изменить анкету» (профиль, экран анкеты, вход "
            "в правку из чата), пока переключатель «✏️ Правка анкеты делегатом» не в "
            "положении «всегда можно»."
        ),
        "default": (
            "Изменить анкету сейчас нельзя. Если нужно что-то поправить — напишите "
            "менеджеру мероприятия."
        ),
        "per_city": True,
    },
    # Квик 260922-wrg: текст делегату, когда положение "reg_resubmit_after_reject" запрещает
    # повторную подачу ПРЯМО СЕЙЧАС (отклонён в этом сезоне) — показывается в боте (/start
    # возвращенца, rereg_start, finalize_registration) и в Mini App (хаб, экран статуса, форма
    # 409 edit_closed). Сам тумблер положения — group "toggles", живёт в
    # settings_toggle_rows/admin_sections.SECTIONS, не в _APPS_FIELD_ORDER.
    "reg_resubmit_closed_text": {
        "type": "text", "group": "apps", "label": "🔁 Повторная подача закрыта: текст делегату",
        "prompt": (
            "Что увидит отклонённый делегат вместо кнопки «Обновить анкету» (бот и Mini App), "
            "пока переключатель «🔁 Повторная подача после отказа» не в положении «можно». "
            "Отклонённых прошлого сезона (возвращенцев) это не касается — им можно всегда."
        ),
        "default": (
            "К сожалению, повторно подать заявку в этом сезоне нельзя. Если считаете, что "
            "произошла ошибка, — напишите организаторам."
        ),
        # Правка 260922-wrg (владелец): по городам — читается через i18n.tr_setting_for_city /
        # cities.get_setting_for_city, тот же приём, что у прочих делегатских текстов группы
        # "apps" с "per_city": True (см. approve_text/reject_text выше).
        "per_city": True,
    },
    # Phase 33 (delegate-card admin actions): три сообщения делегату от карточки `/find` —
    # каждое уходит ТОЛЬКО если менеджер включил тумблер «🔔 Сообщить делегату» на экране
    # подтверждения (дефолт для «вернуть в ожидание» — не сообщать, для остальных двух —
    # сообщить, см. докстринги handlers/applications/admin_revert_pending.py/admin_resubmit_grant.py/
    # admin_edit_grant.py). Та же группа "apps" + per_city, что у reg_edit_closed_text/
    # reg_resubmit_closed_text выше (соседние делегатские тексты того же экрана «📋 Заявки»).
    "revert_pending_notify_text": {
        "type": "text", "group": "apps", "label": "↩️ Возврат в ожидание: текст делегату",
        "prompt": (
            "Что получит делегат, когда менеджер вернул его одобренную/отклонённую заявку "
            "в статус ожидания модерации (кнопка «↩️ Вернуть в ожидание» на карточке /find), "
            "если включён тумблер «Сообщить делегату»."
        ),
        "default": "Твоя заявка снова на рассмотрении — менеджер посмотрит её ещё раз.",
        "per_city": True,
    },
    "resubmit_granted_notify_text": {
        "type": "text", "group": "apps", "label": "🔁 Разрешена повторная подача: текст делегату",
        "prompt": (
            "Что получит отклонённый делегат, когда менеджер лично разрешил ему подать заявку "
            "заново (кнопка «🔁 Разрешить повторную подачу» на карточке /find), даже если общий "
            "переключатель «Повторная подача после отказа» стоит на «нельзя»."
        ),
        "default": "Можешь подать заявку заново — отправь /start.",
        "per_city": True,
    },
    "edit_granted_notify_text": {
        "type": "text", "group": "apps", "label": "✏️ Открыта правка после решения: текст делегату",
        "prompt": (
            "Что получит делегат, когда менеджер лично разрешил ему один раз отредактировать "
            "уже решённую анкету (кнопка «✏️ Открыть правку после решения» на карточке /find), "
            "даже если общий переключатель «Правка анкеты» стоит на «нельзя»."
        ),
        "default": "Менеджер разрешил тебе ещё раз изменить анкету — нажми «✏️ Изменить анкету» под этим сообщением.",
        "per_city": True,
    },
    # Phase 33 (delegate-card admin actions, задача 1): «🧹 Сбросить зависшую анкету» — тот же
    # опциональный тумблер «Сообщить делегату», что у трёх соседних текстов выше, дефолт «да»
    # (33-SEED/координатор 25.09).
    "reg_reset_notify_text": {
        "type": "text", "group": "apps", "label": "🧹 Сброс зависшей анкеты: текст делегату",
        "prompt": (
            "Что получит делегат, когда менеджер сбросил его незавершённую анкету (кнопка "
            "«🧹 Сбросить зависшую анкету» на карточке /find), если включён тумблер "
            "«Сообщить делегату»."
        ),
        "default": "Анкета сброшена — начни заново: /start",
        "per_city": True,
    },
    # Квик 260915-twr (D2): служебные сообщения админу о разовой сверке чата сразу после
    # привязки — group "system", но НЕ в _SYSTEM_FIELD_ORDER (handlers/settings/admin_settings.py) —
    # тот же прецедент, что у delegate_chat_id/delegate_chat_title выше (:3128): это
    # технические тексты о фоновом прогоне, не делегатская копирайтинг-копия; правятся в
    # «🔧 Управление → 🔗 Привязка чата» (domain/settings/chat_fields.py).
    "chat_bind_reconcile_start_text": {
        "per_city": True,
        "type": "text", "group": "system", "label": "💬 Сверка после привязки: старт",
        "prompt": (
            "Что админ увидит личным сообщением сразу после привязки чата, пока идёт "
            "сверка состава с Telegram (несколько минут)."
        ),
        "default": "Сверяю состав чата, это несколько минут.",
    },
    "chat_bind_reconcile_done_text": {
        "per_city": True,
        "type": "text", "group": "system", "label": "💬 Сверка после привязки: итог",
        "prompt": (
            "Итог разовой сверки чата после привязки — личным сообщением админу. "
            "Подстановки: <code>{present}</code> — в чате, <code>{absent}</code> — нет, "
            "<code>{not_found}</code> — не найдены (аккаунт удалён/недоступен боту)."
        ),
        "default": "Готово: {present} в чате, {absent} нет, {not_found} не найдены.",
    },

    # Квик 260916: уведомления менеджеру о НОВЫХ ЗАЯВКАХ — каждую отдельно или пачкой по окну
    # тишины (services/reg_digest.py). Тот же приём, что у game_submit_notify_mode выше: enum
    # без текстового ввода, на экране это тумблер (handlers/settings/admin_settings.py::
    # toggle_reg_submit_notify, раздел «📋 Заявки»), в _APPS_FIELD_ORDER ключ НЕ входит —
    # менеджер не должен печатать код варианта. Дефолт "each" = прежнее поведение прода.
    #
    # Соседний тумблер «🔔 Уведомление о заявке» (pending_notify_mode) — про ДРУГОЕ: сообщать
    # ли вообще о заявке, ждущей модерации. Этот — про то, КАК приходят те уведомления,
    # которые и так уходят. Режим, окно тишины и потолок могут отличаться у города.
    # Пустое поле города — общее значение.
    "reg_submit_notify_format": {
        "type": "enum", "group": "apps", "label": "📄 Формат уведомления о заявке",
        "options": ["short", "full"],
        "option_labels": {"short": "Кратко", "full": "Полная анкета"},
        "prompt": "Что присылать модераторам при отправке по одной? Для заявок на рассмотрении включите уведомление о каждой заявке.",
        "default": "short", "per_city": True,
    },
    "reg_submit_notify_mode": {
        "type": "enum", "group": "apps", "label": "📥 Сообщения о каждой заявке",
        "options": ["each", "digest"],
        # Слово в слово с REG_SUBMIT_NOTIFY_MODE_LABELS ниже (третий потребитель тех же
        # подписей — services/reg_digest.py читает свою карту напрямую).
        "option_labels": {"each": "По одной", "digest": "Одной сводкой, когда стихнет"},
        "prompt": None,
        "default": "each",
        "per_city": True,
    },
    "reg_submit_digest_minutes": {
        "type": "int", "group": "apps", "label": "📥 Дайджест заявок: окно тишины (мин)",
        "min": 1,
        "prompt": (
            "Через сколько минут тишины слать сводку о новых заявках, например 15.\n\n"
            "Работает только в режиме «Одной сводкой, когда стихнет»: каждая новая заявка откладывает "
            "отправку ещё на столько минут, сводка уходит, когда поток стихает."
        ),
        "default": 15,
        "per_city": True,
    },
    # Квик 260923 (AUTOREJ-REPORT, D-C): поток заявок может не стихать вечером мероприятия
    # (окно тишины постоянно сдвигается) — потолок гарантирует, что сводка всё равно уйдёт не
    # позже стольки-то минут от ПЕРВОЙ неотправленной строки очереди. Правится ТОЛЬКО с экрана
    # «🚫 Правила автоотказа» → «📊 Отчётность» (handlers/applications/admin_reject_reports.py) — в
    # _APPS_FIELD_ORDER ключ НЕ входит (D-I: тот же приём, что у reg_submit_digest_minutes
    # выше не про этот экран, а reject_rules_enabled — единственный сосед вне общих тумблеров).
    # default=0 (без потолка, поведение прежнее) — владелец задаёт 30 на проде ПОСЛЕ выката, не
    # меняя дефолт для остальных событий бота (RusCo и другие форумы не обязаны знать про этот
    # ключ вовсе).
    "reg_submit_digest_max_minutes": {
        "type": "int", "group": "apps", "label": "⏱ Пачка заявок: не позже чем через (мин)",
        "prompt": (
            "Сводка о новых заявках всё равно уйдёт не позже стольки-то минут от ПЕРВОЙ "
            "заявки в очереди, даже если заявки продолжают идти одна за другой и окно тишины "
            "не наступает.\n\n"
            "В МИНУТАХ. Примеры:\n30 = сводка уйдёт не позже получаса от первой заявки в "
            "очереди\n0 — не ограничивать (сводка ждёт тишины сколько угодно, прежнее "
            "поведение)"
        ),
        "default": 0,
        "per_city": True,
    },

    # Квик 260916: «📊 Итоги дня» — одна вечерняя сводка МЕНЕДЖЕРАМ про прошедший день
    # (services/daily_digest.py): сколько заявок пришло, кто сколько одобрил и отклонил,
    # сколько сдач проверено и монет начислено. Пара «тумблер + время» разложена так же, как
    # chat_tracking_enabled/chat_refresh_minutes: тумблер строкой раздела «🔧 Управление»,
    # время — соседним ключом группы «🔧 Система», где живут остальные тайминги фоновых джоб.
    # Дефолт OFF: молча начать писать менеджерам каждый вечер нельзя.
    # Тумблер может отличаться у города. Время остаётся одно московское. Пустое поле города —
    # общее значение.
    "daily_digest_enabled": {
        "type": "enum", "group": "toggles", "label": "📊 Итоги дня менеджерам",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "daily_digest_time": {
        "type": "text", "group": "system", "label": "📊 Итоги дня: во сколько",
        "prompt": (
            "Во сколько слать менеджерам вечернюю сводку за день. Формат <code>ЧЧ:ММ</code>, "
            "например <code>21:00</code>. Время всегда московское: часовой пояс города или "
            "события на эту сводку не влияет.\n\n"
            "День считается с 00:00 до момента отправки. Новое время действует сразу."
        ),
        "default": "21:00",
        "format": "time",
    },
    # «✅ Готовность к форуму» (services/forum/readiness.py): за сколько дней до даты форума
    # города держатели права settings каждое утро получают список ненастроенного (дата закрытия
    # регистрации, форма делегаций при выключенных делегациях и т.п.). Дефолт ВКЛ: напоминание
    # приходит только когда что-то правда не настроено и форум близко.
    "ready_remind_enabled": {
        "type": "enum", "group": "system", "label": "🔔 Готовность: напоминать менеджерам",
        "options": ["on", "off"], "prompt": None, "default": "on",
    },
    "ready_remind_days": {
        "type": "int", "group": "system", "label": "🔔 Готовность: за сколько дней до форума",
        "prompt": (
            "За сколько дней до даты форума города начинать каждое утро (10:00 МСК) присылать "
            "менеджерам список того, что ещё не настроено. Целое число от 1 до 30.\n\n"
            "Например: 3"
        ),
        "default": 3, "min": 1, "max": 30,
    },
    # Форум-ночь п.7 (переделка, ревью 470ce5e..3703ba4): пометка ВСТРОЕНА в само сообщение
    # (первая строка текста/подписи) рассылки, помеченной важной в мастере
    # (handlers/comms/admin_broadcasts.py::bc_important_toggle / sched_important_toggle) — раньше
    # уходила отдельным сообщением, что дублировалось при 429-ретрае и терялось при
    # crash-resume отложенной рассылки. group "system", НЕ входит в DELEGATE_GROUPS
    # (services/i18n/i18n_sources.py) — тот же приём, что у остальных технических текстов этой
    # группы: машинный перевод/ручная EN-запись не требуются.
    "important_broadcast_label": {
        "type": "text", "group": "system", "label": "❗ Пометка важной рассылки",
        "prompt": (
            "Короткая пометка, которая встраивается ПЕРВОЙ строкой в саму рассылку, "
            "отмеченную как важная в мастере рассылки. Например «❗ Важно»."
        ),
        "default": "❗ Важно",
    },

    # ── Квик 260923 (форум-чекин, D-01..D-04): выпуск и выдача личного QR одобренному делегату
    # для отметки на форуме. Сканер/загрузка CSV — НЕ эта задача (D-04 note); только генерация
    # и показ QR в чате + кнопка меню. Дефолт master-тумблера OFF — тот же приём, что у
    # chat_tracking_enabled/daily_digest_enabled выше: выкат ничего не меняет, пока менеджер не
    # включит явно. Сама генерация — services/forum/checkin.py::build_checkin_qr.
    "checkin_qr_enabled": {
        "type": "enum", "group": "toggles", "label": "🎟 QR для чек-ина на форуме",
        "options": ["on", "off"], "prompt": None, "default": "off",
    },
    # Метка события внутри QR (services/forum/checkin.py::_event_tag) — НЕ то же самое, что
    # «🎉 Сезон события» (event_season): та подставляется в тексты для людей («YL'26»), эта —
    # машинная метка для будущего CSV-парсера сканера (без апострофа/пробелов). Дефолт None —
    # consumer падает на event_season без апострофа, если ключ не задан явно.
    "checkin_event_tag": {
        "type": "text", "group": "apps", "label": "🎟 Метка события в QR чек-ина",
        "prompt": (
            "Короткая метка форума внутри QR-кода делегата — по ней будущий сканер отличит "
            "«свой» QR от чужого. Например: Форум26 (без пробелов и апострофа).\n\n"
            "Не задано — бот возьмёт «🎉 Сезон события» и уберёт из него апостроф и пробелы "
            "(«Форум'26» → «Форум26»)."
        ),
        "default": None,
    },
    # group "reg" (НЕ "apps") — это текст, который читает ДЕЛЕГАТ (кнопка «🎟 Мой QR» меню), а
    # не менеджер. Группа "apps" в services/i18n/i18n_sources.py прямо исключена из корпуса
    # машинного перевода делегатских текстов («чисто административные поверхности, делегат их
    # не видит никогда») — тот же приём, что у соседних reject_text/pending_gate_text (тоже
    # group "reg", тоже статус-текст ПОСЛЕ решения по заявке).
    "checkin_qr_caption_text": {
        "type": "text", "group": "reg", "label": "🎟 Подпись к QR чек-ина",
        "prompt": (
            "Текст под фотографией личного QR делегата (кнопка «🎟 Мой QR» главного меню). "
            "Стоит попросить сохранить фото заранее — на площадке форума может не быть сети, "
            "а фото из чата видно и без интернета."
        ),
        "default": (
            "🎟 Твой QR для отметки на входе.\n\n"
            "Сохрани его заранее (например, сделай скриншот) — на площадке может не быть сети, "
            "а фото из чата открывается и без интернета."
        ),
    },
    "checkin_qr_disabled_text": {
        "type": "text", "group": "reg", "label": "🎟 QR чек-ина выключен: текст",
        "prompt": (
            "Что видит делегат по кнопке «🎟 Мой QR», если менеджер ещё не включил тумблер "
            "«🎟 QR для чек-ина на форуме»."
        ),
        "default": "QR для чек-ина пока не выдаётся — загляни сюда позже.",
    },
    # Кнопка главного меню — форма записи byte-в-byte как у соседних menu_* (группа "menu",
    # экран «🔘 Кнопки меню» и пер-городные резолверы подхватывают её автоматически). Дефолт
    # "on" (обычная конвенция menu_*, см. menu_miniapp) — гейт «показывать ли вообще» лежит на
    # master-тумблере checkin_qr_enabled (keyboards/builders.py::get_main_menu_kb), а не на
    # этой кнопке: она лишь позволяет менеджеру спрятать УЖЕ включённую фичу из меню отдельно.
    "menu_checkin_qr": {
        "type": "enum", "group": "menu", "label": "🎟 Мой QR",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    # Форум-ночь п.7 (D-XX, «❗ Важное»): кнопка со списком важных рассылок за сегодня.
    # Рисуется только пока сегодня были важные рассылки ЭТОМУ делегату (database.db.
    # has_important_today) — тот же приём, что у menu_faq/has_faq_for_city (см.
    # keyboards/builders.py::get_main_menu_kb).
    "menu_important": {
        "type": "enum", "group": "menu", "label": "❗ Важное",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    # Форум-ночь п.8 (идея №19, SOS): кнопка рисуется только в дни форума города
    # (`services.sos.is_sos_active_for_city`, `sos_active_days`) — тот же двойной гейт, что у
    # menu_schedule/menu_important выше (сама кнопка value=="on" — необходимое, но не
    # достаточное условие). per_city — тем самым и есть требуемый «можно выключить по городу»
    # тумблер (пункт 1 плана): менеджер гасит SOS одного города, не трогая остальные.
    "menu_sos": {
        "type": "enum", "group": "menu", "label": "🆘 SOS",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "menu_session_enroll": {
        "type": "enum", "group": "menu", "label": "📅 Запись на сессии",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "menu_quiz": {
        "type": "enum", "group": "menu", "label": "🧭 Тест",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    # Владелец 09.10: правка поданной анкеты из чата. Видна только делегату с анкетой этого
    # сезона, пока «✏️ Правка анкеты делегатом» её разрешает (keyboards/builders.py).
    "menu_edit_anketa": {
        "type": "enum", "group": "menu", "label": "✏️ Изменить анкету",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    # Подписи кнопок главного меню делегата (keyboards/menu_dynamic.py::MENU_LABEL_KEYS):
    # пустое значение = подпись по умолчанию, у «Информации»/«Программы» на конференции —
    # конференционная. Бот узнаёт кнопку по любой актуальной подписи, по дефолту и по
    # английской версии — старые клавиатуры у делегатов продолжают работать. Своя группа
    # "menu_labels" (экран «✏️ Подписи кнопок меню» в разделе «🎪 Событие») — делегатский
    # текст, входит в корпус перевода (services/i18n/i18n_sources.py::DELEGATE_GROUPS).
    "menu_referral_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «🔗 Моя реферальная ссылка»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: 🔗 Пригласить друга"
        ),
        "default": "🔗 Моя реферальная ссылка",
        "per_city": True,
    },
    "menu_invites_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «👥 Мои приглашённые»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: 👥 Кого я позвал"
        ),
        "default": "👥 Мои приглашённые",
        "per_city": True,
    },
    "menu_info_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «ℹ️ Информация о форуме»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать. Пока поле пустое, на конференции кнопка сама называется «ℹ️ О конференции».\n\nПример: ℹ️ О Форум'26"
        ),
        "default": "ℹ️ Информация о форуме",
        "per_city": True,
    },
    "menu_program_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «📅 Программа форума»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать. Пока поле пустое, на конференции кнопка сама называется «📅 Программа конференции».\n\nПример: 📅 Расписание"
        ),
        "default": "📅 Программа форума",
        "per_city": True,
    },
    "menu_speakers_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «🗣 Спикеры»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: 🗣 Кто выступает"
        ),
        "default": "🗣 Спикеры",
        "per_city": True,
    },
    "menu_contacts_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «📞 Контакты»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: 📞 Связаться с оргкомитетом"
        ),
        "default": "📞 Контакты",
        "per_city": True,
    },
    "menu_question_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «❓ Задать вопрос»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: ❓ Спросить организаторов"
        ),
        "default": "❓ Задать вопрос",
        "per_city": True,
    },
    "menu_faq_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «❓ Частые вопросы»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: ❓ Ответы на вопросы"
        ),
        "default": "❓ Частые вопросы",
        "per_city": True,
    },
    "menu_coins_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «🪙 Мои баллы»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: 🪙 Мой счёт"
        ),
        "default": "🪙 Мои баллы",
        "per_city": True,
    },
    "menu_game_tasks_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «🎯 Задания»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: 🎯 Челленджи"
        ),
        "default": "🎯 Задания",
        "per_city": True,
    },
    "menu_miniapp_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «📱 Приложение»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: 📱 Открыть приложение"
        ),
        "default": "📱 Приложение",
        "per_city": True,
    },
    "menu_lang_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «🌐 Язык / Language»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: 🌐 Сменить язык / Language"
        ),
        "default": "🌐 Язык / Language",
        "per_city": True,
    },
    "menu_checkin_qr_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «🎟 Мой QR»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: 🎟 Мой билет"
        ),
        "default": "🎟 Мой QR",
        "per_city": True,
    },
    "menu_important_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «❗ Важное»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: ❗ Срочные новости"
        ),
        "default": "❗ Важное",
        "per_city": True,
    },
    "menu_sos_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «🆘 SOS»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: 🆘 Нужна помощь"
        ),
        "default": "🆘 SOS",
        "per_city": True,
    },
    "menu_edit_anketa_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «✏️ Изменить анкету»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать.\n\nПример: ✏️ Поправить анкету"
        ),
        "default": "✏️ Изменить анкету",
        "per_city": True,
    },
    "menu_payment_label": {
        "type": "text", "group": "menu_labels", "label": "🔘 Подпись кнопки «💳 Оплата»",
        "prompt": (
            "Как кнопка подписана в главном меню делегата. Эмодзи в начале можно сменить или убрать. Кнопка видна, пока делегат должен прислать чек.\n\nПример: 💳 Оплатить участие"
        ),
        "default": "💳 Оплата",
        "per_city": True,
    },
    # Форум-ночь B3 (идея №22): шпаргалка волонтёра — уходит ЛИЧНЫМ сообщением человеку, кому
    # только что выдали право `checkin` (handlers/access/admin_roles.py::roles_assign). group "apps" —
    # менеджер её только редактирует, делегату (i18n-корпус) она никогда не показывается, тот же
    # довод, что у checkin_event_tag выше. per_city не нужен — инструкция для волонтёра
    # одинакова в любом городе.
    "checkin_volunteer_guide_text": {
        "type": "text", "group": "apps", "label": "🎫 Шпаргалка волонтёра чек-ина",
        "prompt": (
            "Сообщение, которое получает человек, как только ему выдали право «✅ Чек-ин» — "
            "три шага, что значат цвета сканера, что делать без сети и если у делегата сел "
            "телефон."
            " Поддерживается HTML: жирный и курсив из Telegram сохраняются."
        ),
        "default": (
            "🎫 Как отмечать делегатов на входе:\n\n"
            "1. Открой Mini App бота.\n"
            "2. Зайди в раздел «🎫 Сканер».\n"
            "3. Нажми «Сканировать» и наведи камеру на QR делегата.\n\n"
            "Что значат цвета:\n"
            "🟢 Зелёный — отмечен, всё хорошо, сканируй дальше.\n"
            "🟡 Жёлтый — уже был отмечен раньше (повтор).\n"
            "🔴 Красный — не пропущен, причина написана на экране — отправь человека к стойке "
            "проблемных случаев.\n\n"
            "Если на площадке нет сети:\n"
            "Отсканируй всех отдельным приложением-сканером на телефоне, потом выгрузи историю "
            "сканов в CSV-файл и пришли его боту: раздел «✅ Отметки на форуме» → «Загрузить "
            "файл».\n\n"
            "Если у делегата сел телефон и QR под рукой нет:\n"
            "В «🎫 Сканер» есть поиск по фамилии — найди делегата в списке и нажми «Отметить»."
        ),
    },
    # Идея №32 (снятие ошибочной отметки): кнопка «↩️ Отменить» и ответы на неё — тексты
    # волонтёру. group "event" входит в корпус перевода, группа "miniapp" — нет. На экран
    # настроек приложения ключ добавляет сборщик разделов, не смена группы.
    "checkin_undo_button_text": {
        "type": "text", "group": "event", "label": "↩️ Сканер: кнопка отмены скана",
        "prompt": (
            "Подпись кнопки на плашке сканера сразу после отметки — видна 10 секунд, отменяет "
            "только что поставленную отметку этого волонтёра."
        ),
        "default": "↩️ Отменить",
    },
    "checkin_undo_done_text": {
        "type": "text", "group": "event", "label": "↩️ Сканер: скан отменён",
        "prompt": "Что видит волонтёр после «Отменить» — отметка снята.",
        "default": "Отметка снята — делегат снова не отмечен на этой точке.",
    },
    "checkin_undo_refused_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "↩️ Сканер: отменить уже нельзя",
        "prompt": (
            "Что видит волонтёр, если отменить не вышло: прошло больше 10 секунд, после этого "
            "скана был другой или отметку уже снял кто-то ещё."
        ),
        "default": (
            "Отменить уже нельзя. Если отметка ошибочная — попросите менеджера снять её в боте."
        ),
    },
    "checkin_undo_changed_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "↩️ Сканер: отметка уже изменилась",
        "prompt": (
            "Что видит волонтёр, если за секунды до «Отменить» отметку перенёс на другую сессию "
            "или снял кто-то ещё."
        ),
        "default": "Отметка уже изменилась — её перенёс или снял кто-то другой. Ничего не отменено.",
    },
    "checkin_undo_failed_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "↩️ Сканер: отмена не удалась",
        "prompt": "Что видит волонтёр, если отменить не получилось из-за сбоя на сервере.",
        "default": "Не получилось отменить — попросите менеджера снять отметку в боте.",
    },
    # Идея №11: индикатор связи сканера Mini App — полоса после трёх медленных (> 5 с) или
    # упавших отметок подряд. Кнопка раскрывает инструкцию; её текст — та же шпаргалка
    # волонтёра (`checkin_volunteer_guide_text`, там есть «Если на площадке нет сети»).
    # group "event" — корпус перевода, как у текстов отмены выше.
    "checkin_slow_net_text": {
        "type": "text", "group": "event", "label": "📶 Сканер: сеть медленная",
        "prompt": (
            "Жёлтая полоса вверху сканера, когда три отметки подряд шли дольше 5 секунд или "
            "не дошли. Скрывается сама, когда сеть снова быстрая."
        ),
        "default": "Сеть медленная. Переключитесь на приложение-сканер.",
    },
    "checkin_slow_net_help_button_text": {
        "type": "text", "group": "event", "label": "📶 Сканер: кнопка «как перейти»",
        "prompt": (
            "Подпись кнопки на полосе медленной сети — раскрывает шпаргалку волонтёра "
            "(как сканировать приложением и прислать файл боту)."
        ),
        "default": "Как переключиться",
    },
    # Бэклог чек-ина №7: тренировочный режим сканера и лист учебных QR
    # (services/forum/checkin_training.py). Тексты волонтёру — корпус перевода, как у соседей выше.
    "checkin_training_note_text": {
        "type": "text", "group": "event", "label": "🧪 Сканер: пометка тренировки",
        "prompt": (
            "Строка на плашке сканера в точке «🧪 Тренировка»: скан показан как настоящий, "
            "но отметка не записана."
        ),
        "default": "Тренировка: отметка не записана.",
    },
    "checkin_training_qr_note_text": {
        "type": "text", "group": "event", "label": "🧪 Сканер: пометка учебного QR",
        "prompt": (
            "Строка на плашке, когда отсканирован учебный QR (в любой точке), и подпись внизу "
            "листа учебных QR."
        ),
        "default": "Учебный QR — не пропуск на вход, ничего не записывается.",
    },
    "checkin_training_undo_demo_text": {
        "type": "text", "group": "event", "label": "🧪 Сканер: отмена на тренировке",
        "prompt": "Что видит волонтёр, если на тренировке нажал «Отменить».",
        "default": "Так работает отмена: на настоящем скане отметка снимется. Сейчас отменять нечего.",
    },
    "checkin_training_hint_ok_text": {
        "type": "text", "group": "event", "label": "🧪 Учебный QR: одобрен",
        "prompt": "Что увидит волонтёр на учебном QR «одобрен» и что делать — на листе и на плашке.",
        "default": "Зелёная плашка «Отмечен». Пропускайте и сканируйте следующего.",
    },
    "checkin_training_hint_dup_text": {
        "type": "text", "group": "event", "label": "🧪 Учебный QR: уже был",
        "prompt": "Что увидит волонтёр на учебном QR «уже был сегодня» и что делать.",
        "default": (
            "Жёлтая плашка «Уже был в ЧЧ:ММ». Делегат сегодня уже проходил — пропускайте, "
            "если QR показывает он сам."
        ),
    },
    "checkin_training_hint_pending_text": {
        "type": "text", "group": "event", "label": "🧪 Учебный QR: не одобрен",
        "prompt": "Что увидит волонтёр на учебном QR «заявка не одобрена» и что делать.",
        "default": (
            "Красная плашка «Заявка ещё на рассмотрении». Не пропускайте — отправьте на стойку "
            "проблемных случаев."
        ),
    },
    "checkin_training_hint_past_text": {
        "type": "text", "group": "event", "label": "🧪 Учебный QR: прошлый сезон",
        "prompt": "Что увидит волонтёр на учебном QR «делегат прошлого сезона» и что делать.",
        "default": (
            "Красная плашка «Делегат прошлого сезона». Не пропускайте — отправьте на стойку "
            "проблемных случаев."
        ),
    },
    "checkin_training_hint_foreign_text": {
        "type": "text", "group": "event", "label": "🧪 Учебный QR: чужое событие",
        "prompt": "Что увидит волонтёр на учебном QR другого мероприятия и что делать.",
        "default": (
            "Красная плашка «QR другого мероприятия». Попросите открыть «Мой QR» в боте этого "
            "мероприятия."
        ),
    },
    "checkin_training_sheet_title_text": {
        "type": "text", "group": "event", "label": "🧪 Лист учебных QR: заголовок",
        "prompt": "Заголовок листа A4 с пятью учебными QR.",
        "default": "Учебные QR: тренировка сканера",
    },
    "checkin_training_sheet_caption_text": {
        "type": "text", "group": "event", "label": "🧪 Лист учебных QR: подпись в чате",
        "prompt": "Сообщение вместе с листом учебных QR: как им пользоваться.",
        "default": (
            "Лист учебных QR. Распечатайте его или откройте на другом экране. В сканере выберите "
            "точку «Тренировка» и отсканируйте все пять — плашки те же, что на входе, но ничего "
            "не записывается. Учебный QR в любой другой точке тоже ничего не отметит. Для "
            "проверки приложения-сканера отсканируйте лист им и пришлите выгрузку в «Загрузить "
            "файл сканера» — учебные коды бот посчитает отдельно и не отметит."
        ),
    },
    # D-33 (решение владельца 24.09): та же шпаргалка (checkin_volunteer_guide_text выше) ЕЩЁ
    # раз — теперь за день до форума, ВСЕМ держателям capability `checkin` этого города (не
    # только тому, кому только что выдали право). per_city — тот же довод, что у
    # checkin_qr_broadcast_enabled ниже: регионы (СПб/Тюмень) и Москва идут в разные даты.
    # Дефолт "on" — фича включена по умолчанию (D-36 не требует fail-safe OFF здесь: пустой
    # `checkin_volunteer_guide_text` сам по себе гейтует отправку, см.
    # `services/checkin_volunteer_broadcast.py::schedule_city_job`).
    "checkin_volunteer_guide_broadcast_enabled": {
        "type": "enum", "group": "toggles", "label": "🎫 Прислать шпаргалку накануне форума",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "checkin_volunteer_guide_broadcast_time": {
        "type": "text", "group": "system", "label": "🎫 Шпаргалка накануне форума: во сколько",
        "prompt": (
            "Во сколько НАКАНУНЕ форума слать шпаргалку волонтёра держателям права «✅ Чек-ин» "
            "этого города. Формат <code>ЧЧ:ММ</code>, например <code>17:00</code>. Время "
            "московское."
        ),
        "default": "17:00",
        # D-36 (24.09, аудит форумных тумблеров): "format": "time" был пропущен при заведении
        # ключа (D-33) — без него не было живого экрана ввода вовсе, дыра оставалась
        # незаметной; пункт добавляет реальный ввод (handlers/forum/admin_forum_functions.py),
        # поэтому Rule 1 — без этого HH:ММ не проверялся бы (тот же формат, что у соседних
        # checkin_qr_broadcast_time/checkin_qr_morning_repeat_time выше).
        "format": "time",
        "per_city": True,
    },

    # ── Форум-ночь п.3 (D-03, идея №2): рассылка QR накануне форума + утренний повтор ────────
    # неподтвердившим. per_city (IDEAS-CHECKIN-BACKLOG-260924.md, п. A1) — 03.10 у СПб/Тюмени
    # форум, Москва ещё набирает (30.10): общий тумблер/время разослал бы QR не тому городу не
    # в тот день. Джобы читают `forum_date` (уже per_city, Phase 31) — services/checkin_broadcast.py.
    "checkin_qr_broadcast_enabled": {
        "type": "enum", "group": "toggles", "label": "🎟 Прислать QR перед форумом",
        "options": ["on", "off"], "prompt": None, "default": "on",
        "per_city": True,
    },
    "checkin_qr_broadcast_time": {
        "type": "text", "group": "system", "label": "🎟 QR накануне форума: во сколько",
        "prompt": (
            "Во сколько НАКАНУНЕ форума слать QR одобренным делегатам этого города. Формат "
            "<code>ЧЧ:ММ</code>, например <code>18:00</code>. Время — по часовому поясу города («🕐 Часовой пояс»; если он не задан — московское).\n\n"
            "Нужна заданная «🗓 Дата начала форума» — без неё рассылку не поставить."
        ),
        "default": "18:00",
        "format": "time",
        "per_city": True,
    },
    # Ночь 10.10 (бэклог «🛠», P1): граница утреннего догона была зашита — 12:00
    # (services/checkin_broadcast.py::MORNING_CATCHUP_UNTIL — теперь только дефолт). Читается на
    # каждой сверке джоб QR (раз в 10 минут, и сразу — после правки на экране «⚙️ Настройки QR»).
    "checkin_qr_morning_catchup_until": {
        "type": "text", "group": "system", "label": "🎟 QR: догонять утренний повтор до",
        "prompt": (
            "Если бот не работал во время утреннего повтора QR, он отправит повтор позже — но "
            "только до этого времени: после него QR «на вход» уже не нужен. Формат "
            "<code>ЧЧ:ММ</code>, например <code>12:00</code> (по умолчанию) или <code>15:00</code>, "
            "если форум начинается днём. Время — по часовому поясу города. Должно быть позже "
            "утреннего повтора. Меняйте заранее: повтор, который уже не догнали, заново не встанет."
        ),
        "default": "12:00", "format": "time", "per_city": True,
    },
    "checkin_qr_morning_repeat_time": {
        "type": "text", "group": "system", "label": "🎟 QR: утренний повтор неподтвердившим",
        "prompt": (
            "Во сколько УТРОМ В ДЕНЬ форума повторить QR тем, кто не нажал «✅ Сохранил» на "
            "вечернюю рассылку. Формат <code>ЧЧ:ММ</code>, например <code>08:00</code>. "
            "Время — по часовому поясу города («🕐 Часовой пояс»; если он не задан — московское)."
        ),
        "default": "08:00",
        "format": "time",
        "per_city": True,
    },
    # Часовой пояс города (смещение от Москвы в часах). Всё в БД остаётся московским (метки
    # пишутся по `msk_now`), смещение нужно только там, где бот сравнивает «сейчас» со временем,
    # которое менеджер города ввёл по-местному (сессии программы, отзыв о сессии, рассылка QR),
    # и там, где показывает метку из БД человеку (карточка SOS, «Пришёл», приветствие, CSV).
    # Дефолт "0" — МСК, поведение города без настройки не меняется ни на байт.
    "city_tz_offset": {
        "type": "enum", "group": "system", "label": "🕐 Часовой пояс",
        "options": ['-1', '0', '1', '2', '3', '4', '5', '6', '7', '8', '9'],
        "option_labels": {'-1': 'МСК−1', '0': 'МСК', '1': 'МСК+1', '2': 'МСК+2', '3': 'МСК+3', '4': 'МСК+4', '5': 'МСК+5', '6': 'МСК+6', '7': 'МСК+7', '8': 'МСК+8', '9': 'МСК+9'},
        "prompt": None, "default": "0",
        "per_city": True,
    },
    # group "reg" (не "apps") — делегатский текст (см. checkin_qr_caption_text выше, тот же
    # довод про i18n-корпус).
    "checkin_qr_broadcast_text": {
        "type": "text", "group": "reg", "label": "🎟 Текст рассылки QR перед форумом",
        "prompt": (
            "Текст рассылки с QR накануне форума. Фото QR прикладывается автоматически, под "
            "кнопкой «✅ Сохранил, открывается». Утром в день форума уходит свой текст — "
            "«🎟 Текст QR утром в день форума»."
            " Поддерживается HTML: жирный и курсив из Telegram сохраняются. Не длиннее 1024 символов — это подпись к фото."
        ),
        "default": (
            "Завтра встречаемся! Вот твой QR для входа. Открой его сейчас и сделай скриншот — на "
            "площадке может не быть сети."
        ),
        "per_city": True,
    },
    # Утренний повтор в САМ день форума (и догон/ручная отправка в этот день) шёл тем же
    # текстом «Завтра форум!» — часть делегатов решила бы, что форум на следующий день.
    # Отдельный ключ, дефолт без «завтра»; group "reg" и per_city — тот же довод, что выше.
    "checkin_qr_morning_text": {
        "type": "text", "group": "reg", "label": "🎟 Текст QR утром в день форума",
        "prompt": (
            "Текст утреннего повтора QR в день форума — тем, кто не нажал «✅ Сохранил» на "
            "вечернюю рассылку. Им же уходит QR, если его рассылают в сам день форума. Фото "
            "QR прикладывается автоматически, вместе с ним у делегата обновляется меню (в день "
            "форума в нём кнопка «🆘 SOS»). "
            "Не пишите «завтра» — сообщение приходит в день форума."
            " Поддерживается HTML: жирный и курсив из Telegram сохраняются. Не длиннее 1024 символов — это подпись к фото."
        ),
        "default": (
            "Сегодня встречаемся! Вот твой QR для входа. Открой его сейчас и сделай скриншот — на "
            "площадке может не быть сети."
        ),
        "per_city": True,
    },

    # ── Форум-ночь п.6 (D-25, идея №14): шаблон «Не пришёл» ─────────────────────────────────
    # Ручной запуск из «✅ Отметки на форуме» → «📨 Написать не пришедшим» (handlers/
    # admin_checkin.py). per_city — тот же довод, что у checkin_qr_broadcast_text выше: регионы
    # и Москва живут в разных фазах форума одновременно. group "reg" — делегатский текст,
    # входит в корпус машинного перевода (services/i18n/i18n_sources.py, группа "reg"), отдельной
    # записи в services/i18n/i18n_form_manual.py::FORM_DEFAULT_EN не требует.
    "checkin_not_arrived_text": {
        "type": "text", "group": "reg", "label": "🚪 «Не пришёл»: текст рассылки",
        "prompt": (
            "Текст сообщения тем, кто одобрен, но не отмечен на входе (кнопка «📨 Написать "
            "не пришедшим» в разделе «✅ Отметки на форуме»). Под текстом три кнопки: «Уже "
            "еду», «Не смогу прийти», «Я на месте»."
            " Поддерживается HTML: жирный и курсив из Telegram сохраняются."
        ),
        "default": "Мы тебя не видим на площадке 👀 Всё в порядке?",
        "per_city": True,
    },
    # D-34 (решение владельца 24.09): ответы делегату на шаблон «Не пришёл» жили голыми
    # русскими литералами в handlers/user_actions.py (checkin_not_arrived_respond) — переведены
    # в реестр, дефолт байт-в-байт старому тексту. group "reg" — тот же довод, что у
    # checkin_not_arrived_text выше (корпус машинного перевода подхватывает сам, отдельной
    # записи в i18n_form_manual.py не требует). НЕ per_city — ответ не зависит от города форума.
    "checkin_not_arrived_coming_ack_text": {
        "type": "text", "group": "reg",
        "label": "🚪 «Не пришёл» → «Уже еду»: ответ",
        "prompt": "Всплывающий алерт делегату, нажавшему «🚶 Уже еду» на шаблоне «Не пришёл».",
        "default": "Спасибо, передали организаторам!",
    },
    "checkin_not_arrived_cant_ack_text": {
        "type": "text", "group": "reg",
        "label": "🚪 «Не пришёл» → «Не смогу прийти»: ответ",
        "prompt": "Всплывающий алерт делегату, нажавшему «😔 Не смогу прийти».",
        "default": "Жаль! Спасибо, что предупредил.",
    },
    "checkin_not_arrived_show_qr_hint_text": {
        "type": "text", "group": "reg",
        "label": "🚪 «Не пришёл» → «Я на месте»: подсказка",
        "prompt": (
            "Сообщение с кнопкой «🎟 Мой QR» делегату, нажавшему «📍 Я на месте» на шаблоне "
            "«Не пришёл»."
        ),
        "default": "Покажи этот экран волонтёру на входе.",
    },
    # Форум-ночь п.3 (D-03): подтверждение кнопки «✅ Сохранил, открывается» на рассылке QR
    # накануне форума (services/checkin_broadcast.py). D-34: был голым литералом в
    # handlers/user_actions.py::checkin_qr_confirm_receipt.
    "checkin_qr_confirm_receipt_text": {
        "type": "text", "group": "reg",
        "label": "🎟 «Сохранил QR»: ответ",
        "prompt": "Всплывающий алерт делегату, подтвердившему «✅ Сохранил, открывается» на QR.",
        "default": "Отлично, до встречи!",
    },
    # Форум-ночь п.7 («🔕 Не присылать сегодня»): предложение отключиться (альбомная рассылка,
    # services/scheduler.py::send_mute_offer_if_eligible) + подтверждения тапа кнопки
    # (handlers/user_actions.py::mute_broadcasts_today/unmute_broadcasts_today). D-34: были
    # голыми литералами (_MUTE_OFFER_TEXT/_MUTE_TODAY_CONFIRM_TEXT/_UNMUTE_TODAY_CONFIRM_TEXT).
    "broadcast_mute_offer_text": {
        "type": "text", "group": "reg",
        "label": "🔕 Предложение отключить неважные рассылки",
        "prompt": (
            "Текст над кнопкой «🔕 Не присылать сегодня» — только для рассылок-альбомов "
            "(несколько фото разом): к альбому Telegram не даёт прикрепить кнопку, поэтому "
            "бот присылает её отдельным сообщением. В остальных рассылках кнопка уже внутри."
        ),
        "default": "Сегодня многовато рассылок? Можно отключить необязательные до завтра:",
    },
    "broadcast_mute_confirm_text": {
        "type": "text", "group": "reg",
        "label": "🔕 Подтверждение «Не присылать сегодня»",
        "prompt": "Всплывающий алерт после тапа «🔕 Не присылать сегодня».",
        "default": (
            "🔕 Сегодня без обычных рассылок, игры и напоминаний. Важное, решение по заявке, "
            "личное письмо, оплата и QR придут. Вернуть — кнопка «🔔 Присылать всё»."
        ),
    },
    "broadcast_unmute_confirm_text": {
        "type": "text", "group": "reg",
        "label": "🔔 Подтверждение «Присылать всё»",
        "prompt": "Всплывающий алерт после тапа «🔔 Присылать всё».",
        "default": (
            "🔔 Срок до полуночи снят. Выключатели рассылок, игры и напоминаний "
            "остаются как есть."
        ),
    },
    "broadcast_base_lang": {
        "type": "enum", "group": "reg",
        "label": "🌐 Базовый язык рассылки",
        "options": ["ru", "en"],
        "option_labels": {"ru": "Русский", "en": "English"},
        "prompt": (
            "Язык исходного текста новых рассылок. Старые события остаются на русском, "
            "пока это значение не сменят. Автор может сменить язык у каждого черновика отдельно."
        ),
        "default": "ru",
    },

    # ── Форум-ночь (идея №3 бэклога чек-ина): приветствие после ПЕРВОЙ отметки входа делегата ──
    # `services/forum/forum_welcome.py` — слушатель `services.forum.checkin.register_first_entry_listener`.
    # per_city (тот же довод, что у checkin_qr_broadcast_enabled/_text выше — регионы 03.10 и
    # Москва 30–31.10 живут в разных фазах, а приветствие завязано на сам факт форума города).
    # Мастер-тумблер дефолт "off" (D-36: новая функция не включается сама).
    "forum_welcome_enabled": {
        "type": "enum", "group": "toggles", "label": "👋 Приветствие после отметки на входе",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    # group "reg" — тот же довод, что у checkin_qr_broadcast_text/checkin_not_arrived_text выше:
    # делегатский текст, корпус машинного перевода (services/i18n/i18n_sources.py) подхватывает сам,
    # отдельной записи в i18n_form_manual.py не требует. Подстановка `{time}` — ПОСЛЕ перевода
    # (`handlers.i18n.reg_i18n.tr_fmt`, тот же порядок, что у `{claim_status}`/`{title}` — см.
    # `handlers/forum/sos.py`/`services/session_feedback.py`), время скана ЧЧ:ММ по Москве.
    "forum_welcome_text": {
        "type": "text", "group": "reg", "label": "👋 Текст приветствия после отметки на входе",
        "prompt": (
            "Сообщение делегату сразу после ПЕРВОЙ отметки на входе форума (тумблер «👋 "
            "Приветствие после отметки на входе»). Подстановка <code>{time}</code> — время "
            "отметки ЧЧ:ММ (московское), <code>{event}</code> — название мероприятия из «🎪 "
            "Название мероприятия» (не задано — «мероприятие»); подставляются автоматически."
            " Поддерживается HTML: жирный и курсив из Telegram сохраняются."
        ),
        "default": "Ты отмечен на входе в {time} ✅ Добро пожаловать на {event}!",
        "per_city": True,
    },
    "checkin_message_text": {
        "type": "text", "group": "reg", "label": "🚪 Сообщение после входа",
        "prompt": (
            "Текст делегату один раз после первой отметки на входе. Пустое поле — "
            "бот ничего не шлёт и не запоминает отправку: текст можно дописать позже.\n\n"
            "Пример: Подойдите к стойке своего города."
        ),
        "default": None,
        "per_city": True,
    },
    "reserve_invite_text": {
        "type": "text", "group": "reg", "label": "📮 Письмо резерву",
        "prompt": (
            "Письмо человеку из резерва в день, когда его зовут на площадку. "
            "Статус заявки при этом не меняется.\n\n"
            "Пример: {name}, вас зовут на площадку из резерва. Вход — только {date}. "
            "Город: {city}.\n\n"
            "Подстановки: {name} — имя, {date} — сегодняшняя дата. "
            "Поддерживается HTML, например <b>жирный</b>. "
            "Пустое поле — бот отправит короткую готовую фразу."
        ),
        "default": "{name}, вас зовут на площадку из резерва. Вход — только {date}. Город: {city}.",
        "per_city": True,
        "placeholders": {"name": "имя", "date": "сегодняшняя дата", "city": "город"},
    },

    # ── Форум-ночь (идея №4 бэклога чек-ина): «✅ Ты отмечен» в «🎟 Мой QR» и в хабе Mini App ──
    # Показ факта, не рассылка — без тумблера (гейт: `checkin_qr_enabled`, тот же мастер-
    # тумблер, что у самой кнопки «🎟 Мой QR», D-36 «тумблер нужен функциям, которые работают
    # САМИ»). НЕ per_city — ответ не зависит от города форума (тот же довод, что у
    # checkin_not_arrived_coming_ack_text выше). Подстановка `{time}`/`{sessions}` — ПОСЛЕ
    # перевода (тот же порядок, что у соседа forum_welcome_text выше). Дефолт БЕЗ ведущего
    # эмодзи-префикса намеренно (не «✅ Отмечен...») — `handlers.i18n.reg_i18n.tr_text` отделяет
    # ведущий символьный префикс ДО перевода и клеит его назад нетронутым (`services/
    # i18n_glossary.py::split_leading_symbols`); текст без эмодзи в начале строки не создаёт
    # расхождения между ключом словаря ручного перевода и реально переводимым остатком.
    "checked_in_status_text": {
        "type": "text", "group": "reg", "label": "✅ «Ты отмечен»: строка статуса",
        "prompt": (
            "Строка над QR (кнопка «🎟 Мой QR») и в хабе Mini App, когда делегат уже отмечен на "
            "входе. Подстановки <code>{time}</code> (время отметки ЧЧ:ММ) и "
            "<code>{sessions}</code> (число посещённых сессий) подставляются автоматически."
        ),
        "default": "Отмечен на входе в {time} · сессий: {sessions}",
    },

    # ── Идея №16 бэклога чек-ина: «📊 Отчёт дня форума» вечером ─────────────────────────────
    # per_city — тот же довод, что у соседних форумных ключей выше (регионы 03.10 и Москва
    # 30-31.10 живут в разных фазах одновременно). Мастер-тумблер дефолт "off" (D-36: новая
    # функция не включается сама на существующих городах). group "toggles"/"system" — тот же
    # приём, что у forum_day_menu_enabled/forum_day_menu_start_time (админский отчёт, не текст
    # делегату — i18n-корпус его не подхватывает).
    "forum_day_report_enabled": {
        "type": "enum", "group": "toggles", "label": "📊 Отчёт дня вечером",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "forum_day_report_time": {
        "type": "text", "group": "system", "label": "📊 Отчёт дня: во сколько",
        "prompt": (
            "Во сколько КАЖДЫЙ день форума слать отчёт дня в чат оргов и держателям права "
            "«📋 Заявки» этого города. Формат <code>ЧЧ:ММ</code>, например <code>21:00</code>. "
            "Время московское.\n\n"
            "Нужна заданная «🗓 Дата начала форума» — без неё отчёт не поставить."
        ),
        "default": "21:00",
        "format": "time",
        "per_city": True,
    },

    # ── Идея №23 бэклога чек-ина: опрос неявившихся «почему не пришёл» ──────────────────────
    # per_city — тот же довод, что у forum_day_report выше. Мастер-тумблер дефолт "off" (D-36).
    "forum_noshow_poll_enabled": {
        "type": "enum", "group": "toggles", "label": "❓ Опрос неявившихся «почему не пришёл»",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "forum_noshow_poll_time": {
        "type": "text", "group": "system",
        "label": "❓ Опрос неявившихся: во сколько (день после форума)",
        "prompt": (
            "Во сколько НА СЛЕДУЮЩИЙ ДЕНЬ после последнего дня форума слать опрос "
            "неявившимся одобренным этого города. Формат <code>ЧЧ:ММ</code>, например "
            "<code>12:00</code>. Время московское."
        ),
        "default": "12:00",
        "format": "time",
        "per_city": True,
    },
    # Вопрос и пять подписей кнопок городские: рассылка уже знает город. Пустое поле
    # города значит общий текст. Подсказка после «Другое» и благодарность остаются
    # общими — их читает экран ответа, где этого города нет.
    "forum_noshow_poll_question_text": {
        "type": "text", "group": "reg", "label": "❓ Опрос неявившихся: текст вопроса",
        "prompt": (
            "Сообщение одобренному делегату, которого не видели ни на входе, ни на сессиях форума."
            " Поддерживается HTML: жирный и курсив из Telegram сохраняются."
        ),
        "default": "Мы не видели тебя на площадке. Расскажешь, что помешало прийти?",
        "per_city": True,
    },
    "forum_noshow_poll_option_changed_mind_text": {
        "type": "text", "group": "reg", "label": "❓ Опрос неявившихся: кнопка «Передумал(а)»",
        "prompt": "Подпись первой кнопки ответа на опрос неявившихся.",
        "default": "Передумал(а)",
        "per_city": True,
    },
    "forum_noshow_poll_option_study_work_text": {
        "type": "text", "group": "reg", "label": "❓ Опрос неявившихся: кнопка «Учёба/работа»",
        "prompt": "Подпись второй кнопки ответа на опрос неявившихся.",
        "default": "Не смог(ла) по учёбе/работе",
        "per_city": True,
    },
    "forum_noshow_poll_option_far_text": {
        "type": "text", "group": "reg", "label": "❓ Опрос неявившихся: кнопка «Далеко ехать»",
        "prompt": "Подпись третьей кнопки ответа на опрос неявившихся.",
        "default": "Далеко ехать",
        "per_city": True,
    },
    "forum_noshow_poll_option_forgot_text": {
        "type": "text", "group": "reg", "label": "❓ Опрос неявившихся: кнопка «Забыл(а)»",
        "prompt": "Подпись четвёртой кнопки ответа на опрос неявившихся.",
        "default": "Забыл(а)",
        "per_city": True,
    },
    "forum_noshow_poll_option_other_text": {
        "type": "text", "group": "reg", "label": "❓ Опрос неявившихся: кнопка «Другое»",
        "prompt": "Подпись пятой кнопки ответа на опрос неявившихся — по ней бот попросит дописать словами.",
        "default": "Другое",
        "per_city": True,
    },
    "forum_noshow_poll_other_prompt_text": {
        "type": "text", "group": "reg", "label": "❓ Опрос неявившихся: подсказка после «Другое»",
        "prompt": "Сообщение делегату, нажавшему «Другое» — бот ждёт свободный текст следующим сообщением.",
        "default": "Напиши своими словами, что помешало прийти.",
    },
    "forum_noshow_poll_thanks_text": {
        "type": "text", "group": "reg", "label": "❓ Опрос неявившихся: ответ после любой кнопки",
        "prompt": "Всплывающий алерт/сообщение делегату сразу после ответа на опрос неявившихся.",
        "default": "Спасибо, учтём!",
    },

    # ── Трек «региональные форумы → Москва» (04.10): предложение переноса неявившегося
    # делегата регионального форума на московский форум. per_city — тот же довод, что у
    # forum_noshow_poll_enabled/_time выше (регионы 03.10 и Москва 30-31.10 живут в разных
    # фазах, окно предложения настраивается на КАЖДОМ регионе отдельно). Мастер-тумблер дефолт
    # "off" (тот же приём, что у остальных форумных функций этого раздела).
    "regional_noshow_offer_enabled": {
        "type": "enum", "group": "toggles",
        "label": "🚌 Перенос неявившихся на форум в Москве",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    "regional_noshow_offer_time": {
        "type": "text", "group": "system",
        "label": "🚌 Перенос в другой город: во сколько (день после форума)",
        "prompt": (
            "Во сколько НА СЛЕДУЮЩИЙ ДЕНЬ после последнего дня форума слать предложение "
            "переноса неявившимся одобренным этого города. Формат <code>ЧЧ:ММ</code>, "
            "например <code>12:00</code>. Время московское.\n\n"
            "Если включён и «❓ Опрос неявившихся» — предложение уйдёт не раньше, чем через "
            "3 часа после опроса (чтобы делегат не получил два сообщения подряд)."
        ),
        "default": "12:00",
        "format": "time",
        "per_city": True,
    },
    # Кнопочный выбор (экран `handlers/forum/admin_forum_functions.py::_regional_noshow_cfg_text_kb`,
    # кнопки среди `cities.enabled_cities()`) — НЕ в `_APPS_FIELD_ORDER`/`_SYSTEM_FIELD_ORDER`
    # (менеджер не печатает код города, тот же приём, что у `admin_selected_city`). Дефолт —
    # `None`, резолвится в `cities.default_city_code()` на чтении (`services.regional_noshow_
    # move._target_city_for`) — код города НИКОГДА не хардкожен как "msk" ни здесь, ни в сервисе.
    "regional_noshow_target_city": {
        "type": "text", "group": "system",
        "label": "🚌 Перенос в другой город: город назначения",
        "prompt": None, "default": None,
        "per_city": True,
    },
    # Кнопочный выбор (тот же экран, две кнопки «Сохранить одобрение» / «Вернуть на модерацию»)
    # — НЕ в `_APPS_FIELD_ORDER` (та же причина, что у target_city выше).
    "regional_noshow_move_status": {
        "type": "enum", "group": "system",
        "label": "🚌 Перенос в другой город: статус после переноса",
        "options": ["keep", "to_moderation"], "prompt": None, "default": "keep",
        "option_labels": {
            "keep": "✅ Остаётся одобренным",
            "to_moderation": "🕒 Снова на рассмотрение",
        },
        "per_city": True,
    },
    "regional_noshow_offer_text": {
        "type": "text", "group": "reg",
        "label": "🚌 Перенос в другой город: текст предложения",
        "prompt": (
            "Сообщение одобренному делегату регионального форума, которого не видели ни на "
            "входе, ни на сессиях. Доступны <code>{target_city}</code> (город назначения), "
            "<code>{dates}</code> (даты форума города назначения) и <code>{event}</code> — "
            "название мероприятия. Город, где не получилось прийти, бот подставит сам."
        ),
        "default": "Не получилось на форум в {city}? Приезжай на {event}: {target_city}{dates}",
        "per_city": True,
    },

    # ── Идея №5 бэклога чек-ина: приглашение волонтёров ссылкой ──────────────────────────────
    # per_city (тот же довод, что у остальных форумных тумблеров этого раздела): менеджер,
    # закреплённый за городом, включает приглашения только для своего.
    "volunteer_invite_enabled": {
        "type": "enum", "group": "toggles", "label": "🔗 Приглашение волонтёров ссылкой",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    # Делегатские тексты (group "reg" — тот же корпус, что forum_noshow_poll_* выше, машинный/
    # ручной перевод подхватывает сам, дефолты добавлены в
    # services/i18n/i18n_form_manual.py::FORM_DEFAULT_EN). НЕ per_city — приглашённый видит текст
    # своего города независимо от того, где живёт менеджер, содержательной разницы по городу
    # нет (в отличие от расписания рассылок выше).
    "volunteer_invite_welcome_text": {
        "type": "text", "group": "reg", "label": "🔗 Приглашение волонтёра: приветствие",
        "prompt": "Сообщение человеку, который перешёл по рабочей ссылке-приглашению и получил право «✅ Чек-ин». Подставляется {city} — город приглашения.",
        "default": "Добро пожаловать в команду волонтёров ({city})! Тебе выдан доступ к сканеру отметок.",
    },
    "volunteer_invite_link_expired_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "🔗 Приглашение волонтёра: ссылка недействительна",
        "prompt": "Сообщение человеку, перешедшему по устаревшей, отозванной или исчерпанной ссылке-приглашению.",
        "default": "Ссылка устарела, попроси у организатора новую.",
    },
    "volunteer_invite_already_has_access_text": {
        "type": "text", "group": "reg", "label": "🔗 Приглашение волонтёра: доступ уже есть",
        "prompt": "Сообщение человеку, у которого уже есть доступ не ниже приглашения по ссылке (не понижаем). Подставляется {city} — город ссылки.",
        "default": "У тебя уже есть доступ к боту как у менеджера ({city}).",
    },
    "volunteer_invite_already_joined_text": {
        "type": "text", "group": "reg", "label": "🔗 Приглашение волонтёра: уже в команде",
        "prompt": "Повторный переход по той же ссылке. Слот не сжигается, анкета не начинается. Подставляется {city} — город приглашения.",
        "default": "Ты уже в команде волонтёров ({city}). Повторный переход новую роль не выдаёт.",
    },
    # ── D-41 (FORUM-CHECKIN.md): регистрация на месте ─────────────────────────────────────
    # Человек не в базе или не одобрен → стойка проблемных случаев: короткая анкета по ссылке
    # walkin_<город> (3 вопроса, без пакета делегата), решение — одной кнопкой волонтёра/DXP,
    # записывается на него. per_city: регионы 03.10 и Москва 30–31.10 включают отдельно;
    # дефолт "off" (D-36: новая функция не включается сама).
    "onsite_reg_enabled": {
        "type": "enum", "group": "toggles", "label": "📝 Регистрация на месте",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    # Тексты человеку у стойки (group "reg" — делегатский корпус, английские дефолты в
    # services/i18n/i18n_form_manual.py::FORM_DEFAULT_EN). D-34: тексты в настройках, не в коде.
    "onsite_reg_intro_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📝 На месте: приветствие анкеты",
        "prompt": "Первое сообщение человеку, открывшему ссылку регистрации на месте. Под ним — кнопка согласия.",
        "default": (
            "Привет! Это короткая регистрация прямо на площадке — всего 3 вопроса: "
            "имя, телефон и вуз.\n\n"
            "Нажимая кнопку ниже, ты соглашаешься на обработку этих данных для участия в мероприятии."
        ),
    },
    "onsite_reg_consent_button_text": {
        "type": "text", "group": "reg", "label": "📝 На месте: кнопка согласия",
        "prompt": "Подпись кнопки под приветствием — согласие на обработку данных и начало анкеты.",
        "default": "✅ Согласен(на), начать",
    },
    "onsite_reg_name_prompt_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📝 На месте: вопрос об имени",
        "prompt": "Вопрос об имени и фамилии.",
        "default": "Как тебя зовут? Напиши фамилию и имя, например: Иванова Мария",
    },
    "onsite_reg_phone_prompt_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📝 На месте: вопрос о телефоне",
        "prompt": "Вопрос о телефоне.",
        "default": (
            "Твой номер телефона? Нажми кнопку ниже или напиши номер, например: +79991234567"
        ),
    },
    "onsite_reg_university_prompt_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📝 На месте: вопрос о вузе",
        "prompt": "Вопрос о вузе (можно пропустить кнопкой).",
        "default": "Где ты учишься? Напиши название вуза или нажми «Пропустить».",
    },
    "onsite_reg_skip_button_text": {
        "type": "text", "group": "reg", "label": "📝 На месте: кнопка «Пропустить»",
        "prompt": "Подпись кнопки, которой можно пропустить вопрос о вузе.",
        "default": "Пропустить",
    },
    "onsite_reg_done_text": {
        "type": "text", "group": "reg", "label": "📝 На месте: анкета заполнена",
        "prompt": "Сообщение после анкеты. Подстановка <code>{name}</code> — имя человека.",
        "default": (
            "Готово, {name}! Подойди к волонтёру на стойке регистрации и назови свою фамилию — "
            "он пропустит тебя внутрь."
        ),
        "per_city": True,
    },
    "onsite_reg_closed_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📝 На месте: регистрация закрыта",
        "prompt": "Ответ по ссылке, когда регистрация на месте для города выключена.",
        "default": "Регистрация на месте сейчас не открыта. Подойди, пожалуйста, к организаторам.",
    },
    "onsite_reg_already_approved_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📝 На месте: заявка уже одобрена",
        "prompt": "Ответ по ссылке человеку, чья заявка уже одобрена.",
        "default": (
            "Твоя заявка уже одобрена! Открой «🎟 Мой QR» в меню и покажи его волонтёру на входе."
        ),
    },
    "onsite_reg_existing_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📝 На месте: заявка уже есть",
        "prompt": "Ответ по ссылке человеку, у которого уже есть заявка (на проверке, отклонена или прошлого сезона).",
        "default": (
            "У тебя уже есть заявка. Подойди к стойке регистрации — волонтёр найдёт тебя по фамилии."
        ),
    },
    "onsite_reg_approved_text": {
        "type": "text", "group": "reg", "label": "📝 На месте: пропуск одобрен",
        "prompt": "Сообщение после одобрения у стойки. Следом бот присылает QR (если выпуск QR включён).",
        "default": (
            "Добро пожаловать! Тебя зарегистрировали на месте. Ниже — твой QR: он "
            "понадобится на сессиях, сохрани его."
        ),
    },
    "onsite_reg_bad_name_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📝 На месте: ошибка в имени",
        "prompt": "Ответ, если имя не похоже на «Фамилия Имя».",
        "default": "Не понял имя. Напиши фамилию и имя буквами через пробел, например: Иванова Мария",
    },
    "onsite_reg_bad_phone_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📝 На месте: ошибка в телефоне",
        "prompt": "Ответ, если телефон не распознан.",
        "default": (
            "Не понял номер. Нажми кнопку «Отправить номер» ниже или напиши номер цифрами, "
            "например: +79991234567"
        ),
    },
    "onsite_reg_university_too_long_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📝 На месте: вуз слишком длинный",
        "prompt": "Ответ, если название вуза длиннее 200 символов.",
        "default": "Слишком длинно — напиши название вуза короче, до 200 символов, например: СПбГУ",
    },
    "onsite_reg_consent_failed_text": {
        "type": "text", "group": "reg", "label": "📝 На месте: согласие не сохранилось",
        "prompt": "Всплывающее сообщение, если согласие не удалось сохранить (сбой) — человек нажимает кнопку ещё раз. До 200 символов.",
        "default": "Не получилось сохранить согласие — нажми кнопку ещё раз.",
    },
    "onsite_reg_rate_limited_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📝 На месте: слишком частые попытки",
        "prompt": "Ответ, если человек открывает ссылку короткой анкеты слишком часто подряд.",
        "default": "Слишком много попыток подряд. Подожди пару минут и открой ссылку снова.",
    },
    "onsite_reg_foreign_contact_text": {
        "per_city": True,
        "type": "text", "group": "reg", "label": "📝 На месте: прислан чужой контакт",
        "prompt": "Ответ, если человек прислал не свой контакт (например, пересланный).",
        "default": (
            "Это не твой номер. Нажми кнопку «Отправить номер» ниже — Телеграм пришлёт твой — "
            "или напиши свой номер цифрами, например: +79991234567"
        ),
    },
    # Тексты волонтёру/DXP у стойки (group "event" — как у checkin_undo_button_text, сканер).
    "onsite_approve_button_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "📝 Сканер: кнопка одобрения на месте",
        "prompt": "Кнопка на плашке «не одобрен / прошлый сезон» — одобрить человека у стойки и отметить вход.",
        "default": "✅ Пропустить и одобрить",
    },
    "onsite_approve_confirm_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "📝 Сканер: подтверждение одобрения на месте",
        "prompt": "Вопрос перед одобрением у стойки. Подстановка <code>{name}</code> — имя человека.",
        "default": "Одобрить {name} на месте и отметить вход? Решение запишется на вас.",
    },
    "onsite_register_button_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "📝 Сканер: кнопка регистрации на месте",
        "prompt": "Кнопка сканера, показывающая QR короткой анкеты для человека, которого нет в базе.",
        "default": "📝 Зарегистрировать на месте",
    },
    "onsite_register_hint_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "📝 Сканер: подсказка к QR анкеты",
        "prompt": "Подсказка волонтёру под QR короткой анкеты.",
        "default": (
            "Пусть человек отсканирует этот QR камерой телефона и ответит на 3 вопроса в боте. "
            "Потом найдите его в списке «Ждут на стойке» и одобрите."
        ),
    },
    "onsite_pending_title_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "📝 Сканер: заголовок списка ждущих",
        "prompt": "Заголовок списка людей, заполнивших короткую анкету и ждущих одобрения у стойки.",
        "default": "📝 Ждут на стойке",
    },
    # Отклонённая заявка у стойки (ревью 28.09): сканер говорит правду, обычной кнопки нет —
    # только «вопреки отказу» с отдельным подтверждением.
    "onsite_rejected_text": {
        "type": "text", "group": "event", "label": "📝 Сканер: заявка отклонена",
        "prompt": "Плашка сканера, если заявку отклонил менеджер (причина не записана).",
        "default": "Заявка отклонена менеджером",
    },
    "onsite_rejected_reason_text": {
        "type": "text", "group": "event", "label": "📝 Сканер: заявка отклонена, с причиной",
        "prompt": "Плашка сканера, если заявку отклонил менеджер и причина записана. Подстановка <code>{reason}</code> — причина.",
        "default": "Заявка отклонена менеджером. Причина: {reason}",
    },
    "onsite_move_confirm_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "📝 Сканер: одобрение с переводом в город стойки",
        "prompt": "Добавка к подтверждению, если человек прошёл короткую анкету по ссылке другого города. Название города стойки бот подставит сам.",
        "default": "Человек записан в другом городе — после одобрения он переедет в {city}.",
    },
    "onsite_remove_button_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "📝 Сканер: кнопка «Убрать» в списке ждущих",
        "prompt": "Кнопка у короткой анкеты в «Ждут на стойке» — убрать её (случайная, дубль, человек ушёл).",
        "default": "🗑 Убрать",
    },
    "onsite_remove_confirm_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "📝 Сканер: подтверждение «Убрать»",
        "prompt": "Вопрос перед удалением короткой анкеты. Подстановка <code>{name}</code> — имя человека.",
        "default": (
            "Убрать {name} из списка ждущих? Короткая анкета удалится — если человек всё же "
            "придёт, ему нужно будет заполнить её заново."
        ),
    },
    "onsite_remove_refused_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "📝 Сканер: убрать нельзя",
        "prompt": "Ответ, если короткую анкету убрать нельзя (по человеку уже есть решение или это обычная заявка).",
        "default": "Убрать нельзя — по человеку уже есть решение или это обычная заявка.",
    },
    "onsite_override_button_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "📝 Сканер: кнопка «вопреки отказу»",
        "prompt": "Кнопка на плашке отклонённой заявки — пропустить человека, отменив отказ менеджера.",
        "default": "⚠️ Пропустить вопреки отказу",
    },
    "onsite_override_confirm_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "📝 Сканер: подтверждение «вопреки отказу»",
        "prompt": "Вопрос перед пропуском вопреки отказу. Подстановка <code>{name}</code> — имя человека.",
        "default": (
            "Заявку {name} отклонил менеджер. Пропустить вопреки отказу и отметить вход? "
            "Отказ будет отменён, решение запишется на вас и попадёт в журнал."
        ),
    },
    # Город делегата уже есть в wrong_city_text. Пустое поле города значит общий текст.
    "onsite_wrong_city_text": {
        "type": "text", "group": "event", "label": "📝 Сканер: делегат другого города (стойка)",
        "prompt": "Ответ волонтёру, привязанному к городу, если заявка человека — на форум другого города. Название города делегата бот подставит сам.",
        "default": "Делегат другого города: {city} — отправьте на стойку своего города или к организаторам",
        "per_city": True,
    },
    "onsite_approved_scanner_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "📝 Сканер: одобрен на месте",
        "prompt": "Подпись на зелёной плашке сканера после одобрения у стойки.",
        "default": "Одобрен(а) на месте",
    },
    "onsite_link_error_text": {
        "per_city": True,
        "type": "text", "group": "event", "label": "📝 Сканер: ссылка анкеты не собралась",
        "prompt": "Ответ волонтёру, если ссылку короткой анкеты собрать не получилось.",
        "default": "Не получилось собрать ссылку — откройте сканер заново.",
    },
    "onsite_link_no_city_text": {
        "type": "text", "group": "event", "label": "📝 Сканер: для ссылки нужен город",
        "prompt": "Ответ волонтёру без привязки к городу, если город в сканере не выбран.",
        "default": "Выберите город вверху экрана — у каждого города своя ссылка.",
    },
    "onsite_off_text": {
        "type": "text", "group": "event", "label": "📝 Сканер: регистрация на месте выключена",
        "prompt": "Ответ волонтёру, если регистрация на месте для города выключена.",
        "default": (
            "Регистрация на месте выключена для этого города — включает менеджер в «🎪 Форум: функции»."
        ),
    },

    # ── Идея №20 бэклога чек-ина: бюро находок ────────────────────────────────────────────
    # per_city (тот же довод, что у остальных форумных тумблеров выше): регионы 03.10 и
    # Москва 30–31.10 живут в разных фазах, находки одного города не должны маячить в чате
    # другого (привязка чата делегатов тоже per_city — services/chat_tracking.py::CHAT_ID_KEY).
    # Мастер-тумблер дефолт "off" (D-36: новая функция не включается сама).
    "lost_found_enabled": {
        "type": "enum", "group": "toggles", "label": "🧳 Бюро находок",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    # group "apps" (НЕ "reg"): шаблон читает и правит волонтёр/менеджер, публикуется он в
    # ОБЩИЙ чат делегатов, а не персонально каждому — корпус машинного перевода
    # (services/i18n/i18n_sources.py::DELEGATE_GROUPS) намеренно его не подхватывает (владелец
    # 24.09: «с EN не нужен — пост в общий чат, пишем на русском»); редактор экрана — общий
    # текстовый (handlers/settings/admin_settings.py::_APPS_FIELD_ORDER). Плейсхолдер {where}
    # подставляется простой заменой (без перевода подставлять «после» нечего) —
    # html.escape ПЕРЕД подстановкой, пост уходит с parse_mode="HTML".
    "lost_found_post_text": {
        "type": "text", "group": "apps", "label": "🧳 Бюро находок: текст поста",
        "prompt": (
            "Сообщение в чат делегатов при публикации находки (фото прикладывается отдельно). "
            "Подстановка <code>{where}</code> — где нашли/куда подойти забрать, подставляется "
            "автоматически."
        ),
        "default": "🧳 Бюро находок\n\nНа площадке нашли вещь! Если это твоё — {where}.",
    },

    # Идея №29 бэклога чек-ина («Твой Юлид в цифрах»): картинка-итог делегату после форума —
    # тот же приём, что lost_found_enabled/forum_welcome_enabled выше (тумблер-only запись
    # реестра, свой экран — handlers/forum/admin_forum_stats_card.py::forumstats_cfg_screen,
    # статусная строка — хаб «🎪 Форум: функции»). Дефолт "off": рассылка идёт по ручному тапу
    # менеджера ПОСЛЕ форума, включать заранее нечего.
    "forum_stats_card_enabled": {
        "type": "enum", "group": "toggles", "label": "📊 Карточка «Мы в цифрах»",
        "options": ["on", "off"], "prompt": None, "default": "off",
        "per_city": True,
    },
    # Подпись к фото карточки — личное сообщение делегату, тот же довод, что city_move_
    # delegate_notice_text ниже (group "reg", корпус машинного перевода подхватывает сам, EN —
    # ручной перевод в services/i18n/i18n_form_manual.py::FORM_DEFAULT_EN). per_city — тот же
    # довод, что у соседних форумных текстов (checkin_qr_broadcast_text и т.д.): регионы и
    # Москва в разных фазах, подпись может отличаться. {name} — имя делегата, подставляется
    # ПОСЛЕ перевода (сами цифры карточки — на самой картинке, не в подписи).
    "forum_stats_card_caption_text": {
        "type": "text", "group": "reg", "label": "📊 Карточка «Мы в цифрах»: подпись",
        "prompt": (
            "Подпись к фото карточки-итога после форума. Подстановка <code>{name}</code> — "
            "имя делегата, <code>{event}</code> — название мероприятия; подставляются автоматически."
            " Поддерживается HTML: жирный и курсив из Telegram сохраняются. Не длиннее 1024 символов — это подпись к фото."
        ),
        "default": "🎉 {name}, {event} в цифрах — вот твой итог! Поделись с друзьями 🧡💙",
        "per_city": True,
    },
    # Фон карточки — photo-запись (D-10: медиа-ключи вне обычного резолвера, тест
    # test_no_per_city_key_is_photo_or_file_type запрещает per_city на type "photo"/"file").
    # НЕ per_city: одна картинка на все города, тот же довод, что program/speakers/venue
    # выше — загружается менеджером через общий флоу handlers/settings/admin_settings.py::PHOTO_FIELDS
    # (кнопка есть и на собственном экране карточки — settings_photo:forum_stats_card, тот же
    # генерический callback, второй копии хендлера не заводим). Без загруженного фона
    # services/forum/forum_stats_card.py рисует фон брендовым цветом (web_theme.PRESETS).
    "forum_stats_card": {
        "type": "photo", "group": "event", "label": "📊 Фон карточки «Мы в цифрах»",
        "prompt": (
            "Отправьте фон карточки-итога (вертикальное фото, лучше всего подойдёт 1080×1350) "
            "— без фона будет однотонный фон бренда."
        ),
        "default": None,
    },

    # Phase 33 (delegate-card admin actions): «🏙 Перевести в город» — сообщение делегату после
    # перевода (handlers/cities/admin_city_move.py, тумблер «🔔 Сообщить делегату» на экране
    # подтверждения, дефолт «да»). group "reg" — личное сообщение делегату, тот же довод, что у
    # forum_welcome_text выше (корпус машинного перевода подхватывает сам, EN — ручной перевод в
    # services/i18n/i18n_form_manual.py::FORM_DEFAULT_EN, тот же приём). НЕ per_city — текст не
    # зависит от того, ИЗ какого города переводят, город подставляется плейсхолдером.
    # {city} — city_label НОВОГО города, подставляется ПОСЛЕ перевода.
    "city_move_delegate_notice_text": {
        "type": "text", "group": "reg", "label": "🏙 Уведомление о переводе в другой город",
        "prompt": (
            "Сообщение делегату после того, как менеджер перевёл его в другой город (тумблер "
            "«🔔 Сообщить делегату» на экране перевода). Название нового города "
            "бот подставит сам."
        ),
        "default": (
            "Твоя заявка перенесена в другой город: {city}. Программа, чат и все материалы — "
            "теперь по новому городу."
        ),
    },
}


# ── Квик 260927: рейтинг чата делегатов — числа берутся из chat_score, второго источника нет ──
# Группа "chat" («💬 Чат делегатов», раздел «🔧 Управление»). Веса формулы — глобальные (одна
# калиброванная формула на все города); режим и суммы правил города — per_city, их правит экран
# «🏆 Рейтинг чата» (handlers/chat/admin_chat_rating.py). Дефолт режима — «формула»: при выкатке ни
# один город не меняет поведение; дефолты правил — пресет СПб (организатор, 27.09).
# Суммы и веса — type "text" + "format": "number" (дробь через запятую, 0 допустим): "int"-ветка
# `_parse_setting` превращает 0 в дефолт, а для весов 0 — осмысленное «не учитывать».
# Потребители (дашборд, экран бота) читают СЫРЫЕ значения через chat_score.weights_from_settings
# / rules_from_settings — те и разбирают «0» как 0 (в том числе у *_max, которые здесь "int").


def _chat_num(value) -> str:
    """Дефолт в подсказке — как менеджер его наберёт: «0,5», а не «0.5»."""
    return f"{value:g}".replace(".", ",")


def _chat_weight(name: str, label: str, what: str, **extra) -> dict:
    default = chat_score.WEIGHTS[name]
    entry = {
        "per_city": True,
        "type": "text", "format": "number", "group": "chat", "label": label,
        "prompt": f"{what}\n\nПо умолчанию {_chat_num(default)}.",
        "default": f"{default:g}",
    }
    entry.update(extra)
    return entry


def _chat_rule(name: str, label: str, what: str) -> dict:
    default = chat_score.RULES_DEFAULTS[name]
    is_int = name.endswith(("_chars", "_max"))
    entry = {
        "type": "int" if is_int else "text", "group": "chat", "label": label,
        "prompt": f"{what}\n\nПо умолчанию {_chat_num(default)}.",
        "default": default if is_int else f"{default:g}",
        "per_city": True,
    }
    if not is_int:
        entry["format"] = "number"
    return entry


_W = chat_score.SETTING_KEYS
_R = chat_score.RULE_SETTING_KEYS
SETTINGS_SCHEMA.update({
    _W["resonance_reply"]: _chat_weight(
        "resonance_reply", "💬 Балл за полученный ответ",
        "Сколько баллов получает автор сообщения за каждый ответ другого участника. Ответы "
        "делегатам от команды тоже засчитываются. Можно дробное: «1,5».",
    ),
    _W["resonance_reaction"]: _chat_weight(
        "resonance_reaction", "💬 Балл за полученную реакцию",
        "Сколько баллов получает автор сообщения за каждую реакцию на него. Можно дробное: "
        "«0,5».",
    ),
    _W["regularity_per_day"]: _chat_weight(
        "regularity_per_day", "💬 Балл за день, когда человек писал",
        "Сколько баллов даёт каждый день, в который человек написал хоть одно сообщение — "
        "награда за регулярность. Например «3»; 0 — не учитывать.",
    ),
    _W["giving_per_reaction"]: _chat_weight(
        "giving_per_reaction", "💬 Балл за поставленную реакцию",
        "Сколько баллов получает человек за каждую реакцию, которую он поставил другим. "
        "Например «0,25»; 0 — не учитывать.",
    ),
    _W["day_cap"]: _chat_weight(
        "day_cap", "💬 Потолок баллов за объём в день",
        "Больше этого за сообщения одного дня не начисляется — защита от флуда. Например "
        "«25».",
    ),
    _W["resonance_reply_cap"]: _chat_weight(
        "resonance_reply_cap", "💬 Сколько ответов на одно сообщение засчитывается",
        "Если на одно сообщение ответили больше раз, лишние ответы баллов не дают. Целое "
        "число, например «5».",
    ),
    _W["resonance_reaction_cap"]: _chat_weight(
        "resonance_reaction_cap", "💬 Сколько реакций на одно сообщение засчитывается",
        "Если на одно сообщение поставили больше реакций, лишние баллов не дают. Целое число, "
        "например «10».",
    ),
    _W["burst_log_base"]: _chat_weight(
        "burst_log_base", "💬 Сколько символов даёт +1 к бонусу за длину",
        "Чем длиннее реплика, тем больше балл, но с замедлением: каждые столько символов "
        "удваивают бонус за длину. Например «80», больше нуля.",
        number_min_exclusive=0,
    ),
    _W["burst_log_cap"]: _chat_weight(
        "burst_log_cap", "💬 Максимальный бонус за длину",
        "Сколько максимум баллов добавляет длина одной реплики — чтобы простыня текста не "
        "перевешивала живой разговор. Например «3».",
    ),
    _W["burst_media_score"]: _chat_weight(
        "burst_media_score", "💬 Балл за фото/видео/файл без текста",
        "Сколько стоит реплика, в которой только фото, видео или файл без подписи. Например "
        "«1».",
    ),
    _W["burst_sticker_score"]: _chat_weight(
        "burst_sticker_score", "💬 Балл за стикер или GIF",
        "Сколько стоит реплика только из стикеров или GIF. Например «0,5»; 0 — не "
        "учитывать.",
    ),
    chat_score.BURST_GAP_KEY: {
        "type": "int", "group": "chat",
        "label": "💬 Пауза, после которой начинается новая реплика",
        "prompt": (
            "Несколько сообщений подряд от одного человека считаются одной репликой, если "
            "между ними прошло меньше этого. В СЕКУНДАХ, например «120» — две "
            f"минуты.\n\nПо умолчанию {chat_score.DEFAULT_BURST_GAP}."
        ),
        "default": chat_score.DEFAULT_BURST_GAP,
        "per_city": True,
    },
    chat_score.RETENTION_KEY: {
        "type": "int", "group": "chat", "label": "💬 Сколько дней хранить историю чата",
        "prompt": (
            "Бот хранит о сообщениях чата только числа (кто, когда, длина — без текста). Записи "
            "старше этого срока удаляются, и «всё время» на дашборде означает «за эти дни». "
            f"В ДНЯХ, например «90».\n\nПо умолчанию {chat_score.DEFAULT_RETENTION_DAYS}."
        ),
        "default": chat_score.DEFAULT_RETENTION_DAYS,
    },
    chat_score.MODE_KEY: {
        "type": "enum", "group": "chat", "label": "🏆 Как считать рейтинг чата",
        "options": list(chat_score.MODES),
        "option_labels": {"formula": "📈 По формуле активности", "rules": "🪙 По правилам города"},
        "prompt": (
            "«По формуле активности» — общий балл за сообщения, ответы и реакции. «По "
            "правилам города» — баллы за комментарии под постами команды, приглашённых, "
            "упоминания в соцсетях и дни форума, суммы задаёт город. Переключается кнопками "
            "на экране «🏆 Рейтинг чата»."
        ),
        "default": chat_score.MODES[0],
        "per_city": True,
    },
    _R["post_min_chars"]: _chat_rule(
        "post_min_chars", "🪙 Пост команды — от скольких символов",
        "Какое сообщение команды считается «постом», за комментарий под которым делегат "
        "получает баллы. Число символов, например «200». 0 — любое сообщение "
        "команды.",
    ),
    _R["comment_points"]: _chat_rule(
        "comment_points", "🪙 Комментарий под постом команды",
        "Сколько баллов за ответ делегата на пост команды — не больше одного начисления за "
        "пост. Например «10», можно дробное: «2,5». 0 — правило "
        "выключено.",
    ),
    _R["valuable_min_chars"]: _chat_rule(
        "valuable_min_chars", "🪙 Ценный комментарий — от скольких символов",
        "С какой длины комментарий под постом считается ценным и стоит дороже. Число "
        "символов, например «500».",
    ),
    _R["valuable_points"]: _chat_rule(
        "valuable_points", "🪙 Ценный комментарий",
        "Сколько баллов за ценный комментарий — вместо обычного, не вдобавок. Например "
        "«20». 0 — правило выключено, длинный комментарий стоит как обычный.",
    ),
    _R["referral_points"]: _chat_rule(
        "referral_points", "🪙 Привёл друга (за каждого одобренного)",
        "Сколько баллов за каждого приглашённого по реферальной ссылке, чью заявку одобрили. "
        "Без ограничения по количеству. Например «5». 0 — правило выключено.",
    ),
    _R["social_points"]: _chat_rule(
        "social_points", "🪙 Упоминание в соцсетях (за одобренное задание)",
        "Сколько баллов за одобренную сдачу задания игры про соцсети. Какие задания "
        "считаются — отмечается галочками на экране «🏆 Рейтинг чата». Например "
        "«15». 0 — правило выключено.",
    ),
    _R["social_max"]: _chat_rule(
        "social_max", "🪙 Упоминаний засчитывается не больше",
        "Сколько одобренных упоминаний в соцсетях приносят баллы одному человеку, например "
        "«3». Чтобы выключить правило, поставьте 0 в «🪙 Упоминание в соцсетях».",
    ),
    _R["checkin_points"]: _chat_rule(
        "checkin_points", "🪙 Очное мероприятие форума (за день с отметкой входа)",
        "Сколько баллов за каждый день форума, когда делегата отметили на входе. Например "
        "«20». 0 — правило выключено.",
    ),
    _R["checkin_max"]: _chat_rule(
        "checkin_max", "🪙 Дней форума засчитывается не больше",
        "Сколько дней форума с отметкой входа приносят баллы одному человеку, например "
        "«2». Чтобы выключить правило, поставьте 0 в «🪙 Очное мероприятие форума».",
    ),
    chat_score.CURRENCY_KEY: {
        "type": "text", "group": "chat", "label": "🏷 Как называть баллы",
        "prompt": (
            "Как называть баллы в рейтинге, например «коины» или «лайки». Кириллицей — "
            "названия латиницей в текстах для людей не используем."
        ),
        "default": chat_score.DEFAULT_CURRENCY,
        "per_city": True,
    },
    chat_score.SOCIAL_TASKS_KEY: {
        "type": "list", "group": "chat", "label": "📋 Задания для «упоминаний в соцсетях»",
        "prompt": (
            "Выбирается галочками на экране «🏆 Рейтинг чата» → «📋 Задания для "
            "«упоминаний»» — по названиям заданий игры."
        ),
        "default": None,
        "per_city": True,
    },
    # Квик 260927: автоочистка служебных уведомлений в чатах делегатов (services/chat_cleanup.py,
    # экран «🧹 Служебные сообщения в чате»). Набор закрыт — "multi" с подписями вместо кодов;
    # `options_ref` строкой (ленивая загрузка, как у modcard_fields: services.chat_cleanup
    # импортирует этот модуль). Дефолт — пустой набор: после выкатки ничего не удаляется.
    "chat_cleanup_types": {
        "type": "multi", "group": "chat", "label": "🧹 Какие служебные сообщения удалять",
        "options_ref": "services.chat_cleanup:CLEANUP_TYPES",
        "empty_value": "—",
        "prompt": (
            "Отмеченные уведомления Telegram («вступил(а) в группу», «покинул(а) группу» и "
            "т.п.) бот удаляет в чатах делегатов городов. Чаты SOS и команды не трогаются. "
            "Нужно, чтобы бот был администратором чата с правом «Удаление сообщений». Ничего "
            "не отмечено — ничего не удаляется."
        ),
        "default": [],
    },
    # 13.10: разобранный «+N» гейм-менеджера бот убирает из чата (services/chat/chat_coins.py) —
    # подтверждение делегат получает в личку, общий чат не засоряется.
    "chat_coins_delete_command": {
        "type": "enum", "group": "chat", "label": "🪙 Убирать «+N» менеджера из чата",
        "options": ["on", "off"],
        "prompt": (
            "Гейм-менеджер начисляет баллы ответом «+5» на сообщение делегата. Включено — бот "
            "сразу убирает это «+5» из чата: делегат получает подтверждение в личку, остальные "
            "участники чата начисления не видят. Выключено — «+5» остаётся в чате, бот ставит на "
            "него 👌. Нужно, чтобы бот был администратором чата с правом «Удаление сообщений», "
            "иначе «+5» останется с 👌.\n\nПо умолчанию включено."
        ),
        "default": "on",
    },
    "chat_cleanup_delay_seconds": {
        "type": "int", "group": "chat", "label": "🧹 Удалять через (секунд)",
        "prompt": (
            "Через сколько секунд после появления удалять служебное уведомление. 0 — сразу. "
            "Например 60 — админы успеют увидеть уведомление.\n\nПо умолчанию 0."
        ),
        "default": 0,
    },
    # Квик 260927: еженедельный пост рейтинга в чат делегатов города (services/chat_rating_post.py,
    # экран «📣 Публикация рейтинга в чат» из «🏆 Рейтинг чата»). Всё per_city: у каждого города
    # свой чат, свой день и свои тексты. Тумблер по умолчанию выключен — выкатка ничего не шлёт.
    # Тексты — для группы, а не для одного делегата: язык получателя у поста в группу не
    # определён, поэтому группа "chat" вне DELEGATE_GROUPS и перевода не требует.
    "chat_rating_post_enabled": {
        "type": "enum", "group": "chat", "label": "📣 Публиковать рейтинг в чат",
        "options": ["on", "off"], "prompt": None, "default": "off", "per_city": True,
    },
    "chat_rating_post_weekday": {
        "type": "enum", "group": "chat", "label": "📣 В какой день публиковать рейтинг",
        "options": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        "option_labels": {
            "mon": "Пн", "tue": "Вт", "wed": "Ср", "thu": "Чт", "fri": "Пт", "sat": "Сб", "sun": "Вс",
        },
        "prompt": "День недели выбирается кнопками на экране «📣 Публикация рейтинга в чат».",
        "default": "mon", "per_city": True,
    },
    "chat_rating_post_time": {
        "type": "text", "group": "chat", "label": "📣 Во сколько публиковать рейтинг",
        "prompt": (
            "Во сколько бот публикует рейтинг в чат города. Формат ЧЧ:ММ, например 19:00. "
            "Время московское, как везде в боте."
        ),
        "default": "12:00", "format": "time", "per_city": True,
    },
    "chat_rating_post_top": {
        "type": "int", "group": "chat", "label": "📣 Сколько человек в посте",
        "prompt": "Сколько лучших участников показать в посте — от 1 до 30, например 10.",
        "default": 10, "per_city": True,
    },
    "chat_rating_post_cumulative": {
        "type": "enum", "group": "chat", "label": "📣 Добавлять рейтинг «с начала»",
        "options": ["on", "off"], "prompt": None, "default": "off", "per_city": True,
    },
    "chat_rating_post_title_rules": {
        "type": "text", "group": "chat", "label": "📣 Заголовок поста (правила города)",
        "prompt": (
            "Первая строка поста, когда рейтинг считается по правилам города. {week} — даты "
            "недели (например 21.09–27.09), {currency} — название баллов."
        ),
        "default": "🏆 Самые богатые участники недели {week}", "per_city": True,
    },
    "chat_rating_post_title_formula": {
        "type": "text", "group": "chat", "label": "📣 Заголовок поста (формула активности)",
        "prompt": (
            "Первая строка поста, когда рейтинг считается по формуле активности. {week} — даты "
            "недели (например 21.09–27.09)."
        ),
        "default": "🏆 Самые активные участники недели {week}", "per_city": True,
    },
    "chat_rating_post_total_title": {
        "type": "text", "group": "chat", "label": "📣 Заголовок рейтинга «с начала»",
        "prompt": (
            "Заголовок второй таблицы — итог с начала рейтинга по конец прошедшей недели. "
            "{week} — даты недели, {currency} — название баллов."
        ),
        "default": "📈 С начала рейтинга", "per_city": True,
    },
    "chat_rating_post_footer": {
        "type": "text", "group": "chat", "label": "📣 Подпись внизу поста",
        "prompt": (
            "Последняя строка поста, например призыв писать и комментировать. {week} и "
            "{currency} тоже работают."
        ),
        "default": "Рейтинг обновляется каждую неделю — пишите, комментируйте, участвуйте!",
        "per_city": True,
    },
})
del _W, _R

# Подписи, вынесенные из кода (команды кнопки «Меню», инфо-экраны, кнопки фоновых сообщений) —
# записи живут в своём модуле, здесь только вливаются в общий реестр.
from domain.settings.ui_text_fields import UI_TEXT_SCHEMA as _UI_TEXT_SCHEMA  # noqa: E402

SETTINGS_SCHEMA.update(_UI_TEXT_SCHEMA)
# Кнопки баланса, рейтинга волны, тексты экрана информации, подпись времени,
# фразы кнопок даты и места и подписи экрана контактов живут в UI_TEXT_SCHEMA
# и вливаются сюда тем же словарём. Флаг на них: тот модуль реестр не импортирует.
# Пустые экраны (contacts_empty_text и соседние) в этот цикл не входят.
for _ui_key in (
    "checkin_not_arrived_cant_button_text",
    "checkin_not_arrived_coming_button_text",
    "checkin_not_arrived_here_button_text",
    "regional_noshow_accept_button_text",
    "balance_history_button_text",
    "balance_top_button_text",
    "balance_back_button_text",
    "balance_history_prev_button_text",
    "balance_history_next_button_text",
    "wave_rating_button_text",
    "info_screen_title_text",
    "info_pending_text",
    "info_choose_text",
    "info_date_label_text",
    "info_place_label_text",
    "info_time_label_text",
    "info_date_lead_text",
    "info_date_pending_text",
    "info_venue_title_text",
    "info_address_label_text",
    "info_place_pending_text",
    "contacts_person_label_text",
    "contacts_groups_label_text",
):
    _UI_TEXT_SCHEMA[_ui_key]["per_city"] = True
del _ui_key
# Фразы и кнопки делегату из задач, оплаты, переноса, варианты анкеты — тот же приём.
from domain.settings.delegate_text_fields import DELEGATE_TEXT_SCHEMA as _DELEGATE_TEXT_SCHEMA  # noqa: E402

SETTINGS_SCHEMA.update(_DELEGATE_TEXT_SCHEMA)

# Группы game/amb из delegate_text_fields: модуль реестр не импортирует, флаг здесь.
# Мутируем ту же запись — тесты сверяют идентичность словаря.
for _del_meta in _DELEGATE_TEXT_SCHEMA.values():
    if _del_meta.get("group") in ("game", "amb") and _del_meta.get("per_city") is not True:
        _del_meta["per_city"] = True
del _del_meta

# ── Phase 25 (CITYQ-01): группа "reg_prompts" — тексты вопросов анкеты, переопределяемые по
# городу. Пары (step_key, setting_key) — байт-в-байт порядок `_prompt_steps()`
# (handlers/regform/admin_reg_config.py): первая — full_name (setting_key=None, вопрос без reg_q_*
# тумблера), дальше — одна пара на каждую тройку `reg_engine.REG_FLOW`, в её порядке.
# Литерал, а не импорт REG_FLOW: `reg_engine` импортирует ЭТОТ модуль (SETTINGS_SCHEMA),
# обратный импорт дал бы цикл.
REG_PROMPT_STEPS: tuple[tuple[str, str | None], ...] = (
    ("full_name", None),
    ("age", "reg_q_age"),
    ("birth_date", "reg_q_birth_date"),
    ("phone", "reg_q_phone"),
    ("alumni_status", "reg_q_alumni_status"),
    ("vk", "reg_q_vk"),
    ("city", "reg_q_city"),
    ("education_status", "reg_q_education"),
    ("course", "reg_q_course"),
    ("university", "reg_q_university"),
    ("study_field", "reg_q_study_field"),
    # Phase 28 (28-01, СкиллАп 5) — порядок байт-в-байт REG_FLOW.
    ("stack", "reg_q_stack"),
    ("experience", "reg_q_experience"),
    ("readiness", "reg_q_readiness"),
    ("goal", "reg_q_goal"),
    ("formats", "reg_q_formats"),
    ("expectations", "reg_q_expectations"),
    ("source", "reg_q_source"),
    # 64-03: порядок байт-в-байт REG_FLOW, сразу перед амбассадором.
    ("activity_org", "reg_q_activity_org"),
    ("activity_forums", "reg_q_activity_forums"),
    ("activity_count", "reg_q_activity_count"),
    ("activity_chat", "reg_q_activity_chat"),
    ("activity_break", "reg_q_activity_break"),
    ("ambassador", "reg_q_ambassador"),
    ("resume", "reg_q_resume"),
    ("resume_link", "reg_q_resume_link"),
    ("mini_projects", "reg_q_mini_projects"),
    ("mini_portfolio", "reg_q_mini_portfolio"),
    ("mini_direction", "reg_q_mini_direction"),
    ("case_optin", "reg_q_case_optin"),
    ("email", "reg_q_email"),
    ("local_committee", "reg_q_lc"),
    ("position", "reg_q_position"),
    ("specialty", "reg_q_specialty"),
    ("work_status", "reg_q_work"),
    ("work_sphere", "reg_q_work_sphere"),
    ("missing_skills", "reg_q_skills"),
    ("attendance_format", "reg_q_attendance"),
    ("informal_day", "reg_q_informal_day"),
    ("comments", "reg_q_comments"),
    ("department", "reg_q_department"),
    ("aiesec_role", "reg_q_aiesec_role"),
    ("needs_certificate", "reg_q_certificate"),
    ("english_level", "reg_q_english"),
    ("allergies", "reg_q_allergies"),
    ("food_pref", "reg_q_food"),
    ("arrival", "reg_q_arrival"),
    ("housing", "reg_q_housing"),
    ("bed_sharing", "reg_q_bed_sharing"),
    ("bed_partner", "reg_q_bed_partner"),
    ("transport", "reg_q_transport"),
    ("cc_shop", "reg_q_cc_shop"),
    ("exp_organizers", "reg_q_exp_organizers"),
    ("exp_content", "reg_q_exp_content"),
    ("volunteer", "reg_q_volunteer"),
    ("arrival_date", "reg_q_arrival_date"),
    ("payment_plan_date", "reg_q_payment_date"),
)

_FULL_NAME_PROMPT_LABEL = "🪪 Фамилия и Имя"

for _step_key, _setting_key in REG_PROMPT_STEPS:
    _human = REG_LABELS.get(_setting_key, _step_key) if _setting_key else _FULL_NAME_PROMPT_LABEL
    SETTINGS_SCHEMA[f"reg_prompt_{_step_key}"] = {
        "type": "text", "group": "reg_prompts",
        "label": f"✏️ Текст: {_human}",
        "prompt": "Свой текст этого вопроса анкеты. «-» — вернуть стандартный.",
        "default": None, "per_city": True,
    }
del _step_key, _setting_key, _human

# Одно сообщество на процесс. Выключатель — кнопки «Включено»/«Выключено», не ввод кода.
# Ключ доступа на экран и в журнал не возвращается (sensitive).
SETTINGS_SCHEMA.update({
    "vk_enabled": {
        "type": "enum", "group": "vk", "label": "Отвечать во ВКонтакте",
        "options": ["on", "off"], "pile": "work", "default": "off",
        "prompt": (
            "Включено — бот сообщества отвечает делегатам без Telegram. "
            "Выключено — во ВКонтакте молчит."
        ),
    },
    "vk_community_token": {
        "type": "text", "group": "vk", "label": "Ключ сообщества",
        "default": "", "sensitive": True, "pile": "service",
        "prompt": (
            "Ключ доступа сообщества. В ВК: Управление → Работа с API → "
            "Ключи доступа → Создать ключ и галочки «Сообщения сообщества» "
            "и «Управление сообществом». "
            "Пришлите новый ключ сообщением. «-» стирает сохранённый."
        ),
    },
    "vk_community_id": {
        "type": "text", "group": "vk", "label": "Номер сообщества",
        "default": "", "pile": "service",
        "prompt": "Число из адреса страницы сообщества, например 123456789. «-» стирает номер.",
    },
})


def sensitive_display(raw) -> str:
    """Как показать секрет: целиком его нет ни на экране, ни в ответе сайта."""
    return "Установлен: да" if raw else "Не задан"


def client_omits_secret(key: str, _presented=None) -> bool:
    """Сайт секрет не держит. Сверять «пока вы правили, значение сменилось» не с чем
    и отдавать сохранённый ключ в ответ нельзя, что бы ни прислал клиент."""
    base = key.split("__city__")[0]
    return bool((SETTINGS_SCHEMA.get(base) or {}).get("sensitive"))


# Quick 260822: человеческие подписи режимов game_submit_notify_mode (CLAUDE.md: коды
# capability/enum менеджеру не показываем). Ключи = options выше.
GAME_SUBMIT_NOTIFY_MODE_LABELS = {
    "each": "Каждую сдачу отдельно",
    "digest": "Пачкой (дайджест)",
}

# Квик 260916: то же самое для заявок (services/reg_digest.py). Ключи = options выше.
REG_SUBMIT_NOTIFY_MODE_LABELS = {
    "each": "По одной",
    "digest": "Одной сводкой, когда стихнет",
}


def _parse_setting(key, raw):
    """Pure sync parse dispatch (D-03/D-08) — no DB, no async, the unit-test surface.

    Looks up `SETTINGS_SCHEMA[key]` for `type`/`default` and dispatches by type. If `key`
    is not (yet) registered, returns `raw` unchanged — fail-soft, so coexistence with
    unmigrated keys (still read via raw `get_setting` elsewhere) holds during the
    incremental migration.
    """
    entry = SETTINGS_SCHEMA.get(key)
    if entry is None:
        return raw

    # Optional per-entry override (D-03) — rare exception, not the rule.
    override = entry.get("parse")
    if override is not None:
        return override(raw)

    entry_type = entry["type"]
    default = entry.get("default")

    if entry_type == "text":
        # text default is None; the render layer's own truthiness check handles empty
        # display — only a genuinely missing (None) raw falls back to default.
        return raw if raw is not None else default

    if entry_type == "enum":
        # CRITICAL byte-for-byte contract (D-15): falsy -> default. Both None AND
        # empty-string resolve to default — this matches the live `get_setting(k) or
        # "<default>"` idiom every feature-switch consumer relies on. Do NOT use
        # `is not None` here — it would diverge from the live idiom on empty-string.
        return raw if raw else default

    if entry_type in ("photo", "file"):
        # Passthrough raw file_id (D-10); None falls back to default (None).
        return raw if raw is not None else default

    if entry_type == "int":
        # Lifted verbatim from services/scheduler.py::_int_or_default /
        # services/comms/reminders.py::_reminder_interval — positive int or default;
        # None/empty/garbage/<=0 -> default.
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return default
        # `allow_zero` — ключи, у которых 0 значит «ничего» (квота слотов), а не «по умолчанию».
        if value == 0 and entry.get("allow_zero"):
            return 0
        return value if value > 0 else default

    if entry_type == "date":
        # Lifted verbatim from services/scheduler.py::_parse_schedule_dt — admin datetime
        # 'ДД.ММ.ГГГГ ЧЧ:ММ'; bad input -> default (None for unset date entries).
        try:
            return datetime.strptime(raw.strip(), "%d.%m.%Y %H:%M")
        except (TypeError, ValueError, AttributeError):
            return default

    if entry_type == "date_only":
        # Phase 31 (31-03, D-30): дата БЕЗ времени — 'ДД.ММ.ГГГГ'. Отдельный от "date" тип,
        # а не переиспользование его с обрезкой времени: у `payment_deadline` (единственный
        # сегодняшний потребитель "date") время суток осмысленно — по нему планировщик ставит
        # напоминания в сроки из payment_reminder_first_days / payment_reminder_second_days; у даты начала форума времени нет и не
        # будет — подсказка менеджеру обязана совпадать с тем, что реально принимается
        # (CLAUDE.md: пример формата в подсказке — часть контракта с человеком). Если бы этот
        # тип разбирал "%d.%m.%Y %H:%M", менеджер, введя ровно то, что просит подсказка
        # ("15.10.2026"), получил бы молчаливый сброс в default — найденный исследованием
        # баг (T-31-03-01), а не гипотеза.
        try:
            return datetime.strptime(raw.strip(), "%d.%m.%Y")
        except (TypeError, ValueError, AttributeError):
            return default

    if entry_type in ("list", "multi"):
        # Quick 260906-6xe: `multi` — a `list` whose value set is CLOSED (checkbox UI +
        # server-side label<->code mapping in `multi_options`/`multi_labels`/`multi_codes`
        # below); storage/read shape is byte-identical to `list`, so this branch is shared
        # and unchanged — the bot's own screen keeps reading `modcard_fields` exactly as
        # before this migration.
        # Phase 8 (ROLE-02): a registry `default` may itself be a non-empty list literal
        # (role_caps_* — see D-09), unlike every pre-phase-8 "list" entry (which used
        # `default: None`). Real DB reads never hand this branch anything but str|None
        # (bot_settings.value is TEXT), so this only fires for an already-a-list `raw` --
        # pass it through unchanged instead of crashing on `.splitlines()`.
        if isinstance(raw, list):
            return raw
        # Lifted verbatim from handlers/registration.py::_get_options (splitlines/strip),
        # extended to also accept the `;` inline separator already used elsewhere in the
        # project for the Telegram "Enter = send" mobile trap.
        if raw:
            items = [
                segment.strip()
                for line in raw.splitlines()
                for segment in line.split(";")
                if segment.strip()
            ]
            if items:
                return items
        return list(default) if default else []

    if entry_type == "toggle":
        # Lifted verbatim from handlers/admin.py::_is_question_on (the reg_q question
        # idiom, admin.py:2095-2097) — returns bool.
        return (raw == "on") if raw is not None else (default == "on")

    # Unknown type in the registry itself — fail-soft rather than raise.
    return raw


def _multi_options_map(key: str) -> dict[str, str]:
    """Ленивая (внутри функции — на уровне модуля цикл, см. комментарий у `modcard_fields`)
    загрузка карты код->подпись для записи типа `multi` по мете `options_ref`
    (`"module:ATTR"`). Не `multi` / нет `options_ref` / модуль без атрибута -> пустая карта
    (fail-soft, как остальной реестр)."""
    entry = SETTINGS_SCHEMA.get(key)
    if entry is None or entry.get("type") != "multi":
        return {}
    ref = entry.get("options_ref")
    if not ref or ":" not in ref:
        return {}
    module_name, attr_name = ref.split(":", 1)
    import importlib

    try:
        module = importlib.import_module(module_name)
        mapping = getattr(module, attr_name)
    except (ImportError, AttributeError):
        return {}
    return dict(mapping)


def multi_options(key: str) -> list[tuple[str, str]]:
    """Закрытый набор `(код, подпись)` записи `multi`, в порядке карты `options_ref`.

    ЕДИНСТВЕННЫЙ маппинг код<->подпись в проекте для типа `multi` (как у `theme_css_vars`
    — второго места быть не должно): в JSON веб-API уезжают ПОДПИСИ, в БД ложатся КОДЫ,
    перевод — только через эту функцию и `multi_labels`/`multi_codes` ниже. Подписи
    статичны (читаются из модульной константы, не из БД), поэтому маппинг не может
    разъехаться между отрисовкой и сохранением.
    """
    return list(_multi_options_map(key).items())


def multi_labels(key: str, codes: list[str]) -> list[str]:
    """Коды -> подписи, в порядке набора (`multi_options`); неизвестный код молча
    отбрасывается (тот же fail-soft приём, что `moderation_card.enabled_steps`)."""
    mapping = _multi_options_map(key)
    chosen = set(codes or [])
    return [label for code, label in mapping.items() if code in chosen]


def multi_codes(key: str, labels: list[str]) -> tuple[list[str] | None, str | None]:
    """Подписи -> коды, в порядке набора (`multi_options`). Успех -> `(коды, None)`.
    Первая подпись вне закрытого набора -> `(None, эта_подпись)` — вызывающий
    (`settings_validation`) сам решает, как её показать в тексте отказа."""
    mapping = _multi_options_map(key)
    label_to_code = {label: code for code, label in mapping.items()}
    wanted = set(labels or [])
    for label in labels or []:
        if label not in label_to_code:
            return None, label
    chosen = {label_to_code[label] for label in wanted}
    return [code for code in mapping if code in chosen], None


# UAT 07.09 (T-d6t): «__city__» — то же разделение композитного ключа `{base}__city__{code}`,
# что `settings_ops.base_setting_key`/`cities.PER_CITY_SEP` (значение то же — "__city__").
# Не импортируем ни один из этих модулей: `domain/cities.py` сама импортирует `settings_schema`
# (D-01, докстринг модуля) — импорт назад завёл бы цикл. Литерал здесь единственный дубль,
# сознательно вместо цикла импортов.
_PER_CITY_SEP = "__city__"


def option_labels(key: str) -> dict[str, str]:
    """Карта код -> человеческая подпись для enum-ключа (пусто, если у ключа нет
    `option_labels` в реестре или он не enum). Композитный per-city ключ
    (`{base}__city__{code}`) нормализуется к базовому — те же подписи, что у общего ключа."""
    base = key.split(_PER_CITY_SEP)[0]
    entry = SETTINGS_SCHEMA.get(base)
    if entry is None or entry.get("type") != "enum":
        return {}
    return dict(entry.get("option_labels") or {})


def option_label(key: str, code: str) -> str:
    """Подпись одного кода enum-ключа; неизвестный код или ключ без `option_labels` -> сам
    код (fail-soft, тот же приём, что `multi_labels`)."""
    return option_labels(key).get(code, code)


async def get_setting_typed(key: str, city_code: str | None = None):
    """Thin async accessor (D-05) — raw read via the existing `get_setting` (database.db,
    unchanged, D-07) then dispatch through the pure `_parse_setting`. Does not duplicate
    raw I/O; calls `get_setting` exactly once.

    `default_free` у записи реестра — заводской текст под бесплатное участие: берётся вместо
    `default`, только если своего значения менеджера нет ВОВСЕ (строки в `bot_settings` нет) и
    модуль оплаты выключен. `city_code` — город, который вызывающий уже знает: тогда тумблер
    `payment_enabled` читается для него. Делегата у функции нет, без города остаётся общий
    тумблер (Москву не подставляем). Сохранённое значение, даже пустое, всегда сильнее обоих
    наборов."""
    raw = await get_setting(key)
    if raw is None:
        free = (SETTINGS_SCHEMA.get(key) or {}).get("default_free")
        if free is not None and await _payment_enabled_for_free_text(city_code) != "on":
            return free
    from domain.settings.template_guard import substitution_fault

    if substitution_fault(key, raw):
        return (SETTINGS_SCHEMA.get(key) or {}).get("default")
    return _parse_setting(key, raw)


async def _payment_enabled_for_free_text(city_code: str | None):
    """Тумблер оплаты для выбора `default_free`. Пустой город — общий ключ, не Москва."""
    if not city_code:
        return await get_setting_typed("payment_enabled")
    from domain.cities import get_setting_typed_for_city

    return await get_setting_typed_for_city("payment_enabled", city_code)


# Куча ключа на экране одной фичи. Поле `pile` / `rare` в записи — как соседние
# необязательные поля (`per_city`). Нет поля — куча выводится из типа и подписи.
PILE_WORK = "work"
PILE_DELEGATE = "delegate"
PILE_SERVICE = "service"
PILES = (PILE_WORK, PILE_DELEGATE, PILE_SERVICE)
PILE_LABELS = {
    PILE_WORK: "Как работает",
    PILE_DELEGATE: "Что видит делегат",
    PILE_SERVICE: "Служебное",
}
RARE_LABEL = "Редкое"
EMPTY_PILE_TEXT = "Пока пусто."

# Выключатель фичи, если он один на весь экран. Нет ключа — отдельного рубильника нет.
FEATURE_SWITCH = {
    "reg": "registration_mode",
    "pay": "payment_enabled",
    "party": "party_enabled",
    "consent": "consent_enabled",
    "chat": "chat_tracking_enabled",
    "vk": "vk_enabled",
}

_WIRING_MARKERS = ("_token", "_secret", "spreadsheet_id", "sheet_id", "_chat_id")


def setting_pile(key: str) -> str:
    """Куда класть ключ: как работает, что видит делегат, служебное."""
    base = key.split(_PER_CITY_SEP)[0]
    meta = SETTINGS_SCHEMA.get(base) or {}
    explicit = meta.get("pile")
    if explicit in PILE_LABELS:
        return explicit
    typ = meta.get("type") or ""
    if typ in ("photo", "file"):
        return PILE_SERVICE
    if any(marker in base for marker in _WIRING_MARKERS):
        return PILE_SERVICE
    if meta.get("group") == "sheets":
        return PILE_SERVICE
    if typ in ("toggle", "enum", "int", "date", "date_only", "list", "multi"):
        return PILE_WORK
    return PILE_DELEGATE


def setting_rare(key: str) -> bool:
    """Редкое свёрнуто: явный флаг или текст ошибки, который не нужен каждую ночь."""
    base = key.split(_PER_CITY_SEP)[0]
    meta = SETTINGS_SCHEMA.get(base) or {}
    if "rare" in meta:
        return bool(meta["rare"])
    label = str(meta.get("label") or "").lower()
    return "ошибк" in label


def is_wiring_key(key: str) -> bool:
    """Служебная связка (токен, id чата, таблица). Пустая связка — фича не подключена."""
    base = key.split(_PER_CITY_SEP)[0]
    if setting_pile(base) != PILE_SERVICE:
        return False
    return any(marker in base for marker in _WIRING_MARKERS)


def arrange_feature_keys(keys: list[str]) -> dict:
    """Три кучи и свёрнутое редкое. Порядок внутри кучи — порядок ключей на входе."""
    piles = {pile: [] for pile in PILES}
    rare: list[str] = []
    for key in keys:
        if setting_rare(key):
            rare.append(key)
            continue
        piles[setting_pile(key)].append(key)
    return {
        "piles": [
            {"token": pile, "label": PILE_LABELS[pile], "keys": piles[pile]}
            for pile in PILES
        ],
        "rare_keys": rare,
    }


def feature_status_lines(connected: bool, enabled: str, missing: list[str]) -> list[str]:
    """Строки шапки экрана. «Наполовину» здесь нет — только да/нет и пустые тексты."""
    import html as html_module

    lines = [
        f"Подключено: {'да' if connected else 'нет'}",
        f"Включено: {html_module.escape(str(enabled))}",
    ]
    if missing:
        shown = [html_module.escape(item) for item in missing[:5]]
        tail = f" и ещё {len(missing) - len(shown)}" if len(missing) > len(shown) else ""
        lines.append("Не настроено: " + ", ".join(shown) + tail)
    return lines


def switch_phrase(key: str | None, raw) -> str:
    """Человеческое «включено». Код значения наружу не отдаём."""
    if not key:
        return "да"
    meta = SETTINGS_SCHEMA.get(key) or {}
    if meta.get("type") == "toggle":
        if raw in (None, ""):
            raw = meta.get("default")
        return "да" if raw in (True, "on") else "нет"
    if meta.get("type") == "enum":
        code = str(raw) if raw not in (None, "") else str(meta.get("default") or "")
        label = option_label(key, code)
        if not label or label == code:
            return "нет" if code in ("off", "false", "0") else "да"
        return label
    return "да"
