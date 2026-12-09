"""Phase 09.2 (CITY-04/CITY-05/CITY-06) — СВОДНЫЙ MODULE-OFF ПАРИТЕТ.

Назначение файла (контракт, а не просто набор проверок), по образцу
`tests/test_city_offparity_phase72.py`:

    «Фаза 09.2 не изменила поведение бота, пока менеджер не включил модуль городов.»

Фаза 09.2 добавила ОДИН механизм переопределения настроек по городу (09.2-01) и подключила
к нему пять поверхностей:
    (A/B) главное меню (`keyboards/builders.py::get_main_menu_kb`) и экраны
          «ℹ️ Информация»/«📞 Контакты» (`handlers/user_actions.py`);
    (B)   тексты регистрации — приветствие новичку/вернувшемуся, «заявка принята», текст
          одобрения, режим формы (`handlers/registration.py`);
    (D)   маршрутизация вопроса делегата и уведомления о новой заявке по городу
          (`handlers/access/admin_caps.py::capability_holders`/`notify_by_capability`,
          `handlers/user_actions.py::process_question`, `handlers/registration.py::
          finalize_registration`);
    (C)   админ-экраны — «🏙 Для города…» на редакторе настройки, «🏙 Кнопки по городу» на
          экране кнопок меню, «🏙 Форма по городам» на лендинге настроек, «🏙 N» на экране
          группы (`handlers/admin.py`).

Каждый тест здесь прогоняется на СВЕЖЕЙ базе, где `event_city_enabled` НАМЕРЕННО не
выставляется даже в "off" (см. `tests/test_city_offparity_phase72.py`'s own rationale) —
так тест ловит и случайное изменение дефолта тумблера, и любое безусловное включение
городского слоя. В базе намеренно ЛЕЖАТ переопределения для ВСЕХ городов по ВСЕМ 21
per_city-ключам реестра (`_seed_overrides`, ключи берутся из самого реестра, а не литералом
— новый per_city-ключ автоматически попадает под эту проверку) — и ни одно из них не имеет
права проявиться ни на одной поверхности. Если кто-то в будущем сделает городской слой
безусловным, ЭТОТ файл должен упасть первым.

pytest-asyncio недоступен в этом окружении — каждый async-хелпер гоняется через
asyncio.run(), config.DB_PATH указывает на файл в tmp_path.
"""
import asyncio
import inspect

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db
from domain.settings.schema import SETTINGS_SCHEMA
from handlers import admin as admin_mod
from handlers.settings import admin_settings  # Phase 13 (13-06): settings moved out of admin.py
from handlers.regform import admin_reg_config  # Phase 13 (13-05): reg-question/menu-button config moved here
from handlers.access import admin_caps
from handlers import registration as reg_mod
from handlers import user_actions as ua_mod
from keyboards.builders import get_main_menu_kb, MENU_BUTTONS
import domain.cities as cities
from tests._dbtpl import fast_init_db, replay_seed


ADMIN_ID = 920701
MSK_MANAGER_ID = 920702
SPB_MANAGER_ID = 920703
SPB_DELEGATE_ID = 920704
DELEGATE_ID = 920705


def _db_ready(tmp_path, name="test_content_percity_offparity.db"):
    """Свежая база. `event_city_enabled` НЕ выставляется — ни на "on", ни на "off"."""
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()
    config.ADMIN_IDS = [ADMIN_ID]


# Отличимые «городские» значения глобальных ключей — если хоть один просочится в вывод
# любой поверхности при выключенном модуле, тест это заметит по буквальному тексту.
_GLOBAL_TEXT = {
    "event_date": "Общая дата",
    "event_time": "Общее время",
    "event_place_name": "Общая площадка",
    "event_place_address": "Общий адрес",
    "contact_person": "@global_manager",
    "contact_vk": "vk.com/global",
    "contact_tg": "@global_tg",
    "start_text": "Общий текст новичку",
    "start_text_registered": "Общий текст для вернувшихся",
    "reg_complete_text": "Общий текст «заявка принята»",
    "approve_text": "Общий текст одобрения",
}


