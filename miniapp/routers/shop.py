"""Витрина магазина баллов в Mini App: экран «🛍 Магазин» делегата.

  GET  /app/api/shop                              — витрина: баланс, товары со статусом, мои брони
  POST /app/api/shop/reserve {item_id, request_id, price} — «Взять» (бронь, баллы списываются сразу)
  POST /app/api/shop/reservations/{id}/cancel     — отменить свою бронь (баллы назад)
  GET  /app/api/shop/reservations/{id}/qr         — QR своей брони (data URL)

Гейты — как у монет (`/app/api/coins/balance`): `game_gate` (одобренный делегат, делегация вуза
только при включённой геме) + раздел «Монеты». Закрытая витрина — 404 `shop_closed`, а не 403:
403 без quiet уводит фронт в «Нет доступа», а витрину могли просто скрыть, пока экран открыт.
Отказы брони — 409 с человеческим текстом.

Логика брони — слой `database/shop_db.py` (тот же, что у кнопки «Взять» в чате): `reserve`,
`cancel_reservation(owner_id=…)`, `list_user_reservations`, `SaleError.human`; QR — тот же
`services.game.shop_qr.build_reservation_qr`. Второй копии проверок баланса, остатка и лимита
здесь нет: статус товара на витрине — только подсказка, решает `reserve` в одной транзакции.

Двойной тап «Да, списать»: подтверждённый `(telegram_id, request_id)` лежит в SQLite рядом со
списанием (`shop_db.reserve_for_request`). Повтор — тот же ответ, в том числе из нового
процесса. Другой товар с тем же ключом — 409 `request_conflict`. Другой делегат с тем же
ключом — отдельная бронь."""
from __future__ import annotations

import base64
import re

from fastapi import APIRouter, Depends, HTTPException, Request

from database import shop_db
from database.db import get_balance
from services.i18n import i18n
from services.infra.ru_plural import agree_placeholder

from miniapp.deps import Principal, game_gate, require_section

router = APIRouter()

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

# Подстановки, за которыми в тексте стоит слово «баллов» — согласуется с числом.
_NUMERIC = ("price", "balance", "left", "n")


async def shop_section_visible() -> bool:
    """Плитка «🛍 Магазин» в хабе: витрина открыта и на ней есть товары — то же правило, что у
    кнопки витрины в чате (`handlers/game/shop_delegate.py::shop_button`)."""
    return await shop_db.is_open() and await shop_db.has_active_item()


async def _lang(p: Principal) -> tuple[str, dict]:
    lang, tr_map = await i18n.context(p.telegram_id)
    return (lang if lang in ("ru", "en") else "ru"), tr_map


async def _t(key: str, city: str | None, lang: str, tr_map: dict, **values) -> str:
    """Текст ключа реестра на языке делегата; подстановки — после перевода."""
    text = await i18n.tr_setting_for_city(key, city, lang, tr_map) or ""
    for name in _NUMERIC:
        if name in values:
            text = agree_placeholder(text, name, values[name])
    for name, value in values.items():
        text = text.replace("{" + name + "}", str(value))
    return text


async def _closed(city: str | None, lang: str, tr_map: dict) -> HTTPException:
    return HTTPException(404, {"reason": "shop_closed", "text": await _t("miniapp_shop_closed_text", city, lang, tr_map)})


async def _gone(city: str | None, lang: str, tr_map: dict, status: int = 409) -> HTTPException:
    return HTTPException(status, {"reason": "gone", "text": await _t("shop_reservation_gone_text", city, lang, tr_map)})


async def _item_out(item: dict, tid: int, balance: int, reserve_on: bool, city: str | None, lang: str, tr_map: dict) -> dict:
    stock_left = item["stock_left"]
    if stock_left is not None and stock_left <= 0:
        status, note = "sold_out", await _t("miniapp_shop_sold_out_text", city, lang, tr_map)
    elif item["per_person"] and await shop_db.count_bought(tid, item["id"]) >= item["per_person"]:
        status, note = "limit", await _t("miniapp_shop_limit_text", city, lang, tr_map, n=item["per_person"])
    elif item["price"] > balance:
        status, note = "short", await _t("miniapp_shop_short_text", city, lang, tr_map, n=item["price"] - balance)
    else:
        status, note = "ok", None
    can_take = reserve_on and status == "ok"
    title = i18n.tr(item["title"], lang, tr_map)
    return {
        "id": item["id"],
        "title": title,
        "price": item["price"],
        "price_text": await _t("miniapp_shop_price_text", city, lang, tr_map, price=item["price"]),
        "stock_left": stock_left,
        "stock_text": (await _t("miniapp_shop_stock_text", city, lang, tr_map, n=stock_left)
                       if stock_left is not None and stock_left > 0 else None),
        "photo_file_id": item.get("photo_file_id") or None,
        "status": status,
        "note": note,
        "can_take": can_take,
        "confirm_text": (await _t("shop_take_confirm_text", city, lang, tr_map, price=item["price"], title=title,
                                  left=balance - item["price"]) if can_take else None),
    }


