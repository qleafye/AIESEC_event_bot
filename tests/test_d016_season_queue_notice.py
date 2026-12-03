"""D016: незакрытые заявки другого сезона остаются в очереди — это говорят до решения.

Мастер «Новый сезон» называет число до записи. Карточка Mini App (тот же
`card_payload`, что отдаёт GET /app/api/applications/next) и чат помечают
`users.season`, если он задан и не равен текущему: «⚠️ Прошлый сезон» и «сейчас».
`prev_season` — отдельный бейдж. Подтверждение «Принять всех» называет сезоны того
набора, который действие реально берёт, даже когда открыта заявка текущего сезона.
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
        "text": "⚠️ Прошлый сезон: Old — сейчас New",
    }
    assert notice.application_season_badge("New", "New") is None
    assert notice.application_season_badge("", "New") is None
    assert notice.application_season_badge("Old", "") is None
    assert notice.application_season_badge("Old", None) is None
    assert notice.application_season_badge(None, "New") is None
    legacy = notice.application_season_badge("legacy", "New")
    assert legacy["text"] == "⚠️ Прошлый сезон: прошлое событие — сейчас New"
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
    assert _badge(payload, "application_season")["text"] == "⚠️ Прошлый сезон: Old — сейчас New"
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
    assert text.splitlines()[1] == "⚠️ Прошлый сезон: Old &lt;b&gt; — сейчас New"
    assert text.find("Прошлый сезон") < text.find("👤")
    assert "<b>" not in text.splitlines()[1]
    assert "legacy" not in text

    msg = _msg("ignored")
    _run(admin_moderation._show_current_card(msg, _new_state()))
    shown = msg.answers[-1][0]
    assert shown.splitlines()[1] == "⚠️ Прошлый сезон: Old &lt;b&gt; — сейчас New"
    assert shown.find("Прошлый сезон") < shown.find("👤")
    assert "<b>" not in shown.splitlines()[1]


def test_chat_card_has_no_season_line_for_the_current_season(tmp_path):
    from handlers.applications.admin_modcard_render import build_card_text

    _ready(tmp_path, name="d016_chat_current.db")
    _seed(501, status="pending", name="Мария")
    text = _run(build_card_text(_run(db.get_user(501)), position=1, total=1)).text
    assert "Прошлый сезон" not in text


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
    assert chip["text"] == "⚠️ Прошлый сезон: Old — сейчас New"
    dumped = str(body)
    assert "Чужой город" not in dumped
    assert "960002" not in dumped

    later = client.get(
        "/app/api/applications/next", params={"offset": 1}, headers=_hdr(BOUND_REG_MANAGER_ID),
    ).json()
    assert later["application"]["telegram_id"] == 960003
    assert _badge(later, "application_season") is None
    assert _badge(later, "prev_season")["text"] == "🔁 Повторный: был(а) в Old"
    # Открыта заявка текущего сезона, а строка диалога всё равно про старую в этом городе.
    # Москва в счёт не входит: «Принять всех» этого менеджера её не берёт.
    assert later["approve_all_past_seasons"] == body["approve_all_past_seasons"] == [
        "⚠️ Прошлый сезон: Old — сейчас New · 1 заявка",
    ]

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
    assert body["approve_all_past_seasons"] == []
    assert "Прошлый сезон" not in str(body)


def test_chat_confirm_names_past_season_while_open_card_is_current(tmp_path):
    """Очередь открыта на участнике текущего сезона. Диалог «Одобрить все» всё равно
    называет прошлый сезон из того же набора, что appr_all_yes: город админа и Telegram.
    Чужой город, карточка только из ВК, walk-in, пустой сезон и prev_season в набор не входят.
    """
    import domain.cities as cities
    from handlers.applications import admin_moderation
    from tests.test_amb_candidates_34 import ADMIN_ID, FakeCallback, FakeMessage, _new_state

    _ready(tmp_path, name="d016_chat_confirm.db")
    _run(db.set_setting("event_season", "New & current"))
    _run(db.set_setting("event_city_enabled", "on"))
    _run(cities.set_admin_city(ADMIN_ID, "spb"))

    _seed(910, status="pending", city="spb", name="Обычный")
    _sql("UPDATE users SET season = ? WHERE telegram_id = 910", ("New & current",))
    _seed(911, status="pending", city="spb", name="Старая")
    _sql("UPDATE users SET season = ? WHERE telegram_id = 911", ("Old <2024>",))
    _seed(912, status="pending", city="spb", name="Без сезона")
    _sql("UPDATE users SET season = NULL WHERE telegram_id = 912")
    _seed(913, status="pending", city="spb", name="Возвращенец")
    _sql(
        "UPDATE users SET season = ?, prev_season = ? WHERE telegram_id = 913",
        ("New & current", "Returned-only"),
    )
    _seed(914, status="pending", city="spb", name="Стойка")
    _sql(
        "UPDATE users SET season = ?, onsite_kind = 'walkin' WHERE telegram_id = 914",
        ("Old <2024>",),
    )
    _seed(915, status="pending", city="msk", name="Чужой город")
    _sql("UPDATE users SET season = 'Foreign' WHERE telegram_id = 915")
    _sql(
        "INSERT INTO users (vk_id, full_name, status, season, event_city, registration_date) "
        "VALUES (88021, 'Только ВК', 'pending', 'Ancient', 'spb', '2026-01-01 00:00:09')"
    )

    before = _rows()
    msg = FakeMessage()
    _run(admin_moderation._show_current_card(msg, _new_state()))
    shown = msg.answers[-1][0]
    assert "Обычный" in shown
    assert "Прошлый сезон" not in shown

    cb = FakeCallback("appr_all", ADMIN_ID)
    _run(admin_moderation.appr_all_confirm(cb, _new_state()))
    text = cb.message.edits[-1][0]
    assert "Одобрить все 4 заявки" in text
    assert "Заявки других городов не будут затронуты." in text
    assert text.count("Прошлый сезон") == 1
    assert "⚠️ Прошлый сезон: Old &lt;2024&gt; — сейчас New &amp; current · 1 заявка" in text
    assert "<2024>" not in text
    for absent in ("Foreign", "Ancient", "Returned-only", "DoorOld", "legacy"):
        assert absent not in text
    assert _rows() == before


def test_miniapp_confirm_uses_approve_all_set_not_the_open_card(client):
    """Чипы трека и мессенджера оставляют на экране обычного участника. Строки диалога
    считают набор POST /applications/approve_all: город менеджера, все мессенджеры,
    без трека и без walk-in. Имена в JSON не экранированы — их рисует textContent.
    """
    import sqlite3

    from config import config

    _set("event_season", "New & current")
    _set("event_city_enabled", "on")
    _seed_user(
        961001, season="New & current", event_city="spb", full_name="Обычный",
        participant_type="short", prev_season="Returned-only",
        registration_date="2026-01-01 00:00:05",
    )
    _seed_user(
        961002, season="Old <2024>", event_city="spb", full_name="Старая полная",
        registration_date="2026-01-01 00:00:01",
    )
    _seed_user(
        961003, season="Foreign", event_city="msk", full_name="Чужой город",
        registration_date="2026-01-01 00:00:02",
    )
    _seed_user(
        961004, event_city="spb", full_name="Без сезона",
        registration_date="2026-01-01 00:00:03",
    )
    _seed_user(
        961005, season="legacy", event_city="spb", full_name="Штамп",
        registration_date="2026-01-01 00:00:04",
    )
    _seed_user(
        961006, season="DoorOld", event_city="spb", full_name="Стойка",
        registration_date="2026-01-01 00:00:06",
    )
    with sqlite3.connect(config.DB_PATH) as con:
        con.execute("UPDATE users SET vk_id = 777001 WHERE telegram_id = 961001")
        con.execute("UPDATE users SET onsite_kind = 'walkin' WHERE telegram_id = 961006")
        con.execute(
            "INSERT INTO users (vk_id, full_name, status, season, event_city, "
            "participant_type, registration_date) VALUES (88022, 'Только ВК', 'pending', "
            "'Ancient', 'spb', 'full', '2026-01-01 00:00:07')"
        )
        before = con.execute(
            "SELECT telegram_id, vk_id, status, season, onsite_kind FROM users "
            "ORDER BY COALESCE(telegram_id, 0), COALESCE(vk_id, 0)"
        ).fetchall()
        con.commit()

    body = client.get(
        "/app/api/applications/next",
        params={"track": "short", "messenger": "vk"},
        headers=_hdr(BOUND_REG_MANAGER_ID),
    ).json()
    assert body["remaining"] == 1
    assert body["application"]["telegram_id"] == 961001
    assert body["application"]["full_name"] == "Обычный"
    assert _badge(body, "application_season") is None
    assert "Returned-only" in _badge(body, "prev_season")["text"]
    assert body["approve_all_past_seasons"] == [
        "⚠️ Прошлый сезон: Ancient — сейчас New & current · 1 заявка",
        "⚠️ Прошлый сезон: Old <2024> — сейчас New & current · 1 заявка",
        "⚠️ Прошлый сезон: прошлое событие — сейчас New & current · 1 заявка",
    ]
    joined = "\n".join(body["approve_all_past_seasons"])
    assert "&lt;" not in joined and "&amp;" not in joined
    for absent in ("Foreign", "DoorOld", "Returned-only", "legacy"):
        assert absent not in joined

    with sqlite3.connect(config.DB_PATH) as con:
        after = con.execute(
            "SELECT telegram_id, vk_id, status, season, onsite_kind FROM users "
            "ORDER BY COALESCE(telegram_id, 0), COALESCE(vk_id, 0)"
        ).fetchall()
    assert after == before

    js = (REPO / "miniapp/static/js/screens/applications.js").read_text(encoding="utf-8")
    past = js.split("function showApproveAllPast", 1)[1].split("function openApproveAllConfirm", 1)[0]
    assert "text: line" in past
    assert "innerHTML" not in past
    opened = js.split("function openApproveAllConfirm", 1)[1].split("async function approveAll", 1)[0]
    assert "currentCard.approve_all_past_seasons" in opened
    keep = js.split("function openKeep", 1)[1].split("async function keepThis", 1)[0]
    assert 'approveAllPast.classList.add("hidden")' in keep