def _seed_overrides():
    """Итог `_seed_overrides_slow()` в текущей базе. Сам засев (~970 `set_setting`, у каждого свой
    коммит) прогоняется один раз на процесс, дальше его строки вставляются одним пакетом —
    см. `tests/_dbtpl.py::replay_seed`."""
    replay_seed("percity_offparity_overrides", _seed_overrides_slow)


def _seed_overrides_slow():
    """Переопределения для ВСЕХ per_city-ключей реестра по ВСЕМ городам — набор ключей
    читается из SETTINGS_SCHEMA/cities.is_per_city, а не литералом (сторож ниже проверяет,
    что множество непусто, иначе файл молча проверял бы пустоту)."""
    for key, meta in SETTINGS_SCHEMA.items():
        if not cities.is_per_city(key):
            continue
        # Зафиксировать известный глобальный текст для текстовых ключей — тесты ниже
        # сравнивают вывод поверхности РОВНО с этим литералом, а не с городским.
        if key in _GLOBAL_TEXT:
            asyncio.run(db.set_setting(key, _GLOBAL_TEXT[key]))
        options = meta.get("options") or []
        for code in cities.city_codes():
            override_key = cities.per_city_key(key, code)
            assert override_key is not None
            if options:
                default = meta.get("default")
                value = next((o for o in options if o != default), options[0])
            else:
                value = f"ГОРОДСКОЕ::{key}::{code}"
            asyncio.run(db.set_setting(override_key, value))


def _per_city_key_sentinel_set() -> set[str]:
    return {k for k in SETTINGS_SCHEMA if cities.is_per_city(k)}


class FakeUser:
    def __init__(self, uid, username=None):
        self.id = uid
        self.username = username


class FakeChat:
    def __init__(self, cid):
        self.id = cid


class FakeMessage:
    def __init__(self, uid, text=None):
        self.from_user = FakeUser(uid)
        self.chat = FakeChat(uid)
        self.text = text
        self.answers = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.answers.append(text)

    async def answer_photo(self, photo, caption=None, reply_markup=None, parse_mode=None, *a, **k):
        self.answers.append(caption)


class FakeCallback:
    def __init__(self, uid):
        self.from_user = FakeUser(uid)
        self.message = FakeMessage(uid)

    async def answer(self, *args, **kwargs):
        pass


def _new_state(uid: int) -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


def _add_delegate(uid, event_city=None):
    asyncio.run(db.add_user({
        "telegram_id": uid,
        "full_name": f"Delegate {uid}",
        "registration_date": "2026-08-17 00:00:00",
        "event_city": event_city,
    }))


class RegFakeCommand:
    def __init__(self, args=None):
        self.args = args


class _FinalizeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        self.sent.append((chat_id, text))


def _finalize_with_city(uid, event_city, monkeypatch):
    async def _fake_row(data):
        return []

    async def _fake_append(row):
        return None

    monkeypatch.setattr(reg_mod, "_sheet_dispatch", lambda *_a, **_kw: (_fake_row, _fake_append))
    monkeypatch.setattr(reg_mod, "_spawn", lambda coro: coro.close())

    bot = _FinalizeBot()
    state = _new_state(uid)
    data = {"full_name": "Тест Тестов", "username": "@test", "participant_type": "full", "event_city": event_city}
    asyncio.run(state.update_data(**data))
    message = FakeMessage(uid)
    asyncio.run(reg_mod.finalize_registration(message, state, bot))
    return message, bot


# ── Сторож: множество per_city-ключей реестра непусто ──────────────────────────────────────

def test_per_city_key_set_is_not_empty():
    keys = _per_city_key_sentinel_set()
    assert len(keys) >= 20, "реестр без per_city-ключей -- этот файл молча проверял бы пустоту"


