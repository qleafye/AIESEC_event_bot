"""X56: делегат платит только цену с подтверждения.

Чат и Mini App не списывают другую цену и не принимают старую карточку без цены.
Сравнение — в `reserve` / `reserve_for_request`, внутри `BEGIN IMMEDIATE`, до
`_reserve_sale` и `db.commit()`. Сканер стойки цену покупки не знает.
"""
from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config import config
from database import db, shop_db
from tests.test_miniapp_routes import _cfg, _client, _hdr, _seed, _use_tmp_db

UID = 5625601
DELEGATE = 5625602


def _run(coro):
    return asyncio.run(coro)


def _env(tmp_path):
    config.DB_PATH = str(tmp_path / "shop_x56.db")
    _run(db.init_db())
    _run(db.add_user({
        "telegram_id": UID, "full_name": "Иванова Анна", "username": "anna_x56",
        "registration_date": "2026-01-01",
    }))
    _run(db.add_coins(UID, 200, reason="задания", changed_by=1, source="manual"))
    _run(shop_db.set_open(True))
    _run(shop_db.set_reserve(True))


def _state():
    store = {}

    async def get_data():
        return dict(store)

    async def update_data(**kw):
        store.update(kw)

    return store, SimpleNamespace(get_data=get_data, update_data=update_data, set_state=AsyncMock())


def _cb(data, uid=UID):
    msg = SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock(), answer_photo=AsyncMock(), chat=None)
    return SimpleNamespace(
        data=data, from_user=SimpleNamespace(id=uid), message=msg, answer=AsyncMock(),
        bot=SimpleNamespace(send_message=AsyncMock()),
    )


def _datas(kb):
    return [b.callback_data for row in kb.inline_keyboard for b in row]


def _shown(cb):
    args, kw = cb.message.edit_text.call_args
    return args[0], kw["reply_markup"]


def _alert(cb):
    args, kw = cb.answer.call_args
    return args[0] if args else ""


def _priced_go(kb, nonce):
    go = next(d for d in _datas(kb) if d.startswith(f"shopv_go:{nonce}:"))
    return go


@pytest.fixture
def client(tmp_path):
    db_path = _use_tmp_db(tmp_path, "shop_x56_app.db")
    _seed(
        users=[(DELEGATE, "approved")],
        settings={"miniapp_enabled": "on", "event_name": "Юлид", "registration_mode": "full"},
    )
    _run(db.add_coins(DELEGATE, 200, reason="задания", changed_by=1, source="manual"))
    return _client(_cfg(db_path))


def _post(client, item_id, rid, price=..., uid=DELEGATE):
    body = {"item_id": item_id, "request_id": rid}
    if price is not ...:
        body["price"] = price
    return client.post("/app/api/shop/reserve", headers=_hdr(uid), json=body)


def _balance(uid):
    return _run(db.get_balance(uid))


def _reservations(uid):
    return _run(shop_db.list_user_reservations(uid))


# ── чат ───────────────────────────────────────────────────────────────────────────────

def test_chat_entry_refuses_purchase_at_a_different_price(tmp_path):
    from handlers.game import shop_delegate

    _env(tmp_path)
    item = _run(shop_db.add_item("Шоппер", 150, None, None))
    store, state = _state()
    cb = _cb(f"shopv_take:{item}")
    _run(shop_delegate.shop_take(cb, state))
    _, kb = _shown(cb)
    nonce = store["shopv_nonce"]
    go = _priced_go(kb, nonce)
    assert go == f"shopv_go:{nonce}:150"
    _run(shop_db.update_item(item, price=180))
    cb = _cb(go)
    _run(shop_delegate.shop_take_go(cb, state))
    assert _balance(UID) == 200 and _reservations(UID) == []
    text, kb = _shown(cb)
    assert "спишем 180 баллов" in text
    go2 = next(d for d in _datas(kb) if d.startswith("shopv_go:") and d.endswith(":180"))
    assert go2 != go
    cb = _cb(go2)
    _run(shop_delegate.shop_take_go(cb, state))
    assert _balance(UID) == 20
    mine = _reservations(UID)
    assert len(mine) == 1 and mine[0]["price"] == 180


