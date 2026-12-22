"""Подтверждённые исходы целей вне анкеты, оплаты и настроек.

События пишет подставленный emit. Выключенный сбор его не вызывает.
"""
import asyncio
import sys
import types

import pytest

from services import chat_tracking


class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def goals(monkeypatch):
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")
    calls = []

    async def emit(actor, goal, outcome, **kw):
        calls.append({"actor": actor, "goal": goal, "outcome": outcome, **kw})
        return kw.get("flow_id") or "flow-test"

    module = types.ModuleType("services.product_flows")
    module.emit = emit
    monkeypatch.setitem(sys.modules, "services.product_flows", module)
    return calls


def test_disabled_skips_emit(monkeypatch):
    monkeypatch.delenv("PRODUCT_ANALYTICS_ENABLED", raising=False)
    called = []

    async def emit(*_a, **_k):
        called.append(1)
        return "x"

    module = types.ModuleType("services.product_flows")
    module.emit = emit
    monkeypatch.setitem(sys.modules, "services.product_flows", module)
    assert _run(chat_tracking.emit_goal(1, "chat_join", "succeeded")) is None
    assert called == []
    assert not hasattr(chat_tracking, "_open_joins")
    assert _run(chat_tracking.fresh_join_id(1, 1)) is None


def test_join_once_across_update_kinds(goals, monkeypatch):
    from handlers.chat import group_chat as gc

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(gc, "upsert_chat_member", _noop)
    monkeypatch.setattr(gc, "upsert_chat_username", _noop)
    monkeypatch.setattr(gc, "_note_city_join", _noop)

    user = _Obj(id=501, is_bot=False, username="u", first_name="U")
    event = _Obj(
        chat=_Obj(id=77001),
        new_chat_member=_Obj(user=user, status="member"),
        old_chat_member=_Obj(status="left"),
    )
    message = _Obj(
        chat=_Obj(id=77001),
        new_chat_members=[user],
        left_chat_member=user,
    )
    _run(gc.on_chat_member_changed(event, bot=None))
    _run(gc.on_new_chat_members(message, bot=None))
    succeeded = [c for c in goals if c["outcome"] == "succeeded"]
    assert len(succeeded) == 1
    assert succeeded[0]["actor"] == 501
    assert succeeded[0]["goal"] == "chat_join"
    assert succeeded[0]["operation"].startswith("chat-77001-e")
    assert "text" not in succeeded[0]

    _run(gc.on_left_chat_member(message, bot=None))
    assert [c for c in goals if c["outcome"] == "succeeded"] == succeeded
    _run(gc.on_new_chat_members(message, bot=None))
    assert len([c for c in goals if c["outcome"] == "succeeded"]) == 2