# ── Поверхность 1: главное меню ─────────────────────────────────────────────────────────

def test_menu_buttons_unaffected_by_city_overrides(tmp_path):
    _db_ready(tmp_path)
    _add_delegate(SPB_DELEGATE_ID, event_city="spb")
    before = asyncio.run(get_main_menu_kb(SPB_DELEGATE_ID))
    before_texts = [b.text for row in before.keyboard for b in row]

    _seed_overrides()  # event_city_enabled остаётся невыставленным

    after = asyncio.run(get_main_menu_kb(SPB_DELEGATE_ID))
    after_texts = [b.text for row in after.keyboard for b in row]
    assert after_texts == before_texts
    # menu_miniapp рисуется только при miniapp_enabled=on И непустом DASHBOARD_PUBLIC_URL
    # (keyboards/builders.py, Phase 19 D-10); здесь оба гейта в дефолте выключены.
    # menu_faq рисуется только при непустом FAQ (has_faq_for_city, quick 260906-8uq); в
    # свежей БД пунктов FAQ нет.
    # menu_lang (Phase 27, 27-04) — единственный menu_* с default "off" (не "on"): кнопка не
    # рисуется, пока менеджер не включит модуль (`delegate_lang_enabled`) И саму кнопку.
    # menu_checkin_qr (квик 260923, форум-чекин) рисуется только при checkin_qr_enabled=on
    # (двойной гейт, тот же приём, что у menu_miniapp) — master-тумблер в дефолте выключен.
    # menu_program («📅 Программа форума», D-29 — объединённая кнопка) рисуется только пока
    # есть фото ИЛИ хотя бы одна сессия программы города делегата — тот же приём, что у
    # menu_faq/menu_checkin_qr; на свежей БД ни фото, ни сессий нет.
    # menu_important («❗ Важное», форум-ночь п.7) рисуется только когда сегодня БЫЛА важная
    # рассылка этому делегату — на свежей БД рассылок не было.
    # menu_sos («🆘 SOS», форум-ночь п.8) рисуется только в дни форума города — на свежей БД
    # forum_date не задан.
    expected_texts = [
        label for key, label in MENU_BUTTONS
        if key not in (
            "menu_miniapp", "menu_faq", "menu_lang", "menu_checkin_qr", "menu_program",
            "menu_important", "menu_sos", "menu_session_enroll", "menu_quiz",
        )
    ] + ["Дойду", "Не дойду"]
    assert after_texts == expected_texts, (
        "должны быть ВСЕ кнопки меню (дефолт on), кроме «📱 Приложение» и «❓ Частые вопросы» "
        "— Mini App выключен, FAQ пуст, кроме «🌐 Язык / Language» — default off, кроме "
        "«🎟 Мой QR» — checkin_qr_enabled default off, кроме «🗓 Программа» — программа "
        "города пуста, кроме «❗ Важное» — важных рассылок сегодня не было, и кроме «🆘 SOS» "
        "— дата начала форума не задана"
    )


# ── Поверхность 2: контакты/инфо-экраны user_actions.py ────────────────────────────────

def test_contacts_and_info_screens_show_global_text(tmp_path):
    _db_ready(tmp_path)
    _add_delegate(SPB_DELEGATE_ID, event_city="spb")
    _seed_overrides()

    msg = FakeMessage(SPB_DELEGATE_ID)
    asyncio.run(ua_mod.show_contacts(msg))
    assert _GLOBAL_TEXT["contact_person"] in msg.answers[0]
    assert _GLOBAL_TEXT["contact_vk"] in msg.answers[0]
    assert _GLOBAL_TEXT["contact_tg"] in msg.answers[0]
    assert not any("ГОРОДСКОЕ" in a for a in msg.answers)

    msg2 = FakeMessage(SPB_DELEGATE_ID)
    asyncio.run(ua_mod.show_info_menu(msg2))
    assert _GLOBAL_TEXT["event_place_name"] in msg2.answers[0]
    assert not any("ГОРОДСКОЕ" in a for a in msg2.answers)

    cb = FakeCallback(SPB_DELEGATE_ID)
    asyncio.run(ua_mod.info_date(cb))
    assert _GLOBAL_TEXT["event_date"] in cb.message.answers[0]
    assert "ГОРОДСКОЕ" not in cb.message.answers[0]

    cb2 = FakeCallback(SPB_DELEGATE_ID)
    asyncio.run(ua_mod.info_place(cb2))
    assert _GLOBAL_TEXT["event_place_name"] in cb2.message.answers[0]
    assert "ГОРОДСКОЕ" not in cb2.message.answers[0]


