"""Настройка доставки заявок и подтверждение изменения её области."""
import html as html_module
from dataclasses import dataclass
from secrets import token_urlsafe
from time import monotonic

from aiogram import types
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database.db import _connect, get_setting, settings_snapshot
from domain.access.assignments import read_access
from domain.cities import ADMIN_CITY_KEY_PREFIX, ALL_CITIES, admin_selected_city, city_label, get_setting_typed_for_city, per_city_key
from domain.settings.ops import can_write_common, per_city_visible_codes
from domain.settings.schema import get_setting_typed, option_label
from handlers.access.admin_caps import resolve_capabilities
from services.settings.audit import write_confirmed_setting_by_admin
from shared.staff_access import role_caps_key, role_enabled_key


_PENDING_NOTIFY_MODE = "pending_notify_mode"


def _pending_notify_key(header_code: str | None) -> str | None:
    if header_code in (None, ALL_CITIES):
        return _PENDING_NOTIFY_MODE
    return per_city_key(_PENDING_NOTIFY_MODE, header_code)


async def _can_edit_pending_notify(admin_id: int, header_code: str | None) -> bool:
    if header_code not in (None, ALL_CITIES):
        return "settings" in await resolve_capabilities(admin_id, city=header_code) and (
            header_code in await per_city_visible_codes(admin_id)
        )
    return (
        "settings" in await resolve_capabilities(admin_id, city=ALL_CITIES)
        and await can_write_common(admin_id)
    )


def _pending_notify_label(mode: str) -> str:
    return option_label(_PENDING_NOTIFY_MODE, "instant" if mode == "instant" else "batched")


async def pending_notify_section_text(header_code: str | None) -> str:
    is_city = header_code not in (None, ALL_CITIES)
    async with settings_snapshot():
        mode = await get_setting_typed_for_city(_PENDING_NOTIFY_MODE, header_code)
        key = _pending_notify_key(header_code)
        own = is_city and key and await get_setting(key)
        scope = html_module.escape(await city_label(header_code)) if is_city else "Общий режим"
        origin = "свой режим" if own else "наследует общий режим"
        suffix = f" ({origin})" if is_city else ""
        interval = await get_setting_typed("pending_reminder_interval")
        enabled = await get_setting_typed("pending_reminder_enabled") != "off"
        delivery = await get_setting_typed_for_city("reg_submit_notify_mode", header_code)
        pause = await get_setting_typed_for_city("reg_submit_digest_minutes", header_code)
        cap = await get_setting_typed_for_city("reg_submit_digest_max_minutes", header_code)
        format_value = await get_setting_typed_for_city("reg_submit_notify_format", header_code)

    cap_text = f"предел {cap} мин от первой заявки" if cap else "без предела"
    format_text = option_label("reg_submit_notify_format", format_value)
    if mode != "instant":
        digest_status = "не действует для заявок на рассмотрении при режиме «Сводкой по таймеру»"
        format_status = digest_status
    elif delivery == "digest":
        digest_status = "действует для новых заявок"
        format_status = "не действует при отправке сводкой после паузы"
    else:
        digest_status = "не действует при отправке по одной"
        format_status = "действует при отправке по одной"

    timer = f"общий интервал {interval} с"
    if not enabled:
        timer += " (сводка выключена)"
    if mode != "instant":
        active = "Для ожидающих заявок выбран общий таймер; настройка сообщений по одной или пачкой их не меняет."
        step = "Чтобы выбирать отправку по одной или пачкой, нажмите «Изменить" + (
            " для города»" if is_city else " общий режим»"
        ) + " и подтвердите «О каждой», если кнопка доступна."
    elif delivery == "digest":
        active = (
            "Для ожидающих заявок выбрана пачка: отсчёт паузы начинается заново после каждой заявки; "
            "предел отсчитывается от первой неотправленной заявки. 0 означает без предела."
        )
        step = "Чтобы получать анкеты по одной, переключите «Сообщения о каждой заявке» на «По одной»."
    else:
        active = "Для ожидающих заявок выбрана отправка по одной. Полная анкета содержит ответы; краткая — основные сведения."
        step = "Для полной анкеты откройте «Тексты и настройки» → «Формат уведомления о заявке» → «Полная анкета»."
    return (
        f"<b>{scope}</b> • заявки на рассмотрении: <b>{_pending_notify_label(mode)}</b>{suffix}\n"
        f"• Остаток очереди: {timer}.\n"
        f"• Сводка после паузы: {pause} мин, {cap_text} ({digest_status}).\n"
        f"• Отдельные анкеты: {format_text} ({format_status}).\n\n"
        f"{active}\n{step}\n"
        "Пауза и формат — в «Тексты и настройки»; предел — «Правила автоотказа» → «Отчётность». "
        "После изменения вернитесь сюда и проверьте режим и значения."
    )