def test_task_submit_persisted_not_race(goals, monkeypatch):
    from handlers import user_actions as ua

    async def _ok(*_a, **_k):
        return True

    async def _user(_tid):
        return {"event_city": "msk"}

    async def _task(_tid):
        return {"proof_type": "", "title": "t"}

    async def _create(*_a, **_k):
        return 9

    monkeypatch.setattr(ua, "ensure_tasks_registered", lambda _c: _ok())
    monkeypatch.setattr(ua.reg_i18n, "ctx_for", lambda _c: _ok())
    # ctx_for must return a tuple
    async def ctx(_c):
        return "ru", {}

    monkeypatch.setattr(ua.reg_i18n, "ctx_for", ctx)
    monkeypatch.setattr(ua, "get_user", _user)
    monkeypatch.setattr(ua, "get_task", _task)
    monkeypatch.setattr(ua, "create_submission", _create)
    monkeypatch.setattr(ua, "add_submission_part", _ok)
    monkeypatch.setattr(ua, "notify_game_submission", _ok)
    monkeypatch.setattr(ua, "get_main_menu_kb", _ok)
    monkeypatch.setattr(ua, "city_text", _ok)
    monkeypatch.setattr(ua, "part_matches_proof", lambda *_a, **_k: True)
    monkeypatch.setattr(ua, "ui_text", lambda *_a, **_k: _ok())
    monkeypatch.setattr(ua.reg_i18n, "tr_text", lambda text, *_a, **_k: text)

    state = _Obj()
    stored = {"gs_task_id": 4, "gs_parts": [{"kind": "text", "content": "x"}], "pa_task_flow": "flow-a"}

    async def get_data():
        return stored

    async def set_state(_s):
        return None

    state.get_data = get_data
    state.set_state = set_state
    callback = _Obj(
        from_user=_Obj(id=8, full_name="N"),
        answer=_ok,
        message=_Obj(answer=_ok),
        bot=_Obj(),
    )
    _run(ua.finalize_game_submission(callback, callback.bot, state))
    ok = [c for c in goals if c["outcome"] == "succeeded"]
    assert ok[0]["goal"] == "task_submit"
    assert ok[0]["operation"] == "task-4"
    assert ok[0]["flow_id"] == "flow-a"
    assert "content" not in ok[0]

    async def _race(*_a, **_k):
        return None

    monkeypatch.setattr(ua, "create_submission", _race)
    _run(ua.finalize_game_submission(callback, callback.bot, state))
    assert [c["outcome"] for c in goals if c["goal"] == "task_submit"][-1] == "already_processed"


def test_program_sent_only_when_day_exists(goals, monkeypatch):
    from handlers.forum import program as prog

    async def ctx(_c):
        return "ru", {}

    async def city(_tid):
        return "msk"

    async def days(_code):
        return ["2026-01-02"]

    monkeypatch.setattr(prog.reg_i18n, "ctx_for", ctx)
    monkeypatch.setattr(prog, "_resolve_delegate_city", city)
    monkeypatch.setattr(prog, "_program_days", days)

    async def track(**_k):
        return "flow-p"

    monkeypatch.setattr("services.product_chat.track", track, raising=False)

    sent = {}

    async def send(target, code, day, day_list, *, edit):
        sent["day"] = day

    monkeypatch.setattr(prog, "_send_day_screen", send)
    callback = _Obj(
        from_user=_Obj(id=3),
        data="pds_day:2026-01-01",
        answer=lambda *a, **k: _done(),
    )

    async def _done(*_a, **_k):
        return None

    callback.answer = _done
    # track is imported inside the handler
    import services.product_chat as pc
    monkeypatch.setattr(pc, "track", track)
    monkeypatch.setattr(pc, "telegram_transport", lambda _u: "1")
    _run(prog.pds_day_open(callback))
    assert goals == []
    assert "day" not in sent

    callback.data = "pds_day:2026-01-02"
    _run(prog.pds_day_open(callback))
    assert goals[-1]["outcome"] == "succeeded"
    assert goals[-1]["goal"] == "program_open"
    assert goals[-1]["operation"] == "day-2026-01-02-flow-p"
    assert goals[-1]["flow_id"] == "flow-p"


def test_export_after_delivery_only(goals, monkeypatch):
    from handlers.settings import admin_partner_export as exp

    async def track(**_k):
        return "flow-e"

    import services.product_chat as pc
    monkeypatch.setattr(pc, "track", track)
    monkeypatch.setattr(pc, "telegram_transport", lambda _u: "9")

    async def view(_admin):
        return (("msk",), "Москва")

    async def csv_rows(**_k):
        return ["h"], [["a"]]

    monkeypatch.setattr(exp, "_admin_city_view", view)
    monkeypatch.setattr(exp, "export_partner_csv", csv_rows)

    answers = []

    async def answer(text=None, show_alert=False):
        answers.append(text)

    async def answer_document(*_a, **_k):
        return True

    callback = _Obj(
        from_user=_Obj(id=15), answer=answer,
        message=_Obj(answer_document=answer_document),
    )

    async def fail_send(*_a, **_k):
        raise exp.ExportDeliveryError("send_failed")

    monkeypatch.setattr(exp, "send_audited_export", fail_send)
    monkeypatch.setattr(exp, "export_delivery_text", lambda _o: "no")
    _run(exp.show_partner_export(callback))
    assert goals == []

    async def ok_send(*_a, **_k):
        return True

    monkeypatch.setattr(exp, "send_audited_export", ok_send)
    _run(exp.show_partner_export(callback))
    assert goals[-1]["goal"] == "export"
    assert goals[-1]["outcome"] == "succeeded"
    assert goals[-1]["operation"] == "partner-csv-flow-e"
    assert goals[-1]["flow_id"] == "flow-e"


