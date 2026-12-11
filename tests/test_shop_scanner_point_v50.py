"""V50: #/scanner/shop открывает стойку, когда право и витрина это позволяют.

Иначе сервер называет причину и следующий шаг. Сканер входа (#/scanner) получает
только тот, у кого есть право отметок. Нулевой остаток активного товара стойку
не прячет: карточка в чате сама говорит, что позиция закончилась.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from database import shop_db
from services.game.shop_point import (
    NEXT_ENTRY, NEXT_GOODS, NO_GOODS, NO_SHOP_RIGHT,
)
from tests._paths import REPO_ROOT
from tests.test_miniapp_checkin_260924 import (
    BASE, BOUND_MANAGER_ID, GAME_MANAGER_ID, _grant_checkin_to_bound_manager,
    _hdr, _insert_user, _qr, _run, client_with,
)


def _points_body(client, who):
    response = client.get(f"{BASE}/points", headers=_hdr(who))
    assert response.status_code == 200, response.text
    return response.json()


def test_eligible_shop_stand_is_the_only_point_without_checkin(tmp_path):
    client = client_with(tmp_path)
    _run(shop_db.add_item("Шоппер", 150, 10, None))
    body = _points_body(client, GAME_MANAGER_ID)
    assert [point["point"] for point in body["points"]] == ["shop"]
    assert body["shop"]["available"] is True
    assert body["shop"]["point"]["point"] == "shop"
    assert body["shop"]["point"]["note"]
    assert body["shop"]["next_hash"] is None
    assert body["onsite_enabled"] is False and body["onsite_can_approve"] is False
    me = client.get("/app/api/me", headers=_hdr(GAME_MANAGER_ID)).json()
    assert me["shop_point_available"] is True

    uid = 950950
    _run(_insert_user(uid, city="spb"))
    entry = client.post(
        f"{BASE}/scan", json={"payload": _qr(uid), "point": "entry"},
        headers=_hdr(GAME_MANAGER_ID),
    )
    assert entry.status_code == 403 and entry.json()["reason"] == "no_cap"


def test_checkin_without_shop_right_names_the_role_and_entry_scanner(tmp_path):
    client = client_with(tmp_path)
    _grant_checkin_to_bound_manager()
    _run(shop_db.add_item("Шоппер", 150, 10, None))
    body = _points_body(client, BOUND_MANAGER_ID)
    names = [point["point"] for point in body["points"]]
    assert "entry" in names and "shop" not in names
    shop = body["shop"]
    assert shop["available"] is False and shop["point"] is None
    assert shop["reason"] == NO_SHOP_RIGHT
    assert shop["next"] == NEXT_ENTRY
    assert shop["next_hash"] == "#/scanner"
    me = client.get("/app/api/me", headers=_hdr(BOUND_MANAGER_ID)).json()
    assert me["shop_point_available"] is False

    uid = 950951
    _run(_insert_user(uid, city="spb"))
    entry = client.post(
        f"{BASE}/scan", json={"payload": _qr(uid), "point": "entry"},
        headers=_hdr(BOUND_MANAGER_ID),
    )
    assert entry.status_code == 200 and entry.json().get("reason") != "no_cap"
    shop_scan = client.post(
        f"{BASE}/scan", json={"payload": _qr(uid), "point": "shop"},
        headers=_hdr(BOUND_MANAGER_ID),
    )
    assert shop_scan.status_code == 200 and shop_scan.json()["status"] == "denied"


def test_no_active_goods_names_the_vitrine_and_shop_chat(tmp_path):
    client = client_with(tmp_path)
    body = _points_body(client, GAME_MANAGER_ID)
    assert body["points"] == []
    shop = body["shop"]
    assert shop["available"] is False and shop["point"] is None
    assert shop["reason"] == NO_GOODS
    assert shop["next"] == NEXT_GOODS
    assert "/shop" in shop["next"]
    assert shop["next_hash"] is None


def test_sold_out_active_item_still_opens_the_shop_scanner(tmp_path):
    client = client_with(tmp_path)
    _run(shop_db.add_item("Шоппер", 150, 0, None))
    body = _points_body(client, GAME_MANAGER_ID)
    assert body["shop"]["available"] is True
    assert [point["point"] for point in body["points"]] == ["shop"]


def test_deactivated_item_closes_the_stand(tmp_path):
    client = client_with(tmp_path)
    item = _run(shop_db.add_item("Шоппер", 150, 10, None))
    _run(shop_db.update_item(item, active=0))
    body = _points_body(client, GAME_MANAGER_ID)
    assert body["points"] == []
    assert body["shop"]["available"] is False
    assert body["shop"]["reason"] == NO_GOODS
    assert body["shop"]["next_hash"] is None


def test_shop_route_selects_shop_or_a_specific_next_step():
    source = (REPO_ROOT / "miniapp/static/js/screens/scanner.js").read_text(encoding="utf-8")
    assert "Сервер не отдал точку магазина" not in source
    assert "shopStand(data)" in source
    assert "Открыть сканер входа" in source

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the shop-stand selection test")
    script = r"""
        import assert from 'node:assert/strict';
        import { shopStand, shopRefusal } from './miniapp/static/js/screens/scanner.js';
        const shopPoint = { point: 'shop', label: '🛍 Магазин', note: 'не вход' };
        const entry = { point: 'entry', label: '🚪 Вход' };

        const ready = shopStand({
          points: [entry, shopPoint],
          shop: { available: true, point: shopPoint, reason: null, next: null, next_hash: null },
        });
        assert.equal(ready.ready, true);
        assert.equal(ready.point.point, 'shop');
        assert.equal(ready.nextHash, null);

        const noRight = shopStand({
          points: [entry],
          shop: {
            available: false,
            point: null,
            reason: 'Нет права магазина: нужна роль «🎮 Менеджер геймификации».',
            next: 'Откройте сканер входа — это другая стойка.',
            next_hash: '#/scanner',
          },
        });
        assert.equal(noRight.ready, false);
        assert.equal(noRight.point, null);
        assert.equal(noRight.nextHash, '#/scanner');
        assert.ok(noRight.text.includes('Нет права магазина'));
        assert.ok(noRight.text.includes('сканер входа'));
        assert.ok(!noRight.text.includes('Сервер не отдал'));

        const noGoods = shopStand({
          points: [entry],
          shop: {
            available: false,
            point: null,
            reason: 'На витрине нет товара, который можно выдать.',
            next: 'Добавьте товар в чате с ботом: /shop — и откройте стойку снова.',
            next_hash: null,
          },
        });
        assert.equal(noGoods.ready, false);
        assert.equal(noGoods.nextHash, null);
        assert.ok(noGoods.text.includes('/shop'));
        assert.ok(!noGoods.text.includes('сканер входа'));

        const legacy = shopStand({ points: [entry, shopPoint] });
        assert.equal(legacy.ready, true);
        assert.equal(legacy.point.point, 'shop');

        const empty = shopStand({ points: [entry] });
        assert.equal(empty.ready, false);
        assert.ok(empty.text.includes('/shop'));
        assert.ok(!empty.text.includes('Сервер не отдал'));

        const section = shopRefusal({ status: 403, payload: { reason: 'section_off', section: 'checkin' } });
        assert.ok(section.text.includes('Сканер'));
        assert.ok(section.text.includes('/shop'));
        assert.equal(section.nextHash, null);
        const cap = shopRefusal({ status: 403, payload: { reason: 'no_cap' } });
        assert.ok(cap.text.includes('геймификации'));
        assert.equal(shopRefusal({ payload: { reason: 'csrf' } }), null);
        assert.equal(shopRefusal(new Error('network')), null);
    """
    completed = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=REPO_ROOT, check=False, capture_output=True, text=True,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def test_shop_payload_round_trip_matches_js_selection(tmp_path):
    """Ответ /points для двух ролей — тот объект, который выбирает экран стойки."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the shop-stand selection test")
    client = client_with(tmp_path)
    _grant_checkin_to_bound_manager()
    _run(shop_db.add_item("Шоппер", 150, 10, None))
    eligible = _points_body(client, GAME_MANAGER_ID)
    blocked = _points_body(client, BOUND_MANAGER_ID)
    script = """
        import assert from 'node:assert/strict';
        import { shopStand } from './miniapp/static/js/screens/scanner.js';
        const eligible = JSON.parse(process.env.SHOP_ELIGIBLE);
        const blocked = JSON.parse(process.env.SHOP_BLOCKED);
        const ready = shopStand(eligible);
        assert.equal(ready.ready, true);
        assert.equal(ready.point.point, 'shop');
        const denied = shopStand(blocked);
        assert.equal(denied.ready, false);
        assert.equal(denied.point, null);
        assert.equal(denied.nextHash, '#/scanner');
        assert.ok(denied.text.includes('Нет права магазина'));
        assert.ok(!denied.text.includes('Сервер не отдал'));
    """
    completed = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=REPO_ROOT, check=False, capture_output=True, text=True,
        env={**os.environ, "SHOP_ELIGIBLE": json.dumps(eligible), "SHOP_BLOCKED": json.dumps(blocked)},
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
