"""Cross-channel checks with a real SQLite DB and intercepted transports."""
import asyncio

from database import db
from domain.regform import engine, moderation_card
from handlers.reg.reg_schema import _sheet_value_map, active_sheet_headers
from tests.test_miniapp_form import (
    UNREGISTERED_ID, _hdr, _seed_draft, bot_api, client, db_path,
)
from tests.test_vk_registration import _capture, _gate
from handlers.vk.vk_registration import process_vk_registration_step, start_vk_registration
from services.vk.vk_fsm import get_vk_fsm_state

ACTIVITY = ["activity_org","activity_forums","activity_count","activity_chat","activity_break"]
URL = "https://t.me/futurewave_career"


async def setup_questions():
    for key, gate, _kind in engine.REG_FLOW:
        await db.set_setting(gate, "on" if key in ACTIVITY else "off")
    await db.set_setting("reg_channel_enabled","on")
    await db.set_setting("reg_channel_label","Форумы AIESEC")
    await db.set_setting("reg_channel_url",URL)
    choices = {k: (await engine.options(k))[0] for k in ACTIVITY}
    assert list(await engine.enabled_steps({})) == ACTIVITY
    return choices


def test_new_application_and_edit(client,bot_api):
    uid = UNREGISTERED_ID
    values = asyncio.run(setup_questions())
    draft = _seed_draft(uid, source="miniapp", patch={"full_name": "Иван Иванов"})
    path = "/app/api/reg/draft"
    data = client.patch(path,headers=_hdr(uid),json={"version":draft,"answers":values})
    assert data.status_code == 200, data.text
    result = client.post(path+"/submit",headers=_hdr(uid))
    assert result.status_code == 200, result.text
    assert result.json()["channel"] == {"url":URL,"label":"Форумы AIESEC"}
    assert bot_api.messages[-1]["reply_markup"]["inline_keyboard"][0][0]["url"] == URL
    user = asyncio.run(db.get_user(uid))
    assert {k:user[k] for k in values} == values
    assert len(moderation_card.card_answers(user, ACTIVITY, None)) == 5
    headers = asyncio.run(active_sheet_headers())
    projected = _sheet_value_map(user)
    assert all(v in [projected[h] for h in headers] for v in values.values())
    new = asyncio.run(engine.options("activity_chat"))[-1]
    draft = _seed_draft(uid, source="miniapp",kind="edit",patch={"activity_chat":new})
    result = client.post(path+"/submit",headers=_hdr(uid))
    assert result.status_code == 200, result.text
    assert "channel" not in result.json()
    assert asyncio.run(db.get_user(uid))["activity_chat"] == new


def test_vk_new_application(db_path,monkeypatch):
    sent = _capture(monkeypatch)
    _gate(monkeypatch)
    async def drive():
        answers = await setup_questions()
        await start_vk_registration(702)
        await process_vk_registration_step(702,"Иван Иванов")
        for key,value in answers.items():
            assert await get_vk_fsm_state(702) == key
            await process_vk_registration_step(702,value)
        row = await db.get_vk_user(702)
        assert row["status"] == "pending"
        assert {k:row[k] for k in answers} == answers
        assert URL in sent[-1][1]
    asyncio.run(drive())


def test_telegram_step_keyboards_and_storage(db_path, monkeypatch):
    from handlers import registration
    from handlers.reg import reg_extra_steps
    from tests.test_skillup_steps_28 import _FakeMessage, _state

    completed = []
    async def record(step, *args):
        completed.append(step)
    monkeypatch.setattr(reg_extra_steps, "_advance", record)

    async def drive():
        answers = await setup_questions()
        state = _state(64570)
        for i, key in enumerate(ACTIVITY, 1):
            msg = _FakeMessage(64570)
            await registration._ask_step(key, msg, state, i, 5)
            keyboard = msg.calls[-1][1]["reply_markup"].keyboard
            assert answers[key] in [button.text for row in keyboard for button in row]
            handler = getattr(reg_extra_steps, "process_" + key)
            msg.text = "invalid"
            await handler(msg, state, None)
            assert key not in await state.get_data()
            msg.text = answers[key]
            await handler(msg, state, None)
            assert (await state.get_data())[key] == answers[key]
        assert completed == ACTIVITY
    asyncio.run(drive())
