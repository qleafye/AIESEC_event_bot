"""Строки экрана «ℹ️ Информация о форуме» делегата: всё, что о мероприятии уже известно.

Приёмка 10.10 (s2.menu.1): экран требовал текстовую «🗓 Дата» И «📍 Место» сразу — при заданной
только «🗓 Дата начала форума» делегат видел «пока заполняется». Теперь каждая строка
показывается сама по себе; пустой список — вызывающий пишет «пока заполняется».
"""
from __future__ import annotations

import html
import re

_MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
_DATE = re.compile(
    r"(?P<day>\d{1,2})(?:\s*[-–—]\s*\d{1,2})?"
    r"(?:\.(?P<numeric_month>\d{1,2})(?:\.(?P<numeric_year>\d{4}))?"
    r"|\s+(?P<month>" + "|".join(_MONTHS) + r")(?:\s+(?P<year>\d{4}))?)(?:\s*г\.?)?",
    re.IGNORECASE,
)
_CITY_DATE = re.compile(r"(?P<name>.+?)(?:,\s*|\s+[—–-]\s+|\s+\()(?P<tail>\d.+?)\)?$")


def _matches_start(match: re.Match, machine: str) -> bool:
    day, month, year = machine.split(".")
    named = match["month"]
    actual_month = _MONTHS.index(named.lower()) + 1 if named else int(match["numeric_month"])
    text_year = match["numeric_year"] or match["year"]
    return int(match["day"]) == int(day) and actual_month == int(month) and text_year in (None, year)


def _display_date(text: str | None, machine: str | None) -> str | None:
    if not machine:
        return text
    match = _DATE.fullmatch((text or "").strip())
    if not match or not _matches_start(match, machine):
        return machine
    if match["year"] or match["numeric_year"]:
        return text
    if match["numeric_month"]:
        return f"{match[0]}.{machine[-4:]}"
    return f"{match[0]} {machine[-4:]}"


def city_name_without_stale_date(label: str, machine: str | None) -> str:
    suffix = _CITY_DATE.fullmatch(label.strip()) if machine else None
    date = _DATE.fullmatch(suffix["tail"]) if suffix else None
    if date and not _matches_start(date, machine):
        return suffix["name"].strip()
    return label


async def delegate_event_date(code: str | None) -> str | None:
    from domain.cities import get_setting_for_city
    from services.applications.reject_rules import forum_date_for

    return _display_date(await get_setting_for_city("event_date", code), await forum_date_for(code))


async def info_lines(code: str | None, tr) -> list[str]:
    """Строки «🗓 Дата / ⌚ Время / 📍 Место / 🏙 Город» (HTML) для города делегата. `tr` —
    переводчик подписей и значений (`reg_i18n.tr_text` с языком делегата)."""
    from domain.cities import cities_module_on, city_label_or_none, get_setting_for_city
    from domain.settings.ui_text_fields import ui_text  # подписи строк — из настроек (info_*_label_text)
    from services.applications.reject_rules import forum_date_for

    machine = await forum_date_for(code)
    event_date = _display_date(await get_setting_for_city("event_date", code), machine)
    event_time = await get_setting_for_city("event_time", code)
    place_name = await get_setting_for_city("event_place_name", code)

    lines = []
    if event_date:
        date_label = html.escape(tr(await ui_text("info_date_label_text", code)))
        lines.append(f"🗓 <b>{date_label}:</b> {html.escape(tr(event_date))}")
    if event_time:
        time_label = html.escape(tr(await ui_text("info_time_label_text", code)))
        lines.append(f"⌚ <b>{time_label}:</b> {html.escape(tr(event_time))}")
    if place_name:
        place_label = html.escape(tr(await ui_text("info_place_label_text", code)))
        lines.append(f"📍 <b>{place_label}:</b> {html.escape(tr(place_name))}")
    # Город — только рядом с другими сведениями: сам по себе он делегату ничего не сообщает.
    city_text = await city_label_or_none(code) if lines and code and await cities_module_on() else None
    if city_text:
        city_text = city_name_without_stale_date(city_text, machine)
        lines.append(f"🏙 <b>{tr('Город')}:</b> {html.escape(tr(city_text))}")
    return lines
