"""Переход с главной делегата к действующему меню и /certificate."""
from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from database import certificates_db as cdb, db
from handlers.forum import certificates as certificate_handler
from keyboards.builders import get_main_menu_kb
from miniapp import telegram_api
from miniapp.routers import hub
from services.forum import certificates as certs
from tests.test_miniapp_routes import DELEGATE_ID, PENDING_ID, _cfg, _client, _hdr, _seed, _set, _standard_seed, _use_tmp_db


NOW = datetime(2026, 12, 22, 12)
BOT_URL = "https://t.me/YouLead_test_bot"
QR_LABEL = "Билет участника и регистрация на площадке"


def _update_user(**fields):
    async def write():
        assignments = ", ".join(f"{field} = ?" for field in fields)
        async with db._connect() as conn:
            await conn.execute(f"UPDATE users SET {assignments} WHERE telegram_id = ?", (*fields.values(), DELEGATE_ID))
            await conn.commit()

    asyncio.run(write())


def _entry(point="entry", day="2026-12-22"):
    return asyncio.run(db.record_checkin(DELEGATE_ID, point, source="manual", scanned_at=f"{day} 10:30:00"))


def _hub(client, **headers):
    response = client.get("/app/api/hub", headers={**_hdr(DELEGATE_ID), **headers})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def visit(tmp_path, monkeypatch):
    monkeypatch.setattr(hub, "today_msk", NOW.date)
    monkeypatch.setattr(db, "msk_now", lambda: NOW)
    monkeypatch.setattr(certs, "msk_now", lambda: NOW)
    monkeypatch.setattr(telegram_api, "get_user_profile_photos", AsyncMock(return_value={"photos": []}))
    path = _use_tmp_db(tmp_path, "hub_visit.db")
    _standard_seed()
    _update_user(event_city="spb", season="YL'27")
    _seed(settings={
        "checkin_qr_enabled": "on",
        "event_type": "forum",
        "event_season": "YL'27",
        "event_city_enabled": "on",
        "forum_date__city__spb": "22.12.2026",
        "forum_date__city__msk": "25.12.2026",
        "menu_checkin_qr_label__city__spb": QR_LABEL,
        "sos_active_days__city__spb": "1",
        "payment_enabled": "off",
    })
    return _client(_cfg(path))


def test_pass_uses_actual_menu_and_rechecks_configuration(visit):
    before = asyncio.run(db.get_user(DELEGATE_ID))
    for label in (QR_LABEL, "Пропуск для входа"):
        _set("menu_checkin_qr_label__city__spb", label)
        menu = asyncio.run(get_main_menu_kb(DELEGATE_ID))
        assert label in [button.text for row in menu.keyboard for button in row]
        action = _hub(visit)["visit_action"]
        assert action["kind"] == "pass"
        assert f"«{label}»" in action["text"]
        assert action["bot_url"] == BOT_URL
        assert _hub(visit)["visit_action"] == action
    assert asyncio.run(db.get_user(DELEGATE_ID)) == before

    _set("menu_checkin_qr__city__spb", "off")
    menu = asyncio.run(get_main_menu_kb(DELEGATE_ID))
    assert "Пропуск для входа" not in [button.text for row in menu.keyboard for button in row]
    assert _hub(visit)["visit_action"] is None
    _set("menu_checkin_qr__city__spb", "on")
    _set("checkin_qr_enabled", "off")
    assert _hub(visit)["visit_action"] is None


def test_pass_checks_city_day_and_only_todays_entry(visit):
    _entry("training")
    _entry("session:1")
    _entry(day="2026-12-21")
    body = _hub(visit)
    assert body["visit_action"]["kind"] == "pass"
    assert "21.12" in body["checkin_status_fact"]

    for city in (None, "unknown", "msk"):
        _update_user(event_city=city)
        assert _hub(visit)["visit_action"] is None
    _update_user(event_city="spb")
    _set("city_enabled__spb", "off")
    assert _hub(visit)["visit_action"] is None
    _set("city_enabled__spb", "on")
    _entry()
    body = _hub(visit)
    assert body["visit_action"] is None
    assert "10:30" in body["checkin_status_fact"]


