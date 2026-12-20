"""261220-vo9: городская ссылка, лимит чата и правка текста по формату."""
from __future__ import annotations

import asyncio
import time

from config import config
from database import db
from domain.access.assignments import load_access
from domain.cities import per_city_key, set_cities_for_test
from domain.regform import engine
from domain.settings.schema import SETTINGS_SCHEMA
from domain.settings.validation import validate_setting_value
from miniapp.routers.form import _TG_MESSAGE_LIMIT, _channel_chat_payload
from services.registration.channel import channel_cta
from services.registration.manager_preview import _prompt_key, draft, finish, scenario
from tests._dbtpl import fast_init_db

_UID = 640641
_LOCAL = "https://t.me/spbcareer"
_GENERAL = "https://t.me/globalwave"
_SHARED = "ОБЩИЙ ТЕКСТ"
_CITY = "ГОРОДСКОЙ ТЕКСТ"
_CITIES = [
    {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
    {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
]


def _run(coro):
    return asyncio.run(coro)


def _use_db(tmp_path, monkeypatch, name):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / name))
    monkeypatch.setattr(config, "ADMIN_IDS", [_UID])
    fast_init_db()


def _cities():
    import domain.cities as cities

    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    set_cities_for_test(_CITIES)
    cities._cities_loaded_at = time.monotonic()
    return cities, saved, loaded


def _restore_cities(cities, saved, loaded):
    set_cities_for_test(saved)
    cities._cities_loaded_at = loaded


def _pack(label, url=_LOCAL):
    visible = f"{label}\n{url}"
    return {
        "label": label,
        "url": url,
        "visible": visible,
        "reply_markup": {"inline_keyboard": [[{"text": label, "url": url}]]},
    }


def test_channel_help_points_at_the_city_switch():
    prompt = SETTINGS_SCHEMA["reg_channel_url"]["prompt"]
    assert "Канал после заявки" in prompt
    assert "Выключено" in prompt
    assert "общую ссылку" in prompt
    assert "кнопки нет" not in prompt
    assert "«-»" in prompt

    stored, err = validate_setting_value("reg_channel_url", "https://t.me/+secret")
    assert stored is None
    assert err
    assert "Канал после заявки" in err
    assert "Выключено" in err
    assert "убрать ссылку" not in err
    assert "общую" in err


def test_city_channel_local_clear_reset_and_explicit_off(tmp_path, monkeypatch):
    _use_db(tmp_path, monkeypatch, "quick64_channel.db")
    cities, saved, loaded = _cities()
    try:
        _run(_city_channel_case())
    finally:
        _restore_cities(cities, saved, loaded)


async def _city_channel_case():
    city_url = per_city_key("reg_channel_url", "spb")
    city_enabled = per_city_key("reg_channel_enabled", "spb")
    assert city_url and city_enabled

    await db.set_setting("event_city_enabled", "on")
    await db.set_setting("reg_channel_enabled", "on")
    await db.set_setting("reg_channel_url", _GENERAL)
    await db.set_setting("reg_channel_label", "Общий")

    stored, err = validate_setting_value(city_url, "t.me/spbcareer")
    assert (stored, err) == (_LOCAL, None)
    await db.set_setting(city_url, stored)
    assert (await channel_cta("spb"))["url"] == _LOCAL
    assert (await channel_cta("msk"))["url"] == _GENERAL

    cleared, clear_err = validate_setting_value(city_url, "нет")
    assert (cleared, clear_err) == ("", None)
    await db.set_setting(city_url, cleared)
    assert (await channel_cta("spb"))["url"] == _GENERAL

    await db.set_setting(city_url, _LOCAL)
    await db.delete_setting(city_url)
    assert await db.get_setting(city_url) is None
    assert (await channel_cta("spb"))["url"] == _GENERAL

    await db.set_setting(city_enabled, "off")
    assert await channel_cta("spb") is None
    assert (await channel_cta("msk"))["url"] == _GENERAL


