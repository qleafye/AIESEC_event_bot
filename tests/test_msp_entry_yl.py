"""Независимые регистрации в настоящем Dispatcher с перезапуском SQLite FSM."""
import asyncio
import sys
from types import ModuleType, SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from database import db, survey_db
from domain.regform.engine import REG_DEFAULTS
from handlers.states import Registration
from tests.test_payment_file_paths_yl import session
from tests.test_upload_guard_yl import OWNER, PAYER, _update, store


@pytest.fixture
def election(store, monkeypatch):
    async def create():
        await db.set_setting("event_type", "conference")
        await db.set_setting("event_season", "NatCo27")
        pid = await survey_db.create_survey_draft("Регистрация на выборы", OWNER)
        q1 = await survey_db.add_survey_question(pid, "text", "ЛК")
        await survey_db.update_survey_question_text(q1, "Название ЛК")
        q2 = await survey_db.add_survey_question(pid, "scale", "Оцени доступность расписания")
        await db.set_poll_status(pid, "open")
        return SimpleNamespace(pid=pid, text=q1, scale=q2)

    form = asyncio.run(create())

    async def active():
        poll = await db.get_poll(form.pid)
        if (poll["status"] == "open" and await db.get_setting("event_season") == "NatCo27"
                and await db.get_setting("event_type") == "conference"):
            return form.pid
        return None

    async def bound(poll_id):
        return poll_id == form.pid

    api = ModuleType("services.comms.msp_forms")
    api.active_msp = active
    api.is_msp = bound
    monkeypatch.setitem(sys.modules, api.__name__, api)
    return form


def links(world):
    rows = world.bot.last_markup(PAYER).inline_keyboard
    return {btn.text: parse_qs(urlparse(btn.url).query)["start"][0] for row in rows for btn in row}


async def start(world, route):
    await world.send(PAYER, "/start " + route)


async def finish_election(world, form):
    await world.send(PAYER, "Москва")
    await world.tap(PAYER, f"sv:n:{form.scale}:4")
    assert [a["value"] for a in await survey_db.list_survey_answers(form.pid)] == ["Москва", 4]
    assert (await survey_db.get_survey_progress(form.pid, PAYER))["state"] == "done"
    assert "/start" in world.bot.texts_to(PAYER)[-1]


async def short_conference():
    for key in REG_DEFAULTS:
        await db.set_setting(key, "off")
    for key, value in {
        "event_city_enabled": "off", "party_enabled": "off", "registration_mode": "full",
        "full_approval": "auto", "payment_enabled": "off", "delegate_lang_ask_on_start": "off",
    }.items():
        await db.set_setting(key, value)


def test_elections_then_conference_and_restart(store, election, monkeypatch):
    async def run():
        await short_conference()
        async with session(store, monkeypatch) as (world, state):
            await world.send(PAYER, "/start")
            choices = links(world)
            await start(world, choices["Выборы МСП · бесплатно"])
            assert "Название ЛК" in world.bot.texts_to(PAYER)[-1]
            assert await db.get_user(PAYER) is None
            assert await db.get_reg_draft(PAYER) is None
        async with session(store, monkeypatch) as (world, state):
            await world.send(PAYER, "/start")
            assert "анкета не завершена" in world.bot.texts_to(PAYER)[-1]
            await start(world, choices["Выборы МСП · бесплатно"])
            await finish_election(world, election)
            assert await db.get_user(PAYER) is None
            await start(world, choices["Выборы МСП · бесплатно"])
            assert "зарегистрирован" in world.bot.texts_to(PAYER)[-1]
            await start(world, choices["Конференция · по тарифу"])
            assert await state.get_state() == Registration.full_name.state, world.bot.texts_to(PAYER)
            await world.send(PAYER, "Иванова Анна Петровна")
            assert (await db.get_user(PAYER))["full_name"] == "Иванова Анна Петровна"
            await world.send(PAYER, "/start")
            assert "регистрация завершена" in world.bot.texts_to(PAYER)[-1]
            assert "заявка одобрена" in world.bot.texts_to(PAYER)[-1]
    asyncio.run(run())


