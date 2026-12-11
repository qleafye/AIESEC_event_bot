"""UAT-9 261211-cub: язык меню, английские балансы/FAQ/сложность, хром Mini App.

Городской русский резолвится первым, английский — по хешу этой строки. Чужой город и
чужой пользователь его не получают. Текст менеджера (FAQ, причина баллов, своя
категория) не затирается словарём.
"""
from __future__ import annotations

import asyncio

from domain.game.labels import category_label
from domain.i18n.ui_en import UI_EN
from database import db as bot_db
from handlers.i18n.reg_i18n import tr_text
from keyboards.builders import get_main_menu_kb
from services.i18n import i18n
from services.i18n import i18n_form_manual, i18n_miniapp_manual
from tests._paths import REPO_ROOT
from tests.test_miniapp_routes import (
    DELEGATE_ID, PENDING_ID,
    _cfg, _client, _hdr, _seed, _set, _standard_seed, _use_tmp_db,
)

MSK_ID = 900210
EN_ID = 900301
RU_ID = 900302

BALANCE = "🪙 Баланс: {balance} баллов\nМесто в общем рейтинге: {rank} из {total}"
BALANCE_EN = "🪙 Balance: {balance} points\nOverall leaderboard place: {rank} of {total}"
HISTORY = "📜 <b>История баллов</b>"
HISTORY_EN = "📜 <b>Points history</b>"
BOARD = "🏆 <b>Рейтинг по баллам</b>"
BOARD_EN = "🏆 <b>Points leaderboard</b>"
SPB_RU = "Питерский баланс: {balance} баллов"
SPB_EN = "Petersburg balance: {balance} points"
MSK_RU = "Московский баланс: {balance} баллов"
SPB_ERR = "Питер: экран не открылся совсем"
SPB_ERR_EN = "Petersburg: the screen did not open"
LOAD_EN = "Couldn't load the data. Check your connection and tap «Retry»."


def _run(coro):
    return asyncio.run(coro)


def _captions(markup):
    return [btn.text for row in markup.keyboard for btn in row]


async def _put_en(ru: str, en: str, origin: str = "uat9-test") -> None:
    async with bot_db._connect() as conn:
        await conn.execute(
            """INSERT INTO translations
               (lang, src_hash, src_text, text, manual, origin_key, updated_at)
               VALUES ('en', ?, ?, ?, 1, ?, '2026-01-01 00:00:00')""",
            (i18n.src_hash(ru), ru, en, origin),
        )
        await conn.commit()


async def _set_person(tid: int, *, city: str | None, lang: str | None) -> None:
    async with bot_db._connect() as conn:
        await conn.execute(
            "UPDATE users SET event_city = ?, lang = ? WHERE telegram_id = ?",
            (city, lang, tid),
        )
        await conn.commit()


def test_tr_text_translates_balance_headers_without_ui_en(tmp_path):
    _use_tmp_db(tmp_path, "uat9_balance.db")

    async def go():
        await i18n_form_manual.seed()
        tr_map = await i18n.load_map("en")
        assert tr_text(BALANCE, "en", tr_map) == BALANCE_EN
        assert tr_text(HISTORY, "en", tr_map) == HISTORY_EN
        assert tr_text(BOARD, "en", tr_map) == BOARD_EN
        assert tr_text(BALANCE, "ru", tr_map) is BALANCE
        assert i18n.tr("пока без уровня", "en", tr_map) == "no level yet"
        assert UI_EN.get("Лёгкое") is None
        assert BALANCE not in UI_EN
        assert HISTORY not in UI_EN

    _run(go())


def test_balance_english_does_not_cross_cities(tmp_path):
    _use_tmp_db(tmp_path, "uat9_city.db")
    _set("event_city_enabled", "on")
    _set("balance_screen_header__city__spb", SPB_RU)
    _set("balance_screen_header__city__msk", MSK_RU)

    async def go():
        await _put_en(SPB_RU, SPB_EN)
        await i18n_form_manual.seed()
        tr_map = await i18n.load_map("en")
        spb = await i18n.tr_setting_for_city("balance_screen_header", "spb", "en", tr_map)
        msk = await i18n.tr_setting_for_city("balance_screen_header", "msk", "en", tr_map)
        assert spb == SPB_EN
        assert msk == MSK_RU
        assert SPB_EN not in msk

    _run(go())


def test_category_defaults_are_english_and_custom_label_stays(tmp_path):
    _use_tmp_db(tmp_path, "uat9_cat.db")
    _set("event_city_enabled", "on")
    _set("game_category_label_light__city__spb", "Пилот")

    async def go():
        await i18n_miniapp_manual.seed()
        tr_map = await i18n.load_map("en")
        assert i18n.tr(await category_label("Light", "msk"), "en", tr_map) == "Easy"
        assert i18n.tr(await category_label("Medium"), "en", tr_map) == "Medium"
        assert i18n.tr(await category_label("Hard"), "en", tr_map) == "Hard"
        assert await category_label("Light", "spb") == "Пилот"
        assert i18n.tr(await category_label("Light", "spb"), "en", tr_map) == "Пилот"

    _run(go())


