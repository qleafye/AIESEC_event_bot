"""R02/D012: управление амбассадорами — отдельное право moderate_amb.

Прежние назначения не повышаются: записанный role_caps_* не дополняется, дефолт
game_manager остаётся одним moderate_game. Незаписанный владелец и ADMIN_IDS получают
право, потому что их контракт — весь текущий каталог.
"""
from __future__ import annotations

import asyncio
import inspect

import pytest
from fastapi import HTTPException

from config import config
from database import db
from domain.access.capabilities import ALL_CAPABILITIES, ROLES
from domain.settings.ops import is_amb_catalog_key
from domain.settings.schema import SETTINGS_SCHEMA
from services.access.role_registry import role_caps_key
from tests._dbtpl import fast_init_db

ADMIN_ID = 900801
GAME_ID = 900803
OWNER_ID = 900810
SETTINGS_ID = 900811


def _run(coro):
    return asyncio.run(coro)


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "test_moderate_amb_r02.db")
    fast_init_db()
    config.ADMIN_IDS = [ADMIN_ID]


def _caps(role: str, raw: str) -> None:
    _run(db.set_setting(role_caps_key(role), raw))


def test_catalog_and_defaults_do_not_elevate_game_manager():
    from dashboard.access import ALL_CAPABILITIES as DASH
    from dashboard.access import _ROLE_DEFAULT_CAPS
    from handlers.access.admin_caps import CAP_LABELS

    assert list(DASH) == list(ALL_CAPABILITIES)
    assert ALL_CAPABILITIES[ALL_CAPABILITIES.index("moderate_game") + 1] == "moderate_amb"
    assert CAP_LABELS["moderate_amb"] == "🤝 Управление амбассадорами"
    assert ROLES["game_manager"]["default_caps"] == ["moderate_game"]
    assert _ROLE_DEFAULT_CAPS["game_manager"] == ["moderate_game"]
    assert list(SETTINGS_SCHEMA["role_caps_game_manager"]["default"]) == ["moderate_game"]
    assert ROLES["owner"]["default_caps"] == list(ALL_CAPABILITIES)
    assert "moderate_amb" not in ROLES["game_manager"]["default_caps"]


def test_default_game_manager_loses_amb_and_keeps_waves(tmp_path):
    from handlers.access.admin_caps import required_capability, resolve_capabilities
    from handlers.settings.admin_sections import visible_rows, visible_sections

    _ready(tmp_path)
    _run(db.add_staff(GAME_ID, "game_manager", ADMIN_ID))
    caps = _run(resolve_capabilities(GAME_ID))
    assert caps == {"moderate_game"}
    tokens = [token for token, _label in visible_sections(caps, False)]
    assert "amb" not in tokens and "game" in tokens
    assert visible_rows("amb", caps, False) == []
    assert required_capability(callback_data="admin_amb_candidates") == "moderate_amb"
    assert required_capability(callback_data="admin_game_tasks") == "moderate_game"
    assert required_capability(callback_data="admin_game_waves") == "moderate_game"
    assert required_capability(callback_data="wavefin:1") == "moderate_game"


def test_owner_and_superadmin_include_the_live_catalog(tmp_path):
    from handlers.access.admin_caps import resolve_capabilities

    _ready(tmp_path)
    _run(db.add_staff(OWNER_ID, "owner", ADMIN_ID))
    assert "moderate_amb" in _run(resolve_capabilities(OWNER_ID))
    assert "moderate_amb" in _run(resolve_capabilities(ADMIN_ID))


def test_stored_lists_are_not_rewritten(tmp_path):
    from handlers.access.admin_caps import resolve_capabilities

    _ready(tmp_path)
    previous = [cap for cap in ALL_CAPABILITIES if cap != "moderate_amb"]
    _caps("game_manager", "\n".join(previous))
    _caps("owner", "moderate_game")
    _run(db.add_staff(GAME_ID, "game_manager", ADMIN_ID))
    _run(db.add_staff(OWNER_ID, "owner", ADMIN_ID))
    assert _run(resolve_capabilities(GAME_ID)) == set(previous)
    assert _run(resolve_capabilities(OWNER_ID)) == {"moderate_game"}
    assert "moderate_amb" not in (_run(db.get_setting(role_caps_key("game_manager"))) or "")
    assert "moderate_amb" not in (_run(db.get_setting(role_caps_key("owner"))) or "")


