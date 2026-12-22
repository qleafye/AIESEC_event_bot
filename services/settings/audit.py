"""Квик 260913-16o: воронка записи настроек с автором в логе.

Инцидент прода 06.09: в 05:06 UTC кто-то переключил `full_approval` в «авто», 38 заявок
одобрились молча, и установить автора было нечем — `database.db.set_setting` логирует только
ключ и значение, без того, КТО нажал.

Этот модуль — единственная воронка для 73 из 75 вызовов `set_setting`/`delete_setting` из
`handlers/*.py`: перед настоящей записью в лог уходит строка с `admin=<id>`, отличимая от
строки самой БД префиксом. Сигнатуры `database.db.set_setting`/`delete_setting` НЕ меняются —
вторая строка лога из БД остаётся, двойная запись — цена того, что воронка не единственная
точка входа в `bot_settings`.

Корневой модуль (не `handlers/`): без aiogram-импортов, не тянет цикл `handlers.admin` ↔ шов
и не попадает под потолок размера `handlers/*.py` (`tests/test_module_size_convention_260816.py`).

Вызов настоящей записи — ЧЕРЕЗ АТРИБУТ МОДУЛЯ (`from database import db`, внутри
`db.set_setting(...)`), а не `from database.db import set_setting`: тесты монкейпатчат
`database.db.set_setting`, и импорт-по-имени такой подмены не увидит.

`admin_id=None` допустим (вызов не из-под пользователя — например, технический штамп) и
логируется как есть.

После успешной записи в `bot_settings` та же воронка пишет строку в `staff_audit`: время,
`admin_id`, действие, ключ, прежнее и новое значение. Сбой этой вставки не откатывает
настройку и не роняет сохранение. Второй воронки нет.

Второе назначение воронки (план 31-12, D-14): ПОСЛЕ настоящей записи — реакция на правку
анкеты. Экранов, где менеджер трогает вопросы анкеты и списки вариантов ответа, несколько
(общие настройки, per-city переопределения, списки вариантов), а воронка записи одна — второго
места, которое пришлось бы синхронно поддерживать при появлении нового экрана, не заводим.
Импорт `services.applications.reject_rules_notify` — ЛЕНИВЫЙ, внутри каждой функции (корневой модуль не
должен тянуть `services/*` на уровне модуля и рисковать циклом), и в собственном
`try/except` — сохранение настройки менеджера важнее реакции на неё и не имеет права упасть
из-за её сбоя. Поведение самой записи (сигнатуры, `admin_id=None`, строка лога) не меняется.
"""
from __future__ import annotations

import contextvars
import logging
import time
from collections.abc import Awaitable, Callable

from database import db

_SETTING_TTL_SECONDS = 120.0
_setting_hold: contextvars.ContextVar[bool] = contextvars.ContextVar("setting_save_hold", default=False)
_setting_here: contextvars.ContextVar[dict | None] = contextvars.ContextVar("setting_save_here", default=None)
_setting_until: dict[int, tuple[float, dict]] = {}


def reset_setting_surface_for_tests() -> None:
    _setting_until.clear()


def hold_setting_emit(hold: bool = True):
    return _setting_hold.set(hold)


def release_setting_emit(token) -> None:
    _setting_hold.reset(token)


def _purge_setting_intents(now: float | None = None) -> None:
    moment = time.monotonic() if now is None else now
    expired = [actor for actor, (until, _surface) in _setting_until.items() if until <= moment]
    for actor in expired:
        del _setting_until[actor]


def _remember_setting(actor: int, surface: dict) -> None:
    _setting_here.set(surface)
    _purge_setting_intents()
    _setting_until[actor] = (time.monotonic() + _SETTING_TTL_SECONDS, surface)


def claim_setting_surface(actor: int) -> dict:
    """Забирает намерение этого запроса или ещё живое намерение того же менеджера."""
    current = _setting_here.get()
    if current is not None and current.get("actor") == actor:
        _setting_here.set(None)
        _setting_until.pop(actor, None)
        return dict(current)
    _purge_setting_intents()
    slot = _setting_until.pop(actor, None)
    if slot is None or slot[0] <= time.monotonic():
        return {}
    return dict(slot[1])


