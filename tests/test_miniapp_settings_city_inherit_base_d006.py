"""D006: город без своей строки не должен слать эффективный raw как base.

Чистая БД, общий `payment_enabled=off`, записи `payment_enabled__city__spb` нет.
Владелец выбирает СПб. Экран показывает «off» с общего ключа, а в пакет кладёт
локальную строку (её нет). Иначе batch считает base чужим и ничего не пишет.

Старый редактор, который по-прежнему шлёт показанное raw, создаёт городскую
строку, пока своей нет. Явный локальный «off», сброс, confirm и секрет не
меняются.
"""
from __future__ import annotations

import json
from pathlib import Path

from domain.cities import ALL_CITIES, PER_CITY_SEP

from tests.test_miniapp_routes import (
    ADMIN_ID,
    _cfg,
    _client,
    _hdr,
    _seed,
    _set,
    _standard_seed,
    _use_tmp_db,
)
from tests.test_miniapp_settings_batch import SETTINGS_MANAGER_SPB, _batch, _raw

CITY_KEY = f"payment_enabled{PER_CITY_SEP}spb"
SETTINGS_JS = Path(__file__).resolve().parents[1] / "miniapp" / "static" / "js" / "screens" / "settings.js"


def _setup(tmp_path):
    db_path = _use_tmp_db(tmp_path, "miniapp_settings_d006.db")
    _standard_seed()
    _seed(staff=[(SETTINGS_MANAGER_SPB, "reg_manager", "spb")])
    _set("role_caps_reg_manager", "moderate_reg\nsettings")
    _set("event_city_enabled", "on")
    _set("payment_enabled", "off")
    return _client(_cfg(db_path))


def _items(body):
    out = []
    for section in body["sections"]:
        out.extend(section["toggles"])
        for group in section["groups"]:
            out.extend(group["items"])
    return out


def _item(body, key):
    found = [item for item in _items(body) if item["key"] == key]
    assert len(found) == 1, key
    return found[0]


def _select(client, code, user=ADMIN_ID):
    resp = client.post("/app/api/admin/settings/city", json={"code": code}, headers=_hdr(user))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _all(client, user=ADMIN_ID):
    resp = client.get("/app/api/admin/settings/all", headers=_hdr(user))
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_owner_spb_read_splits_local_raw_from_common_source(tmp_path):
    """Показанное значение приходит с общего ключа, base-строка города пустая."""
    client = _setup(tmp_path)
    assert _raw(CITY_KEY) is None
    assert _select(client, "spb")["selected"] == "spb"

    item = _item(_all(client), CITY_KEY)
    assert item["local_raw"] is None
    assert item["raw"] == "off"
    assert item["value"] == "off"
    assert item["is_city_override"] is False
    assert item["base_key"] == "payment_enabled"

    _set("payment_enabled", "on")
    inherited = _item(_all(client), CITY_KEY)
    assert inherited["local_raw"] is None
    assert inherited["raw"] == "on" and inherited["value"] == "on"
    assert _raw(CITY_KEY) is None

    _set("payment_enabled", "off")
    assert _select(client, ALL_CITIES)["selected"] == ALL_CITIES
    common_body = _all(client)
    common = _item(common_body, "payment_enabled")
    assert common["key"] == "payment_enabled"
    assert common["local_raw"] == common["raw"] == "off"
    assert not any(item["key"] == CITY_KEY for item in _items(common_body))


def test_city_create_uses_local_base_and_keeps_common_source(tmp_path):
    """Новый клиент шлёт local_raw=null и создаёт строку города, общий ключ не трогает."""
    client = _setup(tmp_path)
    _select(client, "spb")
    body = _batch(client, [(CITY_KEY, "on")], base={CITY_KEY: None}).json()
    assert body["stale"] == [] and body["errors"] == {}
    assert body["saved"] == [CITY_KEY]
    assert _raw(CITY_KEY) == "on"
    assert _raw("payment_enabled") == "off"
    fresh = body["items"][0]
    assert fresh["key"] == CITY_KEY
    assert fresh["local_raw"] == "on"
    assert fresh["raw"] == "on"
    assert fresh["value"] == "on"
    assert fresh["is_city_override"] is True


def test_old_editor_sending_effective_raw_still_creates_city_row(tmp_path):
    """Редактор, который кладёт в base показанное raw, не получает ложный stale."""
    client = _setup(tmp_path)
    _select(client, "spb")
    seen = _item(_all(client), CITY_KEY)
    assert seen["raw"] == "off" and seen["local_raw"] is None
    body = _batch(client, [(CITY_KEY, "on")], base={CITY_KEY: seen["raw"]}).json()
    assert body["stale"] == [] and body["saved"] == [CITY_KEY]
    assert _raw(CITY_KEY) == "on"
    assert _raw("payment_enabled") == "off"


