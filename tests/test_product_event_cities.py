"""Only an authorized, enabled event scope may contribute to /product."""
from __future__ import annotations

import sqlite3

import pytest

from dashboard.product import ProductDenied, open_product
from dashboard.product_menu import _clean_query
from tests import test_dashboard_render as tdr
from tests.test_product_access import PERIOD, _client
from tests.test_product_scope import insert


def _open(conn, city=None, role=None):
    conn.row_factory = sqlite3.Row
    return open_product(
        conn, telegram_id=tdr.STATS_MANAGER_ID, admin_ids=(), role=role,
        city=city, season=None, **PERIOD,
    )


def _events(conn, city, count=6, *, season="Форум'26", role="participant", prefix="evt"):
    for n in range(count):
        insert(
            conn, event_id=f"{prefix}-{n}", actor_alias=f"{prefix}{n}".ljust(64, "a"),
            role_code=role, channel="telegram", entry_type="command", outcome="stepped",
            occurred_at="2026-01-03T08:00:00Z", received_at="2026-01-03T08:00:00Z",
            city=city, season=season, event_code="default" if n % 2 else None,
        )
    conn.commit()


def test_product_enabled_custom_city_scoped_links_and_foreign_city_denied(tmp_path, monkeypatch):
    cities = [
        ("spb", "Санкт-Петербург", 1, 0), ("river_12", "Город на реке", 1, 1),
        ("closed", "Скрытая площадка", 0, 2),
    ]
    client, path = _client(tmp_path, monkeypatch, city="river_12", cities=cities)
    with sqlite3.connect(path) as c:
        _events(c, "river_12")
        page = _open(c)
        assert page.scope_cities == ("river_12",)
        assert page.raw.base == 6
        assert page.cities[0]["label"] == "Город на реке"
        assert _clean_query(page.query, page.scope.cities)["city"] == "river_12"
        assert "city" not in _clean_query({"city": "spb"}, page.scope.cities)
        for bad in ("spb", "closed", "invented", "x' OR 1=1", "<svg>"):
            with pytest.raises(ProductDenied):
                _open(c, bad)
    r = client.get("/product", params={**PERIOD, "city": "river_12"})
    assert r.status_code == 200 and "city=river_12" in r.text
    assert "Скрытая площадка" not in r.text and "city=spb" not in r.text


def test_product_single_site_without_city_question_counts_only_own_event(tmp_path, monkeypatch):
    client, path = _client(
        tmp_path, monkeypatch, role="stats_manager", city=None,
        cities=[("conf", "Конференция", 1, 0)], settings={"event_city_enabled": "off"},
    )
    with sqlite3.connect(path) as c:
        _events(c, None)
        _events(c, "conf", 2, prefix="local")
        _events(c, None, season="Раньше", prefix="past")
        _events(c, None, role="organizer", prefix="team")
        page = _open(c)
        assert page.scope.include_unassigned
        assert page.scope_cities == ("conf",)
        assert page.raw.base == 8
        assert page.scope_role == "participant"
        assert "Раньше" in page.seasons and "Чужой26" not in page.seasons
        assert _open(c, role="organizer").scope_role == "participant"
        with pytest.raises(ProductDenied):
            _open(c, "spb")
        c.execute("UPDATE bot_settings SET value='on' WHERE key='event_city_enabled'")
        assert _open(c).raw.base == 2
    assert client.get("/product", params=PERIOD).status_code == 200


@pytest.mark.parametrize("bound,extra", [(True, False), (False, True)])
def test_product_cityless_rows_never_leak_to_local_staff_or_multi_city(tmp_path, monkeypatch, bound, extra):
    cities = [("conf", "Конференция", 1, 0)]
    if extra:
        cities.append(("closed", "Прошлая площадка", 0, 1))
    _, path = _client(
        tmp_path, monkeypatch, role="city_lead" if bound else "stats_manager",
        city="conf" if bound else None, cities=cities, settings={"event_city_enabled": "off"},
    )
    with sqlite3.connect(path) as c:
        _events(c, None)
        _events(c, "conf", prefix="local")
        page = _open(c)
        assert not page.scope.include_unassigned
        assert page.raw.base == 6
        c.execute("UPDATE cities SET enabled=0")
        with pytest.raises(ProductDenied):
            _open(c)
