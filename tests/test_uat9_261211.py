"""UAT-9: маршруты организатора, которые ломались на приёмке.

Повтор уже выбранного значения, ФИО внешней формы, автобалл, битый CSV теста,
превью и поиск, экран «Тексты и настройки», амбассадоры без права, журнал и выгрузки.
"""
from __future__ import annotations

import asyncio
from html.parser import HTMLParser
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
from database import ext_forms_db as ef
from domain.settings.ops import preview_text
from domain.settings.schema import SETTINGS_SCHEMA, feature_status_lines
from domain.settings.search import match_word
from services.applications.applications import card_payload
from services.forum.quiz_import import parse_csv
from services.settings.audit import ExportDeliveryError, can_read_settings_history
from tests._dbtpl import fast_init_db
from tests._enroll38 import ready as quiz_ready


def _run(coro):
    return asyncio.run(coro)


def _state(uid=7):
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


class _Box:
    def __init__(self, data="", uid=7, text=""):
        self.data = data
        self.text = text
        self.from_user = SimpleNamespace(id=uid, username=None, full_name="Тест")
        self.bot = None
        self.chat = SimpleNamespace(type="private")
        self.message = self
        self.answers = []
        self.edits = []

    async def answer(self, text="", show_alert=False, **kw):
        self.answers.append((text, show_alert, kw.get("reply_markup"), kw.get("parse_mode", "DEFAULT")))

    async def edit_text(self, text, **kw):
        self.edits.append(text)

    async def answer_document(self, *args, **kwargs):
        return SimpleNamespace()


def _db(tmp_path, name, admin=7):
    config.DB_PATH = str(tmp_path / name)
    config.ADMIN_IDS = [admin]
    fast_init_db()


def test_repeated_enum_is_noop(tmp_path):
    from handlers.settings.admin_settings_enum import enum_options, settings_enum_pick

    _db(tmp_path, "enum.db")
    _run(db.set_setting("registration_mode", "full"))
    state = _state()
    _run(state.set_data({"setting_key": "registration_mode"}))
    index = enum_options("registration_mode").index("full")
    cb = _Box(f"settings_enum_pick:{index}")
    _run(settings_enum_pick(cb, state))
    assert cb.answers[-1][0] == "Уже выбрано. Значение не менялось."
    assert cb.edits == []
    assert _run(db.get_setting("registration_mode")) == "full"


def test_missing_fio_is_held_and_remapped(tmp_path):
    from handlers.ext_forms.admin_ext_forms import _card_text, _form_with_stats
    from handlers.ext_forms.admin_ext_forms_purpose import extf_regqset
    from services.delegations import delegations as dlg
    from services.ext_forms.ext_forms_registration import on_answer_available

    _db(tmp_path, "fio.db")
    dlg.init(SimpleNamespace(id=1, send_message=AsyncMock()), MemoryStorage())

    async def go():
        fid = await ef.create_form(
            platform="yandex", external_id="hold-fio", title="Отбор",
            purpose="registration", key_username_q="nick", reg_q_fullname="old_fio",
        )
        items = [
            {"q": "old_fio", "label": "Старое ФИО", "value": ""},
            {"q": "new_fio", "label": "ФИО", "value": "Анна Холд"},
            {"q": "nick", "label": "Ник", "value": "@AnnaHold"},
        ]
        await ef.upsert_columns(fid, [(i["q"], i["label"]) for i in items])
        await ef.insert_answer(
            form_id=fid, answer_id="a1", answered_at="2099-01-01 00:00:00",
            received_at="2099-01-01 00:00:01", payload=items, raw=None,
            matched_telegram_id=None, match_how=None,
        )
        await db.mark_reg_started(501, "@AnnaHold")
        held = await on_answer_available(fid, "a1")
        saved = await ef.get_answer(fid, "a1")
        form = await _form_with_stats(fid)
        columns = await ef.list_columns(fid)
        new_index = next(i for i, col in enumerate(columns) if col["qkey"] == "new_fio")
        cb = _Box(f"extf_regqset:{fid}:f:{new_index}")
        await extf_regqset(cb)
        user = await db.get_user(501)
        return held, saved, _card_text(form, purpose="registration"), cb, user

    held, saved, card, cb, user = _run(go())
    assert held["state"] == "missing_fio"
    assert saved["reg_state"] == "missing_fio"
    assert any(item.get("value") == "Анна Холд" for item in saved["payload"])
    assert "ФИО не найдено" in card and "Настройки регистрации" in card
    assert "ждут /start" in card
    assert cb.answers[-1][0].startswith("Сохранено. Отложенные ответы обработаны:")
    assert user["full_name"] == "Анна Холд"
    assert user["full_name"] != "-"