def test_lookup_empty_is_not_success(goals, monkeypatch):
    from handlers.settings import admin_lookup as look

    stored = {}

    async def search(_k, _q, limit=5):
        return []

    monkeypatch.setattr(look.lookup_service, "search_lookup", search)
    said = []

    async def answer(text=None, **_k):
        said.append(text)

    message = _Obj(text="ззз", answer=answer)
    state = _Obj()

    async def get_data():
        return {"lookup_kind": "university", **stored}

    async def update_data(**kw):
        stored.update(kw)

    state.get_data = get_data
    state.update_data = update_data
    _run(look.admin_lookup_search_step(message, state))
    assert goals == []

    async def found(_k, _q, limit=5):
        return [{"canonical": "МГУ"}]

    monkeypatch.setattr(look.lookup_service, "search_lookup", found)

    message.answer = answer
    _run(look.admin_lookup_search_step(message, state))
    assert goals == []

    async def queue_item(_kind, _id):
        return {"raw_text": "мг"}

    monkeypatch.setattr(look, "_queue_item", queue_item)
    edited = []

    async def edit_text(*_a, **_k):
        edited.append(1)

    callback = _Obj(
        data="admin_lookup:sel:0",
        from_user=_Obj(id=4),
        message=_Obj(edit_text=edit_text),
        answer=answer,
    )

    async def get_pick():
        return {
            "lookup_candidates": ["МГУ"],
            "lookup_kind": "university",
            "lookup_mode": "merge",
            "lookup_item_id": 1,
            "pa_lookup_flow": "flow-l",
        }

    state.get_data = get_pick
    _run(look.admin_lookup_search_pick(callback, state))
    assert goals[-1]["outcome"] == "succeeded"
    assert goals[-1]["goal"] == "participant_search"
    assert goals[-1]["operation"] == "pick-0"
    assert "МГУ" not in str(goals[-1])


def test_reserve_is_not_reward(goals, monkeypatch):
    from handlers.game import shop_delegate as shop

    async def track(**_k):
        return "flow-s"

    import services.product_chat as pc
    monkeypatch.setattr(pc, "track", track)
    monkeypatch.setattr(pc, "telegram_transport", lambda _u: "1")

    async def ctx(_c):
        return "ru", {}

    monkeypatch.setattr(shop.reg_i18n, "ctx_for", ctx)

    async def reserve(item_id, uid, expected_price=None):
        return {"title": "Cup", "code": "Ю-1", "price": 3, "balance": 7, "id": 11}

    monkeypatch.setattr(shop.shop_db, "reserve", reserve)

    async def show(*_a, **_k):
        return None

    async def text(*_a, **_k):
        return "ok"

    monkeypatch.setattr(shop, "_show", show)
    monkeypatch.setattr(shop, "_t", text)
    monkeypatch.setattr(shop, "_send_qr", show)
    monkeypatch.setattr(shop, "_resync", lambda: None)
    state = _Obj()
    data = {"shopv_nonce": "n", "shopv_item": 6}

    async def get_data():
        return data

    async def update_data(**kw):
        data.update(kw)

    state.get_data = get_data
    state.update_data = update_data
    callback = _Obj(
        from_user=_Obj(id=20),
        data="shopv_go:n:3",
        answer=show,
        message=_Obj(),
        bot=_Obj(),
    )
    _run(shop.shop_take_go(callback, state))
    assert goals[-1]["goal"] == "shop"
    assert goals[-1]["outcome"] == "stepped"
    assert not any(c["goal"] == "reward" and c["outcome"] == "succeeded" for c in goals)

    async def boom(*_a, **_k):
        raise shop.shop_db.SaleError("нет")

    monkeypatch.setattr(shop.shop_db, "reserve", boom)
    data["shopv_nonce"] = "n"
    before = len(goals)
    _run(shop.shop_take_go(callback, state))
    assert len(goals) == before


