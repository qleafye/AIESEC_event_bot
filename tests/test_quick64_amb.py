"""WR-07/WR-08: один проверенный город списка и CSV; ответы «да» пока только Telegram."""
import asyncio
import csv
import io

from config import config
from database import amb_status_db, db
from handlers.access.admin_caps import DENIAL_TEXT
from tests.test_amb_candidates_34 import (
    ADMIN_ID, SEASON, _cb, _ready, _screen, _seed, _sql,
)

MANAGER = 77021


def _run(coro):
    return asyncio.run(coro)


def test_list_and_csv_keep_checked_city_after_switch(tmp_path, monkeypatch):
    """Город меняется после проверки права. Чужой город в список и CSV не попадает."""
    from handlers.amb import admin_amb_candidates as h
    from handlers.amb import amb_panel
    from handlers.access import admin_caps
    from handlers.settings import admin_core

    _ready(tmp_path)
    assert _run(db.add_staff(MANAGER, "city_lead", ADMIN_ID, city="spb")) is True
    _seed(201, city="spb", status="pending", amb_status="candidate", name="OwnCity")
    _seed(202, city="msk", status="pending", amb_status="candidate", name="OtherCity")
    _sql("UPDATE users SET is_ambassador_candidate = 1 WHERE telegram_id IN (201, 202)")

    state = {"flipped": False}
    seen = []
    real_caps = admin_caps.resolve_capabilities

    async def view(_uid):
        if state["flipped"]:
            return ("msk", ()), "Москва"
        return ("spb", ()), "Петербург"

    async def caps(uid, city=None):
        seen.append(city)
        state["flipped"] = True
        return await real_caps(uid, city=city)

    async def other_city(_uid):
        return "msk"

    monkeypatch.setattr(admin_core, "_admin_city_view", view)
    monkeypatch.setattr(h, "resolve_capabilities", caps)
    monkeypatch.setattr(amb_panel, "header_city", other_city)

    async def drive():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("amb_interest_visible__city__spb", "on")
        await db.set_setting("amb_interest_visible__city__msk", "off")
        state["flipped"] = False
        page = _cb("ambc:interested:0", uid=MANAGER)
        await h.candidates_page(page)
        text, _kb = _screen(page)
        assert "OwnCity" in text and "OtherCity" not in text
        assert h._INTEREST_SCOPE_NOTE in text
        assert DENIAL_TEXT not in text

        # Каждый запрос начинает со своего снимка и переключает город уже внутри проверки права.
        state["flipped"] = False
        interest = _cb("ambc:interested:csv", uid=MANAGER)
        await h.candidates_page(interest)
        assert interest.answers[-1] == (None, False)
        doc, caption = interest.message.documents[0]
        raw = doc.data.decode("utf-8-sig")
        assert "OwnCity" in raw and "OtherCity" not in raw
        assert h._INTEREST_SCOPE_NOTE in caption

        state["flipped"] = False
        team = _cb("ambc_csv", uid=MANAGER)
        await h.candidates_csv(team)
        document, team_caption = team.message.documents[-1]
        assert team_caption == "Амбассадоры и кандидаты: 1 человек"
        assert document.filename == "ambassadors_team.csv"
        team_raw = document.data.decode("utf-8-sig")
        team_rows = list(csv.reader(io.StringIO(team_raw), delimiter=";"))
        assert team_rows[0] == h.CSV_HEADERS
        assert [row[-1] for row in team_rows[1:]] == ["201"]
        assert "OwnCity" in team_raw and "OtherCity" not in team_raw
        assert seen == ["spb", "spb", "spb"]

        # Город уже сменён до входа в обработчик: это чужая область, файл не отдаём.
        later = _cb("ambc_csv", uid=MANAGER)
        await h.candidates_csv(later)
        assert later.answers[-1] == (DENIAL_TEXT, True)
        assert not later.message.documents
        assert seen[-1] == "msk"

    _run(drive())


def test_interest_csv_refuses_unchecked_city(tmp_path, monkeypatch):
    from handlers.amb import admin_amb_candidates as h
    from handlers.settings import admin_core

    _ready(tmp_path)
    assert _run(db.add_staff(MANAGER, "city_lead", ADMIN_ID, city="spb")) is True
    _seed(202, city="msk", status="pending", amb_status="candidate", name="OtherCity")
    _sql("UPDATE users SET is_ambassador_candidate = 1 WHERE telegram_id = 202")

    async def moscow(_uid):
        return ("msk", ()), "Москва"

    monkeypatch.setattr(admin_core, "_admin_city_view", moscow)

    async def drive():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("amb_interest_visible__city__msk", "on")
        page = _cb("ambc:interested:0", uid=MANAGER)
        await h.candidates_page(page)
        text, _kb = _screen(page)
        assert text == DENIAL_TEXT and "OtherCity" not in text
        export = _cb("ambc:interested:csv", uid=MANAGER)
        await h.candidates_page(export)
        assert export.answers[-1] == (DENIAL_TEXT, True)
        assert not export.message.documents

    _run(drive())


def test_interest_is_telegram_only_and_linked_account_once(tmp_path, monkeypatch):
    from handlers.amb import admin_amb_candidates as h
    from handlers.settings import admin_core

    _ready(tmp_path)
    _seed(301, city="spb", status="pending", name="OwnTg")
    _seed(302, city="spb", status="pending", name="Linked")
    _sql(
        "UPDATE users SET is_ambassador_candidate = 1 WHERE telegram_id IN (301, 302)"
    )

    async def view(_uid):
        return ("spb", ()), "Петербург"

    monkeypatch.setattr(admin_core, "_admin_city_view", view)

    async def drive():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("amb_interest_visible__city__spb", "on")
        await db.link_vk_account(302, 9302)
        await db.create_vk_user(9303, {
            "full_name": "VkOnly",
            "status": "pending",
            "event_city": "spb",
            "season": SEASON,
            "registration_date": "2026-09-01 00:00:00",
            "is_ambassador_candidate": 1,
        })
        scope = ("spb", ())
        listed = await amb_status_db.list_page(
            "interested", offset=0, limit=20, city_scope=scope, season=SEASON,
        )
        ids = [row["telegram_id"] for row in listed]
        assert ids.count(301) == 1 and ids.count(302) == 1
        assert all(row["telegram_id"] is not None for row in listed)
        exported = await amb_status_db.export_interest_rows(city_scope=scope, season=SEASON)
        assert [row["telegram_id"] for row in exported].count(302) == 1
        assert all(row.get("vk_id", None) is None for row in exported)

        page = _cb("ambc:interested:0")
        await h.candidates_page(page)
        text, _kb = _screen(page)
        assert text.count("OwnTg") == 1 and text.count("Linked") == 1
        assert "VkOnly" not in text and h._INTEREST_SCOPE_NOTE in text

        export = _cb("ambc:interested:csv")
        await h.candidates_page(export)
        raw = export.message.documents[0][0].data.decode("utf-8-sig")
        assert raw.count("Linked") == 1 and "OwnTg" in raw
        assert "VkOnly" not in raw and "9302" not in raw and "9303" not in raw
        assert "\n" in raw and "302" in raw.split("Linked")[1].splitlines()[0]
        vk_only = await db.get_vk_user(9303)
        assert vk_only["telegram_id"] is None and vk_only["vk_id"] == 9303

    _run(drive())
    assert config.ADMIN_IDS == [ADMIN_ID]
