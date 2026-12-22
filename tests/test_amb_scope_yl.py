"""Контракт общего редактора Telegram и POST settings/batch на реальной SQLite."""
import asyncio
import sqlite3
from contextlib import closing

import pytest

from config import config
from domain import cities
from handlers.settings import admin_settings
from tests.test_miniapp_routes import ADMIN_ID, _cfg, _client, _hdr, _seed, _standard_seed, _use_tmp_db
from tests.test_miniapp_settings_batch import SETTINGS_MANAGER_SPB, _batch
from tests.test_percity_write_recheck_093 import FakeCallback, FakeMsgIn, FakeState


COUNT = "amb_tiers_count"
T1, T2, T3, T4, T5 = (f"amb_tier{i}_threshold" for i in range(1, 6))
run = asyncio.run


def rows():
    with closing(sqlite3.connect(config.DB_PATH)) as conn:
        return dict(conn.execute("SELECT key, value FROM bot_settings"))


@pytest.fixture
def client(tmp_path, monkeypatch):
    previous_cities = cities.all_cities()
    path = _use_tmp_db(tmp_path, "test_tier_scope.db")
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID])
    _standard_seed()
    _seed(staff=[(SETTINGS_MANAGER_SPB, "reg_manager", "spb")],
          settings={"event_city_enabled": "on", "role_caps_reg_manager": "moderate_reg\nsettings\nmoderate_amb"})
    with closing(sqlite3.connect(path)) as conn:
        conn.executemany("INSERT OR REPLACE INTO cities (code,label,sort_order) VALUES (?,?,?)",
                         [("spb", "Санкт-Петербург", 1), ("tyumen", "Тюмень", 2)])
        conn.commit()
    run(cities.reload_cities())
    try:
        yield _client(_cfg(path))
    finally:
        cities.set_cities_for_test(previous_cities)


def post(client, changes, **kwargs):
    response = _batch(client, changes, **kwargs)
    assert response.status_code == 200, response.text
    return response.json()


def select(client, code):
    response = client.post("/app/api/admin/settings/city", json={"code": code}, headers=_hdr(ADMIN_ID))
    assert response.status_code == 200
    assert response.json()["selected"] == code


@pytest.mark.parametrize("event", ["forum", "conference"])
def test_common_change_must_fit_inheriting_city(client, event):
    _seed(settings={"event_type": event, cities.per_city_key(T2, "tyumen"): "2"})
    select(client, cities.ALL_CITIES)
    before = rows()
    for _ in range(2):
        body = post(client, [("event_name", "Новое имя"), (T1, "2")], confirm=[T1])
        assert rows() == before
        assert body["saved"] == [] and T1 in body["errors"]


@pytest.mark.parametrize("reverse", [False, True])
def test_final_batch_order(client, reverse):
    select(client, cities.ALL_CITIES)
    changes = [(T1, "4"), (T2, "6")]
    if reverse:
        changes.reverse()
    before = rows()
    assert T1 not in before and T2 not in before
    for _ in range(2):
        assert post(client, changes)["saved"] == [k for k, _ in changes]
        assert rows()[T1] == "4" and rows()[T2] == "6"
    # Оба значения по отдельности проходят при 4/6/7, вместе дали бы 5/5/7.
    before = rows()
    bad = [(T1, "5"), (T2, "5")]
    if reverse:
        bad.reverse()
    body = post(client, bad)
    assert body["saved"] == [] and body["errors"]
    assert rows() == before


def test_bound_manager_city_and_inheritance(client):
    key = cities.per_city_key(T2, "spb")
    foreign = cities.per_city_key(T2, "tyumen")
    before = rows()
    for target, value in ((T2, "4"), (foreign, "4"), (key, "7")):
        body = post(client, [(target, value)], user=SETTINGS_MANAGER_SPB)
        assert body["saved"] == [] and target in body["errors"]
        assert rows() == before
    assert post(client, [(key, " 5 ")], user=SETTINGS_MANAGER_SPB)["saved"] == [key]
    assert rows()[key] == "5"
    assert run(cities.get_setting_typed_for_city(T2, "tyumen")) == 3
    assert post(client, [(key, None)], user=SETTINGS_MANAGER_SPB)["saved"] == [key]
    assert key not in rows() and run(cities.get_setting_typed_for_city(T2, "spb")) == 3