def stage_setting_surface(
    actor, *, entry_type: str, channel: str = "telegram", button=None, screen=None, via=None,
) -> None:
    """Поверхность сохранения в этом запросе. Базу не читает и сама событие не пишет."""
    if actor is None or isinstance(actor, bool):
        return
    _remember_setting(int(actor), {
        "actor": int(actor), "entry_type": entry_type, "channel": channel,
        "button": button, "screen": screen, "via": via, "flow_id": None,
    })


async def note_setting_intent(
    actor, *, entry_type: str, channel: str = "telegram", button=None, screen=None,
    step: str = "start", outcome: str = "started", via=None,
) -> str | None:
    """Намерение сохранить настройку. Каждое намерение — своя попытка. Ключ и значение не пишутся."""
    if actor is None or isinstance(actor, bool):
        return None
    from services.applications.applications import new_product_flow, product_emit
    actor_id = int(actor)
    if outcome == "cancelled":
        previous = claim_setting_surface(actor_id)
        flow_id = previous.get("flow_id") or new_product_flow()
    else:
        flow_id = new_product_flow()
        _remember_setting(actor_id, {
            "actor": actor_id, "entry_type": entry_type, "channel": channel,
            "button": button, "screen": screen, "via": via, "flow_id": flow_id,
        })
    return await product_emit(
        actor, "setting_save", outcome, role="organizer", operation=None,
        channel=channel, entry_type=entry_type, button=button, screen=screen,
        step=step, via=via, flow_id=flow_id,
    )


async def _emit_setting_result(actor, outcome: str) -> None:
    if actor is None or isinstance(actor, bool) or _setting_hold.get():
        return
    try:
        from services.product_analytics import enabled_from_env
        if not enabled_from_env():
            return
        from services.applications.applications import new_product_flow, product_emit
        surface = claim_setting_surface(int(actor))
        flow_id = surface.get("flow_id") or new_product_flow()
        await product_emit(
            actor, "setting_save", outcome, role="organizer", operation=None,
            channel=surface.get("channel", "telegram"),
            entry_type=surface.get("entry_type", "server_result"),
            button=surface.get("button"), screen=surface.get("screen"),
            step="save" if outcome == "succeeded" else "fail",
            via=surface.get("via"), flow_id=flow_id,
        )
    except Exception:
        logger.warning("Setting result metric unavailable")

logger = logging.getLogger(__name__)


async def can_read_settings_history(admin_id: int) -> bool:
    from config import config
    from domain.settings.schema import get_setting_typed
    from services.access.role_registry import role_caps_key, role_enabled_key

    # Город в шапке менеджера закрывает журнал раньше, чем короткий путь ADMIN_IDS:
    # городской админ не читает историю владельца.
    if await db.get_staff_city(admin_id):
        return False
    if admin_id in config.ADMIN_IDS:
        return True
    from domain.access.assignments import load_access
    access = await load_access(admin_id)
    if access.scoped:
        return (access.allows("settings", "*") and access.allows("common", "*")
                and any(r.role == "owner" and r.scope == "*" and "settings" in rights
                        for r, rights in access.entries))
    if "owner" not in await db.get_staff_roles(admin_id):
        return False
    if await get_setting_typed(role_enabled_key("owner")) != "on":
        return False
    owner_caps = await get_setting_typed(role_caps_key("owner")) or []
    return "settings" in owner_caps


async def latest_settings_changes() -> list[tuple[str, int | None, str, str]]:
    """Последние десять правок и сбросов. Значения настроек экрану не нужны."""
    async with db._connect() as conn:
        async with conn.execute(
            "SELECT created_at, admin_id, action, setting_key FROM staff_audit "
            "WHERE action IN ('set', 'delete', 'revert') ORDER BY id DESC LIMIT 10"
        ) as cursor:
            return await cursor.fetchall()


