from pathlib import Path
from jinja2 import Environment, FileSystemLoader
from shared import web_theme


def test_header_preserves_event_name_and_brand_identity():
    template = Environment(loader=FileSystemLoader("miniapp/templates"), autoescape=True).get_template("app.html")
    common = dict(static_prefix="/app/static", sections=[], texts={}, disabled_text="closed")
    brand = template.render(**common, event_name="YouLead 27", header_youlead=True)
    assert 'aria-label="YouLead 27"' in brand
    assert 'app-header--youlead' in brand
    other = template.render(**common, event_name="NatCo 26", header_youlead=False)
    assert 'NatCo 26' in other
    assert 'app-header--youlead' not in other


def test_logo_only_renders_readable_utf8_fallback():
    template = Environment(loader=FileSystemLoader("miniapp/templates"), autoescape=True).get_template("app.html")
    html = template.render(static_prefix="/app/static", sections=[], texts={},
                           disabled_text="closed", logo_file_id="missing")
    assert "Логотип мероприятия" in html
    assert "???????" not in html
    assert "Логотип мероприятия".encode("utf-8") in Path("miniapp/templates/app.html").read_bytes()


def test_header_pattern_obeys_settings_and_local_asset():
    base = {"miniapp_theme_preset": "youlead"}
    enabled = web_theme.theme_css_vars(web_theme.resolve_theme({**base, "miniapp_theme_pattern_enabled": "on"}))["light"]
    assert enabled["--header-pattern"] == 'url("/app/static/pattern/youlead.webp")'
    data = Path("miniapp/static/pattern/youlead.webp").read_bytes()
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    disabled = web_theme.theme_css_vars(web_theme.resolve_theme({**base, "miniapp_theme_pattern_enabled": "off"}))["light"]
    assert disabled["--header-pattern"] == "none"
    custom = web_theme.theme_css_vars(web_theme.resolve_theme({**base, "miniapp_theme_pattern_enabled": "on", "miniapp_theme_pattern": "none"}))["light"]
    assert custom["--header-pattern"] == "none"


def test_custom_colours_choose_readable_header_ink():
    for accent, secondary in [("#FFFFFF", "#000000"), ("#000000", "#FFFFFF"), ("#F48924", "#037EF3")]:
        resolved = web_theme.resolve_theme({"miniapp_theme_preset": "youlead", "miniapp_accent": accent, "miniapp_theme_secondary": secondary})
        for values in web_theme.theme_css_vars(resolved).values():
            assert web_theme.contrast_ratio(values["--header-ink"], values["--accent"]) >= 3
            assert web_theme.contrast_ratio(values["--header-year-ink"], values["--secondary"]) >= 4.5


def test_disabled_database_failure_renders_without_event_metadata(monkeypatch):
    from types import SimpleNamespace
    from starlette.requests import Request
    from miniapp.routers import page

    def broken(*args, **kwargs):
        raise OSError("database unavailable")
    monkeypatch.setattr(page, "read_conn", broken)
    app = SimpleNamespace(state=SimpleNamespace(cfg=SimpleNamespace(db_path="missing", bot_username="private_bot")))
    request = Request({"type": "http", "method": "GET", "path": "/app", "headers": [], "app": app})
    response = page.render_disabled_page(request)
    html = response.body.decode("utf-8")
    assert response.status_code == 503
    assert "Приложение временно недоступно." in html
    assert "private_bot" not in html
    assert 'class="app-header' not in html


def test_dark_only_logo_roundtrip_and_failed_source():
    import pytest
    from urllib.parse import quote

    pw = pytest.importorskip("playwright.sync_api")
    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="2160" height="500"><rect width="2160" height="500"/></svg>'
    src = "data:image/svg+xml," + quote(svg)
    js = Path("miniapp/static/js/header.js").read_text(encoding="utf-8").replace("export function initHeader()", "function initHeader()")
    css = Path("miniapp/static/app.css").read_text(encoding="utf-8")
    with pw.sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.set_content('<html data-theme="light"><head></head><body><header class="app-header"><img class="logo" hidden alt=""><div class="event-name">YouLead 27</div></header></body></html>')
        page.add_style_tag(content=css)
        page.locator('.logo').evaluate('(img, src) => img.dataset.darkSrc = src', src)
        page.evaluate(js + '; initHeader()')
        for _ in range(3):
            page.evaluate("document.documentElement.dataset.theme = 'dark'")
            page.wait_for_function("document.querySelector('.logo').naturalWidth === 2160 && !document.querySelector('.logo').hidden")
            assert page.locator('.app-header').evaluate("el => el.classList.contains('has-wordmark')")
            assert page.locator('.event-name').bounding_box()['width'] <= 1
            assert page.locator('.logo').evaluate("el => getComputedStyle(el).objectFit") == 'contain'
            page.locator('.logo').evaluate("img => { img.dispatchEvent(new Event('error')); img.dispatchEvent(new Event('load')); }")
            assert page.locator('.logo').is_visible()
            page.evaluate("document.documentElement.dataset.theme = 'light'")
            page.wait_for_function("document.querySelector('.logo').hidden && !document.querySelector('.logo').hasAttribute('src')")
            assert not page.locator('.app-header').evaluate("el => el.classList.contains('has-wordmark')")
            assert page.locator('.event-name').is_visible()
            page.locator('.logo').evaluate("img => { img.dispatchEvent(new Event('load')); img.dispatchEvent(new Event('error')); }")
            assert page.locator('.logo').is_hidden()
        page.locator('.logo').evaluate("img => { img.dataset.darkSrc = 'data:image/png;base64,broken'; Object.defineProperty(img, 'complete', {configurable: true, value: false}); }")
        page.evaluate("document.documentElement.dataset.theme = 'dark'")
        page.wait_for_function("document.querySelector('.logo').hasAttribute('src')")
        page.locator('.logo').evaluate("img => { img.dispatchEvent(new Event('load')); img.dispatchEvent(new Event('error')); }")
        assert page.locator('.logo').is_hidden()
        assert page.locator('.event-name').is_visible()
        page.locator('.logo').evaluate("img => delete img.complete")
        page.evaluate("document.documentElement.dataset.theme = 'light'")
        page.wait_for_function("!document.querySelector('.logo').hasAttribute('src')")
        page.locator('.logo').evaluate("img => img.dataset.darkSrc = 'data:image/png;base64,broken'")
        page.evaluate("document.documentElement.dataset.theme = 'dark'")
        page.wait_for_function("document.querySelector('.logo').complete && document.querySelector('.logo').hidden")
        assert page.locator('.event-name').is_visible()
        assert not page.locator('.app-header').evaluate("el => el.classList.contains('has-wordmark')")
        browser.close()
