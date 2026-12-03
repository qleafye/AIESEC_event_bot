"""D006: город без своей строки не должен слать эффективный raw как base.

Чистая БД, общий `payment_enabled=off`, записи `payment_enabled__city__spb` нет.
Владелец выбирает СПб. Экран показывает «off» с общего ключа, а в пакет кладёт
локальную строку (её нет). Иначе batch считает base чужим и ничего не пишет.

Старый редактор без контракта local не доказывает отсутствие конфликта, если
показанное значение совпадает с общим. Явный локальный «off» сбрасывается только
по той же сверке. confirm по-прежнему явно перезаписывает, секрет не сверяется.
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


def _assert_city_stale_matches_screen(entry, item):
    assert entry["key"] == item["key"]
    assert entry["raw"] == item["local_raw"]
    assert entry["local_raw"] == item["local_raw"]
    assert entry["shown_raw"] == item["raw"]
    assert entry["value"] == item["value"]
    assert entry["display"] == item["display"]
    assert entry["is_city_override"] is item["is_city_override"]
    assert entry["is_default"] is item["is_default"]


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


def test_old_editor_effective_raw_is_not_treated_as_no_conflict(tmp_path):
    """Показанное общее «off» без контракта не создаёт строку: это мог быть и сброшенный явный off."""
    client = _setup(tmp_path)
    _select(client, "spb")
    seen = _item(_all(client), CITY_KEY)
    assert seen["raw"] == "off" and seen["local_raw"] is None
    body = _batch(client, [(CITY_KEY, "on")], base={CITY_KEY: seen["raw"]}).json()
    assert body["saved"] == [] and body["stale"]
    assert _raw(CITY_KEY) is None
    assert _raw("payment_enabled") == "off"

    _set(CITY_KEY, "on")
    distinct = _batch(client, [(CITY_KEY, "off")], base={CITY_KEY: "on"}).json()
    assert distinct["saved"] == [CITY_KEY] and distinct["stale"] == []
    assert _raw(CITY_KEY) == "off"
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
    assert len(second["stale"]) == 1
    _assert_city_stale_matches_screen(second["stale"][0], _item(_all(client), CITY_KEY))
    assert second["stale"][0]["raw"] == "on" and second["stale"][0]["is_city_override"] is True
    assert _raw(CITY_KEY) == "on"
    assert _raw("payment_enabled") == "off"


def test_explicit_city_off_conflicts_with_absent_base(tmp_path):
    """Явный локальный off — не то же самое, что унаследованный off без строки."""
    client = _setup(tmp_path)
    _select(client, "spb")
    _set(CITY_KEY, "off")
    body = _batch(client, [(CITY_KEY, "on")], base={CITY_KEY: None}).json()
    assert body["saved"] == []
    assert len(body["stale"]) == 1
    _assert_city_stale_matches_screen(body["stale"][0], _item(_all(client), CITY_KEY))
    assert body["stale"][0]["raw"] == "off" and body["stale"][0]["is_city_override"] is True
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


def test_local_contract_accepts_explicit_off_that_matches_global(tmp_path):
    """Явный локальный off равен общему. Без контракта это двусмысленно, с local — свежая правка."""
    client = _setup(tmp_path)
    _select(client, "spb")
    _set(CITY_KEY, "off")
    ambiguous = _batch(client, [(CITY_KEY, "on")], base={CITY_KEY: "off"}).json()
    assert ambiguous["saved"] == [] and ambiguous["stale"]
    assert _raw(CITY_KEY) == "off"

    fresh = _batch(
        client, [(CITY_KEY, "on")], base={CITY_KEY: "off"}, base_contract="local",
    ).json()
    assert fresh["saved"] == [CITY_KEY] and fresh["stale"] == []
    assert _raw(CITY_KEY) == "on"
    assert _raw("payment_enabled") == "off"


def test_explicit_off_reset_uses_the_same_freshness_rule(tmp_path):
    """Сброс с предложенным base не удаляет явный off, если клиент не доказал, что видел эту строку."""
    client = _setup(tmp_path)
    _select(client, "spb")
    _set(CITY_KEY, "off")
    blocked = _batch(client, [(CITY_KEY, None)], base={CITY_KEY: "off"}).json()
    assert blocked["saved"] == [] and blocked["stale"]
    assert _raw(CITY_KEY) == "off"

    cleared = _batch(
        client, [(CITY_KEY, None)], base={CITY_KEY: "off"}, base_contract="local",
    ).json()
    assert cleared["saved"] == [CITY_KEY] and cleared["stale"] == []
    assert _raw(CITY_KEY) is None
    inherited = _item(_all(client), CITY_KEY)
    assert inherited["local_raw"] is None and inherited["raw"] == "off"
    assert inherited["is_city_override"] is False and inherited["value"] == "off"


def test_peer_save_after_explicit_off_reset_does_not_overwrite(tmp_path):
    """Оба видели local_raw=off. A сбросил. B с прежним base=off не записывает on и не сбрасывает снова."""
    client = _setup(tmp_path)
    _select(client, "spb")
    _set(CITY_KEY, "off")
    assert _item(_all(client), CITY_KEY)["local_raw"] == "off"

    cleared = _batch(
        client, [(CITY_KEY, None)], base={CITY_KEY: "off"}, base_contract="local", user=SETTINGS_MANAGER_SPB,
    ).json()
    assert cleared["saved"] == [CITY_KEY] and _raw(CITY_KEY) is None

    overwrite = _batch(
        client, [(CITY_KEY, "on")], base={CITY_KEY: "off"}, base_contract="local",
    ).json()
    assert overwrite["saved"] == [] and overwrite["stale"]
    assert _raw(CITY_KEY) is None
    screen = _item(_all(client), CITY_KEY)
    _assert_city_stale_matches_screen(overwrite["stale"][0], screen)
    assert screen["is_city_override"] is False
    assert screen["local_raw"] is None and screen["raw"] == "off" and screen["value"] == "off"

    old_client = _batch(client, [(CITY_KEY, "on")], base={CITY_KEY: "off"}).json()
    assert old_client["saved"] == [] and old_client["stale"] and _raw(CITY_KEY) is None

    reset_again = _batch(
        client, [(CITY_KEY, None)], base={CITY_KEY: "off"}, base_contract="local",
    ).json()
    assert reset_again["saved"] == [] and reset_again["stale"] and _raw(CITY_KEY) is None
    _assert_city_stale_matches_screen(reset_again["stale"][0], _item(_all(client), CITY_KEY))


def test_unknown_base_contract_is_rejected(tmp_path):
    client = _setup(tmp_path)
    _select(client, "spb")
    resp = _batch(client, [(CITY_KEY, "on")], base={CITY_KEY: None}, base_contract="raw")
    assert resp.status_code == 400, resp.text
    assert _raw(CITY_KEY) is None


def test_settings_js_sends_local_raw_as_batch_base():
    text = SETTINGS_JS.read_text(encoding="utf-8")
    assert "function batchBase(item)" in text
    assert "function batchRequest(changes, base, confirm)" in text
    assert 'base_contract: "local"' in text
    assert 'hasOwnProperty.call(item, "local_raw")' in text
    assert "base[key] = batchBase(originalItems.get(key))" in text
    assert text.count("{ [item.key]: batchBase(item) }") == 2
    assert text.count("batchRequest(") == 4
    assert "base[key] = (originalItems.get(key) || {}).raw ?? null" not in text
    assert "base: { [item.key]: item.raw }" not in text
    assert 'fresh.is_city_override = info.is_city_override' in text
    assert 'raw: has("shown_raw") ? info.shown_raw : info.raw' in text
    # «Было» письма делегата по-прежнему читает показанное raw, не базу сверки.
    assert "const oldSource = item.raw != null ? item.raw : item.value;" in text