def test_conference_draft_and_paid_entry(store, election, monkeypatch):
    async def run():
        await short_conference()
        async with session(store, monkeypatch) as (world, state):
            await world.send(PAYER, "/start src_partners")
            assert await state.get_state() == Registration.full_name.state
            draft = await db.get_reg_draft(PAYER)
            data = await state.get_data()
            await world.send(PAYER, "/start")
            assert "анкета не завершена" in world.bot.texts_to(PAYER)[-1]
            await start(world, links(world)["Выборы МСП · бесплатно"])
            assert "Открыта анкета конференции" in world.bot.texts_to(PAYER)[-1]
            assert await state.get_state() == Registration.full_name.state and await state.get_data() == data
            assert await db.get_reg_draft(PAYER) == draft
            await world.send(PAYER, "Семёнов Иван Петрович")
            assert await survey_db.list_survey_answers(election.pid) == []
            assert (await db.get_user(PAYER))["source"] == "partners"
            assert await db.update_payment_status(PAYER, "receipt_sent") == 1
            assert await db.update_payment_status(PAYER, "paid") == 1
            await world.send(PAYER, "/start")
            assert "оплата подтверждена" in world.bot.texts_to(PAYER)[-1]
            await start(world, links(world)["Выборы МСП · бесплатно"])
            await finish_election(world, election)
            assert (await db.get_user(PAYER))["payment_status"] == "paid"
    asyncio.run(run())


@pytest.mark.parametrize("with_receipt", [True, False])
def test_receipt_survives_election_entry_and_restart(store, election, monkeypatch, with_receipt):
    async def run():
        await db.add_user({"telegram_id": PAYER, "registration_date": "2026-12-22",
                           "season": "NatCo27", "full_name": "Плательщик", "payment_status": "not_paid"})
        await db.set_user_status(PAYER, "approved")
        await db.set_setting("payment_enabled", "on")
        await db.set_setting("payment_requisites", "Тестовые реквизиты")
        await db.set_setting("payment_options", "Конференция|100|full")
        async with session(store, monkeypatch) as (world, state):
            await world.send(PAYER, "💳 Оплата")
            later = world.bot.last_markup(PAYER).inline_keyboard[-1][0].callback_data
            form = await state.storage.get_form(state.key)
            assert form.state == Registration.receipt_upload.state
            await world.send(PAYER, "/start")
            choices = links(world)
            assert "ожидается чек" in world.bot.texts_to(PAYER)[-1]
            for route in choices.values():
                await start(world, route)
                assert "Оплачу позже" in world.bot.texts_to(PAYER)[-1]
            assert form == await state.storage.get_form(state.key)
        async with session(store, monkeypatch) as (world, state):
            await start(world, choices["Выборы МСП · бесплатно"])
            assert form == await state.storage.get_form(state.key)
            await world.send(PAYER, "Текст вместо чека")
            assert await survey_db.get_survey_progress(election.pid, PAYER) is None
            if with_receipt:
                await world.dp.feed_update(world.bot, _update("pdf", "учебный-чек", 100, 7822))
                assert (await db.get_user(PAYER))["receipt_file_id"] == "учебный-чек"
            else:
                await world.tap(PAYER, later)
                assert await state.get_state() is None
                assert (await db.get_user(PAYER))["payment_status"] == "not_paid"
            await start(world, choices["Выборы МСП · бесплатно"])
            await finish_election(world, election)
    asyncio.run(run())


@pytest.mark.parametrize("change", ["closed", "season"])
def test_stale_question_and_link(store, election, monkeypatch, change):
    async def run():
        async with session(store, monkeypatch) as (world, state):
            link = f"survey_{election.pid}"
            await start(world, link)
            if change == "closed":
                await db.set_poll_status(election.pid, "closed")
            else:
                await db.set_setting("event_season", "Следующий сезон")
            await world.send(PAYER, "устаревший ответ")
            await world.tap(PAYER, f"sv:k:{election.text}")
            assert "закрыта" in world.bot.alerts()[-1]
            await start(world, link)
            assert "закрыта" in world.bot.texts_to(PAYER)[-1]
            assert await survey_db.list_survey_answers(election.pid) == []
    asyncio.run(run())


def test_switch_surveys_without_mixing_text(store, election, monkeypatch):
    async def run():
        other = await survey_db.create_survey_draft("Бытовые вопросы", OWNER)
        await survey_db.add_survey_question(other, "text", "Пожелания к питанию")
        await db.set_poll_status(other, "open")
        async with session(store, monkeypatch) as (world, state):
            route = f"survey_{election.pid}"
            await start(world, route)
            await start(world, f"survey_{other}")
            assert "Пожелания к питанию" in world.bot.texts_to(PAYER)[-1]
            await start(world, route)
            assert "другого опроса" in world.bot.texts_to(PAYER)[-1]
            await world.send(PAYER, "Без орехов")
            assert [a["value"] for a in await survey_db.list_survey_answers(other)] == ["Без орехов"]
            assert await survey_db.list_survey_answers(election.pid) == []
            await start(world, route)
            await finish_election(world, election)
    asyncio.run(run())


