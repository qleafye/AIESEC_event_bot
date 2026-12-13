"""Мастер настройки города шлёт в batch локальную строку, а не унаследованный raw.

Общий `event_time` задан, своей строки `event_time__city__spb` нет. Экран шага
показывает общее время, а `saveStep` кладёт в base `local_raw` (null) и
`base_contract=local`. Показанный raw без этого контракта пакет не принимает.
Второй менеджер со снимком «строки не было» уже записанное городское время не затирает.
"""
from __future__ import annotations

from pathlib import Path

from domain.cities import PER_CITY_SEP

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

BASE_KEY = "event_time"
CITY_KEY = f"{BASE_KEY}{PER_CITY_SEP}spb"
COMMON = "10:00"
CITY_VALUE = "сбор с 11:00"
OTHER_VALUE = "сбор с 12:00"
SETUP_JS = Path(__file__).resolve().parents[1] / "miniapp" / "static" / "js" / "screens" / "setup.js"


def _setup(tmp_path):
    db_path = _use_tmp_db(tmp_path, "setup_local_base.db")
    _standard_seed()
    _seed(staff=[(SETTINGS_MANAGER_SPB, "reg_manager", "spb")])
    _set("role_caps_reg_manager", "moderate_reg\nsettings")
    _set("event_city_enabled", "on")
    _set(BASE_KEY, COMMON)
    return _client(_cfg(db_path))


def _select(client, code, user=ADMIN_ID):
    resp = client.post("/app/api/admin/settings/city", json={"code": code}, headers=_hdr(user))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _wizard(client, user=ADMIN_ID):
    resp = client.get("/app/api/admin/setup", headers=_hdr(user))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _event_time(body):
    step = next(item for item in body["steps"] if item["key"] == "event_info")
    found = [item for item in step["fields"] if item["key"] == CITY_KEY]
    assert len(found) == 1
    return found[0]


def _save_step_body() -> str:
    text = SETUP_JS.read_text(encoding="utf-8")
    start = text.index("async function saveStep(")
    nxt = text.find("\n  async function ", start + 10)
    return text[start:nxt]


def test_save_step_uses_local_raw_and_local_contract():
    """null local_raw не подменяется показанным raw; контракт тот же, что у настроек."""
    body = _save_step_body()
    assert 'hasOwnProperty.call(item, "local_raw")' in body
    assert "? item.local_raw" in body
    assert "item.local_raw ??" not in body
    assert "item.raw ?? null" in body
    assert "base[item.key] = item.raw ?? null" not in body
    assert 'base_contract: "local"' in body


def test_city_save_uses_inherited_setup_field_and_keeps_common(tmp_path):
    """Свой строки нет, на экране общее время. Пакет с local_raw=null пишет только город."""
    client = _setup(tmp_path)
    assert _select(client, "spb")["selected"] == "spb"
    assert _raw(CITY_KEY) is None

    item = _event_time(_wizard(client))
    assert item["base_key"] == BASE_KEY
    assert item["local_raw"] is None
    assert item["raw"] == COMMON
    assert item["is_city_override"] is False

    lost = _batch(client, [(CITY_KEY, CITY_VALUE)], base={CITY_KEY: item["raw"]}).json()
    assert lost["saved"] == [] and lost["stale"]
    assert _raw(CITY_KEY) is None
    assert _raw(BASE_KEY) == COMMON

    saved = _batch(
        client, [(CITY_KEY, CITY_VALUE)],
        base={CITY_KEY: item["local_raw"]},
        base_contract="local",
    ).json()
    assert saved["errors"] == {} and saved["stale"] == []
    assert saved["saved"] == [CITY_KEY]
    assert _raw(CITY_KEY) == CITY_VALUE
    assert _raw(BASE_KEY) == COMMON

    fresh = _event_time(_wizard(client))
    assert fresh["local_raw"] == CITY_VALUE
    assert fresh["raw"] == CITY_VALUE
    assert fresh["is_city_override"] is True


def test_peer_keeps_first_city_write_when_both_saw_inherited(tmp_path):
    """Оба прочитали local_raw=null. Первый записал время города, второй со старым base — нет."""
    client = _setup(tmp_path)
    _select(client, "spb")
    owner = _event_time(_wizard(client))
    bound = _event_time(_wizard(client, SETTINGS_MANAGER_SPB))
    assert owner["local_raw"] is None and bound["local_raw"] is None
    assert owner["raw"] == COMMON and bound["raw"] == COMMON

    first = _batch(
        client, [(CITY_KEY, CITY_VALUE)],
        base={CITY_KEY: bound["local_raw"]},
        base_contract="local",
        user=SETTINGS_MANAGER_SPB,
    ).json()
    assert first["saved"] == [CITY_KEY] and first["stale"] == []

    second = _batch(
        client, [(CITY_KEY, OTHER_VALUE)],
        base={CITY_KEY: owner["local_raw"]},
        base_contract="local",
    ).json()
    assert second["saved"] == [] and len(second["stale"]) == 1
    assert second["stale"][0]["key"] == CITY_KEY
    assert second["stale"][0]["local_raw"] == CITY_VALUE
    assert _raw(CITY_KEY) == CITY_VALUE
    assert _raw(BASE_KEY) == COMMON

    screen = _event_time(_wizard(client))
    assert screen["local_raw"] == CITY_VALUE
    assert screen["is_city_override"] is True
