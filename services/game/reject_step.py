"""Следующий шаг после отклонения сдачи — один на чат и на Mini App.

Кнопка ведёт в `mytask_submit` только если тот её примет. Архив, задание не для
этого делегата, сдача уже на проверке и исчерпанный лимит дают текст без кнопки.
Модуль без aiogram: его зовут и бот, и веб.
"""
from __future__ import annotations


def resubmit_sentence(label: str) -> str:
    return (
        f"Следующий шаг: нажмите «{label}» "
        "и пришлите новую сдачу этого задания."
    )


async def submission_reject_step(task: dict, user_id: int) -> tuple[str, dict | None]:
    """Текст шага и кнопка `{text, callback_data}` либо `None`.

    Подпись кнопки — как её видит делегат, без HTML. Чат экранирует её сам,
    когда шлёт сообщение с разметкой."""
    from database.db import count_rejected_submissions, get_active_submission, get_user
    from domain.cities import get_setting_typed_for_city
    from domain.game.labels import task_visible_to
    from domain.settings.ui_text_fields import ui_text

    user = await get_user(user_id)
    city = (user or {}).get("event_city")

    async def _text(key: str) -> str:
        return await ui_text(key, city)

    if task.get("archived_at"):
        return await _text("game_task_archived_submit_text"), None
    if not await task_visible_to(user, task):
        return await _text("game_task_not_visible_text"), None
    active = await get_active_submission(task["id"], user_id)
    if active is not None and active.get("status") == "pending":
        return await _text("game_submit_already_text"), None
    limit = await get_setting_typed_for_city("game_resubmit_limit", city)
    if limit:
        rejected_n = await count_rejected_submissions(task["id"], user_id)
        if rejected_n >= limit:
            raw = await _text("game_submit_limit_text")
            return raw.replace("{limit}", str(limit)), None
    label = (await _text("game_submit_button_text") or "📤 Сдать").strip() or "📤 Сдать"
    if len(label) > 64:
        label = label[:63] + "…"
    return resubmit_sentence(label), {
        "text": label,
        "callback_data": f"mytask_submit:{task['id']}",
    }