async def pending_notify_rows(admin_id: int, header_code: str | None) -> list[list[InlineKeyboardButton]]:
    if not await _can_edit_pending_notify(admin_id, header_code):
        return []
    is_city = header_code not in (None, ALL_CITIES)
    scope = header_code if header_code is not None else "-"
    title = "Изменить для города" if is_city else "Изменить общий режим"
    rows = [[InlineKeyboardButton(text=f"🔔 {title}", callback_data=f"settings_notify:change:{scope}")]]
    if is_city and await get_setting(_pending_notify_key(header_code)):
        rows.append([InlineKeyboardButton(
            text="↩️ Наследовать общий режим", callback_data=f"settings_notify:reset:{scope}",
        )])
    return rows


@dataclass(frozen=True)
class _PendingNotifyRevision:
    access_version: str
    settings_rows: tuple[tuple[str, int], ...]
    audit_id: int | None


@dataclass(frozen=True)
class _PendingNotifyConfirmation:
    token: str
    header: str | None
    key: str
    current: tuple[str | None, str, str]
    revision: _PendingNotifyRevision
    target: str | None
    expires_at: float


_pending_notify_confirmations: dict[tuple[int, int, int], _PendingNotifyConfirmation] = {}
_PENDING_NOTIFY_EXPIRED = "Подтверждение устарело. Снова откройте «Заявки» и выберите режим."


async def _pending_notify_revision(admin_id: int, key: str) -> _PendingNotifyRevision:
    """Записи реестра меняют rowid при замене, аудит хранит удаление и повторную выдачу."""
    async with _connect() as conn:
        await conn.execute("BEGIN")
        access = await read_access(conn, admin_id)
        keys = {key, _PENDING_NOTIFY_MODE, "event_city_enabled", f"{ADMIN_CITY_KEY_PREFIX}{admin_id}"}
        for assignment, _ in access.entries:
            keys.update((role_caps_key(assignment.role), role_enabled_key(assignment.role)))
        placeholders = ", ".join("?" for _ in keys)
        settings_rows = await conn.execute_fetchall(
            f"SELECT key, rowid FROM bot_settings WHERE key IN ({placeholders}) ORDER BY key", tuple(keys),
        )
        history = await conn.execute_fetchall(
            "SELECT MAX(id) FROM staff_audit "
            "WHERE (setting_key IN (?, ?) AND action IN ('set', 'delete', 'revert')) "
            "OR (subject_id = ? AND action IN ('role_grant', 'role_revoke'))",
            (key, _PENDING_NOTIFY_MODE, admin_id),
        )
    return _PendingNotifyRevision(access.version, tuple(settings_rows), history[0][0])


async def _pending_notify_values(key: str, header: str | None) -> tuple[str | None, str, str]:
    async with settings_snapshot():
        return (
            await get_setting(key),
            await get_setting_typed_for_city(_PENDING_NOTIFY_MODE, header),
            await get_setting_typed(_PENDING_NOTIFY_MODE),
        )