def test_manager_category_english_survives_seed(tmp_path):
    _use_tmp_db(tmp_path, "uat9_seed.db")

    async def go():
        await _put_en("Лёгкое", "Gentle", "manager-edit")
        await i18n_miniapp_manual.seed()
        tr_map = await i18n.load_map("en")
        assert i18n.tr("Лёгкое", "en", tr_map) == "Gentle"

    _run(go())


def test_menu_language_does_not_cross_users(tmp_path):
    _use_tmp_db(tmp_path, "uat9_menu.db")
    _set("delegate_lang_enabled", "on")
    _seed(users=[(EN_ID, "approved"), (RU_ID, "approved")])

    async def go():
        await _set_person(EN_ID, city=None, lang="en")
        await _set_person(RU_ID, city=None, lang="ru")
        en_caps = _captions(await get_main_menu_kb(EN_ID))
        ru_caps = _captions(await get_main_menu_kb(RU_ID))
        assert "🪙 My points" in en_caps
        assert "🪙 Мои баллы" in ru_caps
        assert "🪙 My points" not in ru_caps

    _run(go())


def test_faq_keeps_manager_text_and_translates_empty(tmp_path):
    db_path = _use_tmp_db(tmp_path, "uat9_faq.db")
    _standard_seed()
    _set("delegate_lang_enabled", "on")

    async def go():
        await i18n_miniapp_manual.seed()
        await _set_person(DELEGATE_ID, city=None, lang="en")
        await bot_db.create_faq_item(
            city=None, question="Лёгкое", answer="Свой ответ менеджера", created_by=900001,
        )

    _run(go())
    body = _client(_cfg(db_path)).get("/app/api/faq", headers=_hdr(DELEGATE_ID)).json()
    assert body["items"][0]["question"] == "Лёгкое"
    assert body["items"][0]["answer"] == "Свой ответ менеджера"
    assert body["empty_text"].startswith("Nothing here yet")


def test_coin_reason_is_not_translated(tmp_path):
    db_path = _use_tmp_db(tmp_path, "uat9_coins.db")
    _standard_seed()
    _set("delegate_lang_enabled", "on")

    async def go():
        await i18n_miniapp_manual.seed()
        await _set_person(DELEGATE_ID, city=None, lang="en")
        await bot_db.add_coins(DELEGATE_ID, 5, "Лёгкое")

    _run(go())
    body = _client(_cfg(db_path)).get(
        "/app/api/coins/history", headers=_hdr(DELEGATE_ID),
    ).json()
    assert body["items"][0]["reason"] == "Лёгкое"


def test_chrome_and_screen_text_stay_inside_the_city(tmp_path):
    db_path = _use_tmp_db(tmp_path, "uat9_chrome.db")
    _standard_seed()
    _seed(users=[(MSK_ID, "approved")])
    _set("delegate_lang_enabled", "on")
    _set("event_city_enabled", "on")
    _set("miniapp_load_error_text__city__spb", SPB_ERR)

    async def go():
        await _put_en(SPB_ERR, SPB_ERR_EN)
        await i18n_miniapp_manual.seed()
        await _set_person(DELEGATE_ID, city="spb", lang="en")
        await _set_person(MSK_ID, city="msk", lang="en")
        await _set_person(PENDING_ID, city="msk", lang="ru")

    _run(go())
    client = _client(_cfg(db_path))
    spb = client.get("/app/api/me", headers=_hdr(DELEGATE_ID)).json()
    msk = client.get("/app/api/me", headers=_hdr(MSK_ID)).json()
    ru = client.get("/app/api/me", headers=_hdr(PENDING_ID)).json()
    assert spb["chrome"]["loading"] == "Loading…"
    assert spb["chrome"]["open_error"].startswith("Couldn't open this screen")
    assert spb["section_labels"]["faq"] == "❓ FAQ"
    assert spb["screen_texts"]["load_error"] == SPB_ERR_EN
    assert msk["screen_texts"]["load_error"] == LOAD_EN
    assert SPB_ERR_EN not in msk["screen_texts"]["load_error"]
    assert ru["chrome"]["loading"] == "Загрузка…"
    assert ru["chrome"]["home"] == "На главную"
    assert ru["section_labels"]["faq"] == "❓ Частые вопросы"


def test_lang_post_confirms_and_draft_switches(tmp_path):
    db_path = _use_tmp_db(tmp_path, "uat9_lang.db")
    _standard_seed()
    _set("delegate_lang_enabled", "on")
    _run(i18n_miniapp_manual.seed())
    client = _client(_cfg(db_path))
    headers = _hdr(DELEGATE_ID)
    switched = client.post("/app/api/reg/lang", headers=headers, json={"lang": "en"})
    assert switched.status_code == 200
    assert switched.json()["confirm"] == "✅ English selected."
    draft = client.get("/app/api/reg/draft", headers=headers)
    assert draft.status_code == 200
    body = draft.json()
    assert body["chrome"]["loading"] == "Loading…"
    assert body["chrome"]["home"] == "Home"
    assert body["section_labels"]["tasks"] == "🎯 Tasks"


def test_denial_copy_stays_outside_chrome_helper():
    text = (REPO_ROOT / "miniapp" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    start = text.index("const DENIAL_NEXT")
    end = text.index("export function showState")
    assert "chromeText" not in text[start:end]
    block = text[text.index('state === "no-access"'):text.index('state === "disabled"')]
    assert "На главную" in block
    assert "DENIAL_NEXT" in block
