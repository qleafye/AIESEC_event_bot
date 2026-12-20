import asyncio
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from config import config
from database import db
from domain.access.assignments import Assignment
from miniapp import telegram_api
from tests.test_miniapp_routes import _hdr
from tests.test_miniapp_staff_roles_phase63 import BASE, client63
from tests.test_staff_assignments_phase63 import USER, change, roster

MARKETING = USER + 10


def test_marketing_city(client63):
    change(MARKETING, Assignment("marketing_manager", "tyumen"))
    h = _hdr(MARKETING)
    c = client63
    home = c.get(BASE, headers=h).json()
    assert {t["path"] for t in home["tasks"]} == {"desk/create", "desk/mine", "desk/sources"}
    assert c.get(BASE+"/team", headers=h).status_code == 403
    assert c.get(BASE+"/event", headers=h).status_code == 403
    for i in range(22):
        response = c.post(BASE+"/links", json=dict(version=home["version"], value=f"tag{i}"), headers=h)
        assert response.json()["link"].endswith(f"?start=src_tag{i}")
    assert c.get(BASE+"/links?mode=mine", headers=h).json()["more"]
    assert len(c.get(BASE+"/links?mode=mine&page=1", headers=h).json()["rows"]) == 2
    for uid, city in [(11, "spb"), (12, "tyumen")]:
        asyncio.run(db.add_user(dict(telegram_id=uid, event_city=city, full_name="Тест", source="tag1",
                                     registration_date="2026-12-14 10:00:00")))
    assert c.get(BASE+"/links?mode=sources", headers=h).json()["rows"] == [{"tag":"tag1","count":1,"link":""}]


@pytest.mark.parametrize("width", [390,1280])
def test_browser_workspace(client63, monkeypatch, width):
    pw = pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(telegram_api, "get_user_profile_photos", AsyncMock(return_value={"photos": []}))
    change(MARKETING, Assignment("marketing_manager", "tyumen"))
    from domain.cities import set_admin_city
    asyncio.run(set_admin_city(USER, "spb"))
    url = "https://t.me/futurewave_career"
    for key, value in (("reg_channel_enabled", "on"), ("reg_channel_url", url),
                       ("reg_channel_label", "Форумы AIESEC"), ("reg_q_activity_break", "on")):
        asyncio.run(db.set_setting(key + "__city__spb", value))
    with pw.sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": 900})
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        uid = MARKETING

        def serve(route):
            request = route.request
            url = urlsplit(request.url)
            if url.netloc != "testserver":
                route.fulfill(status=200, content_type="text/javascript", body="")
                return
            path = url.path + ("?" + url.query if url.query else "")
            res = client63.request(request.method, path, headers={**request.headers, **_hdr(uid)},
                                   content=request.post_data_buffer)
            route.fulfill(status=res.status_code, content_type=res.headers.get("content-type"), body=res.content)

        page.route("**/*", serve)
        page.add_init_script("localStorage.setItem('aiesec_miniapp_hub_mode_v1','manager')")
        page.goto("https://testserver/app#/hub")
        def click(text):
            page.locator(".staff-desk").get_by_role("button", name=text, exact=True).first.click()
        for i in range(2):
            page.locator(".staff-desk input[type=search]").fill("utm")
            click("Создать UTM-ссылку")
            page.get_by_placeholder("campus_spb").fill("campus")
            click("Создать ссылку")
            pw.expect(page.locator(".staff-desk")).to_contain_text("?start=src_campus")
            click("← Рабочий стол")
        assert not errors, errors
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        uid = USER
        page.reload()
        page.locator(".staff-desk input[type=search]").fill("")
        click("Назначения сотрудников")
        page.get_by_placeholder("Telegram ID").fill(str(USER))
        click("Открыть карточку")
        click("Посмотреть интерфейс сотрудника")
        pw.expect(page.locator("[data-staff-preview]")).to_contain_text("Учебные данные")
        click("Вернуться в карточку")
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        click("← Рабочий стол")
        click("Дата и время форума")
        page.get_by_placeholder("ДД.ММ.ГГГГ").fill("12.03.2027")
        page.locator(".staff-desk input[type=time]").first.fill("13:00")
        page.locator(".staff-desk").get_by_role("button", name="Сохранить для города").click()
        pw.expect(page.locator(".staff-desk")).to_contain_text("Начало · 13:00")
        click("← Рабочий стол")
        click("Пробная регистрация")
        click("Показать")
        pw.expect(page.locator(".staff-desk")).to_contain_text("Первый запуск")
        click("Начать регистрацию")
        click("Назад")
        pw.expect(page.locator(".staff-desk")).to_contain_text("Первый запуск")
        click("Все сценарии")
        page.get_by_label("Открыть шаг").select_option(label="⏱ Свободная минута")
        click("Показать")
        pw.expect(page.locator(".staff-desk")).to_contain_text("Проведу время в телефоне")
        click("Все сценарии")
        page.get_by_label("Открыть шаг").select_option(label="Заявка на рассмотрении")
        click("Показать")
        link = page.locator(".staff-desk").get_by_role("link", name="Форумы AIESEC")
        pw.expect(link).to_have_attribute("href", url)
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        assert not errors, errors
        browser.close()
