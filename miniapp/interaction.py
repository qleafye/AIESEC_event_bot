"""POST /app/api/interaction: видимый визит и явное нажатие.

Личность и роль берутся только из principal и экрана. Клиент не задаёт цель, исход,
пользователя, поток и время. Cookie-вход не получает выдуманную цель. Сбой журнала
не меняет ответ. Схему журнала этот процесс не создаёт.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from miniapp.deps import Principal, principal

router = APIRouter()

_IDLE_S = 30 * 60
_MAX_BODY = 2048
_RATE = 30
_WINDOW_S = 60
_CACHE_MAX = 1024
_SEEN_TTL = _IDLE_S
_ID_TTL = 24 * 60 * 60
_EVENT_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{7,63}$")
_FORBIDDEN = frozenset({
    "goal", "outcome", "role", "user_id", "flow_id", "timestamp", "session_id",
    "url", "cookie", "initData", "init_data", "actor", "channel",
})
_KINDS = frozenset({"app_open", "screen", "button"})
_FIELDS = frozenset({"kind", "screen", "button", "event_id", "ui_version"})

# Экран Mini App: роль, раздел-тумблер, гейт маршрута.
# Роль — от экрана. Право — то же, что у маршрута, не набор всех caps.
_MINI_SCREENS = {
    "shell": ("participant", None, "open"),
    "hub": ("participant", None, "delegate"),
    # Хаб менеджера — отдельный экран. Делегатский hub не ослабляется.
    "manager_hub": ("organizer", None, "staff"),
    "program": ("participant", None, "program"),
    "tasks": ("participant", "tasks", "game"),
    "shop": ("participant", "coins", "game"),
    "profile": ("participant", "profile", "delegate"),
    "form": ("participant", "form", "form"),
    "contacts": ("participant", None, "delegate"),
    "faq": ("participant", "faq", "delegate"),
    "coins": ("participant", "coins", "game"),
    "submissions": ("participant", "tasks", "game"),
    "settings": ("organizer", "settings", "staff"),
    "applications": ("organizer", "applications", "staff"),
    "review": ("organizer", "review", "staff"),
    "admin_tasks": ("organizer", "admin_tasks", "staff"),
    "checkin": ("organizer", "checkin", "staff"),
}
_CONTROLS = {
    "nav_hub": ("hub", None, None),
    "nav_program": ("program", "program_open", None),
    "open_program": ("program", "program_open", None),
    "program_day": ("program", "program_open", None),
    "nav_tasks": ("tasks", None, None),
    "nav_shop": ("shop", "shop", None),
    "nav_profile": ("profile", None, None),
    "nav_form": ("form", "registration", None),
    "nav_contacts": ("contacts", None, None),
    "nav_faq": ("faq", None, None),
    "nav_coins": ("coins", None, None),
    "nav_settings": ("settings", "setting_change", "settings"),
    "save_setting": ("settings", "setting_save", "settings"),
    "nav_applications": ("applications", "application_view", "moderate_reg"),
    "nav_review": ("review", None, "moderate_game"),
    "nav_admin_tasks": ("admin_tasks", None, "moderate_game"),
    "nav_scanner": ("checkin", None, "checkin"),
    "submit_task": ("submissions", "task_submit", None),
}
_SCREEN_CAP = {
    "settings": "settings",
    "applications": "moderate_reg",
    "review": "moderate_game",
    "admin_tasks": "moderate_game",
    "checkin": "checkin",
}

# (actor, role, via) -> (session_id, touched_at, app_open_done)
_sessions: dict[tuple, tuple] = {}
_seen: dict[tuple, float] = {}
_hits: dict[int, list[float]] = {}
_ids: dict[str, float] = {}
# (actor, role, via, session_id) -> (expires_at, click_token)
_program_pending: dict[tuple, tuple] = {}
_PROGRAM_BUTTONS = frozenset({"nav_program", "open_program", "program_day"})
_PROGRAM_PENDING_S = 60.0


def _monotonic() -> float:
    """Часы визита. Тест подменяет только это имя, не time.monotonic всего процесса."""
    return time.monotonic()


def reset_runtime() -> None:
    _sessions.clear()
    _seen.clear()
    _hits.clear()
    _ids.clear()
    _program_pending.clear()


def session_id_for(actor: int, role: str, via: str) -> str | None:
    """Текущий визит Mini App. emit без session_id берёт его отсюда."""
    current = _sessions.get((actor, role, via))
    if current is None:
        return None
    if _monotonic() - current[1] >= _IDLE_S:
        return None
    return current[0]


def _purge_program(now: float) -> None:
    dead = [key for key, slot in _program_pending.items() if now >= slot[0]]
    for key in dead:
        _program_pending.pop(key, None)
    if len(_program_pending) <= _CACHE_MAX:
        return
    ranked = sorted(_program_pending.items(), key=lambda item: item[1][0])
    for key, _slot in ranked[: len(_program_pending) - _CACHE_MAX]:
        _program_pending.pop(key, None)


def _fresh_flow() -> str:
    """Непрозрачный id клика. В базу для выдачи номера ничего не пишем."""
    return "f" + secrets.token_hex(20)


def _take_program_success(p: Principal, kind: str, screen: str, button: str | None, now: float) -> tuple[bool, str | None]:
    """Клик в текущем визите, затем показ программы. Чужой визит и повтор экрана не успех.

    Каждый клик — отдельная попытка. Экран забирает именно её flow_id.
    """
    _purge_program(now)
    role = _MINI_SCREENS[screen][0]
    if kind == "button" and button in _PROGRAM_BUTTONS:
        session_id = _session(p, role, now, touch=True)
        if session_id is None:
            return False, None
        token = secrets.token_hex(8)
        flow = _fresh_flow()
        _program_pending[(p.telegram_id, role, p.via, session_id)] = (
            now + _PROGRAM_PENDING_S, token, flow,
        )
        _purge_program(now)
        return False, flow
    if kind != "screen" or screen != "program":
        return False, None
    session_id = session_id_for(p.telegram_id, role, p.via)
    if session_id is None:
        return False, None
    key = (p.telegram_id, role, p.via, session_id)
    slot = _program_pending.get(key)
    if slot is None or now >= slot[0] or len(slot) < 3 or not slot[1]:
        _program_pending.pop(key, None)
        return False, None
    _program_pending.pop(key, None)
    return True, slot[2]


def ui_version() -> str:
    raw = os.environ.get("PRODUCT_UI_VERSION", "").strip()
    return raw or "unknown"


def event_code() -> str:
    raw = os.environ.get("PRODUCT_ANALYTICS_EVENT", "").strip()
    return raw or "default"


def _trim(store: dict, now: float, ttl: float, stamp, limit: int) -> None:
    dead = [key for key, value in store.items() if now - stamp(value) >= ttl]
    for key in dead:
        store.pop(key, None)
    if len(store) <= limit:
        return
    ranked = sorted(store.items(), key=lambda item: stamp(item[1]))
    for key, _value in ranked[: len(store) - limit]:
        store.pop(key, None)


def _session_key(p: Principal, role: str) -> tuple:
    return (p.telegram_id, role, p.via)


def _session(p: Principal, role: str, now: float, *, touch: bool) -> str | None:
    _trim(_sessions, now, _IDLE_S, lambda item: item[1], _CACHE_MAX)
    key = _session_key(p, role)
    current = _sessions.get(key)
    fresh = current is not None and now - current[1] < _IDLE_S
    if fresh:
        if touch:
            _sessions[key] = (current[0], now, current[2])
        return current[0]
    if not touch:
        return None
    sid = "s" + secrets.token_hex(8)
    _sessions[key] = (sid, now, False)
    _trim(_sessions, now, _IDLE_S, lambda item: item[1], _CACHE_MAX)
    return sid


def _mark_open(p: Principal, role: str) -> None:
    key = _session_key(p, role)
    current = _sessions.get(key)
    if current is not None:
        _sessions[key] = (current[0], current[1], True)


def _visit_open(p: Principal, role: str, now: float) -> bool:
    current = _sessions.get(_session_key(p, role))
    return current is not None and current[2] and now - current[1] < _IDLE_S


def _limit(actor: int, now: float) -> None:
    _trim(
        _hits, now, _WINDOW_S,
        lambda bucket: bucket[-1] if bucket else 0.0,
        _CACHE_MAX,
    )
    bucket = [stamp for stamp in _hits.get(actor, []) if now - stamp < _WINDOW_S]
    if len(bucket) >= _RATE:
        _hits[actor] = bucket
        raise HTTPException(429, {"reason": "rate"})
    bucket.append(now)
    _hits[actor] = bucket


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _namespace(actor: int, event_id: str) -> str:
    from services import product_analytics as pa

    key = pa._state.key or b""
    digest = hmac.new(key, f"{actor}\n{event_id}".encode("utf-8"), hashlib.sha256).hexdigest()
    return "e" + digest[:63]


def _known_id(stored: str, now: float) -> bool:
    from services import product_analytics as pa

    _trim(_ids, now, _ID_TTL, lambda stamp: stamp, _CACHE_MAX)
    if stored in _ids:
        return True
    path = pa._state.db_path
    if not path:
        return False
    try:
        from dashboard.db import read_conn
        with read_conn(path) as conn:
            row = conn.execute(
                "SELECT 1 FROM interaction_events WHERE event_id = ?",
                (stored,),
            ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def _remember(stored: str, now: float) -> None:
    _ids[stored] = now
    _trim(_ids, now, _ID_TTL, lambda stamp: stamp, _CACHE_MAX)


def _place(p: Principal, role: str) -> tuple[str | None, str | None]:
    from services.product_analytics import _SEASON, _known_city
    from services import product_analytics as pa

    user_city = None
    draft_city = None
    season = None
    path = pa._state.db_path
    if path:
        try:
            from dashboard.db import read_conn
            from miniapp.deps import read_setting
            with read_conn(path) as conn:
                user = conn.execute(
                    "SELECT event_city FROM users WHERE telegram_id = ?",
                    (p.telegram_id,),
                ).fetchone()
                draft = conn.execute(
                    "SELECT event_city FROM reg_drafts WHERE telegram_id = ?",
                    (p.telegram_id,),
                ).fetchone()
                raw_season = read_setting(conn, "event_season")
            if user is not None and user["event_city"]:
                user_city = str(user["event_city"]).strip() or None
            if draft is not None and draft["event_city"]:
                draft_city = str(draft["event_city"]).strip() or None
            if raw_season and _SEASON.fullmatch(str(raw_season).strip()):
                season = str(raw_season).strip()
        except Exception:
            user_city = draft_city = season = None
    staff_city = (p.city or "").strip() or None
    if role == "organizer":
        raw_city = staff_city or user_city or draft_city
    else:
        raw_city = user_city or draft_city or staff_city
    city = raw_city if raw_city and _known_city(raw_city) else None
    return city, season


def _write(p: Principal, fields: dict) -> None:
    from services import product_analytics as pa

    try:
        pa.record_for_actor(
            fields,
            channel="miniapp",
            raw_id=str(p.telegram_id),
        )
    except Exception:
        return


def _base(p: Principal, *, entry: str, outcome: str, screen: str, button: str | None,
          goal: str | None, step: str, event_id: str, touch: bool,
          flow_id: str | None = None) -> dict | None:
    from services.product_analytics import METHOD_VERSION

    role = _MINI_SCREENS[screen][0]
    now = datetime.now(timezone.utc)
    stamp = _stamp(now)
    city, season = _place(p, role)
    fields = {
        "role": role,
        "channel": "miniapp",
        "entry_type": "cookie" if p.via == "cookie" else entry,
        "outcome": outcome,
        "goal": goal,
        "event_id": _namespace(p.telegram_id, event_id),
        "occurred_at": stamp,
        "received_at": stamp,
        "method_version": METHOD_VERSION,
        "ui_version": ui_version(),
        "event_code": event_code(),
        "screen": screen,
        "step": step,
    }
    session_id = _session(p, role, _monotonic(), touch=touch)
    if session_id is not None:
        fields["session_id"] = session_id
    if city is not None:
        fields["city"] = city
    if season is not None:
        fields["season"] = season
    if button and p.via != "cookie":
        fields["button"] = button
    if goal:
        if flow_id:
            fields["flow_id"] = flow_id
        else:
            try:
                from services.product_flows import resolve_flow

                operation = goal if goal in {"registration", "program_open"} else (button or goal)
                flow = resolve_flow(
                    actor=p.telegram_id,
                    channel="miniapp",
                    goal=goal,
                    operation=operation,
                    restart=False,
                    season=season,
                )
                if flow:
                    fields["flow_id"] = flow
            except Exception:
                pass
    return fields


def note_screen(p: Principal, screen: str) -> None:
    """Показ экрана после того, как маршрут его подтвердил. Фон не продлевает визит."""
    try:
        if screen not in _MINI_SCREENS:
            return
        key = (p.telegram_id, p.via, _MINI_SCREENS[screen][0], screen)
        now = _monotonic()
        _trim(_seen, now, _SEEN_TTL, lambda stamp: stamp, _CACHE_MAX)
        repeat = key in _seen
        _seen[key] = now
        fields = _base(
            p,
            entry="request_repeat" if repeat else "render",
            outcome="already_processed" if repeat else "rendered",
            screen=screen,
            button=None,
            goal=None,
            step="render",
            event_id="srv" + secrets.token_hex(8),
            touch=False,
        )
        if fields is not None:
            _write(p, fields)
    except Exception:
        return


def note_change(p: Principal, screen: str, button: str | None, *, changed: bool) -> None:
    """Полезное нажатие только когда операция реально изменила данные."""
    try:
        from services.product_analytics import enabled_from_env

        if not enabled_from_env():
            return
        if screen not in _MINI_SCREENS:
            return
        if not changed or not button or button not in _CONTROLS:
            return
        cap = _CONTROLS[button][2]
        if cap and cap not in p.caps:
            return
        fields = _base(
            p,
            entry="accepted_step",
            outcome="stepped",
            screen=screen,
            button=button,
            goal=_CONTROLS[button][1],
            step="save" if button == "save_setting" else "submit",
            event_id="srv" + secrets.token_hex(8),
            touch=True,
        )
        if fields is not None:
            _write(p, fields)
    except Exception:
        return


def _cap_for(screen: str, button: str | None) -> str | None:
    if button:
        return _CONTROLS[button][2]
    return _SCREEN_CAP.get(screen)


def _gate(request: Request, p: Principal, screen: str, gate: str) -> None:
    from dashboard.db import read_conn
    from miniapp.deps import delegate_denial, form_access_denial, game_denial, read_setting

    _role, section, _kind = _MINI_SCREENS[screen]
    with read_conn(request.app.state.cfg.db_path) as conn:
        if section and read_setting(conn, f"miniapp_section_{section}") != "on":
            raise HTTPException(403, {"reason": "section_off", "section": section})
        if gate == "staff" and screen == "manager_hub" and not p.caps:
            # Капы только из principal. Пустой набор и делегат без прав не проходят.
            raise HTTPException(403, {"reason": "staff_only"})
        if gate == "delegate" or gate == "program" or gate == "game":
            kind = delegate_denial(conn, p)
            if kind is not None:
                raise HTTPException(403, {"reason": "delegate_gate", "kind": kind})
        elif gate == "form":
            kind = form_access_denial(conn, p)
            if kind is not None:
                raise HTTPException(403, {"reason": "delegate_gate", "kind": kind})
        if gate == "game":
            code = game_denial(conn, p)
            if code is not None:
                raise HTTPException(403, {
                    "reason": "game_gate",
                    "code": code,
                    "message": "Задания и баллы для делегаций выключены",
                })


async def _read_body(request: Request) -> bytes:
    raw_len = request.headers.get("content-length")
    if raw_len is not None:
        if not raw_len.isdigit() or int(raw_len) > _MAX_BODY:
            raise HTTPException(413, {"reason": "too_large"})
    buf = bytearray()
    async for chunk in request.stream():
        if len(buf) + len(chunk) > _MAX_BODY:
            raise HTTPException(413, {"reason": "too_large"})
        buf += chunk
    return bytes(buf)


@router.post("/app/api/interaction", status_code=204, response_class=Response, response_model=None)
async def post_interaction(
    request: Request,
    p: Principal = Depends(principal),
) -> None:
    body = await _read_body(request)
    try:
        payload = json.loads(body)
    except Exception:
        raise HTTPException(400, {"reason": "bad_event"})
    if not isinstance(payload, dict) or _FORBIDDEN.intersection(payload):
        raise HTTPException(400, {"reason": "bad_event"})
    if any(isinstance(value, (dict, list)) for value in payload.values()):
        raise HTTPException(400, {"reason": "bad_event"})
    kind = payload.get("kind")
    screen = payload.get("screen")
    button = payload.get("button")
    event_id = payload.get("event_id")
    sent_ui = payload.get("ui_version")
    if kind not in _KINDS or not isinstance(screen, str) or screen not in _MINI_SCREENS:
        raise HTTPException(400, {"reason": "bad_event"})
    if not isinstance(event_id, str) or not _EVENT_ID.fullmatch(event_id):
        raise HTTPException(400, {"reason": "bad_event"})
    if sent_ui is not None and sent_ui != ui_version():
        raise HTTPException(400, {"reason": "bad_event"})
    if set(payload) - _FIELDS:
        raise HTTPException(400, {"reason": "bad_event"})
    from services.product_analytics import _BUTTONS

    goal = None
    if kind == "button":
        if not isinstance(button, str) or button not in _CONTROLS or button not in _BUTTONS:
            raise HTTPException(400, {"reason": "bad_event"})
        expected, goal, _cap = _CONTROLS[button]
        if expected != screen:
            raise HTTPException(400, {"reason": "bad_event"})
    elif button not in (None,):
        raise HTTPException(400, {"reason": "bad_event"})
    cap = _cap_for(screen, button if kind == "button" else None)
    if cap and cap not in p.caps:
        raise HTTPException(403, {"reason": "no_cap", "cap": cap})
    _role, _section, gate = _MINI_SCREENS[screen]
    _gate(request, p, screen, gate)
    if gate == "program":
        from miniapp.routers.program import program_section_visible
        try:
            visible = await program_section_visible(p)
        except Exception:
            visible = False
        if not visible:
            raise HTTPException(403, {"reason": "section_off", "section": "program"})
    now = _monotonic()
    role = _MINI_SCREENS[screen][0]
    stored = _namespace(p.telegram_id, event_id)
    if _known_id(stored, now):
        raise HTTPException(409, {"reason": "duplicate"})
    if kind == "app_open":
        _session(p, role, now, touch=True)
        if _visit_open(p, role, now):
            return
    _limit(p.telegram_id, now)
    if kind == "app_open":
        entry, outcome, step = "app_open", "opened", "open"
    elif kind == "screen":
        entry, outcome, step = "render", "rendered", "render"
    else:
        entry, outcome, step = "button", "stepped", "save" if button == "save_setting" else "submit"
    opened, flow_id = _take_program_success(
        p, kind, screen, button if kind == "button" else None, now,
    )
    if opened:
        entry, outcome, step, goal = "accepted_step", "succeeded", "confirm", "program_open"
    fields = _base(
        p, entry=entry, outcome=outcome, screen=screen,
        button=button if kind == "button" else None,
        goal=goal, step=step, event_id=event_id, touch=True,
        flow_id=flow_id,
    )
    if kind == "app_open":
        _mark_open(p, role)
    _remember(stored, now)
    if fields is None:
        return
    try:
        _write(p, fields)
    except HTTPException:
        raise
    except Exception:
        return