def test_broadcast_complete_partial_broken(goals, monkeypatch):
    from services.comms import broadcast_run as br

    async def sleep(*_a, **_k):
        return None

    monkeypatch.setattr(br.asyncio, "sleep", sleep)

    class _Ctx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    monkeypatch.setattr(br, "delivery_writer", lambda: _Ctx())
    monkeypatch.setattr(br, "claim_broadcast_attempt", lambda *_a, **_k: _async(True))
    monkeypatch.setattr(br, "set_broadcast_attempt", lambda *_a, **_k: _async(None))
    monkeypatch.setattr(br, "finish_broadcast", lambda *_a, **_k: _async(None))
    monkeypatch.setattr(br, "_flush_journal", lambda *_a, **_k: _async(None))
    monkeypatch.setattr(br, "is_stopped", lambda _i: False)
    monkeypatch.setattr(br, "clear_stop", lambda _i: None)

    async def _async(value):
        return value

    async def row(_bid):
        return {"admin_id": 42}

    import database.db as db
    monkeypatch.setattr(db, "get_broadcast", row)

    async def ok(_cid):
        return [1]

    _run(br._run_broadcast(7, [1], ok, None, None, 0, 0))
    assert goals[-1]["outcome"] == "succeeded"
    assert goals[-1]["operation"] == "bc-7"
    assert goals[-1]["actor"] == 42

    async def half(cid):
        if cid == 2:
            raise br.TelegramForbiddenError(method="send", message="no")
        return [1]

    _run(br._run_broadcast(8, [1, 2], half, None, None, 0, 0))
    assert goals[-1]["outcome"] == "unknown"
    assert goals[-1]["operation"] == "bc-8"

    async def bad(_cid):
        raise br.TelegramForbiddenError(method="send", message="no")

    _run(br._run_broadcast(9, [1], bad, None, None, 0, 0))
    assert goals[-1]["outcome"] == "failed"

    monkeypatch.setattr(br, "is_stopped", lambda _i: True)
    _run(br._run_broadcast(10, [1], ok, None, None, 0, 0))
    assert goals[-1]["outcome"] == "cancelled"


def test_checkin_actor_is_participant(goals):
    from miniapp.routers import checkin as ck
    from miniapp.deps import Principal

    staff = Principal(telegram_id=99, via="initdata", caps=frozenset({"checkin"}), city=None)
    user = {"telegram_id": 15, "full_name": "Ann", "event_city": "msk"}
    _run(ck._checkin_goal(user, "entry", {"status": "new"}, staff))
    assert goals[-1]["actor"] == 15
    assert goals[-1]["goal"] == "checkin"
    assert goals[-1]["outcome"] == "succeeded"
    assert goals[-1]["actor"] != staff.telegram_id
    _run(ck._checkin_goal(user, "entry", {"status": "duplicate"}, staff))
    assert goals[-1]["outcome"] == "already_processed"
    before = len(goals)
    _run(ck._checkin_goal(user, "entry", {"status": "denied"}, staff))
    assert len(goals) == before

    from miniapp.routers import checkin_shop

    async def gone(*_a, **_k):
        return False

    # denied scan does not record a pass
    assert "emit_goal" not in checkin_shop.scan.__code__.co_names


