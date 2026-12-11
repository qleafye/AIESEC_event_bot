"""Phase 19 (D-07): монеты делегата — баланс, история, рейтинг. Только чтение.

Зеркало экрана «🪙 Мои монеты» бота (`handlers/user_actions.py`: `_balance_screen`,
`_balance_history_screen`, `render_leaderboard`) на тех же аксессорах. RU-подпись источника
операции — те же ключи реестра, что у бота (`balance_source_manual_label` /
`balance_source_task_label`). Рейтинг — топ-50 + блок «я»; имена те же, что публикует бот
(T-19-17), телефонов/e-mail в ответе нет.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from domain.game.labels import public_participant_name
from services.game.ranking_notes import coin_earn_note, season_name, season_sentence
from database.db import (
    count_coin_entries_for_user,
    get_balance,
    get_leaderboard,
    get_user,
    get_user_rank,
    list_coin_entries_for_user,
)
from domain.cities import is_per_city
from services.amb import amb_progress
from services.i18n import i18n
from miniapp.deps import Principal, game_gate, require_section
from miniapp.routers.tasks import parse_page

router = APIRouter()

LEADERBOARD_MAX = 50
PARTICIPANTS_CAP = 10_000  # тот же «масштаб-приемлемый» приём, что у бота (1000–1500 за сезон)


async def count_participants() -> int:
    """Сколько делегатов вообще есть в рейтинге — тот же приём «масштаб-приемлемый» лимит,
    что и у бота (1000–1500 за сезон). Публичная (без `_`), т.к. с плана 23.1-06 её зовёт
    ещё и `miniapp.routers.hub` для подстановки `{total}` в подпись места на плите."""
    return len(await get_leaderboard(PARTICIPANTS_CAP))


def display_name(row: dict) -> str:
    """Как в `render_leaderboard` бота: ФИО -> username, без голого telegram id."""
    return public_participant_name(row.get("full_name"), row.get("username"))


_COIN_TEXT_KEYS = (
    "balance_source_manual_label",
    "balance_source_task_label",
    "balance_source_referral_label",
    "balance_history_empty",
    "leaderboard_empty_text",
)


async def _viewer_city(telegram_id: int) -> str | None:
    """Сырой event_city. Пока подписи не городские — без чтения пользователя."""
    if not any(is_per_city(key) for key in _COIN_TEXT_KEYS):
        return None
    user = await get_user(telegram_id)
    return (user or {}).get("event_city")


@router.get("/app/api/coins/balance")
async def balance(p: Principal = Depends(game_gate),
                  _: Principal = Depends(require_section("coins"))) -> dict:
    return {
        "balance": await get_balance(p.telegram_id),
        "rank": await get_user_rank(p.telegram_id),
        "participants": await count_participants(),
    }


@router.get("/app/api/coins/history")
async def history(offset: str | None = None, limit: str | None = None,
                  p: Principal = Depends(game_gate),
                  _: Principal = Depends(require_section("coins"))) -> dict:
    off, lim = parse_page(offset, limit)
    lang, tr_map = await i18n.context(p.telegram_id)
    lang = lang if lang in ("ru", "en") else "ru"
    city = await _viewer_city(p.telegram_id)
    total = await count_coin_entries_for_user(p.telegram_id)
    rows = await list_coin_entries_for_user(p.telegram_id, limit=lim, offset=off)
    city = (await get_user(p.telegram_id) or {}).get("event_city")

    async def tr_key(key: str) -> str:  # колбэк перевода для services.amb.amb_progress
        return await i18n.tr_setting_for_city(key, city, lang, tr_map)

    # Тумблер «Скрывать имена приглашённых»: «Приглашённый №N» вместо имени, БД не трогаем.
    rows = await amb_progress.mask_referral_coin_rows(p.telegram_id, rows, tr_key)
    manual_label = await i18n.tr_setting_for_city("balance_source_manual_label", city, lang, tr_map)
    task_label = await i18n.tr_setting_for_city("balance_source_task_label", city, lang, tr_map)
    # Phase 32 (32-06, D-36): начисление за приглашённого (`claim_referral_credit`, план 32-01)
    # подписано по-человечески, как manual/task — иначе делегат видит служебный код source или
    # пустую подпись «—» вместо понятной причины.
    referral_label = await i18n.tr_setting_for_city("balance_source_referral_label", city, lang, tr_map)
    items = []
    for row in rows:
        source = row.get("source")
        if source == "manual":
            source_label = manual_label
        elif source == "task":
            source_label = task_label
        elif source == "referral":
            source_label = referral_label
        else:
            source_label = "—"
        items.append({
            "delta": row.get("delta") or 0,
            "reason": row.get("reason"),
            "source": source,
            "source_label": source_label,
            "created_at": row.get("timestamp"),
        })
    return {
        "items": items, "total": total, "limit": lim, "offset": off,
        "empty_text": (
            await i18n.tr_setting_for_city("balance_history_empty", city, lang, tr_map) if total == 0 else None
        ),
    }


@router.get("/app/api/leaderboard")
async def leaderboard(limit: str | None = None, p: Principal = Depends(game_gate),
                      _: Principal = Depends(require_section("leaderboard"))) -> dict:
    _, lim = parse_page(0, limit, default_limit=LEADERBOARD_MAX, max_limit=LEADERBOARD_MAX)
    lang, tr_map = await i18n.context(p.telegram_id)
    lang = lang if lang in ("ru", "en") else "ru"
    city = await _viewer_city(p.telegram_id)
    rows = await get_leaderboard(lim)
    city = (await get_user(p.telegram_id) or {}).get("event_city")
    items = [
        {
            "rank": i,
            "name": display_name(row),
            "balance": row.get("balance", 0),
            "is_me": row.get("user_id") == p.telegram_id,
        }
        for i, row in enumerate(rows, start=1)
    ]
    return {
        "items": items,
        "me": {"rank": await get_user_rank(p.telegram_id), "balance": await get_balance(p.telegram_id)},
        "total": await count_participants(),
        # Слово после числа в строке «ещё N … до K-го места» — та же подпись, что у плиты
        # баланса в хабе, переведённая на язык делегата; форму под число выбирает `unitFor`.
        "unit": await i18n.tr_setting_for_city(
            "miniapp_hub_balance_unit", city, lang, tr_map,
        ),
        "empty_text": (
            await i18n.tr_setting_for_city("leaderboard_empty_text", city, lang, tr_map) if not rows else None
        ),
        "season": season_sentence(await season_name()),
        "earn_note": coin_earn_note(lang),
    }