# ── Поверхность 3: тексты регистрации + режим формы ─────────────────────────────────────

def test_registration_welcome_and_complete_texts_are_global(tmp_path, monkeypatch):
    _db_ready(tmp_path)
    _seed_overrides()

    # Новичок по deep-link на город с переопределением -- всё равно общий текст.
    new_msg = FakeMessage(920710)
    asyncio.run(reg_mod.cmd_start(new_msg, _new_state(920710), bot=object(), command=RegFakeCommand("city_spb")))
    assert new_msg.answers[0] == _GLOBAL_TEXT["start_text"]

    # Вернувшийся делегат из города с переопределением.
    _add_delegate(SPB_DELEGATE_ID, event_city="spb")
    asyncio.run(db.set_user_status(SPB_DELEGATE_ID, "approved"))
    ret_msg = FakeMessage(SPB_DELEGATE_ID)
    asyncio.run(reg_mod.cmd_start(ret_msg, _new_state(SPB_DELEGATE_ID), bot=object(), command=None))
    assert ret_msg.answers[0] == _GLOBAL_TEXT["start_text_registered"]

    # «Заявка принята» -- finalize_registration для делегата города с переопределением.
    finalize_msg, _bot = _finalize_with_city(920711, "spb", monkeypatch)
    assert finalize_msg.answers[0] == _GLOBAL_TEXT["reg_complete_text"]


def test_registration_approve_text_and_track_are_global(tmp_path):
    _db_ready(tmp_path)
    _seed_overrides()

    # Текст одобрения -- город с переопределением игнорируется, module off.
    text = asyncio.run(reg_mod._approve_text_for("full", "spb"))
    assert text == _GLOBAL_TEXT["approve_text"]

    # Режим формы -- переопределение для spb ("full", т.к. дефолт "short") не должно
    # применяться; резолвер обязан вернуть дефолт реестра.
    track = asyncio.run(reg_mod._resolve_track(None, "spb"))
    assert track == "short"


def test_send_completion_and_bonus_uses_global_text(tmp_path, monkeypatch):
    _db_ready(tmp_path)
    _add_delegate(920712, event_city="spb")
    _seed_overrides()
    bot = _FinalizeBot()
    asyncio.run(reg_mod.send_completion_and_bonus(bot, 920712, with_menu=False, participant_type="full"))
    assert bot.sent and bot.sent[0][1] == _GLOBAL_TEXT["approve_text"]


# ── Поверхность 4: маршрутизация вопроса и уведомления о новой заявке ───────────────────

def test_capability_holders_city_kwarg_is_a_noop_when_module_off(tmp_path):
    _db_ready(tmp_path)
    asyncio.run(db.add_staff(MSK_MANAGER_ID, "reg_manager", ADMIN_ID))
    asyncio.run(db.set_staff_city(MSK_MANAGER_ID, "msk"))
    asyncio.run(db.add_staff(SPB_MANAGER_ID, "reg_manager", ADMIN_ID))
    asyncio.run(db.set_staff_city(SPB_MANAGER_ID, "spb"))
    _seed_overrides()

    unfiltered = asyncio.run(admin_caps.capability_holders("moderate_reg"))
    filtered_spb = asyncio.run(admin_caps.capability_holders("moderate_reg", city="spb"))
    assert filtered_spb == unfiltered
    assert MSK_MANAGER_ID in unfiltered and SPB_MANAGER_ID in unfiltered


