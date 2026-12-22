"""Браузерная приёмка /product и Mini App на синтетических данных.

Локальный uvicorn на свободном порту, временный SQLite, чужие хосты обрываются.
Имитация Telegram WebView не является живым запуском в клиенте Telegram.
"""
from __future__ import annotations

import socket
import sqlite3
import threading
import time
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import pytest
from unittest.mock import AsyncMock

import tests.test_dashboard_render as tdr
from dashboard.main import create_app as create_dashboard
from dashboard.product import open_product
from miniapp.main import CONTENT_SECURITY_POLICY, create_app as create_miniapp
from tests.test_miniapp_auth import make_init_data
from tests.test_miniapp_routes import ADMIN_ID, DELEGATE_ID, TOKEN, _cfg, _standard_seed
from tests.test_product_access import PERIOD, _client
from tests.test_product_scope import insert

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / ".planning" / "phases" / "66-product-analytics" / "screenshots"
HMAC = "synthetic-product-browser-hmac"
UI = "ui1"
_HOP = {"host", "connection", "accept-encoding", "content-length"}


@pytest.fixture(autouse=True)
def _no_live_profile_photos(monkeypatch):
    monkeypatch.setattr(
        "miniapp.telegram_api.get_user_profile_photos",
        AsyncMock(return_value={"total_count": 0, "photos": []}),
    )


def _port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _serve(app):
    import uvicorn

    port = _port()
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="error", access_log=False,
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("local server did not start")
    return server, port


def _raw(port: int, method: str, target: str, headers=None, body: bytes | None = None):
    conn = HTTPConnection("127.0.0.1", port, timeout=15)
    conn.request(method, target, body=body, headers=headers or {})
    resp = conn.getresponse()
    payload = resp.read()
    passed = {
        key.lower(): value
        for key, value in resp.headers.items()
        if key.lower() in {
            "content-type", "content-security-policy", "x-frame-options",
            "referrer-policy", "x-content-type-options",
        }
    }
    result = resp.status, resp.getheader("Set-Cookie"), passed, payload
    conn.close()
    return result


def _login_cookie(port: int, telegram_id: int) -> str:
    payload = {
        "id": str(telegram_id),
        "first_name": "Test",
        "auth_date": str(int(time.time()) - 5),
    }
    import hashlib
    import hmac
    check = "\n".join(f"{key}={value}" for key, value in sorted(payload.items()))
    secret = hashlib.sha256(TOKEN.encode()).digest()
    payload["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    status, cookie, _passed, _body = _raw(port, "GET", "/auth/callback?" + urlencode(payload))
    assert status == 302 and cookie
    return cookie.split(";", 1)[0].split("=", 1)[1]


def _block_foreign(page, port: int, seen: list):
    def handle(route):
        request = route.request
        parts = urlsplit(request.url)
        if parts.hostname not in {"testserver", "127.0.0.1"}:
            if parts.hostname == "telegram.org":
                route.fulfill(
                    status=200,
                    content_type="text/javascript",
                    body="window.Telegram=window.Telegram||{};window.Telegram.WebApp=window.Telegram.WebApp||{initData:'',ready(){},expand(){},themeParams:{},colorScheme:'light'};",
                )
                return
            seen.append(request.url)
            route.abort()
            return
        target = parts.path + ("?" + parts.query if parts.query else "")
        headers = {
            key: value
            for key, value in request.all_headers().items()
            if key.lower() not in _HOP and not key.startswith(":")
        }
        status, _cookie, passed, body = _raw(
            port, request.method, target, headers, request.post_data_buffer,
        )
        route.fulfill(status=status, headers=passed, body=body)

    page.route("**/*", handle)


def _shot(page, name: str):
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / name), full_page=False)


