"""UAT-9 261211-cub: FAQ, контакты, превью сертификата, цифры, чат, процент заполнения."""
from __future__ import annotations

import asyncio

from dashboard.queries import _pct
from handlers.forum.forum_deeplinks import DEEPLINKS
from handlers.reg.start_payload import known_start_payload
from tests._paths import REPO_ROOT
from tests.test_miniapp_routes import (
    ADMIN_ID,
    DELEGATE_ID,
    PENDING_ID,
    _cfg,
    _client,
    _hdr,
    _set,
    _standard_seed,
    _use_tmp_db,
)

ROOT = REPO_ROOT
SCREENS = ROOT / "miniapp" / "static" / "js" / "screens"


def test_admin_faq_actions_are_not_nested_and_cancel_clears_drafts():
    text = (SCREENS / "admin_faq.js").read_text(encoding="utf-8")
    assert "extra: isOpen ? itemCard" not in text
    assert "closeAddForm" in text
    assert "addDrafts.question = \"\"" in text
    assert "clearItemDrafts" in text
    assert "onClick: closeField" in text


def test_delegate_faq_links_are_allowlisted_anchors():
    text = (SCREENS / "faq.js").read_text(encoding="utf-8")
    assert "new URL" in text
    assert "noopener noreferrer" in text
    assert "https://" not in text and "http://" not in text
    assert "extra:" not in text


def test_faq_cancel_drops_the_previous_question():
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from handlers.forum import admin_faq

    state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))

    class Msg:
        async def answer(self, text=None, **kwargs):
            return None

    class Cb:
        message = Msg()

        async def answer(self, *args, **kwargs):
            return None

    async def go():
        await state.set_state(admin_faq.FaqItem.text)
        await state.update_data(faq_mode="new", faq_step="answer", faq_question="Старый вопрос")
        await admin_faq.afaq_text_cancel(Msg(), state)
        data = await state.get_data()
        assert "faq_question" not in data
        assert "faq_mode" not in data
        assert await state.get_state() is None
        await admin_faq.afaq_new_start(Cb(), state)
        fresh = await state.get_data()
        assert "faq_question" not in fresh
        assert fresh.get("faq_mode") == "new"
        assert fresh.get("faq_step") == "question"

    asyncio.run(go())


def test_contacts_follow_menu_toggle_and_drop_script_urls(tmp_path):
    db_path = _use_tmp_db(tmp_path, "uat9_contacts.db")
    _standard_seed()
    _set("contact_person", "Иван")
    _set("contact_vk", "javascript:alert(1)")
    _set("contact_tg", "@youlead")
    client = _client(_cfg(db_path))
    me = client.get("/app/api/me", headers=_hdr(DELEGATE_ID))
    assert me.status_code == 200
    assert me.json()["sections"]["contacts"] is True
    pending = client.get("/app/api/me", headers=_hdr(PENDING_ID))
    assert pending.json()["sections"]["contacts"] is False

    resp = client.get("/app/api/contacts", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["person"] == "Иван"
    assert body["person_href"] is None
    assert body["vk_href"] is None
    assert body["vk_text"] == "javascript:alert(1)"
    assert body["tg_href"] == "https://t.me/youlead"
    assert "<script" not in resp.text

    _set("menu_contacts", "off")
    hidden = client.get("/app/api/contacts", headers=_hdr(DELEGATE_ID))
    assert hidden.status_code == 403
    assert hidden.json()["reason"] == "section_off"
    assert client.get("/app/api/me", headers=_hdr(DELEGATE_ID)).json()["sections"]["contacts"] is False


def test_markup_names_the_builtin_font_and_preview_state_is_explicit():
    text = (SCREENS / "certificate_markup.js").read_text(encoding="utf-8")
    assert "previewState" in text
    assert "nameFont" in text
    assert "Открываю первую страницу" in text
    failed = text[text.index("const loadPreview"):]
    assert "previewState = \"failed\"" in failed
    assert "previewState = \"empty\"" in failed
    assert "previewState = \"ready\"" in failed


def test_markup_api_reports_builtin_name_font(tmp_path):
    db_path = _use_tmp_db(tmp_path, "uat9_markup.db")
    _standard_seed()
    resp = _client(_cfg(db_path)).get("/app/api/certificates/markup", headers=_hdr(ADMIN_ID))
    assert resp.status_code == 200, resp.text
    assert resp.json()["name_font"] == "Montserrat ExtraBold"


def test_game_stats_screen_points_at_registration_figures():
    stats = (SCREENS / "stats.js").read_text(encoding="utf-8")
    shop = (SCREENS / "coins_shop.js").read_text(encoding="utf-8")
    assert "Статистика геймы" in stats
    assert "Цифры регистраций" in stats
    assert '"#/figures"' in stats
    assert 'title: "Статистика геймы"' in shop
    assert "https://" not in stats


def test_fill_percent_is_blank_when_expected_count_is_zero_but_items_exist():
    assert _pct(3, 0) is None
    assert _pct(0, 0) == 0.0
    assert _pct(1, 4) == 25.0


def test_chat_home_is_gated_and_deeplinks_stay_out_of_forum_set(tmp_path):
    assert set(DEEPLINKS) == {"sessions", "quiz"}
    assert known_start_payload("chatcity") is True
    assert known_start_payload("chatrating") is True
    assert known_start_payload("chatclean") is True
    assert known_start_payload("chatreconcile") is True
    assert known_start_payload("editorial") is False

    db_path = _use_tmp_db(tmp_path, "uat9_chat.db")
    _standard_seed()
    client = _client(_cfg(db_path))
    denied = client.get("/app/api/chat/home", headers=_hdr(DELEGATE_ID))
    assert denied.status_code == 403
    assert denied.json()["reason"] == "no_cap"

    opened = client.get("/app/api/chat/home", headers=_hdr(ADMIN_ID))
    assert opened.status_code == 200, opened.text
    body = opened.json()
    tokens = {row["token"] for row in body["actions"]}
    assert "chatcity" in tokens
    assert "chatreconcile" not in tokens
    assert body["overview_url"] == "https://yl26.example.com/chat"
    assert all(row["url"].startswith("https://t.me/YouLead_test_bot?start=") for row in body["actions"])


def test_chat_deeplink_without_settings_stops_before_registration(tmp_path):
    from handlers.chat.chat_open import try_chat_deeplink

    _use_tmp_db(tmp_path, "uat9_deeplink.db")
    _standard_seed()

    class User:
        id = DELEGATE_ID

    class Msg:
        def __init__(self):
            self.from_user = User()
            self.sent = []

        async def answer(self, text=None, **kwargs):
            self.sent.append(text)

    msg = Msg()

    async def go():
        return await try_chat_deeplink(msg, "chatcity")

    assert asyncio.run(go()) is True
    assert msg.sent
    assert "настроек" in msg.sent[0]
