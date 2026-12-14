"""Проверка поиска Mini App в Chromium с настоящим API и временной БД."""
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from config import config
from miniapp import telegram_api
from tests.test_miniapp_routes import ADMIN_ID, _cfg, _client, _hdr, _standard_seed, _use_tmp_db


def test_repeated_utm_search_reveals_same_toggle_and_saves(tmp_path, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID])
    monkeypatch.setattr(config, "DB_PATH", config.DB_PATH)
    monkeypatch.setattr(telegram_api, "get_user_profile_photos", AsyncMock(return_value={"photos": []}))
    db_path = _use_tmp_db(tmp_path)
    _standard_seed()
    with _client(_cfg(db_path)) as client, pw.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).exists():
            pytest.skip("Для проверки нужен Chromium из Playwright")
        browser = driver.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 390, "height": 844})

        def serve(route):
            request = route.request
            url = urlsplit(request.url)
            if url.netloc != "testserver":
                route.fulfill(status=200, content_type="text/javascript", body="")
                return
            path = url.path + ("?" + url.query if url.query else "")
            response = client.request(request.method, path, headers={**request.headers, **_hdr(ADMIN_ID)},
                                      content=request.post_data_buffer)
            route.fulfill(status=response.status_code, content_type=response.headers.get("content-type"),
                          body=response.content)

        page.route("**/*", serve)
        page.goto("https://testserver/app#/settings/row-rare")
        search = page.locator(".search-field input")
        toggle = page.locator('[data-key="dashboard_block_utm"] button.flat-row')
        for _ in range(2):
            search.fill("utm")
            result = page.locator("button.flat-row:visible").filter(has_text="UTM")
            pw.expect(result).to_contain_text("Ссылки с метками")
            result.click()
            pw.expect(search).to_have_value("", timeout=30000)
            pw.expect(toggle).to_be_in_viewport(timeout=30000)
            pw.expect(toggle).to_have_attribute("aria-pressed", "true")
        toggle.click()
        page.get_by_role("button", name="Сохранить 1 изменение").click()
        with page.expect_response("**/api/admin/settings/batch") as response:
            page.locator(".settings-diff-sheet .task-actions .btn").first.click()
        assert "dashboard_block_utm" in response.value.json()["saved"]
        page.reload()
        pw.expect(toggle).to_have_attribute("aria-pressed", "false", timeout=30000)
        browser.close()