def _seed_dashboard(tmp_path, monkeypatch):
    monkeypatch.setattr("dashboard.product.msk_now", lambda: __import__(
        "tests.test_product_access", fromlist=["FIXED"]
    ).FIXED)
    client, path = _client(tmp_path, monkeypatch)
    conn = sqlite3.connect(path)
    conn.execute("DELETE FROM analytics_loss WHERE reason = 'overflow'")
    for index in range(20):
        alias = f"{index + 123456:064x}"
        flow = f"ok{index:02d}"
        version = "ui1" if index < 10 else "ui2"
        insert(
            conn, event_id=f"brs{index:02d}", actor_alias=alias, occurred_at="2026-01-02T07:00:00Z",
            received_at="2026-01-02T07:00:00Z", channel="telegram", entry_type="button",
            button="start", step="start", goal="registration", outcome="started",
            flow_id=flow, screen="registration", ui_version=version,
        )
        insert(
            conn, event_id=f"brh{index:02d}", actor_alias=alias, occurred_at="2026-01-02T07:00:01Z",
            received_at="2026-01-02T07:00:01Z", channel="telegram", entry_type="button_shown",
            button="start", screen="registration", ui_version=version, outcome="rendered", goal=None,
        )
        insert(
            conn, event_id=f"brc{index:02d}", actor_alias=alias, occurred_at="2026-01-02T07:10:00Z",
            received_at="2026-01-02T07:10:00Z", channel="telegram", entry_type="accepted_step",
            step="confirm", goal="registration", outcome="stepped", flow_id=flow,
            screen="form", ui_version=version,
        )
        insert(
            conn, event_id=f"bru{index:02d}", actor_alias=alias, occurred_at="2026-01-02T07:20:00Z",
            received_at="2026-01-02T07:20:00Z", channel="telegram", entry_type="server_result",
            step="submit", goal="registration", outcome="succeeded", flow_id=flow,
            screen="form", ui_version=version,
        )
    conn.commit()
    conn.close()
    tdr._login_as(client, tdr.STATS_MANAGER_ID)
    return path