def test_chat_entry_rejects_legacy_card_without_price(tmp_path):
    from handlers.game import shop_delegate

    _env(tmp_path)
    item = _run(shop_db.add_item("Шоппер", 150, None, None))
    store, state = _state()
    cb = _cb(f"shopv_take:{item}")
    _run(shop_delegate.shop_take(cb, state))
    _, kb = _shown(cb)
    nonce = store["shopv_nonce"]
    assert _priced_go(kb, nonce) == f"shopv_go:{nonce}:150"
    _run(shop_db.update_item(item, price=180))
    cb = _cb(f"shopv_go:{nonce}")
    _run(shop_delegate.shop_take_go(cb, state))
    assert _balance(UID) == 200 and _reservations(UID) == []
    text, kb = _shown(cb)
    assert "спишем 180 баллов" in text
    go2 = next(d for d in _datas(kb) if d.startswith("shopv_go:") and d.endswith(":180"))
    stale = _cb(f"shopv_go:{nonce}")
    _run(shop_delegate.shop_take_go(stale, state))
    assert "уже выдана или отменена" in _alert(stale)
    assert _balance(UID) == 200 and _reservations(UID) == []
    cb = _cb(go2)
    _run(shop_delegate.shop_take_go(cb, state))
    assert _balance(UID) == 20
    mine = _reservations(UID)
    assert len(mine) == 1 and mine[0]["price"] == 180


# ── Mini App ──────────────────────────────────────────────────────────────────────────

def test_miniapp_entry_refuses_purchase_at_a_different_price(client, monkeypatch):
    item = _run(shop_db.add_item("Шоппер", 150, None, None))
    _run(shop_db.set_open(True))
    _run(shop_db.set_reserve(True))
    _run(shop_db.update_item(item, price=180))
    resp = _post(client, item, "req-x56-diff", 150)
    assert resp.status_code == 409
    body = resp.json()
    assert body["reason"] == "price_changed" and body["price"] == 180 and body["item_id"] == item
    assert body["text"] == body["confirm_text"] and "180" in body["confirm_text"] and "Шоппер" in body["confirm_text"]
    assert _balance(DELEGATE) == 200 and _reservations(DELEGATE) == []

    # get_item врёт «10», строка стоит 180. Совпадение с вранём не списывает; совпадение со строкой — списывает.
    original = shop_db.get_item

    async def lie(item_id):
        row = dict(await original(item_id))
        row["price"] = 10
        return row

    monkeypatch.setattr(shop_db, "get_item", lie)
    resp = _post(client, item, "req-x56-lie", 10)
    assert resp.status_code == 409 and resp.json()["reason"] == "price_changed"
    assert _balance(DELEGATE) == 200 and _reservations(DELEGATE) == []
    resp = _post(client, item, "req-x56-row", 180)
    assert resp.status_code == 200, resp.text
    assert resp.json()["reservation"]["price"] == 180 and resp.json()["balance"] == 20
    assert _balance(DELEGATE) == 20
    mine = _reservations(DELEGATE)
    assert len(mine) == 1 and mine[0]["price"] == 180


