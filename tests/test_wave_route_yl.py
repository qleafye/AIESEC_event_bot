"""Telegram-путь от конкурса приглашений до объявления итогов."""

import asyncio

from config import config
from database import db
from domain import cities
from handlers.game import admin_game_tasks, admin_game_wave_wizard, admin_game_waves, admin_gamification
from handlers.settings.admin_sections import build_section_keyboard
from tests import test_game_task_wizard_wave_32 as task_wizard
from tests.test_ambassador_waves_crud_32 import (
    ADMIN_ID, FakeCallback, FakeMessage, _kb_callbacks, _new_state, _ready,
)
from tests.test_roles_phase8 import dispatch_callback


def test_invitation_contest_route_from_ambassadors_to_results(tmp_path, monkeypatch):
    _ready(tmp_path)
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID, task_wizard.ADMIN_ID])
    starts, ends, reminders, published = [], [], [], []

    async def schedule_start(wave_id):
        starts.append(wave_id)

    monkeypatch.setattr(admin_game_waves, "schedule_wave_start_for_all", schedule_start)
    monkeypatch.setattr(admin_game_waves, "schedule_wave_end", lambda wid, _: ends.append(wid))
    monkeypatch.setattr(admin_game_waves, "schedule_task_deadline_reminder", lambda tid, _: reminders.append(tid))
    monkeypatch.setattr(admin_game_waves, "schedule_wave_results_broadcast", published.append)
    monkeypatch.setattr(admin_gamification, "_request_game_resync", lambda: None)
    monkeypatch.setattr(admin_gamification, "_safe_schedule_reminder", lambda *_: None)

    async def drive():
        await db.set_setting("event_city_enabled", "off")
        await db.set_setting("amb_team_selection_enabled", "off")
        menu = await build_section_keyboard("amb", ADMIN_ID)
        contest = next(b for row in menu.inline_keyboard for b in row if "Конкурс приглашений" in b.text)
        state = _new_state(ADMIN_ID)

        listing = FakeCallback(contest.callback_data)
        await admin_game_waves.show_wave_list(listing, state)
        text, kb = listing.message.edits[-1]
        assert "Панель менеджера" in text and "модуль городов выключен" in text
        assert "одобренные заявки" in text and "Волн пока нет" in text
        assert _kb_callbacks(kb)[0] == "wavenew"

        new = FakeCallback(_kb_callbacks(kb)[0])
        await admin_game_wave_wizard.wave_create_start(new, state)
        assert "Все города" in new.message.answers[-1][0]
        await admin_game_wave_wizard.wave_create_dates_step(FakeMessage("01.02.2099; 07.02.2099"), state)
        intro = FakeMessage("<b>Встречаемся &amp; приглашаем</b>")
        await admin_game_wave_wizard.wave_create_intro_step(intro, state)
        text, kb = intro.answers[-1]
        assert "7 дн." in text and "Запуск подтверждается отдельно" in text
        assert intro.html_text in text and not await db.list_waves()

        create = FakeCallback(_kb_callbacks(kb)[0])
        await admin_game_wave_wizard.wave_create_go(create, state)
        wave, = await db.list_waves()
        wave_id = wave["id"]
        text, kb = create.message.answers[-1]
        assert wave["state"] == "draft" and starts == []
        assert intro.html_text in text and "активное задание" in text
        assert _kb_callbacks(kb)[0] == "gtnew" and f"waveactivate:{wave_id}" not in _kb_callbacks(kb)

        # Пройти действующий мастер задания и выбрать в нём сохранённый черновик.
        task_state = _new_state(ADMIN_ID)
        pick = await task_wizard._a_drive_to_wave_step(task_state)
        wave_button = f"gtwave:{wave_id}"
        assert wave_button in _kb_callbacks(pick.message.answer_markups[-1])
        await admin_game_tasks.game_task_wave_step(FakeCallback(wave_button), task_state)
        await admin_game_tasks.game_task_audience_step(FakeCallback("gtaud:ambassadors"), task_state)
        await admin_gamification.game_task_deadline_step(FakeMessage("07.02.2099 18:00"), task_state)
        await admin_gamification.game_task_confirm(FakeCallback("gtconfirm"), task_state)
        task, = await db.list_wave_tasks(wave_id, active_only=True)

        card = FakeCallback(f"wave:{wave_id}")
        await admin_game_waves.show_wave_card(card, state)
        text, kb = card.message.edits[-1]
        assert "Баллов за приглашённого — 0" in text
        assert _kb_callbacks(kb)[0] == f"waveactivate:{wave_id}"
        await db.set_setting("ambassador_referral_coins", "15")

        activate = FakeCallback(_kb_callbacks(kb)[0])
        await admin_game_waves.wave_activate_confirm(activate, state)
        text, kb = activate.message.edits[-1]
        assert "01.02.2099 в 00:00 (мск)" in text and "приглашённого: 15" in text
        assert (await db.get_wave(wave_id))["state"] == "draft"

        go = FakeCallback(_kb_callbacks(kb)[0])
        await admin_game_waves.wave_activate_go(go, state)
        assert "старт запланирован" in go.message.edits[-1][0]
        await admin_game_waves.wave_activate_go(go, state)
        assert starts == ends == [wave_id]
        assert reminders == [task["id"]]

        await db.set_wave_state(wave_id, "closing", expected_state="active")
        await admin_game_waves.show_wave_card(card, state)
        text, kb = card.message.edits[-1]
        finish = FakeCallback(_kb_callbacks(kb)[0])
        await admin_game_waves.wave_finish_screen(finish, state)
        _, kb = finish.message.edits[-1]
        confirm = FakeCallback(_kb_callbacks(kb)[0])
        await admin_game_waves.wave_finish_confirm(confirm, state)
        text, kb = confirm.message.edits[-1]
        assert "Призы выдаёт организатор" in text and published == []
        announce = FakeCallback(_kb_callbacks(kb)[0])
        await admin_game_waves.wave_finish_go(announce, state)
        await admin_game_waves.wave_finish_go(announce, state)
        assert published == [wave_id]
        await admin_game_waves.show_wave_card(card, state)
        assert "итоги объявлены" in card.message.edits[-1][0]

    asyncio.run(drive())


