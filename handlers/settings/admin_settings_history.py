"""Журнал последних правок настроек для владельца события."""
from html import escape

from aiogram import F, types
from aiogram.enums import ChatType
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database import db
from domain.cities import PER_CITY_SEP, city_labels_map
from domain.settings.schema import SETTINGS_SCHEMA
from handlers.admin import router
from services.settings.audit import can_read_settings_history, latest_settings_changes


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
        who = names.get(actor) or (f"ID {actor}" if actor is not None else "Автор не указан")
        change = {"set": "Изменение", "delete": "Сброс", "revert": "Откат"}[action]
        lines.extend([
            "", f"<b>{_label(title, 80)}</b> · {_label(scope, 32)}",
            f"{escape(when)} · {change} · {_label(who, 48)}",
        ])
    return "\n".join(lines)


@router.callback_query(F.data == "admin_settings_history")
async def show_settings_history(callback: types.CallbackQuery):
    if (callback.message is None or callback.message.chat.type != ChatType.PRIVATE
            or not await can_read_settings_history(callback.from_user.id)):
        await callback.answer("Журнал доступен владельцу в личном чате.", show_alert=True)
        return
    back = InlineKeyboardButton(text="← Управление", callback_data="admin_sec:manage")
    await callback.message.edit_text(
        await history_text(), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[back]])
    )
    await callback.answer()
