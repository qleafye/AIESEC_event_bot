"""Проверка настроек и экранов на SQLite без отправки в Telegram."""
import asyncio
import html

from database import db
from services import reg_digest
from tests.test_reg_digest_260916 import _capture_notify
from tests.test_amb_candidates_34 import _ready, _sql, _seed, _cb, _buttons, _screen


def test_interest_list_read_only_scoped(tmp_path, monkeypatch):
    from handlers.amb import admin_amb_candidates as h, admin_amb_section as section
    from handlers.settings import admin_core
    from handlers.amb import amb_panel

    _ready(tmp_path)
    for tid in range(1, 15):
        _seed(tid, city="spb" if tid != 13 else "msk", status="pending", name=f"Member{tid:02}")
    _sql("UPDATE users SET is_ambassador_candidate = 1 WHERE telegram_id != 12")
    _sql("UPDATE users SET season='previous' WHERE telegram_id=14")
    async def view(uid):
        return ("spb", ()), "Петербург"
    async def city(uid):
        return "spb"
    monkeypatch.setattr(admin_core, "_admin_city_view", view)
    monkeypatch.setattr(amb_panel, "header_city", city)

    async def drive():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("amb_interest_label__city__spb", "Желающие <Да>")
        for setting in ["off", "on"]:
            await db.set_setting("amb_team_selection_enabled", setting)
            cb = _cb("admin_amb_candidates")
            assert not await section._section_off(cb)
            await h.show_candidates(cb)
            assert ("Желающие <Да>", "ambc:interested:0") in _buttons(_screen(cb)[1])
            assert await section._section_off(_cb("ambc_take:1")) == (setting == "off")
            for offset in (0, 10, 0):
                page = _cb(f"ambc:interested:{offset}")
                await h.candidates_page(page)
                text, kb = _screen(page)
                assert "&lt;Да&gt; (11)" in text and "на рассмотрении" in text
                assert ("Member11" if offset else "Member01") in text
                assert all(not data.startswith(("ambp:", "ambc_")) for _, data in _buttons(kb))
            export = _cb("ambc:interested:csv")
            await h.candidates_page(export)
            raw = export.message.documents[0][0].data.decode("utf-8-sig")
            assert raw.count("Member") == 11 and "Member11" in raw
            assert all(f"Member{i}" not in raw for i in (12, 13, 14))
        await db.set_setting("amb_interest_visible__city__spb", "off")
        hidden = _cb("ambc:interested:csv")
        await h.candidates_page(hidden)
        assert not hidden.message.documents and hidden.answers[-1][1]
    asyncio.run(drive())
    assert _sql("SELECT count(*) FROM users WHERE ambassador_status IS NOT NULL") == [(0,)]


def test_notification_format_respects_city_and_special_cases(tmp_path, monkeypatch):
    _ready(tmp_path)
    _seed(501, city="spb", status="pending", name="<Имя>")
    long_text = "<>&🎓" * 1500
    _sql("UPDATE users SET activity_count='0', expectations=? WHERE telegram_id=501", (long_text,))
    sent = _capture_notify(monkeypatch)
    async def go():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("reg_submit_notify_format__city__spb", "full")
        async def submit(city, **kw):
            await reg_digest.notify_application(None, telegram_id=501, admin_text="short", city_raw=city, **kw)
        await submit("spb")
        assert len(sent) > 2
        for part in sent:
            assert part["cap"] == "moderate_reg" and part["city"] == "spb"
            assert len(part["text"]) < 4096 and "<" not in part["text"]
        text = html.unescape("".join(p["text"] for p in sent).replace("Анкета · 501 (продолжение)\n", ""))
        assert long_text in text and "<Имя>" in text and ": 0" in text
        sent.clear()
        await submit("msk")
        await submit("spb", is_new=False)
        await submit("spb", reason="revert")
        await db.set_setting("pending_notify_mode", "instant")
        await submit("spb", auto_rejected=True)
        assert [p["text"] for p in sent] == ["short"] * 4
        await db.set_setting("reg_submit_notify_mode__city__spb", "digest")
        monkeypatch.setattr(reg_digest, "arm_digest_job", lambda *a, **kw: None)
        await submit("spb")
        assert len(sent) == 4 and len(await db.list_unsent_reg_digest("spb")) == 1
    asyncio.run(go())


def test_miniapp_settings_visibility(tmp_path):
    from tests.test_web_settings_parity import _setup, _items, _all, SETTINGS_MANAGER_SPB
    client = _setup(tmp_path)
    common = {"reg_channel_enabled", "reg_channel_label", "reg_channel_url", "reg_submit_notify_format"}
    interest = {"amb_interest_label", "amb_interest_visible"}
    with client:
        full = {item["key"] for item in _items(_all(client).json())}
        assert interest | common <= full
        limited = {item["key"] for item in _items(_all(client, user=SETTINGS_MANAGER_SPB).json())}
        assert not interest & limited


def test_new_boolean_answers_do_not_invent_negatives(tmp_path):
    from services.registration.reg_finalize import finalize_data, full_application_messages
    _ready(tmp_path)
    async def drive():
        for tid, answers in [(101, {}), (102, {"is_ambassador_candidate": False, "work_status": False})]:
            await finalize_data(tid, None, {"kind":"new", "answers":{"full_name":"Участник", **answers}})
            user = await db.get_user(tid)
            assert user["work_status"] == answers.get("work_status")
            assert user["is_ambassador_candidate"] == answers.get("is_ambassador_candidate")
            text = "".join(full_application_messages(user))
            assert ("Амбассадор: Нет" in text) == bool(answers)
    asyncio.run(drive())
