"""Календарь города для письма об одобрении. Без даты файл не отправляем."""
from __future__ import annotations

import logging
import re
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from services.infra.timeutil import MOSCOW_TZ

logger = logging.getLogger(__name__)

_FILENAME = "forum.ics"
_HHMM = r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]"


def _clock(raw: str | None) -> time | None:
    text = (raw or "").strip()
    return datetime.strptime(text, "%H:%M").time() if re.fullmatch(_HHMM, text) else None


async def calendar_hours(city_code: str | None) -> tuple[time | None, time | None]:
    """Часы файла и предпросмотра. Текст участника не задаёт часы."""
    from domain.cities import get_setting_typed_for_city

    start = _clock(await get_setting_typed_for_city("forum_time", city_code))
    end = _clock(await get_setting_typed_for_city("forum_end_time", city_code))
    return start, end if start and end and end > start else None


def _zone(name) -> ZoneInfo:
    text = str(name).strip() if name else ""
    if not text:
        return MOSCOW_TZ
    try:
        return ZoneInfo(text)
    except Exception:
        return MOSCOW_TZ


def _ics_text(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace(";", r"\;")
        .replace(",", r"\,")
    )


def _utc_stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def build_ics(
    *, day, start: time | None, end: time | None, tz_name: str, summary: str, location: str, uid: str,
) -> bytes:
    """Один VEVENT. Время города переводится в UTC, чтобы телефон не гадал пояс."""
    zone = _zone(tz_name)
    if start is None:
        # Напоминание о дате не должно занимать весь день в календаре участника.
        timing = [f"DTSTART;VALUE=DATE:{day:%Y%m%d}", "TRANSP:TRANSPARENT"]
    else:
        timing = [f"DTSTART:{_utc_stamp(datetime.combine(day, start, tzinfo=zone))}"]
        if end and end > start:
            timing.append(f"DTEND:{_utc_stamp(datetime.combine(day, end, tzinfo=zone))}")
    now = _utc_stamp(datetime.now(timezone.utc))
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//AIESEC Event Bot//RU",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{now}",
        *timing,
        f"SUMMARY:{_ics_text(summary)}",
        f"LOCATION:{_ics_text(location)}",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ]
    return "\r\n".join(lines).encode("utf-8")


async def event_card(code: str | None) -> str:
    """The same display in chat and the Mini App, derived from the exported calendar."""
    from domain.cities import get_setting_typed_for_city, per_city_key, cities_module_on
    from database.db import get_setting
    from services.applications.reject_rules import forum_date_for

    day = await forum_date_for(code)
    start, end = await calendar_hours(code)
    zone_name = await get_setting_typed_for_city("forum_timezone", code)
    zone = _zone(zone_name)
    city_on = code and await cities_module_on()

    async def source(key, raw):
        if not raw:
            return "по умолчанию"
        if city_on and await get_setting(per_city_key(key, code)):
            return "город"
        return "общее поле"

    text = await get_setting_typed_for_city("event_time", code)
    lines = [f"Дата форума · {day or 'не задана'} · {'город' if city_on else 'общее поле'}",
             f"Текст для участника · {text or 'не задан'} · {await source('event_time', text)}",
             "Регистрация и время в описании не меняют часы календаря."]
    if not day:
        lines.append("Файл не отправится без даты форума.")
    else:
        lines.append(f"forum.ics · {zone} · {await source('forum_timezone', zone_name)}")
        if zone_name and str(zone) != zone_name:
            lines.append("Проверьте часовой пояс. Файл использует московское время.")
        for key, title, value in (("forum_time", "Начало", start), ("forum_end_time", "Окончание", end)):
            raw = await get_setting_typed_for_city(key, code)
            origin = await source(key, raw)
            if value:
                lines.append(f"{title} · {value:%H:%M} · {origin}")
            elif raw:
                lines.append(f"{title} · {origin} · проверьте формат и диапазон, в файл не попадёт")
            else:
                lines.append(f"{title} · не задано")
        if not start:
            lines.append("В файле будет только дата.")
    lines.append("Ранее отправленные файлы не обновятся.")
    return "\n".join(lines)


async def _location(city_code: str | None) -> str:
    if city_code:
        from domain.cities import cities_module_on, city_label
        if await cities_module_on():
            try:
                label = (await city_label(city_code) or "").strip()
                if label:
                    return label
            except Exception:
                logger.exception("календарь: нет названия города %s", city_code)
    from domain.cities import get_setting_typed_for_city
    from domain.settings.schema import get_setting_typed
    place = (await get_setting_typed_for_city("event_place_name", city_code) or "").strip()
    if place:
        return place
    name = (await get_setting_typed("event_name") or "").strip()
    return name or "Форум"


async def calendar_for_city(city_code: str | None) -> tuple[bytes, str] | None:
    """Байты .ics и имя файла. None — у города нет даты форума."""
    from domain.cities import get_setting_typed_for_city
    from domain.settings.schema import get_setting_typed
    from services.applications.reject_rules import forum_date_for

    raw_date = await forum_date_for(city_code)
    if not raw_date:
        return None
    try:
        day = datetime.strptime(raw_date, "%d.%m.%Y").date()
    except ValueError:
        return None
    start, end = await calendar_hours(city_code)
    tz_name = await get_setting_typed_for_city("forum_timezone", city_code) or ""
    summary = (await get_setting_typed("event_name") or "").strip() or "Форум"
    location = await _location(city_code)
    slug = city_code or "all"
    uid = f"forum-{slug}-{day.strftime('%Y%m%d')}@aiesec"
    return build_ics(
        day=day, start=start, end=end, tz_name=str(tz_name),
        summary=summary, location=location, uid=uid,
    ), _FILENAME


async def send_forum_calendar(bot, telegram_id: int, city_code: str | None) -> Exception | None:
    """Вложение к письму об одобрении. Нет даты или сбой отправки — тишина, письмо уже ушло."""
    try:
        built = await calendar_for_city(city_code)
        if built is None:
            return
        data, filename = built
        from aiogram.types import BufferedInputFile
        await bot.send_document(telegram_id, BufferedInputFile(data, filename=filename))
    except Exception as exc:
        logger.exception("календарь: не ушло %s", telegram_id)
        return exc