def test_explicit_moderate_amb_does_not_open_gamification(tmp_path):
    from handlers.admin import cmd_admin_help
    from handlers.settings.admin_sections import visible_sections
    from handlers.access.admin_caps import resolve_capabilities
    from tests.test_roles_phase8 import FakeMessage, _fresh_state, dispatch_callback

    _ready(tmp_path)
    _caps("game_manager", "moderate_amb")
    _run(db.add_staff(GAME_ID, "game_manager", ADMIN_ID))
    caps = _run(resolve_capabilities(GAME_ID))
    assert caps == {"moderate_amb"}
    tokens = [token for token, _label in visible_sections(caps, False)]
    assert tokens == ["amb"]
    _result, event = dispatch_callback("admin_game_tasks", GAME_ID)
    assert event.answers[-1][0] == "Недостаточно прав"
    _result, event = dispatch_callback("admin_amb_entry", GAME_ID)
    assert not event.answers or event.answers[-1][0] != "Недостаточно прав"

    message = FakeMessage(text="/admin", user_id=GAME_ID, chat_id=GAME_ID)
    _run(cmd_admin_help(message, _fresh_state(GAME_ID)))
    texts = [text for text, _mode, _markup in message.answers]
    assert not any("нет доступных разделов" in (text or "") for text in texts)
    assert any("Панель администратора" in (text or "") for text in texts)
    markups = [markup for _text, _mode, markup in message.answers if markup is not None]
    flat = [button.callback_data for row in markups[0].inline_keyboard for button in row]
    assert "admin_sec:amb" in flat
    assert "admin_sec:game" not in flat


def test_revoke_closes_open_wizard_and_denies_stale_button(tmp_path):
    from handlers.access.admin_caps import WIZARD_REVOKED_TEXT
    from tests.test_roles_phase8 import dispatch_callback, dispatch_message, _fresh_state

    _ready(tmp_path)
    _caps("game_manager", "moderate_amb")
    _run(db.add_staff(GAME_ID, "game_manager", ADMIN_ID))
    state = _fresh_state(GAME_ID)
    _run(state.set_state("AmbAppoint:waiting_for_person"))
    _caps("game_manager", "moderate_game")
    _result, event = dispatch_message(
        "Анна", GAME_ID, raw_state="AmbAppoint:waiting_for_person", state=state,
    )
    assert event.answers[-1][0] == WIZARD_REVOKED_TEXT
    assert _run(state.get_state()) is None
    _result, event = dispatch_callback("admin_amb_candidates", GAME_ID)
    assert event.answers[-1][0] == "Недостаточно прав"
    _result, event = dispatch_callback("ambc_take:10:candidates:0", GAME_ID)
    assert event.answers[-1][0] == "Недостаточно прав"


def test_expired_training_assignment_cannot_write(tmp_path):
    from tests.test_amb_candidates_34 import _seed
    from tests.test_roles_phase8 import dispatch_callback

    _ready(tmp_path)
    _caps("game_manager", "moderate_amb")
    _run(db.add_staff(GAME_ID, "game_manager", ADMIN_ID, expires_at="2020-01-01"))
    _seed(10, amb_status="candidate", city="spb")
    _result, event = dispatch_callback("ambc_take:10:candidates:0", GAME_ID)
    assert event.answers == []
    status = _run(db.get_user(10))["ambassador_status"]
    assert status == "candidate"


