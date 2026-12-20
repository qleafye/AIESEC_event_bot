"""A synthetic registration. Never dispatch participant updates or touch participant state."""
from hashlib import sha256
import re

import aiosqlite

from database import db
from domain.access.assignments import read_access
from domain.cities import get_setting_typed_for_city, is_per_city, per_city_key
from domain.regform import engine, consent_pdf
from domain.settings.schema import SETTINGS_SCHEMA
from domain.settings.validation import validate_setting_value
from services.infra.timeutil import msk_now
from services.registration.lookup import top_chips
from services.registration.channel import channel_cta

MESSAGES = {
    "first": ("Первый запуск", "start_text"),
    "registered": ("Повторный запуск в текущем сезоне", "start_text_registered"),
    "past": ("Участник прошлого сезона", "start_text_returning"),
    "sent": ("Заявка на рассмотрении", "reg_complete_text"),
    "approved": ("Одобрение", "approve_text"),
    "denied": ("Отказ", "reject_text"),
    "again": ("После отказа · можно подать заново", "start_text_rejected"),
    "closed": ("После отказа · повторная подача закрыта", "reg_resubmit_closed_text"),
}
MEDIA = "start_photo_file_id"


def _prompt_key(step, track):
    # Полная анкета читает reg_prompt_<шаг> и городской слой. Вечеринка читает
    # суффикс __party, только если такой ключ есть в реестре. Короткая форма
    # читает общий текст и своего ключа не имеет: предлагать полный ключ нельзя,
    # публикация попала бы в полную анкету.
    base = "reg_prompt_" + step
    if track == "party_overnight":
        party = base + "__party"
        return party if party in SETTINGS_SCHEMA else None
    if track != "full":
        return None
    return base if base in SETTINGS_SCHEMA else None


def _target(base, scope):
    if base == MEDIA:
        return base
    if base not in SETTINGS_SCHEMA or not (
        base in {key for _, key in MESSAGES.values()} or base.startswith("reg_prompt_")
    ):
        raise ValueError("unknown_step")
    return per_city_key(base, scope) if scope != "*" and is_per_city(base) else base


def _can(access, scope, key, action):
    caps = access.caps(scope)
    media = "content_media" if key == MEDIA else "content_text"
    if "__city__" not in key and not access.allows("common", "*"):
        return False
    return "settings" in caps or {action, media, "preview"} <= caps


async def scenario(access, scope, track, season):
    if not {"settings", "preview"} & access.caps(scope):
        raise PermissionError("preview_denied")
    if track not in ("full", "short", "party") or not season or len(season) > 40:
        raise ValueError("invalid_profile")
    if scope == "*":
        raise ValueError("select_city")
    track = "party_overnight" if track == "party" else track
    async with db.settings_snapshot():
        steps = []
        for name, (title, key) in MESSAGES.items():
            text = str(await get_setting_typed_for_city(key, scope) or "")
            steps.append({"id": name, "label": title, "base": key,
                          "text": text.replace("{season}", season).replace("{name}", "Анна")})
        studying = await engine.studying_statuses(scope)
        answers = {"participant_type": track, "event_city": scope,
                   "education_status": next(iter(studying), "Студент")}
        flags = await engine.form_v2_flags(scope)
        questions = []
        for step in await engine.enabled_steps(answers, scope):
            spec = await engine.step_spec(step, track, scope, flags=flags)
            key = _prompt_key(step, track)
            choices = list(spec.get("options") or [])
            if step in ("university", "city") and spec.get("lookup"):
                choices = await top_chips(step, scope) if spec["lookup"]["chips_enabled"] else []
                if await engine.lookup_other_allowed(step):
                    choices.append("Другой вуз" if step == "university" else "Другой город")
            questions.append({"id": step, "label": spec["label"], "base": key if key in SETTINGS_SCHEMA else None,
                              "text": spec["prompt"], "help": spec.get("help"), "choices": choices,
                              "edit": False})
        consent = []
        for label, key in await engine.registration_consent_entries(scope):
            file_id, _ = await consent_pdf.attachment(key, scope)
            origin = "город" if await consent_pdf.local_pdf_id(key, scope) else "общий" if file_id else "нет файла"
            consent.append(f"{label} · PDF · {origin}")
        steps[0]["consent"] = consent
        steps[0]["media"] = bool(await db.get_setting(MEDIA))
        steps[0]["edit_media"] = _can(access, scope, MEDIA, "draft")
        steps[3:3] = questions
        for item in steps:
            if not item["base"]:
                continue
            key = _target(item["base"], scope)
            local = await db.get_setting(key)
            item.update(origin=("общее значение" if key == item["base"] else
                                "город" if local else "наследуется, правка только для города"),
                        edit=_can(access, scope, key, "draft"))
            if item["edit"]:
                item["raw"] = local or await db.get_setting(item["base"]) or item["text"]
        by_id = {item["id"]: i for i, item in enumerate(steps)}
        channel = await channel_cta(scope)
        if channel:
            steps[by_id["sent"]]["channel"] = {key: channel[key] for key in ("label", "url")}
        outcomes = {"first": ["begin"], "registered": ["approved", "denied"], "past": ["begin"],
                    "sent": ["approved", "denied"], "approved": [], "denied": ["again", "closed"],
                    "again": ["begin"], "closed": []}
        for i, item in enumerate(steps):
            if item["id"] in outcomes:
                item["next"] = [3 if dest == "begin" else by_id[dest] for dest in outcomes[item["id"]]]
            else:
                item["next"] = [i + 1]
            item["back"] = 0 if i <= 3 else by_id["denied"] if item["id"] in ("closed", "again") else (
                by_id["sent"] if item["id"] in ("approved", "denied") else i - 1)
    return steps