def test_city_contest_keeps_configured_labels_and_does_not_offer_global_fix(tmp_path):
    _ready(tmp_path)
    city = cities.default_city_code()
    label = "Длинное название города & <название организатора>"

    async def drive():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting(f"city_label__{city}", label)
        await db.set_setting("ambassador_referral_coins", "50")
        await db.set_setting(cities.per_city_key("ambassador_referral_coins", city), "0")
        wave_id = await db.create_wave("2099-03-01 00:00:00", "2099-03-07 23:59:59", event_city=city)
        state = _new_state(ADMIN_ID)
        screen = FakeCallback(f"wave:{wave_id}")

        async def edit_unavailable(*_args, **_kwargs):
            raise OSError("edit temporarily unavailable")

        screen.message.edit_text = edit_unavailable
        await admin_game_waves.show_wave_card(screen, state)
        text, kb = screen.message.answers[-1]
        assert "Длинное название города &amp; &lt;название организатора&gt;" in text
        assert "проверьте городские ставки" in text and "admin_amb_points" not in _kb_callbacks(kb)

    asyncio.run(drive())


def test_contest_entry_requires_game_permission(tmp_path):
    _ready(tmp_path)
    manager = ADMIN_ID + 50
    asyncio.run(db.set_setting("role_caps_game_manager", "moderate_amb"))
    asyncio.run(db.add_staff(manager, "game_manager", ADMIN_ID))
    menu = asyncio.run(build_section_keyboard("amb", manager))
    assert "admin_game_waves" not in _kb_callbacks(menu)
    _, event = dispatch_callback("admin_game_waves", manager)
    assert event.answers[-1] == ("Недостаточно прав", True)
