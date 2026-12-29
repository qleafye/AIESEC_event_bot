"""Квик-фикс 260913: парсер настройки `payment_options` — корневой модуль без зависимости
на бот-фреймворк (aiogram), сосед `domain/regform/options.py`/`domain/settings/ops.py`.

Перенос из `handlers/payment.py::_parse_options` (Phase 4/5, D-16) — Mini App
(`miniapp/routers/hub.py`) собирает карточку оплаты экрана «Одобрена» (30-05) и раньше
делал `from handlers.payment import _parse_options`, из-за чего образ Mini App тянул за
собой aiogram и весь `handlers/` пакет бота. `handlers/payment.py` держит `_parse_options`
как реэкспорт отсюда — старые монкейпатчи (`handlers.payment._parse_options`) и импорты
(`from handlers.payment import _parse_options`) продолжают работать байт-в-байт.

Здесь парсер, признаки просрочки и снимок данных для платёжных экранов. Зависимости от aiogram нет.
"""

from __future__ import annotations

from datetime import datetime


_SCREEN_USER_FIELDS = (
    "telegram_id", "registration_date", "season", "event_city", "local_committee", "aiesec_role",
    "participant_type", "status", "payment_status", "payment_option", "payment_due", "delegation_answer_id",
    "approved_at", "payment_approval_id",
)
_SCREEN_KEYS = (
    "payment_enabled", "payment_options", "payment_requisites", "payment_requisites_by_lc",
    "payment_requisites_label_text", "payment_deadline",
)
_SCREEN_TEXTS = {
    "picker": ("payment_option_picker_header_text", "payment_pay_later_button_text"),
    "defer": ("payment_pay_later_text", "payment_pay_later_menu_hint_text"),
    "details": ("payment_details_template_text", "penalty_schedule", "payment_penalties_label_text",
                "payment_deadline_label_text", "payment_pay_later_button_text"),
}


async def _screen_source(conn, telegram_id, screen, *, render=False):
    """Строка заявки и настройки её экрана на одном снимке SQLite."""
    from domain.cities import optional_city_code, per_city_key

    fields = ", ".join(_SCREEN_USER_FIELDS)
    async with conn.execute(f"SELECT {fields} FROM users WHERE telegram_id = ?", (telegram_id,)) as cursor:
        row = await cursor.fetchone()
    if row is None:
        return None, ()
    payer = dict(zip(_SCREEN_USER_FIELDS, row))
    keys = list(_SCREEN_KEYS + _SCREEN_TEXTS[screen])
    city = optional_city_code(payer["event_city"])
    if city:
        keys += [per_city_key(key, city) for key in keys]
    keys.append("event_city_enabled")
    if render:
        # Рендер может идти внутри уже открытого settings_snapshot (например, /start).
        # Сохраняем именно те значения, которые тогда прочтут штатные резолверы.
        from database.db import get_setting
        values = [(key, await get_setting(key)) for key in keys if key is not None]
        return payer, tuple(sorted((key, value) for key, value in values if value is not None))
    placeholders = ", ".join("?" for _ in keys)
    async with conn.execute(
        f"SELECT key, value FROM bot_settings WHERE key IN ({placeholders}) ORDER BY key", keys,
    ) as cursor:
        return payer, tuple(await cursor.fetchall())


async def payment_screen_source(telegram_id, screen, *, render=False):
    from database.db import _connect

    async with _connect() as conn:
        await conn.execute("BEGIN")
        return await _screen_source(conn, telegram_id, screen, render=render)


async def set_screen_due_if_current(telegram_id, deadline, source, screen):
    """Запись срока относится только к заявке и условиям отправленного экрана."""
    from database.db import _connect

    async with _connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        if await _screen_source(conn, telegram_id, screen) != source:
            return False
        await conn.execute("UPDATE users SET payment_due = ? WHERE telegram_id = ?", (deadline, telegram_id))
        await conn.commit()
        return True

# Подпись после городского дедлайна. Статус в базе не меняется: суточный sweep
# по-прежнему сам ставит overdue, а чек после срока принимается как раньше.
EXPIRED_LABEL = "Срок истёк"
EXPIRED_NEXT_STEP = "Чек всё ещё можно отправить через «Оплата» в меню бота."

