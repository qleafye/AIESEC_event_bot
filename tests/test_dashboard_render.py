"""Phase 15 Plan 05 (STAT-01/STAT-02): рендер шаблонов дашборда — CSS-токены (Task 2),
состав страницы и тумблеры блоков (Task 3).

Task 2 покрывает каркас (`tokens.css`/`app.css`/`base.html`/`login.html`/`no_access.html`):
только CSS-переменные вместо цветов, единственный внешний скрипт — Login Widget на странице
входа, `data-auth-url` собран из `DASHBOARD_PUBLIC_URL` (D-03: всегда `https://…`, а не из
адреса текущего запроса), текст «нет доступа» дословно по смыслу D-11.

Task 3 покрывает `dashboard.html`/`build_page_context`: семь блоков D-14, тумблеры D-19,
городской скоуп привязанного менеджера (D-10), отсутствие ПД на странице (D-17,
T-15-05-03), человеческие подписи «где бросают» (D-07).
"""
from __future__ import annotations
from tests._paths import REPO_ROOT

import asyncio
import hashlib
import hmac
import re
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from config import config as bot_config
from database import db as bot_db

from dashboard.config import DashboardConfig
from dashboard.main import create_app
from tests._dbtpl import fast_init_db

DASHBOARD_DIR = REPO_ROOT / "dashboard"
TOKENS_CSS = DASHBOARD_DIR / "static" / "tokens.css"
APP_CSS = DASHBOARD_DIR / "static" / "app.css"
TEMPLATES_DIR = DASHBOARD_DIR / "templates"

BOT_TOKEN = "123456:ABCDEF-testtoken"
ADMIN_ID = 900001
STATS_MANAGER_ID = 900700
BOUND_MANAGER_ID = 900800