def test_miniapp_create_and_reject(goals, monkeypatch):
    from miniapp.routers import admin_tasks as tasks
    from miniapp.deps import Principal

    p = Principal(telegram_id=3, via="initdata", caps=frozenset({"moderate_game"}), city=None)

    class Body:
        title = "Задание"
        text = "текст"
        category = "fun"
        coins = 1
        proof_types = []
        deadline_at = ""
        event_city = None
        photo_file_id = None
        part_token = None

    async def bound(_r, _p):
        return None

    async def cities_off():
        return False

    async def created(*_a, **_k):
        return 55

    async def changed(_i):
        return None

    async def card(_t):
        return {"id": 55}

    async def loaded(_i):
        return {"id": 55}

    monkeypatch.setattr(tasks, "bound_city", bound)
    monkeypatch.setattr(tasks, "cities_module_on", cities_off)
    monkeypatch.setattr(tasks, "create_task", created)
    monkeypatch.setattr(tasks, "_changed", changed)
    monkeypatch.setattr(tasks, "_card", card)
    monkeypatch.setattr(tasks, "get_task", loaded)
    monkeypatch.setattr(tasks, "normalize_task_title", lambda raw: raw)
    monkeypatch.setattr(tasks, "parse_positive_int", lambda raw: 1)
    monkeypatch.setattr(tasks, "parse_deadline", lambda raw: (None, None))
    monkeypatch.setattr(tasks, "GAME_CATEGORIES", {"fun"})
    monkeypatch.setattr(tasks, "GAME_PROOF_TYPES", [])
    _run(tasks.admin_task_create(Body(), _Obj(), p))
    assert goals[-1]["goal"] == "task_create"
    assert goals[-1]["outcome"] == "succeeded"
    assert goals[-1]["operation"] == "task-55"

    Body.title = "  "
    monkeypatch.setattr(tasks, "normalize_task_title", lambda raw: "")
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        _run(tasks.admin_task_create(Body(), _Obj(), p))
    assert len([c for c in goals if c["goal"] == "task_create"]) == 1


def test_submission_accepts_once(goals, monkeypatch):
    from miniapp.routers import submissions as sub
    from miniapp.deps import Principal

    p = Principal(telegram_id=8, via="cookie", caps=frozenset(), city=None)

    class Part:
        kind = "text"
        content = "hi"
        caption = None
        part_token = None

    class Body:
        task_id = 2
        parts = [Part()]

    async def task(_i):
        return {"id": 2, "archived_at": None, "event_city": None, "proof_type": "", "text": "t"}

    async def user(_i):
        return {"event_city": "msk", "full_name": "A", "is_ambassador": False}

    async def off():
        return False

    async def waves(*_a, **_k):
        return set(), set()

    async def state(*_a, **_k):
        return {"status": "open", "can_submit": True, "limit": 1}

    async def make(*_a, **_k):
        return 70

    async def add(*_a, **_k):
        return None

    async def enq(*_a, **_k):
        return None

    monkeypatch.setattr(sub, "get_task", task)
    monkeypatch.setattr(sub, "get_user", user)
    monkeypatch.setattr(sub, "cities_module_on", off)
    monkeypatch.setattr(sub, "wave_visibility_ids", waves)
    monkeypatch.setattr(sub, "visible_tasks_for", lambda *_a, **_k: True)
    monkeypatch.setattr(sub, "submission_state", state)
    monkeypatch.setattr(sub, "create_submission", make)
    monkeypatch.setattr(sub, "add_submission_part", add)
    monkeypatch.setattr(sub, "enqueue", enq)
    monkeypatch.setattr(sub, "part_matches_proof", lambda *_a, **_k: True)
    monkeypatch.setattr(sub, "city_text", lambda *_a, **_k: _async("ok"))
    monkeypatch.setattr(sub.i18n, "context", lambda *_a, **_k: _async(("ru", {})))

    async def _async(value):
        return value

    request = _Obj(app=_Obj(state=_Obj(cfg=_Obj(session_secret="s"))))
    out = _run(sub.create_submission_route(Body(), request, p))
    assert out["submission_id"] == 70
    assert goals[-1]["outcome"] == "succeeded"
    assert goals[-1]["via"] == "cookie"
    assert goals[-1]["operation"] == "task-2"
    assert "hi" not in str(goals[-1])

    async def pending(*_a, **_k):
        return {"status": "pending", "can_submit": False, "limit": 1}

    monkeypatch.setattr(sub, "submission_state", pending)
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        _run(sub.create_submission_route(Body(), request, p))
    assert goals[-1]["outcome"] == "already_processed"