async def _return_to_pending_notify(callback: types.CallbackQuery) -> None:
    from handlers.settings.admin_sections import settings_return_screen

    text, kb = await settings_return_screen(
        callback.from_user.id, callback_data="settings_toggle_notify",
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)


async def handle_pending_notify_action(callback: types.CallbackQuery):
    parts = callback.data.split(":")
    if len(parts) != 3 or callback.message is None or not hasattr(callback.message, "edit_text"):
        return await callback.answer(_PENDING_NOTIFY_EXPIRED, show_alert=True)
    _, action, payload = parts
    admin_id = callback.from_user.id
    message_key = (admin_id, callback.message.chat.id, callback.message.message_id)
    now = monotonic()

    if action in ("apply", "cancel"):
        change = _pending_notify_confirmations.get(message_key)
        if not change or change.token != payload:
            return await callback.answer(_PENDING_NOTIFY_EXPIRED, show_alert=True)
        # Consume before the first await so a repeated tap cannot write while this one is running.
        del _pending_notify_confirmations[message_key]
        if change.expires_at <= now:
            return await callback.answer(_PENDING_NOTIFY_EXPIRED, show_alert=True)
        if action == "cancel":
            await callback.answer("Изменение отменено.")
            return await _return_to_pending_notify(callback)

        async def verify():
            if await admin_selected_city(admin_id) != change.header:
                return "Шапка изменилась. Подтвердите заново."
            if not await _can_edit_pending_notify(admin_id, change.header):
                return "Для этой области нет права редактирования."
            if change.current != await _pending_notify_values(change.key, change.header):
                return "Режим уже изменился. Подтвердите заново."
            if change.revision != await _pending_notify_revision(admin_id, change.key):
                return "Права, область или режим менялись. Подтвердите заново."
            return None

        refusal = await write_confirmed_setting_by_admin(admin_id, change.key, change.target, verify)
        await callback.answer(
            refusal or "Сохранено. Фактический режим показан в «Заявках».", show_alert=True,
        )
        return await _return_to_pending_notify(callback)

    if action not in ("change", "reset"):
        return await callback.answer(_PENDING_NOTIFY_EXPIRED, show_alert=True)
    header = await admin_selected_city(admin_id)
    if payload != (header if header is not None else "-"):
        return await callback.answer("Шапка изменилась. Откройте «Заявки» заново.", show_alert=True)
    key = _pending_notify_key(header)
    if not key or not await _can_edit_pending_notify(admin_id, header):
        return await callback.answer("Для этой области нет права редактирования.", show_alert=True)
    revision = await _pending_notify_revision(admin_id, key)
    current = await _pending_notify_values(key, header)
    raw, mode, common = current
    if action == "reset" and (key == _PENDING_NOTIFY_MODE or not raw):
        return await callback.answer("У города нет своего режима для сброса.", show_alert=True)

    if key == _PENDING_NOTIFY_MODE:
        scope = "Общий режим"
        note = "Значение получат города, которые наследуют общий режим."
    else:
        scope = html_module.escape(await city_label(header))
        note = "Сохранится собственный режим города."
    target = "batched" if mode == "instant" else "instant"
    if action == "reset":
        target = None
        note = "Город снова будет наследовать общий режим."
    text = (
        f"<b>{scope}</b> • уведомления о заявках на рассмотрении\n\n"
        f"Сейчас: {_pending_notify_label(mode)}\n"
        f"После сохранения: <b>{_pending_notify_label(target or common)}</b>\n\n{note}"
    )
    token = token_urlsafe(12)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"settings_notify:apply:{token}")],
        [InlineKeyboardButton(text="← Отмена", callback_data=f"settings_notify:cancel:{token}")],
    ])
    for existing, pending in list(_pending_notify_confirmations.items()):
        if pending.expires_at <= now or (existing[0] == admin_id and pending.key == key):
            del _pending_notify_confirmations[existing]
    _pending_notify_confirmations[message_key] = _PendingNotifyConfirmation(
        token, header, key, current, revision, target, now + 300,
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()