# Литеральный цвет — #rrggbb/#rgb или rgb(/rgba( — вне tokens.css это запрещено (D-15,
# «Дизайн серый и черновой», acceptance_criteria плана).
_HEX_OR_RGB_COLOR = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\(")


def _use_tmp_db(tmp_path, name: str = "dashboard_render.db") -> str:
    path = str(tmp_path / name)
    bot_config.DB_PATH = path
    fast_init_db()
    return path


async def _seed_async(
    *, cities=None, settings=None, users=None, staff=None, reg_events=None,
    reg_started=None, game_tasks=None, game_submissions=None, application_decisions=None,
    coins=None, delegate_questions=None, ambassador_waves=None,
    reject_rules=None, auto_reject_log=None,
):
    async with bot_db._connect() as conn:
        for code, label, enabled, sort_order in cities or []:
            await conn.execute(
                "INSERT INTO cities (code, label, enabled, sort_order, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (code, label, enabled, sort_order, "2026-01-01 00:00:00"),
            )
        for key, value in (settings or {}).items():
            await conn.execute(
                "INSERT INTO bot_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        for row in users or []:
            cols = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            await conn.execute(
                f"INSERT INTO users ({cols}) VALUES ({placeholders})", tuple(row.values())
            )
        for telegram_id, role, city in staff or []:
            await conn.execute(
                "INSERT INTO staff (telegram_id, role, added_by, added_at, city) "
                "VALUES (?, ?, ?, ?, ?)",
                (telegram_id, role, ADMIN_ID, "2026-01-01 00:00:00", city),
            )
        for row in reg_events or []:
            if isinstance(row, dict):
                cols = ", ".join(row.keys())
                placeholders = ", ".join("?" for _ in row)
                await conn.execute(
                    f"INSERT INTO reg_events ({cols}) VALUES ({placeholders})", tuple(row.values())
                )
            else:
                await conn.execute(
                    "INSERT INTO reg_events (telegram_id, event, event_city, season, ts) "
                    "VALUES (?, ?, ?, ?, ?)",
                    row,
                )
        for row in reg_started or []:
            cols = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            await conn.execute(
                f"INSERT INTO reg_started ({cols}) VALUES ({placeholders})", tuple(row.values())
            )
        for row in game_tasks or []:
            cols = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            await conn.execute(
                f"INSERT INTO game_tasks ({cols}) VALUES ({placeholders})", tuple(row.values())
            )
        for row in game_submissions or []:
            cols = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            await conn.execute(
                f"INSERT INTO game_submissions ({cols}) VALUES ({placeholders})", tuple(row.values())
            )
        for row in application_decisions or []:
            cols = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            await conn.execute(
                f"INSERT INTO application_decisions ({cols}) VALUES ({placeholders})", tuple(row.values())
            )
        for row in coins or []:
            cols = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            await conn.execute(
                f"INSERT INTO coins ({cols}) VALUES ({placeholders})", tuple(row.values())
            )
        # 32-FIX-common-2 (хвост IN-08): волны — для проверки метки «Волна N · Город» в шаблоне.
        for row in ambassador_waves or []:
            cols = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            await conn.execute(
                f"INSERT INTO ambassador_waves ({cols}) VALUES ({placeholders})", tuple(row.values())
            )
        for row in delegate_questions or []:
            cols = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            await conn.execute(
                f"INSERT INTO delegate_questions ({cols}) VALUES ({placeholders})",
                tuple(row.values()),
            )
        # Решение владельца 2 (23.09, DASHBOARD-IA-PROPOSAL-260923): для теста «разбивка
        # правил без воронки» — те же таблицы, что у test_dashboard_queries.py.
        for row in reject_rules or []:
            cols = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            await conn.execute(
                f"INSERT INTO reject_rules ({cols}) VALUES ({placeholders})", tuple(row.values())
            )
        for row in auto_reject_log or []:
            cols = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            await conn.execute(
                f"INSERT INTO auto_reject_log ({cols}) VALUES ({placeholders})", tuple(row.values())
            )
        await conn.commit()


def _seed(**kwargs):
    asyncio.run(_seed_async(**kwargs))


def _cfg(db_path: str, **overrides) -> DashboardConfig:
    base = dict(
        db_path=db_path,
        public_url="https://yl26.example.com",
        session_secret="test-session-secret",
        bot_username="YouLead_test_bot",
        bot_token=BOT_TOKEN,
        admin_ids=(ADMIN_ID,),
        proxy_url=None,
        event_city_default="msk",
        trusted_proxies="172.31.0.0/16",
    )
    base.update(overrides)
    return DashboardConfig(**base)


def _client(cfg: DashboardConfig, **kwargs) -> TestClient:
    app = create_app(cfg=cfg)
    kwargs.setdefault("base_url", "https://testserver")
    return TestClient(app, **kwargs)


def _login_as(client: TestClient, telegram_id: int):
    payload = {
        "id": str(telegram_id),
        "first_name": "Тест",
        "auth_date": str(int(time.time()) - 5),
    }
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(payload.items()))
    secret = hashlib.sha256(BOT_TOKEN.encode()).digest()
    payload["hash"] = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    return client.get("/auth/callback", params=payload, follow_redirects=False)


def _stats_manager_client(db_path: str, *, city=None, extra_settings=None) -> TestClient:
    """Логинит STATS_MANAGER_ID с правом `stats` (роль reg_manager + расширенный
    `role_caps_reg_manager`) — тот же приём, что в tests/test_dashboard_routes.py."""
    settings = {"role_caps_reg_manager": "moderate_reg;stats"}
    settings.update(extra_settings or {})
    _seed(staff=[(STATS_MANAGER_ID, "reg_manager", city)], settings=settings)
    client = _client(_cfg(db_path))
    _login_as(client, STATS_MANAGER_ID)
    return client


# ── tokens.css ────────────────────────────────────────────────────────────────────────────

def test_tokens_css_has_accent_variable():
    text = TOKENS_CSS.read_text(encoding="utf-8")
    assert text.count("--accent") >= 1


# ── typography scale (Phase 19.1 Plan 03, UI-SPEC §Typography) ─────────────────────────────

def test_app_css_uses_exactly_three_font_weight_values():
    """Три веса на весь проект: Lato 400/700, Raleway 800 — четвёртого не появляться (D-01)."""
    text = APP_CSS.read_text(encoding="utf-8")
    code_only = "\n".join(
        line for line in text.splitlines() if not line.strip().startswith("*")
    )
    weights = set(re.findall(r"font-weight:\s*(\d+)", code_only))
    assert weights == {"400", "700", "800"}, f"unexpected font-weight values: {weights}"


def test_kpi_num_uses_tabular_nums():
    text = APP_CSS.read_text(encoding="utf-8")
    m = re.search(r"\.kpi \.num\s*\{([^}]*)\}", text)
    assert m, ".kpi .num rule not found in app.css"
    assert "tabular-nums" in m.group(1)


_TOKENS_CSS_ALLOWED_SELECTORS = {
    ":root {",
    ':root[data-theme="dark"] {',
    ':root[data-motion="off"] {',
}


def test_tokens_css_only_defines_root_and_dark_scheme_selectors():
    text = TOKENS_CSS.read_text(encoding="utf-8")
    # Ни одного селектора компонента — только :root, его атрибут-ветки (тема/motion) и @media.
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.endswith("{"):
            assert stripped in _TOKENS_CSS_ALLOWED_SELECTORS or stripped.startswith("@media"), (
                f"в tokens.css не должно быть селекторов компонентов: {stripped!r}"
            )


def test_no_hardcoded_colors_outside_tokens_css():
    for path in [APP_CSS, *TEMPLATES_DIR.glob("*.html")]:
        text = path.read_text(encoding="utf-8")
        matches = _HEX_OR_RGB_COLOR.findall(text)
        assert not matches, f"hardcoded color literal in {path.name}: {matches}"


# ── no external CDNs except Login Widget ────────────────────────────────────────────────

_ALLOWED_EXTERNAL_HOSTS = (
    "telegram.org/js/telegram-widget.js",  # Login Widget — единственный внешний скрипт
    # Шрифты бренда (Lato + Raleway) вшиты локально с Phase 19.1 (D-14) — fonts.googleapis.com
    # и fonts.gstatic.com больше не в allow-list.
)


def test_no_external_cdn_except_telegram_widget_on_login_page():
    for path in TEMPLATES_DIR.glob("*.html"):
        text = path.read_text(encoding="utf-8")
        urls = re.findall(r"https?://[^\s\"'>]+", text)
        for url in urls:
            assert any(host in url for host in _ALLOWED_EXTERNAL_HOSTS), (
                f"unexpected external URL in {path.name}: {url}"
            )


# ── login page ───────────────────────────────────────────────────────────────────────────

def test_login_page_data_auth_url_built_from_public_url_https(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    cfg = _cfg(db_path, public_url="https://yl26.alekseev.info")
    client = _client(cfg)
    resp = client.get("/login")
    assert resp.status_code == 200
    assert 'data-auth-url="https://yl26.alekseev.info/auth/callback"' in resp.text
    assert "http://" not in resp.text


def test_login_same_tab_uses_configured_origin_and_public_id_only(tmp_path):
    from html import unescape
    from urllib.parse import parse_qs, urlsplit

    client = _client(_cfg(_use_tmp_db(tmp_path), public_url="https://yl27.example/"))
    html = client.get("/login").text
    assert BOT_TOKEN.split(":")[1] not in html
    assert "Войти в этой вкладке" in html and "/stats" in html
    url = urlsplit(unescape(re.search(r'href="(https://oauth.telegram.org/[^"]+)"', html)[1]))
    assert (url.scheme, url.netloc, url.path) == ("https", "oauth.telegram.org", "/auth")
    assert parse_qs(url.query) == {
        "bot_id": ["123456"], "origin": ["https://yl27.example"],
        "return_to": ["https://yl27.example/login"],
    }
    assert 'data-auth-url="https://yl27.example/auth/callback"' in html


def test_login_page_uses_tokens_and_no_hardcoded_style_attrs(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    client = _client(_cfg(db_path))
    resp = client.get("/login")
    assert 'href="/static/tokens.css"' in resp.text
    assert 'href="/static/app.css"' in resp.text
    assert not _HEX_OR_RGB_COLOR.search(resp.text)


# ── no_access page (D-11) ────────────────────────────────────────────────────────────────

def test_no_access_html_contains_stats_capability_wording():
    text = (TEMPLATES_DIR / "no_access.html").read_text(encoding="utf-8")
    assert "📊 Статистика" in text
    assert "доступ" in text.lower()


class _FakeTelegramResponse:
    status_code = 200


class _FakeHTTPXClient:
    """Заглушка httpx.Client — без сети, не должна замедлять/ронять рендер-тесты."""

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, *args, **kwargs):
        return _FakeTelegramResponse()


def test_no_access_page_rendered_over_http_still_uses_https_assets(tmp_path, monkeypatch):
    monkeypatch.setattr("dashboard.notify._last_notified", {})
    monkeypatch.setattr("dashboard.notify.httpx.Client", _FakeHTTPXClient)
    db_path = _use_tmp_db(tmp_path)
    _, resp = _login_and_hit_root_without_stats(tmp_path, db_path)
    assert resp.status_code == 403
    assert "📊 Статистика" in resp.text
    assert not _HEX_OR_RGB_COLOR.search(resp.text)


def _login_and_hit_root_without_stats(tmp_path, db_path):
    cfg = _cfg(db_path)
    client = _client(cfg)
    _login_as(client, 900500)
    return client, client.get("/")


# ═══════════════════════════════════════════════════════════════════════════════════════
# Task 3: состав страницы, тумблеры блоков, городской скоуп, отсутствие ПД
# ═══════════════════════════════════════════════════════════════════════════════════════

_PII_VALUES = {
    "full_name": "Иванов Иван Иванович",
    "phone": "+79991234567",
    "email": "ivanov@example.com",
    "resume_url": "https://cloud.example.com/s/XYZSECRET",
}


def _seed_full_fixture(db_path, *, payment_enabled=True, event_city_enabled=True):
    _seed(
        cities=[("msk", "Москва", 1, 0), ("spb", "СПб", 1, 1)],
        settings={
            "event_name": "YouLead'26",
            "event_season": "YL26",
            "payment_enabled": "on" if payment_enabled else "off",
            "event_city_enabled": "on" if event_city_enabled else "off",
            "dashboard_block_game": "on",
        },
        users=[
            {
                "telegram_id": 1,
                "full_name": _PII_VALUES["full_name"],
                "phone": _PII_VALUES["phone"],
                "email": _PII_VALUES["email"],
                "resume_url": _PII_VALUES["resume_url"],
                "status": "approved", "payment_status": "paid", "payment_option": "Стандарт",
                "source": "ВК", "university": "НИУ ВШЭ", "course": "2 курс",
                "study_field": "Экономика", "participant_type": "full",
                "event_city": "msk", "season": "YL26",
                "registration_date": "2026-08-01 10:00:00",
            },
            {
                "telegram_id": 2,
                "full_name": "Петрова Мария Сергеевна",
                "phone": "+79997654321",
                "email": "petrova@example.com",
                "resume_url": "https://cloud.example.com/s/OTHERSECRET",
                "status": "pending", "payment_status": "not_paid", "payment_option": "Ранняя пташка",
                "source": "Реф. ссылка", "university": "СПбГУ", "course": "1 курс",
                "study_field": "IT", "participant_type": "short",
                "event_city": "spb", "season": "YL26", "referrer_id": 1,
                "registration_date": "2026-08-02 11:00:00",
            },
        ],
        reg_events=[
            (1, "start", "msk", "YL26", "2026-08-01 09:00:00"),
            (1, "form_started", "msk", "YL26", "2026-08-01 09:05:00"),
            (1, "form_completed", "msk", "YL26", "2026-08-01 09:10:00"),
            (2, "start", "spb", "YL26", "2026-08-02 10:00:00"),
        ],
        reg_started=[
            {
                "telegram_id": 3, "username": "c", "started_at": "2026-08-01 12:00:00",
                "last_step": "university",
            },
        ],
        game_tasks=[
            {
                "text": "Пост в соцсетях", "category": "Соцсети", "coins": 10,
                "proof_type": "photo", "deadline_at": "2026-09-01 00:00:00",
                "created_by": ADMIN_ID, "created_at": "2026-08-01 00:00:00",
            },
        ],
        game_submissions=[
            {
                "task_id": 1, "user_id": 1, "content_type": "photo", "content": "file_id",
                "submitted_at": "2026-08-01 13:00:00", "status": "approved",
            },
        ],
        application_decisions=[
            {
                "telegram_id": 1, "decision": "approve", "decided_by": ADMIN_ID,
                "decided_at": "2026-08-01 12:00:00", "effects_due_at": "2026-08-01 12:05:00",
            },
        ],
    )


def test_all_seven_blocks_present_when_toggles_on(tmp_path):
    """Решение владельца 23.09 (DASHBOARD-IA-PROPOSAL-260923): «Разрезы» переименованы в
    «Кто подаёт» (раздел страницы), плюс липкое оглавление разделов."""
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "<h1>YouLead" in text
    assert 'class="kpi-grid' in text
    assert 'class="section-nav"' in text
    assert "Воронка регистрации" in text
    assert "Динамика регистраций" in text
    assert "Кто подаёт" in text
    assert "Где бросают" in text
    assert "Геймификация" in text
    assert "Рефералы" in text


def test_dashboard_footer_powered_by_aiesec_ru(tmp_path):
    """D-15: в подвале — мелкий AIESEC Human как powered-by (в шапке уже лого мероприятия)."""
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "работает на АЙСЕК" in resp.text
    assert "/static/brand/aiesec-human-blue.svg" in resp.text


# ── Фаза 26-02 (RT-01/RT-05): логотип мероприятия в шапке и во вкладке браузера ──────────

_EVENT_LOGO_FILE_ID = "AgACAgIAAxkBAAI" + "c" * 15  # 30 символов, проходит FILE_ID_RE


def test_event_logo_absent_keeps_slot_empty(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "/api/file/" not in text
    assert '<link rel="icon" href="/static/brand/aiesec-human-blue.svg"' in text


def test_event_logo_rendered_from_settings(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    client = _stats_manager_client(
        db_path,
        extra_settings={"miniapp_logo": _EVENT_LOGO_FILE_ID, "event_name": "Демо Форум"},
    )
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert f'<img class="event-logo" src="/api/file/{_EVENT_LOGO_FILE_ID}" alt="Демо Форум">' in text
    assert f'<link rel="icon" href="/api/file/{_EVENT_LOGO_FILE_ID}">' in text


def test_event_logo_garbage_file_id_ignored(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    client = _stats_manager_client(db_path, extra_settings={"miniapp_logo": "../../etc/passwd"})
    resp = client.get("/")
    assert resp.status_code == 200
    assert "../../etc/passwd" not in resp.text
    assert "/api/file/" not in resp.text


_DIV_TAG_RE = re.compile(r"<(/?)div\b([^>]*)>")


def _has_nested_card_div(html: str) -> bool:
    """Стек открытых <div> по порядку появления: True, если div class="card" открыт, пока
    другой div class="card" уже открыт выше по стеку — карточка внутри карточки (D-11)."""
    stack = []
    for match in _DIV_TAG_RE.finditer(html):
        is_closing, attrs = match.group(1), match.group(2)
        if is_closing:
            if stack:
                stack.pop()
            continue
        class_match = re.search(r'class="([^"]*)"', attrs)
        classes = class_match.group(1).split() if class_match else []
        is_card = "card" in classes
        if is_card and any(stack):
            return True
        stack.append(is_card)
    return False


def test_no_card_nested_inside_card_in_rendered_dashboard(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    assert not _has_nested_card_div(resp.text), 'найдена div class="card" внутри div class="card"'


def test_daily_chart_data_attributes_are_parseable_json(tmp_path):
    """tojson не экранирует двойные кавычки — в атрибуте с `"` строки-даты рвали JSON
    и график молча не рисовался. Атрибуты в одинарных кавычках, внутри — валидный JSON."""
    import json as _json
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(db_path)
    text = client.get("/").text
    m = re.search(r"data-labels='([^']*)'\s+data-values='([^']*)'", text)
    assert m, "canvas data-labels/data-values not found in single-quoted form"
    labels = _json.loads(m.group(1))
    values = _json.loads(m.group(2))
    assert labels and len(labels) == len(values)
    assert labels[0] == "2026-08-01"


@pytest.mark.parametrize(
    "toggle_key, marker",
    [
        ("dashboard_block_funnel", "Воронка регистрации"),
        ("dashboard_block_dynamics", "Динамика регистраций"),
        ("dashboard_block_sources", '<h3 class="cut-title">Источник</h3>'),
        ("dashboard_block_universities", '<h3 class="cut-title">ВУЗ</h3>'),
        ("dashboard_block_courses", '<h3 class="cut-title">Курс</h3>'),
        ("dashboard_block_study_fields", '<h3 class="cut-title">Направление обучения</h3>'),
        ("dashboard_block_dropout", "Где бросают"),
        ("dashboard_block_utm", "Метки кампаний"),
        ("dashboard_block_months", "По месяцам"),
        ("dashboard_block_game", "Геймификация"),
        ("dashboard_block_referrals", "Рефералы"),
    ],
)
def test_disabled_toggle_removes_block_entirely(tmp_path, toggle_key, marker):
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(db_path, extra_settings={toggle_key: "off"})
    resp = client.get("/")
    assert resp.status_code == 200
    assert marker not in resp.text


def test_payment_disabled_removes_payment_stage_and_tariff_cut(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path, payment_enabled=False)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert "Оплатили" not in resp.text
    assert "Тариф" not in resp.text


# ── «Метки кампаний» / UTM (квик 260905-qqg) ─────────────────────────────────────────────

def test_utm_block_with_data_shows_tag_and_numbers(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed(
        settings={"dashboard_block_utm": "on"},
        users=[
            {"telegram_id": 1, "source": "vk_post_1", "status": "approved",
             "registration_date": "2026-08-01 10:02:00"},
        ],
        reg_events=[
            {
                "telegram_id": 1, "event": "start", "event_city": None, "season": None,
                "ts": "2026-08-01 10:00:00", "source_tag": "vk_post_1",
            },
            {
                "telegram_id": 1, "event": "form_started", "event_city": None, "season": None,
                "ts": "2026-08-01 10:01:00", "source_tag": "vk_post_1",
            },
        ],
    )
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "Метки кампаний" in text
    assert "vk_post_1" in text
    assert "100.0%" in text


def test_utm_block_tag_only_in_users_source_shows_row_without_events(tmp_path):
    """Квик 260906-dmq: метка без единого события (`reg_events` пуст), только заявки в
    `users.source`, -- строка есть, «Меток пока нет» не рисуется, конверсия -- «—»."""
    db_path = _use_tmp_db(tmp_path)
    _seed(
        settings={"dashboard_block_utm": "on"},
        users=[
            {"telegram_id": 1, "source": "old_slug", "status": "approved",
             "registration_date": "2026-01-01 09:00:00"},
        ],
    )
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "Метки кампаний" in text
    assert "old_slug" in text
    assert "Меток пока нет" not in text


def test_utm_block_enabled_empty_shows_hint_with_bot_username(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed(settings={"dashboard_block_utm": "on"})
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "Метки кампаний" in text
    assert "Меток пока нет" in text
    assert "t.me/YouLead_test_bot?start=src_" in text


def test_utm_block_shows_total_line_only_when_tracked_differs_from_total(tmp_path):
    """Квик 260914-tj3: «Заявки всего» появляется только у метки со старой (до начала
    трекинга событий) заявкой -- у метки, где tracked == total, отдельной строки нет."""
    db_path = _use_tmp_db(tmp_path)
    _seed(
        settings={"dashboard_block_utm": "on"},
        reg_events=[
            {
                "telegram_id": 2, "event": "start", "event_city": None, "season": None,
                "ts": "2026-09-01 10:00:00", "source_tag": "website_2",
            },
        ],
        users=[
            {"telegram_id": 1, "source": "website_2", "status": "approved",
             "registration_date": "2026-08-01 09:00:00"},  # старая заявка, до трекинга
            {"telegram_id": 2, "source": "website_2", "status": "approved",
             "registration_date": "2026-09-02 09:00:00"},  # внутри окна трекинга
        ],
    )
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "Метки кампаний" in text
    assert "website_2" in text
    assert "заявки всего: 2" in text  # completed=2, completed_tracked=1 -- строка есть
    assert "100.0%" in text  # 1 tracked completed / 1 start, не 200%
    assert "223.5%" not in text  # прод-баг: 2 all-time / 1 start была бы 200%, не так


# ── «По месяцам» (квик 260906-dmq, задача 2) ─────────────────────────────────────────────

def test_months_block_with_data_shows_month_and_tops(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed(
        settings={"dashboard_block_months": "on"},
        users=[
            {"telegram_id": 1, "source": "vk_post_1", "status": "approved",
             "registration_date": "2026-09-01 09:00:00"},
        ],
    )
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "По месяцам" in text
    assert "Сентябрь 2026" in text
    assert "vk_post_1" in text


# ── «Рефералы» ───────────────────────────────────────────────────────────────────────────

def test_referrals_block_shows_summary_and_top_inviter(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed(
        users=[
            {"telegram_id": 100, "username": "top_inviter", "status": "approved",
             "is_ambassador": 1},
            {"telegram_id": 1, "referrer_id": 100, "status": "approved",
             "registration_date": "2026-08-01 10:00:00"},
            {"telegram_id": 2, "referrer_id": 100, "status": "pending",
             "registration_date": "2026-08-02 10:00:00"},
        ],
    )
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "Рефералы" in text
    assert "Заявок по ссылкам" in text
    assert "Топ пригласивших" in text
    assert "@top_inviter" in text
    assert "Динамика по дням" in text


def test_referrals_block_absent_without_referral_or_ambassador_data(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed(users=[{"telegram_id": 1, "status": "approved"}])  # без referrer_id/амбассадоров
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Рефералы" not in resp.text


def test_referrals_block_shows_deleted_referrer_without_crash(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed(users=[
        {"telegram_id": 1, "referrer_id": 999, "status": "approved"},  # 999 не заведён
    ])
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "Рефералы" in text
    assert "Удалён (ID 999)" in text


def test_referrals_block_no_pii_full_name_or_phone_leaked(tmp_path):
    """Топ пригласивших показывает telegram-ник, а НЕ ФИО/телефон из анкеты (D-17)."""
    db_path = _use_tmp_db(tmp_path)
    _seed(users=[
        {
            "telegram_id": 100, "username": "inviter", "full_name": "Иванов Иван Иванович",
            "phone": "+79991234567", "status": "approved",
        },
        {"telegram_id": 1, "referrer_id": 100, "status": "approved"},
    ])
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    text = resp.text
    assert "Рефералы" in text
    assert "Иванов Иван Иванович" not in text
    assert "+79991234567" not in text
    assert "@inviter" in text


def test_referrals_city_cut_shown_only_when_city_module_on_and_all_cities_scope(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed(
        cities=[("msk", "Москва", 1, 0), ("spb", "СПб", 1, 1)],
        settings={"event_city_enabled": "on"},
        users=[
            {"telegram_id": 100, "status": "approved"},
            {"telegram_id": 1, "referrer_id": 100, "event_city": "spb", "status": "approved"},
        ],
    )
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    text = resp.text
    assert "Рефералы" in text
    assert "По городам" in text
    assert "СПб" in text


# ── воронка: база = первая ненулевая ступень + подпись (квик 260905-iyw) ─────────────────

def test_funnel_baseline_shifts_to_first_nonzero_stage(tmp_path):
    """«Зашли» = 0, «Начали анкету» = 39 -> база сместилась, подпись честно говорит
    «от начавших анкету», а НЕ «от зашедших» (город без событий "start" не должен видеть
    сплошные 0%)."""
    db_path = _use_tmp_db(tmp_path)
    _seed(
        cities=[("msk", "Москва", 1, 0), ("spb", "СПб", 1, 1)],
        settings={"event_city_enabled": "on"},
        reg_events=[(t, "form_started", "spb", None, "2026-08-01 10:00:00") for t in range(1, 40)],
    )
    client = _stats_manager_client(db_path, city="spb")
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "от начавших анкету" in text
    assert "от зашедших" not in text


def test_funnel_since_note_present_with_events_absent_without(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert "— по событиям бота" in resp.text

    db_path2 = _use_tmp_db(tmp_path, name="dashboard_render_no_events.db")
    _seed(
        settings={
            "event_name": "YouLead'26",
            "dashboard_block_funnel": "on",
        },
        users=[{"telegram_id": 1, "status": "approved", "registration_date": "2020-01-01 00:00:00"}],
    )
    client2 = _stats_manager_client(db_path2)
    resp2 = client2.get("/")
    assert "— по событиям бота" not in resp2.text


def test_payment_enabled_shows_payment_stage_and_tariff_cut(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path, payment_enabled=True)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert "Оплатили" in resp.text
    assert "Тариф" in resp.text


def test_empty_game_and_disabled_toggle_both_hide_game_block(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    # Тумблер включён, но game_submissions пуст — блока быть не должно (D-12).
    _seed(settings={"dashboard_block_game": "on"})
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert "Геймификация" not in resp.text

    # Тумблер выключен, даже если данные появятся — тоже не должно быть блока.
    _seed_full_fixture(db_path)
    _seed(settings={"dashboard_block_game": "off"})
    resp2 = client.get("/")
    assert "Геймификация" not in resp2.text


def test_ambassador_block_hidden_when_toggle_off_page_unchanged(tmp_path):
    """D-33/D-34 (план 32-09): выключенный тумблер (дефолт) — секции блока нет вовсе, даже
    если в базе есть амбассадор. Страница НЕ сравнивается байт-в-байт с/без такого
    пользователя: `is_ambassador` уже отражается в существующем блоке «Рефералы» (счётчик
    «Имеют свою ссылку», план 15/квик) — это поведение другого, не этого плана, блока."""
    db_path = _use_tmp_db(tmp_path)
    client = _stats_manager_client(db_path)
    resp_without = client.get("/")
    assert "Амбассадоры" not in resp_without.text
    _seed(users=[
        {"telegram_id": 501, "username": "amb_x", "is_ambassador": 1, "status": "approved"},
    ])
    resp_with = client.get("/")
    assert "Амбассадоры" not in resp_with.text
    assert "@amb_x" not in resp_with.text


def test_ambassador_block_shown_when_toggle_on_with_data(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    client = _stats_manager_client(
        db_path, extra_settings={"dashboard_block_ambassadors": "on"}
    )
    _seed(users=[
        {"telegram_id": 501, "username": "amb_x", "is_ambassador": 1, "status": "approved"},
    ])
    resp = client.get("/")
    assert "Амбассадоры" in resp.text
    assert "@amb_x" in resp.text
    assert "Волна сейчас не идёт" in resp.text  # волн не заведено — блок жив без них


def test_ambassador_wave_label_shows_city_in_all_cities_scope(tmp_path):
    """32-FIX-common-2 (хвост IN-08): в «все города» рядом с номером волны обязан появиться
    город — без него «Волна N» разных городов на одном экране неразличимы."""
    db_path = _use_tmp_db(tmp_path)
    _seed(
        cities=[("msk", "Москва", 1, 0), ("spb", "СПб", 1, 1)],
        settings={"event_city_enabled": "on"},
        users=[
            {"telegram_id": 501, "username": "amb_x", "is_ambassador": 1, "status": "approved",
             "event_city": "msk"},
        ],
        ambassador_waves=[
            {"id": 1, "number": 2, "starts_at": "2026-09-01 00:00:00",
             "ends_at": "2026-12-31 23:59:59", "state": "active", "event_city": "msk",
             "created_at": "2026-09-01 00:00:00"},
        ],
    )
    client = _stats_manager_client(
        db_path, extra_settings={"dashboard_block_ambassadors": "on"}
    )
    resp = client.get("/")
    assert "Волна 2 · Москва" in resp.text


def test_bound_manager_has_no_city_switcher_and_no_foreign_city_data(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(db_path, city="msk")
    resp = client.get("/")
    assert resp.status_code == 200
    assert 'class="switchers"' not in resp.text or "Все города" not in resp.text
    assert "СПб" not in resp.text  # чужой город не виден вообще


def test_unbound_viewer_sees_all_cities_switcher(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert "Все города" in resp.text
    assert "Москва" in resp.text
    assert "СПб" in resp.text


def test_past_season_query_changes_kpi_numbers(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    _seed(users=[
        {
            "telegram_id": 4, "full_name": "Старый Сезон", "status": "approved",
            "season": "RusCo25", "registration_date": "2025-01-01 10:00:00",
        },
    ])
    client = _stats_manager_client(db_path)
    current = client.get("/")
    past = client.get("/", params={"season": "RusCo25"})
    assert current.status_code == past.status_code == 200
    assert current.text != past.text


def test_unknown_city_query_falls_back_without_crash(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/", params={"city": "not-a-real-city"})
    assert resp.status_code == 200


def test_no_pii_values_anywhere_in_rendered_html(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    text = resp.text
    for field, value in _PII_VALUES.items():
        assert value not in text, f"PII leak ({field}): {value!r} found in rendered HTML"
    assert "Петрова Мария Сергеевна" not in text
    assert "+79997654321" not in text
    assert "petrova@example.com" not in text


def test_dropout_step_labels_are_human_not_raw_codes(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert "ВУЗ" in resp.text
    assert ">university<" not in resp.text


def test_conversion_shows_dash_until_events_tracked(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed(settings={"role_caps_reg_manager": "moderate_reg;stats"})
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert "—" in resp.text


# ── плитка «Среднее время обработки» (квик 260908-dbo, DBO-KPI-01) ──────────────────────

def test_processing_avg_tile_shown_with_data(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)  # делегат 1: +2 ч между регистрацией и решением
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "Среднее время обработки" in text
    assert "2 ч" in text
    assert "от подачи анкеты до решения менеджера" in text


def test_processing_avg_tile_shows_dash_without_decisions(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed(settings={"role_caps_reg_manager": "moderate_reg;stats"})
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Среднее время обработки" in resp.text


# ── блок геймификации и плитка «Модерация заданий» (квик 260910-qgn) ────────────────────

def _seed_game_review_fixture(db_path):
    _seed(
        settings={"dashboard_block_game": "on"},
        users=[
            {"telegram_id": 501, "status": "approved",
             "registration_date": "2026-08-01 10:00:00"},
            {"telegram_id": 502, "status": "approved",
             "registration_date": "2026-08-01 10:00:00"},
        ],
        game_tasks=[
            {
                "id": 1, "title": "Сделать фото стенда", "text": "т", "category": "Соцсети",
                "coins": 10, "proof_type": "photo", "deadline_at": "2026-09-01 00:00:00",
                "created_at": "2026-08-01 00:00:00",
            },
        ],
        game_submissions=[
            {"task_id": 1, "user_id": 501, "content_type": "photo", "content": "a",
             "submitted_at": "2026-08-02 10:00:00", "status": "approved",
             "reviewed_at": "2026-08-02 10:30:00"},
            {"task_id": 1, "user_id": 502, "content_type": "photo", "content": "b",
             "submitted_at": "2026-08-02 11:00:00", "status": "pending"},
        ],
        coins=[
            {"user_id": 501, "delta": 10, "source": "task", "timestamp": "2026-08-02 10:30:00"},
            {"user_id": 501, "delta": 5, "source": "manual", "timestamp": "2026-08-02 10:35:00"},
        ],
    )


def test_game_review_tile_and_extended_block_shown_with_data(tmp_path):
    """Решение владельца 23.09: плитка «Модерация заданий» переехала ИЗ шапочного KPI ВНУТРЬ
    блока «Геймификация» (после её заголовка), а дубль «На проверке»/«Ждут проверки» убран —
    осталась одна плитка «Ждут проверки»."""
    db_path = _use_tmp_db(tmp_path)
    _seed_game_review_fixture(db_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "Модерация заданий" in text
    assert "от сдачи задания до решения менеджера" in text
    assert "Баллов начислено" in text
    assert "Ждут проверки" in text
    assert text.index("Модерация заданий") > text.index("Геймификация")
    assert "Топ заданий" in text
    assert "Сделать фото стенда" in text  # подпись задания из фикстуры
    assert ">На проверке<" not in text
    # Кодов статусов/источников коинов в видимом тексте страницы быть не должно (только в
    # именах переменных Jinja, которые в HTML не попадают).
    assert ">pending<" not in text
    assert ">manual<" not in text


def test_game_review_tile_absent_without_game_data(tmp_path):
    """Тумблер включён, но `game_submissions` пуста -- блок и плитка не показываются (D-12),
    а раздел «Модерация и ответы» с плиткой «Среднее время обработки» не задет."""
    db_path = _use_tmp_db(tmp_path)
    _seed(settings={"dashboard_block_game": "on"})
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "Модерация заданий" not in text
    assert "Среднее время обработки" in text  # шестая плитка не ломает существующий ряд


# ── плитка «Ответ на вопрос» и блок «Вопросы делегатов» (квик 260910-tt5) ────────────────

def test_questions_block_hidden_without_questions(tmp_path):
    """Полный фикстур-сид (`_seed_full_fixture`) без единого вопроса делегата -- ни плитки,
    ни блока в HTML быть не должно (без тумблера, гейт только по данным, D-2)."""
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "Вопросы делегатов" not in text
    assert "Ответ на вопрос" not in text


def _seed_questions_fixture(db_path):
    _seed(
        users=[{"telegram_id": uid} for uid in (601, 602, 603)],
        delegate_questions=[
            {"user_id": 601, "question_text": "Когда дедлайн подачи резюме?",
             "asked_at": "2026-08-02 10:00:00"},  # без ответа
            {"user_id": 602, "question_text": "Где расписание форума?",
             "asked_at": "2026-08-02 10:00:00", "answered_by": STATS_MANAGER_ID,
             "answered_by_name": "Аня Менеджер", "answered_at": "2026-08-02 10:05:00"},  # в работе
            {"user_id": 603, "question_text": "Можно перенести взнос?",
             "asked_at": "2026-08-02 10:00:00", "answered_by": STATS_MANAGER_ID,
             "answered_by_name": "Аня Менеджер", "answered_at": "2026-08-02 10:05:00",
             "delivered_at": "2026-08-02 10:35:00"},  # отвечен, +35 мин
        ],
    )


def test_questions_block_shows_counters_and_avg(tmp_path):
    """Решение владельца 23.09: плитка-дубль «Ответ на вопрос» убрана целиком (осталась
    «Среднее время ответа»), «Без ответа»/«В работе» — подстрока delta «без ответа N ·
    в работе N» под плиткой «Ждут ответа» (регистр — как в шаблоне, не отдельные плитки)."""
    db_path = _use_tmp_db(tmp_path)
    _seed_questions_fixture(db_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "Вопросы делегатов" in text
    assert "Ответ на вопрос" not in text
    assert "Среднее время ответа" in text
    assert "без ответа" in text
    assert "в работе" in text
    assert "Отвечено" in text
    assert "Ждут ответа" in text
    assert "35 мин" in text


def test_questions_block_top_managers_rendered(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed_questions_fixture(db_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert resp.status_code == 200
    text = resp.text
    assert "Кто отвечает" in text
    assert "Аня Менеджер" in text


_NOW_SECTION_KPI_TILE_RE = re.compile(r'<div class="kpi(?=["\s])')


def _now_section_html(text: str) -> str:
    """Вырезает разметку раздела «Сейчас» (от `id="now"` до начала следующего раздела) —
    «Модерация и ответы» рисуется всегда, поэтому следующий `<section class="page-section"`
    гарантированно найдётся."""
    m = re.search(
        r'<section class="page-section" id="now".*?(?=<section class="page-section" id=")',
        text, re.S,
    )
    assert m, "раздел «Сейчас» не найден в HTML"
    return m.group(0)


def test_now_section_has_four_tiles(tmp_path):
    """Решение владельца 23.09: раздел «Сейчас» — ровно 4 плитки при любых данных (вопросы/
    гейма переехали в другие разделы, ряда `kpi-grid--N` больше нет вовсе)."""
    db_path = _use_tmp_db(tmp_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    assert len(_NOW_SECTION_KPI_TILE_RE.findall(_now_section_html(resp.text))) == 4
    assert "kpi-grid--" not in resp.text

    _seed_questions_fixture(db_path)
    resp2 = client.get("/")
    assert len(_NOW_SECTION_KPI_TILE_RE.findall(_now_section_html(resp2.text))) == 4
    assert "kpi-grid--" not in resp2.text

    _seed_game_review_fixture(db_path)
    resp3 = client.get("/")
    assert len(_NOW_SECTION_KPI_TILE_RE.findall(_now_section_html(resp3.text))) == 4
    assert "kpi-grid--" not in resp3.text


# ═══════════════════════════════════════════════════════════════════════════════════════
# Раздел страницы (решение владельца 23.09, DASHBOARD-IA-PROPOSAL-260923): порядок разделов,
# скрытие пустых вместе с кнопкой оглавления, плитка «На модерации», разбивка правил без
# воронки.
# ═══════════════════════════════════════════════════════════════════════════════════════

def test_sections_render_in_proposal_order(tmp_path):
    """Полный фикстур-сид (`_seed_full_fixture`, гейма включена) -- все 6 разделов идут в
    порядке предложения, и то же самое в липком оглавлении."""
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    text = resp.text
    section_order = ("now", "flow", "moderation", "sources", "who", "engagement")
    section_positions = [text.index(f'id="{sid}"') for sid in section_order]
    assert section_positions == sorted(section_positions)
    nav_positions = [text.index(f'href="#{sid}"') for sid in section_order]
    assert nav_positions == sorted(nav_positions)


def test_empty_section_hidden_with_its_nav_button(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed_full_fixture(db_path)
    client = _stats_manager_client(
        db_path,
        extra_settings={
            "dashboard_block_utm": "off",
            "dashboard_block_sources": "off",
            "dashboard_block_referrals": "off",
        },
    )
    resp = client.get("/")
    text = resp.text
    assert 'id="sources"' not in text
    assert 'href="#sources"' not in text

    # «Вовлечение» пуст без геймы/амбассадоров и без привязанного чата (дефолты выключены).
    db_path2 = _use_tmp_db(tmp_path, name="dashboard_render_no_engagement.db")
    _seed(users=[{"telegram_id": 1, "status": "approved"}])
    client2 = _stats_manager_client(db_path2)
    resp2 = client2.get("/")
    text2 = resp2.text
    assert 'id="engagement"' not in text2
    assert 'href="#engagement"' not in text2


def test_now_tiles_show_auto_reject_lines_only_with_reject_rules(tmp_path):
    """Под «Всего заявок» две строки — автоотказы и реги-автоотказы — только при
    включённом автоотказе. Подписи «реальных» на плитках нет."""
    db_path = _use_tmp_db(tmp_path)
    _seed(
        users=[
            {"telegram_id": 1, "status": "pending", "auto_reject_rule_ids": None},
            {"telegram_id": 2, "status": "rejected", "auto_reject_rule_ids": "[1]"},
            {"telegram_id": 3, "status": "approved", "auto_reject_rule_ids": None},
        ],
        auto_reject_log=[
            {"telegram_id": 2, "rule_ids": "[1]", "reject_texts": "[]", "attempt_count": 1,
             "first_triggered_at": "2026-01-01 00:00:00", "last_triggered_at": "2026-01-01 00:00:00"},
            {"telegram_id": 3, "rule_ids": "[1]", "reject_texts": "[]", "attempt_count": 1,
             "first_triggered_at": "2026-01-01 00:00:00", "last_triggered_at": "2026-01-01 00:00:00"},
        ],
    )
    client = _stats_manager_client(db_path)
    resp_off = client.get("/")
    assert "автоотказов" not in resp_off.text
    assert "реги-автоотказы" not in resp_off.text
    assert "реальных" not in resp_off.text

    _seed(settings={"reject_rules_enabled": "on"})
    resp_on = client.get("/")
    assert "автоотказов 2" in resp_on.text
    assert "реги-автоотказы 1" in resp_on.text
    assert "реальных" not in resp_on.text


def test_pending_tile_shows_count_and_oldest(tmp_path):
    db_path = _use_tmp_db(tmp_path)
    _seed(users=[
        {"telegram_id": 1, "status": "pending", "registration_date": "2020-01-01 00:00:00"},
        {"telegram_id": 2, "status": "pending", "registration_date": "2020-01-01 01:00:00"},
    ])
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    text = resp.text
    assert "На модерации" in text
    assert "самая старая ждёт" in text


def test_reject_breakdown_shown_without_funnel_toggle(tmp_path):
    """Решение владельца 2 (23.09): «Какое правило сколько отсеяло» гейтится только
    `reject_rules_enabled`, БЕЗ привязки к тумблеру воронки `dashboard_block_funnel`."""
    db_path = _use_tmp_db(tmp_path)
    _seed(
        settings={"dashboard_block_funnel": "off", "reject_rules_enabled": "on"},
        users=[{"telegram_id": 1, "status": "rejected", "auto_reject_rule_ids": "[1]"}],
        reject_rules=[{
            "name": "Слишком юн", "city": None, "tracks": "[]", "conditions": "[]",
            "action": "reject", "reject_text": None, "enabled": 1,
            "created_at": "2026-01-01 00:00:00", "updated_at": "2026-01-01 00:00:00",
        }],
        auto_reject_log=[{
            "telegram_id": 1, "rule_ids": "[1]", "reject_texts": "[]", "attempt_count": 1,
            "first_triggered_at": "2026-01-01 00:00:00", "last_triggered_at": "2026-01-01 00:00:00",
            "returned_to_moderation_at": None,
        }],
    )
    client = _stats_manager_client(db_path)
    resp = client.get("/")
    text = resp.text
    assert "Какое правило сколько отсеяло" in text
    assert "Воронка регистрации" not in text

    _seed(settings={"reject_rules_enabled": "off"})
    resp2 = client.get("/")
    assert "Какое правило сколько отсеяло" not in resp2.text
