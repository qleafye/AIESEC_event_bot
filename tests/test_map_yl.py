import importlib.util
import json
import re
import runpy
import sys
from importlib.metadata import version
from pathlib import Path

import fitz
import pytest
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "tools/yl27_docs/mapgen.py"
SPEC = importlib.util.spec_from_file_location("mapgen", GENERATOR)
mapgen = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mapgen)
SHA = "2a58da3dfb19"


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    out = tmp_path_factory.mktemp("guides")
    for guide in mapgen.GUIDES:
        (out / f"{guide}.html").write_text(f"<h1>Проверка {guide}</h1>", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "argv", [str(GENERATOR), "--out", str(out), "--sha", SHA, "--pdf"])
        runpy.run_path(str(GENERATOR), run_name="__main__")
    return out


def test_snapshot_is_complete_and_assets_are_embedded(bundle):
    original = json.loads(mapgen.SNAPSHOT_SOURCE.read_text(encoding="utf-8"))
    html = (bundle / "YouLead27.html").read_text(encoding="utf-8")
    data = re.search(r'<script type="application/json" id="navigation-data">(.*?)</script>', html, re.DOTALL)
    assert data is not None
    data = json.loads(data.group(1))
    tree = data["tree"]
    assert len(list(mapgen.snapshot_nodes(tree))) == 1722

    channel = original[1]["c"][4]["c"][29]["c"][89]
    channel["d"] = channel["d"].replace("https://t.me/futurewave_career", "t.me/имя_канала")
    assert tree == original
    assert "futurewave_career" not in html
    assert "http://" not in html and "https://" not in html
    assert all(f'href="{name}.html"' in html for name in ("index", "Organizer", "Delegate", "Payment", "Volunteer"))
    assert html.count("data:font/woff2;base64,") == 4
    assert "data:image/webp;base64," in html
    assert "user-scalable" not in html and "maximum-scale" not in html
    assert re.search(r"@@[A-Z_]+@@", html) is None

    routes = data["routes"]
    route_ids = {route["id"] for route in routes}
    assert len(route_ids) == len(routes)
    for route in routes:
        branch = tree
        for part in route["snapshot"].split("."):
            node = branch[int(part)]
            branch = node.get("c", [])
        assert node["t"] and len(route["steps"]) >= 2
        assert route["right"] and route["guide"] in data["guides"]
        assert set(route.get("related", ())) <= route_ids


