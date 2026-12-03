"""D016: незакрытые заявки другого сезона остаются в очереди — это говорят до решения.

Мастер «Новый сезон» называет число до записи. Карточка Mini App (тот же
`card_payload`, что отдаёт GET /app/api/applications/next) и чат подписывают
`users.season`, если он задан и не равен текущему. `prev_season` — отдельный бейдж.
Скоуп города не отдаёт чужой счёт. Статусы, перенос и «Принять всех» не меняются.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from database import db
from miniapp import telegram_api
from services.applications import applications
from services.applications import season_queue_notice as notice
from tests._dbtpl import fast_init_db
from tests.test_amb_bulk_34 import _msg, _season_wizard
from tests.test_amb_candidates_34 import _ready, _seed, _sql
from tests.test_miniapp_applications import (
    BOUND_REG_MANAGER_ID,
    REG_MANAGER_ID,
    _seed_user,
)
from tests.test_miniapp_routes import _cfg, _client, _hdr, _seed as _seed_staff, _set, _use_tmp_db

REPO = Path(__file__).resolve().parents[1]


def _run(coro):
    return asyncio.run(coro)


def _badge(payload, kind):
    return next((b for b in payload["badges"] if b["kind"] == kind), None)


class _FakeBotApi:
    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "getUserProfilePhotos":
            return httpx.Response(200, json={"ok": True, "result": {"total_count": 0, "photos": []}})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    fake = _FakeBotApi()
    monkeypatch.setattr(
        telegram_api, "_make_client",
        lambda cfg, timeout: httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)),
    )


@pytest.fixture
def client(tmp_path):
    db_path = _use_tmp_db(tmp_path, "d016_applications.db")
    _seed_staff(
        staff=[
            (REG_MANAGER_ID, "reg_manager", None),
            (BOUND_REG_MANAGER_ID, "reg_manager", "spb"),
        ],
        settings={"miniapp_enabled": "on", "event_name": "форума YouLead"},
    )
    return _client(_cfg(db_path))


# ── чип сезона заявки (не prev_season) ──────────────────────────────────────────────────

def test_badge_names_own_season_only_when_it_differs():
    assert notice.application_season_badge("Old", "New") == {
        "kind": "application_season",
        "text": "Сезон заявки: Old",
    }
    assert notice.application_season_badge("New", "New") is None
    assert notice.application_season_badge("", "New") is None
    assert notice.application_season_badge("Old", "") is None
    assert notice.application_season_badge("Old", None) is None
    assert notice.application_season_badge(None, "New") is None
    legacy = notice.application_season_badge("legacy", "New")
    assert legacy["text"] == "Сезон заявки: прошлое событие"
    assert "legacy" not in legacy["text"]


def test_card_payload_does_not_read_prev_season_as_application_season(tmp_path):
    from config import config
    config.DB_PATH = str(tmp_path / "d016_card.db")
    fast_init_db()
    _run(db.set_setting("event_season", "New"))
    _run(db.add_user({
        "telegram_id": 810, "full_name": "Возвращенец", "season": "New",
        "prev_season": "Old", "registration_date": "2026-01-01 00:00:01",
    }))
    _run(db.set_user_status(810, "pending"))
    payload = _run(applications.card_payload(_run(db.get_user(810))))
    assert _badge(payload, "application_season") is None
    assert _badge(payload, "prev_season")["text"] == "🔁 Повторный: был(а) в Old"

    _run(db.add_user({
        "telegram_id": 811, "full_name": "Старая", "season": "Old",
        "prev_season": "Ancient", "registration_date": "2026-01-01 00:00:02",
    }))
    payload = _run(applications.card_payload(_run(db.get_user(811))))
    assert _badge(payload, "application_season")["text"] == "Сезон заявки: Old"
    assert _badge(payload, "prev_season")["text"] == "🔁 Повторный: был(а) в Ancient"
    kinds = [b["kind"] for b in payload["badges"]]
    assert kinds.index("application_season") < kinds.index("prev_season")


def test_card_payload_silent_when_current_season_unset(tmp_path):
    from config import config
    config.DB_PATH = str(tmp_path / "d016_card_empty.db")
    fast_init_db()
    _run(db.add_user({
        "telegram_id": 812, "full_name": "Без сезона события", "season": "Old",
        "registration_date": "2026-01-01 00:00:01",
    }))
    payload = _run(applications.card_payload(_run(db.get_user(812))))
    assert _badge(payload, "application_season") is None


# ── чат: строка видна до имени и кнопок ─────────────────────────────────────────────────

def test_chat_card_prints_season_above_the_name(tmp_path):
    from handlers.applications import admin_moderation
    from handlers.applications.admin_modcard_render import build_card_text
    from tests.test_amb_candidates_34 import _new_state

    _ready(tmp_path, name="d016_chat.db")
    _run(db.set_setting("event_season", "New"))
    _seed(500, status="pending", name="Иван <Петров>")
    _sql("UPDATE users SET season = ? WHERE telegram_id = 500", ("Old <b>",))
    user = _run(db.get_user(500))
    text = _run(build_card_text(user, position=1, total=1)).text
    assert text.splitlines()[1] == "Сезон заявки: Old &lt;b&gt;"
    assert text.find("Сезон заявки:") < text.find("👤")
    assert "legacy" not in text

    msg = _msg("ignored")
    _run(admin_moderation._show_current_card(msg, _new_state()))
    shown = msg.answers[-1][0]
    assert shown.splitlines()[1] == "Сезон заявки: Old &lt;b&gt;"
    assert shown.find("Сезон заявки:") < shown.find("👤")


def test_chat_card_has_no_season_line_for_the_current_season(tmp_path):
    from handlers.applications.admin_modcard_render import build_card_text

    _ready(tmp_path, name="d016_chat_current.db")
    _seed(501, status="pending", name="Мария")
    text = _run(build_card_text(_run(db.get_user(501)), position=1, total=1)).text
    assert "Сезон заявки" not in text


# ── мастер: число до записи, без ложной строки ──────────────────────────────────────────

def _rows():
    return _sql(
        "SELECT telegram_id, status, season, prev_season, event_city, onsite_kind "
        "FROM users ORDER BY telegram_id"
    )


def test_season_wizard_warns_before_write_and_does_not_touch_rows(tmp_path):
    from handlers.cities import admin_cities

    state = _season_wizard(tmp_path, n_amb=0)
    _seed(701, status="pending", city="spb")
    _seed(702, status="pending", city="msk")
    _seed(703, status="approved", city="spb")
    _seed(704, status="pending", city="spb")
    _sql("UPDATE users SET season = 'Ancient' WHERE telegram_id = 704")
    _seed(705, status="pending", city="spb")
    _sql("UPDATE users SET season = 'RT27', prev_season = 'RT26' WHERE telegram_id = 705")
    _seed(706, status="pending", city="spb")
    _sql("UPDATE users SET onsite_kind = 'walkin' WHERE telegram_id = 706")
    _seed(707, status="pending", city="spb")
    _sql("UPDATE users SET season = NULL WHERE telegram_id = 707")

    before = _rows()
    msg = _msg("RT27")
    _run(admin_cities.season_reset_name_step(msg, state))
    text = msg.answers[-1][0]
    assert "Сезон «RT26»: 2 незакрытые заявки останутся в рабочей очереди." in text
    assert "Групповое «Принять всех» их тоже берёт." in text
    assert "Ancient" not in text
    assert _run(db.get_setting("event_season")) == "RT26"
    assert _rows() == before


def test_season_wizard_no_warning_without_old_season_or_old_applications(tmp_path):
    from handlers.cities import admin_cities
    from handlers.states import SeasonReset

    state = _season_wizard(tmp_path, n_amb=0)
    msg = _msg("RT27")
    _run(admin_cities.season_reset_name_step(msg, state))
    assert "рабочей очереди" not in msg.answers[-1][0]

    _run(state.set_state(SeasonReset.naming))
    _run(state.update_data(season_old=""))
    _seed(708, status="pending", city="spb")
    _sql("UPDATE users SET season = 'Old' WHERE telegram_id = 708")
    msg2 = _msg("RT27")
    _run(admin_cities.season_reset_name_step(msg2, state))
    assert "рабочей очереди" not in msg2.answers[-1][0]
    assert "Old" not in msg2.answers[-1][0]

    _run(state.update_data(season_old="RT26", season_new=None))
    msg3 = _msg("RT26")
    _run(admin_cities.season_reset_name_step(msg3, state))
    assert "рабочей очереди" not in msg3.answers[-1][0]


def test_unclosed_count_stays_inside_city_scope(tmp_path):
    _ready(tmp_path, name="d016_scope.db")
    _seed(801, status="pending", city="spb")
    _seed(802, status="pending", city="msk")
    assert _run(db.count_unclosed_applications_of_season("RT26", city_scope=("spb", ()))) == 1
    assert _run(db.count_unclosed_applications_of_season("RT26", city_scope=("msk", ()))) == 1
    assert _run(db.count_unclosed_applications_of_season("RT26")) == 2
    assert _run(db.count_unclosed_applications_of_season("")) == 0
    assert _run(db.count_unclosed_applications_of_season(None)) == 0
    html_one = _run(notice.season_change_warning_html(
        "RT26", "RT27", city_scope=("spb", ()),
    ))
    assert "Сезон «RT26»: 1 незакрытая заявка останется в рабочей очереди." in html_one
    assert "msk" not in html_one.lower()


def test_mass_approve_still_takes_the_other_season(tmp_path):
    _ready(tmp_path, name="d016_mass.db")
    _seed(901, status="pending")
    _sql("UPDATE users SET season = 'Old' WHERE telegram_id = 901")
    _seed(902, status="approved")
    flipped = _run(db.approve_all_pending())
    assert 901 in flipped
    assert 902 not in flipped
    assert _sql("SELECT status, season FROM users WHERE telegram_id = 901") == [("approved", "Old")]


# ── GET /app/api/applications/next: чип на карточке, чужой город не в счёте ─────────────

def test_next_shows_other_season_on_the_card_before_decide(client):
    _set("event_season", "New")
    _set("event_city_enabled", "on")
    _seed_user(
        960001, season="Old", event_city="spb", full_name="Старая заявка",
        registration_date="2026-01-01 00:00:01",
    )
    _seed_user(
        960002, season="Old", event_city="msk", full_name="Чужой город",
        registration_date="2026-01-01 00:00:02",
    )
    _seed_user(
        960003, season="New", event_city="spb", full_name="Текущая заявка",
        prev_season="Old", registration_date="2026-01-01 00:00:03",
    )
    body = client.get("/app/api/applications/next", headers=_hdr(BOUND_REG_MANAGER_ID)).json()
    assert body["remaining"] == 2
    assert body["application"]["telegram_id"] == 960001
    assert body["application"]["full_name"] == "Старая заявка"
    chip = _badge(body, "application_season")
    assert chip["text"] == "Сезон заявки: Old"
    dumped = str(body)
    assert "Чужой город" not in dumped
    assert "960002" not in dumped

    later = client.get(
        "/app/api/applications/next", params={"offset": 1}, headers=_hdr(BOUND_REG_MANAGER_ID),
    ).json()
    assert later["application"]["telegram_id"] == 960003
    assert _badge(later, "application_season") is None
    assert _badge(later, "prev_season")["text"] == "🔁 Повторный: был(а) в Old"

    js = (REPO / "miniapp/static/js/screens/applications.js").read_text(encoding="utf-8")
    draw = js.split("function draw(card)", 1)[1].split("async function load()", 1)[0]
    assert "text: b.text" in draw
    assert draw.find("appl-badges") < draw.find("appl-decide-row")
    assert draw.find("appl-badges") < draw.find("appl-decide approve")


def test_next_no_season_chip_when_event_season_empty(client):
    _set("event_city_enabled", "on")
    _seed_user(
        960010, season="Old", event_city="spb", full_name="Без текущего",
        registration_date="2026-01-01 00:00:01",
    )
    body = client.get("/app/api/applications/next", headers=_hdr(BOUND_REG_MANAGER_ID)).json()
    assert body["remaining"] == 1
    assert _badge(body, "application_season") is None
    assert "Сезон заявки" not in str(body)
