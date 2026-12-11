"""Callback alerts longer than Telegram's 200 characters.

A short alert stays a popup. A longer body is sent as a normal message, and the
callback is still answered so the button stops spinning. The ack says the full
text was sent only after that send succeeds. If the send raises, or there is no
message to send, the callback gets a popup with the start of the text instead.
"""

_ALERT_MAX = 200
_SENT_ACK = "Полный текст отправил сообщением."
_FAIL_PREFIX = "Полный текст не доставился. "


def _failed_alert(body: str) -> str:
    room = _ALERT_MAX - len(_FAIL_PREFIX)
    snippet = body[:room]
    if len(body) > len(snippet) and room > 1:
        snippet = body[: room - 1].rstrip() + "…"
    return (_FAIL_PREFIX + snippet)[:_ALERT_MAX]


async def answer_full(callback, text: str) -> None:
    body = text or ""
    if len(body) <= _ALERT_MAX:
        await callback.answer(body, show_alert=True)
        return
    message = getattr(callback, "message", None)
    send = getattr(message, "answer", None)
    sent = False
    if send is not None:
        try:
            await send(body)
            sent = True
        except Exception:
            sent = False
    if sent:
        await callback.answer(_SENT_ACK, show_alert=False)
        return
    await callback.answer(_failed_alert(body), show_alert=True)
