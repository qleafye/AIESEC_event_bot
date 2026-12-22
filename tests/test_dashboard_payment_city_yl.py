import asyncio
import re

import pytest

from dashboard.db import read_conn
from dashboard.queries import Scope, breakdown, funnel
from database.db import delete_setting
from domain.cities import get_setting_typed_for_city
from tests import test_dashboard_render as render


SEASON = "YouLead27"
TRACKING_START = "2026-10-02 09:00:00"
PAID_LABEL = "Оплатили"
TARIFF_TITLE = '<h3 class="cut-title">Тариф</h3>'


def _user(uid, city, status, payment_status, tariff, **fields):
    return {
        "telegram_id": uid,
        "event_city": city,
        "season": SEASON,
        "status": status,
        "payment_status": payment_status,
        "payment_option": tariff,
        "registration_date": TRACKING_START,
        **fields,
    }


@pytest.fixture
def payment_db(tmp_path, monkeypatch):
    monkeypatch.setenv("EVENT_CITY_DEFAULT", "msk")
    path = render._use_tmp_db(tmp_path)
    render._seed(
        cities=[("msk", "Москва", 1, 0), ("spb", "Санкт-Петербург", 1, 1),
                ("tyumen", "Тюмень", 1, 2)],
        settings={"event_city_enabled": "on", "event_season": SEASON},
        users=[
            _user(1, "spb", "approved", "paid", "Пакет СПб", paid_at=TRACKING_START),
            _user(2, "spb", "pending", "paid", "Пакет СПб"),
            _user(3, "spb", "approved", "receipt_sent", "Чек СПб",
                  receipt_file_id="receipt-spb"),
            _user(4, "spb", "approved", "not_paid", "Долг СПб"),
            _user(5, "spb", "approved", "paid", "Архив СПб",
                  registration_date="2026-10-01 09:00:00", paid_at=TRACKING_START),
            _user(6, "spb", "approved", "paid", "Чужой сезон", season="YouLead26"),
            _user(7, "tyumen", "approved", "paid", "Пакет Тюмень", paid_at=TRACKING_START),
            _user(8, "tyumen", "approved", "overdue", "Долг Тюмень"),
            _user(9, "tyumen", "pending", "receipt_sent", "Чек Тюмень",
                  receipt_file_id="receipt-tyumen"),
        ],
        reg_events=[
            (99, "start", "msk", SEASON, TRACKING_START),
            (1, "start", "spb", SEASON, "2026-10-04 09:00:00"),
            (3, "start", "spb", SEASON, "2026-10-04 09:00:00"),
            (4, "start", "spb", SEASON, "2026-10-04 09:00:00"),
            (7, "start", "tyumen", SEASON, "2026-10-05 09:00:00"),
            (8, "start", "tyumen", SEASON, "2026-10-05 09:00:00"),
        ],
    )
    return path


def _page(client, city=None, **params):
    if city is not None:
        params["city"] = city
    response = client.get("/", params=params)
    assert response.status_code == 200
    return response.text


def _assert_paid_step(html, count, percent):
    assert re.search(
        rf'<div class="n">{count}</div>\s*<div class="l">{PAID_LABEL}</div>\s*'
        rf'<div class="pct">{percent}% от зашедших</div>',
        html,
    )
    assert "с 02.10 — по событиям бота" in html


def _assert_hidden(html):
    assert f'<div class="l">{PAID_LABEL}</div>' not in html
    assert TARIFF_TITLE not in html


@pytest.mark.parametrize(("event_type", "common", "city", "other_city"), [
    ("conference", "on", "spb", "tyumen"),
    ("forum", "off", "tyumen", "spb"),
])
def test_city_override_via_queries_and_html(payment_db, event_type, common, city, other_city):
    local = "off" if common == "on" else "on"
    city_key = f"payment_enabled__city__{city}"
    render._seed(settings={"event_type": event_type, "payment_enabled": common, city_key: local})
    assert asyncio.run(get_setting_typed_for_city("payment_enabled", city)) == local
    assert asyncio.run(get_setting_typed_for_city("payment_enabled", other_city)) == common

    enabled_city = other_city if common == "on" else city
    disabled_city = city if common == "on" else other_city
    with read_conn(payment_db) as conn:
        stages = dict(funnel(conn, Scope(city=enabled_city)))
        assert stages == {
            "Зашли": 2, "Начали анкету": 0, "Дошли до конца": 0,
            "На модерации": 1, "Одобрено": 2, PAID_LABEL: 1,
        }
        assert dict(breakdown(conn, "payment_option", scope=Scope(city=enabled_city))) == {
            "Пакет Тюмень": 1, "Долг Тюмень": 1, "Чек Тюмень": 1,
        }
        assert PAID_LABEL not in dict(funnel(conn, Scope(city=disabled_city)))
        assert breakdown(conn, "payment_option", scope=Scope(city=disabled_city)) == []

    with render._client(render._cfg(payment_db)) as admin:
        render._login_as(admin, render.ADMIN_ID)
        enabled = _page(admin, enabled_city)
        _assert_paid_step(enabled, 1, 50)
        assert TARIFF_TITLE in enabled
        assert all(tariff in enabled for tariff in ("Пакет Тюмень", "Долг Тюмень", "Чек Тюмень"))
        assert "Пакет СПб" not in enabled
        _assert_hidden(_page(admin, disabled_city))

        approved = _page(admin, enabled_city, who="approved")
        _assert_paid_step(approved, 1, 50)
        assert "Долг Тюмень" in approved
        assert "Чек Тюмень" not in approved

        overall = _page(admin)
        if common == "on":
            _assert_paid_step(overall, 3, 50)
            assert TARIFF_TITLE in overall
            assert all(tariff in overall for tariff in ("Пакет Тюмень", "Пакет СПб", "Архив СПб"))
            assert "Чужой сезон" not in overall
        else:
            _assert_hidden(overall)

        # Удаление городского ключа видно в том же сеансе. Пустая строка тоже наследует.
        asyncio.run(delete_setting(city_key))
        assert asyncio.run(get_setting_typed_for_city("payment_enabled", city)) == common
        inherited = _page(admin, city)
        if common == "on":
            _assert_paid_step(inherited, 2, 67)
            assert TARIFF_TITLE in inherited
            assert "Архив СПб" in inherited
        else:
            _assert_hidden(inherited)
        render._seed(settings={city_key: ""})
        empty = _page(admin, city)
        assert (TARIFF_TITLE in empty) == (common == "on")
        assert (f'<div class="l">{PAID_LABEL}</div>' in empty) == (common == "on")


def test_bound_city_and_city_module_off(payment_db):
    render._seed(settings={
        "event_type": "forum", "payment_enabled": "off", "payment_enabled__city__tyumen": "on",
    })
    with render._stats_manager_client(payment_db, city="tyumen") as manager:
        forged_city = _page(manager, "spb")
        _assert_paid_step(forged_city, 1, 50)
        assert "Пакет Тюмень" in forged_city
        assert "Пакет СПб" not in forged_city
        _assert_paid_step(_page(manager, "*"), 1, 50)

        render._seed(settings={"event_city_enabled": "off"})
        assert asyncio.run(get_setting_typed_for_city("payment_enabled", "tyumen")) == "off"
        _assert_hidden(_page(manager, "spb"))

        render._seed(settings={"payment_enabled": "on", "payment_enabled__city__tyumen": "off"})
        assert asyncio.run(get_setting_typed_for_city("payment_enabled", "tyumen")) == "on"
        page = _page(manager, "spb")
        _assert_paid_step(page, 1, 50)
        assert "Пакет Тюмень" in page
        assert "Пакет СПб" not in page