def test_preview_payment_and_stale_season(visit):
    assert _hub(visit, **{"X-Staff-Preview": "1"})["visit_action"] is None
    visit.cookies.set("staff_preview", "1")
    assert _hub(visit)["visit_action"] is None
    visit.cookies.clear()
    assert visit.get("/app/api/hub", headers=_hdr(PENDING_ID)).status_code == 403

    _set("payment_enabled", "on")
    _set("reg_form_status_screen", "on")
    _set("payment_options", "Билет|2500")
    _update_user(payment_status="not_paid", payment_option="Билет", payment_due="21.12.2026 18:00")
    assert _hub(visit)["visit_action"] is None
    status = visit.get("/app/api/hub/status", headers=_hdr(DELEGATE_ID)).json()
    assert status["payment"]["amount"] == 2500
    _update_user(payment_status="receipt_sent")
    assert _hub(visit)["visit_action"] is None
    status = visit.get("/app/api/hub/status", headers=_hdr(DELEGATE_ID)).json()
    assert status["payment"]["status_label"]
    _update_user(payment_status="paid")
    assert _hub(visit)["visit_action"]["kind"] == "pass"

    _set("event_season", "YL'28")
    response = visit.get("/app/api/hub", headers=_hdr(DELEGATE_ID))
    assert response.status_code == 403
    assert response.json()["kind"] == "past_season"


def test_certificate_uses_opening_entitlement_templates_and_existing_command(visit):
    _set("checkin_qr_enabled", "off")
    asyncio.run(cdb.set_open_at("2026-12-22 12:01"))
    asyncio.run(cdb.set_template("participant", "2026-12-22", "FILE", 1))
    _entry()
    assert _hub(visit)["visit_action"] is None

    asyncio.run(cdb.set_open_at("2026-12-22 12:00"))
    body = _hub(visit)
    assert body["checkin_status_fact"] is None
    assert body["visit_action"]["kind"] == "certificate"
    assert "/certificate" in body["visit_action"]["text"]
    assert "подтвердите имя" in body["visit_action"]["text"]
    assert "FILE" not in repr(body)

    message = SimpleNamespace(
        from_user=SimpleNamespace(id=DELEGATE_ID, username="t", full_name="Test Delegate"),
        answer=AsyncMock(), answer_document=AsyncMock(),
    )
    state = SimpleNamespace(clear=AsyncMock())
    asyncio.run(certificate_handler.certificate_command(message, state))
    message.answer.assert_awaited_once()
    assert "Всё верно?" in message.answer.call_args.args[0]
    message.answer_document.assert_not_awaited()

    asyncio.run(cdb.record_send(DELEGATE_ID, "participant"))
    assert "исправить имя" in _hub(visit)["visit_action"]["text"]
    asyncio.run(cdb.set_open_at(None))
    assert _hub(visit)["visit_action"] is None


def test_certificate_without_entitlement_or_matching_template(visit):
    _set("checkin_qr_enabled", "off")
    asyncio.run(cdb.set_open_at("2026-12-22 12:00"))
    asyncio.run(cdb.set_template("participant", "2026-12-21", "FILE", 1))
    _entry("session:1")
    assert _hub(visit)["visit_action"] is None
    _entry()
    assert _hub(visit)["visit_action"] is None
    asyncio.run(cdb.set_template("participant", "all", "FILE", 1))
    assert _hub(visit)["visit_action"]["kind"] == "certificate"


