"""Очередь Mini App в Chromium. Все ответы берутся из синтетических фикстур."""

import mimetypes
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from domain.settings.schema import SETTINGS_SCHEMA
from miniapp.routers.page import APPLICATIONS_TEXT_KEYS, SCREEN_TEXT_KEYS
from tests._paths import REPO_ROOT


STATIC = REPO_ROOT / "miniapp" / "static"
URL = "https://queue.test/app#/applications"
LONG = "ОченьДлиннаяНастроеннаяПодпись" * 5
SHELL = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/app/static/tokens.css">
<link rel="stylesheet" href="/app/static/app.css">
</head><body><nav id="nav"></nav><main id="screen"></main>
<script type="module" src="/app/static/js/app.js"></script></body></html>"""


@pytest.fixture(scope="module")
def browser():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as driver:
        profiles = [Path(driver.chromium.executable_path)]
        for root in (os.getenv("ProgramFiles"), os.getenv("ProgramFiles(x86)")):
            if root:
                profiles.extend((Path(root) / "Google/Chrome/Application/chrome.exe",
                                 Path(root) / "Microsoft/Edge/Application/msedge.exe"))
        binary = next((path for path in profiles if path.is_file()), None)
        if binary is None:
            pytest.skip("Локальный Chromium недоступен")
        instance = driver.chromium.launch(
            executable_path=str(binary), headless=True,
            args=["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND", "--no-proxy-server"],
        )
        yield instance, pw.expect
        instance.close()


@pytest.fixture
def queue(browser):
    instance, expect = browser
    page = instance.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
    state = {"rows": [111, 222], "organizer": 81, "city": "spb", "allow": True, "track": True,
             "waitlist": True, "fail_review": False, "fail_load": False, "long": False, "bodies": []}
    requests = []
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.add_init_script("""window.backHandlers = new Set();
        window.Telegram = {WebApp: {initData: '',
          colorScheme: matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light',
          BackButton: {show(){}, hide(){}, onClick(fn){backHandlers.add(fn)}, offClick(fn){backHandlers.delete(fn)}}}};
    """)

    def serve(route):
        url = urlsplit(route.request.url)
        if url.netloc != "queue.test":
            pytest.fail(f"Внешний ресурс в сценарии: {url.hostname}")
        if url.path == "/app":
            route.fulfill(content_type="text/html", body=SHELL,
                          headers={"Content-Security-Policy": "default-src 'self'; style-src 'self'"})
        elif url.path.startswith("/app/static/"):
            item = STATIC / url.path.removeprefix("/app/static/")
            route.fulfill(path=item, content_type=mimetypes.guess_type(item.name)[0])
        elif url.path == "/app/api/me":
            labels = {name: SETTINGS_SCHEMA[key]["default"] for name, key in APPLICATIONS_TEXT_KEYS.items()}
            if state["long"]:
                labels.update(approve_button=LONG, reject_button=LONG + " А", next_button=LONG + " Б",
                              show_all=LONG + " {count}", resume_open_link=LONG + " В", undo_button=LONG + " Г")
            route.fulfill(json={"telegram_id": state["organizer"], "city": state["city"], "caps": ["moderate_reg"],
                                "is_staff": True, "sections": {"applications": True},
                                "section_labels": {"applications": "Заявки"}, "applications_texts": labels,
                                "screen_texts": {name: SETTINGS_SCHEMA[key]["default"] for name, key in SCREEN_TEXT_KEYS.items()}})
        elif url.path.startswith("/app/api/applications/"):
            query = {key: value[0] for key, value in parse_qs(url.query).items()}
            action = url.path.removeprefix("/app/api/applications/")
            requests.append((route.request.method, action, query))
            if route.request.method == "POST":
                state["bodies"].append(route.request.post_data_json)
            if not state["allow"]:
                route.fulfill(status=403, json={"reason": "no_cap"})
            elif action == "next":
                if state["fail_load"]:
                    state["fail_load"] = False
                    route.abort("failed")
                    return
                waitlist = state["waitlist"] and query.get("queue") == "waitlist"
                data = [333] if waitlist else state["rows"]
                offset = int(query.get("offset", "0"))
                response = {"remaining": len(data), "offset": offset, "position": offset + 1}
                if state["waitlist"]:
                    response.update(queue="waitlist" if waitlist else "pending",
                                    queue_chips={"pending": "Ожидают", "waitlist": "Лист ожидания"})
                if offset >= len(data):
                    route.fulfill(json={**response, "empty": True, "empty_text": "Больше заявок нет"})
                    return
                card_id = data[offset]
                chips = {"all": "Все", "changed": "Изменённые"}
                if state["track"]:
                    chips["full"] = LONG if state["long"] else "Полная программа"
                route.fulfill(json={**response,
                    "application": {"telegram_id": card_id, "full_name": f"Участник {card_id}", "city_label": "Санкт-Петербург"},
                    "avatar": {"initials": "У"}, "badges": [{"kind": "edited", "text": LONG if state["long"] else "Есть правки"}],
                    "main_fields": [{"label": LONG if state["long"] else "Город", "value": "Санкт-Петербург"}],
                    "extra_fields": [{"label": "Мотивация", "value": LONG if state["long"] else "Ответ участника"}],
                    "resume": {"kind": "link", "url": "/app/fake-resume", "warning": False},
                    "waitlist_enabled": state["waitlist"] and not waitlist, "waitlist_button": "В лист ожидания",
                    "filters": {"chips": chips, "reject_templates": ["Причина отказа"]},
                })
            elif action == "undo":
                state["rows"].insert(0, 111)
                route.fulfill(json={"ok": True})
            elif state["fail_review"]:
                state["fail_review"] = False
                route.abort("failed")
            else:
                card_id = int(action.split("/", 1)[0])
                state["rows"].remove(card_id)
                route.fulfill(json={"ok": True, "decision_id": 7, "toast": "Решение сохранено", "undo_seconds": 30})
        else:
            route.fulfill(status=404, json={})

    page.route("**/*", serve)
    yield page, expect, state, requests
    page.close()
    assert not errors


@pytest.mark.parametrize("width", [320, 390, 768, 1366])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_long_configured_labels_fit_at_supported_widths(queue, width, theme):
    page, expect, state, _ = queue
    state["long"] = True
    page.set_viewport_size({"width": width, "height": 844})
    page.emulate_media(color_scheme=theme)
    page.goto(URL)
    title = page.get_by_role("heading", name="Участник 111")
    expect(title).to_be_visible()
    assert page.locator("html").get_attribute("data-theme") == ("dark" if theme == "dark" else None)
    page.locator(".appl-history summary").click()
    page.locator(".appl-show-all").click()
    expect(page.get_by_text("Мотивация")).to_be_visible()
    for selector in (".appl-card", ".appl-show-all", ".appl-resume-open", ".appl-decide.approve",
                     ".appl-decide.reject", ".appl-decide.waitlist", ".appl-next", ".appl-filter-chip"):
        for node in page.locator(selector).all():
            if node.is_visible():
                box = node.bounding_box()
                assert 0 <= box["x"] < box["x"] + box["width"] <= width + 1, selector
                assert node.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), selector
    assert page.locator("html").evaluate("el => el.scrollWidth === el.clientWidth")


def test_organizer_reviews_skips_returns_and_undoes_in_same_queue(queue):
    page, expect, state, requests = queue
    page.goto(URL)
    expect(page.get_by_role("heading", name="Участник 111")).to_be_visible()
    page.get_by_text("Фильтры", exact=True).click()
    page.get_by_role("button", name="Полная программа").click()
    expect(page.get_by_role("button", name="Полная программа")).to_have_attribute("aria-pressed", "true")
    more = page.get_by_role("button", name="Остальные ответы (1)")
    more.click()
    expect(page.get_by_text("Ответ участника")).to_be_visible()
    expect(page.get_by_role("link", name="Открыть ссылку")).to_have_attribute("href", "/app/fake-resume")
    page.get_by_role("button", name="Свернуть").click()
    page.get_by_role("button", name="Пропустить заявку").click()
    expect(page.get_by_role("heading", name="Участник 222")).to_be_focused()
    assert not [entry for entry in requests if entry[0] == "POST"]
    page.get_by_role("button", name="Предыдущая заявка").click()
    expect(page.get_by_role("heading", name="Участник 111")).to_be_focused()
    assert requests[-1][2] == {"offset": "0", "track": "full"}

    reject = page.get_by_role("button", name="Отклонить", exact=True)
    reject.click()
    expect(page.get_by_role("dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(reject).to_be_focused()
    assert not [entry for entry in requests if entry[0] == "POST"]

    state["fail_review"] = True
    approve = page.get_by_role("button", name="Принять", exact=True)
    approve.click()
    expect(page.get_by_role("status").filter(has_text=SETTINGS_SCHEMA[SCREEN_TEXT_KEYS["network_error"]]["default"])).to_be_visible()
    approve.evaluate("el => { el.click(); el.click(); }")
    expect(page.get_by_role("heading", name="Участник 222")).to_be_visible()
    assert [entry[1] for entry in requests if entry[0] == "POST"] == ["111/approve", "111/approve"]
    page.locator(".appl-toast button").click()
    expect(page.get_by_role("heading", name="Участник 111")).to_be_visible()
    assert requests[-1][2] == {"offset": "0", "track": "full"}

    reject.click()
    page.get_by_role("button", name="Причина отказа").click()
    expect(page.get_by_role("heading", name="Участник 222")).to_be_visible()
    assert [entry[1] for entry in requests if entry[0] == "POST"][-1] == "111/reject"
    assert state["bodies"][-1] == {"reason": "Причина отказа"}


def test_queue_return_fresh_config_and_wrong_scope(queue):
    page, expect, state, requests = queue
    page.goto(URL)
    page.get_by_text("Фильтры", exact=True).click()
    page.get_by_role("button", name="Полная программа").click()
    expect(page.get_by_role("button", name="Полная программа")).to_have_attribute("aria-pressed", "true")
    page.get_by_role("button", name="Лист ожидания", exact=True).click()
    expect(page.get_by_role("heading", name="Участник 333")).to_be_visible()
    page.evaluate("[...backHandlers].forEach(handler => handler())")
    expect(page.get_by_role("heading", name="Участник 111")).to_be_visible()
    assert requests[-1][2] == {"offset": "0", "track": "full"}

    page.reload()
    expect(page.get_by_role("heading", name="Участник 111")).to_be_visible()
    assert requests[-1][2].get("track") == "full"
    for key, value in (("city", "msk"), ("organizer", 82)):
        if key == "organizer":
            state["city"] = "spb"
        state[key] = value
        page.reload()
        expect(page.get_by_role("heading", name="Участник 111")).to_be_visible()
        assert "track" not in requests[-1][2]

    state.update(organizer=81, track=False, fail_load=True)
    page.reload()
    page.get_by_role("button", name=SETTINGS_SCHEMA[SCREEN_TEXT_KEYS["retry"]]["default"]).click()
    expect(page.get_by_role("heading", name="Участник 111")).to_be_visible()
    assert "track" not in requests[-1][2]
    state["allow"] = False
    page.reload()
    expect(page.get_by_role("heading", name="Нет доступа")).to_be_visible()
    expect(page.locator(".appl-decide")).to_have_count(0)
    assert not [entry for entry in requests if entry[0] == "POST"]