def test_process_question_recipients_match_unfiltered_holders(tmp_path):
    _db_ready(tmp_path)
    asyncio.run(db.add_staff(MSK_MANAGER_ID, "reg_manager", ADMIN_ID))
    asyncio.run(db.add_staff(SPB_MANAGER_ID, "reg_manager", ADMIN_ID))
    asyncio.run(db.set_staff_city(SPB_MANAGER_ID, "spb"))
    _add_delegate(DELEGATE_ID, event_city="spb")
    _seed_overrides()

    class _QBot:
        def __init__(self):
            self.sent = []

        async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
            self.sent.append((chat_id, text))

    bot = _QBot()
    state = _new_state(DELEGATE_ID)
    message = FakeMessage(DELEGATE_ID, text="Когда дедлайн?")
    asyncio.run(ua_mod.process_question(message, state, bot))

    recipients = [chat_id for chat_id, _t in bot.sent]
    expected = asyncio.run(admin_caps.capability_holders("moderate_reg"))
    assert recipients == expected
    assert SPB_MANAGER_ID in recipients  # unfiltered -- everyone with the capability


def test_finalize_registration_notify_matches_unfiltered_holders(tmp_path, monkeypatch):
    _db_ready(tmp_path)
    asyncio.run(db.add_staff(SPB_MANAGER_ID, "reg_manager", ADMIN_ID))
    asyncio.run(db.set_staff_city(SPB_MANAGER_ID, "spb"))
    _seed_overrides()

    delegate_uid = 920713
    _msg, bot = _finalize_with_city(delegate_uid, "spb", monkeypatch)
    # bot.sent also carries the delegate's own completion message -- the fan-out recipients
    # are everything else that was sent the SAME admin_text.
    admin_texts = {t for chat_id, t in bot.sent if chat_id != delegate_uid}
    assert len(admin_texts) == 1, "expected exactly one distinct admin notification text"
    recipients = [chat_id for chat_id, t in bot.sent if t in admin_texts]
    expected = asyncio.run(admin_caps.capability_holders("moderate_reg"))
    assert recipients == expected
    assert SPB_MANAGER_ID in recipients


# ── Поверхность 5: админ-экраны ─────────────────────────────────────────────────────────

class FakeAdminMessage:
    def __init__(self):
        self.text = None
        self.markup = None
        self.edit_calls = 0

    async def edit_text(self, text, parse_mode=None, reply_markup=None):
        self.text = text
        self.markup = reply_markup
        self.edit_calls += 1


class FakeAdminCallback:
    def __init__(self, data, user_id=ADMIN_ID):
        self.data = data
        self.from_user = FakeUser(user_id)
        self.message = FakeAdminMessage()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


class FakeAdminState:
    def __init__(self):
        self.data = {}

    async def set_state(self, state):
        pass

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def clear(self):
        # Phase 09.3 (06, CITY-09): settings_edit_start now defensively clears any stale FSM
        # data before (re)setting it (a real aiogram FSMContext always has this method).
        self.data = {}


def _flat_callback_data(kb):
    return [b.callback_data for row in kb.inline_keyboard for b in row]


def _flat_texts(kb):
    return [b.text for row in kb.inline_keyboard for b in row]


