"""Повторные переключатели названы тем же, что на «Баллы и приватность».

Кнопки остаются на обоих экранах. Значение одно: экран ступеней пишет то,
что читает экран баллов, а экран баллов — то, что читает рейтинг волны.
"""
from __future__ import annotations

import asyncio

from config import config
from database import db
from tests._dbtpl import fast_init_db

ADMIN_ID = 1
_SAME = "Баллы и приватность"


def _run(coro):
    return asyncio.run(coro)


def _ready(tmp_path, name):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()
    config.ADMIN_IDS = [ADMIN_ID]


def _callbacks(kb):
    return [b.callback_data for row in kb.inline_keyboard for b in row]


class _User:
    def __init__(self, uid=ADMIN_ID):
        self.id = uid


class _Msg:
    def __init__(self):
        self.edits = []

    async def edit_text(self, text, parse_mode=None, reply_markup=None):
        self.edits.append((text, reply_markup))

    async def answer(self, text=None, parse_mode=None, reply_markup=None):
        return None


class _Cb:
    def __init__(self, data):
        self.data = data
        self.from_user = _User()
        self.message = _Msg()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


def test_second_screens_name_the_points_toggle(tmp_path):
    from handlers.amb import admin_amb_tiers as tiers
    from handlers.settings import admin_settings as st

    _ready(tmp_path, "amb_shared_toggle_hint.db")
    text, kb = _run(tiers._tiers_screen())
    assert _SAME in text
    assert "тот же переключатель" in text
    assert "amb_hide_invitee_names" not in text
    assert "ambt_toggle:hide" in _callbacks(kb)

    group_text = _run(st.render_settings_group_text("amb", ADMIN_ID))
    group_kb = _run(st.build_settings_group_keyboard("amb", ADMIN_ID))
    assert _SAME in group_text
    assert "тот же переключатель" in group_text
    assert "wave_rating_show_names" not in group_text
    assert "toggle_wave_rating_show_names" in _callbacks(group_kb)


def test_tiers_hide_toggle_changes_points_screen(tmp_path):
    from handlers.amb import admin_amb_points as points
    from handlers.amb import admin_amb_tiers as tiers

    _ready(tmp_path, "amb_shared_toggle_hide.db")
    before, _kb = _run(points.render_points_screen())
    assert "Скрывать имена приглашённых: <b>нет</b>" in before

    _run(tiers.amb_tiers_toggle(_Cb("ambt_toggle:hide")))
    after, _kb = _run(points.render_points_screen())
    assert "Скрывать имена приглашённых: <b>да</b>" in after
    assert _run(db.get_setting("amb_hide_invitee_names")) == "on"


def test_points_wave_toggle_changes_rating_screen(tmp_path):
    from handlers.amb import admin_amb_points as points
    from handlers.settings import admin_settings as st

    _ready(tmp_path, "amb_shared_toggle_wave.db")
    before, _kb = _run(points.render_points_screen())
    assert "Имена в рейтинге волны: <b>да</b>" in before

    _run(points.amb_points_toggle(_Cb("ambpt_toggle:wavenames")))
    _kb = _run(st.build_settings_group_keyboard("amb", ADMIN_ID))
    labels = [b.text for row in _kb.inline_keyboard for b in row]
    assert "🏅 Имена в рейтинге волны: скрыть" in labels

    _run(st.toggle_wave_rating_show_names(_Cb("toggle_wave_rating_show_names")))
    after, _kb = _run(points.render_points_screen())
    assert "Имена в рейтинге волны: <b>да</b>" in after
    assert _run(db.get_setting("wave_rating_show_names")) == "on"
