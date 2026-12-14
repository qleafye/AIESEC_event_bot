"""Городские подсказки в живой анкете, включая ручные ответы и смену города."""
import asyncio
import json
import sqlite3

import pytest

from config import config
from database import db
from handlers import registration
from services.registration.lookup import (
    city_answer_counts, enqueue_merge, merge_apply, merge_queue_items, top_chips,
)
from tests._dbtpl import fast_init_db
from tests.test_reg_types_chat_260912 import _FakeMessage, _state, _enable_v2, _kbs

TGU = "Тюменский государственный университет"
TIU = "Тюменский индустриальный университет"
ITMO = "Университет ИТМО"


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "city.db"))
    fast_init_db()
    asyncio.run(db.set_setting("event_season", "now"))
    asyncio.run(db.set_setting("lookup_city_seeds", json.dumps({
        "spb": {"university": [ITMO], "city": ["Санкт-Петербург"]},
        "tyu": {"university": [TIU, TGU], "city": ["Тюмень"]},
    })))
    conn = sqlite3.connect(config.DB_PATH)
    yield conn
    conn.close()


def add(conn, name, event="tyu", season="now", status="pending", date="2026-12-14", city="Тюмень"):
    conn.execute(
        "INSERT INTO users(telegram_id,university,event_city,season,status,registration_date,city) "
        "VALUES ((SELECT COALESCE(MAX(telegram_id), 0)+1 FROM users),?,?,?,?,?,?)",
        (name, event, season, status, date, city),
    )
    conn.commit()


def test_live_city_counts_aliases_drafts_and_edits(local):
    async def go():
        assert await top_chips("university", "tyu") == [TIU, TGU]
        for name in ("ТюмГу", TGU, " «ТЮМГУ» ", "Тюменский государственный", "Мой телефон",
                     "ТюмГУ (приёмка)", "Пропустить"):
            add(local, name)
        add(local, "ТИУ", season="past")
        add(local, "ТИУ", status="rejected")
        add(local, "ТИУ", date=None)
        add(local, "ТИУ", event="spb")
        add(local, "ТИУ", event=None)
        async with db._connect() as conn:
            assert await city_answer_counts(conn, "university", "tyu", "now") == {TGU: 3}
        assert await top_chips("university", "tyu") == [TGU, TIU]
        assert TGU not in await top_chips("university", "spb")
        assert await top_chips("university", "new") == []
        local.execute("UPDATE users SET university = 'ТИУ' WHERE event_city = 'tyu'")
        local.commit()
        assert await top_chips("university", "tyu", limit=1) == [TIU]
        assert await top_chips("city", "tyu") == ["Тюмень"]
        await db.set_setting("event_season", "next")
        assert await top_chips("university", "tyu") == [TIU, TGU]
    asyncio.run(go())


def test_other_answer_counted_only_after_merge(local):
    async def go():
        await enqueue_merge("university", "ТюмГу", "university", 100)
        assert not await merge_queue_items("university")
        raw = "Неизвестный вариант для ТюмГУ"
        add(local, raw)
        await enqueue_merge("university", raw, "university", 101)
        assert await top_chips("university", "tyu") == [TIU, TGU]
        item, = await merge_queue_items("university")
        assert await merge_apply(item["id"], TGU, 111)
        assert await top_chips("university", "tyu") == [TGU, TIU]
        assert local.execute("SELECT university FROM users").fetchone()[0] == raw
    asyncio.run(go())


def test_chat_uses_selected_city(local):
    async def go():
        await _enable_v2(reg_form_chips="on")
        for code, expected in (("spb", ITMO), ("tyu", TIU)):
            state = _state(123)
            await state.update_data(participant_type="full", event_city=code)
            msg = _FakeMessage(123)
            await registration._ask_step("university", msg, state, 1, 5)
            assert _kbs(msg)[0].inline_keyboard[0][0].text == expected
    asyncio.run(go())
