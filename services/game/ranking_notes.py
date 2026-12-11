"""Сезон и откуда берутся баллы. Имена в рейтинге этот модуль не собирает и не маскирует."""
from __future__ import annotations

import html


async def season_name() -> str:
    from database.db import get_setting

    return (await get_setting("event_season") or "").strip()


def season_sentence(name: str) -> str:
    return f"Сезон: {name}." if name else "Сезон не задан."


def coin_earn_note(lang: str = "ru") -> str:
    if lang == "en":
        return (
            "Points add up from tasks, referrals, chat and manual or table transfers. "
            "Shop purchases reduce the balance."
        )
    return (
        "Баллы складываются из заданий, приглашений, чата и ручных или табличных переносов. "
        "Покупки в магазине уменьшают баланс."
    )


def wave_earn_note(lang: str = "ru") -> str:
    if lang == "en":
        return "Points in this wave come from its tasks and referrals credited during its dates."
    return "Баллы этой волны — задания волны и приглашения, начисленные в её даты."


def chat_earn_note() -> str:
    return "Баллы недели — сообщения и реакции чата по правилам или формуле этого чата."


def ranking_note_plain(season: str, earn: str) -> str:
    note = season_sentence(season)
    return f"{note} {earn}".strip() if earn else note


def ranking_note_html(season: str, earn: str) -> str:
    return html.escape(ranking_note_plain(season, earn))
