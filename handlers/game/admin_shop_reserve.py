"""«🛍 Магазин баллов»: брони делегатов на стойке — тумблер «Бронь делегатом», выдача по коду,
карточка брони, выдача и отмена чужой брони.

INVARIANT: каждый @router.* — декоратор в ОДНУ строку (golden-снапшот роутеров читает их построчно).

Делегат бронирует сам (handlers/game/shop_delegate.py), баллы списаны сразу; здесь бронь только
выдают («✅ Выдать бронь» — атомарно, второй тап ничего не выдаёт) или отменяют с подтверждением
(баллы и остаток возвращаются). Карточка брони — `services.game.shop_card.reservation_card`, та же,
что приходит волонтёру после скана QR брони в сканере Mini App.

Шов `handlers/game/admin_shop.py`: хендлеры на общем `admin.router`, импорт хвостом admin_shop.
Колбэки — под префиксом `shp_*`, состояние — `ShopAdmin.code`: право `moderate_game` уже
выдаётся записями ADMIN_CAPS магазина, новых записей не нужно."""
from __future__ import annotations

import html
import logging

from aiogram import F, types
from aiogram.fsm.context import FSMContext

from database import shop_db
from database.db import get_balance
from domain.settings.schema import get_setting_typed
from handlers.game.admin_shop import (
    _edit_or_answer, _kb, _keep, _kept, _origin_of, _plain, _resync, _tag, _tag_rows, _who,
    home_text_kb, router, shop_title,
)
from handlers.states import ShopAdmin
from services.game.shop_card import reservation_card
from services.infra.ru_plural import agree_placeholder
from shared.tg_id_mask import mask_telegram_id, mask_telegram_id_in_text

logger = logging.getLogger(__name__)

_GONE = "Эта бронь уже выдана или отменена — второй раз не выдаём."


def _already_text(sale: dict) -> str:
    return f"Уже выдано: бронь {sale.get('pickup_code') or ''} — второй раз не выдаём."


async def _issued(sale_id: int) -> dict | None:
    sale = await shop_db.get_sale(sale_id)
    if sale and sale.get("status") == shop_db.STATUS_ISSUED and not sale.get("undone_at"):
        return sale
    return None
def _to_home(origin: str) -> list[tuple[str, str]]:
    return [("◀️ В магазин", _tag("shp_home", origin))]


async def _notify(callback: types.CallbackQuery, tid: int, key: str, **values) -> None:
    """Сообщение делегату на его языке; не дошло — не страшно, выдача/отмена уже записаны."""
    try:
        from handlers.i18n.reg_i18n import tr_text
        from services.i18n.i18n import context

        lang, tr_map = await context(tid)
        text = tr_text(await get_setting_typed(key) or "", lang, tr_map) or ""
        if "price" in values:
            text = agree_placeholder(text, "price", values["price"])
        for name, value in values.items():
            text = text.replace("{" + name + "}", str(value))
        await callback.bot.send_message(tid, text, parse_mode=None)
    except Exception as e:
        logger.info(
            "admin_shop_reserve: сообщение делегату %s не ушло: %s",
            mask_telegram_id(tid), mask_telegram_id_in_text(f"{type(e).__name__}: {e}", tid),
        )


@router.callback_query(F.data.in_({"shp_resv", "shp_resv:m"}))
async def shop_toggle_reserve(callback: types.CallbackQuery):
    origin = _origin_of(callback.data)
    now = not await shop_db.is_reserve_on()
    if now and not await shop_db.list_items(active_only=True):
        await callback.answer("Сначала добавьте хотя бы один товар в «📦 Товары».", show_alert=True)
        return
    await shop_db.set_reserve(now)
    text, kb = await home_text_kb(origin=origin)
    await _edit_or_answer(callback, text, kb)
    if not now:
        await callback.answer("Бронь выключена. Уже взятые брони по-прежнему выдаются и отменяются.")
    elif await shop_db.is_open():
        await callback.answer("Бронь включена — у делегатов на витрине появилось «Забронировать»")
    else:
        await callback.answer("Бронь включена — делегаты увидят «Забронировать», когда витрина видна", show_alert=True)


@router.callback_query(F.data.in_({"shp_code", "shp_code:m"}))
async def shop_code_start(callback: types.CallbackQuery, state: FSMContext):
    origin = _origin_of(callback.data)
    await state.set_state(ShopAdmin.code)
    await _keep(state, origin)
    await callback.message.answer(
        "Пришлите код брони с экрана делегата.\n\nПример: <code>Ю-4821</code> или просто <code>4821</code>",
        parse_mode="HTML", reply_markup=_kb([_to_home(origin)]),
    )
    await callback.answer()