def test_neighbor_city_reads_and_writes_do_nothing(tmp_path, monkeypatch):
    from handlers.amb import admin_amb_candidates as h
    from handlers.amb import admin_amb_journal as journal
    from handlers.settings import admin_core
    from handlers.states import AmbAttach
    from tests.test_amb_candidates_34 import _amb_row, _cb, _new_state, _seed, _sql

    _ready(tmp_path)
    _seed(10, amb_status="candidate", city="spb", name="Нина")
    _seed(11, amb_status="active", city="spb", name="Пётр")

    async def moscow(_uid):
        return ("msk", ()), "Москва"

    monkeypatch.setattr(admin_core, "_admin_city_view", moscow)
    take = _cb("ambc_take:10:candidates:0")
    _run(h.take_person(take))
    assert take.answers[-1] == (h._STALE, True)
    assert _amb_row(10)[0] == "candidate"
    assert take.bot.sent == []

    card = _cb("ambc_card:10")
    _run(h.show_form_card(card))
    assert card.answers[-1] == (h._STALE, True)
    assert card.message.answers == []

    state = _new_state()
    _run(state.set_state(AmbAttach.waiting_confirm))
    _run(state.update_data(invitee_id=10, referrer_id=11))
    go = _cb("ambj_go")
    _run(journal.attach_go(go, state))
    assert go.answers[-1][0] == journal._STALE
    assert _sql("SELECT referrer_id FROM users WHERE telegram_id = ?", (10,))[0][0] in (None, 0)
    assert _run(state.get_state()) is None


def test_hub_and_guide_keep_amb_separate_from_game():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    hub = (root / "miniapp/static/js/screens/hub.js").read_text(encoding="utf-8")
    body = hub[hub.index("async function renderManagerHub"):hub.index("const HUB_MODE_KEY")]
    work = body[body.index("const workRows"):body.index("const settingsRows")]
    settings = body[body.index("const settingsRows"):body.index("const forumTiles")]
    assert '#/chat/amb' in work and 'cap: "moderate_amb"' in work
    amb_settings = settings[settings.index('title: "Амбассадоры"') - 80:settings.index("#/settings/row-amb")]
    assert 'cap: "settings"' in amb_settings and 'alsoCap: "moderate_amb"' in amb_settings
    assert "item.alsoCap" in body
    pointer = (root / "miniapp/static/js/screens/chat_pointer.js").read_text(encoding="utf-8")
    page = pointer[pointer.index("amb:"):pointer.index("};", pointer.index("amb:"))]
    assert "Кандидаты и команда" in page and "/admin" in page and "Амбассадоры" in page
    guide = (root / "docs/ADMIN_GUIDE.md").read_text(encoding="utf-8")
    assert "весь раздел «🤝 Амбассадоры»" not in guide
    assert "`moderate_amb`" in guide
    assert "Волны остаются у `moderate_game`" in guide
    assert "волны остаются здесь" not in guide


def test_same_city_take_still_works(tmp_path):
    from handlers.amb import admin_amb_candidates as h
    from tests.test_amb_candidates_34 import _amb_row, _cb, _seed

    _ready(tmp_path)
    _seed(10, amb_status="candidate", city="spb")
    cb = _cb("ambc_take:10:candidates:0")
    _run(h.take_person(cb))
    assert _amb_row(10)[0] == "active"
    assert cb.answers[-1][0] != h._STALE