def _page_numbers(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    opened = open_product(
        conn, telegram_id=tdr.STATS_MANAGER_ID, admin_ids=(),
        role="participant", city=None, season=None,
        start=PERIOD["start"], end=PERIOD["end"],
    )
    conn.close()
    reach = opened.public.reach
    return f"{reach.num} / {reach.den}"


def test_dashboard_widths_paths_menu_and_no_js(tmp_path, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    path = _seed_dashboard(tmp_path, monkeypatch)
    app = create_dashboard(cfg=tdr._cfg(path, bot_token=TOKEN))
    server, port = _serve(app)
    cookie = _login_cookie(port, tdr.STATS_MANAGER_ID)
    figure = _page_numbers(path)
    foreign = []
    try:
        with pw.sync_playwright() as driver:
            browser = driver.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 390, "height": 844})
            context.add_cookies([{
                "name": "yl_dash", "value": cookie, "url": "https://testserver/",
                "secure": True, "httpOnly": True, "sameSite": "Lax",
            }])
            page = context.new_page()
            page.set_default_timeout(30000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _block_foreign(page, port, foreign)
            response = page.goto("https://testserver/product?" + "start=2026-01-01&end=2026-01-10")
            assert response.status == 200
            assert response.headers.get("x-frame-options") == "DENY"
            pw.expect(page.locator("#audience-title")).to_be_visible()
            assert figure in page.locator("body").inner_text()
            assert "vault_x" not in page.content()
            assert "424242" not in page.content()
            assert "p" * 62 not in page.content()
            columns = page.locator(".product-metrics").evaluate(
                "node => getComputedStyle(node).gridTemplateColumns"
            )
            assert columns.split() == ["auto"] or " " not in columns.strip()
            assert page.locator("#product-filters details").evaluate("node => node.open") is False
            assert page.evaluate("document.documentElement.scrollWidth") <= 390
            _shot(page, "audience-390.png")

            page.set_viewport_size({"width": 1280, "height": 900})
            wide = page.locator(".product-metrics").evaluate(
                "node => getComputedStyle(node).gridTemplateColumns.split(' ').filter(Boolean).length"
            )
            assert wide == 3
            shown = page.locator("#product-filters .card").evaluate(
                "node => getComputedStyle(node).display"
            )
            assert shown == "block"
            _shot(page, "audience-1280.png")

            page.set_viewport_size({"width": 390, "height": 844})
            page.locator(".product-views").get_by_role("link", name="Пути к цели").click()
            pw.expect(page.locator("[data-product-paths]")).to_be_visible()
            assert "product-paths.css" in page.content()
            assert 'src="/static/product.js"' in page.content()
            assert page.locator(".paths-list").is_visible()
            edge = page.locator("[data-edge]").first
            assert edge.count() > 0, page.locator("[data-product-paths]").inner_html()[:1500]
            edge.scroll_into_view_if_needed()
            label = edge.get_attribute("aria-label")
            edge.focus()
            edge.press("Enter")
            pw.expect(page.locator("#paths-selection")).to_contain_text(label)
            assert page.locator("[data-edge].is-selected").count() == 1
            page.locator("#paths-reset").click()
            pw.expect(page.locator("#paths-selection")).to_have_text("Показаны все пути")
            _shot(page, "paths-390.png")

            page.set_viewport_size({"width": 1280, "height": 900})
            wide_edge = page.locator("[data-edge]").first
            wide_edge.scroll_into_view_if_needed()
            wide_edge.focus()
            wide_edge.press("Enter")
            pw.expect(page.locator("#paths-selection")).not_to_have_text("Показаны все пути")
            page.go_back()
            pw.expect(page.locator("#paths-selection")).to_have_text("Показаны все пути")
            _shot(page, "paths-1280.png")

            page.get_by_role("link", name="Чат", exact=True).click()
            page.locator(".product-views").get_by_role("link", name="Кнопки и версии").click()
            pw.expect(page.locator("#menu-title")).to_be_visible()
            assert "product-menu.css" in page.content()
            page.locator("select[name='left']").select_option("ui1")
            page.locator("select[name='right']").select_option("ui2")
            page.get_by_role("button", name="Показать меню").click()
            pw.expect(page.locator("body")).to_contain_text("Сравнение версий")
            pw.expect(page.locator("body")).to_contain_text("ui1")
            pw.expect(page.locator("body")).to_contain_text("ui2")
            signal = page.get_by_role("link", name="Показать пути")
            if signal.count():
                signal.first.click()
                pw.expect(page.locator("[data-product-paths]")).to_be_visible()
                page.go_back()
            _shot(page, "menu-1280.png")
            page.set_viewport_size({"width": 390, "height": 844})
            _shot(page, "menu-390.png")

            denied = page.goto("https://testserver/product?city=msk&start=2026-01-01&end=2026-01-10")
            assert denied.status == 403
            assert "p" * 62 not in page.content()

            quiet = browser.new_context(java_script_enabled=False, viewport={"width": 390, "height": 844})
            quiet.add_cookies(context.cookies())
            plain = quiet.new_page()
            plain.set_default_timeout(30000)
            _block_foreign(plain, port, foreign)
            for view, marker in (
                ("audience", "Кто пользуется Mini App"),
                ("paths", "Пути к цели"),
                ("menu", "Кнопки и версии"),
            ):
                plain.goto(
                    "https://testserver/product?view=" + view
                    + "&goal=registration&channel=telegram&left=ui1&right=ui2"
                    "&start=2026-01-01&end=2026-01-10"
                )
                text = plain.locator("body").inner_text()
                assert marker in text
                assert "p" * 62 not in plain.content()
                if view == "paths":
                    assert "Показаны все пути" in text
                    assert "Регистрация" in text
            quiet.close()
            assert not errors, errors
            browser.close()
    finally:
        server.should_exit = True
    assert all(urlsplit(url).hostname not in {"testserver", "127.0.0.1"} for url in foreign)


def _count(path: str, entry: str, screen: str | None = None) -> int:
    conn = sqlite3.connect(path)
    try:
        if screen is None:
            row = conn.execute(
                "SELECT COUNT(*) FROM interaction_events WHERE entry_type = ?", (entry,)
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) FROM interaction_events WHERE entry_type = ? AND screen = ?",
                (entry, screen),
            ).fetchone()
        return row[0]
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def _wait_settled(page, path: str, entry: str, minimum: int, timeout: float = 30, screen: str | None = None):
    from services import product_analytics as analytics

    deadline = time.time() + timeout
    while time.time() < deadline:
        analytics.flush(1)
        if _count(path, entry, screen) >= minimum:
            analytics.flush(1)
            return _count(path, entry, screen)
        page.wait_for_timeout(100)
    analytics.flush(1)
    return _count(path, entry, screen)