@router.message(ShopAdmin.code, F.text)
async def shop_code_input(message: types.Message, state: FSMContext):
    origin = await _kept(state)
    sale = await shop_db.find_by_code(message.text)
    if sale is None:
        prior = await shop_db.find_latest_by_code(message.text)
        if prior and prior.get("status") == shop_db.STATUS_ISSUED and not prior.get("undone_at"):
            await message.answer(_already_text(prior), reply_markup=_kb([_to_home(origin)]))
            return
        await message.answer(
            f"Не нашёл действующую бронь с кодом «{html.escape(message.text.strip()[:20])}». Проверьте цифры. "
            "Если бронь уже выдана или отменена — она в «🧾 Последние выдачи».",
            parse_mode="HTML", reply_markup=_kb([_to_home(origin)]),
        )
        return
    await state.set_state(None)
    text, rows = reservation_card(sale)
    await message.answer(text, parse_mode="HTML", reply_markup=_kb(_tag_rows(rows, origin)))


async def _active(sale_id: int) -> dict | None:
    sale = await shop_db.get_sale(sale_id)
    if sale is None or sale["status"] != shop_db.STATUS_RESERVED or sale["undone_at"]:
        return None
    return await shop_db.find_by_code(sale["pickup_code"])


@router.callback_query(F.data.startswith("shp_rc:"))
async def shop_res_card(callback: types.CallbackQuery, state: FSMContext):
    origin = _origin_of(callback.data)
    await state.set_state(None)
    await _keep(state, origin)
    sale_id = int(_plain(callback.data).split(":", 1)[1])
    sale = await _active(sale_id)
    if sale is None:
        issued = await _issued(sale_id)
        if issued is not None:
            await callback.answer(_already_text(issued), show_alert=True)
            return
        await callback.answer(_GONE, show_alert=True)
        return
    text, rows = reservation_card(sale)
    await _edit_or_answer(callback, text, _kb(_tag_rows(rows, origin)))
    await callback.answer()


@router.callback_query(F.data.startswith("shp_rgo:"))
async def shop_res_issue(callback: types.CallbackQuery):
    origin = _origin_of(callback.data)
    sale_id = int(_plain(callback.data).split(":", 1)[1])
    sale = await shop_db.issue_reservation(sale_id, callback.from_user.id)
    if sale is None:
        issued = await _issued(sale_id)
        if issued is not None:
            await callback.answer(_already_text(issued), show_alert=True)
            code = html.escape(str(issued.get("pickup_code") or ""))
            title = html.escape(str(issued.get("title") or ""))
            await _edit_or_answer(
                callback,
                f"✅ Уже выдано: бронь {code} «{title}». Повторно не выдаём.",
                _kb([_to_home(origin)]),
            )
            return
        await callback.answer(_GONE, show_alert=True)
        return
    tid = int(sale["telegram_id"])
    from services.chat_tracking import emit_goal

    await emit_goal(
        tid, "reward", "succeeded",
        channel="telegram", role="participant",
        operation=f"sale-{int(sale['id'])}",
        step="confirm", screen="shop",
        city=sale.get("event_city"),
    )
    await _edit_or_answer(
        callback,
        f"✅ Выдано по брони {sale['pickup_code']}: «{html.escape(sale['title'])}» — {_who(sale, tid)}",
        _kb([[("🎫 Следующая бронь", _tag("shp_code", origin))], _to_home(origin)]),
    )
    await callback.answer("Выдано")
    await _notify(callback, tid, "shop_issued_notify_text", shop=await shop_title(), code=sale["pickup_code"], title=sale["title"])
    _resync()


@router.callback_query(F.data.startswith("shp_rcan:"))
async def shop_res_cancel(callback: types.CallbackQuery):
    origin = _origin_of(callback.data)
    sale = await _active(int(_plain(callback.data).split(":", 1)[1]))
    if sale is None:
        await callback.answer("Эта бронь уже выдана или отменена.", show_alert=True)
        return
    from services.infra.ru_plural import points_word

    await _edit_or_answer(
        callback,
        f"Отменить бронь {sale['pickup_code']} — «{html.escape(sale['title'])}», {_who(sale, int(sale['telegram_id']))}?\n\n"
        f"Вернём делегату {sale['price']} {points_word(sale['price'])}, товар вернётся в остаток, код перестанет работать.",
        _kb([[
            ("↩️ Да, отменить бронь", _tag(f"shp_rcango:{sale['id']}", origin)),
            ("Не отменять", _tag(f"shp_rc:{sale['id']}", origin)),
        ]]),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("shp_rcango:"))
async def shop_res_cancel_go(callback: types.CallbackQuery):
    origin = _origin_of(callback.data)
    sale = await shop_db.cancel_reservation(int(_plain(callback.data).split(":", 1)[1]), by=callback.from_user.id)
    if sale is None:
        await callback.answer("Эта бронь уже выдана или отменена.", show_alert=True)
        return
    from services.infra.ru_plural import points_word

    tid = int(sale["telegram_id"])
    await _edit_or_answer(
        callback,
        f"↩️ Бронь {sale['pickup_code']} «{html.escape(sale['title'])}» отменена, делегату вернули "
        f"{sale['price']} {points_word(sale['price'])}. На счету: {sale['balance']}.",
        _kb([_to_home(origin)]),
    )
    await callback.answer("Отменено")
    await _notify(callback, tid, "shop_cancelled_by_staff_notify_text", shop=await shop_title(),
                  code=sale["pickup_code"], title=sale["title"], price=sale["price"], balance=await get_balance(tid))
    _resync()