async def latest_export_attempts() -> list[tuple[str, int | None, str, str | None, str | None]]:
    """Последние попытки отправки CSV, включая ещё не завершённые."""
    async with db._connect() as conn:
        async with conn.execute(
            "SELECT created_at, admin_id, setting_key, city, outcome FROM staff_audit "
            "WHERE action = 'export' ORDER BY id DESC LIMIT 10"
        ) as cursor:
            return await cursor.fetchall()


async def latest_role_changes() -> list[tuple[str, int | None, int | None, str, str, str | None]]:
    """Последние выдачи и отзывы ролей с областью действия в момент изменения."""
    async with db._connect() as conn:
        async with conn.execute(
            "SELECT created_at, admin_id, subject_id, action, setting_key, city FROM staff_audit "
            "WHERE action IN ('role_grant', 'role_revoke') ORDER BY id DESC LIMIT 10"
        ) as cursor:
            return await cursor.fetchall()


async def run_setting_hooks(key: str, *, reject_rules: bool = True, reschedule: bool = True) -> None:
    """Реакции бота на правку ключа. Зовётся и после записи из бота, и разборщиком очереди
    приложения (`settings_changed`): правка в приложении должна действовать так же сразу.
    Каждая реакция в своём try — сбой одной не отменяет остальные и не роняет запись."""
    from services.bot import bot_commands, bot_profile
    from services import daily_digest
    from services.comms import reminders
    from services.bot import menu_labels
    from services.applications import reject_rules_notify
    from services import scheduler
    from services.settings.reschedule import reschedule_for_setting

    hooks = [bot_profile.on_setting_written, bot_commands.on_setting_written,
             daily_digest.on_setting_written, reminders.on_setting_written,
             scheduler.on_setting_written, menu_labels.on_setting_written]
    if reschedule:
        hooks.append(reschedule_for_setting)
    if reject_rules:
        hooks.insert(0, reject_rules_notify.on_setting_written)
    for hook in hooks:
        try:
            await hook(key)
        except Exception as exc:  # noqa: BLE001 — реакция на правку не имеет права уронить запись
            logger.error("settings_audit: реакция на %r сорвалась: %s", key, exc)
    if key in MENU_BUTTON_KEYS:
        _start_menu_button_resync()


# Кнопку меню чата (иконка приложения у поля ввода) Telegram держит до новой установки: общую —
# для всех, и свою — у каждого, кто выбрал язык (`handlers/reg/reg_lang.py`), своя главнее общей.
# После правки подписи или включения/выключения приложения переставляются обе, в фоне: на пару
# тысяч делегатов это пара минут, сохранение настройки ждать их не должно.
#
# Один проход на процесс: новое сохранение отменяет идущий проход и начинает заново. Проход
# читает настройки в момент установки кнопки, поэтому побеждает последнее сохранение, а не тот
# из двух параллельных проходов, что закончил позже.
MENU_BUTTON_KEYS = frozenset({"miniapp_open_button", "miniapp_enabled", "miniapp_staff_only"})
_menu_resync_task = None

_RESYNC_RUNNING_NOTE = (
    "\n\n📱 Кнопка приложения у поля ввода обновится у всех делегатов в ближайшие минуты — "
    "у каждого на его языке."
)
_RESYNC_NOT_STARTED_NOTE = (
    "\n\n⚠️ Кнопку приложения у поля ввода сейчас переставить не удалось — у делегатов пока "
    "старая. Сохраните текст ещё раз через пару минут."
)


def after_save_note(key: str) -> str:
    """Строка менеджеру под «сохранено» для правки, которая доходит до делегатов не сразу:
    идёт ли перестановка кнопки меню чата или её не удалось начать."""
    if key not in MENU_BUTTON_KEYS:
        return ""
    task = _menu_resync_task
    return _RESYNC_RUNNING_NOTE if task is not None and not task.done() else _RESYNC_NOT_STARTED_NOTE