def test_scoring_toggle_states_scope_and_shows_unscored(tmp_path):
    from handlers.settings.admin_settings import toggle_reg_scoring_enabled

    _db(tmp_path, "score.db")

    async def go():
        await db.set_setting("event_season", "YL")
        await db.add_user({
            "telegram_id": 601, "full_name": "Текущая", "registration_date": "2026-12-01 10:00:00",
        })
        await db.add_user({
            "telegram_id": 602, "full_name": "Прошлая", "registration_date": "2026-01-01 10:00:00",
        })
        async with db._connect() as conn:
            await conn.execute("UPDATE users SET score=NULL, season='' WHERE telegram_id=601")
            await conn.execute("UPDATE users SET score=NULL, season='OLD' WHERE telegram_id=602")
            await conn.commit()
        opened = _Box("toggle_reg_scoring_enabled")
        await toggle_reg_scoring_enabled(opened)
        still = await db.get_setting("reg_scoring_enabled")
        season = _Box("toggle_reg_scoring_enabled:season")
        await toggle_reg_scoring_enabled(season)
        current = await db.get_user(601)
        past = await db.get_user(602)
        await db.set_setting("reg_scoring_enabled", "on")
        payload = await card_payload(current)
        return opened, still, season, current, past, payload

    opened, still, season, current, past, payload = _run(go())
    assert still in (None, "", "off")
    assert "Уже поданных без балла" in opened.edits[-1]
    assert "Прошлые сезоны не пересчитываются" in opened.edits[-1]
    assert current["score"] is not None
    assert past["score"] is None
    assert "Пересчитано в этом сезоне" in season.answers[-1][0]
    assert "Балл: не считался" not in str(payload)
    fresh = dict(past)
    fresh["score"] = None
    fresh["event_city"] = None
    shown = _run(card_payload(fresh))
    assert "Балл: не считался" in str(shown)


def test_corrupt_quiz_file_does_not_become_questions():
    binary = parse_csv(b"\x00\x01\xffnot,a,csv", {"Лидерство": 1}, 5)
    assert binary.questions == []
    assert binary.errors and "Тест не изменён" in binary.errors[0]
    good = parse_csv(
        "вопрос;вариант;компетенция;баллы\nКак?;Да;Лидерство;1\n".encode("utf-8"),
        {"Лидерство": 1}, 5,
    )
    assert good.questions and not good.errors


def test_quiz_screen_keeps_enrollment_and_opens_interviews(tmp_path):
    from handlers.forum.admin_quiz import render_quiz

    quiz_ready(tmp_path, "quiz.db")
    _text, kb = _run(render_quiz("msk"))
    datas = [button.callback_data for row in kb.inline_keyboard for button in row]
    assert "prog_enrset:msk" in datas
    assert "admin_interviews" in datas


def test_interview_prompt_can_return(tmp_path):
    from handlers.admin_interviews import _ask, interview_admin_value

    _db(tmp_path, "iv.db")
    state = _state()
    cb = _Box()
    _run(_ask(cb, state, "cap"))
    markup = next(item[2] for item in cb.answers if item[2] is not None)
    datas = [button.callback_data for row in markup.inline_keyboard for button in row]
    assert datas == ["admin_interviews"]
    msg = _Box(text="Отмена")
    _run(interview_admin_value(msg, state))
    assert _run(state.get_state()) is None


