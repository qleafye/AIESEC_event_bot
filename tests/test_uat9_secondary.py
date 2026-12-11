"""UAT-9 secondary: потеря доступа к форме, люди против ответов, чек-ин, даты, рейтинг, справочник, /find."""
from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

from config import config
from database import db
from database import ext_forms_db as ef
from tests._dbtpl import fast_init_db

ROOT = Path(__file__).resolve().parents[1]


def _run(coro):
    return asyncio.run(coro)


def _db(tmp_path):
    config.DB_PATH = str(tmp_path / "uat9_secondary.db")
    fast_init_db()


def test_google_lost_access_says_restore_role_is_enough():
    from services.ext_forms.ext_forms_google import _no_access_error

    human = _no_access_error().human
    assert "«Читатель»" in human
    assert "пришлите ссылку" not in human
    assert "достаточно" in human


def test_yandex_reauth_says_login_is_enough():
    from services.ext_forms.ext_forms_yandex_sync import sync_error_text

    err = sync_error_text("forbidden")
    assert "войдите заново" in err
    assert "подключать не нужно" in err


def test_degraded_card_keeps_form_active(tmp_path):
    from handlers.ext_forms.admin_ext_forms import _card_text

    _db(tmp_path)

    async def go():
        gid = await ef.create_form(platform="google", external_id="sheet", title="Гугл")
        await ef.set_form_sync(gid, last_sync_at="2026-12-01", sync_error=_no_access())
        yid = await ef.create_form(platform="yandex", external_id="ya", title="Яндекс")
        forms = {row["id"]: row for row in await ef.list_forms()}
        return gid, yid, forms

    gid, yid, forms = _run(go())
    google = _card_text(forms[gid])
    assert "принимает ответы" not in google
    assert "ссылку заново присылать не нужно" in google
    assert _run(ef.get_form(gid))["status"] == "active"
    yandex = _card_text(forms[yid], access_lost=True)
    assert "принимает ответы" not in yandex
    assert "форму заново подключать не нужно" in yandex
    assert "принимает ответы" in _card_text(forms[yid])


def _no_access() -> str:
    from services.ext_forms.ext_forms_google import _no_access_error

    return _no_access_error().human


def test_alert_respects_notify_toggle(tmp_path, monkeypatch):
    import services.ext_forms.ext_forms_notify as notify

    _db(tmp_path)
    calls = []

    async def fake_notify(bot, cap, text, parse_mode=None):
        calls.append((cap, text))

    monkeypatch.setattr(notify, "notify_by_capability", fake_notify)

    async def muted():
        cid = await ef.create_connection(
            platform="yandex", org_id=None, org_header=None, access_token="t" * 20,
            refresh_token="r" * 20, expires_at=None, created_by=1,
        )
        await ef.set_connection_status(cid, "needs_reauth")
        fid = await ef.create_form(
            platform="yandex", external_id="muted", title="Тихая", connection_id=cid,
        )
        await ef.set_form_notify(fid, False)
        return fid

    fid = _run(muted())
    assert _run(notify.alert_reauth(object())) == 0
    assert calls == []
    _run(ef.set_form_notify(fid, True))
    assert _run(notify.alert_reauth(object())) == 1
    assert calls[0][0] == "settings"
    assert "🔑 Войти через Яндекс" in calls[0][1]
    assert "подключать не нужно" in calls[0][1]
    assert _run(notify.alert_reauth(object())) == 0


def test_alert_without_forms_still_sends(tmp_path, monkeypatch):
    import services.ext_forms.ext_forms_notify as notify

    _db(tmp_path)
    calls = []

    async def fake_notify(bot, cap, text, parse_mode=None):
        calls.append(text)

    monkeypatch.setattr(notify, "notify_by_capability", fake_notify)

    async def bare():
        cid = await ef.create_connection(
            platform="yandex", org_id=None, org_header=None, access_token="t" * 20,
            refresh_token="r" * 20, expires_at=None, created_by=1,
        )
        await ef.set_connection_status(cid, "needs_reauth")

    _run(bare())
    assert _run(notify.alert_reauth(object())) == 1
    assert calls