def _clean(key, value):
    if not value.strip() or len(value) > 4000 or value.strip().startswith("/"):
        raise ValueError("invalid_content")
    if key == MEDIA and not re.fullmatch(r"[a-zA-Z0-9_-]{10,256}", value):
        raise ValueError("invalid_file")
    clean, error = validate_setting_value(key, value)
    if error or not clean:
        raise ValueError(error or "invalid_content")
    return clean


async def _snapshot(conn, key):
    rows = await conn.execute_fetchall(
        "SELECT key,value FROM bot_settings WHERE key IN (?,?) ORDER BY key", (key, key.split("__city__")[0]),
    )
    return dict(rows).get(key), sha256(repr([tuple(r) for r in rows]).encode()).hexdigest()


async def draft(uid, scope, base, content, version):
    key = _target(base, scope)
    value = _clean(key, content)
    async with db._connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        access = await read_access(conn, uid)
        if access.version != version or not _can(access, scope, key, "draft"):
            raise PermissionError("draft_denied")
        previous, revision = await _snapshot(conn, key)
        cur = await conn.execute(
            "INSERT INTO staff_drafts(author,scope,setting_key,previous,proposed,revision,created_at) "
            "VALUES(?,?,?,?,?,?,?)", (uid, scope, key, previous, value, revision, msk_now().isoformat()),
        )
        await conn.commit()
        return cur.lastrowid


async def pending(uid, access, scope):
    async with db._connect() as conn:
        conn.row_factory = aiosqlite.Row
        rows = await conn.execute_fetchall("SELECT * FROM staff_drafts WHERE scope=? AND state='pending'", (scope,))
    items = []
    for row in rows:
        key = row["setting_key"]
        publish = _can(access, scope, key, "publish")
        if publish or (row["author"] == uid and _can(access, scope, key, "draft")):
            items.append(dict(id=row["id"], key=key, author=row["author"], before=row["previous"],
                              after=row["proposed"], publish=publish, own=row["author"] == uid))
    return items


async def finish(uid, scope, draft_id, version, publish):
    async with db._connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        access = await read_access(conn, uid)
        rows = await conn.execute_fetchall(
            "SELECT author,setting_key,proposed,revision FROM staff_drafts "
            "WHERE id=? AND scope=? AND state='pending'", (draft_id, scope),
        )
        if access.version != version or not rows:
            raise PermissionError("draft_changed")
        author, key, value, revision = rows[0]
        if publish:
            if not _can(access, scope, key, "publish") or _target(key.split("__city__")[0], scope) != key:
                raise PermissionError("publish_denied")
            previous, actual = await _snapshot(conn, key)
            if revision != actual:
                raise PermissionError("setting_changed")
            value = _clean(key, value)
            await conn.execute("INSERT OR REPLACE INTO bot_settings(key,value) VALUES(?,?)", (key, value))
            await conn.execute(
                "INSERT INTO staff_audit(created_at,admin_id,subject_id,action,city,setting_key,old_value,new_value) "
                "VALUES(?,?,?,'preview_publish',?,?,?,?)",
                (msk_now().isoformat(), uid, author, scope, key, previous, value),
            )
        elif author != uid:
            raise PermissionError("not_author")
        await conn.execute("UPDATE staff_drafts SET state=?,published_by=? WHERE id=?",
                           ("published" if publish else "cancelled", uid if publish else None, draft_id))
        await conn.commit()
    if publish:
        db._WRITE_GENERATION[0] += 1
        await db._maybe_enqueue_translation(key, value)