def test_miniapp_entry_rejects_legacy_body_without_price(client):
    item = _run(shop_db.add_item("Шоппер", 150, None, None))
    rid = "req-x56-legacy"
    resp = _post(client, item, rid)
    assert resp.status_code == 404 and resp.json()["reason"] == "shop_closed"
    _run(shop_db.set_open(True))
    resp = _post(client, item, rid)
    assert resp.status_code == 409 and resp.json()["reason"] == "reserve_off"
    assert _balance(DELEGATE) == 200 and _reservations(DELEGATE) == []
    _run(shop_db.set_reserve(True))
    resp = _post(client, item, rid)
    assert resp.status_code == 409
    body = resp.json()
    assert body["reason"] == "price_required" and body["price"] == 150 and body["item_id"] == item
    assert body["text"] == body["confirm_text"] and "150" in body["confirm_text"] and "Шоппер" in body["confirm_text"]
    resp = _post(client, item, rid, None)
    assert resp.status_code == 409 and resp.json()["reason"] == "price_required"
    assert _post(client, item, rid, "150").status_code == 400
    assert _post(client, item, rid, True).status_code == 400
    assert _balance(DELEGATE) == 200 and _reservations(DELEGATE) == []
    _run(shop_db.update_item(item, active=0))
    resp = _post(client, item, rid)
    assert resp.status_code == 409 and resp.json()["reason"] == "sale_error"
    assert "нет на витрине" in resp.json()["text"]
    assert _balance(DELEGATE) == 200
    _run(shop_db.update_item(item, active=1))
    resp = _post(client, item, rid, 150)
    assert resp.status_code == 200, resp.text
    assert resp.json()["reservation"]["price"] == 150 and resp.json()["balance"] == 50
    assert _balance(DELEGATE) == 50
    mine = _reservations(DELEGATE)
    assert len(mine) == 1 and mine[0]["price"] == 150


def test_miniapp_same_request_does_not_buy_again_at_a_new_price(client):
    item = _run(shop_db.add_item("Шоппер", 150, None, None))
    _run(shop_db.set_open(True))
    _run(shop_db.set_reserve(True))
    rid = "req-x56-replay"
    first = _post(client, item, rid, 150)
    assert first.status_code == 200, first.text
    saved = first.json()
    assert saved["balance"] == 50 and saved["reservation"]["price"] == 150
    _run(shop_db.update_item(item, price=900))
    again = _post(client, item, rid, 900)
    assert again.status_code == 200 and again.json() == saved
    assert _balance(DELEGATE) == 50
    mine = _reservations(DELEGATE)
    assert len(mine) == 1 and mine[0]["price"] == 150


# ── транзакция и сканер ───────────────────────────────────────────────────────────────

def _raises_price(coro, current):
    try:
        _run(coro)
    except shop_db.PriceChanged as e:
        assert e.price == current
    else:
        raise AssertionError("должно было отказать")


def test_price_is_compared_inside_the_sale_transaction(tmp_path):
    for fn in (shop_db.reserve, shop_db.reserve_for_request):
        src = inspect.getsource(fn)
        assert src.index("_reject_wrong_price") < src.index("_reserve_sale") < src.index("db.commit()"), fn.__name__
    _env(tmp_path)
    item = _run(shop_db.add_item("Шоппер", 150, None, None))
    _run(shop_db.update_item(item, price=180))

    def render(sale):
        return {"price": sale["price"], "balance": sale["balance"], "code": sale["code"]}

    _raises_price(shop_db.reserve(item, UID, expected_price=150), 180)
    _raises_price(
        shop_db.reserve_for_request(item, UID, "req-x56-dbkey", render, expected_price=150), 180,
    )
    assert _balance(UID) == 200 and _reservations(UID) == []
    sale = _run(shop_db.reserve(item, UID, expected_price=180))
    assert sale["price"] == 180 and _balance(UID) == 20
    other = _run(shop_db.add_item("Стикер", 10, None, None))
    _raises_price(
        shop_db.reserve_for_request(other, UID, "req-x56-dbkey", render, expected_price=1), 10,
    )
    assert _balance(UID) == 20
    booked = _run(shop_db.reserve_for_request(other, UID, "req-x56-dbkey", render, expected_price=10))
    assert booked["price"] == 10 and _balance(UID) == 10
    mine = _reservations(UID)
    assert sorted(row["price"] for row in mine) == [10, 180]


def test_shop_scanner_cannot_determine_purchase_price():
    from miniapp.routers import checkin_shop

    src = inspect.getsource(checkin_shop)
    assert "expected_price" not in src
    assert "PriceChanged" not in src
