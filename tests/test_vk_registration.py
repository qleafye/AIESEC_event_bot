"""Анкета ВК: тот же движок, пустой telegram_id, до сдачи не одобрена."""
import asyncio
import json

import aiosqlite
import pytest

from config import config
from database import db
from handlers.vk.vk_bot import handle_vk_message
from handlers.vk.vk_registration import process_vk_registration_step, start_vk_registration
from keyboards.vk_builders import vk_start_keyboard
from services.vk.vk_fsm import get_vk_fsm_data, get_vk_fsm_state, set_vk_fsm_data, set_vk_fsm_state


def _use_tmp_db(tmp_path):
    config.DB_PATH = str(tmp_path / "vk_reg.db")


def _capture(monkeypatch):
    sent = []

    async def _send(vk_id, text, keyboard_json=None):
        sent.append((vk_id, text, keyboard_json))

    monkeypatch.setattr("handlers.vk.vk_registration.send_vk_message", _send)
    return sent


def _gate(monkeypatch, kind="go", code=None):
    async def _city_gate(_event_city):
        return kind, code

    monkeypatch.setattr("handlers.vk.vk_registration.city_gate", _city_gate)


def _steps(monkeypatch, steps):
    async def _enabled(_answers, _city):
        return list(steps)

    monkeypatch.setattr("handlers.vk.vk_registration.enabled_steps", _enabled)


def _goal_options(monkeypatch, labels):
    async def _options(step, _city):
        if step == "goal":
            return list(labels)
        return []

    monkeypatch.setattr("handlers.vk.vk_registration.options", _options)


def _flow(monkeypatch, screens):
    async def _pre(_answers, _meta):
        return list(screens)

    monkeypatch.setattr("handlers.vk.vk_registration.pre_flow", _pre)


