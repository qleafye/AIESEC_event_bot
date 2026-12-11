"""Проверка городских подписей на тех же HTTP-маршрутах, что открывает Mini App."""
import asyncio
import sqlite3

import pytest

from database import db, shop_db
from tests.test_miniapp_routes import (
    ADMIN_ID, BOUND_MANAGER_ID, DELEGATE_ID, UNREGISTERED_ID,
    _cfg, _client, _hdr, _seed, _set, _standard_seed, _use_tmp_db,
)
from tests.test_miniapp_settings_city_inherit_base_d006 import _select


@pytest.fixture
def app(tmp_path):
    path = _use_tmp_db(tmp_path, "city_copy.db")
    _standard_seed()
    _set("event_city_enabled", "on")
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE users SET event_city='spb' WHERE telegram_id=?", (DELEGATE_ID,))
    return _client(_cfg(path))


def set_copy(key, common, local):
    _seed(settings={key: common, key + "__city__spb": local})


def test_anonymous_shell_and_signed_in_applications(app):
    set_copy("miniapp_applications_approve_button", "COMMON-APPROVE", "LOCAL-APPROVE")
    shell = app.get("/app")
    assert "COMMON-APPROVE" in shell.text and "LOCAL-APPROVE" not in shell.text
    for uid, expected in ((BOUND_MANAGER_ID, "LOCAL-APPROVE"), (ADMIN_ID, "COMMON-APPROVE")):
        me = app.get("/app/api/me", headers=_hdr(uid))
        assert me.json()["applications_texts"]["approve_button"] == expected
    _set("event_city_enabled", "off")
    assert app.get("/app/api/me", headers=_hdr(BOUND_MANAGER_ID)).json()["applications_texts"][
        "approve_button"
    ] == "COMMON-APPROVE"


def test_shell_texts_draft_and_cityless_onboarding(app):
    from tests.test_miniapp_form import _seed_draft

    set_copy("miniapp_onboarding_cta", "COMMON-CTA", "LOCAL-CTA")
    set_copy("miniapp_submit_approved_text", "COMMON-SUBMITTED", "LOCAL-SUBMITTED")
    assert app.get("/app/api/me", headers=_hdr(UNREGISTERED_ID)).json()["onboarding_cta"] == "COMMON-CTA"
    _seed_draft(UNREGISTERED_ID, event_city="spb", source="miniapp")
    body = app.get("/app/api/me", headers=_hdr(UNREGISTERED_ID)).json()
    assert body["onboarding_cta"] == "LOCAL-CTA"
    body = app.get("/app/api/me", headers=_hdr(DELEGATE_ID)).json()
    assert body["screen_texts"]["submit_approved"] == "LOCAL-SUBMITTED"
    _set("miniapp_submit_approved_text__city__spb", "")
    assert app.get("/app/api/me", headers=_hdr(DELEGATE_ID)).json()["screen_texts"][
        "submit_approved"
    ] == "COMMON-SUBMITTED"


def test_form_city_pick_updates_shared_screen_copy(app):
    set_copy("miniapp_network_error_text", "COMMON-ERROR", "LOCAL-ERROR")
    set_copy("miniapp_onboarding_cta", "COMMON-CTA", "LOCAL-CTA")
    headers = _hdr(UNREGISTERED_ID)
    initial = app.get("/app/api/reg/draft", headers=headers).json()
    assert initial["screen_texts"]["network_error"] == "COMMON-ERROR"
    saved = app.patch("/app/api/reg/draft", headers=headers, json={
        "version": initial["version"], "event_city": "spb",
    })
    assert saved.status_code == 200
    assert saved.json()["screen_texts"]["network_error"] == "LOCAL-ERROR"
    assert saved.json()["onboarding_texts"]["onboarding_cta"] == "LOCAL-CTA"


def test_dual_role_screen_texts_use_each_roles_city(app):
    set_copy("miniapp_retry_button", "DELEGATE-RETRY", "MANAGER-RETRY")
    profile = app.get("/app/api/me", headers=_hdr(BOUND_MANAGER_ID)).json()
    assert profile["screen_texts"]["retry"] == "MANAGER-RETRY"
    assert profile["delegate_screen_texts"]["retry"] == "DELEGATE-RETRY"

    _seed(users=[(BOUND_MANAGER_ID, "approved")])
    asyncio.run(db.update_user_answers(
        BOUND_MANAGER_ID, {"event_city": "msk"}, allowed_columns=["event_city"],
    ))
    profile = app.get("/app/api/me", headers=_hdr(BOUND_MANAGER_ID)).json()
    assert profile["screen_texts"]["retry"] == "DELEGATE-RETRY"
    assert profile["manager_screen_texts"]["retry"] == "MANAGER-RETRY"


def test_settings_copy_changes_with_header(app):
    key = "miniapp_settings_search_placeholder_text"
    set_copy(key, "COMMON-SEARCH", "LOCAL-SEARCH")
    set_copy("miniapp_retry_button", "COMMON-RETRY", "LOCAL-RETRY")
    set_copy("miniapp_network_error_text", "COMMON-ERROR", "LOCAL-ERROR")
    for code, scope in (("spb", "LOCAL"), ("*", "COMMON"), ("msk", "COMMON")):
        assert _select(app, code)["selected"] == code
        response = app.get("/app/api/admin/settings/all", headers=_hdr(ADMIN_ID))
        assert response.status_code == 200
        body = response.json()
        assert body["texts"][key] == scope + "-SEARCH"
        assert body["screen_texts"]["retry"] == scope + "-RETRY"
        assert body["screen_texts"]["network_error"] == scope + "-ERROR"


def test_shop_reserve_renders_city_template_and_replays_original_response(app):
    set_copy("miniapp_shop_balance_text", "common {balance}", "local {balance}")
    set_copy("miniapp_shop_reserved_text", "common {title} {code}", "local {title} {code}")
    asyncio.run(shop_db.set_open(True))
    asyncio.run(shop_db.set_reserve(True))
    item = asyncio.run(shop_db.add_item("Item", 10, 4, None))
    asyncio.run(db.add_coins(DELEGATE_ID, 20, reason="test", changed_by=1, source="manual"))
    hdr = _hdr(DELEGATE_ID)
    assert app.get("/app/api/shop", headers=hdr).json()["balance_text"] == "local 20"
    payload = {"item_id": item, "request_id": "keep-original-city", "price": 10}
    sale = app.post("/app/api/shop/reserve", json=payload, headers=hdr).json()
    assert sale["text"] == "local Item " + sale["reservation"]["code"]
    _set("event_city_enabled", "off")
    assert app.post("/app/api/shop/reserve", json=payload, headers=hdr).json() == sale


def test_upload_limits_follow_authenticated_actor(app):
    set_copy("miniapp_upload_failed_text", "COMMON {name}", "LOCAL {name}")
    assert app.get("/app/api/uploads/limits", headers=_hdr(DELEGATE_ID)).json()["upload_failed_text"] == "LOCAL {name}"
    _set("event_city_enabled", "off")
    assert app.get("/app/api/uploads/limits", headers=_hdr(DELEGATE_ID)).json()["upload_failed_text"] == "COMMON {name}"
