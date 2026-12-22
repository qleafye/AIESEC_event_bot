"""Повтор fail-soft записи продукта с карточек модерации в Telegram.

Актёр, цель, исход и порядок вызовов остаются у хендлера. Здесь только общий
набор полей: канал telegram, delivery_key из id колбэка, тот же track/product_emit.
"""
from __future__ import annotations


def callback_delivery(callback):
    return None if getattr(callback, "id", None) is None else str(callback.id)


async def organizer_track(
    callback,
    *,
    surface: str,
    goal: str,
    outcome: str,
    button: str,
    screen: str,
    step: str,
    entry_type: str = "button",
    operation: str | None = None,
):
    from services.product_chat import track

    return await track(
        surface=surface,
        channel="telegram",
        raw_id=callback.from_user.id,
        goal=goal,
        entry_type=entry_type,
        outcome=outcome,
        button=button,
        screen=screen,
        step=step,
        operation=operation,
        delivery_key=callback_delivery(callback),
    )


async def organizer_emit(actor, goal: str, outcome: str, **kwargs):
    from services.applications.applications import product_emit

    return await product_emit(actor, goal, outcome, **kwargs)
