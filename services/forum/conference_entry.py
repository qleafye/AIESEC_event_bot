"""Проверка допуска на конференцию по заявке и условиям одного снимка SQLite."""
from __future__ import annotations

import aiosqlite

from domain.cities import optional_city_code, per_city_key
from domain.payment import parse_options
from domain.regform.engine import PARTY_TRACK_CODES, SHORT_TRACK, is_past_season_row
from domain.settings.schema import _parse_setting
from services.forum.reserve import today_msk


REASONS = {
    "payment_required": "Для входа нужна подтверждённая оплата. Обратитесь к организатору.",
    "receipt_pending": "Чек ещё на проверке. Дождитесь решения менеджера.",
    "entry_review": "Условия участия нужно уточнить. Обратитесь к организатору.",
    "reserve_review": "Вход из резерва согласует организатор. Обратитесь к нему на стойке.",
    "entry_changed": "Заявка изменилась. Откройте её заново.",
}


def _tariff_denial(user, rows, *, transferring):
    track = user.get("participant_type") or "full"
    selected = None if transferring else user.get("payment_option")
    prices = set()
    unknown_track = False
    known_tracks = {*PARTY_TRACK_CODES, SHORT_TRACK}
    for line in rows:
        [(label, price, tracks)] = parse_options(line)
        if tracks is not None and track not in tracks:
            unknown_track |= bool(tracks - known_tracks)
            continue
        if selected and selected != label:
            continue
        fields = line.split("|")
        # Парсер экрана оплаты заменяет ошибочную цену на ноль. Льготу
        # подтверждает только явно заданная неотрицательная цена.
        try:
            valid = 2 <= len(fields) <= 3 and bool(fields[0].strip()) and int(fields[1]) >= 0
        except ValueError:
            valid = False
        prices.add(price if valid else None)
    if not prices and rows and (unknown_track or track not in known_tracks):
        return "entry_review"
    if (selected and len(prices) != 1) or None in prices:
        return "entry_review"
    if not prices or prices == {0}:
        return None
    if transferring:
        return "entry_review"
    if user.get("payment_status") == "paid":
        return None
    if 0 in prices or user.get("delegation_answer_id"):
        return "entry_review"
    return "payment_required"


async def denial(conn, tid, *, expected=None, door=False, destination=None, season=None, issue_qr=False):
    """Вызывающий держит транзакцию чтения либо BEGIN IMMEDIATE до самой записи."""
    async with conn.execute("SELECT value FROM bot_settings WHERE key = 'event_type'") as cur:
        event = await cur.fetchone()
    if not event or event[0] != "conference":
        return None
    conn.row_factory = aiosqlite.Row
    async with conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)) as cur:
        row = await cur.fetchone()
    if row is None:
        return "no_user"
    user = dict(row)
    context_fields = ("season", "event_city", "status", "onsite_kind")
    if expected and expected.get("checkin_token") and expected["checkin_token"] != user["checkin_token"]:
        return "entry_changed"
    if expected and any(expected[key] != user[key] for key in context_fields if key in expected):
        return "entry_changed"
    city = optional_city_code(destination or user["event_city"])
    keys = ["event_city_enabled", "event_season", "payment_enabled", "payment_options"]
    if issue_qr:
        keys.append("checkin_qr_enabled")
    if city:
        keys.extend(per_city_key(key, city) for key in ("payment_enabled", "payment_options"))
    placeholders = ",".join("?" for _ in keys)
    async with conn.execute(f"SELECT key, value FROM bot_settings WHERE key IN ({placeholders})", keys) as cur:
        settings = dict(await cur.fetchall())
    if issue_qr and _parse_setting("checkin_qr_enabled", settings.get("checkin_qr_enabled")) != "on":
        return "qr_disabled"
    current = _parse_setting("event_season", settings.get("event_season"))
    past = is_past_season_row(user, current)
    if door and (season or None) != (current or None):
        return "entry_changed"
    if past and not door:
        return "past_season"
    if user["status"] == "rejected":
        async with conn.execute(
            "SELECT 1 FROM auto_reject_log WHERE telegram_id = ? AND returned_to_moderation_at IS NULL",
            (tid,),
        ) as cur:
            live = await cur.fetchone()
        if live:
            async with conn.execute(
                "SELECT 1 FROM reserve_invites WHERE telegram_id = ? AND day = ? "
                "AND (? IS NULL OR city IS NULL OR city = ?)",
                (tid, today_msk(), user["event_city"] or None, user["event_city"]),
            ) as cur:
                return "reserve_review" if await cur.fetchone() else "reserve_not_invited"
    if not door and user["status"] != "approved":
        return "not_approved"
    # Отправленный чек ждёт решения по условиям на момент оплаты.
    if user["payment_status"] == "receipt_sent":
        return "receipt_pending"

    def resolve(key):
        raw = settings.get(key)
        if city and settings.get("event_city_enabled") == "on":
            raw = settings.get(per_city_key(key, city)) or raw
        return _parse_setting(key, raw)

    payment_mode = resolve("payment_enabled")
    if payment_mode == "off":
        return None
    if payment_mode != "on":
        return "entry_review"
    transferring = past or bool(destination and city != optional_city_code(user["event_city"]))
    if (user["status"] == "approved" and user["delegation_answer_id"] and not transferring
            and not user["payment_option"] and not user["payment_due"] and not user["receipt_file_id"]
            and user["payment_status"] in (None, "not_paid")):
        async with conn.execute(
            "SELECT 1 FROM delegation_answers WHERE linked_telegram_id = ? AND answer_id = ? AND ta_status = 'ok'",
            (tid, user["delegation_answer_id"]),
        ) as cur:
            if await cur.fetchone():
                return None
    return _tariff_denial(user, resolve("payment_options"), transferring=transferring)


async def preview(user, **kwargs):
    from database.db import _connect

    async with _connect() as conn:
        await conn.execute("BEGIN")
        return await denial(conn, user["telegram_id"], expected=user, **kwargs)
