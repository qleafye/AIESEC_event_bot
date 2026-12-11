"""Подписи периода экрана отметок: сегодняшний вход отдельно от настроек QR."""
from __future__ import annotations


def period_tail(day) -> str:
    if day:
        return "\nЭто вход сегодня, не сумма за весь форум."
    return "\nЭто весь форум: кто зашёл хотя бы раз, не один день."


def stats_period_line() -> str:
    return "Период: за весь форум — кто зашёл хотя бы раз, не только сегодня."


def no_response_clause(no_response: int, total: int) -> str:
    return (
        f"без ответа {no_response} из {total} "
        "(из тех, кому отправили вопрос «не пришёл»)"
    )


async def qr_setting_prefix(code: str | None, today=None) -> str:
    from services.applications.reject_rules import forum_date_for
    from services.forum.forum_days import forum_window
    from services.infra.timeutil import city_offset_hours, msk_now, shift_hours

    window = await forum_window(code)
    if today is None:
        today = shift_hours(msk_now(), await city_offset_hours(code)).date()
    if window is not None and window[0] <= today <= window[1]:
        return "Сегодняшний вход · "
    date_str = (await forum_date_for(code) or "").strip()
    if date_str:
        return f"Настройки QR на {date_str}, не сегодняшний вход · "
    return "Дата форума не задана, это не сегодняшний вход · "