def test_language_and_missing_bot_address(visit):
    _set("delegate_lang_enabled", "on")
    _set("menu_checkin_qr_label__city__spb", "🎟 Мой QR")
    _update_user(lang="en")
    assert "My QR" in _hub(visit)["visit_action"]["text"]
    _update_user(lang="ru")
    assert "Мой QR" in _hub(visit)["visit_action"]["text"]

    no_bot = _client(_cfg(str(db.config.DB_PATH), bot_username=""))
    action = _hub(no_bot)["visit_action"]
    assert action["bot_url"] is None
    assert action["kind"] == "pass"


def test_browser_visit_handoff_and_reopen(visit):
    pw = pytest.importorskip("playwright.sync_api")
    _set("menu_checkin_qr_label__city__spb", "Пропуск" * 16)

    def open_certificate():
        _set("menu_checkin_qr__city__spb", "off")
        _entry()
        asyncio.run(cdb.set_open_at("2026-12-22 12:00"))
        asyncio.run(cdb.set_template("participant", "all", "FILE", 1))

    with pw.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).exists():
            pytest.skip("Локальный Chromium отсутствует")
        browser = driver.chromium.launch(headless=True, args=["--disable-background-networking"])
        page = browser.new_page(viewport={"width": 390, "height": 844}, service_workers="block")
        failed_hub = False
        init_data = json.dumps(_hdr(DELEGATE_ID)["X-Telegram-Init-Data"])
        page.add_init_script(f"""window.Telegram = {{ WebApp: {{
            initData: {init_data}, ready() {{}}, expand() {{}},
            openTelegramLink(url) {{ (window.botLinks ??= []).push(url); }},
        }} }};""")

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != "testserver":
                route.fulfill(status=200, content_type="text/javascript", body="")
            elif failed_hub and url.path == "/app/api/hub":
                route.abort()
            else:
                path = url.path + ("?" + url.query if url.query else "")
                response = visit.get(path, headers=route.request.headers)
                route.fulfill(status=response.status_code, content_type=response.headers.get("content-type"),
                              body=response.content)

        page.route("**/*", serve)
        page.goto("https://testserver/app#/hub")
        card = page.get_by_role("region", name="Пропуск на форум")
        link = card.get_by_role("link", name="Открыть бот в Телеграме")
        pw.expect(link).to_have_attribute("href", BOT_URL)
        pw.expect(card).to_contain_text("Пропуск" * 16)
        for theme in ("light", "dark"):
            page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
            for width in (320, 390, 768, 1366):
                page.set_viewport_size({"width": width, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth") <= width
                if width == 320:
                    # Проверяем именно стартовые кадры, даже если переход уже закончился.
                    widths = page.evaluate("""() => {
                        const root = document.documentElement;
                        const screen = document.getElementById("screen");
                        const original = root.dataset.motion;
                        const sizes = [];
                        try {
                            root.dataset.motion = "full";
                            for (const direction of ["m-from-right", "m-from-left"]) {
                                screen.classList.add(direction);
                                sizes.push(root.scrollWidth);
                                screen.classList.remove(direction);
                            }
                        } finally {
                            if (original === undefined) delete root.dataset.motion;
                            else root.dataset.motion = original;
                        }
                        return sizes;
                    }""")
                    assert widths == [width, width]
                assert link.bounding_box()["height"] >= 44
        link.dblclick()
        assert page.evaluate("window.botLinks") == [BOT_URL]
        link.focus()
        link.press("Enter")
        assert page.evaluate("window.botLinks") == [BOT_URL, BOT_URL]

        failed_hub = True
        with page.expect_event("requestfailed", predicate=lambda req: urlsplit(req.url).path == "/app/api/hub"):
            page.reload()
        pw.expect(page.locator(".skeleton--unit")).to_have_count(0)
        pw.expect(card).to_have_count(0)
        failed_hub = False
        page.reload()
        pw.expect(card).to_be_visible()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(open_certificate).result()
        page.reload()
        pw.expect(page.get_by_role("region", name="Сертификат")).to_contain_text("/certificate")
        pw.expect(card).to_have_count(0)
        browser.close()