def test_waiting_people_differ_from_raw_answers(tmp_path):
    from handlers.ext_forms.admin_ext_forms import _card_text

    _db(tmp_path)

    async def go():
        fid = await ef.create_form(
            platform="yandex", external_id="reg", title="Рег", purpose="registration",
        )
        for aid, needle in (("a", "@Ivan"), ("b", "ivan"), ("c", "Other"), ("d", None), ("e", "-")):
            await ef.insert_answer(
                form_id=fid, answer_id=aid, answered_at="2026-01-01", received_at="2026-01-01",
                payload=[], raw="{}", matched_telegram_id=None, match_how=None,
                username_needle=needle,
            )
            row = await ef.get_answer(fid, aid)
            await ef.set_answer_reg(row["id"], "waiting", None)
            assert await ef.get_answer(fid, aid) is not None
        form = next(row for row in await ef.list_forms() if row["id"] == fid)
        return form

    form = _run(go())
    assert form["reg_waiting"] == 5
    assert form["reg_waiting_people"] == 2
    text = _card_text(form, purpose="registration")
    assert "2 чел. по нику, ответов: 5" in text


def test_checkin_username_and_receipt_and_period():
    from database.db import username_needle
    from services.checkin_broadcast import qr_send_report
    from services.forum.checkin_copy import no_response_clause, period_tail
    from services.forum_day_report import send_receipt

    assert username_needle("@@u") == "u"
    assert username_needle("@user") == "user"
    assert username_needle("@") is None
    assert username_needle("-") is None
    assert username_needle("@-") is None
    report = qr_send_report({
        "sent": 1, "total": 4, "failed": 4,
        "failures": [
            {"reason": "other", "user": {"username": "@@u", "full_name": "А", "telegram_id": 1}},
            {"reason": "other", "user": {"username": "-", "full_name": "Б", "telegram_id": 2}},
            {"reason": "other", "user": {"username": "@", "full_name": "В", "telegram_id": 3}},
            {"reason": "other", "user": {"username": "@user", "full_name": "Г", "telegram_id": 4}},
        ],
    })
    assert "(@u)" in report and "(@user)" in report
    assert "(@-)" not in report and "(@)" not in report
    assert no_response_clause(2, 5).startswith("без ответа 2 из 5")
    assert "кому отправили вопрос" in no_response_clause(2, 5)
    assert "сегодня" in period_tail("2026-10-03")
    assert "весь форум" in period_tail(None)
    assert send_receipt({
        "chat_delivered": True, "dm_delivered": 1, "chat_title": "  ", "chat_id": -100,
    }) == "Отправлено: чат -100 ✅, лично 1 держателю."
    assert send_receipt({
        "chat_delivered": True, "dm_delivered": 21, "chat_title": "Орг", "chat_id": 5,
    }) == "Отправлено: Орг ✅, лично 21 держателю."
    for count in (0, 2, 5, 11):
        text = send_receipt({
            "chat_delivered": False, "dm_delivered": count, "chat_title": "", "chat_id": None,
        })
        assert text.startswith("Отправлено: чат не привязан")
        assert f"лично {count} держателям." in text


def test_qr_prefix_follows_forum_window(tmp_path, monkeypatch):
    import services.infra.timeutil as timeutil
    from services.forum.checkin_copy import qr_setting_prefix

    _db(tmp_path)
    _run(db.set_setting("forum_date", "03.10.2026"))
    monkeypatch.setattr(timeutil, "msk_now", lambda: datetime(2026, 10, 1, 12, 0))
    assert "Настройки QR на 03.10.2026" in _run(qr_setting_prefix(None))
    assert "не сегодняшний вход" in _run(qr_setting_prefix(None))
    monkeypatch.setattr(timeutil, "msk_now", lambda: datetime(2026, 10, 3, 12, 0))
    assert _run(qr_setting_prefix(None)).startswith("Сегодняшний вход")
    _run(db.set_setting("forum_date", ""))
    assert "Дата форума не задана" in _run(qr_setting_prefix(None))


