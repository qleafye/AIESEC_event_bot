"""Extra lines on a finished broadcast card. Absent keys change nothing."""
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from services.applications.decision_delivery import UNCERTAIN_OUTCOME


def annotate_card(text: str, kb, row: dict):
    uncertain = int(row.get("uncertain") or row.get("attempt_uncertain") or 0)
    blocked_n = int(row.get("attempt_blocked") or 0)
    extra = []
    if uncertain > 0:
        extra.append(f"{UNCERTAIN_OUTCOME}: {uncertain}. Повторно само не отправится.")
    if blocked_n > 0:
        extra.append(
            "Часть людей заблокировала бота. Кнопка повтора шлёт только эту рассылку "
            "и только тем, кому её ещё можно писать."
        )
    if extra:
        text = text + "\n" + "\n".join(extra)
    if blocked_n > 0 and row.get("id") is not None:
        button = InlineKeyboardButton(
            text="🔁 Повторить недоставленным",
            callback_data=f"bc_retry:{row.get('id')}",
        )
        rows = [list(row_buttons) for row_buttons in kb.inline_keyboard] if kb is not None else []
        rows.append([button])
        kb = InlineKeyboardMarkup(inline_keyboard=rows)
    return text, kb


async def attach_attempt_counts(row: dict | None) -> dict | None:
    if not row or row.get("id") is None:
        return row
    from database.db import count_attempt_states

    blocked_n, uncertain_n = await count_attempt_states(int(row["id"]))
    row["attempt_blocked"] = blocked_n
    if uncertain_n and not row.get("uncertain"):
        row["uncertain"] = uncertain_n
    return row