# Те же статусы, при которых меню ещё предлагает чек (should_offer_receipt_upload).
_OWING_STATUSES = frozenset({"not_paid", "overdue"})


def payment_deadline_expired(
    deadline, now: datetime, *, payment_on: bool, payment_status: str | None,
) -> bool:
    """Пора ли показать «Срок истёк».

    `deadline` — уже разобранное `get_setting_typed_for_city("payment_deadline")`.
    Парсер типа date не принимает дату без времени и тогда отдаёт default (None):
    это не просрочка. Сравнение то же, что у `sweep_payment_overdue`: срок вышел,
    когда `now < deadline` ложно. Оплативший и чек на проверке остаются при своём
    статусе. Выключенный модуль оплаты статуса не имеет.
    """
    if not payment_on:
        return False
    if (payment_status or "not_paid") not in _OWING_STATUSES:
        return False
    if not isinstance(deadline, datetime) or now < deadline:
        return False
    return True


async def delegate_payment_expired(user: dict | None, *, now: datetime | None = None) -> bool:
    """Просрочка по живому городскому или общему дедлайну этого делегата.

    Источник — `get_setting_typed_for_city`: городское переопределение, иначе общее
    значение; при выключенных городах и без города читается общее. Часы — московские
    naive, как у планировщика.
    """
    if not user or user.get("delegation_answer_id"):
        return False
    from domain.cities import get_setting_typed_for_city
    from services.infra.timeutil import msk_now

    city = user.get("event_city")
    if await get_setting_typed_for_city("payment_enabled", city) != "on":
        return False
    deadline = await get_setting_typed_for_city("payment_deadline", city)
    clock = msk_now() if now is None else now
    return payment_deadline_expired(
        deadline, clock, payment_on=True, payment_status=user.get("payment_status"),
    )


# Треки в третьем поле можно писать словами (подсказка настройки называет их так); коды
# full/party_overnight/party_noovernight по-прежнему принимаются — старые настройки не ломаются.
TRACK_WORDS = {
    "полная": "full", "полная регистрация": "full", "делегаты": "full",
    "с ночевкой": "party_overnight", "вечеринка с ночевкой": "party_overnight",
    "без ночевки": "party_noovernight", "вечеринка без ночевки": "party_noovernight",
    "патики": "party_noovernight",
    "патики с ночевкой": "party_overnight",
    "патики с ночевкой и завтраком": "party_breakfast",
    "mcp-выборы": "elections", "выборы": "elections",
}


def _track_code(word: str) -> str:
    return TRACK_WORDS.get(word.strip().lower().replace("ё", "е"), word.strip())


def parse_options(raw: str) -> list[tuple[str, int, set[str] | None]]:
    """Parse the payment_options setting → [(label, price, tracks)].

    Two accepted shapes:
    - 'label|price' (unchanged since Phase 4) — tracks is None, meaning "offered to ALL
      tracks" (D-16's backward-compat guarantee: existing RusCo config keeps working
      byte-identical).
    - 'label|price|track1,track2' (Phase 5, D-16) — an optional third field, comma-separated
      track values (each stripped). An empty/blank third field ("label|price|") ALSO yields
      tracks None, not an empty set — an empty set would mean "matches nobody", which is not
      what a trailing empty field means.

    A pipe-less line still yields (line, 0, None), and a non-integer price still falls back
    to 0, exactly as before Phase 5.
    """
    options: list[tuple[str, int, set[str] | None]] = []
    for line in (raw or "").strip().splitlines():
        line = line.strip()
        if not line:
            continue
        if "|" in line:
            parts = line.split("|")
            label = parts[0].strip() or "Участие"
            try:
                price = int(parts[1].strip())
                if price < 0:  # LOW: a negative fee is meaningless — clamp to 0 like a bad parse
                    price = 0
            except ValueError:
                price = 0
            tracks: set[str] | None = None
            if len(parts) >= 3:
                raw_tracks = parts[2].strip()
                if raw_tracks:
                    tracks = {_track_code(t) for t in raw_tracks.split(",") if t.strip()} or None
        else:
            label, price, tracks = line, 0, None
        options.append((label, price, tracks))
    return options
