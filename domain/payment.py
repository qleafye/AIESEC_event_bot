"""Квик-фикс 260913: парсер настройки `payment_options` — корневой модуль без зависимости
на бот-фреймворк (aiogram), сосед `domain/regform/options.py`/`domain/settings/ops.py`.

Перенос из `handlers/payment.py::_parse_options` (Phase 4/5, D-16) — Mini App
(`miniapp/routers/hub.py`) собирает карточку оплаты экрана «Одобрена» (30-05) и раньше
делал `from handlers.payment import _parse_options`, из-за чего образ Mini App тянул за
собой aiogram и весь `handlers/` пакет бота. `handlers/payment.py` держит `_parse_options`
как реэкспорт отсюда — старые монкейпатчи (`handlers.payment._parse_options`) и импорты
(`from handlers.payment import _parse_options`) продолжают работать байт-в-байт.

Здесь только парсер и литералы — никаких импортов бот-фреймворка и проекта.
"""

from __future__ import annotations

from datetime import datetime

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
