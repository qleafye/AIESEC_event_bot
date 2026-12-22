"""Разметка аудитории: доли, полоса, динамика, пустая и неполная выборка."""
from __future__ import annotations

import sqlite3

from dashboard.product import open_product
from tests.test_product_access import FIXED, PERIOD, _client, _install, _people
import tests.test_dashboard_render as tdr


def test_multiplied_sample_renders_ratios_and_keeps_channel_filter_off_the_base(tmp_path, monkeypatch):
    client, path = _client(tmp_path, monkeypatch)
    conn = sqlite3.connect(path)
    for index in range(5):
        from tests.test_product_scope import insert
        insert(
            conn, event_id=f"Evtvk{index:05d}", actor_alias=f"{index:02d}" + "b" * 62,
            channel="vk", entry_type="accepted_step", outcome="succeeded", goal="registration",
            occurred_at="2026-01-03T08:00:00Z", received_at="2026-01-03T08:00:00Z",
        )
        insert(
            conn, event_id=f"Evtck{index:05d}", actor_alias=f"{index:02d}" + "c" * 62,
            channel="miniapp", entry_type="cookie", outcome="opened",
            occurred_at="2026-01-03T08:00:00Z", received_at="2026-01-03T08:00:00Z", screen="shell",
        )
    conn.commit()
    conn.close()
    page = client.get("/product", params={**PERIOD, "channel": "miniapp", "role": "participant"}).text
    assert "22 / 27" in page
    assert "15 / 22" in page
    assert "15 / 27" in page
    assert 'data-count="5"' in page
    assert 'data-count="10"' in page
    assert "Только чат" in page
    assert "Снова действовали за 7 дней" in page
    assert "program" in page
    assert "vault_x" not in page
    assert "ВК:" in page
    assert "Браузер сотрудника:" in page
    assert "424242" not in page
    assert "Данные неполные" in page
    assert "Данные собираются с" in page
    assert "Пути к цели" in page
    assert "Кнопки и версии" in page
    assert 'aria-disabled="true"' not in page
    assert "view=paths" in page and "view=menu" in page
    assert 'aria-current="page"' in page
    assert "<section" in page
    assert page.count('id="paths"') == 0
    lead = client.get("/product", params={**PERIOD, "role": "organizer"}).text
    assert "24 / 30" in lead
    assert "20 / 25" not in lead
    home = client.get("/").text
    assert "Использование продукта" in home


def test_single_and_empty_states_do_not_invent_zero_people(tmp_path, monkeypatch):
    monkeypatch.setattr("dashboard.product.msk_now", lambda: FIXED)
    path = tdr._use_tmp_db(tmp_path, "one.db")
    tdr._seed(
        staff=[(tdr.STATS_MANAGER_ID, "city_lead", "spb")],
        settings={"event_city_enabled": "on", "event_season": "Форум'26", "event_name": "Форум"},
        cities=[("spb", "Санкт-Петербург", 1, 1)],
    )
    conn = _install(path)
    _people(conn, 1)
    conn.commit()
    conn.close()
    client = tdr._client(tdr._cfg(path))
    tdr._login_as(client, tdr.STATS_MANAGER_ID)
    page = client.get("/product", params=PERIOD).text
    assert "Полоса каналов скрыта" in page
    assert "4 / 5" not in page
    assert 'data-count="1"' not in page
    assert "vault_x" not in page
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    opened = open_product(
        db, telegram_id=tdr.STATS_MANAGER_ID, admin_ids=(),
        role=None, city=None, season=None, start="2026-01-01", end="2026-01-10",
    )
    assert opened.scope_cities == ("spb",)
    assert opened.public.chat_only is None
    assert opened.public.reach.num is None
    assert opened.frame is not None
    db.close()