def test_election_wait_pauses_for_conference_link(store, election, monkeypatch):
    async def run():
        await short_conference()
        async with session(store, monkeypatch) as (world, state):
            route = f"survey_{election.pid}"
            await start(world, route)
            await start(world, "src_conference")
            assert await state.get_state() == Registration.full_name.state
            await world.tap(PAYER, f"sv:k:{election.text}")
            assert "Открыта анкета конференции" in world.bot.alerts()[-1]
            await world.send(PAYER, "Иванова Анна Петровна")
            assert (await db.get_user(PAYER))["source"] == "conference"
            assert await survey_db.get_survey_wait(PAYER) is None
            await world.send(PAYER, "Посторонний текст")
            assert await survey_db.list_survey_answers(election.pid) == []
            await start(world, route)
            await finish_election(world, election)
    asyncio.run(run())


def test_disabled_and_ordinary_survey_keep_their_own_routes(store, election, monkeypatch):
    async def run():
        await short_conference()
        await db.set_setting("event_type", "forum")
        survey = await survey_db.create_survey_draft("Обычный опрос", OWNER)
        await survey_db.add_survey_question(survey, "text", "Пожелания к программе")
        await db.set_poll_status(survey, "open")
        async with session(store, monkeypatch) as (world, state):
            await world.send(PAYER, "/start")
            assert await state.get_state() == Registration.full_name.state
            assert not any("Выборы МСП" in msg for msg in world.bot.texts_to(PAYER))
            await start(world, f"survey_{election.pid}")
            assert "закрыта" in world.bot.texts_to(PAYER)[-1]
            assert await state.get_state() == Registration.full_name.state
            await start(world, f"survey_{survey}")
            assert await state.get_state() is None
            await world.send(PAYER, "Больше обсуждений")
            assert [a["value"] for a in await survey_db.list_survey_answers(survey)] == ["Больше обсуждений"]
    asyncio.run(run())


def test_menu_and_restart_preserve_followup_question(store, election, monkeypatch):
    async def run():
        qid = await survey_db.add_survey_question(election.pid, "single", "Как приедешь?", options=[
            {"t": "С группой", "more": "Сколько человек?"}])
        route = f"survey_{election.pid}"
        async with session(store, monkeypatch) as (world, state):
            await start(world, route)
            await world.send(PAYER, "Москва")
            await world.tap(PAYER, f"sv:n:{election.scale}:4")
            await world.tap(PAYER, f"sv:o:{qid}:0")
            assert "Сколько человек?" in world.bot.texts_to(PAYER)[-1]
            await world.send(PAYER, "/start")
            assert await survey_db.get_survey_wait(PAYER) is None
        async with session(store, monkeypatch) as (world, state):
            await world.tap(PAYER, f"sv:n:{election.scale}:4")
            assert "Сколько человек?" in world.bot.texts_to(PAYER)[-1]
            await world.send(PAYER, "Трое")
            answers = await survey_db.list_survey_answers(election.pid)
            assert [(a["sub"], a["value"]) for a in answers if a["question_id"] == qid] == [
                ("", 0), ("m0", "Трое")]
    asyncio.run(run())


def test_elections_with_saved_conference_draft(store, election, monkeypatch):
    async def run():
        await short_conference()
        await db.set_setting("reg_q_email", "on")
        await db.upsert_reg_draft(PAYER, kind="new", source="bot", step="email", participant_type="full",
                                  patch={"full_name": "Иванова Анна Петровна"})
        draft = await db.get_reg_draft(PAYER)
        async with session(store, monkeypatch) as (world, state):
            await world.send(PAYER, "/start")
            choices = links(world)
            assert "анкета не завершена" in world.bot.texts_to(PAYER)[-1]
            await start(world, choices["Выборы МСП · бесплатно"])
            await finish_election(world, election)
            assert await db.get_reg_draft(PAYER) == draft
            await start(world, choices["Конференция · по тарифу"])
            button = world.bot.last_markup(PAYER).inline_keyboard[0][0]
            assert button.callback_data == "reg_resume:continue"
            await world.tap(PAYER, button.callback_data)
            assert await state.get_state() == Registration.email.state
            assert (await state.get_data())["full_name"] == draft["answers"]["full_name"]
    asyncio.run(run())
