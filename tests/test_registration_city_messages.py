import asyncio

from config import config
from database import db
from domain import cities
from domain.regform import engine
from handlers.vk.vk_registration import _ask_track
from miniapp.routers.form import _pre_items
from services import regional_noshow_move
from tests._dbtpl import fast_init_db
from tests.test_miniapp_routes import DELEGATE_ID, _cfg, _client, _hdr, _standard_seed, _use_tmp_db


def test_registration_labels_on_delegate_surfaces(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "registration.db"))
    fast_init_db()
    sent = []

    async def send_vk(_user, text):
        sent.append(text)

    monkeypatch.setattr("handlers.vk.vk_registration.send_vk_message", send_vk)

    async def check(city, expected):
        labels = await engine.party_track_options(city)
        assert labels[0] == {"code": "full", "label": expected + " full"}
        [fork] = await _pre_items(["party_fork"], city_code=city)
        assert fork["options"] == labels
        await _ask_track(123, city)
        assert expected + " full" in sent[-1].splitlines()
        lookup = await engine._v2_texts_for("lookup", "university", city)
        assert lookup["hint_default"] == expected + " lookup"
        card = await engine._v2_texts_for("composite", "education_status", city)
        assert card["optional_badge_text"] == expected + " badge"
        accept, _ = await regional_noshow_move.offer_button_labels(city)
        assert accept == expected + " {target_city}"

    async def run():
        await db.set_setting("event_city_enabled", "on")
        initial = await engine._v2_texts_for("composite", "education_status", "spb")
        assert initial["optional_badge_text"] == ""
        for key, suffix in {
            "party_track_full_label_text": " full",
            "reg_lookup_hint_default_text": " lookup",
            "reg_form_optional_badge_text": " badge",
            "regional_noshow_accept_button_text": " {target_city}",
        }.items():
            await db.set_setting(key, "event" + suffix)
            await db.set_setting(cities.per_city_key(key, "spb"), "spb" + suffix)
            await db.set_setting(cities.per_city_key(key, "msk"), "")
        await check("spb", "spb")
        for city in ("msk", None, "*"):
            await check(city, "event")
        await db.set_setting("event_city_enabled", "off")
        await check("spb", "event")

    asyncio.run(run())


def test_draft_response_uses_registration_city_for_form_and_review_texts(tmp_path):
    db_path = _use_tmp_db(tmp_path, "city_form.db")
    _standard_seed()
    client = _client(_cfg(db_path))

    async def seed():
        await db.set_setting("event_city_enabled", "on")
        for key in ("reg_form_conflict_text", "reg_review_eyebrow_text"):
            await db.set_setting(key, "event")
            await db.set_setting(cities.per_city_key(key, "spb"), "spb")

    asyncio.run(seed())
    for city, expected in (("spb", "spb"), ("msk", "event")):
        asyncio.run(db.update_user_answers(DELEGATE_ID, {"event_city": city}, allowed_columns=["event_city"]))
        response = client.get("/app/api/reg/draft", headers=_hdr(DELEGATE_ID))
        assert response.status_code == 200
        draft = response.json()
        assert draft["conflict_text"] == expected
        assert draft["form_v2_texts"]["review_eyebrow"] == expected
