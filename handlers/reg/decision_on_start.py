"""Ordinary /start delivers one blocked personal decision. Not a broadcast replay."""
import logging

logger = logging.getLogger(__name__)


async def deliver_pending_personal_decision(message, bot) -> None:
    user = getattr(message, "from_user", None)
    user_id = getattr(user, "id", None)
    if user_id is None or bot is None:
        return
    try:
        from services.applications.decision_delivery import deliver_blocked_on_start
        await deliver_blocked_on_start(bot, int(user_id))
    except Exception:
        logger.exception("personal decision on /start failed for %s", user_id)
