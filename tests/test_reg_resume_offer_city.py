"""Город черновика на трёх кнопках экрана незаконченной анкеты.

«К проверке ответов», «Продолжить с шага N» и «Начать заново». Другого чтения
нет. `{step}` и `{total}` подставляются в `tr_fmt` после выбора шаблона. Фраза
«У тебя есть незаконченная анкета» остаётся общей.
"""
import asyncio
import time
from pathlib import Path

from config import config
from database import db
import domain.cities as cities
from domain.regform.engine import STEP_DONE
from handlers.reg import reg_resume
from tests._dbtpl import fast_init_db


FLAGGED = (
    "reg_resume_review_label",
    "reg_resume_continue_label",
    "reg_resume_restart_label",
)
STILL_GLOBAL = (
    "reg_resume_restart_confirm_text",
    "reg_resume_after_restart_text",
)
PHRASE = "У тебя есть незаконченная анкета — что дальше?"
_SRC = Path(__file__).resolve().parents[1] / "handlers" / "reg" / "reg_resume.py"


class _User:
    def __init__(self, uid):
        self.id = uid


class _Chat:
    def __init__(self, cid):
        self.id = cid


class _Message:
    def __init__(self, uid):
        self.from_user = _User(uid)
        self.chat = _Chat(uid)
        self.sent = []

    async def answer(self, text=None, reply_markup=None, parse_mode=None, *a, **k):
        self.sent.append((text, reply_markup))


def _db_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_reg_resume_offer_city.db")
    fast_init_db()
    config.ADMIN_IDS = [1]


def _offer_slice():
    body = _SRC.read_text(encoding="utf-8")
    start = body.index("async def offer_resume")
    end = body.index("async def resume_from_draft")
    return body[start:end]


async def _fixed_steps(_probe):
    return ["full_name", "phone"]


def _buttons(city, step):
    async def load():
        draft = {"kind": "new", "participant_type": "full", "step": step, "answers": {}}
        if city is not None:
            draft["event_city"] = city
        msg = _Message(10401)
        await reg_resume.offer_resume(msg, draft)
        labels = {}
        phrase = None
        for text, markup in msg.sent:
            phrase = text
            for row in getattr(markup, "inline_keyboard", None) or []:
                for btn in row:
                    labels[btn.callback_data] = btn.text
        return labels.get("reg_resume:continue"), labels.get("reg_resume:restart"), phrase

    return asyncio.run(load())


def test_offer_resume_buttons_follow_draft_city(tmp_path):
    """Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль — на трёх подписях."""
    for key in FLAGGED:
        assert cities.is_per_city(key) is True, key
    for key in STILL_GLOBAL:
        assert cities.is_per_city(key) is False, key

    fn = _offer_slice()
    for key in FLAGGED:
        assert f'get_setting_typed_for_city("{key}", draft.get("event_city"))' in fn
        assert f'get_setting_typed("{key}")' not in fn
    assert "tr_fmt(" in fn
    assert fn.index("reg_resume_continue_label") < fn.index("step=step_no, total=total")
    assert f'say(message, "{PHRASE}"' in fn

    _db_ready(tmp_path)
    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    saved_steps = reg_resume._get_enabled_steps
    reg_resume._get_enabled_steps = _fixed_steps
    try:
        cities.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities._cities_loaded_at = time.monotonic()

        shared = {
            "reg_resume_continue_label": "ОБЩИЙ {step} из {total}",
            "reg_resume_review_label": "ОБЩАЯ ПРОВЕРКА",
            "reg_resume_restart_label": "ОБЩИЙ ЗАНОВО",
        }
        own = {
            "reg_resume_continue_label": "ГОРОД {step} из {total}",
            "reg_resume_review_label": "ГОРОД ПРОВЕРКА",
            "reg_resume_restart_label": "ГОРОД ЗАНОВО",
        }
        disabled = {
            "reg_resume_continue_label": "ВЫКЛ {step} из {total}",
            "reg_resume_review_label": "ВЫКЛ ПРОВЕРКА",
            "reg_resume_restart_label": "ВЫКЛ ЗАНОВО",
        }
        common = ("ОБЩИЙ 2 из 2", "ОБЩАЯ ПРОВЕРКА", "ОБЩИЙ ЗАНОВО")
        city_row = ("ГОРОД 2 из 2", "ГОРОД ПРОВЕРКА", "ГОРОД ЗАНОВО")
        off_row = ("ВЫКЛ 2 из 2", "ВЫКЛ ПРОВЕРКА", "ВЫКЛ ЗАНОВО")

        async def seed():
            await db.set_setting("event_city_enabled", "on")
            for key, value in shared.items():
                await db.set_setting(key, value)
            for key, value in own.items():
                await db.set_setting(cities.per_city_key(key, "msk"), value)
            for key, value in disabled.items():
                await db.set_setting(cities.per_city_key(key, "kzn"), value)

        asyncio.run(seed())

        def row(city):
            cont, restart, phrase = _buttons(city, "phone")
            review, restart_done, phrase_done = _buttons(city, STEP_DONE)
            assert phrase == PHRASE
            assert phrase_done == PHRASE
            assert restart == restart_done
            return cont, review, restart

        assert row("msk") == city_row
        assert "{step}" not in row("msk")[0]
        assert "{total}" not in row("msk")[0]
        assert row("spb") == common
        assert row(None) == common
        assert row("*") == common
        assert row("kzn") == off_row

        async def clear_own():
            for key in FLAGGED:
                await db.set_setting(cities.per_city_key(key, "msk"), "")

        asyncio.run(clear_own())
        assert row("msk") == common

        async def restore_and_off():
            for key, value in own.items():
                await db.set_setting(cities.per_city_key(key, "msk"), value)
            await db.set_setting("event_city_enabled", "off")

        asyncio.run(restore_and_off())
        assert row("msk") == common
    finally:
        reg_resume._get_enabled_steps = saved_steps
        cities.set_cities_for_test(saved)
        cities._cities_loaded_at = loaded
