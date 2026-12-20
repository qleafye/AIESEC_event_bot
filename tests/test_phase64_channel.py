"""64-05: кнопка публичного Telegram-канала сразу после новой заявки.

Тумблер, подпись и ссылка — городские настройки. По умолчанию кнопки нет.
Правка и автоотказ канал не показывают. YouLead в продукте не зашит.
"""
from __future__ import annotations

import asyncio
import time

import httpx
import pytest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from config import config
from database import db
from domain.cities import per_city_key, set_cities_for_test
from domain.settings.ops import HTML_SETTINGS, REG_CHANNEL_KEYS
from domain.settings.schema import SETTINGS_SCHEMA
from domain.settings.validation import validate_setting_value
from handlers.settings.admin_settings import _APPS_FIELD_ORDER
from services.registration.channel import (
    DEFAULT_LABEL,
    channel_cta,
    public_channel_url,
)
from tests._dbtpl import fast_init_db
from tests._paths import REPO_ROOT
from tests.test_miniapp_form import (
    DELEGATE_ID,
    UNREGISTERED_ID,
    _hdr,
    _seed_draft,
    _set,
)
from tests.test_miniapp_routes import _cfg, _client, _standard_seed, _use_tmp_db

_URL = "https://t.me/futurewave_career"
_OTHER = "https://t.me/globalwave"


def _db(tmp_path, name="phase64_channel.db"):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()


def _run(coro):
    return asyncio.run(coro)


def _cities(rows):
    import domain.cities as cities

    saved = list(cities.CITIES)
    loaded = cities._cities_loaded_at
    set_cities_for_test(rows)
    cities._cities_loaded_at = time.monotonic()
    return cities, saved, loaded


def _restore_cities(cities, saved, loaded):
    set_cities_for_test(saved)
    cities._cities_loaded_at = loaded


# ── Ссылка: только публичный канал ──────────────────────────────────────────

@pytest.mark.parametrize("raw, stored", [
    (_URL, _URL),
    ("http://t.me/futurewave_career", _URL),
    ("https://telegram.me/futurewave_career/", _URL),
    ("t.me/futurewave_career", _URL),
    ("https://t.me/s/futurewave_career", _URL),
    ("@futurewave_career", _URL),
    ("HTTPS://T.ME/FutureWave", "https://t.me/FutureWave"),
    ("", ""),
    ("   ", ""),
    ("нет", ""),
    ("Нет", ""),
    ("без ссылки", ""),
])
def test_public_channel_url_accepts_public_names_and_clears(raw, stored):
    assert public_channel_url(raw) == stored


@pytest.mark.parametrize("raw", [
    "https://t.me/+AbCdEfGhIj",
    "https://t.me/joinchat/AbCdEfGhIj",
    "https://t.me/joinchat",
    "https://t.me/share",
    "https://t.me/c/123456789",
    "https://t.me/futurewave_career/123",
    "https://t.me/futurewave_career?start=1",
    "https://example.com/futurewave_career",
    "javascript:alert(1)",
    "@ab",
    "https://t.me/ab",
    "not a link",
])
def test_public_channel_url_rejects_invites_and_other_sites(raw):
    assert public_channel_url(raw) is None


def test_validate_setting_stores_canonical_url_and_caps_label():
    assert validate_setting_value("reg_channel_url", "t.me/s/futurewave_career/") == (_URL, None)
    assert validate_setting_value("reg_channel_url", "нет") == ("", None)
    stored, err = validate_setting_value("reg_channel_url", "https://t.me/+secret")
    assert stored is None and err and "futurewave_career" in err
    assert validate_setting_value("reg_channel_enabled", "Включено") == ("on", None)
    assert validate_setting_value("reg_channel_enabled", "off") == ("off", None)
    assert validate_setting_value("reg_channel_label", "  Карьера  ") == ("Карьера", None)
    assert validate_setting_value("reg_channel_label", "") == ("", None)
    assert validate_setting_value("reg_channel_label", "я" * 64)[0] == "я" * 64
    rejected, label_err = validate_setting_value("reg_channel_label", "я" * 65)
    assert rejected is None and "64" in label_err


