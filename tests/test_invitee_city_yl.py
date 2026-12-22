import asyncio
import sqlite3
from unittest.mock import AsyncMock

import pytest

from config import config
from database import db
from domain import cities
from handlers import user_actions
from miniapp.deps import Principal
from miniapp.routers import coins
from services.amb import amb_progress
from tests._dbtpl import fast_init_db
from tests.test_amb_tiers_screens_su5 import FakeBot, FakeMessage, _patch_gates


VIEWER, INVITEE = 501, 502
NAME = "FixtureInvitee"
PRIVACY = "amb_hide_invitee_names"
COUNTS = "Всего по твоей ссылке: 1\nНа рассмотрении: 1\nПрошли отбор: 0"


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "invitee_city.db"))
    fast_init_db()
    original = cities.all_cities()
    cities.set_cities_for_test([{"code": code} for code in ("msk", "spb")])
    try:
        yield
    finally:
        cities.set_cities_for_test(original)


def seed(city, *, invite=True):
    asyncio.run(db.add_user({"telegram_id": VIEWER, "event_city": city, "registration_date": "2026-01-01"}))
    asyncio.run(db.set_user_status(VIEWER, "approved"))
    if invite:
        asyncio.run(db.add_user({
            "telegram_id": INVITEE, "referrer_id": VIEWER, "full_name": NAME,
            "event_city": "msk" if city == "spb" else "spb", "registration_date": "2026-01-01",
        }))
        asyncio.run(db.set_user_status(INVITEE, "pending"))


def telegram_list():
    msg = FakeMessage(VIEWER)
    asyncio.run(user_actions.my_referrals(msg, FakeBot()))
    text, = msg.answers_sent
    return text


@pytest.mark.parametrize("module,city,common,spb,hidden", [
    ("on", "spb", "off", "on", True),
    ("on", "spb", "on", "off", False),
    ("on", "msk", "off", "on", False),
    ("on", "spb", "on", "", True),
    ("on", None, "off", "on", False),
    ("off", "spb", "on", "off", True),
    ("on", "spb", "off", "invalid", True),
])
def test_viewer_privacy_matches_coin_history(module, city, common, spb, hidden):
    seed(city)
    asyncio.run(db.set_setting("event_city_enabled", module))
    asyncio.run(db.set_setting(PRIVACY, common))
    asyncio.run(db.set_setting(cities.per_city_key(PRIVACY, "spb"), spb))
    asyncio.run(db.add_coins(VIEWER, 5, reason=NAME, source="referral"))
    reason, = [item["reason"] for item in asyncio.run(coins.history(
        p=Principal(telegram_id=VIEWER, via="initdata", caps=frozenset(), city=None)
    ))["items"]]
    assert reason == ("Приглашённый №1" if hidden else NAME)
    text = telegram_list()
    if hidden:
        assert text == COUNTS
    else:
        assert f"• {NAME}" in text


def test_empty_list_keeps_invite_link():
    seed("spb", invite=False)
    asyncio.run(db.set_setting("event_city_enabled", "on"))
    asyncio.run(db.set_setting(cities.per_city_key(PRIVACY, "spb"), "on"))
    assert f"?start=amb_{VIEWER}" in telegram_list()


@pytest.mark.parametrize("failure", ["viewer_read", "viewer_gone", "setting_read"])
def test_read_failure_returns_only_counts(monkeypatch, failure):
    seed("spb")
    _patch_gates(monkeypatch)  # неисправность после проверки допуска к экрану
    broken = AsyncMock(side_effect=sqlite3.OperationalError("read failed"))
    if failure == "setting_read":
        monkeypatch.setattr(amb_progress, "get_setting_typed_for_city", broken)
    else:
        monkeypatch.setattr(user_actions, "get_user",
                            AsyncMock(return_value=None) if failure == "viewer_gone" else broken)
    assert telegram_list() == COUNTS
