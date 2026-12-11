"""Запрос «Передумал участвовать» — вопрос организаторам, не смена заявки.

Модуль не импортирует aiogram и handlers на уровне модуля: его зовёт и Mini App.
Рассылка менеджерам живёт в `notify_organizers` и подгружает бота только в момент вызова.
"""
from __future__ import annotations

import html
import logging

logger = logging.getLogger(__name__)

BUTTON = "Передумал участвовать"
QUESTION_TEXT = BUTTON
ASK = (
    "Написать организаторам, что ты больше не хочешь участвовать? "
    "Заявка останется, пока они не ответят."
)
DONE = (
    "Запрос отправлен организаторам твоего города. "
    "Заявка пока на месте — статус не менялся."
)
ALREADY = "Запрос уже у организаторов. Повторно не отправляем."
INTRO = (
    "Если больше не хочешь участвовать, можно написать организаторам. "
    "Заявка останется, пока они не ответят."
)
YES = "Да, написать организаторам"
NO = "Не сейчас"


class NotSubmitted(Exception):
    """Строки заявки нет, она отклонена или это не текущий сезон."""


def _who(telegram_id: int, username: str | None, row: dict | None) -> str:
    raw = username if username else (row or {}).get("username")
    cleaned = str(raw or "").strip().lstrip("@")
    if not cleaned or cleaned == "-":
        return f"ID: {telegram_id}"
    return f"@{cleaned}"


async def _season() -> str | None:
    from database.db import get_setting

    try:
        raw = await get_setting("event_season")
    except Exception:
        logger.exception("participation withdraw: event_season lookup failed")
        return None
    return (raw or "").strip() or None


async def open_request(telegram_id: int) -> dict:
    """Открытый вопрос с тем же текстом не дублируется. Заявку не меняет."""
    from database.db import create_question, get_user, latest_delegate_question
    from domain.regform.engine import has_submitted_anketa

    user = await get_user(telegram_id)
    if not has_submitted_anketa(user, await _season()):
        raise NotSubmitted()
    existing = await latest_delegate_question(telegram_id, QUESTION_TEXT, open_only=True)
    if existing:
        return {"created": False, "question_id": existing["id"], "text": ALREADY}
    question_id = await create_question(telegram_id, QUESTION_TEXT)
    return {"created": True, "question_id": question_id, "text": DONE}


async def view(telegram_id: int) -> dict | None:
    from database.db import latest_delegate_question
    from services.comms.questions import question_status, status_label

    row = await latest_delegate_question(telegram_id, QUESTION_TEXT, open_only=False)
    if not row:
        return None
    return {
        "question_id": row["id"],
        "status": question_status(row),
        "status_label": status_label(row),
        "answer_text": row.get("answer_text"),
        "question_text": row.get("question_text"),
    }


async def notify_organizers(bot, telegram_id: int, question_id: int, *, username: str | None = None) -> int:
    """Город делегата сужает moderate_reg. Чужой question_id не рассылается."""
    from database.db import get_question, get_stored_lang, get_user
    from domain.cities import cities_module_on, normalize_city
    from handlers.access.admin_caps import notify_by_capability

    try:
        question = await get_question(int(question_id))
        user = await get_user(int(telegram_id))
    except Exception:
        logger.exception(
            "participation withdraw: load failed telegram_id=%s question_id=%s",
            telegram_id, question_id,
        )
        return 0
    if not question or int(question.get("user_id") or 0) != int(telegram_id):
        return 0
    city = None
    try:
        if await cities_module_on():
            city = normalize_city((user or {}).get("event_city"))
    except Exception:
        logger.exception("participation withdraw: city resolve failed for %s", telegram_id)
        city = None
    en_line = ""
    try:
        if await get_stored_lang(telegram_id) == "en":
            en_line = "🌐 Читает бота на английском — отвечайте по-английски\n"
    except Exception:
        logger.exception("participation withdraw: lang lookup failed for %s", telegram_id)
    who = _who(telegram_id, username, user)
    text = question.get("question_text") or QUESTION_TEXT
    admin_text = (
        f"❓ <b>Новый вопрос от {who}:</b>\n"
        f"🆔 <code>{telegram_id}</code>\n"
        f"🧾 Вопрос #<code>{question_id}</code>\n{en_line}\n"
        f"{html.escape(str(text))}\n\n"
        f"<i>↩️ Ответьте reply'ем на это сообщение, чтобы отправить ответ.</i>"
    )
    return await notify_by_capability(
        bot, "moderate_reg", admin_text, parse_mode="HTML", city=city,
    )