def test_city_count_and_reset(client):
    select(client, "spb")
    count = cities.per_city_key(COUNT, "spb")
    second = cities.per_city_key(T2, "spb")
    assert post(client, [(count, "1"), (second, "1")])["saved"] == [count, second]
    before = rows()
    for requested in ("5", None):
        body = post(client, [(count, requested)])
        assert count in body["errors"] and body["saved"] == []
        assert rows() == before
    assert post(client, [(count, "5"), (second, "3")])["saved"] == [count, second]
    assert rows()[count] == "5"
    for n in (4, 3, 2, 1):
        assert post(client, [(count, str(n))])["saved"] == [count]
        assert rows()[count] == str(n)
    assert post(client, [(count, None)])["saved"] == [count]
    assert count not in rows() and run(cities.get_setting_typed_for_city(COUNT, "spb")) == 3


@pytest.mark.parametrize("event", ["forum", "conference"])
def test_telegram_input_and_reset_button(client, event):
    code = "spb"
    key = cities.per_city_key(T2, code)
    _seed(settings={"event_type": event, cities.per_city_key(T1, code): "3", key: "4",
                    f"admin_city__{ADMIN_ID}": code})
    state = FakeState()
    run(admin_settings.settings_edit_city(FakeCallback(f"settings_edit_city:{T2}", ADMIN_ID), state))
    assert state.data["setting_key"] == key
    before = rows()
    for value in ("3", "-", "7"):
        msg = FakeMsgIn(value, ADMIN_ID)
        run(admin_settings.settings_edit_value(msg, state))
        assert "Порог" in msg.answers[-1] and state.data["setting_key"] == key
        assert rows() == before
    reset = FakeCallback(f"settings_reset_city_go:{T2}:{code}", ADMIN_ID)
    run(admin_settings.settings_reset_city_go(reset))
    assert reset.answers[-1][1] and "Порог" in reset.answers[-1][0]
    assert rows() == before
    run(admin_settings.settings_edit_value(FakeMsgIn(" 5 ", ADMIN_ID), state))
    assert rows()[key] == "5"
    _seed(settings={cities.per_city_key(T1, code): "2"})
    run(admin_settings.settings_reset_city_go(reset))
    assert key not in rows() and run(cities.get_setting_typed_for_city(T2, code)) == 3


@pytest.mark.parametrize("reverse", [False, True])
def test_common_and_city_reset_in_one_request(client, reverse):
    select(client, "spb")
    local = cities.per_city_key(T2, "spb")
    _seed(settings={local: "5", cities.per_city_key(T1, "spb"): "4"})
    # Удаление городского порога и повышение общего до 6 дают СПб 4/6/7.
    # До сохранения общего отдельный сброс вернул бы город к 4/3/7.
    changes = [(local, None), (T2, "6")]
    if reverse:
        changes.reverse()
    before = rows()
    assert before[local] == "5" and T2 not in before
    assert post(client, changes)["saved"] == [k for k, _ in changes]
    after = rows()
    assert local not in after and after[T2] == "6"
    assert run(cities.get_setting_typed_for_city(T2, "spb")) == 6
    assert run(cities.get_setting_typed_for_city(T2, "tyumen")) == 6


