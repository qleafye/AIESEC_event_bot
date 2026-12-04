"""Общий антифлуд на пользователя, без Telegram.

25 сообщений или нажатий за 10 секунд доходят до хендлера, 26-е — нет.
Второй человек в ту же секунду идёт своим счётчиком. ADMIN_IDS не режется.
После окна снова можно. Ответ на сброс — не чаще раза в 5 секунд.
"""
import asyncio
from types import SimpleNamespace

from config import config
from services.infra import user_flood
from tests._paths import REPO_ROOT

_NOTICE = "Слишком часто. Подожди пару секунд."


class _Reply:
    def __init__(self):
        self.sent: list[str] = []

    async def answer(self, text, **kwargs):
        self.sent.append(text)


def _message_event():
    reply = _Reply()
    event = SimpleNamespace(message=reply, callback_query=None, from_user=None)
    return event, reply


def _callback_event():
    reply = _Reply()
    event = SimpleNamespace(message=None, callback_query=reply, from_user=None)
    return event, reply


def _data(uid):
    if uid is None:
        return {}
    return {"event_from_user": SimpleNamespace(id=uid)}


def test_user_flood_window_is_per_user_and_skips_admins(monkeypatch):
    clock = {"t": 1_000.0}
    monkeypatch.setattr(user_flood, "_now", lambda: clock["t"])
    user_flood.reset_state()
    mw = user_flood.UserFloodMiddleware()
    person = 424242
    other = 424243
    assert person not in config.ADMIN_IDS
    assert other not in config.ADMIN_IDS
    admin = config.ADMIN_IDS[0]
    calls: list[int | None] = []

    async def handler(event, data):
        user = data.get("event_from_user")
        calls.append(None if user is None else user.id)
        return "ok"

    async def push(uid, kind="message"):
        event, reply = _callback_event() if kind == "callback" else _message_event()
        result = await mw(handler, event, _data(uid))
        return result, reply

    async def go():
        for _ in range(25):
            result, reply = await push(person)
            assert result == "ok"
            assert reply.sent == []
        assert calls == [person] * 25

        blocked, reply = await push(person)
        assert blocked is None
        assert reply.sent == [_NOTICE]
        assert calls == [person] * 25

        again, reply = await push(person)
        assert again is None
        assert reply.sent == []

        callback, reply = await push(person, "callback")
        assert callback is None
        assert reply.sent == [_NOTICE]
        callback, reply = await push(person, "callback")
        assert callback is None
        assert reply.sent == []

        passed, reply = await push(other)
        assert passed == "ok"
        assert reply.sent == []

        for _ in range(30):
            result, reply = await push(admin)
            assert result == "ok"
            assert reply.sent == []

        anon = SimpleNamespace(message=None, callback_query=None)
        assert await mw(handler, anon, {}) == "ok"
        bare, reply = _message_event()
        assert await mw(handler, bare, {}) == "ok"
        assert reply.sent == []

        other_kind = SimpleNamespace(message=None, callback_query=None, inline_query=object())
        for _ in range(30):
            assert await mw(handler, other_kind, _data(person)) == "ok"

        clock["t"] += 10
        result, reply = await push(person)
        assert result == "ok"
        assert reply.sent == []

        for _ in range(24):
            assert (await push(person, "callback"))[0] == "ok"
        held, reply = await push(person, "callback")
        assert held is None
        assert reply.sent == [_NOTICE]
        clock["t"] += 5
        held, reply = await push(person, "callback")
        assert held is None
        assert reply.sent == [_NOTICE]

    asyncio.run(go())
    user_flood.reset_state()


def test_user_flood_registered_after_staff_reach():
    text = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
    staff = text.find("dp.update.outer_middleware(StaffReachMiddleware())")
    flood = text.find("dp.update.outer_middleware(UserFloodMiddleware())")
    assert staff != -1 and flood > staff
    between = text[staff:flood]
    assert between.count("outer_middleware") == 1


def test_receipt_and_onsite_limiters_stay_their_own():
    from handlers import payment
    from handlers.reg import onsite_reg

    payment._last_receipt_upload.clear()
    onsite_reg._start_times.clear()
    try:
        assert payment._receipt_rate_limited(515151) is False
        assert payment._receipt_rate_limited(515151) is True
        for _ in range(5):
            assert onsite_reg._start_allowed(515152) is True
        assert onsite_reg._start_allowed(515152) is False
    finally:
        payment._last_receipt_upload.clear()
        onsite_reg._start_times.clear()
