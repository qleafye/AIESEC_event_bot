"""Аудитории МСП в обычном редакторе рассылок конференции."""
from dataclasses import dataclass, field

from config import config
from database import db
from database.survey_db import finished_survey_user_ids
from domain.access.assignments import read_access
from domain.cities import ALL_CITIES, admin_selected_city
from services.forum import conference_entry


@dataclass
class Audience:
    context: dict
    election: set[int] = field(default_factory=set)
    conference: set[int] = field(default_factory=set)

    @property
    def ids(self) -> set[int]:
        return self.election | self.conference


async def _everyone(conn, *, members):
    async with conn.execute(
        "SELECT p.id, m.season, p.status FROM msp_forms m JOIN polls p ON p.id = m.poll_id "
        "JOIN bot_settings s ON s.key = 'event_season' AND TRIM(s.value) = m.season "
        "WHERE m.season != '' AND p.kind = 'survey' AND p.city IS NULL "
        "AND (p.status = 'open' OR (p.status = 'closed' AND p.closed_at IS NOT NULL)) "
        "AND EXISTS (SELECT 1 FROM bot_settings WHERE key = 'event_type' AND value = 'conference')"
    ) as cur:
        form = await cur.fetchone()
    if not form:
        return None
    poll, season, status = form
    group = Audience({"poll": poll, "season": season, "poll_status": status})
    if not members:
        return group

    async with conn.execute(
        "SELECT user_id FROM survey_progress WHERE poll_id = ? AND state = 'done' "
        "AND typeof(user_id) = 'integer' AND user_id > 0", (poll,),
    ) as cur:
        group.election = {row[0] for row in await cur.fetchall()}
    # Чек или открытый срок оплаты требуют решения даже после смены тарифа на бесплатный.
    # Тариф, город и льготу проверяет штатный допуск в том же снимке SQLite.
    async with conn.execute(
        "SELECT telegram_id FROM users WHERE typeof(telegram_id) = 'integer' AND telegram_id > 0 "
        "AND season = ? AND status = 'approved' "
        "AND NULLIF(TRIM(registration_date), '') IS NOT NULL "
        "AND (payment_status = 'paid' OR (COALESCE(payment_status, '') IN ('', 'not_paid') "
        "AND COALESCE(payment_due, '') = '' AND COALESCE(receipt_file_id, '') = ''))",
        (season,),
    ) as cur:
        async for (uid,) in cur:
            if await conference_entry.denial(conn, uid) is None:
                group.conference.add(uid)
    return group


async def load(admin_id: int, *, everyone=False, members=False) -> Audience | None:
    if admin_id not in config.ADMIN_IDS:
        return None
    try:
        from services.comms.msp_forms import active_msp
    except ModuleNotFoundError as exc:
        if exc.name == "services.comms.msp_forms":
            return None
        raise
    header = await admin_selected_city(admin_id)
    if header not in (None, ALL_CITIES):
        return None
    async with db._connect() as conn:
        await conn.execute("BEGIN")
        access = await read_access(conn, admin_id)
        if not access.allows("broadcast", ALL_CITIES) or await db._staff_city_on(conn, admin_id):
            return None
        if everyone:
            group = await _everyone(conn, members=members)
            if group is None:
                return None
        else:
            poll = await active_msp()
            if poll is None:
                return None
            group = Audience({"poll": poll, "season": await db.get_setting("event_season")})
            if members:
                group.election = {uid for uid in await finished_survey_user_ids(poll) if uid > 0}
    group.context.update(owner=admin_id, header=header, access=access.version)
    return group
