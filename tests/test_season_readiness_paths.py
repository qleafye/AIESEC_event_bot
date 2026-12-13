"""Проверка дат, переключателя города и подсказок готовности."""
import asyncio
from datetime import timedelta

import domain.cities as cities
import domain.regform.engine as reg_engine
from config import config
from database import db
from domain.settings.schema import SETTINGS_SCHEMA
from services.forum import readiness as rd
from services.infra.timeutil import msk_now
from tests._dbtpl import fast_init_db


def _use_db(tmp_path):
    config.DB_PATH = str(tmp_path / "season_readiness_paths.db")
    fast_init_db()


def _day(offset: int) -> str:
    return (msk_now().date() + timedelta(days=offset)).strftime("%d.%m.%Y")


def _item(item_id: str) -> rd.ReadyItem:
    item = rd.get_item(item_id)
    assert item is not None
    return item


def test_hints_name_real_buttons_and_full_panel():
    forum = _item("forum_date")
    close = _item("reg_close")
    assert forum.fix_callback == "settings_edit:forum_date"
    assert close.fix_callback == "settings_edit:city_reg_close_date"
    assert forum.fix_where.startswith("/admin → 🎪 Событие")
    assert close.fix_where.startswith("/admin → 📝 Анкета")

    forum_label = SETTINGS_SCHEMA["forum_date"]["label"]
    event_label = SETTINGS_SCHEMA["event_date"]["label"]
    close_label = SETTINGS_SCHEMA["city_reg_close_date"]["label"]
    options_label = SETTINGS_SCHEMA["city_options"]["label"]
    assert forum_label == "🗓 Дата начала форума"
    assert event_label == "🗓 Дата"
    assert f"«{forum_label}»" in forum.fix_where
    assert f"«{event_label}»" in forum.fix_where
    assert f"«{close_label}»" in close.fix_where
    assert f"«{options_label}»" in close.fix_where
    assert "/admin tools" in rd.OPEN_NOTE
    assert "city_gate" not in rd.OPEN_NOTE
    assert len(rd.OPEN_NOTE) < 500


def test_event_date_does_not_satisfy_forum_check(tmp_path):
    """«🗓 Дата» и общая forum_date при включённых городах пункт города не закрывают."""
    _use_db(tmp_path)

    async def go():
        await db.set_setting("event_date", _day(10))
        off = {item.id: st for item, st in await rd.item_statuses(None)}
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("forum_date", _day(10))
        borrowed = {item.id: st for item, st in await rd.item_statuses("spb")}
        await db.set_setting("forum_date__city__spb", _day(12))
        own = {item.id: st for item, st in await rd.item_statuses("spb")}
        return off, borrowed, own

    off, borrowed, own = asyncio.run(go())
    assert off["forum_date"] == "todo"
    assert off["reg_close"] == "na"
    assert borrowed["forum_date"] == "todo"
    assert own["forum_date"] == "ok"


def test_city_gate_open_until_city_disabled_then_follows_close_date(tmp_path):
    """Включённый город без даты уже go. Пауза — выключенный город, не модуль.
    Смена даты читается на следующей заявке. forum_date приём не двигает."""
    _use_db(tmp_path)

    async def gate():
        await db.set_setting("event_city_enabled", "on")
        enabled_no_date = await reg_engine.city_gate("spb")
        await db.set_setting("city_enabled__spb", "off")
        held = await reg_engine.city_gate("spb")
        await db.set_setting("event_city_enabled", "off")
        module_off = await reg_engine.city_gate("spb")
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("city_enabled__spb", "on")
        key = cities.per_city_key("city_reg_close_date", "spb")
        assert key is not None
        await db.set_setting(key, _day(10))
        future = await reg_engine.city_gate("spb")
        await db.set_setting("forum_date__city__spb", _day(3))
        forum_moved = await reg_engine.city_gate("spb")
        await db.set_setting(key, _day(-1))
        past = await reg_engine.city_gate("spb")
        await db.delete_setting(key)
        cleared = await reg_engine.city_gate("spb")
        await db.set_setting("city_options__city__spb", "Казань")
        options = await reg_engine.city_gate("spb")
        return enabled_no_date, held, module_off, future, forum_moved, past, cleared, options

    enabled_no_date, held, module_off, future, forum_moved, past, cleared, options = asyncio.run(gate())
    assert enabled_no_date == ("go", "spb")
    assert held == ("closed", "spb")
    assert module_off == ("go", "spb")
    assert future == ("go", "spb")
    assert forum_moved == ("go", "spb")
    assert past == ("closed", "spb")
    assert cleared == ("go", "spb")
    assert options == ("go", "spb")