def test_start_asks_full_name_not_age(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    _steps(monkeypatch, ["age"])

    asyncio.run(start_vk_registration(7))

    assert asyncio.run(get_vk_fsm_state(7)) == "full_name"
    assert "ФИО" in sent[-1][1]
    assert asyncio.run(db.get_vk_user(7)) is None


def test_short_name_stays_on_full_name(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    _steps(monkeypatch, ["age"])
    asyncio.run(start_vk_registration(7))

    asyncio.run(process_vk_registration_step(7, "Иван"))

    assert asyncio.run(get_vk_fsm_state(7)) == "full_name"
    assert "ФИО" in sent[-1][1]
    assert asyncio.run(db.get_vk_user(7)) is None


def test_name_then_next_engine_step_is_not_approved(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    _steps(monkeypatch, ["age"])
    asyncio.run(start_vk_registration(7))

    asyncio.run(process_vk_registration_step(7, "Иван Иванов"))

    row = asyncio.run(db.get_vk_user(7))
    assert asyncio.run(get_vk_fsm_state(7)) == "age"
    assert row["full_name"] == "Иван Иванов"
    assert row["telegram_id"] is None
    assert row["status"] is None
    assert row["vk_id"] == 7


def test_empty_form_submits_pending(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    _steps(monkeypatch, [])
    asyncio.run(start_vk_registration(7))

    asyncio.run(process_vk_registration_step(7, "Иван Иванов"))

    row = asyncio.run(db.get_vk_user(7))
    assert row["status"] == "pending"
    assert not row["vk_username"]
    assert row["telegram_id"] is None
    assert row["registration_date"]
    assert asyncio.run(get_vk_fsm_state(7)) is None
    assert "отправлена" in sent[-1][1]


def test_pending_start_does_not_open_second_card(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    asyncio.run(db.create_vk_user(7, {"status": "pending", "full_name": "Иван Иванов"}))

    asyncio.run(handle_vk_message(7, "/start ref"))

    assert "уже есть" in sent[-1][1]
    assert asyncio.run(get_vk_fsm_state(7)) is None
    assert asyncio.run(db.get_vk_user(7))["status"] == "pending"


def test_no_state_tells_how_to_start(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)

    asyncio.run(process_vk_registration_step(7, "просто текст"))

    assert sent == [(
        7,
        "Нажмите кнопку „Начать“ или напишите „Начать“, чтобы заполнить анкету.",
        vk_start_keyboard(),
    )]


def test_start_word_on_open_step_is_answer(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    _steps(monkeypatch, ["age"])
    asyncio.run(start_vk_registration(7))
    sent.clear()

    asyncio.run(handle_vk_message(7, "Начать"))

    assert asyncio.run(get_vk_fsm_state(7)) == "full_name"
    assert sent == [(7, "Укажи ФИО полностью (минимум фамилию и имя).", None)]
    assert asyncio.run(db.get_vk_user(7)) is None


def test_city_fork_stores_chosen_city(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch, "fork", None)
    _flow(monkeypatch, [])
    _steps(monkeypatch, [])

    async def _options():
        return [{"code": "msk", "label": "Москва"}]

    async def _valid(code):
        return ("msk", None) if code == "msk" else (None, "Некорректный выбор.")

    monkeypatch.setattr("handlers.vk.vk_registration.city_fork_options", _options)
    monkeypatch.setattr("handlers.vk.vk_registration.validate_city_choice", _valid)

    asyncio.run(start_vk_registration(7))
    assert "Москва" in sent[-1][1]
    assert asyncio.run(get_vk_fsm_state(7)) == "city_fork"

    asyncio.run(process_vk_registration_step(7, "Москва"))

    row = asyncio.run(db.get_vk_user(7))
    assert row["event_city"] == "msk"
    assert row["status"] is None
    assert row["telegram_id"] is None
    assert asyncio.run(get_vk_fsm_state(7)) == "full_name"


def test_closed_city_does_not_create_card(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch, "all_closed", None)

    asyncio.run(start_vk_registration(7))

    assert "закрыт" in sent[-1][1].lower()
    assert asyncio.run(db.get_vk_user(7)) is None
    assert asyncio.run(get_vk_fsm_state(7)) is None


def test_party_fork_only_when_module_asks(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, ["consent:pd", "party_fork"])
    _steps(monkeypatch, [])

    async def _tracks(_city):
        return [{"code": "full", "label": "Форум"}]

    async def _valid(code, _city):
        return ("full", None) if code == "full" else (None, "Выбери формат участия.")

    monkeypatch.setattr("handlers.vk.vk_registration.party_track_options", _tracks)
    monkeypatch.setattr("handlers.vk.vk_registration.validate_track_choice", _valid)

    asyncio.run(start_vk_registration(7))
    assert asyncio.run(get_vk_fsm_state(7)) == "party_fork"
    assert "Форум" in sent[-1][1]
    assert "consent" not in sent[-1][1]

    asyncio.run(process_vk_registration_step(7, "Форум"))

    row = asyncio.run(db.get_vk_user(7))
    assert row["participant_type"] == "full"
    assert row["status"] is None
    assert asyncio.run(get_vk_fsm_state(7)) == "full_name"

    async def _consents():
        async with aiosqlite.connect(config.DB_PATH) as conn:
            cursor = await conn.execute("SELECT COUNT(*) FROM user_consents")
            return (await cursor.fetchone())[0]

    assert asyncio.run(_consents()) == 0


def test_multi_answer_joins_variants(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    _steps(monkeypatch, ["goal"])
    asyncio.run(start_vk_registration(7))
    asyncio.run(process_vk_registration_step(7, "Иван Иванов"))
    assert "запятую" in sent[-1][1]

    asyncio.run(process_vk_registration_step(7, "а, б"))

    row = asyncio.run(db.get_vk_user(7))
    assert row["goal"] == "а, б"
    assert row["status"] == "pending"


def test_last_vk_question_uses_sender_and_submits(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    _steps(monkeypatch, ["vk"])
    asyncio.run(start_vk_registration(7))
    asyncio.run(process_vk_registration_step(7, "Иван Иванов"))

    row = asyncio.run(db.get_vk_user(7))
    assert row["vk_id"] == 7
    assert row["vk_username"] == "@id7"
    assert row["telegram_id"] is None
    assert row["status"] == "pending"
    assert asyncio.run(get_vk_fsm_state(7)) is None
    assert len(sent) == 2 and "отправлена" in sent[-1][1]


def test_vk_between_questions_is_saved_without_prompt(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    _steps(monkeypatch, ["age", "vk", "education_status"])

    async def run():
        await handle_vk_message(12345, "Начать")
        await handle_vk_message(12345, "Иван Иванов")
        await handle_vk_message(12345, "21")
        assert await get_vk_fsm_state(12345) == "education_status"
        assert (await get_vk_fsm_data(12345))["answers"]["vk_username"] == "@id12345"
        assert (await db.get_vk_user(12345))["vk_username"] == "@id12345"

    asyncio.run(run())
    assert len(sent) == 3 and sent[-1][2]


@pytest.mark.parametrize("text,payload", [
    ("Продолжить", None),
    ("@other_profile", None),
    ("Начать", {"command": "start"}),
    ("Москва", {"step": "city_fork", "code": "msk"}),
])
def test_old_vk_prompt_resumes_without_consuming_message(monkeypatch, tmp_path, text, payload):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _steps(monkeypatch, ["vk", "age"])

    async def run():
        answers = {"full_name": "Иван Иванов", "event_city": "spb"}
        await db.create_vk_user(42, answers)
        await set_vk_fsm_data(42, {"answers": answers})
        await set_vk_fsm_state(42, "vk")
        await handle_vk_message(42, text, payload)
        assert await get_vk_fsm_state(42) == "age"
        assert (await get_vk_fsm_data(42))["answers"] == {**answers, "vk_username": "@id42"}
        assert (await db.get_vk_user(42))["vk_username"] == "@id42"
        assert len(sent) == 1
        await handle_vk_message(42, "21")
        row = await db.get_vk_user(42)
        assert row["status"] == "pending"
        assert row["vk_username"] == "@id42"

    asyncio.run(run())


def test_restart_reasks_current_step(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    asyncio.run(set_vk_fsm_state(7, "full_name"))
    asyncio.run(set_vk_fsm_data(7, {"answers": {}}))

    asyncio.run(start_vk_registration(7))

    assert asyncio.run(get_vk_fsm_state(7)) == "full_name"
    assert "ФИО" in sent[-1][1]


def test_start_word_opens_full_name(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    _steps(monkeypatch, [])

    asyncio.run(handle_vk_message(7, "Начать"))

    assert asyncio.run(get_vk_fsm_state(7)) == "full_name"
    assert "ФИО" in sent[-1][1]


def test_city_button_stores_code_not_the_visible_text(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch, "fork", None)
    _flow(monkeypatch, [])
    _steps(monkeypatch, [])

    async def _options():
        return [{"code": "msk", "label": "Москва"}]

    async def _valid(code):
        return ("msk", None) if code == "msk" else (None, "Некорректный выбор.")

    monkeypatch.setattr("handlers.vk.vk_registration.city_fork_options", _options)
    monkeypatch.setattr("handlers.vk.vk_registration.validate_city_choice", _valid)

    asyncio.run(start_vk_registration(7))
    assert "Москва" in sent[-1][1]
    payloads = [
        json.loads(button["action"]["payload"])
        for row in json.loads(sent[-1][2])["buttons"]
        for button in row
    ]
    assert {"step": "city_fork", "code": "msk"} in payloads

    asyncio.run(process_vk_registration_step(7, "не подпись", {"step": "city_fork", "code": "msk"}))

    assert asyncio.run(db.get_vk_user(7))["event_city"] == "msk"
    assert asyncio.run(get_vk_fsm_state(7)) == "full_name"


def test_track_button_stores_code(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, ["party_fork"])
    _steps(monkeypatch, [])

    async def _tracks(_city):
        return [{"code": "full", "label": "Форум"}]

    async def _valid(code, _city):
        return ("full", None) if code == "full" else (None, "Выбери формат участия.")

    monkeypatch.setattr("handlers.vk.vk_registration.party_track_options", _tracks)
    monkeypatch.setattr("handlers.vk.vk_registration.validate_track_choice", _valid)

    asyncio.run(start_vk_registration(7))
    assert "Форум" in sent[-1][1]

    asyncio.run(process_vk_registration_step(7, "кнопка", {"step": "party_fork", "code": "full"}))

    assert asyncio.run(db.get_vk_user(7))["participant_type"] == "full"
    assert asyncio.run(get_vk_fsm_state(7)) == "full_name"


def test_foreign_button_on_full_name_does_not_save(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    _steps(monkeypatch, [])
    asyncio.run(start_vk_registration(7))

    asyncio.run(process_vk_registration_step(
        7, "Иван Иванов", {"step": "city_fork", "code": "msk"},
    ))

    assert asyncio.run(get_vk_fsm_state(7)) == "full_name"
    assert asyncio.run(db.get_vk_user(7)) is None


def test_choice_button_saves_option_not_short_label(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    _steps(monkeypatch, ["study_field"])

    async def _options(step, _city):
        if step == "study_field":
            return ["IT и технологии"]
        return []

    monkeypatch.setattr("handlers.vk.vk_registration.options", _options)
    asyncio.run(start_vk_registration(7))
    asyncio.run(process_vk_registration_step(7, "Иван Иванов"))
    assert "IT и технологии" in sent[-1][1]

    asyncio.run(process_vk_registration_step(
        7, "IT…", {"step": "study_field", "value": "IT и технологии"},
    ))

    assert asyncio.run(db.get_vk_user(7))["study_field"] == "IT и технологии"


def test_choice_payload_outside_the_list_stays_on_the_step(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    _capture(monkeypatch)
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    _steps(monkeypatch, ["study_field"])

    async def _options(step, _city):
        if step == "study_field":
            return ["IT и технологии"]
        return []

    monkeypatch.setattr("handlers.vk.vk_registration.options", _options)
    asyncio.run(start_vk_registration(7))
    asyncio.run(process_vk_registration_step(7, "Иван Иванов"))

    asyncio.run(process_vk_registration_step(
        7, "IT и технологии", {"step": "study_field", "value": "нет такого"},
    ))

    row = asyncio.run(db.get_vk_user(7))
    assert asyncio.run(get_vk_fsm_state(7)) == "study_field"
    assert not row.get("study_field")


def test_city_text_keeps_labels_that_do_not_fit_on_the_keyboard(monkeypatch, tmp_path):
    from handlers.vk import vk_registration

    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    choices = [{"code": f"c{index}", "label": f"Город {index}"} for index in range(12)]

    async def _options():
        return choices

    monkeypatch.setattr(vk_registration, "city_fork_options", _options)
    asyncio.run(vk_registration._ask_city(7))

    body = sent[-1][1]
    assert "Город 0" in body and "Город 11" in body
    buttons = [
        button
        for row in json.loads(sent[-1][2])["buttons"]
        for button in row
    ]
    assert len(buttons) == 10
    assert "c11" not in sent[-1][2]


def _open_goal(monkeypatch, sent, labels):
    _gate(monkeypatch)
    _flow(monkeypatch, [])
    _steps(monkeypatch, ["goal", "age"])
    _goal_options(monkeypatch, labels)
    asyncio.run(start_vk_registration(7))
    asyncio.run(process_vk_registration_step(7, "Иван Иванов"))
    sent.clear()


def test_two_picks_and_done_save_both_texts(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _open_goal(monkeypatch, sent, ["а", "б", "в"])

    asyncio.run(process_vk_registration_step(7, "а", {"step": "goal", "pick": "а"}))
    asyncio.run(process_vk_registration_step(7, "б", {"step": "goal", "pick": "б"}))
    assert asyncio.run(get_vk_fsm_state(7)) == "goal"
    assert not asyncio.run(db.get_vk_user(7)).get("goal")

    asyncio.run(process_vk_registration_step(7, "Готово", {"step": "goal", "done": True}))

    row = asyncio.run(db.get_vk_user(7))
    assert row["goal"] == "а, б"
    assert row["status"] is None
    assert asyncio.run(get_vk_fsm_state(7)) == "age"
    assert "picks" not in asyncio.run(get_vk_fsm_data(7))


def test_one_pick_without_done_stays_on_the_step(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _open_goal(monkeypatch, sent, ["а", "б"])

    asyncio.run(process_vk_registration_step(7, "а", {"step": "goal", "pick": "а"}))

    assert asyncio.run(get_vk_fsm_state(7)) == "goal"
    assert asyncio.run(get_vk_fsm_data(7))["picks"] == ["а"]
    assert not asyncio.run(db.get_vk_user(7)).get("goal")
    assert "Уже выбрано: а" in sent[-1][1]
    assert "а" in sent[-1][1] and "б" in sent[-1][1]
    labels = [
        button["action"]["label"]
        for row in json.loads(sent[-1][2])["buttons"]
        for button in row
    ]
    assert "а" in labels
    assert "Уже выбрано: а" not in labels


def test_foreign_button_does_not_change_multi_picks(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _open_goal(monkeypatch, sent, ["а", "б"])
    asyncio.run(process_vk_registration_step(7, "а", {"step": "goal", "pick": "а"}))

    asyncio.run(process_vk_registration_step(7, "Москва", {"step": "city_fork", "code": "msk"}))

    assert asyncio.run(get_vk_fsm_state(7)) == "goal"
    assert asyncio.run(get_vk_fsm_data(7))["picks"] == ["а"]
    assert not asyncio.run(db.get_vk_user(7)).get("goal")


def test_repeat_show_keeps_only_picks_from_the_current_options(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _goal_options(monkeypatch, ["а", "б"])
    asyncio.run(set_vk_fsm_state(7, "goal"))
    asyncio.run(set_vk_fsm_data(7, {"answers": {"full_name": "Иван Иванов"}, "picks": ["а", "чужое"]}))

    asyncio.run(start_vk_registration(7))

    assert asyncio.run(get_vk_fsm_state(7)) == "goal"
    assert asyncio.run(get_vk_fsm_data(7))["picks"] == ["а"]
    assert "Уже выбрано: а" in sent[-1][1]
    assert "чужое" not in sent[-1][1]
    assert "б" in sent[-1][1]


def test_done_word_submits_picks_and_empty_done_does_not_save_the_word(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _open_goal(monkeypatch, sent, ["а", "б"])

    asyncio.run(process_vk_registration_step(7, "Готово"))

    assert "Выбери хотя бы один вариант." in sent[-1][1]
    assert asyncio.run(get_vk_fsm_state(7)) == "goal"
    assert not asyncio.run(db.get_vk_user(7)).get("goal")

    asyncio.run(process_vk_registration_step(7, "а", {"step": "goal", "pick": "а"}))
    asyncio.run(process_vk_registration_step(7, "Готово"))

    assert asyncio.run(db.get_vk_user(7))["goal"] == "а"
    assert asyncio.run(get_vk_fsm_state(7)) == "age"


def test_option_named_done_is_chosen_only_by_payload(monkeypatch, tmp_path):
    _use_tmp_db(tmp_path)
    asyncio.run(db.init_db())
    sent = _capture(monkeypatch)
    _open_goal(monkeypatch, sent, ["Готово", "а"])

    asyncio.run(process_vk_registration_step(7, "Готово"))

    assert asyncio.run(get_vk_fsm_state(7)) == "goal"
    assert not asyncio.run(db.get_vk_user(7)).get("goal")
    assert asyncio.run(get_vk_fsm_data(7)).get("picks") in (None, [])

    asyncio.run(process_vk_registration_step(7, "Готово", {"step": "goal", "pick": "Готово"}))
    assert asyncio.run(get_vk_fsm_data(7))["picks"] == ["Готово"]
    assert not asyncio.run(db.get_vk_user(7)).get("goal")

    asyncio.run(process_vk_registration_step(7, "Готово", {"step": "goal", "done": True}))
    assert asyncio.run(db.get_vk_user(7))["goal"] == "Готово"
