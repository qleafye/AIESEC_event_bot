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
CHAT_STARTS = frozenset({"chatcity", "chatrating", "chatclean", "chatreconcile"})


async def refresh_start_state(args: str | None, state) -> bool:
    """Reload a city deep link missing from the warm cache, then leave an open wizard.

    Language pick is not a Registration state, so its deeplink stash survives.
    `?start=edit` is handled after this and opens editing again."""
    raw = (args or "").strip()
    if raw.startswith("city_"):
        code = raw[5:]
        if code and not any(city["code"] == code for city in all_cities()):
            from domain.cities import ensure_cities_fresh
            await ensure_cities_fresh(ttl=0)
    current = await state.get_state() or ""
    # Keep the pre-reset state for the manager hint decision in cmd_start.
    if current.startswith("Registration:"):
        await state.clear()
        return True
    return False


def known_start_payload(args: str | None) -> bool:
    """True — пустой /start или формат, который уже обрабатывает бот. False — чужой аргумент."""
    raw = (args or "").strip()
    if not raw or raw in _EXACT or raw in DEEPLINKS or raw in CHAT_STARTS or raw in PARTY_TAG_MAP:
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