def test_participant_date_uses_forum_date_and_keeps_free_text(tmp_path):
    from services.forum.event_info import city_name_without_stale_date, delegate_event_date

    _db(tmp_path)
    _run(db.set_setting("forum_date", "15.11.2026"))
    _run(db.set_setting("event_date", "12 сентября 2025"))
    from miniapp.routers.hub import _participant_event_dates

    assert _run(delegate_event_date(None)) == "15.11.2026"
    assert _run(_participant_event_dates(None, "ru", {})) == "15.11.2026"
    assert city_name_without_stale_date("Москва, 30-31 октября", "15.11.2026") == "Москва"
    assert city_name_without_stale_date("Ростов-на-Дону", "15.11.2026") == "Ростов-на-Дону"
    _run(db.set_setting("forum_date", ""))
    _run(db.set_setting("event_date", "весна, кампус"))
    assert _run(delegate_event_date(None)) == "весна, кампус"
    assert _run(_participant_event_dates(None, "ru", {})) == "весна, кампус"
    assert city_name_without_stale_date("Москва, 30-31 октября", None) == "Москва, 30-31 октября"


def test_ranking_notes_do_not_mask_names():
    from domain.game.labels import public_participant_name
    from services.game.ranking_notes import chat_earn_note, coin_earn_note, season_sentence, wave_earn_note

    assert season_sentence("") == "Сезон не задан."
    assert season_sentence("YL'26") == "Сезон: YL'26."
    assert "магазин" in coin_earn_note("ru")
    assert "Shop purchases" in coin_earn_note("en")
    assert "Волна" not in wave_earn_note("en")
    assert "баллы этой волны" in wave_earn_note("ru").lower()
    assert " LC" not in chat_earn_note()
    screen = (ROOT / "handlers" / "user_actions.py").read_text(encoding="utf-8")
    assert "public_participant_name" in screen
    assert public_participant_name("Анна Тестова", None) == "Анна Тестова"
    assert public_participant_name("123456789", None) == "Участник"
    board = (ROOT / "miniapp" / "static" / "js" / "screens" / "leaderboard.js").read_text(encoding="utf-8")
    assert "board.season" in board and "board.earn_note" in board


def test_lookup_confirm_names_the_consequence():
    from handlers.settings.admin_lookup import (
        _merge_confirm_text, _qr_action, _reject_confirm_text, _sel_action,
    )

    assert _qr_action("admin_lookup:qr:university:0:4") == (False, "university", "0", "4")
    assert _qr_action("admin_lookup:qr:do:city:2:9") == (True, "city", "2", "9")
    assert _sel_action("admin_lookup:sel:1") == (False, 1)
    assert _sel_action("admin_lookup:sel:go:1") == (True, 1)
    rejected = _reject_confirm_text("МГУ")
    assert "уйдёт из очереди" in rejected and "останется" in rejected and "не добавится" in rejected
    merged = _merge_confirm_text("мгу", "МГУ")
    assert "псевдоним" in merged and "не перепишутся" in merged


def test_find_prompt_lists_supported_identifiers():
    from handlers.applications.admin_find import _ASK, _NAME, _NOT_PERSON

    for text in (_ASK, _NAME, _NOT_PERSON):
        assert "@username" in text and "id" in text and "t.me" in text
    assert "переслан" in _ASK
    assert "Не понял" in _NAME and "не имя" in _NAME
    ui = (ROOT / "miniapp" / "static" / "js" / "ui.js").read_text(encoding="utf-8")
    assert "replace(/^@+/" in ui and 'clean === "-"' in ui
    scanner = (ROOT / "miniapp" / "static" / "js" / "screens" / "scanner.js").read_text(encoding="utf-8")
    assert "Пришли за форум" in scanner and "За форум:" in scanner
