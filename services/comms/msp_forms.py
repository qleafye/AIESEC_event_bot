"""Привязка одной общей анкеты к регистрации на выборы МСП в сезоне конференции."""
from database import db as database
from config import config
from domain.cities import ADMIN_CITY_KEY_PREFIX, ALL_CITIES
from services.infra.timeutil import msk_now


async def _conference_season(db) -> str | None:
    async with db.execute(
        "SELECT value FROM bot_settings WHERE key = 'event_season' AND EXISTS "
        "(SELECT 1 FROM bot_settings WHERE key = 'event_type' AND value = 'conference')"
    ) as cursor:
        row = await cursor.fetchone()
        return (row[0].strip() or None) if row else None


async def conference_season() -> str | None:
    async with database._connect() as db:
        return await _conference_season(db)


async def active_msp() -> int | None:
    async with database._connect() as db:
        await db.execute("BEGIN")
        season = await _conference_season(db)
        if season is None:
            return None
        async with db.execute(
            "SELECT p.id FROM msp_forms m JOIN polls p ON p.id = m.poll_id "
            "WHERE m.season = ? AND p.kind = 'survey' AND p.status = 'open' AND p.city IS NULL",
            (season,),
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else None


async def is_msp(poll_id: int) -> bool:
    async with database._connect() as db, db.execute(
        "SELECT 1 FROM msp_forms WHERE poll_id = ?", (poll_id,)
    ) as cursor:
        return await cursor.fetchone() is not None


async def _draft_error(db, poll_id: int, season: str) -> str | None:
    if not season or await _conference_season(db) != season:
        return "Проверьте тип события и сезон конференции. Откройте черновик заново."
    async with db.execute("SELECT poll_id FROM msp_forms WHERE season = ?", (season,)) as cursor:
        used = await cursor.fetchone()
        if used:
            return f"В этом сезоне к выборам уже подключена анкета №{used[0]}. См. раздел «Опросы»."
    async with db.execute(
        "SELECT kind, status, city FROM polls WHERE id = ?", (poll_id,)
    ) as cursor:
        poll = await cursor.fetchone()
    if not poll or poll[:2] != ("survey", "draft"):
        return "Выберите черновик анкеты в разделе «Опросы»."
    if poll[2] is not None:
        return "Для выборов нужна общая анкета. Создайте черновик в режиме «Все города»."
    async with db.execute(
        "SELECT EXISTS(SELECT 1 FROM survey_questions WHERE poll_id = ?), "
        "EXISTS(SELECT 1 FROM survey_progress WHERE poll_id = ?), "
        "EXISTS(SELECT 1 FROM survey_answers WHERE poll_id = ?), "
        "EXISTS(SELECT 1 FROM msp_forms WHERE poll_id = ?)", (poll_id,) * 4,
    ) as cursor:
        questions, progress, answers, linked = await cursor.fetchone()
    if linked or progress or answers:
        return "Анкету уже использовали. Для выборов создайте новый черновик или копию."
    if not questions:
        return "Сначала нажмите «➕ Добавить вопрос» и настройте вопросы регистрации."
    return None


async def draft_error(poll_id: int, season: str) -> str | None:
    async with database._connect() as db:
        return await _draft_error(db, poll_id, season)


async def open_draft(poll_id: int, season: str, owner: int) -> str | None:
    """Повторяем проверки под блокировкой записи, включая текущий сезон."""
    async with database._connect() as db:
        await db.execute("BEGIN IMMEDIATE")
        if owner not in config.ADMIN_IDS:
            return "Управлять регистрацией на выборы может владелец."
        # У владельца права полные, а выбранный в шапке город остаётся ограничением.
        async with db.execute(
            "SELECT 1 FROM bot_settings WHERE key = 'event_city_enabled' AND value = 'on' "
            "AND NOT EXISTS (SELECT 1 FROM bot_settings WHERE key = ? AND value = ?)",
            (f"{ADMIN_CITY_KEY_PREFIX}{owner}", ALL_CITIES),
        ) as cursor:
            if await cursor.fetchone():
                return "Переключите город в шапке на «Все города»."
        error = await _draft_error(db, poll_id, season)
        if error:
            return error
        await db.execute(
            "INSERT INTO msp_forms(poll_id, season, created_by, created_at) VALUES (?, ?, ?, ?)",
            (poll_id, season, owner, msk_now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        await db.execute("UPDATE polls SET status = 'open' WHERE id = ?", (poll_id,))
        await db.commit()
        return None
