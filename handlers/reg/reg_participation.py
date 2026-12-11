"""«Передумал участвовать» на /start уже поданной анкеты.

Хендлер висит на `user_actions.router` (хвостовой импорт). `handlers.registration`
здесь не импортируется: этот модуль грузится, пока `user_actions` ещё инициализируется,
а registration уже импортировал user_actions-соседей через пакет.
"""
from __future__ import annotations

import logging

from aiogram import F, types
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from handlers.i18n import reg_i18n
from handlers.user_actions import router
from keyboards.builders import get_main_menu_kb
from services.registration.participation_withdraw import (
    ASK,
    BUTTON,
    INTRO,
    NO,
    YES,
    NotSubmitted,
    notify_organizers,
    open_request,
    view,
)

logger = logging.getLogger(__name__)


def _status_line(req: dict) -> str:
    line = req.get("status_label") or ""
    answer = str(req.get("answer_text") or "").strip()
    if answer:
        return f"{line}\n{answer}"
    return line


async def offer_participation_withdraw(message: types.Message, user: dict | None) -> None:
    """Второе сообщение после приветствия. Неподанную заявку не трогает."""
    from database.db import get_setting
    from domain.regform.engine import has_submitted_anketa

    if not user:
        return
    try:
        raw = await get_setting("event_season")
        season = (raw or "").strip() or None
        if not has_submitted_anketa(user, season):
            return
    except Exception:
        logger.exception("participation withdraw: eligibility failed")
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=BUTTON, callback_data="part_withdraw:ask"),
    ]])
    await reg_i18n.say(message, INTRO, reply_markup=kb)
    try:
        req = await view(user.get("telegram_id"))
    except Exception:
        logger.exception(
            "participation withdraw: status lookup failed for %s", user.get("telegram_id"),
        )
        return
    if req:
        await reg_i18n.say(message, _status_line(req))


async def offer_submitted_edit_resume(message: types.Message, user: dict | None, draft: dict) -> None:
    """Черновик правки по-прежнему предлагает продолжить. Запрос на отказ — рядом."""
    from handlers.reg.reg_resume import offer_resume

    await offer_resume(message, draft)
    await offer_participation_withdraw(message, user)


@router.callback_query(F.data.startswith("part_withdraw:"))
async def part_withdraw(callback: types.CallbackQuery):
    await callback.answer()
    data = callback.data or ""
    action = data.split(":", 1)[1] if ":" in data else ""
    message = callback.message
    uid = callback.from_user.id
    if action == "ask":
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=YES, callback_data="part_withdraw:yes")],
            [InlineKeyboardButton(text=NO, callback_data="part_withdraw:no")],
        ])
        await reg_i18n.say(message, ASK, reply_markup=kb)
        return
    if action == "no":
        await reg_i18n.say(message, NO, reply_markup=await get_main_menu_kb(uid))
        return
    if action == "status":
        req = await view(uid)
        if req:
            await reg_i18n.say(message, _status_line(req))
        else:
            await reg_i18n.say(message, INTRO)
        return
    if action != "yes":
        return
    try:
        opened = await open_request(uid)
    except NotSubmitted:
        return
    if opened["created"]:
        try:
            sent = await notify_organizers(
                callback.bot, uid, opened["question_id"],
                username=getattr(callback.from_user, "username", None),
            )
        except Exception:
            logger.exception("participation withdraw: notify failed for %s", uid)
            sent = 0
        if sent == 0:
            logger.warning("participation withdraw: nobody notified for %s", uid)
    await reg_i18n.say(message, opened["text"], reply_markup=await get_main_menu_kb(uid))
    req = await view(uid)
    if req:
        await reg_i18n.say(message, _status_line(req))