def test_admin_screens_have_no_percity_rows_when_module_off(tmp_path):
    _db_ready(tmp_path)
    _seed_overrides()

    # settings_edit:{per_city key} -- no «🏙 Для города…» row, no override summary line.
    for key in _per_city_key_sentinel_set():
        if SETTINGS_SCHEMA.get(key, {}).get("type") != "text":
            continue
        cb = FakeAdminCallback(f"settings_edit:{key}")
        state = FakeAdminState()
        asyncio.run(admin_settings.settings_edit_start(cb, state))
        city_actions = ("settings_city:", "settings_edit_city:", "settings_reset_city:")
        assert not any(d and d.startswith(city_actions) for d in _flat_callback_data(cb.message.markup)), key
        # A configurable text may itself contain 🏙 (e.g. the override-count badge).
        assert not cb.message.text.startswith("🏙 "), key
        assert "\n\nПереопределено для:" not in cb.message.text, key
        assert "ГОРОДСКОЕ::" not in cb.message.text, key

    # menu-buttons screen -- no «🏙 Кнопки по городу» row (Phase 09.3-07: the entry point
    # itself is gone, not just hidden -- there is no handler left to forge a callback into).
    kb = asyncio.run(admin_reg_config.build_menu_keyboard())
    assert not any(c and c.startswith("menu_city") for c in _flat_callback_data(kb))
    assert not any("🏙" in t for t in _flat_texts(kb))

    # settings landing -- no «🏙 Форма по городам» shortcut.
    landing_kb = asyncio.run(admin_settings.build_settings_keyboard())
    assert "settings_city:registration_mode" not in _flat_callback_data(landing_kb)
    assert not any("🏙" in t for t in _flat_texts(landing_kb))

    # group screens -- no «🏙 N» override-count marker anywhere. NOTE: the "reg" group
    # legitimately contains an UNRELATED pre-existing field literally labeled
    # "🏙 Города (варианты)" (domain/settings/schema.py, city-selector question OPTIONS list, not
    # this phase's per_city mechanism) -- so the check must target the marker's exact
    # " · 🏙 {N}" shape, not bare 🏙 presence.
    for token in ("event", "reg"):
        text = asyncio.run(admin_settings.render_settings_group_text(token))
        assert " · 🏙" not in text, token

    # Phase 09.3 (05, CITY-09): group screen now resolves the header, but module off ->
    # admin_selected_city collapses to None regardless of who's asking -- an admin_id call
    # must produce the SAME text as the admin_id=None call above, not just the same absence
    # of the "🏙 N" marker.
    for token in ("event", "reg"):
        text_none = asyncio.run(admin_settings.render_settings_group_text(token))
        text_admin = asyncio.run(admin_settings.render_settings_group_text(token, ADMIN_ID))
        assert text_admin == text_none, token
        kb_none = asyncio.run(admin_settings.build_settings_group_keyboard(token))
        kb_admin = asyncio.run(admin_settings.build_settings_group_keyboard(token, ADMIN_ID))
        # Phase 07.3 (02, RET-01): «🔄 Новый сезон» is a LEGITIMATE, orthogonal exception to
        # this per-city-header parity guard -- it depends on admin_id being a real superadmin
        # (config.ADMIN_IDS), not on the cities module/header state this guard protects. ADMIN_ID
        # in this file IS a superadmin, so filter the one expected extra button before comparing.
        admin_codes = [c for c in _flat_callback_data(kb_admin) if c != "admin_season_reset"]
        assert admin_codes == _flat_callback_data(kb_none), token


# ── Phase 09.3 (07, CITY-09): admin_id-vs-None parity, extended to EVERY admin-surface the
# whole phase (04-07) made header-aware -- module off collapses `admin_selected_city` to
# None regardless of who is asking, so passing a real admin_id must never change a single
# byte of output on any of these four screens. Each surface is called BOTH without an
# admin_id AND with one, asserting the two calls agree.

def test_settings_landing_screen_module_off_admin_id_parity(tmp_path):
    _db_ready(tmp_path)
    _seed_overrides()

    text_none = asyncio.run(admin_settings.render_settings_text())
    text_admin = asyncio.run(admin_settings.render_settings_text(ADMIN_ID))
    assert text_admin == text_none

    kb_none = asyncio.run(admin_settings.build_settings_keyboard())
    kb_admin = asyncio.run(admin_settings.build_settings_keyboard(ADMIN_ID))
    assert _flat_callback_data(kb_admin) == _flat_callback_data(kb_none)


