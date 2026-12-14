"""Shared task catalogue for chat, Mini App and read-only staff previews."""
from __future__ import annotations

from datetime import datetime

from database import db
from domain.cities import admin_selected_city, city_scope, get_setting_typed_for_city
from services.forum.program import has_program_content
from services.infra.timeutil import msk_now
from services.registration import source_links

# section, label, rights, Telegram callback, Mini App destination, search terms
TASKS = (
    ("Участники", "Заявки", "moderate_reg", "admin_applications", "applications", "анкеты отбор"),
    ("Участники", "Вопросы делегатов", "moderate_reg", "admin_questions", "questions", "помощь"),
    ("Участники", "Проверить чеки", "moderate_receipts", "admin_receipts", "", "оплата"),
    ("День форума", "Сканировать QR", "checkin", "admin_checkin", "scanner", "вход чек-ин найти"),
    ("День форума", "Программа форума", "program settings", "admin_program", "desk/program", "сессии расписание фото"),
    ("День форума", "Запросы о помощи", "moderate_reg", "admin_sos", "chat/sos", "sos"),
    ("День форума", "Находки", "checkin", "lost_found_new", "chat/lost", "вещь"),
    ("Участники", "Задания и баллы", "moderate_game", "admin_game_review", "admin-tasks", "призы"),
    ("Продвижение", "Создать UTM-ссылку", "source_links", "srclink_new", "desk/create", "utm метка create_link"),
    ("Продвижение", "Мои ссылки", "source_links", "desk:mine", "desk/mine", "utm метки"),
    ("Продвижение", "Статистика источников", "source_links stats", "admin_source_stats", "desk/sources", "utm метки"),
    ("Продвижение", "Рассылка", "broadcast", "admin_broadcast", "chat/broadcast", "письмо"),
    ("Продвижение", "Амбассадоры", "moderate_amb", "admin_amb_candidates", "chat/amb", "кандидаты"),
    ("Аналитика", "Статистика регистраций", "stats", "admin_stats", "figures", "цифры отчёт"),
    ("Сценарии делегата", "Пробная регистрация", "preview settings", "desk:preview", "desk/preview", "анкета приветствие"),
    ("Настройки", "Дата и время форума", "event settings", "desk:event", "desk/event", "календарь ics"),
    ("Настройки", "Все настройки", "settings", "admin_settings", "settings", "поиск"),
    ("Настройки", "Показ блока UTM", "settings", "desk:visibility", "desk/visibility", "utm дашборд"),
    ("Команда и доступы", "Назначения сотрудников", "team", "desk:team", "desk/team", "роли команда"),
)


async def effective_scope(uid, access):
    if access.scoped:
        return access.current()
    return await admin_selected_city(uid) or access.current()


async def forum_day(scope):
    from services.applications.reject_rules import forum_date_for
    if scope == "*":
        return None
    raw = await forum_date_for(scope)
    return datetime.strptime(raw, "%d.%m.%Y").date() if raw else None


async def stage(scope):
    from domain.cities import is_city_registration_open
    if scope == "*":
        return "Обзор городов"
    day = await forum_day(scope)
    if day and day == msk_now().date():
        return "День форума"
    if day and day < msk_now().date():
        return "Итоги форума"
    if not day:
        return "Подготовка · дата форума не задана"
    return "Идёт набор" if await is_city_registration_open(scope) else "Приём заявок закрыт"


async def tasks(caps, scope, *, example=False):
    code = None if scope == "*" else scope
    payment = await get_setting_typed_for_city("payment_enabled", code) == "on"
    day = await forum_day(scope)
    onsite = day is not None and day == msk_now().date()
    counts = {}
    if "moderate_reg" in caps:
        counts["admin_applications"] = 3 if example else await db.get_pending_count(city_scope=city_scope(scope))
        counts["admin_questions"] = 2 if example else (await db.count_questions_by_status(city_scope=city_scope(scope)))["new"]
    if "moderate_receipts" in caps and payment:
        counts["admin_receipts"] = 1 if example else await db.get_receipt_pending_count(city_scope=city_scope(scope))
    rows = []
    for group, title, rights, callback, path, tags in TASKS:
        if not caps.intersection(rights.split()) or callback == "admin_receipts" and not payment:
            continue
        if path == "desk/program" and code and not (example or await has_program_content(code)):
            title += " · пока пуста"
        rows.append(dict(group=group, title=title, callback=callback, path=path, tags=tags,
                         count=counts.get(callback)))
    if onsite:
        rows.sort(key=lambda r: r["group"] != "День форума")
    return rows


async def remember_link(uid, scope, tag):
    if not source_links.is_valid_tag(tag):
        raise ValueError("invalid_tag")
    async with db._connect() as conn:
        await conn.execute(
            "INSERT OR IGNORE INTO staff_links(telegram_id,scope,tag) VALUES(?,?,?)",
            (uid, scope, tag),
        )
        await conn.commit()


async def my_links(uid, scope):
    async with db._connect() as conn:
        rows = await conn.execute_fetchall(
            "SELECT tag FROM staff_links WHERE telegram_id=? AND scope=? ORDER BY rowid DESC", (uid, scope),
        )
    return [r[0] for r in rows]


async def source_rows(uid, fetch=db.get_source_stats):
    from domain.access.assignments import load_access

    access = await load_access(uid)
    scope = await effective_scope(uid, access)
    return await fetch(city_scope=city_scope(scope)) if scope != "*" else await fetch()