def _start_menu_button_resync() -> None:
    import asyncio

    global _menu_resync_task
    from services.scheduler import get_bot

    try:
        bot = get_bot()
    except RuntimeError:  # процесс без бота (тест, скрипт) — переставлять нечем
        logger.info("settings_audit: бота в процессе нет, кнопку меню чата не переставляю")
        return
    from handlers.settings.admin_miniapp import sync_all_chat_menu_buttons

    if _menu_resync_task is not None and not _menu_resync_task.done():
        _menu_resync_task.cancel()  # устаревший проход — новое сохранение начнёт заново
    _menu_resync_task = asyncio.get_running_loop().create_task(sync_all_chat_menu_buttons(bot))


async def run_setting_hooks_batch(keys: list[str], *, reject_rules: bool = True) -> None:
    """Хуки для пачки ключей, записанных одним действием (пресет типа события). Каждая реакция
    узкая — срабатывает только на «свои» ключи, повторные сообщения людям не рассылает.
    Автоотказ — исключение: он пересчитывает и пишет держателям права, поэтому зовётся ОДИН
    раз на пачку (`on_settings_written_batch`), а не по ключу; `reject_rules=False` — писатель
    уже сделал это сам (`reg_presets.apply_reg_preset`)."""
    unique = list(dict.fromkeys(keys))
    for key in unique:
        await run_setting_hooks(key, reject_rules=False, reschedule=False)
    # Перепланировка — одна на модуль и город за всю пачку, а не по ключу.
    from services.settings.reschedule import reschedule_for_settings

    try:
        await reschedule_for_settings(unique)
    except Exception as exc:  # noqa: BLE001 — реакция на правку не имеет права уронить запись
        logger.error("settings_audit: перепланировка пачки сорвалась: %s", exc)
    if reject_rules:
        from services.applications import reject_rules_notify

        await reject_rules_notify.on_settings_written_batch(list(keys))


class CommonSettingDenied(Exception):
    """Админ, привязанный к городу, пишет общий ключ (одно значение на все города). Записи нет;
    менеджеру показывает объяснение `on_common_setting_denied`
    (handlers/settings/admin_settings_global.py), зарегистрированный в `main.py` раньше общего
    обработчика ошибок. Исключение, а не `False`: хендлер, забывший проверить ответ, всё равно
    не дойдёт до «сохранено» и не перерисует экран как после успешной записи."""

    def __init__(self, admin_id: int | None, key: str):
        super().__init__(f"admin={admin_id}: общий ключ {key} — админ привязан к городу")
        self.admin_id = admin_id
        self.key = key


async def _deny_common_write(admin_id: int | None, key: str) -> None:
    """Третье назначение воронки: общее значение пишет только тот, кто видит все города
    (`settings_ops.can_write_common` — то же правило, что у приложения). Проверка здесь, на
    записи, а не в каждом хендлере: новый тумблер не сможет её забыть."""
    from domain.settings.ops import can_write_common, writes_common_value  # ленивый: ops тянет БД и config

    if writes_common_value(key) and not await can_write_common(admin_id):
        logger.warning(f"admin={admin_id} setting {key}: не записано — общий ключ, админ привязан к городу")
        raise CommonSettingDenied(admin_id, key)


_AUDIT_VALUE_LIMIT = 200
_SECRET_KEY_PARTS = ("token", "password", "secret", "credential")
_VALUE_CHANGED = "значение изменилось"


def _hides_setting_value(key: str) -> bool:
    folded = key.lower()
    return any(part in folded for part in _SECRET_KEY_PARTS)


def _audit_stored_value(key: str, value: str | None) -> str | None:
    """В журнал не кладём секрет и не кладём текст длиннее пары сотен символов."""
    if value is None:
        return None
    if _hides_setting_value(key):
        return _VALUE_CHANGED
    if len(value) > _AUDIT_VALUE_LIMIT:
        return value[:_AUDIT_VALUE_LIMIT]
    return value