def test_legacy_and_disabled_tiers(client):
    select(client, "tyumen")
    broken = cities.per_city_key(T2, "spb")
    _seed(settings={broken: "1", "amb_qualified_program": "on"})
    fourth = cities.per_city_key(T4, "tyumen")
    # На другой город и неактивную четвёртую ступень старое расхождение не влияет.
    assert post(client, [(fourth, "2")])["saved"] == [fourth]
    assert rows()[fourth] == "2" and rows()[broken] == "1"
    # Отключение программы и исправление настроек выполнимы и на старых базах.
    assert post(client, [("amb_qualified_program", "off")])["saved"] == ["amb_qualified_program"]
    assert rows()["amb_qualified_program"] == "off"
    select(client, "spb")
    assert post(client, [(broken, None)])["saved"] == [broken]
    assert broken not in rows() and run(cities.get_setting_typed_for_city(T2, "spb")) == 3


def test_telegram_bound_manager_and_common_reset(client):
    local = cities.per_city_key(T2, "spb")
    state = FakeState()
    run(admin_settings.settings_edit_city(FakeCallback(f"settings_edit_city:{T2}", SETTINGS_MANAGER_SPB), state))
    assert state.data["setting_key"] == local
    before = rows()
    run(admin_settings.settings_edit_value(FakeMsgIn("4", SETTINGS_MANAGER_SPB), state))
    assert local not in before and rows()[local] == "4"
    # Общее значение можно редактировать при шапке «Все города»; '-' восстановит дефолт 3.
    select(client, cities.ALL_CITIES)
    _seed(settings={T1: "3", T2: "5"})
    run(admin_settings.settings_edit_start(FakeCallback(f"settings_edit:{T2}", ADMIN_ID), state))
    assert state.data["setting_key"] == T2
    before = rows()
    msg = FakeMsgIn("-", ADMIN_ID)
    run(admin_settings.settings_edit_value(msg, state))
    assert rows() == before and "Порог" in msg.answers[-1]


def test_missing_amb_cap_keeps_city_override(client):
    local = cities.per_city_key(T2, "spb")
    _seed(settings={local: "4", "role_caps_reg_manager": "moderate_reg\nsettings"})
    before = rows()
    response = _batch(client, [(local, None)], user=SETTINGS_MANAGER_SPB)
    assert response.status_code == 403 and rows() == before
    callback = FakeCallback(f"settings_reset_city_go:{T2}:spb", SETTINGS_MANAGER_SPB)
    run(admin_settings.settings_reset_city_go(callback))
    from handlers.access.admin_caps import DENIAL_TEXT
    assert callback.answers == [(DENIAL_TEXT, True)]
    assert rows() == before


def test_fifth_activation_preserves_existing_award(client):
    select(client, cities.ALL_CITIES)
    with closing(sqlite3.connect(config.DB_PATH)) as conn:
        conn.execute("INSERT INTO ambassador_tiers (telegram_id,tier,reached_at,o2o_status) "
                     "VALUES (101,2,'2026-01-02','granted')")
        conn.commit()
        award = conn.execute("SELECT * FROM ambassador_tiers WHERE telegram_id=101").fetchone()
    assert post(client, [(T5, "10"), (COUNT, "4")])["saved"] == [T5, COUNT]
    before = rows()
    assert before[T5] == "10" and before[COUNT] == "4"
    bad = post(client, [(COUNT, "5")])
    assert rows() == before and COUNT in bad["errors"] and bad["saved"] == []
    assert post(client, [(COUNT, "5"), (T5, "11")])["saved"] == [COUNT, T5]
    assert rows()[COUNT] == "5" and rows()[T5] == "11"
    with closing(sqlite3.connect(config.DB_PATH)) as conn:
        assert conn.execute("SELECT * FROM ambassador_tiers WHERE telegram_id=101").fetchall() == [award]


def test_cities_off_uses_common_configuration(client):
    local = cities.per_city_key(T2, "tyumen")
    _seed(settings={"event_city_enabled": "off", local: "2"})
    assert T1 not in rows()
    assert post(client, [(T1, "2")])["saved"] == [T1]
    after = rows()
    assert after[T1] == "2" and after[local] == "2"
    assert run(cities.get_setting_typed_for_city(T2, "tyumen")) == 3