def test_schema_defaults_are_off_empty_and_on_the_apps_screen():
    enabled = SETTINGS_SCHEMA["reg_channel_enabled"]
    label = SETTINGS_SCHEMA["reg_channel_label"]
    url = SETTINGS_SCHEMA["reg_channel_url"]
    assert enabled["default"] == "off" and enabled["group"] == "apps" and enabled["per_city"] is True
    assert label["default"] == DEFAULT_LABEL and label["group"] == "apps"
    assert url["default"] == "" and url["format"] == "tg_public_channel" and url["group"] == "apps"
    assert REG_CHANNEL_KEYS == ("reg_channel_enabled", "reg_channel_label", "reg_channel_url")
    for key in REG_CHANNEL_KEYS:
        assert key in _APPS_FIELD_ORDER
        assert key not in HTML_SETTINGS
        blob = f"{SETTINGS_SCHEMA[key].get('prompt', '')} {SETTINGS_SCHEMA[key].get('default', '')}"
        assert "YouLead" not in blob
    complete = _APPS_FIELD_ORDER.index("reg_complete_text")
    assert _APPS_FIELD_ORDER[complete + 1:complete + 4] == list(REG_CHANNEL_KEYS)


# ── Чтение настроек ─────────────────────────────────────────────────────────

def test_channel_cta_is_off_until_enabled_with_a_public_url(tmp_path):
    _db(tmp_path)

    assert _run(channel_cta(None)) is None

    _run(db.set_setting("reg_channel_enabled", "on"))
    assert _run(channel_cta("msk")) is None

    _run(db.set_setting("reg_channel_url", "https://evil.example/phish"))
    assert _run(channel_cta("msk")) is None

    _run(db.set_setting("reg_channel_url", _URL))
    _run(db.set_setting("reg_channel_label", "   "))
    cta = _run(channel_cta("msk"))
    assert cta["label"] == DEFAULT_LABEL
    assert cta["url"] == _URL
    assert cta["visible"] == f"{DEFAULT_LABEL}\n{_URL}"
    assert cta["reply_markup"] == {"inline_keyboard": [[{"text": DEFAULT_LABEL, "url": _URL}]]}


def test_channel_cta_uses_the_city_override(tmp_path):
    _db(tmp_path, "phase64_channel_city.db")
    cities, saved, loaded = _cities([
        {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
        {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
    ])
    try:
        _run(db.set_setting("event_city_enabled", "on"))
        _run(db.set_setting("reg_channel_enabled", "on"))
        _run(db.set_setting("reg_channel_url", _OTHER))
        _run(db.set_setting("reg_channel_label", "Общий"))
        _run(db.set_setting(per_city_key("reg_channel_url", "spb"), _URL))
        _run(db.set_setting(per_city_key("reg_channel_label", "spb"), "Карьера"))

        common = _run(channel_cta("msk"))
        city = _run(channel_cta("spb"))
        assert common["url"] == _OTHER and common["label"] == "Общий"
        assert city["url"] == _URL and city["label"] == "Карьера"

        _run(db.set_setting(per_city_key("reg_channel_enabled", "spb"), "off"))
        assert _run(channel_cta("spb")) is None
        assert _run(channel_cta("msk"))["url"] == _OTHER
    finally:
        _restore_cities(cities, saved, loaded)


# ── Чат Telegram: меню остаётся, ссылка — следующим сообщением ─────────────

class _Msg:
    def __init__(self, uid=640501):
        self.from_user = type("U", (), {"id": uid, "username": "u"})()
        self.chat = type("C", (), {"id": uid})()
        self.sent = []

    async def answer(self, text=None, **kwargs):
        self.sent.append((text, kwargs))


class _State:
    def __init__(self, data):
        self.data = dict(data)

    async def get_data(self):
        return self.data

    async def clear(self):
        self.cleared = True


def _finalize(monkeypatch, tmp_path, *, mode, auto_rejected=False, data=None, settings=None):
    from handlers import registration as reg
    from handlers.reg import reg_ambassador

    _db(tmp_path, f"phase64_tg_{mode}_{auto_rejected}.db")
    for key, value in (settings or {}).items():
        _run(db.set_setting(key, value))
    menu = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="Меню")]])
    offers = []

    async def fake_finalize(*_a, **_k):
        return {
            "mode": mode, "auto_rejected": auto_rejected, "status": "approved",
            "remoderated": False, "resubmitted": False,
        }

    async def fake_menu(_uid):
        return menu

    async def fake_offer(*_a, **_k):
        offers.append(True)

    async def fake_text(*_a, **_k):
        return "Правка сохранена"

    monkeypatch.setattr(reg, "finalize_data", fake_finalize)
    monkeypatch.setattr(reg, "post_finalize", lambda *_a, **_k: asyncio.sleep(0))
    monkeypatch.setattr(reg, "get_main_menu_kb", fake_menu)
    monkeypatch.setattr(reg, "resolve_delegate_text", fake_text)
    monkeypatch.setattr(reg_ambassador, "offer_ref_link", fake_offer)
    msg = _Msg()
    _run(reg.finalize_registration(msg, _State(data or {"full_name": "Иван Иванов"}), bot=None))
    return msg.sent, offers, menu


