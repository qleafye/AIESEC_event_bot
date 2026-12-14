"""Проверка меню и старой ссылки на программу в Mini App."""
import asyncio
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from config import config
from database import db
from miniapp import telegram_api
from tests.test_miniapp_routes import ADMIN_ID, _cfg, _client, _hdr, _seed, _use_tmp_db


def test_program_view_and_editor_hint_have_independent_access():
    node = shutil.which("node")
    if not node:
        pytest.skip("Нужен Node.js")
    script = """
        import assert from 'node:assert/strict';
        import { forumDayAccess } from './miniapp/static/js/screens/forum_day.js';
        const access = (caps, program) => forumDayAccess({caps, sections: {program}});
        for (const program of [true, false]) {
            for (const caps of [[], ['settings'], ['checkin']]) {
                assert.equal(access(caps, program).canSeeProgram, program);
                assert.equal(access(caps, program).canEditProgram, caps.includes('settings'));
            }
        }
        assert.equal(forumDayAccess({caps: ['settings']}).canSeeProgram, false);
        assert.equal(access(['checkin'], false).canScan, false);
        assert.equal(forumDayAccess({caps:['checkin'], sections:{checkin:true}}).canScan, true);
        assert.equal(Object.values(access(['moderate_game'], false)).some(Boolean), false);

        globalThis.window = {};
        const { api, setAuthErrorHandler } = await import('./miniapp/static/js/api.js');
        const denials = [];
        setAuthErrorHandler((state, payload) => denials.push([state, payload.reason]));
        for (const reason of ['section_off', 'delegate_gate', 'no_cap']) {
            globalThis.fetch = async () => ({status:403, json:async () => ({reason})});
            await assert.rejects(api('/program', {quietReason:'section_off'}), {reason});
        }
        assert.deepEqual(denials, [['no-access','delegate_gate'], ['no-access','no_cap']]);
    """
    subprocess.run([node, "--input-type=module", "-e", script], cwd=Path(__file__).parents[1], check=True)


@pytest.mark.parametrize("published", [False, True])
def test_manager_program_navigation(tmp_path, monkeypatch, published):
    pw = pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID])
    monkeypatch.setattr(config, "DB_PATH", config.DB_PATH)
    monkeypatch.setattr(telegram_api, "get_user_profile_photos", AsyncMock(return_value={"photos": []}))
    path = _use_tmp_db(tmp_path)
    _seed(users=[(ADMIN_ID, "approved")], settings={"miniapp_enabled": "on", "menu_program": "on"})
    if published:
        asyncio.run(db.create_program_session("msk", "2027-03-12", "13:00", "14:00", "Открытие"))
    with _client(_cfg(path)) as client, pw.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).exists():
            pytest.skip("Нужен Chromium из Playwright")
        browser = driver.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.add_init_script("localStorage.setItem('aiesec_miniapp_hub_mode_v1', 'manager')")

        def serve(route):
            req = route.request
            url = urlsplit(req.url)
            if url.netloc != "testserver":
                route.fulfill(status=200, content_type="text/javascript", body="")
                return
            endpoint = url.path + ("?" + url.query if url.query else "")
            res = client.request(req.method, endpoint, headers={**req.headers, **_hdr(ADMIN_ID)},
                                 content=req.post_data_buffer)
            route.fulfill(status=res.status_code, content_type=res.headers.get("content-type"), body=res.content)

        page.route("**/*", serve)
        page.goto("https://testserver/app#/hub")
        screen = page.locator("#screen")
        schedule = screen.get_by_text("Расписание", exact=True)
        guide = screen.get_by_text("Как изменить программу", exact=True)
        for tab in ("Работа", "Форум", "Работа"):
            page.get_by_role("tab", name=tab, exact=True).click()
            pw.expect(guide).to_be_visible()
            pw.expect(schedule).to_have_count(int(published))
        screen.get_by_text("День форума", exact=True).click()
        pw.expect(page).to_have_url("https://testserver/app#/forum-day")
        pw.expect(guide).to_be_visible()
        pw.expect(schedule).to_have_count(int(published))
        if published:
            schedule.click()
            pw.expect(screen).to_contain_text("Открытие")
        else:
            guide.click()
            pw.expect(screen).to_contain_text("/admin")
            page.evaluate("location.hash = '#/program'")
            pw.expect(screen).to_contain_text("Организаторы пока не открыли программу")
            pw.expect(screen).not_to_contain_text("Нет доступа")
            page.evaluate("location.hash = '#/hub'")
            pw.expect(guide).to_be_visible()
        browser.close()