async def _reservations_out(tid: int, city: str | None, lang: str, tr_map: dict) -> list[dict]:
    out = []
    for sale in await shop_db.list_user_reservations(tid):
        title = i18n.tr(sale["title"], lang, tr_map)
        out.append({
            "id": sale["id"],
            "code": sale["pickup_code"],
            "title": title,
            "price": sale["price"],
            "code_text": await _t("miniapp_shop_code_text", city, lang, tr_map, code=sale["pickup_code"]),
            "cancel_confirm_text": await _t("shop_cancel_confirm_text", city, lang, tr_map, title=title,
                                            code=sale["pickup_code"], price=sale["price"]),
        })
    return out


_TEXT_KEYS = {
    "hint": "shop_reserve_hint_text",
    "reserve_off": "miniapp_shop_reserve_off_text",
    "my_title": "miniapp_shop_my_title_text",
    "take": "miniapp_shop_take_button_text",
    "take_yes": "miniapp_shop_take_yes_text",
    "cancel": "miniapp_shop_cancel_text",
    "qr_button": "miniapp_shop_qr_button_text",
    "cancel_button": "miniapp_shop_cancel_button_text",
    "cancel_yes": "miniapp_shop_cancel_yes_text",
    "keep": "miniapp_shop_keep_text",
}


@router.get("/app/api/shop")
async def showcase(p: Principal = Depends(game_gate), _: Principal = Depends(require_section("coins"))) -> dict:
    city = p.event_city
    lang, tr_map = await _lang(p)
    if not await shop_db.is_open():
        raise await _closed(city, lang, tr_map)
    from services.game.shop_card import shop_title

    tid = p.telegram_id
    balance = await get_balance(tid)
    reserve_on = await shop_db.is_reserve_on()
    items = [await _item_out(i, tid, balance, reserve_on, city, lang, tr_map)
             for i in await shop_db.list_items(active_only=True)]
    body = {
        "title": i18n.tr(await shop_title(), lang, tr_map),
        "balance": balance,
        "balance_text": await _t("miniapp_shop_balance_text", city, lang, tr_map, balance=balance),
        "reserve_on": reserve_on,
        "items": items,
        "reservations": await _reservations_out(tid, city, lang, tr_map),
        "texts": {name: await _t(key, city, lang, tr_map) for name, key in _TEXT_KEYS.items()},
    }
    hours = (await i18n.tr_setting_for_city("shop_hours_text", city, lang, tr_map) or "").strip()
    if hours:
        body["hours_text"] = hours
    if not items:
        body["empty_text"] = await _t("miniapp_shop_empty_text", city, lang, tr_map)
    return body


def _parse_reserve_body(data) -> tuple[int, str, int | None]:
    if not isinstance(data, dict):
        raise HTTPException(400, {"reason": "bad_request"})
    item_id, request_id = data.get("item_id"), data.get("request_id")
    if (not isinstance(item_id, int) or isinstance(item_id, bool) or not isinstance(request_id, str)
            or not _REQUEST_ID_RE.match(request_id)):
        raise HTTPException(400, {"reason": "bad_request"})
    if "price" not in data or data.get("price") is None:
        return item_id, request_id, None
    price = data.get("price")
    if isinstance(price, bool) or not isinstance(price, int):
        raise HTTPException(400, {"reason": "bad_request"})
    return item_id, request_id, price


async def _stale_price(city, lang, tr_map, item: dict, tid: int, *, reason: str) -> HTTPException:
    """Списания нет. Тело — подтверждение с текущей ценой, чтобы клиент открыл его заново."""
    balance = await get_balance(tid)
    title = i18n.tr(item["title"], lang, tr_map)
    price = int(item["price"])
    confirm = await _t(
        "shop_take_confirm_text", city, lang, tr_map,
        price=price, title=title, left=balance - price,
    )
    return HTTPException(409, {
        "reason": reason,
        "text": confirm,
        "price": price,
        "confirm_text": confirm,
        "item_id": int(item["id"]),
    })


