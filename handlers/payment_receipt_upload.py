"""Telegram receipt metadata checks and participant events for the payment handler."""
import logging

from aiogram import types


logger = logging.getLogger(__name__)
_RECEIPT_DOC_MIME_ALLOWLIST = ("application/pdf",)
_RECEIPT_MAX_BYTES = 10 * 1024 * 1024


def _receipt_too_large(file_size) -> bool:
    return bool(file_size) and file_size > _RECEIPT_MAX_BYTES


def receipt_file_error(media, *, document: bool) -> str | None:
    if document and media is not None and media.mime_type not in _RECEIPT_DOC_MIME_ALLOWLIST:
        return "payment_receipt_bad_type_text"
    if (media is None or not (media.file_id or "").strip()
            or (media.file_size is not None and media.file_size <= 0)):
        return "payment_receipt_invalid_text"
    if _receipt_too_large(media.file_size):
        return "payment_receipt_doc_too_large_text" if document else "payment_receipt_photo_too_large_text"
    return None


async def receipt_entry(message: types.Message, *, allowed_type: bool) -> None:
    try:
        from services.product_chat import telegram_transport, track

        actor_id = message.from_user.id
        await track(
            surface="participant_payment", channel="telegram", raw_id=actor_id,
            goal="receipt", entry_type="button", outcome="stepped" if allowed_type else "failed",
            button="receipt_file", screen="payment", step="submit",
            delivery_key=telegram_transport(message), operation=f"pay:{actor_id}",
        )
    except Exception:
        logger.warning("Receipt entry metric unavailable")


async def receipt_outcome(telegram_id: int, outcome: str) -> None:
    try:
        from services.applications.applications import product_emit

        await product_emit(
            telegram_id, "receipt", outcome, role="participant", channel="telegram",
            operation=f"pay:{telegram_id}", step="submit" if outcome == "succeeded" else "fail",
            screen="payment", button="receipt_file", entry_type="server_result",
        )
    except Exception:
        logger.warning("Receipt result metric unavailable")