def test_new_registration_keeps_menu_and_sends_inline_link(monkeypatch, tmp_path):
    sent, offers, menu = _finalize(monkeypatch, tmp_path, mode="new", settings={
        "reg_channel_enabled": "on",
        "reg_channel_url": _URL,
        "reg_channel_label": "Карьера",
    })

    assert isinstance(sent[0][1]["reply_markup"], ReplyKeyboardMarkup)
    assert sent[0][1]["reply_markup"] is menu
    text, kwargs = sent[1]
    assert kwargs["parse_mode"] is None
    button = kwargs["reply_markup"].inline_keyboard[0][0]
    assert isinstance(kwargs["reply_markup"], InlineKeyboardMarkup)
    assert isinstance(button, InlineKeyboardButton)
    assert button.text == "Карьера" and button.url == _URL
    assert text == f"Карьера\n{_URL}"
    assert offers == [True]


def test_edit_and_auto_reject_send_no_channel(monkeypatch, tmp_path):
    channel = {"reg_channel_enabled": "on", "reg_channel_url": _URL, "reg_channel_label": "Карьера"}
    edited, _, _ = _finalize(monkeypatch, tmp_path, mode="edit", settings=channel)
    assert len(edited) == 1
    assert _URL not in (edited[0][0] or "")
    assert isinstance(edited[0][1]["reply_markup"], ReplyKeyboardMarkup)

    rejected, offers, _ = _finalize(
        monkeypatch, tmp_path, mode="new", auto_rejected=True, settings=channel,
    )
    assert rejected == []
    assert offers == []


def test_new_registration_without_channel_has_only_the_menu(monkeypatch, tmp_path):
    sent, offers, menu = _finalize(monkeypatch, tmp_path, mode="new")
    assert len(sent) == 1
    assert sent[0][1]["reply_markup"] is menu
    assert _URL not in (sent[0][0] or "")
    assert offers == [True]


# ── Mini App ────────────────────────────────────────────────────────────────

@pytest.fixture
def bot_api(monkeypatch):
    from miniapp import telegram_api

    class FakeBotApi:
        def __init__(self):
            self.messages = []

        def handler(self, request: httpx.Request) -> httpx.Response:
            import json
            if request.url.path.rsplit("/", 1)[-1] == "sendMessage":
                self.messages.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    fake = FakeBotApi()
    monkeypatch.setattr(
        telegram_api, "_make_client",
        lambda cfg, timeout: httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)),
    )
    return fake


@pytest.fixture
def client(tmp_path):
    path = _use_tmp_db(tmp_path, "phase64_miniapp.db")
    _standard_seed()
    return _client(_cfg(path))


def _enable_channel(url=_URL, label="Карьера"):
    _set("reg_channel_enabled", "on")
    _set("reg_channel_url", url)
    _set("reg_channel_label", label)


