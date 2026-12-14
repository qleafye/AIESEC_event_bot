"""Program editor checks shared by session, hall and media controls."""
from domain.cities import city_codes


async def city_allowed(admin_id: int, code: str | None, *, media=False) -> bool:
    """TOCTOU-перепроверка права на город (тот же приём, что `admin_checkin._city_allowed`) —
    инлайн-клавиатуры в чате не истекают, кнопка чужого города могла остаться от смены
    привязки менеджера между рендером и тапом."""
    from domain.access.assignments import load_access
    access = await load_access(admin_id)
    if code and code not in city_codes():
        return False
    if not code:
        return access.allows("settings", "*") and access.allows("common", "*")
    if access.scoped or any(r.role == "program_manager" for r, _ in access.entries):
        action = "program_media" if media else "program"
        return bool({"settings", action} & access.caps(code))
    from domain.settings.ops import per_city_visible_codes
    return code in await per_city_visible_codes(admin_id)