def test_channel_link_keeps_short_text_and_drops_only_past_4096():
    label = "К" * 64
    channel = _pack(label, "https://t.me/" + ("a" * 32))
    extra = len("\n\n" + channel["visible"])
    assert len(label) == 64
    assert extra > 64

    fit = "а" * (_TG_MESSAGE_LIMIT - extra)
    sent, markup = _channel_chat_payload(fit, channel)
    assert sent == f"{fit}\n\n{channel['visible']}"
    assert len(sent) == _TG_MESSAGE_LIMIT
    assert channel["url"] in sent
    assert markup == channel["reply_markup"]

    over = fit + "б"
    sent, markup = _channel_chat_payload(over, channel)
    assert sent == over
    assert channel["url"] not in sent
    assert channel["visible"] not in sent
    assert len(sent) <= _TG_MESSAGE_LIMIT
    assert markup == channel["reply_markup"]

    short = "Заявка принята"
    sent, markup = _channel_chat_payload(short, channel)
    assert sent == f"{short}\n\n{channel['visible']}"
    assert markup == channel["reply_markup"]

    plain, no_markup = _channel_chat_payload(short, None)
    assert plain == short and no_markup is None


def test_prompt_edit_matches_the_format_before_and_after_publish(tmp_path, monkeypatch):
    _use_db(tmp_path, monkeypatch, "quick64_prompt.db")
    cities, saved, loaded = _cities()
    try:
        _run(_prompt_case())
    finally:
        _restore_cities(cities, saved, loaded)


async def _org(track):
    access = await load_access(_UID)
    steps = await scenario(access, "spb", track, "YL27")
    return next(item for item in steps if item["id"] == "activity_org")


async def _prompt_case():
    assert _prompt_key("activity_org", "full") == "reg_prompt_activity_org"
    assert _prompt_key("activity_org", "short") is None
    assert _prompt_key("activity_org", "party_overnight") is None

    await db.set_setting("event_city_enabled", "on")
    await db.set_setting("reg_q_activity_org", "on")
    await db.set_setting("reg_q_activity_org__short", "on")
    await db.set_setting("reg_prompt_activity_org", _SHARED)

    before = {track: await _org(track) for track in ("full", "short", "party")}
    assert before["full"]["base"] == "reg_prompt_activity_org"
    assert before["full"]["edit"] is True
    assert before["full"]["text"] == _SHARED
    assert before["short"]["base"] is None and before["short"]["edit"] is False
    assert before["party"]["base"] is None and before["party"]["edit"] is False
    assert before["short"]["text"] == _SHARED
    assert before["party"]["text"] == _SHARED
    assert await engine.prompt("activity_org", "full", "spb") == _SHARED
    assert await engine.prompt("activity_org", "short", "spb") == _SHARED
    assert await engine.prompt("activity_org", "party_overnight", "spb") == _SHARED

    access = await load_access(_UID)
    draft_id = await draft(
        _UID, "spb", "reg_prompt_activity_org", _CITY, access.version,
    )
    await finish(_UID, "spb", draft_id, access.version, True)
    city_key = per_city_key("reg_prompt_activity_org", "spb")
    assert await db.get_setting(city_key) == _CITY

    after = {track: await _org(track) for track in ("full", "short", "party")}
    assert after["full"]["edit"] is True
    assert after["full"]["text"] == _CITY
    assert after["short"]["base"] is None and after["short"]["edit"] is False
    assert after["party"]["base"] is None and after["party"]["edit"] is False
    assert after["short"]["text"] == _SHARED
    assert after["party"]["text"] == _SHARED
    assert await engine.prompt("activity_org", "full", "spb") == _CITY
    assert await engine.prompt("activity_org", "short", "spb") == _SHARED
    assert await engine.prompt("activity_org", "party_overnight", "spb") == _SHARED
    assert await db.get_setting("reg_prompt_activity_org") == _SHARED