def test_two_program_opens_keep_separate_flows(goals, monkeypatch):
    from handlers.forum import program as prog

    flows = iter(["flow-one", "flow-two"])

    async def track(**_k):
        return next(flows)

    import services.product_chat as pc
    monkeypatch.setattr(pc, "track", track)
    monkeypatch.setattr(pc, "telegram_transport", lambda _u: "1")

    async def ctx(_c):
        return "ru", {}

    async def city(_tid):
        return "msk"

    async def days(_code):
        return ["2026-01-02"]

    async def send(*_a, **_k):
        return None

    monkeypatch.setattr(prog.reg_i18n, "ctx_for", ctx)
    monkeypatch.setattr(prog, "_resolve_delegate_city", city)
    monkeypatch.setattr(prog, "_program_days", days)
    monkeypatch.setattr(prog, "_send_day_screen", send)

    async def answer(*_a, **_k):
        return None

    first = _Obj(from_user=_Obj(id=3), data="pds_day:2026-01-02", answer=answer, id="cb-1")
    second = _Obj(from_user=_Obj(id=3), data="pds_day:2026-01-02", answer=answer, id="cb-2")
    _run(prog.pds_day_open(first))
    _run(prog.pds_day_open(second))
    opened = [c for c in goals if c["outcome"] == "succeeded"]
    assert [c["operation"] for c in opened] == [
        "day-2026-01-02-flow-one",
        "day-2026-01-02-flow-two",
    ]
    assert opened[0]["flow_id"] != opened[1]["flow_id"]


def test_telegram_task_create_after_insert_only(goals, monkeypatch):
    from handlers.game import admin_gamification as game

    async def created(**_k):
        return 77

    monkeypatch.setattr(game, "create_task", created)
    monkeypatch.setattr(game, "_request_game_resync", lambda: None)
    monkeypatch.setattr(game, "_safe_schedule_reminder", lambda *_a, **_k: None)

    async def screen():
        return "ok", None

    monkeypatch.setattr(game, "_game_tasks_screen", screen)

    async def answer(*_a, **_k):
        return None

    data = {
        "gt_text": "body", "gt_category": "fun", "gt_coins": 1,
        "gt_proof_type": "", "gt_deadline": "2026-07-01 12:00:00",
        "pa_task_flow": "flow-task",
    }

    async def get_data():
        return data

    async def set_state(_value):
        return None

    state = _Obj(get_data=get_data, set_state=set_state)
    callback = _Obj(
        from_user=_Obj(id=9),
        answer=answer,
        message=_Obj(answer=answer),
    )
    _run(game.game_task_confirm(callback, state))
    assert goals[-1]["goal"] == "task_create"
    assert goals[-1]["outcome"] == "succeeded"
    assert goals[-1]["operation"] == "task-77"
    assert goals[-1]["flow_id"] == "flow-task"
    assert "body" not in str(goals[-1])

    async def missing(**_k):
        raise RuntimeError("db")

    monkeypatch.setattr(game, "create_task", missing)
    before = len(goals)
    with pytest.raises(RuntimeError):
        _run(game.game_task_confirm(callback, state))
    assert len(goals) == before