async def _record_staff_setting(
    admin_id: int | None,
    action: str,
    key: str,
    old_value: str | None,
    new_value: str | None,
) -> None:
    """Строка журнала после уже успешной записи настройки. Ошибка здесь только в лог."""
    try:
        from services.infra.timeutil import msk_now

        async with db._connect() as conn:
            await conn.execute(
                "INSERT INTO staff_audit "
                "(created_at, admin_id, action, setting_key, old_value, new_value) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    msk_now().strftime("%Y-%m-%d %H:%M:%S"),
                    admin_id,
                    action,
                    key,
                    _audit_stored_value(key, old_value),
                    _audit_stored_value(key, new_value),
                ),
            )
            await conn.commit()
    except Exception as exc:  # noqa: BLE001 — журнал не откатывает и не роняет сохранение
        logger.error("settings_audit: журнал персонала не записал %s %r: %s", action, key, exc)


async def begin_export_audit(admin_id: int, city: str | None, export_kind: str) -> int:
    """Persist minimal export metadata before delivery; no data or file content is accepted."""
    from services.infra.timeutil import msk_now

    async with db._connect() as conn:
        cursor = await conn.execute(
            "INSERT INTO staff_audit "
            "(created_at, admin_id, action, setting_key, old_value, new_value, city, outcome) "
            "VALUES (?, ?, 'export', ?, NULL, NULL, ?, 'started')",
            (msk_now().strftime("%Y-%m-%d %H:%M:%S"), admin_id, export_kind, city),
        )
        await conn.commit()
        return cursor.lastrowid


async def finish_export_audit(audit_id: int, outcome: str) -> None:
    """Complete an export audit row. Uncertain transport outcomes stay explicitly unknown."""
    if outcome not in {"success", "failure", "unknown"}:
        raise ValueError("Invalid export outcome")
    try:
        async with db._connect() as conn:
            await conn.execute(
                "UPDATE staff_audit SET outcome = ? "
                "WHERE id = ? AND action = 'export' AND outcome = 'started'",
                (outcome, audit_id),
            )
            await conn.commit()
    except Exception as exc:  # noqa: BLE001 — do not log exception text or export data
        logger.error("settings_audit: export outcome update failed (%s)", type(exc).__name__)


class ExportDeliveryError(RuntimeError):
    """Файл в Telegram не подтверждён. outcome — failure или unknown, журнал уже записан."""

    def __init__(self, outcome: str):
        self.outcome = outcome
        super().__init__(f"CSV delivery failed ({outcome})")


def export_delivery_text(outcome: str) -> str:
    if outcome == "failure":
        return "Telegram не принял файл. Выгрузка не ушла. Попытка записана в журнал."
    return "Не удалось понять, дошёл ли файл. Попытка записана в журнал."


async def send_audited_export(send_document, document, caption, *, admin_id: int,
                              city: str | None, export_kind: str) -> bool:
    """Audit before invoking Telegram; an audit insert failure prevents file delivery."""
    try:
        audit_id = await begin_export_audit(admin_id, city, export_kind)
    except Exception as exc:  # noqa: BLE001 — no file may leave without a durable audit start
        logger.error("settings_audit: export start failed (%s)", type(exc).__name__)
        return False
    try:
        await send_document(document, caption=caption)
    except Exception as exc:
        from aiogram.exceptions import (
            TelegramBadRequest,
            TelegramConflictError,
            TelegramEntityTooLarge,
            TelegramForbiddenError,
            TelegramNotFound,
            TelegramRetryAfter,
            TelegramUnauthorizedError,
        )

        rejected = isinstance(exc, (
            TelegramBadRequest, TelegramConflictError, TelegramEntityTooLarge,
            TelegramForbiddenError, TelegramNotFound, TelegramRetryAfter, TelegramUnauthorizedError,
        ))
        outcome = "failure" if rejected else "unknown"
        await finish_export_audit(audit_id, outcome)
        # Transport exception strings may include request/user data. Preserve only the outcome.
        raise ExportDeliveryError(outcome) from None
    await finish_export_audit(audit_id, "success")
    return True


def _logged_setting_value(key: str, value: str | None) -> str:
    """Секрет настройки в журнал не пишется."""
    from domain.settings.schema import SETTINGS_SCHEMA

    base = key.split("__city__")[0]
    if (SETTINGS_SCHEMA.get(base) or {}).get("sensitive"):
        return "установлен" if value else "(снят)"
    if value is None:
        return "None"
    return repr(value)


