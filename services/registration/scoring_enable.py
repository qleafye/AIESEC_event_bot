"""Включение автобалла: старые заявки не пересчитываются молча.

Новые заявки получают балл сразу. Уже поданные без балла в текущем сезоне
организатор либо оставляет как есть, либо пересчитывает явной кнопкой.
Прошлый сезон эта кнопка не трогает.
"""
from __future__ import annotations

import aiosqlite

from database import db
from domain.regform.engine import answers_from_user_row, compute_score, scoring_rules
from domain.settings.schema import get_setting_typed

_KEY = "reg_scoring_enabled"
_PREFIX = "toggle_reg_scoring_enabled"

_UNSCORED = """
    {select}
    FROM users
    WHERE score IS NULL
      AND (
            (? = '' AND (season IS NULL OR TRIM(COALESCE(season, '')) = ''))
         OR (? != '' AND (
                season IS NULL OR TRIM(COALESCE(season, '')) = '' OR season = ?
            ))
      )
"""


async def _event_season() -> str:
    return str(await get_setting_typed("event_season") or "").strip()


def _rules_city(raw) -> str | None:
    text = str(raw or "").strip()
    if text in ("", "-"):
        return None
    return text


async def count_unscored_current_season() -> int:
    season = await _event_season()
    async with db._connect() as conn:
        cursor = await conn.execute(
            _UNSCORED.format(select="SELECT COUNT(*)"), (season, season, season),
        )
        row = await cursor.fetchone()
    return int(row[0]) if row and row[0] else 0


async def rescore_unscored_current_season() -> int:
    """Балл только у заявок текущего сезона, где score ещё NULL."""
    season = await _event_season()
    async with db._connect() as conn:
        conn.row_factory = aiosqlite.Row
        cursor = await conn.execute(
            _UNSCORED.format(select="SELECT *"), (season, season, season),
        )
        rows = [dict(row) for row in await cursor.fetchall()]
    rules_by_city: dict = {}
    written = 0
    for user in rows:
        city = _rules_city(user.get("event_city"))
        if city not in rules_by_city:
            rules_by_city[city] = await scoring_rules(city)
        score, is_it = compute_score(answers_from_user_row(user), rules_by_city[city])
        changed = await db.update_user_answers(
            int(user["telegram_id"]),
            {"score": int(score), "is_it_3plus": int(bool(is_it))},
            allowed_columns=["score", "is_it_3plus"],
        )
        if changed:
            written += 1
    return written


async def _return(callback, note: str) -> None:
    from handlers.settings.admin_sections import settings_return_screen

    await callback.answer(note, show_alert=True)
    text, kb = await settings_return_screen(callback.from_user.id, callback_data=_PREFIX)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)


async def present_scoring_toggle(callback) -> None:
    """Тумблер автобалла. Запись «вкл» при живых заявках без балла — только после выбора объёма."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    from services.settings.audit import set_setting_by_admin

    data = callback.data or ""
    suffix = data[len(_PREFIX):]
    if suffix.startswith(":"):
        suffix = suffix[1:]
    elif suffix:
        suffix = "unknown"
    admin_id = callback.from_user.id
    current_on = bool(await get_setting_typed(_KEY))

    if suffix == "cancel":
        await _return(callback, "Автобалл не включён. Старые заявки не менялись.")
        return
    if suffix == "unknown":
        await _return(callback, "Кнопка устарела — откройте раздел ещё раз")
        return
    if suffix in ("keep", "season"):
        # Отказ городскому менеджеру — до пересчёта и до правки сообщения.
        await set_setting_by_admin(admin_id, _KEY, "on")
        if suffix == "season":
            count = await rescore_unscored_current_season()
            note = (
                f"Автобалл включён. Пересчитано в этом сезоне: {count}. "
                "Прошлые сезоны не менялись."
            )
        else:
            note = "Автобалл включён. Старые заявки без балла не пересчитаны."
        await _return(callback, note)
        return
    if current_on:
        await set_setting_by_admin(admin_id, _KEY, "off")
        await _return(callback, "Автобалл: ❌ Выкл")
        return
    pending = await count_unscored_current_season()
    if pending == 0:
        await set_setting_by_admin(admin_id, _KEY, "on")
        await _return(callback, "Автобалл включён. Новые заявки получат балл.")
        return
    text = (
        "Автобалл включится для новых заявок. "
        f"Уже поданных без балла в этом сезоне: {pending}. "
        "Прошлые сезоны не пересчитываются."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Только новые заявки", callback_data=f"{_PREFIX}:keep")],
        [InlineKeyboardButton(text="Пересчитать этот сезон", callback_data=f"{_PREFIX}:season")],
        [InlineKeyboardButton(text="Не включать", callback_data=f"{_PREFIX}:cancel")],
    ])
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()
