"""Opt-in staff workflows. Every route recalculates the actor and action scope."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from database import db
from database.staff_assignments import scoped_schema
from domain.access.assignments import Assignment, decide, load_access
from domain.cities import city_codes, city_label, city_scope, get_setting_typed_for_city, set_admin_city
from miniapp.deps import Principal, principal
from services.access import workspace as desk
from services.access.person_label import person_label
from services.forum import event_editor
from services.forum.calendar_file import event_card
from services.forum.program import has_program_content
from services.infra.timeutil import msk_now
from services.registration import manager_preview as preview, source_links
from shared.staff_access import LABELS, ROLES, tokens

router = APIRouter(prefix="/app/api/workspace")


@dataclass
class Session:
    uid: int
    scope: str
    access: object
    caps: set

    def need(self, *rights):
        if not self.caps.intersection(rights):
            raise HTTPException(403, "Недостаточно прав для этого города")

    def fresh(self, version):
        if version != self.access.version:
            raise HTTPException(409, "Назначения или город изменились. Обновите страницу.")


async def session(p: Principal = Depends(principal)):
    access = await load_access(p.telegram_id)
    scope = await desk.effective_scope(p.telegram_id, access)
    caps = access.caps(scope)
    if not access.workspace or not caps or not p.is_staff:
        raise HTTPException(403, "Рабочий стол недоступен")
    return Session(p.telegram_id, scope, access, caps)


async def guarded(operation):
    try:
        return await operation
    except (ValueError, PermissionError, RuntimeError) as exc:
        raise HTTPException(409, "Проверьте права, город, данные и актуальность карточки.") from exc


@router.get("")
async def home(request: Request, s: Session = Depends(session)):
    from domain.cities import cities_module_on
    cities = {c: await city_label(c) for c in city_codes() if s.access.caps(c)} if await cities_module_on() else {}
    if s.access.caps("*"):
        cities["*"] = "Все города"
    rows = await desk.tasks(s.caps, s.scope)
    for row in rows:
        section = row["path"].split("/")[0]
        if section in {"applications", "questions", "settings", "admin-tasks", "scanner", "figures"}:
            key = {"scanner": "checkin", "figures": "stats", "admin-tasks": "admin_tasks"}.get(section, section)
            if await db.get_setting("miniapp_section_" + key) == "off":
                row["path"] = ""
    bot_name = request.app.state.cfg.bot_username
    return dict(chat_url=f"https://t.me/{bot_name}" if bot_name else None,
                stage=await desk.stage(s.scope), inspecting=bool(request.cookies.get("staff_preview")), cities=cities, scope=s.scope, tasks=rows, version=s.access.version,
                season=await db.get_setting("event_season") or "YouLead 27")


class Edit(BaseModel):
    version: str
    value: str


@router.post("/city")
async def city(body: Edit, s: Session = Depends(session)):
    s.fresh(body.version)
    if not s.access.caps(body.value) or not await set_admin_city(s.uid, body.value):
        raise HTTPException(403, "Город недоступен")
    return {"ok": True}


@router.get("/event")
async def event(s: Session = Depends(session)):
    s.need("event", "settings")
    if s.scope == "*":
        raise HTTPException(409, "Выберите город")
    async with db._connect() as conn:
        data = await event_editor.snapshot(conn, s.scope)
    return dict(text=await event_card(s.scope), settings="settings" in s.caps, **data)


class EventEdit(BaseModel):
    version: str
    revision: str
    changes: dict[str, str]


@router.post("/event")
async def save_event(body: EventEdit, s: Session = Depends(session)):
    s.need("event", "settings")
    s.fresh(body.version)
    await guarded(event_editor.save(s.uid, s.scope, body.version, body.revision, body.changes))
    return await event(s)


@router.get("/program")
async def program(s: Session = Depends(session)):
    s.need("settings", "program")
    if s.scope == "*":
        raise HTTPException(409, "Выберите город")
    return dict(filled=await has_program_content(s.scope),
                visible=await get_setting_typed_for_city("menu_program", s.scope) == "on",
                media=bool(s.caps & {"settings", "program_media"}))


@router.get("/links")
async def links(request: Request, mode: Literal["sources", "mine"], page: int = 0, s: Session = Depends(session)):
    s.need(*(["source_links"] if mode == "mine" else ["stats", "source_links"]))
    username = request.app.state.cfg.bot_username
    counts = dict(await db.get_source_stats(city_scope=city_scope(s.scope)))
    tags = await desk.my_links(s.uid, s.scope) if mode == "mine" else [
        tag for tag in counts if source_links.is_valid_tag(tag)
    ]
    start = max(page, 0) * 20
    return dict(rows=[dict(tag=t, count=counts.get(t, 0),
                           link=source_links.build_link(username, t) if username and mode == "mine" else "")
                      for t in tags[start:start+20]], more=start+20 < len(tags))


@router.post("/links")
async def create_link(request: Request, body: Edit, s: Session = Depends(session)):
    s.need("source_links")
    s.fresh(body.version)
    tag = source_links.clean_tag(body.value)
    username = request.app.state.cfg.bot_username
    if not username or not source_links.is_valid_tag(tag):
        raise HTTPException(400, "Проверьте имя бота и метку. Допустимы 1–60 латинских букв, цифр, _ и -.")
    await desk.remember_link(s.uid, s.scope, tag)
    return {"link": source_links.build_link(username, tag)}


@router.get("/preview")
async def registration(track: str, season: str, s: Session = Depends(session)):
    s.need("preview", "settings")
    steps = await guarded(preview.scenario(s.access, s.scope, track, season))
    return dict(steps=steps, drafts=await preview.pending(s.uid, s.access, s.scope))


class Draft(Edit):
    key: str


@router.post("/draft")
async def make_draft(body: Draft, s: Session = Depends(session)):
    s.fresh(body.version)
    return {"id": await guarded(preview.draft(s.uid, s.scope, body.key, body.value, body.version))}


@router.post("/draft/{draft_id}")
async def finish_draft(draft_id: int, body: Edit, s: Session = Depends(session)):
    s.fresh(body.version)
    if body.value not in ("publish", "cancel"):
        raise HTTPException(400, "Нужно подтверждение")
    await guarded(preview.finish(s.uid, s.scope, draft_id, body.version, body.value == "publish"))
    return {"ok": True}


def _team(s):
    s.need("team", "settings")
    if not s.access.superadmin:
        s.need("team")
        if s.scope == "*":
            raise HTTPException(403, "Сначала выберите город")


@router.get("/team")
async def team(s: Session = Depends(session)):
    _team(s)
    people = {}
    async with db._connect() as conn:
        converted = await scoped_schema(conn)
    for row in await db.list_staff():
        uid = row["telegram_id"]
        if not s.access.superadmin and (row["city"] != s.scope or row["role"] == "owner"):
            continue
        if uid not in people:
            people[uid] = await person_label(uid)
    roles = {name: meta for name, meta in ROLES.items() if s.access.superadmin or
             name not in ("city_lead", "owner") and set(meta["default_caps"]) <= s.caps}
    return dict(people=people, roles=roles, enabled=converted, labels=LABELS, admin=s.access.superadmin)


class Grant(BaseModel):
    uid: int
    role: str
    scope: str
    expires: str | None = None
    allow: set[str] = set()
    deny: set[str] = set()
    version: str
    target: str
    remove: bool = False

    def row(self):
        return Assignment(self.role, self.scope, self.expires or None, frozenset(self.allow), frozenset(self.deny))


def _assignment(r):
    return Assignment(r["role"], r["city"] or "*", r["expires_at"], frozenset(tokens(r.get("extra_caps"))),
                      frozenset(tokens(r.get("denied_caps"))), not r.get("scoped"))


@router.get("/team/{uid}")
async def employee(uid: int, s: Session = Depends(session)):
    _team(s)
    if uid <= 0:
        raise HTTPException(400, "Нужен ID сотрудника")
    access = await load_access(uid)
    if access.superadmin and not s.access.superadmin:
        raise HTTPException(403, "Это назначение недоступно")
    async with db._connect() as conn:
        import aiosqlite
        conn.row_factory = aiosqlite.Row
        rows = [_assignment(dict(r)) for r in await conn.execute_fetchall(
            "SELECT * FROM staff WHERE telegram_id=?", (uid,),
        )]
    visible = [r for r in rows if s.access.superadmin or (r.scope == s.scope and r.role != "owner")]
    if not s.access.superadmin and rows and not visible:
        raise HTTPException(403, "Сотрудник другого города")
    caps = access.caps(s.scope)
    if not s.access.superadmin:
        caps &= s.caps
    return dict(assignments=visible, version=access.version, rights=sorted(caps),
                example=await desk.tasks(caps, s.scope, example=True) if visible or access.superadmin else [])


@router.post("/team/{uid}/inspect")
async def inspect_employee(uid: int, response: Response, body: Edit, s: Session = Depends(session)):
    s.fresh(body.version)
    card = await employee(uid, s)
    if body.value != card["version"] or not card["example"]:
        raise HTTPException(409, "Карточка изменилась или нет доступных действий")
    response.set_cookie("staff_preview", "1", max_age=900, path="/app/api", httponly=True, samesite="lax")
    return {"example": card["example"]}


@router.post("/exit")
async def exit_preview(response: Response):
    response.delete_cookie("staff_preview", path="/app/api")
    return {"ok": True}


@router.post("/team/check")
async def check_assignment(body: Grant, s: Session = Depends(session)):
    from domain.access.assignments import authorize_change
    import aiosqlite

    _team(s)
    if body.uid <= 0 or body.scope != s.scope:
        raise HTTPException(403, "Проверьте город и сотрудника")
    async with db._connect() as conn:
        if not await scoped_schema(conn):
            raise HTTPException(409, "Сначала выполните переход назначений")
        await guarded(authorize_change(conn, s.uid, body.uid, body.row(), body.version, body.target, body.remove))
        conn.row_factory = aiosqlite.Row
        rows = [_assignment(dict(r)) for r in await conn.execute_fetchall(
            "SELECT * FROM staff WHERE telegram_id=? AND NOT (role=? AND COALESCE(city,'*')=?)",
            (body.uid, body.role, body.scope),
        )]
        settings = dict(await conn.execute_fetchall("SELECT key,value FROM bot_settings WHERE key GLOB 'role_*'"))
    if not body.remove:
        rows.append(body.row())
    after = decide(rows, settings, msk_now().date())
    codes = [*city_codes(), "*"] if s.access.superadmin else [s.scope]
    return {c: sorted(after.caps(c) if s.access.superadmin else after.caps(c) & s.caps) for c in codes}


@router.post("/team")
async def save_assignment(body: Grant, s: Session = Depends(session)):
    _team(s)
    if body.uid <= 0 or body.scope != s.scope:
        raise HTTPException(403, "Проверьте город и сотрудника")
    await guarded(db.change_assignment(s.uid, body.uid, body.row(), actor_version=body.version,
                                       target_version=body.target, remove=body.remove))
    return {"ok": True}


async def _template_state(conn, role):
    from hashlib import sha256
    from shared.staff_access import role_caps_key, role_enabled_key

    if role not in ROLES:
        raise HTTPException(400, "Неизвестный профиль")
    settings = dict(await conn.execute_fetchall(
        "SELECT key,value FROM bot_settings WHERE key IN (?,?)", (role_caps_key(role), role_enabled_key(role)),
    ))
    active = settings.get(role_enabled_key(role), "on") == "on"
    explicit = tokens(settings.get(role_caps_key(role)))
    caps = (explicit or set(ROLES[role]["default_caps"])) & LABELS.keys()
    rows = await conn.execute_fetchall(
        "SELECT telegram_id,city,expires_at,added_at FROM staff WHERE role=? AND "
        "(expires_at IS NULL OR expires_at>=?) ORDER BY telegram_id,city", (role, msk_now().date().isoformat()),
    )
    revision = sha256(repr((role, settings, rows)).encode()).hexdigest()
    return dict(revision=revision, enabled=active, caps=sorted(caps),
                affected=[dict(uid=r[0], scope=r[1] or "*", expires=r[2]) for r in rows] if active else [])


@router.get("/profiles/{role}")
async def profile(role: str, s: Session = Depends(session)):
    if not s.access.superadmin:
        raise HTTPException(403, "Общие профили доступны суперадминистратору")
    async with db._connect() as conn:
        return await _template_state(conn, role)


class TemplateChange(BaseModel):
    version: str
    revision: str
    caps: set[str]


@router.post("/profiles/{role}")
async def change_template(role: str, body: TemplateChange, s: Session = Depends(session)):
    from domain.access.assignments import read_access
    from shared.staff_access import role_caps_key

    if not s.access.superadmin or body.caps - LABELS.keys():
        raise HTTPException(403, "Общий профиль недоступен")
    async with db._connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        actor = await read_access(conn, s.uid)
        current = await _template_state(conn, role)
        if not actor.superadmin or actor.version != body.version or current["revision"] != body.revision:
            raise HTTPException(409, "Изменились права или список сотрудников. Откройте профиль заново.")
        key = role_caps_key(role)
        new = ";".join(k for k in LABELS if k in body.caps) or "—"
        await conn.execute("INSERT OR REPLACE INTO bot_settings(key,value) VALUES(?,?)", (key, new))
        await conn.execute(
            "INSERT INTO staff_audit(created_at,admin_id,action,setting_key,old_value,new_value) "
            "VALUES(?,?,'role_template',?,?,?)",
            (msk_now().isoformat(), s.uid, key, ";".join(current["caps"]), new),
        )
        await conn.commit()
    db._WRITE_GENERATION[0] += 1
    return {"ok": True}
