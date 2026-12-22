"""Подпись города события в анкете и карточке заявки."""

from domain.settings.schema import get_setting_typed

FORUM_CITY_LABEL = "Город форума"
CONFERENCE_CITY_LABEL = "Город конференции"


async def event_city_heading() -> str:
    if await get_setting_typed("event_type") == "conference":
        return CONFERENCE_CITY_LABEL
    return FORUM_CITY_LABEL
