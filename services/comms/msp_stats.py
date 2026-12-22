"""Сводка и доступ к ответам общей регистрации на выборы МСП."""
import aiosqlite

from database import db

ACCESS_DENIED = "Отчёт по выборам МСП доступен владельцу с правом рассылки в разделе «Все города»."
UNAVAILABLE = "Отчёт по выборам МСП доступен в контуре конференции."


async def is_msp_survey(poll_id: int) -> bool:
    try:
        from services.comms.msp_forms import is_msp
    except ImportError:
        # Код регистрации может быть откачен раньше схемы. Сохранённая метка
        # продолжает защищать ответы в карточках, выгрузках и напоминаниях.
        async with db._connect() as conn:
            async with conn.execute(
                "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'msp_forms'"
            ) as cur:
                if await cur.fetchone() is None:
                    return False
            async with conn.execute("SELECT 1 FROM msp_forms WHERE poll_id = ?", (poll_id,)) as cur:
                return await cur.fetchone() is not None
    return await is_msp(poll_id)


async def report_access_error(admin_id: int | None) -> str | None:
    from domain.access.assignments import load_access
    from domain.cities import ALL_CITIES, admin_selected_city
    from domain.settings.schema import get_setting_typed

    if admin_id is None:
        return ACCESS_DENIED
    access = await load_access(admin_id)
    owner = access.superadmin or any(
        row.role == "owner" and row.scope == ALL_CITIES for row, _ in access.entries
    )
    if not owner or not access.allows("broadcast", ALL_CITIES):
        return ACCESS_DENIED
    if await admin_selected_city(admin_id) not in (None, ALL_CITIES):
        return ACCESS_DENIED
    if not access.superadmin and await db.get_staff_city(admin_id):
        return ACCESS_DENIED
    if await get_setting_typed("event_type") != "conference":
        return UNAVAILABLE
    return None


async def form_season(poll_id: int) -> str | None:
    async with db._connect() as conn:
        async with conn.execute("SELECT season FROM msp_forms WHERE poll_id = ?", (poll_id,)) as cur:
            row = await cur.fetchone()
            return row[0] if row else None


async def overview(poll_id: int) -> dict | None:
    from domain.settings.schema import get_setting_typed

    season = (await get_setting_typed("event_season") or "").strip()
    async with db._connect() as conn:
        conn.row_factory = aiosqlite.Row
        async with conn.execute(
            """
            WITH form AS (
                SELECT season, season = ? AS current_season
                FROM msp_forms WHERE poll_id = ?
            ), progress AS (
                SELECT user_id, state FROM survey_progress WHERE poll_id = ?
            ), conference AS (
                SELECT telegram_id, status, payment_status
                FROM users
                WHERE season = (SELECT season FROM form WHERE current_season)
                    AND NULLIF(TRIM(registration_date), '') IS NOT NULL
            )
            SELECT season, current_season,
                (SELECT COUNT(*) FROM progress WHERE state = 'done') AS registered,
                (SELECT COUNT(*) FROM progress WHERE state != 'done') AS drafts,
                (SELECT COUNT(*) FROM conference) AS submitted,
                (SELECT COUNT(*) FROM conference WHERE status = 'approved') AS approved,
                (SELECT COUNT(*) FROM conference WHERE payment_status = 'paid') AS paid,
                (SELECT COUNT(*) FROM progress JOIN conference ON telegram_id = user_id
                    WHERE state = 'done') AS both
            FROM form
            """,
            (season, poll_id, poll_id),
        ) as cur:
            row = await cur.fetchone()
    if row is None:
        return None
    result = dict(row)
    result["unique"] = result["registered"] + result["submitted"] - result["both"]
    result["active"] = False
    if result["current_season"]:
        try:
            from services.comms.msp_forms import active_msp
        except ImportError:
            return result
        result["active"] = await active_msp() == poll_id
    return result