def test_two_managers_real_conflict_writes_nothing(tmp_path):
    """Оба прочитали пустую строку города. Первый записал, второй со старым base не затирает."""
    client = _setup(tmp_path)
    _select(client, "spb")
    owner = _item(_all(client, ADMIN_ID), CITY_KEY)
    bound = _item(_all(client, SETTINGS_MANAGER_SPB), CITY_KEY)
    assert owner["local_raw"] is None and bound["local_raw"] is None
    assert owner["raw"] == "off" and bound["raw"] == "off"

    first = _batch(
        client, [(CITY_KEY, "on")], base={CITY_KEY: bound["local_raw"]}, user=SETTINGS_MANAGER_SPB,
    ).json()
    assert first["saved"] == [CITY_KEY] and first["stale"] == []

    second = _batch(
        client, [(CITY_KEY, "off")], base={CITY_KEY: owner["local_raw"]}, user=ADMIN_ID,
    ).json()
    assert second["saved"] == []
    assert second["stale"] == [{"key": CITY_KEY, "raw": "on", "value": "on"}]
    assert _raw(CITY_KEY) == "on"
    assert _raw("payment_enabled") == "off"


def test_explicit_city_off_conflicts_with_absent_base(tmp_path):
    """Явный локальный off — не то же самое, что унаследованный off без строки."""
    client = _setup(tmp_path)
    _select(client, "spb")
    _set(CITY_KEY, "off")
    body = _batch(client, [(CITY_KEY, "on")], base={CITY_KEY: None}).json()
    assert body["saved"] == []
    assert body["stale"] == [{"key": CITY_KEY, "raw": "off", "value": "off"}]
    assert _raw(CITY_KEY) == "off"


def test_save_reset_and_batch_exceptions(tmp_path):
    """Сброс города снимает только свою строку. Пропуск base, confirm и секрет живут как раньше."""
    client = _setup(tmp_path)
    _select(client, "spb")
    saved = _batch(client, [(CITY_KEY, "on")], base={CITY_KEY: None}).json()
    assert saved["saved"] == [CITY_KEY]

    reset = _batch(client, [(CITY_KEY, None)], base={CITY_KEY: "on"}).json()
    assert reset["saved"] == [CITY_KEY] and reset["stale"] == []
    assert _raw(CITY_KEY) is None
    assert _raw("payment_enabled") == "off"
    after = _item(_all(client), CITY_KEY)
    assert after["local_raw"] is None and after["raw"] == "off" and after["is_city_override"] is False

    _set(CITY_KEY, "on")
    blocked = _batch(client, [(CITY_KEY, None)], base={CITY_KEY: "off"}).json()
    assert blocked["saved"] == []
    assert blocked["stale"][0]["key"] == CITY_KEY
    assert _raw(CITY_KEY) == "on"

    omitted = _batch(client, [(CITY_KEY, "off")]).json()
    assert omitted["saved"] == [CITY_KEY] and omitted["stale"] == []
    assert _raw(CITY_KEY) == "off"

    confirmed = _batch(
        client, [(CITY_KEY, "on")], base={CITY_KEY: None}, confirm=[CITY_KEY],
    ).json()
    assert confirmed["saved"] == [CITY_KEY] and confirmed["stale"] == []
    assert _raw(CITY_KEY) == "on"

    common = _batch(client, [("event_name", None)], base={"event_name": "форума YouLead"}).json()
    assert common["saved"] == ["event_name"] and common["stale"] == []
    assert _raw("event_name") is None

    _set("vk_community_token", "secret-token")
    secret = _item(_all(client), "vk_community_token")
    assert secret["raw"] is None and secret["local_raw"] is None
    assert "secret-token" not in json.dumps(secret)
    wiped = _batch(
        client, [("vk_community_token", None)], base={"vk_community_token": "не тот"},
    ).json()
    assert wiped["saved"] == ["vk_community_token"] and wiped["stale"] == []
    assert _raw("vk_community_token") is None


def test_settings_js_sends_local_raw_as_batch_base():
    text = SETTINGS_JS.read_text(encoding="utf-8")
    assert "function batchBase(item)" in text
    assert 'hasOwnProperty.call(item, "local_raw")' in text
    assert "base[key] = batchBase(originalItems.get(key))" in text
    assert text.count("base: { [item.key]: batchBase(item) }") == 2
    assert "base[key] = (originalItems.get(key) || {}).raw ?? null" not in text
    assert "base: { [item.key]: item.raw }" not in text
    # «Было» письма делегата по-прежнему читает показанное raw, не базу сверки.
    assert "const oldSource = item.raw != null ? item.raw : item.value;" in text
