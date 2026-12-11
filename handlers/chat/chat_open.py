"""Входы ?start=chatcity|chatrating|chatclean|chatreconcile.

Это не форумные DEEPLINKS. Экраны те же, что кнопки раздела «Чат города» в боте.
Сверка состава зовёт Telegram, поэтому тесты её не запускают.
"""
from __future__ import annotations

from handlers.reg.start_payload import CHAT_STARTS

_DENY = "Этот экран доступен только с правом настроек."


async def try_chat_deeplink(message, args: str | None) -> bool:
    token = (args or "").strip()
    if token not in CHAT_STARTS:
        return False
    from handlers.access.admin_caps import has_capability
    if not await has_capability(message.from_user.id, "settings"):
        await message.answer(_DENY)
        return True
    if token == "chatcity":
        from handlers.chat.admin_city_chat import render_city_chat_screen
        text, kb = await render_city_chat_screen(message.from_user.id)
    elif token == "chatrating":
        from handlers.chat.admin_chat_rating import render_chat_rating_screen
        text, kb = await render_chat_rating_screen(message.from_user.id)
    elif token == "chatclean":
        from handlers.chat.admin_chat_cleanup import render_chat_cleanup_screen
        text, kb = await render_chat_cleanup_screen(message.from_user.id)
    else:
        await _open_reconcile(message)
        return True
    await message.answer(text, parse_mode="HTML", reply_markup=kb)
    return True


async def _open_reconcile(message) -> None:
    from services import chat_tracking
    from services.infra.background import spawn
    if not await chat_tracking.bound_chats():
        await message.answer(
            "Чат делегатов не подключён — добавьте бота в группу делегатов администратором.",
        )
        return
    if not chat_tracking.claim_reconcile():
        await message.answer("Сверка уже идёт — итог придёт сюда, в личку.")
        return
    await message.answer("🔄 Сверяю состав чата, это займёт до пары минут — пришлю итог сюда.")
    from handlers.chat.admin_chat_cleanup import _reconcile_and_report
    spawn(_reconcile_and_report(message.bot, message.from_user.id))
