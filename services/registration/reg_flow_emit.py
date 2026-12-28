"""Цель registration для чата. Импорт с handlers.registration сохраняется.

operation всегда None: одна анкета на владельца. Выключенный сбор не импортирует
журнал и не пишет. Сбой записи не мешает анкете.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

ACTIVITY_STEPS = (
    "activity_org", "activity_forums", "activity_count", "activity_chat", "activity_break",
)
_REG_STEPS = {"start", "save", "submit", "cancel", "fail", "confirm", *ACTIVITY_STEPS}


def tracks_activity(step, data):
    return (step in ACTIVITY_STEPS and data.get("event_city") == "spb"
            and (data.get("_draft_kind") or "new") == "new"
            and (data.get("participant_type") or "full") == "full")


async def activity_event(actor, step, data, *, invalid=False):
    if tracks_activity(step, data):
        await reg_flow_emit(
            actor, "denied" if invalid else "rendered", step=step,
            screen="registration", entry_type="server_result" if invalid else "render",
            city="spb",
        )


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
