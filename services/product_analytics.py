"""Контракт и журнал действий двух ролей.

Сбор выключен, пока его явно не включили. Псевдоним — HMAC серверного ключа.
Сырой идентификатор не пишется ни в событие, ни в таблицу связей.
Постановка в очередь не ждёт базу: сбой, переполнение и выключение
не возвращаются в продуктовую операцию.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import queue
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from config import config
from domain.cities import city_codes
from services.infra.timeutil import MOSCOW_TZ
from services.registration.reg_flow_emit import ACTIVITY_STEPS

logger = logging.getLogger(__name__)

MOSCOW = MOSCOW_TZ
METHOD_VERSION = "pa66.1"
RETENTION_DAYS = 90
MAPPING_RETENTION_DAYS = 90
DEFAULT_ENABLED = False
_TRUE = {"1", "true", "yes", "on"}

ALLOWED_FIELDS = frozenset({
    "role",
    "channel",
    "entry_type",
    "screen",
    "button",
    "step",
    "goal",
    "outcome",
    "ui_version",
    "method_version",
    "event_code",
    "city",
    "season",
    "occurred_at",
    "received_at",
    "event_id",
    "session_id",
    "flow_id",
    "actor_alias",
})

PARTICIPANT_GOALS = frozenset({
    "registration",
    "receipt",
    "program_open",
    "chat_join",
    "task_submit",
    "checkin",
    "shop",
    "reward",
})
ORGANIZER_GOALS = frozenset({
    "participant_search",
    "application_view",
    "application_decision",
    "payment",
    "broadcast",
    "setting_change",
    "setting_save",
    "task_create",
    "task_assign",
    "export",
})
GOAL_WINDOWS = {
    **{goal: timedelta(days=7) for goal in PARTICIPANT_GOALS},
    **{goal: timedelta(minutes=30) for goal in ORGANIZER_GOALS},
}

ROLES = frozenset({"participant", "organizer"})
CHANNELS = frozenset({"telegram", "miniapp", "vk"})
ENTRY_TYPES = frozenset({
    "command",
    "button",
    "text_menu",
    "accepted_step",
    "app_open",
    "render",
    "membership",
    "server_result",
    "message_delivery",
    "request_repeat",
    "hidden_screen",
    "browser",
    "cookie",
    "preview",
    "background",
    "button_shown",
})
OUTCOMES = frozenset({
    "started",
    "stepped",
    "succeeded",
    "failed",
    "cancelled",
    "expired",
    "unknown",
    "opened",
    "rendered",
    "already_processed",
    "denied",
})
STEP_CODES = frozenset({
    *ACTIVITY_STEPS,
    "start",
    "confirm",
    "program_menu",
    "render",
    "open",
    "cancel",
    "fail",
    "submit",
    "membership",
    "save",
    "search",
    "decision",
    "export",
})
_ACTION_ENTRIES = frozenset({
    "command", "button", "text_menu", "accepted_step", "membership",
})
_VISIT_ONLY_ENTRIES = frozenset({
    "render", "app_open", "message_delivery", "request_repeat", "hidden_screen",
    "background", "preview", "browser", "cookie", "button_shown",
})
_NULL_GOAL_ENTRIES = frozenset({
    "app_open", "button", "text_menu", "render", "button_shown", "command", "cookie",
})
_EXTERNAL_ENTRIES = frozenset({"server_result", "message_delivery"})
_VISIT_ONLY_OUTCOMES = frozenset({
    "opened", "rendered", "failed", "denied", "already_processed",
})
_IGNORED_KINDS = frozenset({
    "vk", "browser", "cookie", "delivery", "repeat_request", "hidden", "render",
})

_EVENT_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{7,63}$")
_ALIAS = re.compile(r"^[0-9a-f]{64}$")
_CODE = re.compile(r"^[a-z0-9_-]{1,32}$")
# Доверенное имя сезона из bot_settings целиком. Апостроф, пробел, точка, дефис
# и подчёркивание только между буквами или цифрами. Ссылка и контакт не проходят.
# Чужие знаки не вырезаются — строка отклоняется. Тот же шаблон читает Mini App.
_SEASON = re.compile(
    r"^(?!.*(?://|www\.|(?:https?|ftp):|@|\bt\.me\b|\btelegram\.me\b|\bvk\.com\b|\bwa\.me\b|\d{10,}))"
    r"(?=.{1,64}$)[0-9A-Za-z\u0400-\u04FF]+(?:[ .'\u2019_-][0-9A-Za-z\u0400-\u04FF]+)*$",
    re.IGNORECASE,
)
# Короткий отказ, если файл журнала занят только чтением. Вклад в бюджет 20 мс.
_SCOPE_LOCK_S = 0.008
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DIGITS = re.compile(r"^\d+$")
_UI = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_URLISH = re.compile(r"://|www\.|(?:https?|ftp):", re.IGNORECASE)


class ContractError(ValueError):
    """Событие не входит в разрешённый контракт."""


@dataclass(frozen=True)
class SourcePoint:
    role: str
    goal: str
    channel: str
    kind: str
    path: str
    symbol: str
    available: bool
    counts_as_action: bool
    screen: str | None = None
    button: str | None = None
    counts_for_subject_channel: bool = True
    note: str = ""


@dataclass(frozen=True)
class Completeness:
    window_start: date
    window_end: date
    complete: bool
    reasons: tuple[str, ...]
    method_version: str
    loss_count: int
    purged_before: str | None


@dataclass(frozen=True)
class AudienceReport:
    base: int
    reach: tuple[int, int]
    action_of_base: tuple[int, int]
    action_of_openers: tuple[int, int]
    chat_only: int
    app_only: int
    both: int
    open_without_action: int
    returns: tuple[int, int]
    return_immature: int
    active_1: int
    active_7: int
    active_30: int
    window_1: tuple[date, date]
    window_7: tuple[date, date]
    window_30: tuple[date, date]
    repeat_opens: int
    new_opens: int
    lost_opens: int
    method_version: str
    ui_versions: tuple[str, ...]
    completeness: Completeness


@dataclass(frozen=True)
class GoalReport:
    starts: int
    successes: int
    conversion: tuple[int, int]
    opened: int
    cancelled: int
    expired: int
    late: int
    unknown: int
    attempts: tuple[dict, ...]
    method_version: str


@dataclass
class RetentionResult:
    events_deleted: int
    links_deleted: int
    purged_before: str | None


def _point(**kwargs) -> SourcePoint:
    return SourcePoint(**kwargs)


# Точки сверены с деревом ee57e959. Недоступный результат остаётся в каталоге.
SOURCE_MATRIX = (
    _point(role="participant", goal="registration", channel="telegram", kind="button",
           path="handlers/registration.py", symbol="cmd_start", available=True,
           counts_as_action=True, note="Команда начинает попытку"),
    _point(role="participant", goal="registration", channel="miniapp", kind="screen",
           path="miniapp/routers/form.py", symbol="draft_get", available=True,
           counts_as_action=False, screen="form", note="GET черновика не действие"),
    _point(role="participant", goal="registration", channel="miniapp", kind="result",
           path="services/registration/reg_finalize.py", symbol="finalize_data", available=True,
           counts_as_action=False, note="Заявка сохранена. Повтор очереди не увеличивает итог"),
    _point(role="participant", goal="registration", channel="vk", kind="result",
           path="handlers/vk/vk_registration.py", symbol="start_vk_registration", available=True,
           counts_as_action=True, note="Отдельная ветка VK, вне базы Telegram"),
    _point(role="participant", goal="registration", channel="vk", kind="button",
           path="handlers/vk/telegram_link.py", symbol="link_vk_command", available=True,
           counts_as_action=False, note="Общий псевдоним только после подтверждённой связки"),
    _point(role="participant", goal="registration", channel="vk", kind="screen",
           path="handlers/vk/vk_bot.py", symbol="handle_vk_message", available=True,
           counts_as_action=False, note="Текст сообщения не копируется"),
    _point(role="participant", goal="receipt", channel="telegram", kind="button",
           path="handlers/payment.py", symbol="process_receipt_document", available=True,
           counts_as_action=True, note="Файл чека. Отказ файла — отдельный исход"),
    _point(role="participant", goal="receipt", channel="telegram", kind="result",
           path="handlers/payment.py", symbol="_finalize_receipt", available=True,
           counts_as_action=False, note="Чек принят системой, это не решение менеджера"),
    _point(role="participant", goal="receipt", channel="vk", kind="result",
           path="", symbol="", available=False, counts_as_action=False,
           note="Файл VK-оплаты отсутствует"),
    _point(role="participant", goal="program_open", channel="telegram", kind="button",
           path="handlers/forum/program.py", symbol="pds_day_open", available=True,
           counts_as_action=True, screen="program", button="program_day",
           note="Явное нажатие — содержательное действие"),
    _point(role="participant", goal="program_open", channel="miniapp", kind="screen",
           path="miniapp/routers/program.py", symbol="program_screen", available=True,
           counts_as_action=False, screen="program",
           note="GET/render — посещение, не действие"),
    _point(role="participant", goal="program_open", channel="telegram", kind="result",
           path="handlers/forum/program.py", symbol="send_program_schedule_text", available=True,
           counts_as_action=False, note="В чате известна отправка, чтение не доказано"),
    _point(role="participant", goal="chat_join", channel="telegram", kind="result",
           path="handlers/chat/group_chat.py", symbol="on_chat_member_changed", available=True,
           counts_as_action=True, note="Два вида обновления членства дедуплицируются"),
    _point(role="participant", goal="chat_join", channel="telegram", kind="result",
           path="handlers/chat/group_chat.py", symbol="on_new_chat_members", available=True,
           counts_as_action=True, note="Тот же проход, не вторая цель. Текст группы не собирается"),
    _point(role="participant", goal="task_submit", channel="telegram", kind="button",
           path="handlers/user_actions.py", symbol="mytask_submit_start", available=True,
           counts_as_action=True),
    _point(role="participant", goal="task_submit", channel="miniapp", kind="screen",
           path="miniapp/routers/tasks.py", symbol="tasks_list", available=True,
           counts_as_action=False, screen="tasks", note="Просмотр списка не завершает задание"),
    _point(role="participant", goal="task_submit", channel="miniapp", kind="result",
           path="miniapp/routers/submissions.py", symbol="create_submission_route", available=True,
           counts_as_action=False, note="Принята сдача. Одобрение — отдельный исход"),
    _point(role="participant", goal="task_submit", channel="telegram", kind="result",
           path="handlers/user_actions.py", symbol="finalize_game_submission", available=True,
           counts_as_action=False),
    _point(role="participant", goal="checkin", channel="miniapp", kind="result",
           path="miniapp/routers/checkin.py", symbol="checkin_scan", available=True,
           counts_as_action=False, note="Повторное сканирование не добавляет проход"),
    _point(role="participant", goal="checkin", channel="telegram", kind="button",
           path="handlers/forum/admin_checkin.py", symbol="checkin_test_start", available=True,
           counts_as_action=False, note="Тестовый QR не проход участника"),
    _point(role="organizer", goal="checkin", channel="miniapp", kind="result",
           path="miniapp/routers/checkin_shop.py", symbol="scan", available=True,
           counts_as_action=False, counts_for_subject_channel=False,
           note="Скан сотрудника не активность участника в приложении"),
    _point(role="participant", goal="shop", channel="telegram", kind="button",
           path="handlers/game/shop_delegate.py", symbol="shop_button", available=True,
           counts_as_action=True),
    _point(role="participant", goal="shop", channel="miniapp", kind="result",
           path="miniapp/routers/shop.py", symbol="reserve", available=True,
           counts_as_action=False, note="Резерв не подтверждённая выдача"),
    _point(role="participant", goal="reward", channel="telegram", kind="button",
           path="handlers/game/shop_delegate.py", symbol="shop_take_go", available=True,
           counts_as_action=True),
    _point(role="participant", goal="reward", channel="telegram", kind="result",
           path="database/shop_db.py", symbol="issue_reservation", available=True,
           counts_as_action=False, note="Подтверждённая выдача. Без неё получение не приписывается"),
    _point(role="organizer", goal="participant_search", channel="telegram", kind="button",
           path="handlers/settings/admin_lookup.py", symbol="admin_lookup", available=True,
           counts_as_action=True),
    _point(role="organizer", goal="participant_search", channel="telegram", kind="result",
           path="handlers/settings/admin_lookup.py", symbol="admin_lookup_search_pick", available=True,
           counts_as_action=False, note="Открыта карточка из результатов. Пустая выдача не успех"),
    _point(role="organizer", goal="application_view", channel="telegram", kind="result",
           path="handlers/applications/admin_moderation.py", symbol="appr_full", available=True,
           counts_as_action=True, note="Просмотр карточки не решение"),
    _point(role="organizer", goal="application_decision", channel="telegram", kind="button",
           path="handlers/applications/admin_moderation.py", symbol="appr_approve", available=True,
           counts_as_action=True),
    _point(role="organizer", goal="application_decision", channel="telegram", kind="result",
           path="services/applications/applications.py", symbol="record_decision", available=True,
           counts_as_action=False, note="Решение записано. «Уже обработано» — отдельный исход"),
    _point(role="organizer", goal="application_decision", channel="miniapp", kind="result",
           path="miniapp/routers/applications.py", symbol="applications_approve", available=True,
           counts_as_action=False),
    _point(role="organizer", goal="payment", channel="telegram", kind="result",
           path="handlers/applications/admin_moderation.py", symbol="rcpt_confirm", available=True,
           counts_as_action=True, note="Подтверждена смена статуса"),
    _point(role="organizer", goal="payment", channel="telegram", kind="button",
           path="handlers/applications/admin_moderation.py", symbol="rcpt_skip", available=True,
           counts_as_action=False, note="Пропуск карточки не успех"),
    _point(role="organizer", goal="broadcast", channel="telegram", kind="screen",
           path="handlers/comms/admin_broadcasts.py", symbol="_collect_album_and_preview",
           available=True, counts_as_action=False, note="Предпросмотр не рассылка"),
    _point(role="organizer", goal="broadcast", channel="telegram", kind="result",
           path="services/comms/broadcast_run.py", symbol="run_broadcast", available=True,
           counts_as_action=False, note="Завершение, частичная доставка, остановка и ошибка различны"),
    _point(role="organizer", goal="setting_change", channel="telegram", kind="button",
           path="handlers/settings/admin_settings.py", symbol="show_admin_settings", available=True,
           counts_as_action=True, note="Вход через меню"),
    _point(role="organizer", goal="setting_change", channel="telegram", kind="button",
           path="handlers/settings/admin_settings_search.py", symbol="find", available=True,
           counts_as_action=True, note="Вход через поиск. Текст запроса не хранится"),
    _point(role="organizer", goal="setting_change", channel="miniapp", kind="screen",
           path="miniapp/routers/settings.py", symbol="settings_list", available=True,
           counts_as_action=False, screen="settings"),
    _point(role="organizer", goal="setting_change", channel="miniapp", kind="result",
           path="miniapp/routers/settings.py", symbol="settings_set", available=True,
           counts_as_action=False, note="Старое и новое значения в аналитику не пишутся"),
    _point(role="organizer", goal="setting_save", channel="telegram", kind="result",
           path="services/settings/audit.py", symbol="write_setting_logged", available=True,
           counts_as_action=False, note="Изменение зафиксировано аудитом"),
    _point(role="organizer", goal="task_create", channel="telegram", kind="button",
           path="handlers/game/admin_gamification.py", symbol="game_task_new", available=True,
           counts_as_action=True),
    _point(role="organizer", goal="task_create", channel="telegram", kind="button",
           path="handlers/game/admin_gamification.py", symbol="game_task_create_cancel", available=True,
           counts_as_action=False, note="Отмена не добавляет создание"),
    _point(role="organizer", goal="task_create", channel="telegram", kind="result",
           path="handlers/game/admin_gamification.py", symbol="game_task_confirm", available=True,
           counts_as_action=False, note="Создана запись. Редактирование не добавляет создание"),
    _point(role="organizer", goal="task_create", channel="miniapp", kind="result",
           path="miniapp/routers/admin_tasks.py", symbol="admin_task_create", available=True,
           counts_as_action=False),
    _point(role="organizer", goal="task_assign", channel="telegram", kind="button",
           path="handlers/game/admin_game_tasks.py", symbol="game_task_audience_step", available=True,
           counts_as_action=True, note="Аудитория — шаг мастера, не отдельное создание"),
    _point(role="organizer", goal="task_assign", channel="telegram", kind="result",
           path="", symbol="", available=False, counts_as_action=False,
           note="Нет данных об отдельном назначении"),
    _point(role="organizer", goal="export", channel="telegram", kind="button",
           path="handlers/settings/admin_partner_export.py", symbol="show_partner_export",
           available=True, counts_as_action=True),
    _point(role="organizer", goal="export", channel="telegram", kind="result",
           path="services/settings/audit.py", symbol="send_audited_export", available=True,
           counts_as_action=False, note="Файл отправлен. Отказ аудита и сбой отправки исключены"),
    _point(role="participant", goal="miniapp_offer", channel="telegram", kind="button",
           path="handlers/user_actions.py", symbol="open_miniapp_button", available=True,
           counts_as_action=False, note="Кнопка предлагает открыть Mini App, это не открытие"),
    _point(role="participant", goal="shell", channel="miniapp", kind="screen",
           path="miniapp/routers/page.py", symbol="shell", available=True,
           counts_as_action=False, screen="shell"),
    _point(role="participant", goal="profile", channel="miniapp", kind="screen",
           path="miniapp/routers/profile.py", symbol="profile_fields", available=True,
           counts_as_action=False, screen="profile"),
    _point(role="organizer", goal="review", channel="miniapp", kind="screen",
           path="miniapp/routers/review.py", symbol="review_next", available=True,
           counts_as_action=False, screen="review", note="Просмотр очереди не решение"),
)

# Коды чата и VK. Матрица источников не расширяется: экран и кнопка здесь
# только чтобы контракт принял реальное нажатие, а не подпись на языке интерфейса.
CHAT_SCREENS = frozenset({
    "admin_menu",
    "applications",
    "broadcast",
    "export",
    "lookup",
    "payment",
    "registration",
    "settings_search",
    "shop",
    "vk_registration",
})
CHAT_BUTTONS = frozenset({
    "application_card",
    "approve",
    "back",
    "buttons_shown",
    "checkin_test",
    "export_open",
    "lookup",
    "menu_item",
    "miniapp_offer",
    "payment_confirm",
    "payment_skip",
    "receipt_file",
    "settings_direct",
    "settings_menu",
    "settings_search",
    "shop_open",
    "shop_take",
    "start",
    "task_audience",
    "task_submit",
    "vk_link",
    "vk_start",
})
_SCREENS = frozenset(point.screen for point in SOURCE_MATRIX if point.screen) | CHAT_SCREENS
_BUTTONS = frozenset(point.button for point in SOURCE_MATRIX if point.button) | CHAT_BUTTONS
_SCREENS = _SCREENS | frozenset({
    "hub", "manager_hub", "shop", "checkin", "submissions", "applications", "admin_tasks",
    "contacts", "faq", "coins", "scanner",
})
_BUTTONS = _BUTTONS | frozenset({
    "nav_hub", "nav_program", "nav_tasks", "nav_shop", "nav_profile", "nav_form",
    "nav_settings", "nav_applications", "nav_review", "nav_admin_tasks",
    "nav_scanner", "nav_contacts", "nav_faq", "nav_coins",
    "save_setting", "submit_task", "open_program",
})

CHANNEL_OBSERVATION = {
    "telegram": {
        "start": "Явная команда, кнопка или принятый шаг бота. Доставка сообщения и фоновая задача стартом не являются.",
        "steps": "Шаги одной попытки хранят канал отдельно. Текст, поиск и payload кнопки не копируются.",
        "failure": "Ошибка обработки — исход failed, не успех и не новый человек.",
        "cancel": "Отмена попытки — исход cancelled и не конверсия.",
        "result": "Подтверждённый результат пишется после операции. Повтор доставки того же результата не вторая запись.",
        "time": "Время действия и время приёма разделены. Дата метрик — календарный день Europe/Moscow.",
        "limits": "Чтение в чате не доказано. Два обновления членства — один проход. Общий чат и рассылка бота вне C.",
    },
    "miniapp": {
        "start": "Подтверждённое открытие: пользователь, видимый экран, не предпросмотр. Один app_open на визит.",
        "steps": "GET и render — посещение. Содержательное действие — отдельное явное нажатие.",
        "failure": "Ошибка экрана и технический повтор запроса не заменяют открытие и не входят в U.",
        "cancel": "Отмена на экране — исход cancelled той же попытки.",
        "result": "Исход подтверждает сервер. Потерянное открытие при действии — пробел, не дорисованный визит.",
        "time": "Новые открытия считаются по дате открытия. Действие визита, начатого раньше, входит в период.",
        "limits": "Вход сотрудника через браузер или cookie вне базы B. Скрытый экран и фон не посещение.",
    },
    "vk": {
        "start": "Наблюдаются только реализованные шаги. Оплаты VK в этом дереве нет.",
        "steps": "До подтверждённой связки с Telegram псевдоним отдельный. Совпадения личностей не склеиваются.",
        "failure": "Сбой шага VK не становится отказом Telegram-попытки.",
        "cancel": "Отмена анкеты VK остаётся в канале VK.",
        "result": "Результат регистрации VK доступен. Результат оплаты VK недоступен.",
        "time": "Время действия хранится так же, но человек VK не входит в базу B.",
        "limits": "Нет файла оплаты. Текст сообщения и секрет ссылки в журнал не попадают.",
    },
}


def enabled_from_env(env: dict | None = None) -> bool:
    source = os.environ if env is None else env
    return str(source.get("PRODUCT_ANALYTICS_ENABLED", "")).strip().lower() in _TRUE


def actor_alias(
    channel: str,
    raw_id: str,
    *,
    key: bytes,
    linked_telegram_id: str | None = None,
    link_confirmed: bool = False,
) -> str:
    """Стабильный псевдоним. Mini App и Telegram одного человека совпадают.

    VK получает общий псевдоним только если связка уже подтверждена сервером.
    """
    if not key:
        raise ContractError("hmac key is required")
    if channel in {"telegram", "miniapp"}:
        material = f"telegram\n{raw_id}"
    elif channel == "vk" and link_confirmed and linked_telegram_id:
        material = f"telegram\n{linked_telegram_id}"
    elif channel == "vk":
        material = f"vk\n{raw_id}"
    else:
        raise ContractError("channel")
    return hmac.new(key, material.encode("utf-8"), hashlib.sha256).hexdigest()


def _reject(reason: str) -> None:
    raise ContractError(reason)


def _program_render_repeat(fields: dict) -> bool:
    """Повтор показа программы в том же визите. Цели нет, в метрики не входит.

    Другой экран, роль, канал, кнопка, шаг или исход с пустой целью по-прежнему отклоняются.
    """
    return (
        fields.get("role") == "participant"
        and fields.get("channel") == "miniapp"
        and fields.get("entry_type") == "request_repeat"
        and fields.get("outcome") == "already_processed"
        and fields.get("screen") == "program"
        and fields.get("button") is None
        and fields.get("step") == "render"
        and fields.get("goal") is None
    )


def validate_attributes(fields: dict) -> dict:
    unknown = set(fields) - ALLOWED_FIELDS
    if unknown:
        _reject("forbidden field")
    for value in fields.values():
        if isinstance(value, str) and _URLISH.search(value):
            _reject("url")
    required = (
        "role", "channel", "entry_type", "outcome", "goal", "event_id",
        "occurred_at", "received_at", "method_version", "actor_alias",
    )
    for name in required:
        if name not in fields:
            _reject(name)
    role = fields["role"]
    goal = fields["goal"]
    entry = fields["entry_type"]
    if role not in ROLES or fields["channel"] not in CHANNELS:
        _reject("enum")
    if entry not in ENTRY_TYPES or fields["outcome"] not in OUTCOMES:
        _reject("enum")
    if goal is None:
        if _program_render_repeat(fields):
            pass
        elif entry not in _NULL_GOAL_ENTRIES or fields["outcome"] in {"started", "succeeded"}:
            _reject("goal")
    else:
        if goal not in PARTICIPANT_GOALS | ORGANIZER_GOALS:
            _reject("goal")
        expected = "participant" if goal in PARTICIPANT_GOALS else "organizer"
        if role != expected:
            _reject("role goal")
    if fields["method_version"] != METHOD_VERSION:
        _reject("method")
    if not _EVENT_ID.fullmatch(fields["event_id"]) or not _ALIAS.fullmatch(fields["actor_alias"]):
        _reject("id")
    _require_utc(fields["occurred_at"])
    _require_utc(fields["received_at"])
    city = fields.get("city")
    if city is not None and not _known_city(city):
        _reject("city")
    season = fields.get("season")
    if season is not None and season_code(season) is None:
        _reject("season")
    if fields.get("event_code") is not None and not _CODE.fullmatch(fields["event_code"]):
        _reject("event_code")
    for name in ("session_id", "flow_id"):
        token = fields.get(name)
        if token is not None and (not _TOKEN.fullmatch(token) or _DIGITS.fullmatch(token)):
            _reject(name)
    if fields.get("ui_version") is not None and not _UI.fullmatch(fields["ui_version"]):
        _reject("ui")
    if fields.get("step") is not None and fields["step"] not in STEP_CODES:
        _reject("step")
    if fields.get("screen") is not None and fields["screen"] not in _SCREENS:
        _reject("screen")
    if fields.get("button") is not None and fields["button"] not in _BUTTONS:
        _reject("button")
    if fields["outcome"] == "succeeded" and not fields.get("flow_id"):
        _reject("flow")
    return dict(fields)


def season_code(value) -> str | None:
    """Сезон как в настройке, либо None. Символы не удаляются и не обрезаются."""
    if not isinstance(value, str) or not _SEASON.fullmatch(value):
        return None
    return value


def read_server_scope(channel: str, raw_id: str | int) -> tuple[str | None, str | None]:
    """Город и сезон из файла журнала. Чтение, без создания файла и без записи.

    Бот и Mini App смотрят в `_state.db_path`, а не в конфиг своего процесса.
    Занятый файл отпускается по короткому таймауту.
    """
    path = _state.db_path
    if not path:
        return None, None
    uri = Path(path).as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=_SCOPE_LOCK_S)
    try:
        conn.execute(f"PRAGMA busy_timeout={int(_SCOPE_LOCK_S * 1000)}")
        return _scope_city(conn, channel, raw_id), _scope_season(conn)
    finally:
        conn.close()


def _scope_city(conn: sqlite3.Connection, channel: str, raw_id: str | int) -> str | None:
    try:
        ident = int(raw_id)
    except (TypeError, ValueError):
        return None
    if channel in {"telegram", "miniapp"}:
        user = conn.execute(
            "SELECT event_city FROM users WHERE telegram_id = ?",
            (ident,),
        ).fetchone()
        draft = conn.execute(
            "SELECT event_city FROM reg_drafts WHERE telegram_id = ?",
            (ident,),
        ).fetchone()
        return _first_text(user, draft)
    if channel == "vk":
        user = conn.execute(
            "SELECT event_city FROM users WHERE vk_id = ?",
            (ident,),
        ).fetchone()
        return _first_text(user)
    return None


def _scope_season(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT value FROM bot_settings WHERE key = ?",
        ("event_season",),
    ).fetchone()
    if row is None:
        return None
    return row[0]


def _first_text(*rows) -> str | None:
    for row in rows:
        if row is None:
            continue
        value = row[0]
        if isinstance(value, str) and value:
            return value
    return None


def _known_city(value: str) -> bool:
    known = city_codes()
    if known:
        return value in known
    return _CODE.fullmatch(value) is not None


def _require_utc(value: str) -> None:
    if not isinstance(value, str) or not _STAMP.fullmatch(value):
        _reject("time")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        _reject("time")
    if parsed.strftime("%Y-%m-%dT%H:%M:%SZ") != value:
        _reject("time")


def is_meaningful_action(event: dict) -> bool:
    if _program_render_repeat(event):
        return False
    entry = event.get("entry_type")
    if entry in _VISIT_ONLY_ENTRIES or entry in _EXTERNAL_ENTRIES:
        return False
    if event.get("outcome") in _VISIT_ONLY_OUTCOMES:
        return False
    return entry in _ACTION_ENTRIES


def is_confirmed_open(event: dict) -> bool:
    if _program_render_repeat(event):
        return False
    return (
        event.get("channel") == "miniapp"
        and event.get("entry_type") == "app_open"
        and event.get("outcome") == "opened"
    )


def _stamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ContractError("naive datetime")
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_stamp(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _window(as_of: date, days: int) -> tuple[date, date]:
    start = date.fromordinal(as_of.toordinal() - (days - 1))
    return start, as_of


def _scoped(person: dict, *, role: str, city: str, season: str) -> bool:
    return person.get("role") == role and person.get("city") == city and person.get("season") == season


def _visit_has_open(events, visit_id: str) -> bool:
    return any(item.get("kind") == "open" and item.get("visit_id") == visit_id for item in events)


def _useful(item: dict, events) -> bool:
    return item.get("kind") == "useful" and _visit_has_open(events, item.get("visit_id"))


def audience_report(
    people,
    *,
    as_of: date,
    period_start: date,
    period_end: date,
    role: str,
    city: str,
    season: str,
    completeness: Completeness,
) -> AudienceReport:
    """Формулы 66-METRICS: C, M, U и база B = C ∪ M. VK и вход сотрудника вне B."""
    chat, opened, useful = set(), set(), set()
    repeat_opens = 0
    new_opens = 0
    lost_opens = 0
    versions = set()
    cohort = []
    for person in people:
        if not _scoped(person, role=role, city=city, season=season):
            continue
        cohort.append(person)
        events = list(person.get("events") or ())
        name = person["person"]
        opens_in_period = 0
        lost = False
        for item in events:
            kind = item.get("kind")
            day = item["on"]
            in_period = period_start <= day <= period_end
            if kind in _IGNORED_KINDS or kind not in {"chat", "open", "useful"}:
                continue
            if kind == "chat" and in_period:
                chat.add(name)
            elif kind == "open":
                if in_period:
                    opened.add(name)
                    opens_in_period += 1
                    new_opens += 1
            elif kind == "useful" and in_period:
                if _useful(item, events):
                    useful.add(name)
                    opened.add(name)
                else:
                    lost = True
        if opens_in_period > 1:
            repeat_opens += opens_in_period - 1
        if lost:
            lost_opens += 1
    base_names = chat | opened
    for person in cohort:
        if person["person"] in base_names and person.get("ui_version"):
            versions.add(person["ui_version"])
    both = chat & opened
    returns_num, returns_den, immature = _returns(cohort, as_of, period_start, period_end)
    window_1, window_7, window_30 = _window(as_of, 1), _window(as_of, 7), _window(as_of, 30)
    return AudienceReport(
        base=len(base_names),
        reach=(len(opened), len(base_names)),
        action_of_base=(len(useful), len(base_names)),
        action_of_openers=(len(useful), len(opened)),
        chat_only=len(chat - opened),
        app_only=len(opened - chat),
        both=len(both),
        open_without_action=len(opened - useful),
        returns=(returns_num, returns_den),
        return_immature=immature,
        active_1=_active(cohort, *window_1),
        active_7=_active(cohort, *window_7),
        active_30=_active(cohort, *window_30),
        window_1=window_1,
        window_7=window_7,
        window_30=window_30,
        repeat_opens=repeat_opens,
        new_opens=new_opens,
        lost_opens=lost_opens,
        method_version=METHOD_VERSION,
        ui_versions=tuple(sorted(versions)),
        completeness=completeness,
    )


def _active(people, start: date, end: date) -> int:
    found = set()
    for person in people:
        events = list(person.get("events") or ())
        for item in events:
            if start <= item["on"] <= end and _useful(item, events):
                found.add(person["person"])
                break
    return len(found)


def _returns(people, as_of: date, period_start: date, period_end: date) -> tuple[int, int, int]:
    numerator = 0
    denominator = 0
    immature = 0
    for person in people:
        events = list(person.get("events") or ())
        observed = [
            item for item in events
            if _useful(item, events) and item["on"] <= as_of
        ]
        in_period = [item for item in observed if period_start <= item["on"] <= period_end]
        if not in_period:
            continue
        first = min(in_period, key=lambda item: (item["on"], item.get("visit_id") or ""))
        first_day = first["on"]
        came_back = any(
            item.get("visit_id") != first.get("visit_id")
            and 1 <= (item["on"] - first_day).days <= 7
            for item in observed
        )
        mature = date.fromordinal(first_day.toordinal() + 7) <= as_of
        if not mature:
            immature += 1
            continue
        denominator += 1
        if came_back:
            numerator += 1
    return numerator, denominator, immature


def _attempt_status(attempt: dict, as_of: datetime) -> tuple[str, bool]:
    started = attempt["started_at"]
    window_end = started + GOAL_WINDOWS[attempt["goal"]]
    complete = window_end <= as_of
    if attempt.get("gap"):
        return "unknown", complete
    steps = list(attempt.get("steps") or ())
    successes = [step for step in steps if step.get("outcome") == "succeeded"]
    if successes:
        first = min(successes, key=lambda step: step["at"])
        if first["at"] <= window_end:
            return "succeeded", complete
        return "late", complete
    if any(step.get("outcome") == "cancelled" for step in steps):
        return "cancelled", complete
    if not complete:
        return "open", complete
    return "expired", complete


def summarize_goals(
    attempts,
    *,
    as_of: datetime,
    period_start: date,
    period_end: date,
    start_channel: str | None = None,
) -> GoalReport:
    """Когорта по старту попытки. Незрелая попытка не отказ. Повтор результата — один успех."""
    chosen = []
    counts = {name: 0 for name in ("succeeded", "open", "cancelled", "expired", "late", "unknown")}
    conversion_num = 0
    conversion_den = 0
    for attempt in attempts:
        started = attempt["started_at"].astimezone(MOSCOW).date()
        if not period_start <= started <= period_end:
            continue
        steps = list(attempt.get("steps") or ())
        if start_channel is not None:
            if not steps or steps[0].get("channel") != start_channel:
                continue
        status, complete = _attempt_status(attempt, as_of)
        counts[status] += 1
        if complete and status != "unknown":
            conversion_den += 1
            if status == "succeeded":
                conversion_num += 1
        chosen.append(attempt)
    return GoalReport(
        starts=len(chosen),
        successes=counts["succeeded"],
        conversion=(conversion_num, conversion_den),
        opened=counts["open"],
        cancelled=counts["cancelled"],
        expired=counts["expired"],
        late=counts["late"],
        unknown=counts["unknown"],
        attempts=tuple(chosen),
        method_version=METHOD_VERSION,
    )


_COLUMNS = (
    "event_id", "actor_alias", "role_code", "channel", "entry_type", "screen", "button",
    "step", "goal", "outcome", "ui_version", "method_version", "event_code", "city",
    "season", "occurred_at", "received_at", "session_id", "flow_id", "attempt_key",
    "recorded_at",
)


def _insert(conn: sqlite3.Connection, fields: dict) -> str:
    now = _stamp(datetime.now(timezone.utc))
    try:
        conn.execute(
            f"INSERT INTO interaction_events ({', '.join(_COLUMNS)}) "
            f"VALUES ({', '.join('?' for _ in _COLUMNS)})",
            (
                fields["event_id"], fields["actor_alias"], fields["role"], fields["channel"],
                fields["entry_type"], fields.get("screen"), fields.get("button"), fields.get("step"),
                fields.get("goal"), fields["outcome"], fields.get("ui_version"), fields["method_version"],
                fields.get("event_code"), fields.get("city"), fields.get("season"),
                fields["occurred_at"], fields["received_at"], fields.get("session_id"),
                fields.get("flow_id"), fields.get("flow_id"), now,
            ),
        )
    except sqlite3.IntegrityError as exc:
        # Один и тот же event_id может задеть и частичный индекс успеха.
        # Повтор доставки — duplicate_event, второй успех попытки — duplicate_success.
        existing = conn.execute(
            "SELECT 1 FROM interaction_events WHERE event_id = ?",
            (fields["event_id"],),
        ).fetchone()
        if existing is not None or "event_id" in str(exc):
            return "duplicate_event"
        return "duplicate_success"
    return "inserted"


# Один поток обслуживает ровно один файл до остановки. Не передаём соединение
# между потоками, в том числе при дописывании очереди после остановки.
_writer_db = threading.local()


def _close_writer_db() -> None:
    conn = getattr(_writer_db, "conn", None)
    if conn is not None:
        _writer_db.conn = None
        conn.close()


def _write_batch(db_path: str, rows: list[dict], timeout: float) -> None:
    if not rows:
        return
    reuse = getattr(_writer_db, "path", None) == db_path
    conn = getattr(_writer_db, "conn", None) if reuse else None
    if conn is None:
        conn = sqlite3.connect(db_path, timeout=timeout)
    try:
        # Не держим транзакцию между порциями. Повторно используем только
        # соединение писателя и подготовленные выражения этой же базы.
        if not reuse or getattr(_writer_db, "conn", None) is None:
            conn.execute(f"PRAGMA busy_timeout={max(1, int(timeout * 1000))}")
        with conn:
            for row in rows:
                _insert(conn, row)
    except Exception:
        if reuse:
            _writer_db.conn = None
        conn.close()
        raise
    else:
        if reuse:
            _writer_db.conn = conn
        else:
            conn.close()


class _Job:
    """Очередь одного запуска писателя. Старый поток после configure её не бросает."""

    def __init__(self, db_path: str | None, queue_max: int, write_timeout: float, source: str) -> None:
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.cond = threading.Condition()
        self.queue: queue.Queue = queue.Queue(maxsize=queue_max)
        self.db_path = db_path
        self.write_timeout = write_timeout
        self.source = source
        self.meta = threading.Lock()
        self.pending: list[dict] | None = None
        self.inflight = 0
        self.drain_until: float | None = None
        self.retry_after = 0.0
        self.dropped = 0
        self.write_failures = 0
        self.overflow = False
        self.retired = False
        self.gaps: dict[str, dict] = {}


class _State:
    def __init__(self) -> None:
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.queue: queue.Queue | None = None
        self.thread: threading.Thread | None = None
        self.job: _Job | None = None
        self.enabled = False
        self.key: bytes | None = None
        self.db_path: str | None = None
        self.write_timeout = 0.2
        self.dropped = 0
        self.write_failures = 0
        self.overflow = False
        self.source = "bot"


_state = _State()
_SOURCES = {"bot", "miniapp"}


def _process_source(explicit: str | None) -> str:
    if explicit in _SOURCES:
        return explicit
    raw = os.environ.get("PRODUCT_ANALYTICS_SOURCE", "").strip().lower()
    if raw in _SOURCES:
        return raw
    return "bot"


def _schema_is_newer(db_path: str | None) -> bool:
    if not db_path:
        return False
    try:
        conn = sqlite3.connect(db_path, timeout=0.2)
        try:
            found = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'analytics_schema'"
            ).fetchone()
            if found is None:
                return False
            row = conn.execute("SELECT version FROM analytics_schema WHERE id = 1").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    if row is None or row[0] is None:
        return False
    from database.db import ANALYTICS_SCHEMA_VERSION

    return int(row[0]) > ANALYTICS_SCHEMA_VERSION


def _enable_allowed(enabled: bool, key: bytes | None, db_path: str | None) -> bool:
    if not enabled:
        return False
    if not key:
        return False
    if _schema_is_newer(db_path):
        return False
    return True


def _sync_counters(job: _Job) -> None:
    if _state.job is not job:
        return
    _state.dropped = job.dropped
    _state.write_failures = job.write_failures
    _state.overflow = job.overflow


_GAP_LIMIT = 32


def _gap_key(reason: str, stamp: str) -> str:
    return f"{reason}|{stamp[:16]}"


def _note_loss(job: _Job, reason: str, rows: int) -> None:
    if rows <= 0:
        return
    now = _stamp(datetime.now(timezone.utc))
    key = _gap_key(reason, now)
    minute = now[:16]
    with job.meta:
        if reason == "overflow":
            job.dropped += rows
            job.overflow = True
        else:
            job.write_failures += rows
        gap = job.gaps.get(key)
        if gap is None and len(job.gaps) >= _GAP_LIMIT:
            same = [item for name, item in job.gaps.items() if name.split("|", 1)[0] == reason]
            if same:
                gap = max(same, key=lambda item: item["started_at"])
        if gap is None:
            gap = {
                "started_at": now, "ended_at": now, "rows": 0,
                "id": None, "dirty": True, "version": 0,
            }
            job.gaps[key] = gap
        gap["ended_at"] = now
        gap["rows"] += rows
        gap["dirty"] = True
        gap["version"] += 1
        for name, item in list(job.gaps.items()):
            if item.get("dirty") or name.endswith("|" + minute):
                continue
            job.gaps.pop(name, None)
    _sync_counters(job)


def _ack_losses(job: _Job, saved: list[tuple[str, int, int]]) -> None:
    minute = _stamp(datetime.now(timezone.utc))[:16]
    with job.meta:
        for key, version, row_id in saved:
            gap = job.gaps.get(key)
            if gap is None:
                continue
            gap["id"] = row_id
            if gap.get("version") == version:
                gap["dirty"] = False
        for name, item in list(job.gaps.items()):
            if item.get("dirty") or name.endswith("|" + minute):
                continue
            job.gaps.pop(name, None)


def _persist_losses(job: _Job) -> None:
    if not job.db_path:
        return
    with job.meta:
        snapshot = [
            (key, gap["id"], gap["started_at"], gap["ended_at"], gap["rows"], gap["version"])
            for key, gap in job.gaps.items()
            if gap.get("dirty")
        ]
    if not snapshot:
        return
    saved: list[tuple[str, int, int]] = []
    try:
        conn = sqlite3.connect(job.db_path, timeout=0.2)
        try:
            for key, row_id, started, ended, rows, version in snapshot:
                reason = key.split("|", 1)[0]
                if row_id is None:
                    cursor = conn.execute(
                        "INSERT INTO analytics_loss "
                        "(source, reason, started_at, ended_at, rows_lost) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (job.source, reason, started, ended, rows),
                    )
                    new_id = cursor.lastrowid
                    if not new_id:
                        raise sqlite3.Error("analytics loss insert returned no rowid")
                else:
                    conn.execute(
                        "UPDATE analytics_loss SET ended_at = ?, rows_lost = ? WHERE id = ?",
                        (ended, rows, row_id),
                    )
                    new_id = int(row_id)
                saved.append((key, version, int(new_id)))
            conn.commit()
        except BaseException:
            saved.clear()
            raise
        finally:
            conn.close()
    except sqlite3.Error:
        logger.warning("product analytics loss persist failed", exc_info=True)
        return
    _ack_losses(job, saved)


def _db_busy(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def _pop_batch(job: _Job) -> list[dict]:
    batch: list[dict] = []
    while len(batch) < 50:
        try:
            batch.append(job.queue.get_nowait())
        except queue.Empty:
            break
    return batch


def _abandon(job: _Job) -> None:
    leftover = len(job.pending or [])
    job.pending = None
    job.inflight = 0
    while True:
        try:
            job.queue.get_nowait()
        except queue.Empty:
            break
        leftover += 1
    if leftover:
        _note_loss(job, "write_failure", leftover)
    _persist_losses(job)


def _write_pending(job: _Job) -> None:
    batch = job.pending
    if not batch:
        return
    try:
        _write_batch(job.db_path or "", batch, job.write_timeout)
    except sqlite3.OperationalError as exc:
        if _db_busy(exc):
            job.retry_after = time.monotonic() + 0.05
            return
        logger.warning("product analytics write failed", exc_info=True)
        _note_loss(job, "write_failure", len(batch))
        job.pending = None
        job.inflight = 0
    except Exception:
        logger.warning("product analytics write failed", exc_info=True)
        _note_loss(job, "write_failure", len(batch))
        job.pending = None
        job.inflight = 0
    else:
        job.pending = None
        job.inflight = 0
        job.retry_after = 0.0
    _persist_losses(job)
    with job.cond:
        job.cond.notify_all()


def _wait_for_lock(job: _Job) -> None:
    """Ждём чужой hold_writes. Свободный lock не крутим."""
    with job.cond:
        acquired = job.lock.acquire(blocking=False)
        if acquired:
            job.lock.release()
            return
        if job.drain_until is None:
            job.cond.wait()
            return
        remaining = job.drain_until - time.monotonic()
        if remaining > 0:
            job.cond.wait(remaining)


def _wait_retry(job: _Job) -> None:
    with job.cond:
        remaining = job.retry_after - time.monotonic()
        if job.drain_until is not None:
            remaining = min(remaining, job.drain_until - time.monotonic())
        if remaining > 0:
            job.cond.wait(remaining)


def _writer(job: _Job) -> None:
    _writer_db.path = job.db_path
    try:
        _writer_loop(job)
    finally:
        _close_writer_db()
        del _writer_db.path


def _writer_loop(job: _Job) -> None:
    while True:
        if job.drain_until is not None and time.monotonic() >= job.drain_until:
            if not job.lock.acquire(blocking=False):
                # hold_writes принадлежит вызывающему. Остановка не забирает lock
                # и не бросает очередь: после resume писатель продолжает работу.
                # configure помечает job.retired: поток всё равно выходит.
                if job.retired:
                    return
                job.drain_until = None
                continue
            try:
                _abandon(job)
                return
            finally:
                job.lock.release()
        if job.pending is None:
            with job.cond:
                while (
                    job.queue.empty()
                    and job.drain_until is None
                    and not job.stop.is_set()
                ):
                    job.cond.wait()
            if not job.lock.acquire(blocking=False):
                _wait_for_lock(job)
                continue
            try:
                if job.drain_until is not None and time.monotonic() >= job.drain_until:
                    _abandon(job)
                    return
                batch = _pop_batch(job)
                if batch:
                    job.pending = batch
                    job.inflight = len(batch)
                    _write_pending(job)
                elif job.stop.is_set() or job.drain_until is not None:
                    _persist_losses(job)
                    return
            finally:
                job.lock.release()
            continue
        if job.retry_after > time.monotonic() and (
            job.drain_until is None or time.monotonic() < job.drain_until
        ):
            _wait_retry(job)
            continue
        if not job.lock.acquire(blocking=False):
            _wait_for_lock(job)
            continue
        try:
            _write_pending(job)
        finally:
            job.lock.release()


def _start_thread() -> None:
    job = _state.job
    if job is None:
        return
    if _state.thread and _state.thread.is_alive():
        return
    thread = threading.Thread(
        target=_writer, args=(job,), name="product-analytics", daemon=True,
    )
    _state.thread = thread
    thread.start()


def _log_switch(enabled: bool, at: datetime) -> None:
    if not _state.db_path:
        return
    stamp = _stamp(at)
    source = _state.source if _state.source in _SOURCES else "bot"
    conn = sqlite3.connect(_state.db_path, timeout=5)
    try:
        conn.execute(
            "INSERT INTO analytics_switch_log (at_utc, enabled) VALUES (?, ?)",
            (stamp, 1 if enabled else 0),
        )
        try:
            conn.execute("SAVEPOINT analytics_switch_source")
            conn.execute(
                "UPDATE analytics_loss SET ended_at = ? "
                "WHERE source = ? AND reason IN ('enabled', 'disabled') AND ended_at IS NULL",
                (stamp, source),
            )
            conn.execute(
                "INSERT INTO analytics_loss "
                "(source, reason, started_at, ended_at, rows_lost) VALUES (?, ?, ?, NULL, 0)",
                (source, "enabled" if enabled else "disabled", stamp),
            )
            conn.execute("RELEASE SAVEPOINT analytics_switch_source")
        except sqlite3.Error:
            logger.warning("product analytics switch source skipped", exc_info=True)
            try:
                conn.execute("ROLLBACK TO SAVEPOINT analytics_switch_source")
                conn.execute("RELEASE SAVEPOINT analytics_switch_source")
            except sqlite3.Error:
                pass
        conn.commit()
    finally:
        conn.close()


def reset_for_tests() -> None:
    global _state
    if _state.job is not None:
        _state.job.retired = True
    shutdown_producer(timeout=0.5)
    _state = _State()


def configure(
    *,
    enabled: bool = False,
    hmac_key: bytes | None = None,
    db_path: str | None = None,
    queue_max: int = 256,
    write_timeout: float = 0.2,
    source: str | None = None,
) -> None:
    if _state.job is not None:
        _state.job.retired = True
    shutdown_producer(timeout=0.5)
    source_name = _process_source(source)
    allowed = _enable_allowed(bool(enabled), hmac_key, db_path)
    job = _Job(db_path, queue_max, write_timeout, source_name)
    _state.stop = job.stop
    _state.lock = job.lock
    _state.queue = job.queue
    _state.thread = None
    _state.job = job
    _state.enabled = allowed
    _state.key = hmac_key
    _state.db_path = db_path
    _state.write_timeout = write_timeout
    _state.dropped = 0
    _state.write_failures = 0
    _state.overflow = False
    _state.source = source_name
    if db_path:
        _log_switch(allowed, datetime.now(timezone.utc))
    if _state.enabled:
        _start_thread()


def configure_from_env() -> None:
    raw = os.environ.get("PRODUCT_ANALYTICS_HMAC_KEY", "")
    configure(
        enabled=enabled_from_env(),
        hmac_key=raw.encode("utf-8") if raw else None,
        db_path=config.DB_PATH,
        source=_process_source(None),
    )


def set_enabled(enabled: bool, at: datetime | None = None) -> None:
    allowed = _enable_allowed(bool(enabled), _state.key, _state.db_path)
    _state.enabled = allowed
    if _state.enabled and _state.queue is not None:
        _start_thread()
    _log_switch(allowed, at or datetime.now(timezone.utc))


def ensure_storage(db_path: str) -> None:
    from database.db import ensure_analytics_schema_sync

    ensure_analytics_schema_sync(db_path)


def persist_event(db_path: str, fields: dict) -> str:
    clean = validate_attributes(fields)
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        status = _insert(conn, clean)
        conn.commit()
        return status
    finally:
        conn.close()


def record_for_actor(
    attributes: dict,
    *,
    channel: str,
    raw_id: str,
    linked_telegram_id: str | None = None,
    link_confirmed: bool = False,
) -> None:
    """Не бросает исключение и не ждёт запись в базу."""
    try:
        if not _state.enabled or not _state.key or _state.queue is None:
            return
        fields = dict(attributes)
        fields["actor_alias"] = actor_alias(
            channel,
            raw_id,
            key=_state.key,
            linked_telegram_id=linked_telegram_id,
            link_confirmed=link_confirmed,
        )
        clean = validate_attributes(fields)
        job = _state.job
        if job is None or job.queue is not _state.queue:
            return
        with job.cond:
            job.queue.put_nowait(clean)
            job.cond.notify()
    except queue.Full:
        job = _state.job
        if job is not None:
            _note_loss(job, "overflow", 1)
        else:
            _state.dropped += 1
            _state.overflow = True
    except Exception:
        logger.warning("product analytics event dropped", exc_info=True)
        return


def hold_writes() -> None:
    _state.lock.acquire()


def resume_writes() -> None:
    try:
        _state.lock.release()
    except RuntimeError:
        return
    job = _state.job
    if job is not None:
        with job.cond:
            job.cond.notify_all()
    if _state.enabled:
        _start_thread()


def loss_count() -> int:
    return _state.dropped


def flush(timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = _state.job
        queued = _state.queue.qsize() if _state.queue is not None else 0
        inflight = 0 if job is None else job.inflight
        pending = bool(job and job.pending)
        if queued or inflight or pending:
            if job is not None:
                with job.cond:
                    job.cond.wait(timeout=0.05)
            else:
                time.sleep(0.01)
            continue
        if not _state.lock.acquire(timeout=0.05):
            continue
        try:
            still = _state.queue.qsize() if _state.queue is not None else 0
            inflight = 0 if job is None else job.inflight
            if still == 0 and inflight == 0 and not (job and job.pending):
                return True
        finally:
            _state.lock.release()
    return False


def _drain_job(job: _Job) -> None:
    """Дописывает очередь, если поток писателя уже не жив."""
    deadline = job.drain_until if job.drain_until is not None else time.monotonic()
    while time.monotonic() < deadline:
        if job.pending:
            _write_pending(job)
            if job.pending:
                break
            continue
        batch = _pop_batch(job)
        if not batch:
            return
        job.pending = batch
        job.inflight = len(batch)
        _write_pending(job)
        if job.pending:
            break
    if job.pending or not job.queue.empty():
        _abandon(job)


def shutdown_producer(timeout: float = 1.0) -> None:
    job = _state.job
    if job is None:
        _state.stop.set()
        return
    deadline = time.monotonic() + max(0.0, timeout)
    with job.cond:
        job.drain_until = deadline
        job.cond.notify_all()
    thread = _state.thread
    if thread is not None and thread.is_alive() and thread is not threading.current_thread():
        thread.join(max(0.0, deadline - time.monotonic()))
    if thread is not None and thread.is_alive():
        with job.cond:
            if not job.retired:
                job.drain_until = None
            job.cond.notify_all()
        return
    with job.cond:
        job.stop.set()
        _state.stop.set()
    _drain_job(job)
    _persist_losses(job)


def _window_enabled(rows: list[tuple[str, int]], start: date, end: date) -> bool:
    state = 0
    cursor = start
    covered_off = False
    for raw_at, enabled in rows:
        day = _parse_stamp(raw_at).date()
        if day < start:
            state = int(enabled)
            continue
        if day > end:
            break
        if state == 0 and cursor < day:
            covered_off = True
        state = int(enabled)
        cursor = day
        if state == 0:
            covered_off = True
    if state == 0 and cursor <= end:
        covered_off = True
    return not covered_off


def completeness_for(db_path: str, *, window_start: date, window_end: date) -> Completeness:
    reasons = []
    purged = None
    rows: list[tuple[str, int]] = []
    try:
        conn = sqlite3.connect(db_path, timeout=5)
        try:
            rows = list(conn.execute(
                "SELECT at_utc, enabled FROM analytics_switch_log ORDER BY at_utc, id"
            ))
            found = conn.execute(
                "SELECT purged_before FROM analytics_observation WHERE id = 1"
            ).fetchone()
            if found and found[0]:
                purged = found[0]
        finally:
            conn.close()
    except sqlite3.Error:
        reasons.append("write_failure")
    if not _window_enabled(rows, window_start, window_end):
        reasons.append("disabled")
    if _state.overflow or _state.dropped:
        reasons.append("overflow")
    if _state.write_failures:
        reasons.append("write_failure")
    if purged is not None and _parse_stamp(purged).date() > window_start:
        reasons.append("truncated")
    ordered = tuple(dict.fromkeys(reasons))
    return Completeness(
        window_start=window_start,
        window_end=window_end,
        complete=not ordered,
        reasons=ordered,
        method_version=METHOD_VERSION,
        loss_count=_state.dropped,
        purged_before=purged,
    )


def bind_confirmed_link(*, vk_id: str, telegram_id: str, at: datetime) -> None:
    if not _state.key or not _state.db_path:
        raise ContractError("hmac key is required")
    subject = actor_alias("vk", vk_id, key=_state.key)
    canonical = actor_alias("telegram", telegram_id, key=_state.key)
    conn = sqlite3.connect(_state.db_path, timeout=5)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO analytics_identity_links "
            "(subject_alias, canonical_alias, platform, linked_at, retain_until) "
            "VALUES (?, ?, 'vk', ?, ?)",
            (subject, canonical, _stamp(at), _stamp(at + timedelta(days=MAPPING_RETENTION_DAYS))),
        )
        conn.commit()
    finally:
        conn.close()


def run_retention_batch(
    db_path: str | None = None,
    *,
    now: datetime | None = None,
    batch_size: int = 200,
) -> RetentionResult:
    path = db_path or config.DB_PATH
    moment = now or datetime.now(timezone.utc)
    now_stamp = _stamp(moment)
    cutoff = _stamp(moment - timedelta(days=RETENTION_DAYS))
    result = RetentionResult(0, 0, None)
    try:
        conn = sqlite3.connect(path, timeout=5)
    except sqlite3.Error:
        return result
    try:
        try:
            conn.execute("SELECT 1 FROM interaction_events LIMIT 1")
        except sqlite3.OperationalError:
            return result
        deleted = conn.execute(
            "DELETE FROM interaction_events WHERE rowid IN ("
            "SELECT rowid FROM interaction_events WHERE occurred_at < ? "
            "ORDER BY occurred_at LIMIT ?)",
            (cutoff, batch_size),
        )
        result.events_deleted = deleted.rowcount if deleted.rowcount != -1 else 0
        removed = conn.execute(
            "DELETE FROM analytics_identity_links WHERE rowid IN ("
            "SELECT rowid FROM analytics_identity_links WHERE retain_until <= ? "
            "ORDER BY retain_until LIMIT ?)",
            (now_stamp, batch_size),
        )
        result.links_deleted = removed.rowcount if removed.rowcount != -1 else 0
        for table in ("analytics_attempt_map", "analytics_attempt_gen"):
            try:
                conn.execute(
                    f"DELETE FROM {table} WHERE rowid IN ("
                    f"SELECT rowid FROM {table} WHERE retain_until <= ? "
                    "ORDER BY retain_until LIMIT ?)",
                    (now_stamp, batch_size),
                )
            except sqlite3.OperationalError:
                pass
        if result.events_deleted:
            conn.execute(
                "UPDATE analytics_observation SET purged_before = ? "
                "WHERE id = 1 AND (purged_before IS NULL OR purged_before < ?)",
                (cutoff, cutoff),
            )
            result.purged_before = cutoff
        conn.commit()
        return result
    finally:
        conn.close()
