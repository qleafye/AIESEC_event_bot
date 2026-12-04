"""Компактный вход shp_work возвращает в admin_menu; полный admin_shop и старые клавиатуры — в раздел игры."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from config import config
from database import db, shop_db
from handlers.access.admin_caps import required_capability
from handlers.game import admin_shop as adm
from handlers.game import admin_shop_reserve as res


def _run(coro):
    return asyncio.run(coro)


def _env(tmp_path):
    config.DB_PATH = str(tmp_path / "shop-back.db")
    _run(db.init_db())


class _State:
    def __init__(self, **data):
        self.data = dict(data)
        self.cleared = False

    async def set_state(self, value):
        self.cleared = value is None

    async def update_data(self, **kw):
        self.data.update(kw)

    async def get_data(self):
        return dict(self.data)


def _cb(data):
    msg = SimpleNamespace(edit_text=None, answer=None)
    sent = {}

    async def edit_text(text, parse_mode=None, reply_markup=None):
        sent["text"] = text
        sent["kb"] = reply_markup

    async def answer_msg(text, parse_mode=None, reply_markup=None):
        sent["text"] = text
        sent["kb"] = reply_markup

    msg.edit_text = edit_text
    msg.answer = answer_msg
    notes = []

    async def answer(*args, **kwargs):
        notes.append((args, kwargs))

    cb = SimpleNamespace(data=data, message=msg, answer=answer, from_user=SimpleNamespace(id=1))
    cb.sent = sent
    return cb


def _datas(kb):
    return [b.callback_data for row in kb.inline_keyboard for b in row]


def test_shp_work_is_game_capability():
    assert required_capability(callback_data="shp_work") == "moderate_game"


def test_legacy_home_back_is_game_section(tmp_path):
    _env(tmp_path)
    _text, kb = _run(adm.home_text_kb())
    datas = _datas(kb)
    assert datas[-1] == "admin_sec:game"
    assert "shp_home" not in datas
    assert "shp_sell" in datas and "shp_sell:m" not in datas
    assert "admin_menu" not in datas


def test_compact_entry_and_stale_keyboard_pick_their_own_back(tmp_path):
    _env(tmp_path)
    state = _State(shp_origin="menu")
    legacy = _cb("admin_shop")
    _run(adm.shop_home(legacy, state))
    assert _datas(legacy.sent["kb"])[-1] == "admin_sec:game"
    assert state.data["shp_origin"] == "game"

    compact = _cb("shp_work")
    _run(adm.shop_home(compact, state))
    compact_datas = _datas(compact.sent["kb"])
    assert compact_datas[-1] == "admin_menu"
    assert "shp_sell:m" in compact_datas and "shp_items:m" in compact_datas
    assert "shp_open:m" in compact_datas and "shp_resv:m" in compact_datas
    assert state.data["shp_origin"] == "menu"

    stale = _cb("shp_home")
    _run(adm.shop_home_edit(stale, state))
    assert _datas(stale.sent["kb"])[-1] == "admin_sec:game"
    assert state.data["shp_origin"] == "game"


def test_compact_pagination_items_and_toggles_keep_menu(tmp_path):
    _env(tmp_path)
    for n in range(25):
        _run(shop_db.add_item(f"Товар {n}", 1, None, None))
    state = _State()
    page = _cb("shp_hp:1:m")
    _run(adm.shop_home_page(page, state))
    datas = _datas(page.sent["kb"])
    assert datas[-1] == "admin_menu"
    assert "shp_hm" in datas and "shp_hp:2:m" in datas

    items = _cb("shp_items:m")
    _run(adm.shop_items(items, state))
    item_datas = _datas(items.sent["kb"])
    assert item_datas[-1] == "shp_hm"
    assert any(d.startswith("shp_it:") and d.endswith(":m") for d in item_datas)
    assert "shp_new:m" in item_datas

    opened = _cb("shp_open:m")
    _run(adm.shop_toggle_open(opened))
    assert _datas(opened.sent["kb"])[-1] == "admin_menu"

    reserved = _cb("shp_resv:m")
    _run(res.shop_toggle_reserve(reserved))
    assert _datas(reserved.sent["kb"])[-1] == "admin_menu"
    assert state.data["shp_origin"] == "menu"