def test_settings_group_screen_module_off_admin_id_parity_all_groups(tmp_path):
    """Same check as the group-screen block above, but walks EVERY group token in the
    registry (not just "event"/"reg") -- a future group with its own per_city keys
    automatically falls under this guard."""
    _db_ready(tmp_path)
    _seed_overrides()

    tokens = {meta.get("group") for meta in SETTINGS_SCHEMA.values() if meta.get("group")}
    assert tokens, "реестр без групп -- этот тест молча проверял бы пустоту"
    for token in tokens:
        text_none = asyncio.run(admin_settings.render_settings_group_text(token))
        text_admin = asyncio.run(admin_settings.render_settings_group_text(token, ADMIN_ID))
        assert text_admin == text_none, token
        kb_none = asyncio.run(admin_settings.build_settings_group_keyboard(token))
        kb_admin = asyncio.run(admin_settings.build_settings_group_keyboard(token, ADMIN_ID))
        # Phase 07.3 (02, RET-01): see the "event" group block above -- «🔄 Новый сезон» is a
        # legitimate superadmin-only exception to this guard, not a header-parity regression.
        # Тумблер отбора амбассадоров на экране геймификации зависит от права moderate_amb,
        # не от модуля городов. Суперадмин этого файла его видит, вызов без id — нет.
        admin_codes = [
            c for c in _flat_callback_data(kb_admin)
            if c not in ("admin_season_reset", "toggle_amb_team_selection")
        ]
        assert admin_codes == _flat_callback_data(kb_none), token


def test_settings_editor_screen_module_off_caller_parity(tmp_path):
    """settings_edit_start takes no admin_id parameter directly -- it derives the header from
    `callback.from_user.id` internally. Parity here means TWO DIFFERENT callers (one of them
    a staff id with a city binding recorded, module still off) see byte-identical screens."""
    _db_ready(tmp_path)
    asyncio.run(db.add_staff(SPB_MANAGER_ID, "reg_manager", ADMIN_ID))
    asyncio.run(db.set_staff_city(SPB_MANAGER_ID, "spb"))
    # Compare callers who can open the same catalogue, including ambassador texts.
    asyncio.run(db.set_setting("role_caps_reg_manager", "settings\nmoderate_amb"))
    _seed_overrides()

    for key in _per_city_key_sentinel_set():
        if SETTINGS_SCHEMA.get(key, {}).get("type") != "text":
            continue
        cb_admin = FakeAdminCallback(f"settings_edit:{key}", user_id=ADMIN_ID)
        cb_manager = FakeAdminCallback(f"settings_edit:{key}", user_id=SPB_MANAGER_ID)
        asyncio.run(admin_settings.settings_edit_start(cb_admin, FakeAdminState()))
        asyncio.run(admin_settings.settings_edit_start(cb_manager, FakeAdminState()))
        assert cb_manager.message.edit_calls == cb_admin.message.edit_calls == 1, key
        assert cb_admin.message.text == cb_manager.message.text, key
        assert _flat_callback_data(cb_admin.message.markup) == _flat_callback_data(cb_manager.message.markup), key


def test_menu_buttons_screen_module_off_admin_id_parity(tmp_path):
    _db_ready(tmp_path)
    _seed_overrides()

    text_none = asyncio.run(admin_reg_config.render_menu_text())
    text_admin = asyncio.run(admin_reg_config.render_menu_text(ADMIN_ID))
    assert text_admin == text_none

    kb_none = asyncio.run(admin_reg_config.build_menu_keyboard())
    kb_admin = asyncio.run(admin_reg_config.build_menu_keyboard(ADMIN_ID))
    assert _flat_callback_data(kb_admin) == _flat_callback_data(kb_none)