def test_issue_writes_real_journal(tmp_path, monkeypatch):
    import sqlite3

    from services import product_analytics as pa
    from tests.product_analytics_fixtures import TEST_HMAC_KEY, open_analytics_db
    from handlers.game import admin_shop_reserve as reserve

    path = tmp_path / "journal.db"
    open_analytics_db(str(path))
    pa.reset_for_tests()
    pa.configure(enabled=True, hmac_key=TEST_HMAC_KEY, db_path=str(path), write_timeout=0.05)
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "1")

    calls = {"n": 0}

    async def issue(_sale_id, _by):
        calls["n"] += 1
        if calls["n"] > 1:
            return None
        return {"id": 15, "telegram_id": 20, "title": "Secret Cup", "pickup_code": "Ю-1111", "event_city": "spb"}

    monkeypatch.setattr(reserve.shop_db, "issue_reservation", issue)

    async def edit(*_a, **_k):
        return None

    async def notify(*_a, **_k):
        return None

    monkeypatch.setattr(reserve, "_edit_or_answer", edit)
    monkeypatch.setattr(reserve, "_notify", notify)
    monkeypatch.setattr(reserve, "_resync", lambda: None)

    async def title():
        return "Shop"

    monkeypatch.setattr(reserve, "shop_title", title)

    async def answer(*_a, **_k):
        return None

    callback = _Obj(from_user=_Obj(id=4), data="shp_rgo:15", answer=answer, bot=_Obj())
    _run(reserve.shop_res_issue(callback))
    _run(reserve.shop_res_issue(callback))
    pa.flush(2)
    conn = sqlite3.connect(path)
    try:
        rows = list(conn.execute(
            "SELECT goal, outcome, role_code FROM interaction_events"
        ))
        blob = " ".join(str(row) for row in conn.execute("SELECT * FROM interaction_events"))
    finally:
        conn.close()
        pa.reset_for_tests()
    assert rows == [("reward", "succeeded", "participant")]
    assert "Secret" not in blob
    assert "1111" not in blob


def test_two_task_creates_and_disabled_wizard(monkeypatch):
    from handlers.game import admin_gamification as game
    import services.product_chat as pc

    seen = []
    flows = iter(["flow-a", "flow-b", None])

    async def track(**kw):
        seen.append(kw)
        return next(flows)

    monkeypatch.setattr(pc, "track", track)
    monkeypatch.setattr(pc, "telegram_transport", lambda update: f"cb-{update.id}")

    async def prompt(_key):
        return "title?"

    monkeypatch.setattr(game, "get_setting_typed", prompt)
    monkeypatch.setattr(game, "get_cancel_kb", lambda: None)

    async def answer(*_a, **_k):
        return None

    payloads = []

    def make_state():
        box = {}

        async def set_data(data):
            box.clear()
            box.update(data)
            payloads.append(dict(data))

        async def set_state(_value):
            return None

        return _Obj(set_data=set_data, set_state=set_state)

    async def open_one(callback_id):
        callback = _Obj(
            id=callback_id,
            from_user=_Obj(id=9),
            answer=answer,
            message=_Obj(answer=answer),
        )
        await game.game_task_new(callback, make_state())

    _run(open_one("1"))
    _run(open_one("2"))
    assert "operation" not in seen[0] and "operation" not in seen[1]
    assert seen[0]["delivery_key"] != seen[1]["delivery_key"]
    assert payloads[:2] == [
        {"pa_task_flow": "flow-a"},
        {"pa_task_flow": "flow-b"},
    ]

    _run(open_one("3"))
    assert payloads[2] == {}
    assert "pa_task_flow" not in payloads[2]


def test_two_text_program_opens_omit_operation(goals, monkeypatch):
    from handlers.forum import program as prog
    import services.product_chat as pc

    seen = []
    flows = iter(["flow-d1", "flow-d2"])

    async def track(**kw):
        seen.append(kw)
        return next(flows)

    monkeypatch.setattr(pc, "track", track)
    monkeypatch.setattr(pc, "telegram_transport", lambda message: f"{message.chat.id}:{message.message_id}")

    async def city(_tid):
        return "msk"

    async def days(_code):
        return ["2026-01-02"]

    async def send(*_a, **_k):
        return None

    monkeypatch.setattr(prog, "_resolve_delegate_city", city)
    monkeypatch.setattr(prog, "_program_days", days)
    monkeypatch.setattr(prog, "_send_day_screen", send)

    async def one(message_id):
        message = _Obj(from_user=_Obj(id=3), chat=_Obj(id=10), message_id=message_id)
        assert await prog.send_program_schedule_text(message) is True

    _run(one(1))
    _run(one(2))
    assert all("operation" not in call for call in seen)
    assert seen[0]["delivery_key"] != seen[1]["delivery_key"]
    opened = [c for c in goals if c["goal"] == "program_open"]
    assert [c["operation"] for c in opened] == [
        "day-2026-01-02-flow-d1",
        "day-2026-01-02-flow-d2",
    ]