async def set_setting_by_admin(admin_id: int | None, key: str, value: str) -> bool:
    await _deny_common_write(admin_id, key)
    logger.info(f"admin={admin_id} setting {key} <- {_logged_setting_value(key, value)}")
    previous = await db.get_setting(key)
    changed = previous != value
    try:
        await db.set_setting(key, value)
    except Exception:
        if changed:
            await _emit_setting_result(admin_id, "failed")
        raise
    await _record_staff_setting(admin_id, "set", key, previous, value)
    await run_setting_hooks(key)
    if key == "bot_name":
        # Имя бота ставится в Telegram ПОСЛЕ записи; отказ Telegram возвращает прежнее
        # значение (`revert_setting` ниже) и сообщает менеджеру — services/bot/bot_profile.py.
        from services.bot.bot_profile import after_name_saved_by_admin

        await after_name_saved_by_admin(admin_id, previous)
    if changed:
        await _emit_setting_result(admin_id, "succeeded")
    return changed


async def write_confirmed_setting_by_admin(
    admin_id: int, key: str, value: str | None, check: Callable[[], Awaitable[str | None]],
) -> str | None:
    """Сохранить подтверждённое значение с проверкой свежести и прав под блокировкой записи."""
    async def verify():
        if refusal := await check():
            return refusal
        await _deny_common_write(admin_id, key)
        return None

    refusal, previous = await db.write_setting_if_allowed(key, value, verify)
    if refusal is not None:
        return refusal
    action = "delete" if value is None else "set"
    logger.info("admin=%s setting %s <- %s", admin_id, key, _logged_setting_value(key, value))
    await _record_staff_setting(admin_id, action, key, previous, value)
    await run_setting_hooks(key)
    if previous != value:
        await _emit_setting_result(admin_id, "succeeded")
    return None


async def write_setting_logged(admin_id: int | None, key: str, value: str | None) -> bool:
    """Запись с автором в логе, но БЕЗ реакций бота: для веб-процесса Mini App, где бота и токена
    нет. Реакции (имя/описание бота, перепланировка джоб, кнопка меню) разбирает бот сам —
    вызывающий ставит в очередь `settings_changed` (`miniapp.outbox.enqueue`). `value=None` —
    сброс значения."""
    previous = await db.get_setting(key)
    changed = (previous is not None) if value is None else previous != value
    try:
        if value is None:
            logger.info(f"admin={admin_id} setting {key} <- (сброшено)")
            await db.delete_setting(key)
        else:
            logger.info(f"admin={admin_id} setting {key} <- {_logged_setting_value(key, value)}")
            await db.set_setting(key, value)
    except Exception:
        if changed:
            await _emit_setting_result(admin_id, "failed")
        raise
    if changed:
        await _emit_setting_result(admin_id, "succeeded")
    # Для истории правок из приложения достаточно метаданных, в том числе для секретных полей.
    await _record_staff_setting(admin_id, "delete" if value is None else "set", key, None, None)
    return changed


async def revert_setting(admin_id: int | None, key: str, previous: str | None) -> None:
    """Откат значения после отказа внешней стороны (Telegram не принял имя бота). Без
    реакций на правку: возвращается то, что уже действовало."""
    logger.info(
        f"admin={admin_id} setting {key} <- {_logged_setting_value(key, previous)} "
        "(откат: Telegram не принял)"
    )
    if previous is None:
        await db.delete_setting(key)
    else:
        await db.set_setting(key, previous)
    await _record_staff_setting(admin_id, "revert", key, None, None)


async def delete_setting_by_admin(admin_id: int | None, key: str) -> None:
    await _deny_common_write(admin_id, key)  # сброс общего ключа меняет его всем городам
    logger.info(f"admin={admin_id} setting {key} <- (сброшено)")
    previous = await db.get_setting(key)
    await db.delete_setting(key)
    await _record_staff_setting(admin_id, "delete", key, previous, None)
    await run_setting_hooks(key)