def test_preview_strips_tags_and_search_explains_words():
    shown = preview_text("event_name", "<b>Привет</b> {season}", samples={"season": "YL"})
    assert "<" not in shown and "Привет" in shown and "YL" in shown
    assert match_word("балл", "автобалл") == 1
    assert match_word("при", "плата") == 0
    body = SETTINGS_SCHEMA["miniapp_settings_search_empty_body_text"]["default"]
    assert "известным словам" in body


def test_apps_texts_screen_is_valid_telegram(tmp_path):
    from handlers.settings.admin_feature_screen import group_screen

    _db(tmp_path, "apps.db")
    text, kb = _run(group_screen("apps", None))
    HTMLParser().feed(text)
    assert "Настройки" in text
    assert "<b>" not in feature_status_lines(True, "да", ["<b>x</b>"])[-1]
    assert "&lt;b&gt;x&lt;/b&gt;" in feature_status_lines(True, "да", ["<b>x</b>"])[-1]
    for row in kb.inline_keyboard:
        for button in row:
            units = len((button.text or "").encode("utf-16-le")) // 2
            assert units <= 64
            assert button.callback_data


def test_ambassadors_hidden_without_capability(tmp_path):
    from handlers.settings.admin_sections import section_screen, visible_sections

    caps = {"moderate_reg", "moderate_receipts"}
    assert "amb" not in [token for token, _label in visible_sections(caps, False)]
    game = {"moderate_game"}
    tokens = [token for token, _label in visible_sections(game, False)]
    assert "amb" not in tokens and "game" in tokens

    _db(tmp_path, "amb.db", admin=1)
    uid = 880011

    async def go():
        await db.add_staff(uid, "reg_manager", 1)
        await db.set_setting("role_reg_manager_enabled", "on")
        await db.set_setting("role_caps_reg_manager", "moderate_reg\nmoderate_receipts")
        return await section_screen(uid, "amb")

    assert _run(go()) is None


def test_city_manager_does_not_read_owner_history(tmp_path):
    from handlers.settings.admin_settings_history import show_settings_history

    _db(tmp_path, "hist.db", admin=7)
    _run(db.add_staff(7, "reg_manager", 1))
    assert _run(db.set_staff_city(7, "spb"))
    assert _run(can_read_settings_history(7)) is False
    cb = _Box("admin_settings_history", uid=7)
    _run(show_settings_history(cb))
    assert "владельцу" in cb.answers[-1][0]
    assert cb.edits == []


def test_export_callers_surface_delivery_outcome(tmp_path, monkeypatch):
    from handlers.applications import admin_participants
    from handlers.comms import admin_broadcasts
    from handlers.settings import admin_partner_export, admin_settings

    _db(tmp_path, "exp.db")

    async def boom(*args, **kwargs):
        raise ExportDeliveryError("failure")

    async def unknown(*args, **kwargs):
        raise ExportDeliveryError("unknown")

    async def rows(*args, **kwargs):
        return ["Имя"], [["Анна"]]

    monkeypatch.setattr("services.settings.audit.send_audited_export", boom)
    cb = _Box("admin_export_csv")
    _run(admin_settings.show_admin_export(cb))
    assert "Telegram не принял файл" in cb.answers[-1][0]

    monkeypatch.setattr("services.settings.audit.send_audited_export", unknown)
    msg = _Box(text="/export")
    _run(admin_broadcasts.cmd_export(msg))
    assert "Не удалось понять, дошёл ли файл" in msg.answers[-1][0]

    monkeypatch.setattr(admin_partner_export, "send_audited_export", boom)
    partner = _Box("admin_export_partner")
    _run(admin_partner_export.show_partner_export(partner))
    assert "Telegram не принял файл" in partner.answers[-1][0]

    monkeypatch.setattr(admin_participants, "export_participants_csv", rows)
    monkeypatch.setattr("services.settings.audit.send_audited_export", unknown)
    people = _Box("admin_export_participants")
    _run(admin_participants.export_participants(people))
    assert "Не удалось понять, дошёл ли файл" in people.answers[-1][0]
