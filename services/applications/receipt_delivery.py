"""Delivery of the result of one committed receipt review."""
from __future__ import annotations

import json
import logging

from database import db
from domain.settings.schema import get_setting_typed
from services.applications.receipt_moderation import receipt_token
from services.comms import quiet_hours

logger = logging.getLogger(__name__)
_UNCERTAIN = "receipt notice delivery unconfirmed"


class SupersededReceipt(Exception):
    """The decision was committed but the participant has moved on."""


def manager_delivery_error(exc: Exception) -> str:
    if isinstance(exc, SupersededReceipt):
        return "Чек уже изменился. Уведомление пропущено."
    logger.warning("receipt notice failed (%s)", type(exc).__name__)
    return "Решение сохранено. Доставку уведомления подтвердить не удалось."


async def _current(conn, uid, status, token):
    if status not in ("paid", "not_paid") or not token:
        return False
    rows = await conn.execute_fetchall(
        "SELECT receipt_file_id, COALESCE(receipt_attempt_id, receipt_message_id) "
        "FROM users WHERE telegram_id=? AND payment_status=?", (uid, status),
    )
    return bool(rows and token == receipt_token(*rows[0]))


async def send_receipt_notice(bot, now, uid, *, status, token, reviewer, text, menu):
    """Return the moderator's delivery note using the actual enqueue time."""
    due = await quiet_hours.defer_until(now, uid)
    if due:
        template = await get_setting_typed("quiet_hours_manager_notice_text")
        notice = (template or "Уведомление отложено до {time}.").replace("{time}", due.strftime("%H:%M"))
        payload = {
            "text": text, "parse_mode": "HTML", "reply_markup": quiet_hours.serialize_markup(menu),
            "receipt_decision": status, "receipt_token": token, "reviewer": reviewer,
        }
    async with db._connect() as conn:
        await conn.execute("BEGIN IMMEDIATE" if due else "BEGIN")
        if not await _current(conn, uid, status, token):
            raise SupersededReceipt()
        if due:
            await conn.execute(
                "INSERT INTO delayed_notifications (user_id, kind, payload, due_at, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (uid, quiet_hours.KIND_TEXT, json.dumps(payload, ensure_ascii=False),
                 due.strftime("%Y-%m-%d %H:%M:%S"), now.strftime("%Y-%m-%d %H:%M:%S")),
            )
            await conn.commit()
            return notice
    await bot.send_message(uid, text, parse_mode="HTML", reply_markup=menu)
    return ""


async def flush_receipt_notice(bot, row_id, uid, payload, now_str):
    """Persist the claim and validate the submission before entering Telegram."""
    async with db._connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        current = await _current(conn, uid, payload.get("receipt_decision"), payload.get("receipt_token"))
        claim = await conn.execute(
            "UPDATE delayed_notifications SET sent_at=?, error=? WHERE id=? AND sent_at IS NULL",
            (now_str, _UNCERTAIN if current else "receipt decision superseded", row_id),
        )
        await conn.commit()
        if claim.rowcount != 1 or not current:
            return
    try:
        await bot.send_message(
            uid, payload["text"], parse_mode="HTML",
            reply_markup=quiet_hours._rebuild_markup(payload.get("reply_markup")),
        )
    except Exception as exc:
        logger.warning("receipt notice row %s unconfirmed (%s)", row_id, type(exc).__name__)
        try:
            await bot.send_message(payload["reviewer"], "Решение по чеку сохранено. "
                                   "Доставку отложенного уведомления подтвердить не удалось.")
        except Exception as report_error:
            logger.warning("receipt notice row %s moderator alert failed (%s)", row_id, type(report_error).__name__)
        return
    await db.mark_delayed_notification_sent(row_id, now_str)
