import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handlers import registration as reg
from handlers.reg import reg_extra_steps as extra, reg_flow
from services import product_analytics as pa
from services.registration import reg_flow_emit as signals
from tests.test_product_analytics_goals import _setup, _rows
from tools.spb_registration_funnel import summarize


@pytest.mark.parametrize("handler", [
    reg_flow.process_resume, reg_flow.process_resume_text, reg_flow.process_resume_invalid,
])
def test_old_prompt(handler, monkeypatch):
    state = AsyncMock()
    state.get_data.return_value = {"event_city": "spb", "full_name": "Preserved",
                                   "_draft_kind": "new", "_draft_version": 7, "participant_type": "full"}
    monkeypatch.setattr(reg_flow, "get_setting", AsyncMock(return_value="YouLead 2027"))
    monkeypatch.setattr(reg.reg_engine, "enabled_steps", AsyncMock(return_value=["work_status", "activity_org"]))
    monkeypatch.setattr(reg_flow.reg_i18n, "say", AsyncMock())
    ask = AsyncMock()
    monkeypatch.setattr(reg_flow, "_ask_step_or_recall", ask)
    args = [] if handler == reg_flow.process_resume_invalid else [None]
    asyncio.run(handler(object(), state, *args))
    assert ask.await_args.args[0] == "work_status"
    state.update_data.assert_awaited_once_with(_reg_step=1, _reg_total=2)


def test_current_prompt_unchanged(monkeypatch):
    data = {"event_city": "spb", "_draft_kind": "new", "_draft_version": 7, "participant_type": "full"}
    monkeypatch.setattr(reg_flow, "get_setting", AsyncMock(return_value="YouLead 2027"))
    monkeypatch.setattr(reg.reg_engine, "enabled_steps", AsyncMock(return_value=["resume", "work_status"]))
    assert not asyncio.run(reg_flow._skip_retired_resume(None, None, data))
    monkeypatch.setattr(reg.reg_engine, "enabled_steps", AsyncMock(return_value=["work_status"]))
    for diff in ({"event_city": "other"}, {"_draft_kind": "edit"}, {"_draft_version": None}):
        assert not asyncio.run(reg_flow._skip_retired_resume(None, None, {**data, **diff}))
    monkeypatch.setattr(reg_flow, "get_setting", AsyncMock(return_value="Other"))
    assert not asyncio.run(reg_flow._skip_retired_resume(None, None, data))


def test_activity_chat_to_journal(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    _setup(path, monkeypatch)
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    state = AsyncMock()
    data = {"event_city": "spb", "participant_type": "full", "full_name": "Private"}
    state.get_data.return_value = data
    msg = SimpleNamespace(chat=SimpleNamespace(id=424242), text="Private")
    sent = AsyncMock(return_value=True)
    monkeypatch.setattr(extra, "_safe_answer", sent)
    monkeypatch.setattr(extra, "prompt", AsyncMock(return_value="Test"))
    monkeypatch.setattr(extra, "options", AsyncMock(return_value=["Да", "Нет"]))
    monkeypatch.setattr(extra.reg_i18n, "canonicalize", AsyncMock(return_value="Private"))
    monkeypatch.setattr(extra.reg_i18n, "say", AsyncMock())
    monkeypatch.setattr(reg, "_sync_draft_in", AsyncMock(return_value=data))
    monkeypatch.setattr(reg, "_ask_step_or_recall", AsyncMock())
    monkeypatch.setattr(reg, "_get_enabled_steps", AsyncMock(return_value=[*signals.ACTIVITY_STEPS, "ambassador"]))
    write = AsyncMock(return_value=4)
    monkeypatch.setattr(reg, "upsert_reg_draft", write)

    async def run():
        for step in signals.ACTIVITY_STEPS:
            await extra.ask_step(step, msg, state, "", "full", "spb")
            await extra._receive_step(step, msg, state, None)
            data[step] = "Private"
            await reg._advance_impl(step, msg, state, None)
        sent.return_value = None
        await extra.ask_step("activity_org", msg, state, "", "full", "spb")
        write.side_effect = RuntimeError()
        await reg._advance_impl("activity_org", msg, state, None)
        for diff in ({"event_city": "other"}, {"_draft_kind": "edit"}, {"participant_type": "short"}):
            await signals.activity_event(424242, "activity_org", {**data, **diff})
        await signals.activity_event(424242, "Private", data)
    try:
        asyncio.run(run())
        rows = [dict(row) for row in _rows(path)]
        assert "Private" not in str(rows)
        assert len({r["flow_id"] for r in rows}) == 1
        assert [(r["step"], r["entry_type"], r["outcome"]) for r in rows] == [
            (step, entry, outcome) for step in signals.ACTIVITY_STEPS
            for entry, outcome in (("render", "rendered"), ("server_result", "denied"),
                                   ("accepted_step", "stepped"))
        ]
    finally:
        pa.reset_for_tests()


def test_windows():
    now = datetime.now(timezone.utc)
    first = now - timedelta(days=7)
    def row(person, flow, at, outcome="rendered", entry="render"):
        return person, flow, "activity_org", entry, outcome, at.isoformat()
    rows = [row("x", "a", first), row("x", "a", first), row("x", "b", now, "succeeded"),
            row("x", "a", first, "stepped", "accepted_step"), row("y", "c", now),
            row("staff", "t", first), row("z", "z", first - timedelta(seconds=1)),
            row("z", "z", now, "succeeded"), row("q", "q", first), row("q", "q", now, "succeeded")]
    assert summarize(rows, {"staff"}, now)["activity_org"] == dict(
        sent=4, saved=1, invalid=0, repeat=1, mature=3, completed_7d=1, saved_7d=1)
