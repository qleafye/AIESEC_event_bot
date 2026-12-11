"""Повтор только тем, кто заблокировал бота. Не слепая повторная рассылка."""
import logging

from aiogram import Bot, F, types

from database.db import attempt_ids_in_state, get_broadcast
from handlers.admin import router
from services.comms.broadcast_scope import restrict_to_sender_city
from services.infra.background import spawn as _spawn

logger = logging.getLogger(__name__)

# INVARIANT (13-01 cap-test): каждый `@router.*` декоратор ниже — в ОДНУ строку.


@router.callback_query(F.data.startswith("bc_retry:"))
async def bc_retry(callback: types.CallbackQuery, bot: Bot):
    try:
        bid = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректные данные.", show_alert=True)
        return
    row = await get_broadcast(bid)
    if not row:
        await callback.answer("Рассылка не найдена.", show_alert=True)
        return
    ids = await attempt_ids_in_state(bid, "blocked")
    ids = await restrict_to_sender_city(callback.from_user.id, ids)
    if not ids:
        await callback.answer("Некому повторять: блокировавших бота в вашей зоне нет.", show_alert=True)
        return
    await callback.answer("Повторяю только тем, кто блокировал бота.")

    async def _run(broadcast_id=bid, chat_ids=list(ids), actor=callback.from_user.id):
        from services.comms.broadcast_retry import retry_blocked

        result = await retry_blocked(bot, broadcast_id, chat_ids)
        logger.info(
            "broadcast %s retry by %s: %s", broadcast_id, actor, result,
        )
        if result.get("missing_payload"):
            text = f"Повтор #{broadcast_id} нечем отправить: снимок рассылки не сохранился."
        elif result.get("mutable_content"):
            text = (
                f"Повтор #{broadcast_id}: снимок текста или вложения не зафиксирован, "
                "повтор не отправлен."
            )
        elif result.get("not_finished"):
            text = f"Повтор #{broadcast_id} не отправлен: рассылка ещё идёт или отозвана."
        else:
            text = (
                f"Повтор #{broadcast_id}: доставлено {result['delivered']}, "
                f"снова недоступно {result['blocked']}."
            )
            if result.get("uncertain"):
                text += " Исход неизвестен, требуется сверка. Дальше сам не повторяю."
            skipped = int(result.get("skipped") or 0)
            if skipped:
                text += f" Пропущено {skipped}: сейчас им писать нельзя."
        try:
            await bot.send_message(actor, text)
        except Exception:
            logger.warning("broadcast %s: автору не ушёл итог повтора", broadcast_id, exc_info=True)

    _spawn(_run())