def _wait_shell(page):
    page.locator("#screen").wait_for(state="visible")
    try:
        page.wait_for_function(
            """() => {
              const node = document.querySelector('#screen');
              if (!node || node.querySelector('.loading, .state, .error-inline')) return false;
              return (node.innerText || '').trim().length > 0;
            }"""
        )
    except Exception as exc:
        text = ""
        try:
            text = page.locator("#screen").inner_text()[:400]
        except Exception:
            text = ""
        raise AssertionError(f"miniapp shell not ready: {text}") from exc


def test_miniapp_synthetic_webview_and_cookie_ignore_background(tmp_path, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "on")
    monkeypatch.setenv("PRODUCT_ANALYTICS_HMAC_KEY", HMAC)
    monkeypatch.setenv("PRODUCT_UI_VERSION", UI)
    db_path = str(tmp_path / "miniapp.db")
    from config import config as bot_config
    monkeypatch.setattr(bot_config, "DB_PATH", db_path)
    from tests._dbtpl import fast_init_db
    fast_init_db()
    _standard_seed()
    from services import product_analytics as analytics

    cfg = _cfg(db_path)
    app = create_miniapp(cfg=cfg)
    server, port = _serve(app)
    analytics.configure(
        enabled=True, hmac_key=HMAC.encode(), db_path=db_path, source="miniapp",
    )
    dash, dash_port = _serve(create_dashboard(cfg=cfg))
    foreign = []
    init = make_init_data(user_id=DELEGATE_ID, token=TOKEN)
    try:
        with pw.sync_playwright() as driver:
            browser = driver.chromium.launch(headless=True)
            web = browser.new_context(
                viewport={"width": 390, "height": 844},
                user_agent="Mozilla/5.0 Telegram-Android synthetic",
            )
            web.add_init_script(
                "window.Telegram = { WebApp: { initData: %r, ready() {}, expand() {}, "
                "themeParams: {}, colorScheme: 'light' } };" % init
            )
            page = web.new_page()
            page.set_default_timeout(30000)
            _block_foreign(page, port, foreign)
            opened = page.goto("https://testserver/app#/hub")
            assert opened.headers.get("content-security-policy") == CONTENT_SECURITY_POLICY
            _wait_shell(page)
            page.wait_for_timeout(3000)
            renders = _wait_settled(page, db_path, "render", 1)
            assert renders >= 1
            _shot(page, "miniapp-webview-390.png")
            page.evaluate("location.hash = '#/tasks'")
            _wait_shell(page)
            assert _wait_settled(page, db_path, "render", 1, screen="tasks") >= 1
            assert _count(db_path, "app_open") == 1
            page.evaluate("""() => {
              Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
              document.dispatchEvent(new Event('visibilitychange'));
            }""")
            page.wait_for_timeout(600)
            from services import product_analytics as analytics
            analytics.flush(2)
            assert _count(db_path, "app_open") == 1
            renders_before = _count(db_path, "render")
            page.reload()
            _wait_shell(page)
            assert _wait_settled(page, db_path, "render", renders_before + 1) > renders_before
            assert _count(db_path, "app_open") == 1

            staff = _login_cookie(dash_port, ADMIN_ID)
            cookie_ctx = browser.new_context(viewport={"width": 1280, "height": 900})
            cookie_ctx.add_cookies([{
                "name": "yl_dash", "value": staff, "url": "https://testserver/",
                "secure": True, "httpOnly": True, "sameSite": "Lax",
            }])
            staff_page = cookie_ctx.new_page()
            staff_page.set_default_timeout(30000)
            _block_foreign(staff_page, port, foreign)
            staff_page.goto("https://testserver/app#/settings")
            _wait_shell(staff_page)
            cookie_rows = _wait_settled(staff_page, db_path, "cookie", 2)
            assert cookie_rows >= 2
            _shot(staff_page, "miniapp-cookie-1280.png")
            staff_page.evaluate("""() => {
              Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
              document.dispatchEvent(new Event('visibilitychange'));
            }""")
            staff_page.wait_for_timeout(600)
            analytics.flush(2)
            assert _count(db_path, "cookie") == cookie_rows
            browser.close()
    finally:
        server.should_exit = True
        dash.should_exit = True
        analytics.shutdown_producer(timeout=0.5)
    assert all(urlsplit(url).hostname not in {"testserver", "127.0.0.1"} for url in foreign)
    assert _count(db_path, "app_open") == 1
