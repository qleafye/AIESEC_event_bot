"""Журнал последних правок настроек для владельца события."""
from html import escape

from aiogram import F, types
from aiogram.enums import ChatType
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database import db
from domain.cities import ALL_CITIES, PER_CITY_SEP, city_labels_map
from domain.settings.schema import SETTINGS_SCHEMA
from handlers.admin import router
from services.access.person_label import masked_person_id
from services.access.role_registry import ROLES
from services.settings.audit import (
    can_read_settings_history, latest_export_attempts, latest_role_changes, latest_settings_changes,
)


def _actor_name(actor: int | None, names: dict) -> str:
    if actor is None:
        return "Автор не указан"
    return names.get(actor) or masked_person_id(actor)


def _label(text: str, limit: int) -> str:
    line = " ".join(text.split())
    return escape(line if len(line) <= limit else line[:limit - 1] + "…")


async def history_text() -> str:
    lines = ["<b>Журнал изменений настроек</b>", "Последние 10 правок по всем городам · время МСК"]
    changes = await latest_settings_changes()
    if not changes:
        return "\n".join([*lines, "", "Пока нет записей об изменении настроек."])

    names = await db.get_display_names([actor for _, actor, _, _ in changes])
    cities = await city_labels_map()
    for when, actor, action, key in changes:
        # Историческая запись сохраняет код даже после удаления города из справочника.
        base, sep, code = key.rpartition(PER_CITY_SEP)
        setting = base if sep else key
        scope = cities.get(code, code) if sep else "Общая настройка"
        title = SETTINGS_SCHEMA.get(setting, {}).get("label") or setting
        who = _actor_name(actor, names)
        change = {"set": "Изменение", "delete": "Сброс", "revert": "Откат"}[action]
        lines.extend([
            "", f"<b>{_label(title, 80)}</b> · {_label(scope, 32)}",
            f"{escape(when)} · {change} · {_label(who, 48)}",
        ])
    return "\n".join(lines)


async def export_history_text() -> str:
    lines = ["<b>История выгрузок</b>", "Последние 10 попыток по всем городам · время МСК"]
    attempts = await latest_export_attempts()
    if not attempts:
        return "\n".join([*lines, "", "Пока нет записей о выгрузках."])

    names = await db.get_display_names([actor for _, actor, _, _, _ in attempts])
    cities = await city_labels_map()
    kinds = {
        "users_csv": "База пользователей",
        "participants_csv": "Список участников",
        "partner_csv": "Партнёрская выгрузка",
    }
    outcomes = {
        "started": "Попытка начата",
        "success": "Telegram принял файл",
        "failure": "Telegram отклонил отправку",
        "unknown": "Результат отправки неизвестен",
    }
    sheet_outcomes = {
        "started": "Попытка начата",
        "success": "Таблица обновлена",
        "failure": "Выгрузка не состоялась",
        "unknown": "Результат записи в таблицу неизвестен",
    }
    for when, actor, kind, city, outcome in attempts:
        scope = "Все города" if not city or city == ALL_CITIES else cities.get(city, city)
        who = _actor_name(actor, names)
        if kind and kind.startswith("msp_survey_sheet:"):
            label = f"Таблица выборов МСП · анкета №{kind.split(':', 1)[1]}"
            result = sheet_outcomes.get(outcome, "Результат не указан")
        else:
            label = kinds.get(kind, "Вид CSV не указан")
            result = outcomes.get(outcome, "Результат не указан")
        lines.extend([
            "", f"<b>{_label(label, 80)}</b> · {_label(scope, 32)}",
            f"{_label(when, 24)} · {_label(who, 48)} · {result}",
        ])
    return "\n".join(lines)


def _role_person(user_id: int | None, names: dict[int, str]) -> str:
    if user_id is None:
        return "Не указан"
    name = names.get(user_id)
    return _label(name, 32) if name else _label(masked_person_id(user_id), 32)


async def role_history_text() -> str:
    lines = ["<b>История ролей</b>", "Последние 10 изменений по всем городам · время МСК"]
    changes = await latest_role_changes()
    if not changes:
        return "\n".join([*lines, "", "Пока нет записей о выдаче или отзыве ролей."])

    ids = [person for _, actor, subject, *_ in changes for person in (actor, subject)]
    names = await db.get_display_names(ids)
    cities = await city_labels_map()
    for when, actor, subject, action, role, city in changes:
        scope = "Все города" if not city or city == ALL_CITIES else cities.get(city, city)
        title = ROLES.get(role, {}).get("label") or role or "Роль не указана"
        change = "Роль выдана" if action == "role_grant" else "Роль отозвана"
        lines.extend([
            "", f"<b>{change}</b> · {_label(title, 32)} · {_label(scope, 28)}",
            _label(when, 24),
            f"Инициатор: {_role_person(actor, names)}",
            f"Получатель: {_role_person(subject, names)}",
        ])
    return "\n".join(lines)


async def _can_show_history(callback: types.CallbackQuery) -> bool:
    if (callback.message is None or callback.message.chat.type != ChatType.PRIVATE
            or not await can_read_settings_history(callback.from_user.id)):
        await callback.answer("Журнал доступен владельцу в личном чате.", show_alert=True)
        return False
    return True


@router.callback_query(F.data == "admin_settings_history")
async def show_settings_history(callback: types.CallbackQuery):
    if not await _can_show_history(callback):
        return
    exports = InlineKeyboardButton(text="Выгрузки", callback_data="admin_export_history")
    roles = InlineKeyboardButton(text="История ролей", callback_data="admin_role_history")
    back = InlineKeyboardButton(text="← Управление", callback_data="admin_sec:manage")
    await callback.message.edit_text(
        await history_text(), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[exports], [roles], [back]])
    )
    await callback.answer()


@router.callback_query(F.data == "admin_export_history")
async def show_export_history(callback: types.CallbackQuery):
    if not await _can_show_history(callback):
        return
    back = InlineKeyboardButton(text="← Журнал изменений настроек", callback_data="admin_settings_history")
    await callback.message.edit_text(
        await export_history_text(), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[back]])
    )
    await callback.answer()


@router.callback_query(F.data == "admin_role_history")
async def show_role_history(callback: types.CallbackQuery):
    if not await _can_show_history(callback):
        return
    back = InlineKeyboardButton(text="← Журнал изменений настроек", callback_data="admin_settings_history")
    await callback.message.edit_text(
        await role_history_text(), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[back]])
    )
    await callback.answer()
