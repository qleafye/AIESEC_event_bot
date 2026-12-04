"""Досылка немедленной рассылки после перезапуска.

`bc_go` пишет снимок (кому и чем слать) до старта прогона. Успех сразу попадает в
`broadcast_deliveries`. На старте строка `broadcasts` со статусом sending, у которой нет
живого прогона, продолжается тем же `run_broadcast`: чаты из журнала пропускаются.
Отложенные рассылки сюда не входят — у них своё возобновление.
"""
import json
import logging

from database.db import (
    delivered_broadcast_chat_ids,
    finish_broadcast,
    list_unfinished_immediate_broadcasts,
    save_broadcast_resume,
)
from services.comms.broadcast_run import is_broadcast_live, run_broadcast

logger = logging.getLogger(__name__)


async def save_immediate_resume(
    broadcast_id: int, audience, album, kind: str, html, from_chat_id, message_id,
    markup, important: bool, mute_skipped: int,
) -> None:
    """Снимок, без которого после рестарта рассылку нельзя повторить тем же содержимым."""
    payload = {
        "audience": [int(chat_id) for chat_id in audience],
        "kind": "album" if album else kind,
        "html": html,
        "from_chat_id": from_chat_id,
        "message_id": message_id,
        "album": album,
        "markup": markup,
        "important": bool(important),
        "mute_skipped": int(mute_skipped or 0),
    }
    await save_broadcast_resume(broadcast_id, payload)


def _album_ok(album) -> bool:
    if not isinstance(album, list) or not album:
        return False
    return all(
        isinstance(item, dict) and item.get("type") and item.get("file_id") for item in album
    )


def _resume_plan(payload) -> list[int] | None:
    """Список получателей, если снимок можно отправить ещё раз. Иначе None."""
    if not isinstance(payload, dict) or not isinstance(payload.get("audience"), list):
        return None
    try:
        audience = [int(chat_id) for chat_id in payload["audience"]]
    except (TypeError, ValueError):
        return None
    kind = payload.get("kind")
    if kind == "text" and isinstance(payload.get("html"), str):
        return audience
    if (
        kind == "media"
        and payload.get("from_chat_id") is not None
        and payload.get("message_id") is not None
    ):
        return audience
    if kind == "album" and _album_ok(payload.get("album")):
        return audience
    return None


def _payload(row: dict) -> dict | None:
    raw = row.get("resume_json")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


async def _make_send_one(bot, payload: dict):
    """Тот же способ доставки, что у `bc_go`: текст, копия сообщения или альбом."""
    from handlers.comms.admin_broadcasts import _media_from_album_dicts, _render_broadcast
    from services.scheduler import (
        apply_important_prefix,
        important_prefix,
        load_recipient_langs,
        markup_from_fsm,
        recipient_markup,
        send_mute_offer_if_eligible,
    )

    kind = payload["kind"]
    important = bool(payload.get("important"))
    html = payload.get("html")
    prefix = await important_prefix() if important else ""
    langs = await load_recipient_langs() if not important else None
    base = markup_from_fsm(payload.get("markup"))

    if kind == "album":
        album = payload.get("album") or []

        async def send_album(chat_id, _album=album):
            media = _media_from_album_dicts(_album, prefix if important else None)
            rendered = []
            for item in media:
                cap = item.caption
                if isinstance(cap, str):
                    fresh = await _render_broadcast(bot, chat_id, cap)
                    if fresh is not cap:
                        item = item.model_copy(update={"caption": fresh})
                rendered.append(item)
            results = await bot.send_media_group(chat_id, rendered)
            message_ids = [m.message_id for m in results]
            extra_mid = await send_mute_offer_if_eligible(bot, chat_id, important, langs)
            if extra_mid is not None:
                message_ids.append(extra_mid)
            return message_ids

        return send_album

    if kind == "text":
        async def send_text(chat_id):
            markup = await recipient_markup(chat_id, important, base, langs)
            text = apply_important_prefix(html, important, prefix)
            text = await _render_broadcast(bot, chat_id, text)
            result = await bot.send_message(chat_id, text, reply_markup=markup)
            return [result.message_id]

        return send_text

    async def send_media(chat_id):
        markup = await recipient_markup(chat_id, important, base, langs)
        caption = apply_important_prefix(html, important, prefix) if important else None
        if isinstance(caption, str):
            caption = await _render_broadcast(bot, chat_id, caption)
        result = await bot.copy_message(
            chat_id, from_chat_id=payload["from_chat_id"], message_id=payload["message_id"],
            caption=caption, reply_markup=markup,
        )
        return [result.message_id]

    return send_media


async def _mark_interrupted(bot, row: dict) -> None:
    """Продолжить нельзя: статус один раз, автору одно письмо. Следующий старт строку не видит."""
    bid = int(row["id"])
    sent = len(await delivered_broadcast_chat_ids(bid))
    await finish_broadcast(bid, "interrupted", sent, 0, 0)
    logger.warning(
        "broadcast %s: продолжить нельзя, статус interrupted, уже ушло %s", bid, sent,
    )
    admin_id = row.get("admin_id")
    if not admin_id or bot is None:
        return
    text = (
        f"Рассылка №{bid} оборвалась при перезапуске. Уже ушло {sent}. Хвост не дослан."
    )
    try:
        await bot.send_message(admin_id, text)
    except Exception as e:
        logger.warning(
            "broadcast %s: автору не написали, что хвост не дослан: %s: %s",
            bid, type(e).__name__, e,
        )


async def resume_sending_broadcasts(bot) -> None:
    """Старт: sending без живого прогона досылается. Чужой журнал отложенной рассылки не трогаем."""
    rows = await list_unfinished_immediate_broadcasts()
    for row in rows:
        bid = int(row["id"])
        try:
            await _resume_one(bot, row)
        except Exception:
            logger.error(
                "broadcast %s: досылка после перезапуска не удалась", bid, exc_info=True,
            )


async def _resume_one(bot, row: dict) -> None:
    bid = int(row["id"])
    if is_broadcast_live(bid):
        logger.info("broadcast %s: прогон ещё жив, хвост не дублирую", bid)
        return
    payload = _payload(row)
    audience = _resume_plan(payload)
    if audience is None:
        await _mark_interrupted(bot, row)
        return
    already = await delivered_broadcast_chat_ids(bid)
    if is_broadcast_live(bid):
        return
    remaining = [chat_id for chat_id in audience if chat_id not in already]
    send_one = await _make_send_one(bot, payload)
    if is_broadcast_live(bid):
        return
    logger.warning(
        "broadcast %s: продолжаю после перезапуска, в журнале %s, осталось %s",
        bid, len(already), len(remaining),
    )
    await run_broadcast(
        bid, remaining, send_one,
        mute_skipped=int(payload.get("mute_skipped") or 0),
        prior_delivered=len(already),
    )
