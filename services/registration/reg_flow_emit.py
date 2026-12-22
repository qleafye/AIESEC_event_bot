"""Цель registration для чата. Импорт с handlers.registration сохраняется.

operation всегда None: одна анкета на владельца. Выключенный сбор не импортирует
журнал и не пишет. Сбой записи не мешает анкете.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_REG_STEPS = {"start", "save", "submit", "cancel", "fail", "confirm"}


async def reg_flow_emit(
    actor,
    outcome: str,
    *,
    channel: str = "telegram",
    restart: bool = False,
    flow_id: str | None = None,
    step: str | None = None,
    screen: str | None = None,
    button: str | None = None,
    entry_type: str = "server_result",
    session_id: str | None = None,
    city: str | None = None,
    season: str | None = None,
    via: str | None = None,
):
    try:
        from services.product_analytics import enabled_from_env
        if not enabled_from_env():
            return None
        from services.product_flows import emit
    except Exception:
        return None
    try:
        return await emit(
            actor, "registration", outcome,
            channel=channel, role="participant", operation=None,
            city=city, season=season, session_id=session_id,
            step=step if step in _REG_STEPS else None,
            screen=screen, button=button,
            entry_type=entry_type, restart=restart, flow_id=flow_id,
            via=via if via == "cookie" else None,
        )
    except Exception:
        logger.warning("registration flow event dropped")
        return None
