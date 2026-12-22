"""Аудитория рассылки по открытой регистрации на выборы МСП."""
from config import config
from database import db
from database.survey_db import finished_survey_user_ids
from domain.access.assignments import read_access
from domain.cities import ALL_CITIES, admin_selected_city


async def context(admin_id: int) -> dict | None:
    if admin_id not in config.ADMIN_IDS:
        return None
    try:
        from services.comms.msp_forms import active_msp
    except ModuleNotFoundError as exc:
        if exc.name == "services.comms.msp_forms":
            return None
        raise
    poll_id = await active_msp()
    if poll_id is None:
        return None
    header = await admin_selected_city(admin_id)
    if header not in (None, ALL_CITIES):
        return None
    async with db._connect() as conn:
        access = await read_access(conn, admin_id)
        if not access.allows("broadcast", ALL_CITIES) or await db._staff_city_on(conn, admin_id):
            return None
    return {"poll": poll_id, "season": await db.get_setting("event_season"),
            "owner": admin_id, "header": header, "access": access.version}


async def recipients(poll_id: int) -> set[int]:
    return {uid for uid in await finished_survey_user_ids(poll_id) if uid > 0}
