"""Карточка заявок на главной странице: сумма, скоуп и доступ."""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing

import pytest

from dashboard import db as dash_db
from dashboard.queries import Scope, kpi_row
from dashboard.timeutil import msk_now
from tests import test_dashboard_event_pages as event_pages
from tests import test_dashboard_render as render

CITY = "Москва и городской кампус"
PII = "Имя-Делегата-Только-В-Базе"
UNKNOWN = "unknown_status_from_storage"
CARD = re.compile(r'<div class="kpi primary kpi-total">\s*(<details>.*?</details>)', re.S)


def _update(path, sql, params=()):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(sql, params)


def _card(response):
    assert response.status_code == 200
    match = CARD.search(response.text)
    assert match
    card = match.group(1)
    assert card.startswith("<details>\n")
    assert re.match(r"<details>\s*<summary>", card)
    assert "Всего заявок" in card and "По статусам" in card
    assert "<script" not in card and "<form" not in card and "href=" not in card
    return card


def _assert_counts(card, total, expected):
    assert f'<span class="num">{total}</span>' in card
    rows = {label: int(count) for label, count in re.findall(
        r"<dt>([^<]+)</dt>\s*<dd>(\d+)</dd>", card,
    )}
    assert rows == expected
    assert sum(rows.values()) == total


def _user(telegram_id, status, **changes):
    return {
        "telegram_id": telegram_id,
        "full_name": PII,
        "season": "YL27",
        "event_city": "msk",
        "registration_date": "2026-10-10 10:00:00",
        "status": status,
        **changes,
    }


@pytest.fixture
def dashboard_data(tmp_path):
    path = render._use_tmp_db(tmp_path)
    render._seed(
        cities=[("msk", CITY, 1, 0), ("spb", "Санкт-Петербург", 1, 1)],
        settings={
            "event_city_enabled": "on",
            "event_name": "Юлид",
            "event_season": "YL27",
            "reject_rules_enabled": "on",
        },
        users=[
            _user(1, "pending"),
            _user(2, "pending", onsite_kind="walkin"),
            _user(3, "approved", onsite_kind="walkin", registration_date="2026-09-10 10:00:00"),
            _user(4, "rejected"),
            _user(5, "waitlist"),
            _user(6, UNKNOWN),
            _user(7, None, event_city=None, season=None, registration_date=None),
            _user(8, "approved", event_city="spb"),
            _user(9, "rejected", season="YL26"),
        ],
        reg_events=[
            (1, "start", "msk", "YL27", "2026-10-01 09:00:00"),
            (2, "start", "msk", "YL27", "2026-10-01 09:00:00"),
            (1, "form_completed", "msk", "YL27", "2026-10-01 10:00:00"),
        ],
        auto_reject_log=[{
            "telegram_id": 4,
            "rule_ids": "[]",
            "reject_texts": "[]",
            "attempt_count": 1,
            "first_triggered_at": "2026-10-10 10:00:00",
            "last_triggered_at": "2026-10-10 10:00:00",
        }],
    )
    return path


def test_totals_match_all_statuses_without_funnel_period_or_who_filter(dashboard_data):
    client = render._stats_manager_client(dashboard_data)
    response = client.get("/", params={"city": "msk", "who": "approved"})
    card = _card(response)
    _assert_counts(card, 7, {
        "На модерации": 1,
        "Ждут у стойки": 1,
        "Одобрены": 1,
        "Отклонены": 1,
        "Лист ожидания": 1,
        "Другие статусы": 2,
    })
    assert CITY in card and "YL27" in card
    assert "без указанного сезона" in card
    assert "Санкт-Петербург" not in card
    assert PII not in response.text and UNKNOWN not in card
    assert "конверсия старт → заявка 50.0%" in response.text
    assert "до начала отслеживания" in card
    assert "автоотказов 1" in card and "реги-автоотказы 6" in card

    all_cities = _card(client.get("/"))
    assert "Все города" in all_cities and '<span class="num">8</span>' in all_cities

    day = msk_now().date().isoformat()
    _update(
        dashboard_data,
        "INSERT INTO reserve_invites (telegram_id, day, city, invited_at) VALUES (?, ?, ?, ?)",
        (4, day, "msk", day + " 10:00:00"),
    )
    invited = client.get("/", params={"city": "msk", "who": "approved"})
    assert _card(invited) == card
    assert "Приглашение из резерва" in card


