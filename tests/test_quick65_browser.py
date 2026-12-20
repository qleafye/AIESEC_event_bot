"""IN-03: браузерная подача синтетической анкеты до экрана «Заявка принята».

Локальный TestClient и маршрут Playwright, как в тесте рабочего стола. Живой Telegram
и внешние адреса не вызываются: чужой хост отвечает пустым скриптом, чат — подмена Bot API.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from database import db
from domain.regform.engine import STEP_DONE
from miniapp import telegram_api
from tests.test_miniapp_form import UNREGISTERED_ID, _hdr, _set
from tests.test_phase64_channel import _URL, _enable_channel, _seed_draft, bot_api, client


def _serve(page, client, uid):
    def serve(route):
        request = route.request
        parts = urlsplit(request.url)
        if parts.netloc != "testserver":
            route.fulfill(status=200, content_type="text/javascript", body="")
            return
        path = parts.path + ("?" + parts.query if parts.query else "")
        res = client.request(
            request.method, path,
            headers={**request.headers, **_hdr(uid)},
            content=request.post_data_buffer,
        )
        route.fulfill(
            status=res.status_code,
            content_type=res.headers.get("content-type"),
            body=res.content,
        )

    page.route("**/*", serve)


def test_browser_submit_shows_channel_then_edit_omits_it(client, bot_api, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(telegram_api, "get_user_profile_photos", AsyncMock(return_value={"photos": []}))
    _set("consent_enabled", "off")
    _set("event_city_enabled", "off")
    _set("party_fork_question", "off")
    _enable_channel()
    _seed_draft(
        UNREGISTERED_ID, kind="new", source="miniapp",
        patch={"age": 22, "full_name": "Иван Иванов"},
    )
    asyncio.run(db.upsert_reg_draft(
        UNREGISTERED_ID, kind="new", step=STEP_DONE, source="miniapp",
    ))

    width = 390
    with pw.sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": 900})
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        _serve(page, client, UNREGISTERED_ID)
        page.goto("https://testserver/app#/form")

        link = page.locator(".channel-cta a")
        pw.expect(link).to_have_attribute("href", _URL)
        pw.expect(link).to_have_text("Карьера")
        pw.expect(page.locator(".channel-cta")).to_contain_text(_URL)
        home = page.get_by_role("button", name="На главную")
        pw.expect(home).to_be_visible()
        pw.expect(page.locator("#screen")).to_contain_text("Заявка принята")
        assert page.evaluate("document.documentElement.scrollWidth") <= width

        home.click()
        pw.expect(page.locator("#screen")).to_be_visible()
        assert page.evaluate("location.hash") == "#/hub"
        assert page.locator(".channel-cta").count() == 0

        page.goto("https://testserver/app#/form")
        page.locator("button.flat-row", has_text="Иван Иванов").click()
        page.locator("#f-full_name").fill("Иван Петров")
        page.locator("div.field:not(.hidden) button.btn").last.click()
        page.get_by_role("button", name="Отправить изменения").click()

        pw.expect(page.locator("#screen")).to_contain_text("Изменения отправлены")
        pw.expect(page.get_by_role("button", name="На главную")).to_be_visible()
        assert page.locator(".channel-cta").count() == 0
        assert _URL not in page.locator("#screen").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        assert not errors, errors
        browser.close()
