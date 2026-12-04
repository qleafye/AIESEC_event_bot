"""Город на мастере автоотказа.

Модуль городов включён. Город по умолчанию — не СПб. Общий мастер выключен,
у СПб своё «вкл» и правило этого города. Пустое поле другого города читает общее.
Заявка без города не становится Москвой.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3

from config import config
from database import db
from domain.cities import default_city_code, is_per_city, per_city_key
import services.applications.reject_rules as rr
from tests._dbtpl import fast_init_db


def _ready(tmp_path, name):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()


def _run(coro):
    return asyncio.run(coro)


async def _rule(city):
    return await db.create_reject_rule(
        name="Курс", city=city, tracks=json.dumps(["full"]),
        conditions=json.dumps([[{"step": "course", "op": "in", "values": ["1"]}]]),
        action="reject", reject_text="Нет мест.", enabled=1, created_by=1,
    )


def test_reject_master_is_per_city_system_keys_are_not():
    assert is_per_city("reject_rules_enabled") is True
    assert is_per_city("event_city_enabled") is False
    assert is_per_city("shop_sheet_tab") is False
    assert default_city_code() != "spb"


def test_spb_rule_empty_neighbor_and_blank_city_is_not_moscow(tmp_path):
    _ready(tmp_path, "reject_master_city.db")

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("reject_rules_enabled", "off")
        await db.set_setting(per_city_key("reject_rules_enabled", "spb"), "on")
        await db.set_setting(per_city_key("reject_rules_enabled", "msk"), "on")
        await db.set_setting(per_city_key("reject_rules_enabled", "tyumen"), "")
        await _rule("spb")
        await _rule("msk")
        await _rule("tyumen")
        spb = await rr.active_rules(event_city="spb", participant_type="full")
        other = await rr.active_rules(event_city="tyumen", participant_type="full")
        blank = await rr.active_rules(event_city=None, participant_type="full")
        return spb, other, blank

    spb, other, blank = _run(scenario())
    assert [rule["city"] for rule in spb] == ["spb"]
    assert other == []
    assert blank == []


def test_dashboard_city_block_ignores_neighbor(tmp_path):
    """sqlite, без domain: своё on при общей off включает блок города и не включает соседа."""
    import dashboard.queries as queries

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE bot_settings (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE cities (
            code TEXT PRIMARY KEY, label TEXT, enabled INTEGER, sort_order INTEGER
        );
        CREATE TABLE users (
            telegram_id INTEGER PRIMARY KEY,
            status TEXT,
            event_city TEXT,
            season TEXT,
            registration_date TEXT,
            auto_reject_rule_ids TEXT,
            onsite_kind TEXT
        );
        CREATE TABLE reg_events (
            telegram_id INTEGER, event TEXT, event_city TEXT, season TEXT, ts TEXT
        );
        """
    )
    conn.executemany(
        "INSERT INTO cities (code, label, enabled, sort_order) VALUES (?, ?, 1, ?)",
        [("msk", "Москва", 0), ("spb", "Санкт-Петербург", 1), ("tyumen", "Тюмень", 2)],
    )
    conn.executemany(
        "INSERT INTO bot_settings (key, value) VALUES (?, ?)",
        [
            ("reject_rules_enabled", "off"),
            ("reject_rules_enabled__city__spb", "on"),
            ("event_city_enabled", "on"),
        ],
    )
    conn.executemany(
        "INSERT INTO users (telegram_id, status, event_city, auto_reject_rule_ids) VALUES (?, ?, ?, ?)",
        [
            (1, "rejected", "spb", "[1]"),
            (2, "rejected", "tyumen", "[1]"),
        ],
    )
    conn.commit()
    spb = dict(queries.funnel(conn, queries.Scope(city="spb")))
    other = dict(queries.funnel(conn, queries.Scope(city="tyumen")))
    whole = dict(queries.funnel(conn, queries.Scope()))
    assert spb["🤖 Автоотказ"] == 1
    assert "🤖 Автоотказ" not in other
    assert whole["🤖 Автоотказ"] == 1
    conn.close()


def test_city_header_does_not_say_all_cities(tmp_path):
    """Шапка одного города не говорит «все правила». «Все города» оставляет прежнюю фразу."""
    from handlers.applications import admin_reject_master as master
    from handlers.applications.admin_reject_rules import render_rules_screen

    _ready(tmp_path, "reject_master_header.db")

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("reject_rules_enabled", "off")
        await db.set_setting(per_city_key("reject_rules_enabled", "spb"), "on")
        await db.set_setting("admin_city__1", "spb")
        quiet = await master.card_warning(1, 7, {"enabled": 1, "paused_reason": None})
        await db.set_setting(per_city_key("reject_rules_enabled", "spb"), "off")
        noisy = await master.card_warning(1, 7, {"enabled": 1, "paused_reason": None})
        screen_city, kb_city = await render_rules_screen(1)
        await db.set_setting("admin_city__1", "*")
        shared = await master.card_warning(1, 7, {"enabled": 1, "paused_reason": None})
        screen_all, kb_all = await render_rules_screen(1)
        return quiet, noisy, screen_city, kb_city, shared, screen_all, kb_all

    quiet, noisy, screen_city, kb_city, shared, screen_all, kb_all = _run(scenario())
    assert quiet == ([], [])
    assert noisy[0] == [master.CITY_OFF_LINE]
    assert noisy[1][0][0].text == master.CITY_BUTTON_TEXT
    assert "этого города" in screen_city
    assert "все правила" not in screen_city
    assert any(btn.text == "✅ Включить в этом городе" for row in kb_city.inline_keyboard for btn in row)
    assert shared[0] == [master.OFF_LINE]
    assert "все правила" in screen_all
    assert any(btn.text == "✅ Включить все правила" for row in kb_all.inline_keyboard for btn in row)
