"""Разбор аргумента /start: известный вход или чужая/устаревшая ссылка.

Известные входы остаются у своих хендлеров (резюме, реферал, метка, вечеринка, город,
волонтёр, регистрация на месте, сессии, тест, опрос, Mini App). Всё остальное — не анкета:
вызывающий отвечает текстом и не пишет воронку.
"""
from __future__ import annotations

from domain.cities import all_cities
from domain.regform.engine import PARTY_TAG_MAP
from handlers.forum.forum_deeplinks import DEEPLINKS
from services.comms.surveys import parse_survey_start
from services.forum.onsite_reg import parse_walkin_arg

UNKNOWN_START_TEXT = (
    "Эта ссылка недействительна или устарела. "
    "Нажми /start без ссылки — бот откроется обычным способом."
)

_EXACT = frozenset({"continue", "edit", "app"})


def known_start_payload(args: str | None) -> bool:
    """True — пустой /start или формат, который уже обрабатывает бот. False — чужой аргумент."""
    raw = (args or "").strip()
    if not raw or raw in _EXACT or raw in DEEPLINKS or raw in PARTY_TAG_MAP:
        return True
    if raw.isascii() and raw.isdigit():
        return True
    if raw.startswith("amb_") and raw[4:].isascii() and raw[4:].isdigit():
        return True
    if raw.startswith("src_") and len(raw) > 4:
        return True
    if raw.startswith("vol_") and len(raw) > 4:
        return True
    if raw.startswith("city_"):
        code = raw[5:]
        return any(c["code"] == code for c in all_cities())
    if parse_walkin_arg(raw)[0]:
        return True
    if raw.isascii() and parse_survey_start(raw) is not None:
        return True
    return False
