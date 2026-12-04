"""Phase 2 admin pure-helper tests: callback parse, card renderer, settings guide."""
import asyncio
import json
import sqlite3
import types as _types

from aiogram import F

from config import config
from database import db
from handlers import admin
from handlers.applications import admin_moderation
from handlers.applications.admin_moderation import (  # Phase 13 (13-06): moderation moved here
    _parse_appr,
    _render_application_card,
)
from handlers.access.admin_roles import (  # Phase 13 (13-04): settings-guide moved here
    _render_settings_guide,
    SETTINGS_GUIDE_SECTIONS,
    SETTINGS_GUIDE_KEYS,
)
from tests._dbtpl import fast_init_db


def test_parse_appr_with_id():
    assert _parse_appr("appr_approve:123") == ("appr_approve", 123)


def test_parse_appr_no_id():
    assert _parse_appr("appr_all") == ("appr_all", None)


def test_parse_appr_bad_id():
    assert _parse_appr("appr_x:abc") == ("appr_x", None)


def test_card_shows_position_and_escapes():
    user = {"full_name": "<b>hack</b>", "city": "Москва", "resume_file_id": "f1"}
    out = _render_application_card(user, 1, 3)
    assert "1/3" in out
    assert "<b>hack</b>" not in out  # escaped
    assert "&lt;b&gt;hack" in out
    assert "файлом" in out  # резюме файлом → кнопка ниже


def test_card_no_resume_marker():
    out = _render_application_card({"full_name": "Иван"}, 2, 2)
    assert "📎 Резюме: нет" in out


def test_card_shows_resume_text():
    # Таня п.4: текст-резюме виден прямо в карточке (обрезка длинного).
    out = _render_application_card({"full_name": "Иван", "resume_text": "мой богатый опыт"}, 1, 1)
    assert "Резюме (текст)" in out
    assert "мой богатый опыт" in out


def test_settings_guide_speaks_russian_not_raw_keys():
    """Quick 260726-0bc: the guide is read by DXP managers — it must show human labels and
    the CURRENT value in words, never raw bot_settings keys."""
    current = {key: None for key in SETTINGS_GUIDE_KEYS}
    current["full_approval"] = "manual"
    current["pending_notify_mode"] = "instant"
    chunks = _render_settings_guide(SETTINGS_GUIDE_SECTIONS, current)
    out = "\n".join(chunks)

    assert "Одобрение для полной формы" in out
    assert "вручную (через «📋 Заявки»)" in out       # resolved value, not "manual"
    assert "о каждой заявке" in out            # resolved value, not "instant"
    assert "по умолчанию" in out                      # unset keys show their default
    for raw_key in ("pending_notify_mode", "full_approval", "preselect_tab"):
        assert raw_key not in out


def test_settings_guide_chunks_fit_telegram_limit():
    current = {key: None for key in SETTINGS_GUIDE_KEYS}
    for chunk in _render_settings_guide(SETTINGS_GUIDE_SECTIONS, current):
        assert len(chunk) <= 4096


# ── WR-01: mass-approve welcome drain must run even if the confirm edit throws ─

class _RaisingMessage:
    async def edit_text(self, *a, **k):
        raise RuntimeError("Bad Request: message can't be edited (too old)")


class _FakeCallbackWR01:
    def __init__(self, uid):
        self.from_user = type("U", (), {"id": uid})()
        self.message = _RaisingMessage()
        self.bot = object()
        self.answered = False
        # CR-02 (Phase 07.2): appr_all_yes теперь читает город из callback_data. Форма без
        # двоеточия = «города не назвали», и при выключенном модуле это штатный путь.
        self.data = "appr_all_yes"

    async def answer(self, *a, **k):
        self.answered = True


async def _no_admin_city(admin_id):
    """Модуль городов выключен — этот файл проверяет порядок drain/edit, а не привязку к
    городу; так тест остаётся герметичным и не зависит от того, куда смотрит config.DB_PATH."""
    return None


def _wr01_mass_payloads():
    conn = sqlite3.connect(config.DB_PATH)
    try:
        rows = conn.execute(
            "SELECT payload FROM miniapp_outbox WHERE kind = ?",
            ("application_mass_approved",),
        ).fetchall()
    finally:
        conn.close()
    return [json.loads(row[0]) for row in rows]


