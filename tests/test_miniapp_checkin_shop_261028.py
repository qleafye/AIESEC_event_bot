"""Точка «🛍 Магазин» в сканере Mini App: видна только с правом магазина и при товарах на
витрине; скан QR не ставит отметку, а шлёт волонтёру в чат карточку делегата с кнопками товаров."""
from __future__ import annotations

from database import shop_db
from database import db as bot_db
from miniapp import telegram_api

from tests.test_miniapp_checkin_260924 import (
    BASE, BOUND_MANAGER_ID, GAME_MANAGER_ID, _grant_checkin_to_bound_manager, _grant_checkin_to_game_manager,
    _hdr, _insert_user, _qr, _run, client_with,
)


def _points(client, who):
    return [p["point"] for p in client.get(f"{BASE}/points", headers=_hdr(who)).json()["points"]]


def test_shop_point_needs_game_right_and_items(tmp_path):
    client = client_with(tmp_path)
    _grant_checkin_to_game_manager()
    _grant_checkin_to_bound_manager()
    assert "shop" not in _points(client, GAME_MANAGER_ID)  # товаров нет
    _run(shop_db.add_item("Шоппер", 150, 10, None))
    assert "shop" in _points(client, GAME_MANAGER_ID)
    assert "shop" not in _points(client, BOUND_MANAGER_ID)  # нет права магазина


def test_shop_scan_sends_card_and_marks_nothing(tmp_path, monkeypatch):
    client = client_with(tmp_path)
    _grant_checkin_to_game_manager()
    uid = 950901
    _run(_insert_user(uid, full_name="Петров Пётр", city="spb"))
    _run(bot_db.add_coins(uid, 200, reason="задания", changed_by=1, source="manual"))
    item = _run(shop_db.add_item("Шоппер", 150, 10, None))
    sent = []

    async def fake_send(cfg, chat_id, text, reply_markup=None, parse_mode=None):
        sent.append((chat_id, text, reply_markup, parse_mode))
        return {}

    monkeypatch.setattr(telegram_api, "send_message", fake_send)
    r = client.post(f"{BASE}/scan", json={"payload": _qr(uid, full_name="Петров Пётр"), "point": "shop"},
                    headers=_hdr(GAME_MANAGER_ID))
    body = r.json()
    assert body["status"] == "shop" and "200" in body["reason_text"]
    chat_id, text, markup, mode = sent[0]
    assert chat_id == GAME_MANAGER_ID and mode == "HTML" and "Петров Пётр" in text
    assert markup["inline_keyboard"][0][0]["callback_data"] == f"shp_p:{uid}:{item}"
    assert _run(bot_db.list_checkins_for_user(uid)) == []


def test_game_manager_scans_shop_without_checkin_right(tmp_path, monkeypatch):
    """Менеджер геймификации без права отметок на входе видит только магазин и не ставит вход."""
    client = client_with(tmp_path)
    uid = 950903
    _run(_insert_user(uid, full_name="Сидорова Анна", city="spb"))
    _run(bot_db.add_coins(uid, 200, reason="задания", changed_by=1, source="manual"))
    _run(shop_db.add_item("Шоппер", 150, 10, None))
    sent = []

    async def fake_send(cfg, chat_id, text, reply_markup=None, parse_mode=None):
        sent.append(chat_id)
        return {}

    monkeypatch.setattr(telegram_api, "send_message", fake_send)
    assert _points(client, GAME_MANAGER_ID) == ["shop"]
    shop = client.post(
        f"{BASE}/scan",
        json={"payload": _qr(uid, full_name="Сидорова Анна"), "point": "shop"},
        headers=_hdr(GAME_MANAGER_ID),
    )
    assert shop.status_code == 200 and shop.json()["status"] == "shop" and sent == [GAME_MANAGER_ID]
    entry = client.post(f"{BASE}/scan", json={"payload": _qr(uid)}, headers=_hdr(GAME_MANAGER_ID))
    assert entry.status_code == 403 and entry.json()["reason"] == "no_cap"
    assert _run(bot_db.list_checkins_for_user(uid)) == []


def test_shop_scan_without_game_right_refused(tmp_path, monkeypatch):
    client = client_with(tmp_path)
    _grant_checkin_to_bound_manager()
    uid = 950902
    _run(_insert_user(uid, city="spb"))
    _run(shop_db.add_item("Шоппер", 150, 10, None))
    r = client.post(f"{BASE}/scan", json={"payload": _qr(uid), "point": "shop"}, headers=_hdr(BOUND_MANAGER_ID))
    assert r.json()["status"] == "denied"


def test_last_item_off_drops_shop_flag_and_point_but_keeps_reservation(tmp_path, monkeypatch):
    """Пока товар активен, флаг /me и точка совпадают с ролью. После снятия последнего
    товара оба гаснут, обычный QR делегата получает отказ, а уже сделанная бронь сканируется."""
    from services.game import shop_qr

    client = client_with(tmp_path)
    _grant_checkin_to_bound_manager()
    uid = 950904
    _run(_insert_user(uid, full_name="Орлова Ольга", city="spb"))
    _run(bot_db.add_coins(uid, 200, reason="задания", changed_by=1, source="manual"))
    item = _run(shop_db.add_item("Шоппер", 150, 10, None))
    _run(shop_db.set_open(True))
    _run(shop_db.set_reserve(True))

    def flag(who):
        return client.get("/app/api/me", headers=_hdr(who)).json()["shop_point_available"]

    assert flag(GAME_MANAGER_ID) is True and "shop" in _points(client, GAME_MANAGER_ID)
    assert flag(BOUND_MANAGER_ID) is False and "shop" not in _points(client, BOUND_MANAGER_ID)

    res = _run(shop_db.reserve(item, uid))
    _run(shop_db.update_item(item, active=0))
    assert flag(GAME_MANAGER_ID) is False and "shop" not in _points(client, GAME_MANAGER_ID)
    assert flag(BOUND_MANAGER_ID) is False

    sent = []

    async def fake_send(cfg, chat_id, text, reply_markup=None, parse_mode=None):
        sent.append(chat_id)
        return {}

    monkeypatch.setattr(telegram_api, "send_message", fake_send)
    ordinary = client.post(
        f"{BASE}/scan",
        json={"payload": _qr(uid, full_name="Орлова Ольга"), "point": "shop"},
        headers=_hdr(GAME_MANAGER_ID),
    ).json()
    assert ordinary["status"] == "denied" and "/shop" in ordinary["reason_text"]
    assert sent == []
    reserved = client.post(
        f"{BASE}/scan",
        json={"payload": _run(shop_qr.reservation_payload(res)), "point": "shop"},
        headers=_hdr(GAME_MANAGER_ID),
    ).json()
    assert reserved["status"] == "shop" and res["code"] in reserved["reason_text"]
    assert sent == [GAME_MANAGER_ID]
    assert _run(bot_db.list_checkins_for_user(uid)) == []