def test_bound_city_and_season_then_configuration_and_access_change(dashboard_data, monkeypatch):
    monkeypatch.setattr("dashboard.main.notify_access_request", lambda *args, **kwargs: None)
    client = render._stats_manager_client(dashboard_data, city="msk")
    card = _card(client.get("/", params={"city": "spb", "season": "YL26"}))
    _assert_counts(card, 1, {"На модерации": 0, "Одобрены": 0, "Отклонены": 1})
    assert CITY in card and "YL26" in card and "Санкт-Петербург" not in card

    current = _card(client.get("/", params={"season": "YL27"}))
    assert '<span class="num">6</span>' in current
    assert "также входят заявки без указанного сезона" not in current

    render._seed(settings={
        "dashboard_block_funnel__city__msk": "off",
        "reject_rules_enabled__city__msk": "off",
    })
    _update(dashboard_data, "UPDATE users SET status = ? WHERE telegram_id = ?", ("approved", 4))
    updated = _card(client.get("/", params={"season": "YL26"}))
    assert "Воронка" not in updated and "резерва" not in updated and "автоотказов" not in updated
    _assert_counts(updated, 1, {"На модерации": 0, "Одобрены": 0, "Отклонены": 1})
    current = _card(client.get("/", params={"season": "YL27"}))
    assert re.search(r"<dt>Одобрены</dt>\s*<dd>2</dd>", current)
    assert '<span class="num">6</span>' in current

    render._seed(settings={"role_caps_reg_manager": "moderate_reg"})
    forbidden = client.get("/")
    assert forbidden.status_code == 403
    assert "kpi-total" not in forbidden.text


def test_empty_city_season_and_missing_session(dashboard_data):
    client = render._client(render._cfg(dashboard_data))
    anonymous = client.get("/", follow_redirects=False)
    assert anonymous.status_code == 302 and "kpi-total" not in anonymous.text
    render._login_as(client, render.ADMIN_ID)
    card = _card(client.get("/", params={"city": "spb", "season": "YL26"}))
    _assert_counts(card, 0, {})
    assert "Санкт-Петербург" in card and "YL26" in card
    assert "В этом срезе пока нет заявок" in card


def test_totals_in_selected_event_on_comparison_host(tmp_path, monkeypatch):
    cfg, first, _ = event_pages._two(tmp_path)
    _update(first, "INSERT INTO users (telegram_id, status) VALUES (?, ?)", (1, "pending"))
    client = event_pages._client(cfg)
    forbidden = client.get("/", params={"event": "a"})
    assert forbidden.status_code == 403 and "kpi-total" not in forbidden.text

    headers = event_pages._auth(monkeypatch)
    card = _card(client.get("/", params={"event": "a"}, headers=headers))
    _assert_counts(card, 1, {"На модерации": 1, "Одобрены": 0, "Отклонены": 0})
    empty = _card(client.get("/", params={"event": "b"}, headers=headers))
    _assert_counts(empty, 0, {})


def test_totals_without_onsite_kind_in_older_database(tmp_path):
    path = render._use_tmp_db(tmp_path)
    render._seed(users=[{"telegram_id": 1, "status": "pending"}])
    _update(path, "ALTER TABLE users DROP COLUMN onsite_kind")
    with dash_db.read_conn(path) as conn:
        kpi = kpi_row(conn, Scope(), include_statuses=True)
    assert kpi["total"] == kpi["pending"] == 1
    assert kpi["pending_walkin"] == 0
    assert kpi["statuses"] == {"pending": 1}
