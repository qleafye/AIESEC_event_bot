"""Обновление устаревшей клавиатуры NatCo без записи ответа о посещении."""
from aiogram import F
from aiogram.filters import StateFilter
from aiogram.types import Message

from handlers.user_actions import router
from keyboards.builders import COMING_NO_EN, COMING_YES_EN, MENU_TEXTS, get_main_menu_kb

OLD_LABELS = MENU_TEXTS["coming_reply"]
EN_LABELS = {COMING_YES_EN, COMING_NO_EN}


@router.message(StateFilter(None), F.chat.type == "private", F.text.in_(OLD_LABELS))
async def obsolete_reply_button(message: Message) -> None:
    text = (
        "The menu has been updated."
        if message.text in EN_LABELS
        else "Меню обновлено."
    )
    await message.answer(text, reply_markup=await get_main_menu_kb(message.from_user.id))