def test_settings_catalog_is_gated(tmp_path):
    from handlers.access.admin_caps import DENIAL_TEXT
    from handlers.settings.admin_settings import amb_catalog_denied, settings_edit_start, settings_edit_value
    from handlers.settings.admin_settings_search import find
    from miniapp.deps import Principal
    from miniapp.routers.settings import BatchChange, SettingsBatchIn, _amb_hidden, settings_batch
    from tests.test_roles_phase8 import FakeCallback, _fresh_state

    _ready(tmp_path)
    _caps("reg_manager", "settings")
    _run(db.add_staff(SETTINGS_ID, "reg_manager", ADMIN_ID))
    _run(db.set_setting("ambassador_referral_coins", "5"))
    assert is_amb_catalog_key("ambassador_referral_coins")
    assert is_amb_catalog_key("ambassador_referral_coins__city__spb")
    assert not is_amb_catalog_key("event_name")
    assert _run(amb_catalog_denied(SETTINGS_ID, "ambassador_referral_coins"))
    assert not _run(amb_catalog_denied(ADMIN_ID, "ambassador_referral_coins"))

    state = _fresh_state(SETTINGS_ID)
    cb = FakeCallback("settings_edit:ambassador_referral_coins", user_id=SETTINGS_ID)
    _run(settings_edit_start(cb, state))
    assert cb.answers[-1] == (DENIAL_TEXT, True)
    assert _run(state.get_state()) is None

    _run(state.set_state("EditSetting:waiting_for_value"))
    _run(state.update_data(setting_key="ambassador_referral_coins"))

    class _Msg:
        def __init__(self):
            self.from_user = type("U", (), {"id": SETTINGS_ID})()
            self.text = "9"
            self.html_text = "9"
            self.answers = []

        async def answer(self, text, **_kw):
            self.answers.append(text)

    msg = _Msg()
    _run(settings_edit_value(msg, state))
    assert msg.answers == [DENIAL_TEXT]
    assert _run(db.get_setting("ambassador_referral_coins")) == "5"
    assert _run(state.get_state()) is None

    shown, _total = _run(find(SETTINGS_ID, "приглашённого"))
    assert all(not is_amb_catalog_key(item.key) for item in shown)

    principal = Principal(
        telegram_id=SETTINGS_ID, via="initdata", caps=frozenset({"settings"}), city=None,
    )
    body = SettingsBatchIn(changes=[BatchChange(key="ambassador_referral_coins", value="3")])
    with pytest.raises(HTTPException) as raised:
        _run(settings_batch(body, principal, principal))
    assert raised.value.status_code == 403
    assert _run(db.get_setting("ambassador_referral_coins")) == "5"
    assert _amb_hidden("ambassador_referral_coins", principal.caps)
    assert not _amb_hidden("event_name", principal.caps)

    only_amb = Principal(
        telegram_id=GAME_ID, via="initdata", caps=frozenset({"moderate_amb"}), city=None,
    )
    from miniapp.deps import require_cap
    with pytest.raises(HTTPException) as raised:
        require_cap("settings")(only_amb)
    assert raised.value.status_code == 403


def test_sheets_slot_and_participant_flows_stay_split(tmp_path):
    from handlers.access.admin_caps import required_capability
    from miniapp.deps import Principal
    from miniapp.routers.form import draft_ambassador
    from miniapp.routers.sheets_forms import SlotIn, _card, sheets_forms_slot
    from miniapp.routers.tasks import _ambassador_gate
    from tests._paths import REPO_ROOT

    _ready(tmp_path)
    hidden = _run(_card(SETTINGS_ID, caps=frozenset({"settings"})))
    assert [row["slot"] for row in hidden["slots"]] == ["registration", "delegation"]
    shown = _run(_card(SETTINGS_ID, caps=frozenset({"settings", "moderate_amb"})))
    assert "ambassador" in [row["slot"] for row in shown["slots"]]

    principal = Principal(
        telegram_id=SETTINGS_ID, via="initdata", caps=frozenset({"settings"}), city=None,
    )
    with pytest.raises(HTTPException) as raised:
        _run(sheets_forms_slot(SlotIn(slot="ambassador", form_id=1), principal, principal))
    assert raised.value.status_code == 403
    assert _run(db.get_setting("ambassador_form_id")) in (None, "")

    js = (REPO_ROOT / "miniapp" / "static" / "js" / "screens" / "sheets_forms.js").read_text(encoding="utf-8")
    assert "if (!row) continue;" in js
    assert required_capability(callback_data="admin_game_review") == "moderate_game"
    assert required_capability(callback_data="grev_approve:1") == "moderate_game"
    assert "moderate_amb" not in inspect.getsource(draft_ambassador)
    assert "moderate_amb" not in inspect.getsource(_ambassador_gate)
