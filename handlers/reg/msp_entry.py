"""Вход участника на конференцию и бесплатную регистрацию на выборы МСП."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database import db
from database.survey_db import get_survey_progress, get_survey_wait
from domain.regform.engine import has_submitted_anketa
from domain.settings.schema import get_setting_typed
from handlers.states import Registration
from services.comms.surveys import parse_survey_start

CONFERENCE_LINK = "msp_conference"
CLOSED = "Регистрация на эти выборы МСП закрыта. Текущие варианты участия — в /start."
AFTER_ELECTION = (
    "Ты зарегистрирован(а) на выборы МСП. Нажми /start, чтобы проверить запись "
    "или открыть анкету конференции."
)


async def active_id():
    from services.comms.msp_forms import active_msp
    return await active_msp()


async def is_election(poll_id):
    from services.comms.msp_forms import is_msp
    return await is_msp(poll_id)


def _own_chat(message, uid):
    chat = getattr(message, "chat", None)
    return getattr(chat, "type", None) == "private" and chat.id == uid


async def pause_wait(uid, wait=None):
    """Снять ожидание текста МСП, сохранив вопрос, выбранные варианты и очередь уточнений."""
    if wait is None:
        wait = await get_survey_wait(uid)
    if wait and await is_election(wait["poll_id"]):
        async with db._connect() as conn:
            await conn.execute(
                "UPDATE survey_progress SET state='active' WHERE poll_id=? AND user_id=? "
                "AND current_qid=? AND state='awaiting_text'",
                (wait["poll_id"], uid, wait["current_qid"]),
            )
            await conn.commit()


def _busy_hint(current):
    if current == Registration.receipt_upload.state:
        return ("Сейчас бот ждёт чек за конференцию. Пришли чек или нажми «Оплачу позже» "
                "под реквизитами. Затем нажми /start и выбери «Выборы МСП».")
    if current.startswith("Registration:"):
        return ("Открыта анкета конференции. Ответь на её последний вопрос и заверши анкету. "
                "Затем нажми /start и выбери «Выборы МСП». Текущий шаг сохранён.")
    return "Заверши текущий диалог и нажми /start, чтобы вернуться к выбору регистрации."


async def entry_denial(message, uid, state, poll_id):
    if not _own_chat(message, uid):
        return "Открой регистрацию на выборы МСП в личном чате с ботом."
    if poll_id != await active_id():
        return CLOSED
    current = await state.get_state() if state is not None else None
    if current:
        return _busy_hint(current)
    wait = await get_survey_wait(uid)
    if wait and wait["poll_id"] != poll_id:
        if await is_election(wait["poll_id"]):
            await pause_wait(uid, wait)
        else:
            return ("Сначала ответь на открытый вопрос другого опроса. "
                    "Затем вернись к выборам МСП через /start.")
    return None


async def _conference_status(uid, current):
    user = await db.get_user(uid)
    season = await get_setting_typed("event_season")
    if has_submitted_anketa(user, season):
        status = {"pending": "заявка на рассмотрении", "approved": "заявка одобрена"}
        payment = {"paid": "оплата подтверждена", "receipt_sent": "чек на проверке"}
        parts = [status.get(user.get("status"), "анкета подана")]
        if current == Registration.receipt_upload.state:
            parts.append("ожидается чек")
        elif user.get("payment_status") in payment:
            parts.append(payment[user["payment_status"]])
        elif user.get("payment_status") in ("not_paid", "overdue"):
            from handlers.payment import should_offer_receipt_upload
            if await should_offer_receipt_upload(uid):
                parts.append("срок оплаты истёк" if user["payment_status"] == "overdue" else "ожидается оплата")
        if await db.get_reg_draft(uid):
            parts.append("есть черновик изменений")
        return ", ".join(parts)
    if await db.get_reg_draft(uid) or (current or "").startswith("Registration:"):
        return "анкета не завершена"
    if user and user.get("season") == season and user.get("status") == "rejected":
        return "заявка отклонена"
    return "анкета не подана"


async def _menu(message, state, bot, pid):
    uid = message.from_user.id
    progress = await get_survey_progress(pid, uid)
    election = ("регистрации пока нет" if not progress else
                "регистрация завершена" if progress["state"] == "done" else "анкета не завершена")
    current = await state.get_state()
    conference = await _conference_status(uid, current)
    username = (await bot.me()).username
    base = f"https://t.me/{username}?start="
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Выборы МСП · бесплатно", url=f"{base}survey_{pid}")],
        [InlineKeyboardButton(text="Конференция · по тарифу", url=base + CONFERENCE_LINK)],
    ])
    text = (f"Выборы МСП — {election}.\nКонференция — {conference}.\n\n"
            "Выбери, куда зарегистрироваться. Можно заполнить обе анкеты в любом порядке. "
            "Вернуться к выбору и проверить запись можно через /start.")
    if current:
        text += "\n\n" + _busy_hint(current)
    await message.answer(text, reply_markup=kb)


async def try_start(message, state, bot, args):
    """Вход МСП обрабатывается до обычного сброса Registration в /start."""
    raw = (args or "").strip()
    uid = message.from_user.id
    poll_id = parse_survey_start(raw) if raw.isascii() and len(raw) <= 64 else None
    if poll_id is not None and poll_id <= 2**63 - 1 and await is_election(poll_id):
        from handlers.comms.survey_delegate import open_from_deeplink
        await open_from_deeplink(message, state, poll_id)
        return True
    if not _own_chat(message, uid):
        return False
    if raw and raw != CONFERENCE_LINK:
        await pause_wait(uid)
        return False
    if raw == CONFERENCE_LINK:
        await pause_wait(uid)
        current = await state.get_state()
        if not current:
            return False
        await message.answer(_busy_hint(current))
        return True
    pid = await active_id()
    if pid is None:
        return False
    await pause_wait(uid)
    from handlers.reg.decision_on_start import deliver_pending_personal_decision
    await deliver_pending_personal_decision(message, bot)
    await _menu(message, state, bot, pid)
    return True


async def conference_outro(text):
    if await active_id():
        return text + "\n\nНажми /start, чтобы проверить запись или зарегистрироваться на выборы МСП бесплатно."
    return text