def test_miniapp_new_submit_returns_channel_and_confirms_in_chat(client, bot_api):
    _enable_channel()
    _seed_draft(UNREGISTERED_ID, kind="new", patch={"age": 22, "full_name": "Иван Иванов"})
    resp = client.post("/app/api/reg/draft/submit", headers=_hdr(UNREGISTERED_ID))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["channel"] == {"label": "Карьера", "url": _URL}
    assert body["home_cta"]
    message = bot_api.messages[0]
    assert f"Карьера\n{_URL}" in message["text"]
    assert message["reply_markup"]["inline_keyboard"][0][0] == {"text": "Карьера", "url": _URL}


def test_miniapp_edit_and_default_off_have_no_channel(client, bot_api):
    _enable_channel()
    _seed_draft(DELEGATE_ID, kind="edit", patch={"phone": "+79997776655"})
    edited = client.post("/app/api/reg/draft/submit", headers=_hdr(DELEGATE_ID))
    assert edited.status_code == 200, edited.text
    assert "channel" not in edited.json()
    assert _URL not in bot_api.messages[0]["text"]
    assert "reply_markup" not in bot_api.messages[0]

    _set("reg_channel_enabled", "off")
    _seed_draft(UNREGISTERED_ID, kind="new", patch={"age": 22, "full_name": "Иван Иванов"})
    fresh = client.post("/app/api/reg/draft/submit", headers=_hdr(UNREGISTERED_ID))
    assert fresh.status_code == 200, fresh.text
    assert "channel" not in fresh.json()
    assert all(_URL not in item["text"] for item in bot_api.messages)


def test_miniapp_auto_reject_has_no_channel(client, bot_api, monkeypatch):
    from miniapp.routers import form as form_router

    async def fake_finalize(*_a, **_k):
        return {
            "mode": "new", "status": "rejected", "remoderated": False,
            "resubmitted": False, "auto_rejected": True,
        }

    async def fake_entry(_tid):
        return {"reject_texts": '["Пока берём только старшие курсы"]'}

    monkeypatch.setattr(form_router, "finalize_data", fake_finalize)
    monkeypatch.setattr(form_router.db, "get_live_auto_reject_log_entry", fake_entry)
    _enable_channel()
    _seed_draft(DELEGATE_ID, kind="edit", patch={"age": 25})
    resp = client.post("/app/api/reg/draft/submit", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 200, resp.text
    assert "channel" not in resp.json()
    assert bot_api.messages == []


def test_form_screen_renders_channel_from_the_response():
    source = (REPO_ROOT / "miniapp" / "static" / "js" / "screens" / "form.js").read_text(encoding="utf-8")
    block = source[source.index("function renderComplete"):source.index("function renderAmbassadorOffer")]
    assert "res.channel.url" in block
    assert "href: res.channel.url" in block
    assert 'class: "channel-cta"' in block
    assert "noopener noreferrer" in block
    assert "res.home_cta" in block
    assert "https://" not in block


# ── ВК: только текст, та же клавиатура меню ────────────────────────────────

def test_vk_finalize_appends_the_link_as_text(monkeypatch, tmp_path):
    from handlers.vk import vk_registration as vk

    _db(tmp_path, "phase64_vk.db")
    _run(db.set_setting("reg_channel_enabled", "on"))
    _run(db.set_setting("reg_channel_url", _URL))
    _run(db.set_setting("reg_channel_label", "Карьера"))
    menu = '{"one_time": false, "buttons": [[{"action": {"type": "text", "label": "Меню"}}]]}'
    sent = []

    async def _menu(_vk_id):
        return menu

    async def _send(vk_id, text, keyboard_json=None):
        sent.append((vk_id, text, keyboard_json))

    monkeypatch.setattr(vk, "vk_main_menu_keyboard", _menu)
    monkeypatch.setattr(vk, "send_vk_message", _send)
    _run(vk._finalize(7, {"full_name": "Иван Иванов", "event_city": "msk"}))

    assert sent[0][0] == 7
    assert sent[0][1] == f"Анкета отправлена.\n\nКарьера\n{_URL}"
    assert sent[0][2] == menu
    assert "inline" not in sent[0][1]

    _run(db.set_setting("reg_channel_enabled", "off"))
    _run(vk._finalize(8, {"full_name": "Иван Иванов", "event_city": "msk"}))
    assert sent[1][1] == "Анкета отправлена."
    assert sent[1][2] == menu
