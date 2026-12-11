"""Skip versus failure on the broadcast confirm screen.

A mute or a city cut is not a delivery failure. The line is empty when both
counts are zero, so screens that name neither stay byte for byte the same.
"""
from database.db import notice_blocked_ids
from services.scheduler import _now_moscow_naive


async def skip_counts(state, users_ids) -> tuple[int, int, int]:
    data = await state.get_data()
    dropped = int(data.get("bc_scope_dropped") or 0)
    important = bool(data.get("bc_important"))
    ids = list(users_ids or [])
    mute_n = 0
    if not important and ids:
        muted = await notice_blocked_ids("broadcasts", _now_moscow_naive())
        mute_n = sum(1 for tid in ids if tid in muted)
    will = max(0, len(ids) - mute_n)
    return will, mute_n, dropped


async def skip_preview_line(state, users_ids) -> str:
    will, mute_n, dropped = await skip_counts(state, users_ids)
    if not mute_n and not dropped:
        return ""
    return (
        f"К отправке: {will}. Пропуск (не сбой): тихий режим {mute_n}, "
        f"другой город {dropped}. Сбой доставки: 0.\n"
    )


async def cancel_text(state) -> str:
    line = await skip_preview_line(state, (await state.get_data()).get("bc_users"))
    if not line:
        return "Рассылка отменена."
    return "Рассылка отменена.\n" + line.strip()
