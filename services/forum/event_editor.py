"""Only city overrides may be edited from the staff event card."""
from hashlib import sha256
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from database import db
from domain.access.assignments import read_access
from domain.cities import city_codes, per_city_key
from domain.settings.schema import SETTINGS_SCHEMA
from domain.settings.validation import validate_setting_value
from services.forum.calendar_file import _clock
from services.infra.timeutil import msk_now

FIELDS = ("forum_date", "event_time", "forum_time", "forum_end_time", "forum_timezone",
          "event_place_name", "event_place_address", "contact_person")


async def snapshot(conn, scope):
    if scope not in city_codes():
        raise ValueError("select_city")
    keys = [*FIELDS, *(per_city_key(key, scope) for key in FIELDS), "event_city_enabled"]
    rows = await conn.execute_fetchall(
        f"SELECT key,value FROM bot_settings WHERE key IN ({','.join('?' for _ in keys)}) ORDER BY key", keys,
    )
    values = dict(rows)
    fields = {k: dict(label=SETTINGS_SCHEMA[k]["label"], local=values.get(per_city_key(k, scope)) or "",
                      common=values.get(k) or "") for k in FIELDS}
    # The calendar and day-of-event jobs only use the city's own date.
    fields["forum_date"]["common"] = ""
    return dict(fields=fields, revision=sha256(repr((scope, rows)).encode()).hexdigest(),
                editable=values.get("event_city_enabled") == "on")


async def save(uid, scope, version, revision, changes):
    if not changes or changes.keys() - set(FIELDS):
        raise ValueError("invalid_fields")
    async with db._connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        actor = await read_access(conn, uid)
        if actor.version != version or not actor.workspace or not actor.caps(scope) & {"event", "settings"}:
            raise PermissionError("access_changed")
        state = await snapshot(conn, scope)
        if not state["editable"] or state["revision"] != revision:
            raise ValueError("event_changed")
        fields = state["fields"]
        for key, raw in changes.items():
            value = raw.strip()
            if value:
                value, error = validate_setting_value(key, value)
                if error or not value:
                    raise ValueError("invalid_value")
                if key == "forum_timezone":
                    try:
                        ZoneInfo(value)
                    except ZoneInfoNotFoundError as e:
                        raise ValueError("unknown_zone") from e
            local = per_city_key(key, scope)
            old = fields[key]["local"]
            if value == old:
                continue
            fields[key]["local"] = value
            if value:
                await conn.execute("INSERT OR REPLACE INTO bot_settings(key,value) VALUES(?,?)", (local, value))
            else:
                await conn.execute("DELETE FROM bot_settings WHERE key=?", (local,))
            await conn.execute(
                "INSERT INTO staff_audit(created_at,admin_id,action,city,setting_key,old_value,new_value) "
                "VALUES(?,?,'event_edit',?,?,?,?)", (msk_now().isoformat(), uid, scope, local, old, value),
            )
        if changes.keys() & {"forum_time", "forum_end_time"}:
            start, end = [fields[k]["local"] or fields[k]["common"] for k in ("forum_time", "forum_end_time")]
            if end and (not _clock(start) or not _clock(end) or _clock(end) <= _clock(start)):
                raise ValueError("invalid_range")
        await conn.commit()
    db._WRITE_GENERATION[0] += 1