def test_wr01_welcome_drain_scheduled_despite_edit_failure(monkeypatch, tmp_path):
    """WR-01: «Принять всех» пишет пачку в miniapp_outbox до хрупкого edit_text.

    Кнопка сама mass_approve_effects не зовёт: приветствие шлёт drain после рестарта.
    Повтор по пустому списку новую строку не добавляет.

    Own temp DB (не полагаемся на state, оставленный соседними тестами файла/сессии) —
    appr_all_yes по пути читает тихие часы (`quiet_hours.manager_notice`), которым нужна
    живая таблица `bot_settings`; без своей инициализации тест ловил «no such table» только
    при запуске в одиночку/первым в сессии."""
    uid = 42
    config.DB_PATH = str(tmp_path / "wr01.db")
    fast_init_db()
    monkeypatch.setattr(config, "ADMIN_IDS", [uid])
    effects = []
    claims = [
        ([1, 2, 3], {"credited": 0, "coins": 0, "ambassadors": 0}),
        ([], {"credited": 0, "coins": 0, "ambassadors": 0}),
        ([], {"credited": 0, "coins": 0, "ambassadors": 0}),
    ]

    async def fake_claim_approve_all_with_credits(scope, messenger=None):
        return claims.pop(0)

    async def fake_mass_approve_effects(*args, **kwargs):
        effects.append((args, kwargs))

    async def fake_admin_keyboard_for(admin_id):
        return None

    async def fake_show(msg, state):
        return None

    monkeypatch.setattr(admin_moderation, "claim_approve_all_with_credits", fake_claim_approve_all_with_credits)
    monkeypatch.setattr(admin_moderation, "mass_approve_effects", fake_mass_approve_effects, raising=False)
    monkeypatch.setattr(
        "services.applications.application_effects.mass_approve_effects",
        fake_mass_approve_effects,
    )
    monkeypatch.setattr(admin_moderation, "admin_keyboard_for", fake_admin_keyboard_for)
    monkeypatch.setattr(admin_moderation, "admin_selected_city", _no_admin_city)
    monkeypatch.setattr(admin_moderation, "_show_current_card", fake_show)

    cb = _FakeCallbackWR01(uid)

    async def go():
        await admin_moderation.appr_all_yes(cb, None)  # edit_text will raise inside
        await admin_moderation.appr_all_yes(cb, None)  # пустой список, повтор
        await admin_moderation.appr_all_yes(cb, None)

    asyncio.run(go())

    assert _wr01_mass_payloads() == [{"ids": [1, 2, 3]}]
    assert effects == []  # кнопка не зовёт mass_approve_effects
    assert cb.answered  # handler completed (callback.answer reached)


# ── WR-03: a /command typed mid-rejection must abort, not become the reason ────

def test_wr03_reject_cancel_filter_catches_commands_and_cancel():
    """The appr_reject_cancel filter must match «Отмена» and ANY /command (so the reason
    catch-all never swallows a command), but not a normal reason line."""
    filt = F.text.in_({"Отмена"}) | F.text.startswith("/")

    def m(t):
        return _types.SimpleNamespace(text=t)

    assert filt.resolve(m("/broadcast"))
    assert filt.resolve(m("/cancel"))
    assert filt.resolve(m("Отмена"))
    assert not filt.resolve(m("не подходит по критериям отбора"))


# ── WR-04: stale mass-approve confirm re-click must not re-drain / lie ─────────

class _EditMessage:
    def __init__(self):
        self.edited = None

    async def edit_text(self, text, **k):
        self.edited = text


class _FakeCallbackWR04:
    def __init__(self, uid):
        self.from_user = type("U", (), {"id": uid})()
        self.message = _EditMessage()
        self.bot = object()
        self.answered = None
        self.data = "appr_all_yes"  # CR-02: см. комментарий в _FakeCallbackWR01

    async def answer(self, text=None, **k):
        self.answered = text


def test_wr04_stale_reclick_no_drain_and_honest_message(monkeypatch):
    uid = 42
    monkeypatch.setattr(config, "ADMIN_IDS", [uid])
    drained = []

    async def fake_claim_approve_all_with_credits(scope, messenger=None):
        return [], {"credited": 0, "coins": 0, "ambassadors": 0}  # second click on a stale dialog: nothing left to approve

    async def fake_welcome(bot, ids):
        drained.append(ids)

    async def fake_show(msg, state):
        return None

    async def fake_admin_keyboard_for(admin_id):
        return None

    monkeypatch.setattr(admin_moderation, "claim_approve_all_with_credits", fake_claim_approve_all_with_credits)
    monkeypatch.setattr(admin_moderation, "mass_approve_effects", fake_welcome, raising=False)
    monkeypatch.setattr(admin_moderation, "admin_keyboard_for", fake_admin_keyboard_for)
    monkeypatch.setattr(admin_moderation, "_show_current_card", fake_show)
    monkeypatch.setattr(admin_moderation, "admin_selected_city", _no_admin_city)

    cb = _FakeCallbackWR04(uid)
    asyncio.run(admin_moderation.appr_all_yes(cb, None))

    assert drained == []  # no welcome drain on the empty re-click
    assert cb.answered == "Уже обработано"
    assert cb.message.edited == "Заявки уже обработаны."
