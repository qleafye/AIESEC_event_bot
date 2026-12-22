"""Изолированная проверка пути волонтёра через реальные экраны и CSS Mini App."""

import json
import mimetypes
import shutil
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from shared.web_theme import THEME_KEYS, resolve_theme, theme_css_text
from tests._paths import REPO_ROOT


STATIC = REPO_ROOT / "miniapp" / "static"
URL = "https://door.invalid/app"
SHELL = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/app/static/tokens.css"><link rel="stylesheet" href="/app/theme.css">
<link rel="stylesheet" href="/app/static/app.css">
<script type="module" src="/app/static/js/app.js"></script></head>
<body data-motion-setting="off"><nav id="nav"></nav><main id="screen"></main></body></html>"""
CITY_LABEL = "Город для теста"
POINT_LABEL = "Оченьдлинноеназваниеточки" * 9
PERSON_NAME = "Сценарий Тестовый " + "Длиннаяфамилия" * 12
ONSITE_LABEL = "Зарегистрировать делегата на стойке — " + "длиннаянастройка" * 10


@pytest.fixture(scope="module")
def browser():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as driver:
        path = Path(driver.chromium.executable_path)
        if not path.exists():
            path = next((Path(p) for p in (shutil.which("msedge"), shutil.which("chrome"),
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe") if p and Path(p).exists()), None)
        if path is None:
            pytest.skip("Локальный Chromium не установлен")
        instance = driver.chromium.launch(executable_path=str(path), args=[
            "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND",
        ])
        try:
            yield instance, pw.expect
        finally:
            instance.close()


@pytest.fixture
def desk(browser):
    instance, expect = browser
    page = instance.new_page(viewport={"width": 390, "height": 844}, service_workers="block")
    state = {"allowed": True, "section": True, "onsite": True, "session": True,
             "mark": "new", "calls": [], "errors": []}
    page.on("pageerror", lambda error: state["errors"].append(str(error)))
    page.add_init_script("""window.reportedOnline = true;
      Object.defineProperty(navigator, 'onLine', { get: () => window.reportedOnline });
      window.Telegram = { WebApp: { colorScheme: new URLSearchParams(location.search).get('theme') || 'light',
        ready() {}, expand() {}, onEvent() {} } };
    """)

    def serve(route):
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != "door.invalid":
            state["errors"].append(f"Неожиданный ресурс: {url.netloc}")
            route.abort()
            return
        if url.path == "/app":
            route.fulfill(status=200, content_type="text/html", body=SHELL,
                          headers={"Content-Security-Policy": "default-src 'self'; style-src 'self'"})
            return
        if url.path.startswith("/app/static/"):
            resource = STATIC / url.path.removeprefix("/app/static/")
            content_type = "text/javascript" if resource.suffix == ".js" else mimetypes.guess_type(resource.name)[0]
            route.fulfill(path=resource, content_type=content_type)
            return
        if url.path == "/app/theme.css":
            css = theme_css_text(resolve_theme({THEME_KEYS["preset"]: "youlead"}))
            route.fulfill(content_type="text/css", body=css)
            return

        path = url.path.removeprefix("/app/api")
        state["calls"].append((path, parse_qs(url.query), request.post_data_json))
        status = 200
        if path == "/me":
            out = {"caps": ["checkin"] if state["allowed"] else [], "sections": {"checkin": state["section"]}}
        elif not state["allowed"] or not state["section"]:
            status, out = 403, {"reason": "no_cap" if state["section"] else "section_off"}
        elif path == "/checkin/floor":
            out = {"present": 3, "arrived": 4, "approved": 10}
        elif path == "/checkin/net-texts":
            out = {"onsite": {"onsite_register_button_text": ONSITE_LABEL}}
        elif path == "/checkin/points":
            points = [{"point": "entry", "label": "Вход", "count": 4}]
            if state["session"]:
                points.append({"point": "session:9", "label": POINT_LABEL, "count": 1})
            out = {"city": "spb", "points": points, "onsite_enabled": state["onsite"]}
        elif path == "/checkin/stats":
            out = {"arrived": 4, "approved": 10, "today": True}
        elif path == "/checkin/search":
            denied = parse_qs(url.query)["q"] == ["отказ"]
            out = {"items": [{"telegram_id": 42, "full_name": PERSON_NAME, "city_label": CITY_LABEL,
                              "eligible": not denied, "reason_text": "Город не совпадает" if denied else None}]}
        elif path == "/checkin/manual":
            if state["mark"] == "network":
                route.abort("failed")
                return
            out = {"status": state["mark"], "scanned_at": "2026-12-22 11:37:00", "full_name": PERSON_NAME}
            if state["mark"] == "wrong_city":
                out["reason_text"] = "Город не совпадает"
        else:
            state["errors"].append(path)
            status, out = 500, {}
        route.fulfill(status=status, content_type="application/json", body=json.dumps(out))

    page.route("**/*", serve)
    try:
        yield page, expect, state
    finally:
        page.close()
        assert not state["errors"]


def test_volunteer_opens_fallback_from_counts_and_can_check_receipt(desk):
    page, expect, state = desk
    page.goto(URL + "#/arrivals")
    expect(page.get_by_text("Пришли", exact=True)).to_be_visible()
    expect(page.get_by_text(PERSON_NAME, exact=True)).to_have_count(0)
    page.get_by_role("link", name="Найти по фамилии для отметки").click()
    expect(page.get_by_text("Сегодня пришли: 4 из 10 одобренных")).to_be_visible()
    expect(page.get_by_role("button", name="Сканировать", exact=False).first).to_be_disabled()
    field = page.get_by_label("Фамилия делегата")
    expect(field).to_be_visible()
    assert not any(path in {"/checkin/search", "/checkin/onsite/pending"} for path, _, _ in state["calls"])

    page.evaluate("window.reportedOnline = false")
    field.fill("тест")
    expect(page.get_by_text("Нет связи. Подключитесь к интернету, чтобы найти делегата.")).to_be_visible()
    assert not any(path == "/checkin/search" for path, _, _ in state["calls"])
    page.evaluate("window.reportedOnline = true")
    page.get_by_role("button", name="Повторить поиск").click()
    mark = page.get_by_role("button", name="Отметить", exact=True)
    expect(mark).to_be_enabled()
    page.evaluate("window.reportedOnline = false")
    mark.click()
    expect(page.get_by_text("Нет связи. Отметка не отправлена.", exact=False)).to_be_visible()
    assert not any(path == "/checkin/manual" for path, _, _ in state["calls"])
    page.evaluate("window.reportedOnline = true")

    state["mark"] = "network"
    mark.evaluate("button => { button.click(); button.click(); }")
    expect(page.get_by_text("Ответ не получен.", exact=False)).to_be_visible()
    writes = [body for path, _, body in state["calls"] if path == "/checkin/manual"]
    assert writes == [{"telegram_id": 42, "point": "entry"}]
    state["mark"] = "duplicate"
    mark.click()
    expect(page.get_by_text("Уже был в 11:37")).to_be_visible()
    state["mark"] = "new"
    mark.click()
    expect(page.get_by_text("Отмечен", exact=True)).to_be_visible()
    state["mark"] = "wrong_city"
    mark.click()
    expect(page.get_by_text("Не пропущен")).to_be_visible()
    expect(page.get_by_text("Город не совпадает")).to_be_visible()

    field.fill("отказ")
    expect(mark).to_have_count(0)
    expect(page.get_by_text("Город не совпадает", exact=False)).to_be_visible()
    page.go_back()
    expect(page.get_by_role("heading", name="Отметки")).to_be_visible()
    page.get_by_role("link", name="Найти по фамилии для отметки").click()
    expect(field).to_have_value("")
    expect(page.get_by_text(PERSON_NAME, exact=True)).to_have_count(0)


def test_manual_path_respects_section_and_rights(desk):
    page, expect, state = desk
    for denied in ("allowed", "section"):
        state.update(allowed=True, section=True)
        state[denied] = False
        page.goto(URL + "?case=" + denied + "#/scanner/manual")
        expect(page.get_by_role("heading", name="Нет доступа")).to_be_visible()
        expect(page.get_by_label("Фамилия делегата")).to_have_count(0)
    assert not any(path in {"/checkin/search", "/checkin/manual"} for path, _, _ in state["calls"])


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 390, 768, 1366])
def test_long_text_and_config_refresh_fit_viewport(desk, width, theme):
    page, expect, state = desk
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(URL + "?theme=" + theme + "#/scanner")
    expect(page.get_by_role("button", name=ONSITE_LABEL)).to_be_visible()
    page.get_by_role("button", name="Найти по фамилии", exact=True).click()
    field = page.get_by_label("Фамилия делегата")
    expect(field).to_be_focused()
    field.fill("тест")
    expect(page.get_by_text(PERSON_NAME)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") == width
    expect(page.get_by_role("heading", name="Сканер")).to_have_css("font-style", "italic")
    if theme == "dark":
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    else:
        expect(page.locator("html")).not_to_have_attribute("data-theme", "dark")
    page.get_by_role("button", name=POINT_LABEL, exact=False).click()
    expect(page.get_by_role("button", name="Повторить поиск")).to_be_visible()
    expect(page.get_by_text(PERSON_NAME)).to_have_count(0)
    page.get_by_role("button", name="Повторить поиск").click()
    page.get_by_role("button", name="Отметить", exact=True).click()
    expect(page.get_by_text("Отмечен", exact=True)).to_be_visible()
    assert any(body and body["point"] == "session:9" for path, _, body in state["calls"] if path == "/checkin/manual")
    state["onsite"] = state["session"] = False
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(page.get_by_role("button", name=POINT_LABEL, exact=False)).to_have_count(0)
    expect(page.get_by_role("button", name=ONSITE_LABEL)).to_have_count(0)
