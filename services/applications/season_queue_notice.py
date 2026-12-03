"""Подпись сезона самой заявки и предупреждение мастера «Новый сезон».

Очередь менеджера не фильтрует `users.season`: незакрытая заявка названного сезона
остаётся в рабочей очереди, и «Принять всех» её тоже берёт. Этот модуль только
считает и подписывает. Он не переносит строки, не меняет статус и не читает
`prev_season` — это сезон прошлого участия возвращенца, не сезон этой заявки.

Пустой текущий сезон и нулевой счёт предупреждения не дают.
"""
from __future__ import annotations

import html

from database.db import count_unclosed_applications_of_season
from domain.settings.schema import get_setting_typed
from services.infra.ru_plural import ru_plural

# Тот же служебный штамп, что `mark_season_ended` пишет в `users.season`, когда
# закрываемый сезон не был назван. Карточка возвращенца так же читает его из
# `prev_season`. Человеку литерал не показываем.
UNNAMED_SEASON = "legacy"

APPLICATION_SEASON_KIND = "application_season"


def application_season_badge(own_season: str | None, current_season: str | None) -> dict | None:
    """Чип сезона этой заявки (`users.season`), если оба названия заданы и различаются.

    Пустая сторона или совпадение с текущим `event_season` — `None`: ложной пометки нет.
    `prev_season` сюда не передают.
    """
    own = (own_season or "").strip()
    current = (current_season or "").strip()
    if not own or not current or own == current:
        return None
    if own == UNNAMED_SEASON:
        text = "Сезон заявки: прошлое событие"
    else:
        text = f"Сезон заявки: {own}"
    return {"kind": APPLICATION_SEASON_KIND, "text": text}


async def application_season_badge_for(user: dict) -> dict | None:
    """Бейдж для карточки. Текущий сезон — `event_season`, не поле строки."""
    current = await get_setting_typed("event_season")
    return application_season_badge(user.get("season"), current)


async def season_change_warning_html(
    old_season: str | None,
    new_season: str | None,
    *,
    city_scope=None,
) -> str:
    """Строка экрана «Начать сезон?» или пустая строка.

    Считаются незакрытые заявки именно `old_season` в `city_scope`. Пустой
    закрываемый сезон, то же имя нового сезона и нулевой счёт — пустая строка.
    Город в текст не подставляется: число уже ограничено переданным скоупом.
    """
    old = (old_season or "").strip()
    new = (new_season or "").strip()
    if not old or not new or old == new:
        return ""
    count = await count_unclosed_applications_of_season(old, city_scope=city_scope)
    if count <= 0:
        return ""
    noun = ru_plural(count, "незакрытая заявка", "незакрытые заявки", "незакрытых заявок")
    verb = ru_plural(count, "останется", "останутся", "останутся")
    name = html.escape(old)
    return (
        f"• ⚠️ Сезон «{name}»: {count} {noun} {verb} в рабочей очереди. "
        "Групповое «Принять всех» их тоже берёт.\n"
    )