def _gone_item(lang: str, tr_map: dict) -> HTTPException:
    text = i18n.tr("Этого товара уже нет на витрине.", lang, tr_map)
    return HTTPException(409, {"reason": "sale_error", "text": text})


def _request_conflict(lang: str, tr_map: dict) -> HTTPException:
    return HTTPException(409, {
        "reason": "request_conflict",
        "text": i18n.tr(shop_db.RESERVE_KEY_CONFLICT, lang, tr_map),
    })


def _reserve_body(template: str, sale: dict, lang: str, tr_map: dict) -> dict:
    """Ответ брони до commit. Шаблон уже переведён — здесь только подстановка, без новой транзакции."""
    title = i18n.tr(sale["title"], lang, tr_map)
    text = template.replace("{title}", str(title)).replace("{code}", str(sale["code"]))
    return {
        "reservation": {"id": sale["id"], "code": sale["code"], "title": title, "price": sale["price"]},
        "balance": sale["balance"],
        "text": text,
    }


@router.post("/app/api/shop/reserve")
async def reserve(request: Request, p: Principal = Depends(game_gate),
                  _: Principal = Depends(require_section("coins"))) -> dict:
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(400, {"reason": "bad_request"})
    item_id, request_id, price = _parse_reserve_body(data)
    city = p.event_city
    lang, tr_map = await _lang(p)
    tid = p.telegram_id
    saved = await shop_db.saved_reserve(tid, request_id)
    if saved is not None:
        if saved["item_id"] != item_id:
            raise _request_conflict(lang, tr_map)
        return saved["response"]
    if not await shop_db.is_open():
        raise await _closed(city, lang, tr_map)
    if not await shop_db.is_reserve_on():
        raise HTTPException(409, {"reason": "reserve_off",
                                  "text": await _t("miniapp_shop_reserve_off_text", city, lang, tr_map)})
    if price is None:
        item = await shop_db.get_item(item_id)
        if item is None or not item["active"]:
            raise _gone_item(lang, tr_map)
        raise await _stale_price(city, lang, tr_map, item, tid, reason="price_required")
    template = await i18n.tr_setting_for_city("miniapp_shop_reserved_text", city, lang, tr_map) or ""

    def render(sale: dict) -> dict:
        return _reserve_body(template, sale, lang, tr_map)

    try:
        body = await shop_db.reserve_for_request(item_id, tid, request_id, render, expected_price=price)
    except shop_db.PriceChanged:
        item = await shop_db.get_item(item_id)
        if item is None or not item["active"]:
            raise _gone_item(lang, tr_map)
        raise await _stale_price(city, lang, tr_map, item, tid, reason="price_changed")
    except shop_db.ReserveKeyConflict:
        raise _request_conflict(lang, tr_map)
    except shop_db.SaleError as e:
        raise HTTPException(409, {"reason": "sale_error", "text": i18n.tr(e.human, lang, tr_map)})
    from services.chat_tracking import emit_goal

    await emit_goal(
        tid, "shop", "stepped",
        channel="miniapp", role="participant",
        operation=f"item-{int(item_id)}-{request_id}",
        step="confirm", screen="shop",
        via="cookie" if p.via == "cookie" else None,
    )
    return body


@router.post("/app/api/shop/reservations/{sale_id}/cancel")
async def cancel(sale_id: int, p: Principal = Depends(game_gate),
                 _: Principal = Depends(require_section("coins"))) -> dict:
    city = p.event_city
    lang, tr_map = await _lang(p)
    tid = p.telegram_id
    sale = await shop_db.cancel_reservation(sale_id, by=tid, owner_id=tid)
    if sale is None:
        raise await _gone(city, lang, tr_map)
    title = i18n.tr(sale["title"], lang, tr_map)
    return {
        "balance": sale["balance"],
        "text": await _t("shop_cancelled_text", city, lang, tr_map, title=title, price=sale["price"],
                         balance=sale["balance"]),
    }


@router.get("/app/api/shop/reservations/{sale_id}/qr")
async def reservation_qr(sale_id: int, p: Principal = Depends(game_gate),
                         _: Principal = Depends(require_section("coins"))) -> dict:
    city = p.event_city
    lang, tr_map = await _lang(p)
    sale = next((s for s in await shop_db.list_user_reservations(p.telegram_id) if s["id"] == sale_id), None)
    if sale is None:
        raise await _gone(city, lang, tr_map, status=404)
    from services.game import shop_qr

    png = await shop_qr.build_reservation_qr(sale)
    return {"code": sale["pickup_code"], "qr": "data:image/png;base64," + base64.b64encode(png).decode("ascii")}


__all__ = ["router", "shop_section_visible"]
