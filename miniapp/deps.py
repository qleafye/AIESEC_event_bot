"""Phase 19 (D-05/D-06/D-09): модель доступа Mini App — зависимости FastAPI.

Две ветки аутентификации в одном `principal` (D-05):
1. заголовок `X-Telegram-Init-Data` — подпись Bot API (`miniapp.auth.verify_init_data`);
2. cookie-сессия дашборда `yl_dash` (тот же `DASHBOARD_SESSION_SECRET`) — ТОЛЬКО для
   staff: без единого права — 403 `staff_only`. Делегатские экраны по cookie закрыты
   отдельно в `delegate_gate` (`kind: "cookie"`), даже если человек одновременно staff —
   у него для этого есть initData-вход.

Права и город пересчитываются на КАЖДЫЙ запрос (`dashboard.access.resolve_capabilities`
/`staff_city` по read-only `sqlite3`-подключению) — снятое в боте право отражается на
следующем запросе без перелогина. В этом модуле нет и не может быть мемоизации прав
(D-09, T-19-05): ни декоратора, ни модульного словаря, ни чего-либо, переживающего один
вызов — сторожевой тест в `tests/test_miniapp_headers.py` ловит слово-триггер грепом,
потому здесь нет и самого слова.

CSRF (T-19-04): мутирующие запросы (POST/PATCH/PUT/DELETE) по cookie-ветке требуют
заголовка `X-Requested-With: fetch` — `SameSite=Lax` пропускает top-level POST с чужого
сайта, а кастомный заголовок cross-site форма поставить не может. Для initData-ветки
требование не действует: подпись в заголовке — сама по себе доказательство намерения.

Модуль aiogram-free: `_gate_decision` СКОПИРОВАН из `handlers/user_actions.py:55-66`
(импортировать нельзя — пакетный `handlers/__init__.py` тянет aiogram).

Коды ошибок — по `<api_contract>` плана 19-01 (см. докстринг `miniapp/routers/__init__.py`):
`detail` исключения — словарь с полем `reason`, обработчик в `miniapp.main` отдаёт его
телом ответа как есть.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace

from fastapi import Depends, Header, HTTPException, Request

from dashboard.access import app_access
from dashboard.db import read_conn
from database.db import get_reg_draft
from domain.settings.schema import _parse_setting

from miniapp.auth import verify_init_data
# Квик 260922-wrg (задача 2, B-1): is_past_season_row — тот же предикат, что бот использует
# в ветке возвращенца /start; reg_engine уже используется миниапп-роутерами (aiogram-free).
import domain.regform.engine as reg_engine

logger = logging.getLogger(__name__)

CSRF_HEADER = "X-Requested-With"
CSRF_HEADER_VALUE = "fetch"
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# Права, дающие staff-ветку `upload_actor` (подпись `miniapp_upload_caption_staff`, тот же
# маршрут и лимит): `moderate_game` — обложки заданий (19-06), `settings` — фото/файлы
# настроек (Phase 22, D-05/T-22-05: нового транспорта для них не заводится).
STAFF_UPLOAD_CAPS = frozenset({"moderate_game", "settings"})

# Права, у которых в Mini App нет ни одного экрана (`services/miniapp_access.BOT_ONLY_CAPS` —
# одно правило с ботом). Отбрасываются в `principal`, иначе держатель одной такой роли считался
# бы сотрудником (`is_staff`): терял бы привет-экран делегата, видел плитку дашборда и проходил
# cookie-вход.
from services.access.miniapp_access import BOT_ONLY_CAPS  # noqa: E402

# Разделы-чекбоксы D-06: имя раздела -> ключ реестра `miniapp_section_{section}`.
# "form" (Phase 21 Plan 02, FORM-SYNC-05, D-08) — рядом с "profile": оба делегатские разделы.
SECTIONS = (
    "tasks",
    "coins",
    "leaderboard",
    "profile",
    "form",
    # Quick 260906-8uq (FAQ-05): делегатский раздел «❓ Частые вопросы» — рядом с form/profile
    # (делегатские разделы идут вместе, как applications/questions идут вместе ниже).
    "faq",
    "review",
    # Phase 23 (APP-TINDER-01, D-09): менеджерский раздел отбора заявок — рядом с "review"
    # (менеджерские разделы идут вместе).
    "applications",
    # Quick 260904-2cj (QJRN-01..04): журнал вопросов делегатов менеджера — рядом с
    # "applications" (менеджерские разделы идут вместе).
    "questions",
    "admin_tasks",
    "stats",
    "settings",
    # Phase 12 (FORUM-CHECKIN.md, D-08): раздел «🎫 Сканер» — отметка на форуме менеджером.
    "checkin",
)


@dataclass(frozen=True)
class Principal:
    telegram_id: int
    via: str  # "initdata" | "cookie"
    caps: frozenset[str]
    city: str | None  # staff_city; None = все города
    # Phase 21 (21-10, FORM-SYNC-04): username из подписанного initData.user (cookie-ветка ->
    # None — дашборд его не несёт). Нужен ТОЛЬКО форме анкеты (services.registration.reg_finalize.finalize_data
    # ждёт настоящий username для НОВОЙ регистрации целиком через Mini App, без единого касания
    # чата бота); остальные потребители Principal поле не используют.
    username: str | None = None
    # Quick 260904-aup (UAT D10): first_name из initData.user — единственный источник имени
    # для плиты профиля у делегата БЕЗ поданной анкеты (`users.full_name` тогда пуст, печатать
    # нечего). Cookie-ветка оставляет None (дашборд его не несёт, как и username выше). Это ПД
    # (как и username строкой выше) — в логи не попадает.
    first_name: str | None = None

    event_city: str | None = None  # город анкеты, отдельно от привязки сотрудника

    workspace: bool = False
    assignment_version: str | None = None

    @property
    def is_staff(self) -> bool:
        return bool(self.caps)


@dataclass(frozen=True)
class UploadActor:
    """Результат `upload_actor`: кто загружает файл и какую подпись ему ставить —
    `miniapp_upload_caption_staff` при `is_staff_upload`, иначе
    `miniapp_upload_caption_delegate`."""
    telegram_id: int
    via: str
    caps: frozenset[str]
    city: str | None
    is_staff_upload: bool
    event_city: str | None = None


def read_setting(conn, key: str):
    """Типизированное чтение ключа реестра по синхронному read-only подключению: тот же
    `settings_schema._parse_setting`, что у `get_setting_typed`, но без aiosqlite/async —
    дефолт реестра при отсутствующей строке."""
    row = conn.execute("SELECT value FROM bot_settings WHERE key = ?", (key,)).fetchone()
    raw = row["value"] if row is not None else None
    return _parse_setting(key, raw)


def _gate_decision(status) -> tuple[bool, str | None]:
    """Копия `handlers.user_actions._gate_decision`: legacy/missing/unknown -> allowed."""
    status = status or "approved"
    if status in ("pending", "rejected", "waitlist"):
        return False, status
    return True, None


def _is_past_season(conn, telegram_id: int) -> bool:
    """Квик 260923-en2, решение владельца 23.09 («закрой разделы до новой анкеты»): та же
    граница, что у `form_status` "returning" — строка `users.season` задана и отличается от
    `event_season`. Сбой чтения — fail-soft к `False` (прежнее поведение), тот же приём, что в
    `form_status`."""
    try:
        row = conn.execute(
            "SELECT season FROM users WHERE telegram_id = ?", (telegram_id,)
        ).fetchone()
        if row is None:
            return False
        event_season = read_setting(conn, "event_season") or None
        return reg_engine.is_past_season_row(dict(row), event_season)
    except Exception:
        logger.error("_is_past_season: сбой чтения, fail-soft к прежнему поведению", exc_info=True)
        return False


def _delegate_access(conn, p: Principal) -> tuple[str | None, str | None]:
    """Причина отказа и город из той же строки анкеты, которая дала статус доступа."""
    if p.via == "cookie":
        return "cookie", None  # D-05: делегатские экраны по cookie недоступны в принципе
    if read_setting(conn, "miniapp_staff_only") == "on" and not p.caps:
        return "staff_only_mode", None
    row = conn.execute(
        "SELECT status, event_city FROM users WHERE telegram_id = ?", (p.telegram_id,)
    ).fetchone()
    if row is None:
        # Аналог `ensure_registered` в боте: без анкеты заданий нет.
        return "unregistered", None
    # Квик 260923-en2: делегат прошлого сезона (любой статус — approved/pending/rejected)
    # закрыт от всех делегатских ручек ДО подачи анкеты нового сезона, та же граница, что
    # form_status "returning" (миниапп/deps.py::form_status).
    if _is_past_season(conn, p.telegram_id):
        return "past_season", None
    allowed, kind = _gate_decision(row["status"])
    return (None if allowed else kind), row["event_city"]


def delegate_denial(conn, p: Principal) -> str | None:
    reason, _ = _delegate_access(conn, p)
    return reason


def principal(
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
) -> Principal:
    cfg = request.app.state.cfg
    username: str | None = None
    first_name: str | None = None
    if x_telegram_init_data:
        data = verify_init_data(x_telegram_init_data, cfg.bot_token)
        if data is None:
            raise HTTPException(401, {"reason": "bad_initdata"})
        telegram_id, via = int(data["user"]["id"]), "initdata"
        username = data["user"].get("username")
        first_name = data["user"].get("first_name")
        # Квик 260919-u7e (P5): личность известна ДО любых дальнейших гейтов (city/caps/
        # section/edit_closed) -- `miniapp.main._log_api_error` читает отсюда, чтобы 403/409,
        # случившиеся ПОСЛЕ этой строки, несли telegram_id, а не "anon".
        request.state.telegram_id = telegram_id
    elif "session" in request.scope and request.session.get("telegram_id"):
        try:
            telegram_id = int(request.session["telegram_id"])
        except (TypeError, ValueError):
            raise HTTPException(401, {"reason": "no_auth"})
        via = "cookie"
        request.state.telegram_id = telegram_id
        if (
            request.method.upper() in _MUTATING_METHODS
            and request.headers.get(CSRF_HEADER, "").lower() != CSRF_HEADER_VALUE
        ):
            raise HTTPException(403, {"reason": "csrf"})
    else:
        raise HTTPException(401, {"reason": "no_auth"})

    with read_conn(cfg.db_path) as conn:
        access, caps, city = app_access(conn, telegram_id, cfg.admin_ids)

    if request.method.upper() in _MUTATING_METHODS and request.headers.get("x-staff-preview"):
        raise HTTPException(403, {"reason": "read_only"})
    if via == "cookie" and not caps:
        raise HTTPException(403, {"reason": "staff_only"})
    return Principal(
        telegram_id=telegram_id, via=via, caps=caps, city=city,
        username=username, first_name=first_name,
        workspace=access.workspace, assignment_version=access.version if access.scoped else None,
    )


def require_cap(cap: str):
    def _dep(p: Principal = Depends(principal)) -> Principal:
        if cap not in p.caps:
            raise HTTPException(403, {"reason": "no_cap", "cap": cap})
        return p

    return _dep


def require_any_cap(*caps: str):
    """Хватает любого из прав. Отказ называет первое: его ждут старые тесты сканера."""
    needed = tuple(caps)

    def _dep(p: Principal = Depends(principal)) -> Principal:
        if p.caps.intersection(needed):
            return p
        raise HTTPException(403, {"reason": "no_cap", "cap": needed[0]})

    return _dep


def require_section(section: str):
    if section not in SECTIONS:
        raise ValueError(f"unknown miniapp section: {section!r}")

    def _dep(request: Request, p: Principal = Depends(principal)) -> Principal:
        with read_conn(request.app.state.cfg.db_path) as conn:
            if read_setting(conn, f"miniapp_section_{section}") != "on":
                raise HTTPException(403, {"reason": "section_off", "section": section})
        return p

    return _dep


def delegate_gate(request: Request, p: Principal = Depends(principal)) -> Principal:
    with read_conn(request.app.state.cfg.db_path) as conn:
        kind = delegate_denial(conn, p)
    if kind is not None:
        raise HTTPException(403, {"reason": "delegate_gate", "kind": kind})
    return p


def game_denial(conn, p: Principal) -> str | None:
    """Правило гейма для делегаций вузов в веб-процессе — то же, что `ensure_game_allowed`
    в боте: у делегата (`users.delegation` не пусто) задания, монеты и сдачи закрыты, пока
    менеджер не включил `delegation_game_enabled`. Остальные разделы (хаб, профиль, программа,
    чек-ин, FAQ) этим правилом не закрываются — делегату нужны QR и программа. Не делегат
    правилом не затрагивается."""
    row = conn.execute(
        "SELECT delegation FROM users WHERE telegram_id = ?", (p.telegram_id,)
    ).fetchone()
    if row is None or not str(row["delegation"] or "").strip():
        return None
    if read_setting(conn, "delegation_game_enabled") == "on":
        return None
    return "game_off_for_delegation"


def game_gate(request: Request, p: Principal = Depends(principal)) -> Principal:
    """`delegate_gate` + правило гейма делегаций (`game_denial`). Только для ручек заданий,
    монет и сдач. Сначала общий делегатский гейт, чтобы его отказы не маскировались."""
    with read_conn(request.app.state.cfg.db_path) as conn:
        kind, event_city = _delegate_access(conn, p)
        if kind is not None:
            raise HTTPException(403, {"reason": "delegate_gate", "kind": kind})
        code = game_denial(conn, p)
    if code is not None:
        raise HTTPException(403, {
            "reason": "game_gate",
            "code": code,
            "message": "Задания и баллы для делегаций выключены",
        })
    return replace(p, event_city=event_city)


def form_access_denial(conn, p: Principal) -> str | None:
    """Причина отказа в доступе к анкете или `None`. Одна логика для `form_gate` и для
    `/app/api/me.form_access` (T-21-34: видимость плитки — не право, каждый маршрут анкеты
    по-прежнему за гейтом, но гейт и признак считаются одной функцией)."""
    if p.via == "cookie":
        return "cookie"  # D-05: анкета — исключительно initData
    if read_setting(conn, "miniapp_staff_only") == "on" and not p.caps:
        return "staff_only_mode"
    return None


def form_status_and_city(conn, telegram_id: int) -> tuple[str, str | None]:
    """Статус анкеты делегата: `draft` — есть незаконченный черновик новой анкеты
    (`reg_drafts.kind == 'new'`), `none` — заявки ещё нет (нет строки `users`),
    `returning` — строка есть, но из ПРОШЛОГО сезона (любой статус, квик 260922-wrg, B-1),
    иначе статус заявки (`pending`|`approved`|`rejected`; legacy без статуса — `approved`).
    none/draft/returning — анкета ТЕКУЩЕГО сезона ещё не подана, дом приложения — экран
    анкеты (D-24 + B-2 этого квика).

    B-1: `returning` проверяется через `reg_engine.is_past_season_row`, НЕ
    `is_returning_row` — та тоже возвращает True для «rejected текущего сезона», а этот
    случай обязан остаться экраном отказа с причиной (B-3), не плитой возвращенца. Сбой
    чтения `event_season` — fail-soft к прежнему поведению (season не сравнивается)."""
    row = conn.execute(
        "SELECT kind, event_city FROM reg_drafts WHERE telegram_id = ?", (telegram_id,)
    ).fetchone()
    if row is not None and row["kind"] == "new":
        return "draft", row["event_city"]
    urow = conn.execute(
        "SELECT status, season, event_city FROM users WHERE telegram_id = ?", (telegram_id,)
    ).fetchone()
    if urow is None:
        return "none", None
    try:
        event_season = read_setting(conn, "event_season") or None
        if reg_engine.is_past_season_row(dict(urow), event_season):
            return "returning", None
    except Exception:
        logger.error("form_status: is_past_season_row failed, fail-soft к прежнему статусу", exc_info=True)
    return urow["status"] or "approved", row["event_city"] if row is not None else urow["event_city"]


def form_gate(request: Request, p: Principal = Depends(principal)) -> Principal:
    """Анкета — НЕ `delegate_gate` (RESEARCH Pitfall 9): незарегистрированный/pending/rejected
    делегат обязан пройти — это ровно тот, у кого черновик `kind='new'` и есть (`delegate_gate`
    отдал бы ему 403 на его же анкету). Уважает только режим доступа (`form_access_denial`):
    cookie-ветка закрыта (анкета — исключительно initData, как и остальные делегатские
    экраны, D-05), и `miniapp_staff_only` — как у `delegate_denial`, но без
    `_user_status`/`_gate_decision`."""
    with read_conn(request.app.state.cfg.db_path) as conn:
        kind = form_access_denial(conn, p)
    if kind is not None:
        raise HTTPException(403, {"reason": "delegate_gate", "kind": kind})
    return p


async def upload_actor(request: Request, p: Principal = Depends(principal)) -> UploadActor:
    """Три сценария на один маршрут `POST /app/api/uploads`: делегат прикладывает часть сдачи,
    менеджер с правом из `STAFF_UPLOAD_CAPS` грузит обложку задания (план 19-06) или
    фото/файл настройки (Phase 22), ЛИБО (план 21-10, D-05)
    делегат без прошедшего делегатского гейта (`unregistered`/`pending`/`rejected`/квик 260923-en2
    `past_season`), но с живым черновиком анкеты, грузит резюме — тот же маршрут, третья ветка
    `delegate_denial`, не копия (RESEARCH Pitfall 9: анкета — не `delegate_gate`). `cookie`/
    `staff_only_mode` НЕ пропускаются этой веткой — это гейты режима доступа, а не статуса
    регистрации."""
    with read_conn(request.app.state.cfg.db_path) as conn:
        kind, event_city = _delegate_access(conn, p)
    if kind is None:
        staff_upload = False
    elif p.caps & STAFF_UPLOAD_CAPS:
        staff_upload = True
    elif kind in ("unregistered", "pending", "rejected", "past_season"):
        draft = await get_reg_draft(p.telegram_id)
        if draft is None:
            raise HTTPException(403, {"reason": "delegate_gate", "kind": kind})
        event_city = draft.get("event_city")
        staff_upload = False
    else:
        raise HTTPException(403, {"reason": "delegate_gate", "kind": kind})
    return UploadActor(
        telegram_id=p.telegram_id,
        via=p.via,
        caps=p.caps,
        city=p.city,
        is_staff_upload=staff_upload,
        event_city=event_city,
    )


__all__ = [
    "CSRF_HEADER",
    "CSRF_HEADER_VALUE",
    "Principal",
    "SECTIONS",
    "STAFF_UPLOAD_CAPS",
    "UploadActor",
    "delegate_denial",
    "delegate_gate",
    "form_gate",
    "game_denial",
    "game_gate",
    "principal",
    "read_setting",
    "require_cap",
    "require_section",
    "upload_actor",
]