def test_browser_search_navigation_layout_and_notes(bundle, tmp_path):
    address = (bundle / "YouLead27.html").as_uri()
    errors = []
    blocked = []

    def offline_route(route):
        if route.request.url.startswith(("file:", "data:", "blob:")):
            route.continue_()
        else:
            blocked.append(route.request.url)
            route.abort()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=["--disable-background-networking"])
        print(f"Chromium {browser.version} · Playwright {version('playwright')}")
        context = browser.new_context(offline=True, viewport={"width": 390, "height": 844}, color_scheme="light")
        context.route("**/*", offline_route)
        context.add_init_script("""
          Object.defineProperty(window, 'localStorage', {
            get() { throw new Error('Storage disabled') }
          });
          Object.defineProperty(navigator, 'clipboard', {
            value: { writeText() { return Promise.reject(new Error('Clipboard disabled')) } }
          });
        """)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(address)
        page.evaluate("document.fonts.ready")
        assert page.evaluate("document.fonts.check('800 32px Raleway')")
        assert page.evaluate("getComputedStyle(document.querySelector('.masthead')).backgroundColor") == "rgb(3, 126, 243)"
        expect(page.get_by_role("link", name="Сменить режим уведомлений")).to_be_in_viewport()

        page.keyboard.press("Tab")
        expect(page.get_by_role("link", name="К поиску")).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.locator("#query")).to_be_focused()
        search = page.locator("#query")
        for phrase, target in (
            ("гость без телефона", "#no-phone"),
            ("закрыть регистрацию в Питере", "#close-spb"),
            ("конкурс с призами и итогами", "#contest-results"),
            ("вопрос про конкурс с призами и итогами", "#contest-question"),
            ("чёки", "#receipts"),
            ("строгие 15 минут", "#timer"),
            ("куар где пропуск", "#pass"),
            ("показать все ответы", "#answers"),
            ("сводка через 15 минут", "#timer"),
            ("письма по одной", "#notify-each"),
            ("вход без камеры", "#no-phone"),
            ("кто пришёл", "#arrivals"),
            ("поменять город", "#city-mode"),
            ("уведомления", "#notify"),
        ):
            search.fill(phrase)
            expect(page.locator("#items a").first).to_have_attribute("href", target)

        expect(page.locator("#items .source-tag").first).to_have_text("Сверено с кодом")
        expect(page.locator("#items .source-tag.archive").first).to_have_text("Снимок 21 декабря")
        search.fill("сводка через 15 минут")
        expect(page.locator('#items a[href="#digest"]')).to_be_visible()
        search.fill("Проверить чек")
        expect(page.locator("#items a").first).to_have_attribute("href", "#receipts")
        expect(page.locator('#items a[href="#0.1.2"]')).to_have_text("Проверить чеки · /admin → Участники")
        expect(page.locator('#items a[href="#2.3.0.2"]')).to_have_text(
            "Проверить чеки · Mini App → Рабочий стол → Участники"
        )
        page.screenshot(path=str(tmp_path / "map-390-receipts-search.png"))
        page.locator("#items a").first.click()
        page.get_by_role("link", name="Чек → Подтвердить / Отклонить").click()
        expect(page.locator("#section-title")).to_have_text("Чек → Подтвердить / Отклонить")

        for phrase, step in (
            ("сводка через 15 минут", "900 секунд"),
            ("письма по одной", "По одной"),
            ("кто пришёл", "Журнал площадки"),
            ("поменять город", "Город события"),
        ):
            search.fill(phrase)
            page.locator("#items a").first.click()
            expect(page.locator("#items")).to_contain_text(step)

        search.fill("гость без телефона")
        page.locator("#items a").first.press("Enter")
        expect(page.locator("#section-title")).to_have_text("Гость пришёл без телефона")
        expect(page.locator("#section-title")).to_be_focused()
        page.go_back()
        expect(search).to_have_value("гость без телефона")
        expect(page.locator("#items a").first).to_have_attribute("href", "#no-phone")
        page.locator("#items a").first.press("Enter")
        page.get_by_role("link", name="Поиск по фамилии").press("Enter")
        step_url = page.url
        assert step_url.endswith("#no-phone/2")
        expect(page.locator("#detail")).to_contain_text("Сверьте найденную заявку")
        expect(page.locator("#direct")).to_have_attribute("href", "#no-phone/2")

        page.get_by_role("button", name="Скопировать путь").press("Enter")
        expect(page.locator("#copy-status")).to_contain_text("Буфер обмена недоступен")
        expect(page.locator("#copy-value")).to_have_value("Гость пришёл без телефона → Поиск по фамилии")
        assert page.locator("#copy-value").evaluate("(el) => el.selectionEnd - el.selectionStart") > 0

        page.locator("#back").press("Enter")
        expect(page.locator("#section-title")).to_have_text("Гость пришёл без телефона")
        page.goto(step_url)
        expect(page.locator("#section-title")).to_have_text("Поиск по фамилии")
        volunteer_guide = page.get_by_role("link", name="Руководство волонтёру")
        expect(volunteer_guide).to_have_attribute("href", "Volunteer.html")
        volunteer_guide.click()
        expect(page).to_have_url((bundle / "Volunteer.html").as_uri())
        expect(page.get_by_role("heading", name="Проверка Volunteer")).to_be_visible()

        page.goto(address + "#1.4.29.12")
        expect(page.locator("#section-title")).to_have_text("Дайджест заявок: окно тишины (мин)")
        expect(page.locator("#source")).to_have_text("Снимок 21 декабря")
        expect(page.locator("#detail")).to_contain_text("12:02")
        page.goto(address + "#1..4")
        expect(page.locator("#tasks-title")).to_be_visible()
        expect(page.locator("#status")).to_contain_text("Раздел по этой ссылке не найден")
        search.fill("несуществующий запрос xyz")
        expect(page.locator("#items")).to_have_text("Ничего не найдено. Попробуйте другое слово или очистите поиск.")
        page.get_by_role("button", name="Очистить").click()
        expect(search).to_be_focused()
        expect(page.locator("#tasks-title")).to_be_visible()

        search.fill("ссылка")
        assert page.locator("#items a").count() == 12
        page.locator("#more").press("Enter")
        assert page.locator("#items a").count() == 24
        expect(page.locator("#items a").nth(12)).to_be_focused()

        page.goto(address)
        for width in (320, 390, 768, 1366):
            page.set_viewport_size({"width": width, "height": 844})
            for mode in ("light", "dark"):
                page.emulate_media(color_scheme=mode)
                assert page.evaluate("document.documentElement.scrollWidth") == width
                assert page.evaluate("getComputedStyle(document.body).backgroundColor") == (
                    "rgb(243, 244, 248)" if mode == "light" else "rgb(18, 23, 32)"
                )
                if width in (390, 1366):
                    page.screenshot(path=str(tmp_path / f"map-{width}-{mode}.png"))
        page.set_viewport_size({"width": 320, "height": 844})
        page.evaluate("document.documentElement.style.fontSize = '24px'")
        search.fill("настройки")
        expect(page.locator("#more")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth") == 320
        page.goto(address)

        note = '\nГород выбран. "</textarea><script>window.noteInjected = true</script>& ↑\n'
        page.get_by_text("Мои заметки", exact=True).click()
        page.locator("#notes").fill(note)
        with page.expect_download() as downloading:
            page.get_by_role("button", name="Скачать HTML с заметками").click()
        saved = tmp_path / "копия карты.html"
        download = downloading.value
        assert download.suggested_filename == "YouLead27-notes.html"
        download.save_as(saved)
        page.goto(saved.as_uri())
        expect(page.locator("#notes")).to_have_value(note)
        assert page.evaluate("window.noteInjected === undefined")
        expect(page.get_by_role("link", name="Настроить запись на сессии")).to_be_visible()
        page.get_by_role("link", name="Настроить запись на сессии").click()
        expect(page.locator("#detail")).to_contain_text("Редактор требует «Настроек»")

        page.emulate_media(media="print", color_scheme="dark")
        expect(page.get_by_role("heading", name="Основные маршруты")).to_be_visible()
        expect(page.locator("#query")).to_be_hidden()
        browser.close()

    assert not errors
    assert not blocked


def test_pdf_is_compact_selectable_and_linked(bundle, tmp_path):
    with fitz.open(bundle / "YouLead27.pdf") as document:
        print(f"PDF {len(document)} pages · PyMuPDF {fitz.VersionBind} · Python {sys.version.split()[0]}")
        assert 2 <= len(document) <= 8
        assert document[0].rect.width == pytest.approx(595, abs=1)
        text = " ".join(page.get_text() for page in document)
        assert "Оглавление" in text
        assert "Дата закрытия Петербурга" in text
        assert "900 секунд" in text
        assert "Гость пришёл без телефона" in text
        assert "Посмотреть, кто пришёл" in text
        assert "Выбрать город и рабочий режим" in text
        assert SHA in text
        assert "futurewave_career" not in text
        assert all(f"{guide}.html" in text for guide in mapgen.GUIDES)
        assert len(document.get_toc()) >= 12
        assert len(document[0].get_links()) >= 13
        for page in document:
            assert page.get_text().strip()
            assert page.get_links(), f"No navigation links on page {page.number + 1}"
            for link in page.get_links():
                assert link["kind"] in (fitz.LINK_GOTO, fitz.LINK_NAMED), (page.number + 1, link)
                assert "file" not in link and "uri" not in link, (page.number + 1, link)
            for block in page.get_text("blocks"):
                bbox = fitz.Rect(block[:4])
                assert page.rect.contains(bbox)
        document[0].get_pixmap().save(tmp_path / "map-pdf-first.png")