def test_submit_start_skips_fsm_until_flow_and_when_disabled(monkeypatch):
    from handlers import user_actions as ua
    import services.product_chat as pc

    updates = []

    async def update_data(**kw):
        updates.append(kw)

    async def set_state(_value):
        return None

    state = _Obj(update_data=update_data, set_state=set_state)

    async def deny(_c):
        return False

    monkeypatch.setattr(ua, "ensure_tasks_registered", deny)
    callback = _Obj(from_user=_Obj(id=1), data="mytask_submit:nope")
    _run(ua.mytask_submit_start(callback, state))
    assert updates == []

    async def allow(_c):
        return True

    async def ctx(_c):
        return "ru", {}

    async def user(_tid):
        return {"event_city": "msk"}

    async def task(_tid):
        return {"id": 4, "proof_type": "", "event_city": None, "archived_at": None}

    async def off():
        return False

    async def visible(*_a, **_k):
        return True

    async def none(*_a, **_k):
        return None

    async def text(*_a, **_k):
        return "prompt"

    monkeypatch.setattr(ua, "ensure_tasks_registered", allow)
    monkeypatch.setattr(ua, "ensure_game_allowed", allow)
    monkeypatch.setattr(ua.reg_i18n, "ctx_for", ctx)
    monkeypatch.setattr(ua.reg_i18n, "tr_text", lambda raw, *_a, **_k: raw)
    monkeypatch.setattr(ua, "get_user", user)
    monkeypatch.setattr(ua, "get_task", task)
    monkeypatch.setattr(ua, "cities_module_on", off)
    monkeypatch.setattr(ua, "task_visible_to", visible)
    monkeypatch.setattr(ua, "get_active_submission", none)
    monkeypatch.setattr(ua, "get_setting_typed_for_city", none)
    monkeypatch.setattr(ua, "_build_proof_prompt", text)
    monkeypatch.setattr(ua, "_game_task_deadline_short", lambda _t: ("", False))
    monkeypatch.setattr(ua, "get_cancel_kb", lambda: None)
    monkeypatch.setattr(ua, "_game_counter_text", text)
    monkeypatch.setattr(ua, "_game_counter_kb", none)
    monkeypatch.setattr(pc, "telegram_transport", lambda _u: "cb")

    flows = iter([None, "flow-s"])

    async def track(**_k):
        return next(flows)

    monkeypatch.setattr(pc, "track", track)

    async def answer(*_a, **_k):
        return _Obj(message_id=5)

    ready = _Obj(
        from_user=_Obj(id=8),
        data="mytask_submit:4",
        answer=answer,
        message=_Obj(answer=answer),
    )
    _run(ua.mytask_submit_start(ready, state))
    assert updates[0] == {"gs_task_id": 4, "gs_parts": []}
    assert "pa_task_flow" not in updates[0]
    _run(ua.mytask_submit_start(ready, state))
    assert updates[2]["pa_task_flow"] == "flow-s"


def test_award_records_stepped_decision_not_second_success(goals):
    from handlers.game import admin_gamification as game

    _run(game._award_goal(8, 15))
    assert goals[-1]["goal"] == "task_submit"
    assert goals[-1]["outcome"] == "stepped"
    assert goals[-1]["entry_type"] == "server_result"
    assert goals[-1]["operation"] == "award-15"
    assert goals[-1]["step"] == "decision"
