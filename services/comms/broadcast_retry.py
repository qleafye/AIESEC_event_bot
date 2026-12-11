"""Ручной повтор только тем, чей attempt ещё blocked.

Успех второй раз не уходит. Сетевой сбой на повторе становится uncertain и
останавливает пачку: такой исход сам не переотправляется. Обычный /start сюда
не входит — он отдаёт личное решение, а не старые рассылки.

Перед занятием строки заново проверяются статус рассылки, снимок, сезон, город
автора, отказ, молчание и согласие. Кому писать уже нельзя, строка остаётся blocked.
"""
import json
import logging

from database.db import (
    claim_blocked_attempt,
    get_broadcast,
    get_reg_started_by_id,
    get_user,
    notice_blocked_ids,
    record_broadcast_delivery,
    set_broadcast_attempt,
    split_ids_by_season,
)
from services.comms.broadcast_run import classify_send_error
from services.infra.timeutil import msk_now

logger = logging.getLogger(__name__)

_RETRY_OK = frozenset({"done", "stopped", "interrupted"})
_FILE_KINDS = frozenset({"photo", "video", "document", "audio"})


def _counts(**over) -> dict:
    out = {
        "delivered": 0,
        "blocked": 0,
        "uncertain": 0,
        "missing_payload": False,
        "skipped": 0,
        "mutable_content": False,
        "not_finished": False,
    }
    out.update(over)
    return out


def _payload(row: dict) -> dict | None:
    raw = row.get("resume_json")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _frozen(payload: dict) -> bool:
    """Текст и file_id из снимка. Живые from_chat_id/message_id — не снимок."""
    kind = payload.get("kind")
    if kind == "text":
        return isinstance(payload.get("html"), str)
    if kind == "photo":
        photo = payload.get("photo")
        return isinstance(photo, str) and bool(photo)
    if kind == "album":
        album = payload.get("album")
        if not isinstance(album, list) or not album:
            return False
        return all(
            isinstance(item, dict)
            and item.get("type") in _FILE_KINDS
            and isinstance(item.get("file_id"), str)
            and bool(item.get("file_id"))
            for item in album
        )
    if kind == "media":
        return (
            isinstance(payload.get("file_id"), str)
            and bool(payload.get("file_id"))
            and payload.get("file_kind") in _FILE_KINDS
        )
    return False


async def _send_one(bot, payload: dict, chat_id: int):
    from services.comms.broadcast_resume import _make_send_one

    send_one = await _make_send_one(bot, payload)
    return await send_one(chat_id)


async def _consent_still_asked(row: dict) -> bool:
    key = (row.get("consent_key") or "").strip()
    if not key:
        return True
    from domain.regform.engine import broadcast_consent_entries

    entries = await broadcast_consent_entries()
    return key in {item_key for _label, item_key in entries}


async def _may_receive(chat_id: int, *, important: bool, muted: set[int], past: set[int], city_ok: set[int]) -> bool:
    if chat_id in past or chat_id not in city_ok:
        return False
    if not important and chat_id in muted:
        return False
    user = await get_user(chat_id)
    if user:
        return user.get("status") != "rejected"
    return await get_reg_started_by_id(chat_id) is not None


async def retry_blocked(bot, broadcast_id: int, chat_ids: list[int]) -> dict:
    """Повтор только blocked-строк, которым эту рассылку ещё можно писать."""
    row = await get_broadcast(int(broadcast_id))
    if not row:
        return _counts(missing_payload=True)
    if row.get("status") not in _RETRY_OK:
        return _counts(not_finished=True)
    payload = _payload(row)
    if payload is None:
        return _counts(missing_payload=True)
    if not _frozen(payload):
        return _counts(mutable_content=True)
    if not await _consent_still_asked(row):
        return _counts(skipped=len(chat_ids))

    important = bool(payload.get("important")) or bool(row.get("important"))
    muted: set[int] = set()
    if not important:
        muted = await notice_blocked_ids("broadcasts", msk_now())
    _current, past_ids = await split_ids_by_season([int(chat_id) for chat_id in chat_ids])
    past = set(past_ids)
    from services.comms.broadcast_scope import restrict_to_sender_city

    city_ok = set(await restrict_to_sender_city(row.get("admin_id"), [int(chat_id) for chat_id in chat_ids]))

    delivered = 0
    blocked = 0
    uncertain = 0
    skipped = 0
    for chat_id in chat_ids:
        cid = int(chat_id)
        if not await _may_receive(cid, important=important, muted=muted, past=past, city_ok=city_ok):
            skipped += 1
            continue
        if not await claim_blocked_attempt(int(broadcast_id), cid):
            continue
        try:
            message_ids = await _send_one(bot, payload, cid)
        except Exception as exc:
            kind = classify_send_error(exc)
            await set_broadcast_attempt(int(broadcast_id), cid, kind, str(exc)[:300])
            if kind == "uncertain":
                uncertain += 1
                break
            blocked += 1
            continue
        await set_broadcast_attempt(int(broadcast_id), cid, "delivered", "")
        delivered += 1
        for message_id in message_ids or []:
            try:
                await record_broadcast_delivery(int(broadcast_id), cid, int(message_id))
            except Exception:
                logger.warning(
                    "broadcast %s: повтор %s ушёл, журнал message_id не записался",
                    broadcast_id, cid, exc_info=True,
                )
    return _counts(
        delivered=delivered, blocked=blocked, uncertain=uncertain, skipped=skipped,
    )
