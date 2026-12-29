"""Ядро отбора заявок — общее для бота и веб-слоя Mini App, БЕЗ aiogram.

Перенесено из `handlers/applications/admin_moderation.py` byte-for-byte (Phase 23, план 23-02, D-06/D-08):
`_EDITED_SOURCE_LABELS` -> `EDITED_SOURCE_LABELS`, `_format_edited_date` -> `format_edited_date`,
`_edit_badges_for` -> `edit_badges_for`, словарь подписей треков из `_render_application_card`
-> модульная константа `TRACK_LABELS`. `admin_moderation.py` импортирует отсюда и держит
модульные алиасы под старыми приватными именами (приём 22-01/settings_ops.py) — тела хендлеров
и их порядок не тронуты (golden-снапшот `tests/test_refac_snapshot_260816.py`).

Причина выноса — `miniapp/` (FastAPI-процесс) не имеет права импортировать aiogram-модуль
(`miniapp/deps.py`: «Модуль aiogram-free»), а `admin_moderation.py` стоит у потолка размера
(`tests/test_module_size_convention_260816.py`). Без этого модуля веб-слой фазы 23 либо тянет
бота целиком, либо заводит вторую копию правил очереди/карточки/решения — ИМЕННО тот «второй
движок», который фаза 22 закрыла для настроек выносом `domain/settings/ops.py`.

Плюс — новая, но на переносимой механике, механика отбора: `manager_scope`/`out_of_scope`
(форма `miniapp/routers/review.py::manager_scope`/`submission_out_of_scope`, но от привязки
менеджера — города, переданного значением, — а не от `Principal` целиком, чтобы не тянуть
`miniapp.deps`), `queue_page`/`card_payload` (очередь и карточка для веба, тот же реестр
`modcard_fields`, что у карточки бота — `moderation_card`, не второй набор вопросов),
`claim_approve`/`claim_reject`/`claim_approve_all` (тонкие обёртки атомарных решений — оба
поверхности зовут одно имя), журнал отмены `record_decision`/`undo_decision`/
`flush_due_decisions` (D-06: решение пишется в `users.status` сразу, эффекты — по истечении
окна `UNDO_WINDOW_SECONDS`), `reject_message_text`/`reject_reason_templates` (D-05, единственная
точка правды по тексту отказа делегату).

Зависимости — ТОЛЬКО `database.db`, `cities`, `moderation_card`, `settings_schema`,
`services.registration.consent` (плюс стандартная библиотека). Ни `aiogram`, ни `handlers.*`, ни
`miniapp.*` на уровне модуля не импортируются (сторож
`tests/test_applications_parity.py::test_applications_module_does_not_load_aiogram`,
приём `tests/test_miniapp_labels_drift.py::_loaded_aiogram`).
"""
from __future__ import annotations

import asyncio
import contextvars
import html as html_module
import json
import logging
import secrets
from datetime import datetime, timedelta

import domain.regform.moderation_card as moderation_card
from domain.cities import (
    cities_module_on, city_scope, get_setting_for_city, get_setting_typed_for_city, normalize_city,
)
from database.db import (
    approve_all_pending,
    approve_user_atomic,
    claim_application_undo,
    claim_decision_with_undo_row,
    claim_due_application_decisions,
    get_answer_history,
    get_application_decision,
    get_last_application_decision,
    get_pending_count,
    get_pending_users,
    get_reject_rule,
    get_setting,
    get_user,
    get_vk_user,
    decide_vk_only,
    users_with_name_and_phone,
    claim_waitlist_from_pending,
    record_application_decision,
    reject_user,
    revert_user_to_pending,
)
from domain.regform.engine import STEP_TO_COLUMN, _is_party_track, label_for
from services.applications.season_queue_notice import application_season_badge_for
from services.registration.consent import consent_card_line
from services.infra.timeutil import utc_naive_to_msk
from domain.settings.schema import SETTINGS_SCHEMA, get_setting_typed

# Phase 21 (21-07, D-14): edited_source — служебный литерал ('bot'|'miniapp', см.
# database.db.mark_user_edited) — CLAUDE.md запрещает показывать код менеджеру, это ЕДИНСТВЕННОЕ
# место, которое превращает его в слова для карточки заявки / экрана истории.
logger = logging.getLogger(__name__)

_flow_link: contextvars.ContextVar[str | None] = contextvars.ContextVar("product_flow_link", default=None)


def reset_product_emit_for_tests() -> None:
    """Контекста запроса больше нет: кэш актёра и исхода между решениями не хранится."""
    return None


def new_product_flow() -> str:
    """Свой идентификатор попытки. Повтор той же операции его не подменяет."""
    return "f" + secrets.token_hex(20)


def bind_product_flow(flow_id: str | None):
    return _flow_link.set(flow_id)


def reset_product_flow(token) -> None:
    _flow_link.reset(token)


def decision_actor(row: dict | None):
    """Автор выигравшей строки журнала. Чужой просмотр и строка без поля сюда не попадают."""
    if not isinstance(row, dict) or "decided_by" not in row:
        return None
    actor = row["decided_by"]
    if isinstance(actor, bool) or actor is None:
        return None
    if isinstance(actor, int):
        return actor
    if isinstance(actor, str) and actor.strip().isdigit():
        return int(actor.strip())
    return None


async def product_emit(
    actor, goal: str, outcome: str, *, channel: str = "telegram", role: str = "organizer",
    operation: str | None = None, city=None, season=None, session_id=None, step=None,
    screen=None, button=None, entry_type: str = "server_result", restart: bool = False,
    flow_id: str | None = None, via=None,
) -> str | None:
    """Журнал продукта. Выключенный флаг и сбой записи не трогают бизнес-операцию.

    Актёр и канал — те, что передал вызов. Идентификатор попытки этого запроса
    подставляется только если вызывающий свой не передал.
    """
    if actor is None or isinstance(actor, bool):
        return None
    try:
        from services.product_analytics import enabled_from_env
        if not enabled_from_env():
            return None
    except Exception:
        return None
    if flow_id is None:
        flow_id = _flow_link.get()
    try:
        from services.product_flows import emit
        return await emit(
            actor, goal, outcome, channel=channel, role=role, operation=operation,
            city=city, season=season, session_id=session_id, step=step, screen=screen,
            button=button, entry_type=entry_type, restart=restart, flow_id=flow_id, via=via,
        )
    except Exception:
        logger.warning("product emit dropped", exc_info=True)
        return None

EDITED_SOURCE_LABELS = {"miniapp": "в приложении", "bot": "в чате"}

# Plan 23-06 (Known Stub #1 из 23-05): column (users row) -> человеческая подпись, дословно
# перенесено из `handlers/applications/admin_moderation.py::_COLUMN_TO_LABEL` (та же формула через
# `reg_engine.label_for` в обратную сторону от `STEP_TO_COLUMN`) — единственная точка правды,
# бот теперь импортирует её отсюда, а не строит вторую копию (T-23-28: второй источник правды
# рано или поздно разъедется). Карточка веба использует её же для `history[].changes[].label`.
COLUMN_TO_LABEL: dict[str, str] = {col: label_for(step) for step, col in STEP_TO_COLUMN.items()}

# Quick 260902-tzh / Phase 05 (D-14): подписи треков — та же общая карточка заявки (бот и веб).
# D-11 (23-CONTEXT): подписи остаются литералами здесь (паритет с ботом); перенос в реестр —
# follow-up после фазы. `full` подписи не имеет (карточка вообще не печатает строку трека).
TRACK_LABELS: dict[str, str] = {
    "party_overnight": "🎉 Трек: Патики с ночёвкой",
    "party_noovernight": "🎉 Трек: Патики",
    "party_breakfast": "🎉 Трек: Патики с ночёвкой и завтраком",
    "elections": "🎉 Трек: MCP-выборы",
    "short": "⚡ Трек: краткая анкета (акция)",
}

# Phase 23 (D-08): чип фильтра очереди -> коды `participant_type`, которые он матчит — то же
# деление, что `database.db._track_clause` делает в SQL (T-23-04/T-23-05: один источник правды
# по кодам трека на стороне сервиса, `full` дополнительно матчит NULL — это делает уже сам SQL,
# здесь достаточно "full"). Сторож дрейфа против `reg_engine.PARTY_TRACK_CODES`/`SHORT_TRACK`
# лежит в `tests/test_applications_parity.py` (T-23-05, приём, оставленный планом 23-01).
TRACK_FILTERS: dict[str, tuple[str, ...]] = {
    "full": ("full",),
    "party": ("party_overnight", "party_noovernight", "party_breakfast", "elections"),
    "short": ("short",),
}

# Phase 28 (28-07, SU-08, D-09): одна константа-шаблон текста балла — бот и веб печатают
# ЭТУ же строку (бот добавляет только эмодзи «🧮 » перед ней, веб — нет, чип не несёт эмодзи).
# «IT 3+» — нейтральная пометка, а не достижение делегата (28-UI-SPEC §7): бейдж есть ТОЛЬКО
# при истинном признаке, при ложном — бейджа нет вовсе, не «IT 3+: нет».
def score_badge_text(score) -> str:
    return f"Балл: {score}/7"


IT_3PLUS_BADGE_TEXT = "IT 3+"

# D-12 (23-CONTEXT): окно отмены — 5 секунд, UX-константа, а не настройка менеджера. В реестр
# сознательно не выносим — «Отменить» тонет, если менеджер будет искать это в настройках.
UNDO_WINDOW_SECONDS = 5


def format_edited_date(raw: str | None, *, stored_utc: bool = False) -> str:
    """'2026-09-03 14:12:00' -> '03.09 14:12' (формат подстановки {date} в reg_edited_admin_label).
    Нераспознанный формат — печатаем как есть, а не роняем карточку заявки.

    Quick 260906-52m: `stored_utc` — какое время лежит в поле, которое сюда передали.
    Квик 260912-mcj перевёл всю семью «сейчас» бота на московское время — таблица ниже
    обновлена, поведение самого флага и функции НЕ менялось.

        Поле                    | Пишется          | stored_utc
        -------------------------|------------------|------------
        edited_at                | msk_now()        | False (по умолчанию)
        registration_date        | msk_now()        | False (по умолчанию)
        approved_at              | msk_now()        | False (по умолчанию)
        reg_answer_history.changed_at | datetime.utcnow() | True

    По умолчанию `False` — три из четырёх вызывающих (`edit_badges_for` для `edited_at`,
    `miniapp/routers/profile.py` для `registration_date` и `approved_at`) обязаны остаться
    байт-в-байт прежними: эти поля пишутся уже московским временем (до квика 260912-mcj —
    локальным временем контейнера), сдвигать их повторно в МСК было бы новым багом, а не
    фиксом — `stored_utc=False` значит «значение уже московское». `stored_utc=True`
    используют только вызывающие `changed_at` (`_history_entry` здесь и `appr_history` в
    `handlers/applications/admin_moderation.py`) — им поле приходит в UTC. Ветки «пусто» и «не разобралось»
    флаг не трогает — fail-soft остаётся как был."""
    if not raw:
        return ""
    try:
        stamp = datetime.strptime(str(raw), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(raw)
    if stored_utc:
        stamp = utc_naive_to_msk(stamp)
    return stamp.strftime("%d.%m %H:%M")


# Phase 30 (30-05, задача 3, A2-07): подписи месяцев родительным падежом — «12 сентября», а не
# «12.09» (`format_edited_date` выше — служебный формат карточки заявки менеджеру, здесь текст
# для делегата). Собирается в Python, не через `locale` — тот же довод, что уже держит
# `dashboard/queries.py::_MONTH_NAMES` (slim-образ без гарантированной русской локали); вторая
# копия таблицы месяцев, а не импорт оттуда — `dashboard/` и `miniapp/`/`services/` исторически
# не делят модули друг с другом (разные процессы, разные образы).
_MONTH_NAMES_GENITIVE = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)


def format_decision_date(raw: str | None) -> str:
    """'2026-09-12 14:12:00' -> '12 сентября' — подпись под причиной отказа на экране статуса
    заявки (30-UI-SPEC.md ПРАВКА к макету: только дата, без «Менеджер {имя} ·»). Пусто или
    нераспознанный формат -> пустая строка (экран статуса просто не подписывает причину датой),
    тот же fail-soft принцип, что format_edited_date выше."""
    if not raw:
        return ""
    try:
        stamp = datetime.strptime(str(raw)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return ""
    return f"{stamp.day} {_MONTH_NAMES_GENITIVE[stamp.month - 1]}"


async def edit_badges_for(user: dict) -> tuple[str | None, str | None, bool]:
    """(edited_line, resubmit_line, has_history) для карточки заявки (D-14/D-15/D-10).
    Пустой `edited_at` -> ничего нет (пометка ставится только при непустом diff — уже гарантия
    reg_engine.diff/mark_user_edited, здесь просто читаем факт). `has_history` — по ОДНОЙ и той
    же выборке get_answer_history(limit=1), которую переиспользует и признак повторной подачи,
    так что карточка не делает лишний запрос ради одного только флага кнопки."""
    edited_at = user.get("edited_at")
    if not edited_at:
        return None, None, False
    tid = user.get("telegram_id")
    history = await get_answer_history(tid, limit=1) if tid is not None else []
    has_history = bool(history)
    tmpl = await get_setting("reg_edited_admin_label") or "✏️ Изменена {date}"
    edited_line = tmpl.replace("{date}", format_edited_date(edited_at))
    src_label = EDITED_SOURCE_LABELS.get(user.get("edited_source"))
    if src_label:
        edited_line = f"{edited_line} ({src_label})"
    resubmit_line = None
    if history:
        changes = history[0].get("changes") or []
        # план 21-08 отмечает повторную подачу отклонённой анкеты отдельной записью
        # {"column": "status", "old": "rejected", "new": "pending"} в ТОЙ ЖЕ выборке.
        was_resubmit = any(c.get("column") == "status" and c.get("old") == "rejected" for c in changes)
        if was_resubmit:
            resubmit_line = await get_setting("reg_resubmit_admin_label") or "🔁 Повторная подача"
    return edited_line, resubmit_line, has_history


def coerce_rule_ids(raw) -> list:
    """Список id правил. Легаси-JSON `"9"` после `json.loads` — число, не список.

    `bool` — подкласс `int`, но не id. `0` сохраняется. Повторная подача отсюда не выдаётся.
    """
    if raw is None or isinstance(raw, bool):
        return []
    if isinstance(raw, int):
        return [raw]
    if isinstance(raw, float):
        if raw != raw or raw in (float("inf"), float("-inf")):
            return []
        return [int(raw)]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            parsed = text
        if isinstance(parsed, str):
            number = parsed.strip()
            if number.lstrip("-").isdigit():
                return [int(number)]
            return []
        return coerce_rule_ids(parsed)
    if isinstance(raw, (list, tuple)):
        out: list = []
        for item in raw:
            out.extend(coerce_rule_ids(item))
        return out
    return []


def _parse_rule_ids(raw) -> list:
    """`users.flagged_rule_ids`/`users.auto_reject_rule_ids` -> список id, битый/пустой JSON
    -> `[]` (fail-soft, та же дисциплина, что у остального разбора JSON-колонок в этом файле).

    Пустые `None`/`""` — `[]`. Число `0` и строка `"0"` остаются `[0]`: `not raw` съел бы их.
    Скаляр после `json.loads` нормализуется, статус заявки эта функция не пишет.
    """
    if raw is None or raw == "":
        return []
    parsed = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            parsed = raw
    return coerce_rule_ids(parsed)


async def _resolve_rule_label(rule_id) -> str:
    """id правила -> человеческая подпись: своё имя (D-10), если менеджер его задал, иначе
    первые слова текста отказа — тот же приём, что `services/registration/reg_finalize.py::_auto_rule_label`
    (обе функции решают одну задачу на разных срезах данных: та читает свежесработавший список
    правил, эта — персистентную колонку users спустя произвольное время, поэтому резолвит ЗАНОВО
    через `database.db.get_reject_rule`, а не хранимый `auto_rule_note`). Правило удалено ->
    «правило удалено» (T-31-09-05: id менеджеру не показываем ни в одной ветке)."""
    try:
        rule = await get_reject_rule(rule_id)
    except Exception:
        rule = None
    if not rule:
        return "правило удалено"
    name = str(rule.get("name") or "").strip()
    if name:
        return name
    text = str(rule.get("reject_text") or "").strip()
    if not text:
        return "без описания"
    words = text.split()
    short = " ".join(words[:6])
    return short + "…" if len(words) > 6 else short


async def _rule_badge_entries(user: dict) -> list[tuple[str, str]]:
    """(kind, text) пары бейджей пометки/автоотказа по персистентным колонкам users
    (`flagged_rule_ids`/`auto_reject_rule_ids`) — общий строитель для `rule_badge_lines` (бот,
    плоский список строк) и `card_payload` (веб, нужен `kind` для фронта). При нескольких
    сработавших id берётся первый — та же дисциплина, что у `_auto_rule_label`/`auto_rule_note`
    в `services/registration/reg_finalize.py` (один, самый информативный, а не список из N имён на строку)."""
    entries: list[tuple[str, str]] = []
    flag_ids = _parse_rule_ids(user.get("flagged_rule_ids"))
    if flag_ids:
        label = await _resolve_rule_label(flag_ids[0])
        entries.append(("rule_flag", f"⚠️ Помечена правилом: {label}"))
    reject_ids = _parse_rule_ids(user.get("auto_reject_rule_ids"))
    if reject_ids:
        label = await _resolve_rule_label(reject_ids[0])
        entries.append(("auto_reject", f"🤖 Автоотказ по правилу: {label}"))
    return entries


async def rule_badge_lines(user: dict) -> list[str]:
    """Плоский список готовых строк (порядок: пометка -> автоотказ) для карточки бота —
    `admin_moderation.py` печатает их как есть, ПОСЛЕ собственного `html.escape` (карточка бота
    экранирует готовые строки сама, тот же контракт, что у `prev_reject_line(escape_reason=True)`).
    Карточка веба (`card_payload`) использует `_rule_badge_entries` напрямую, чтобы приложить
    `kind` к каждой строке — значения там ЧИСТЫЙ текст (D-01, экранирование — забота фронта)."""
    return [text for _, text in await _rule_badge_entries(user)]


async def auto_reject_cleared_line(user: dict) -> str | None:
    """D-23: «⚠️ Сменил ответ после автоотказа: Курс 1 → 3» — правка, которая сняла ранее
    сработавшее правило отказа. Читает ТУ ЖЕ выборку `get_answer_history(limit=1)`, что уже
    читает `edit_badges_for` выше (второй запрос не нужен). Форму кортежа `edit_badges_for` НЕ
    меняем (T-23-28, тот же довод, что у `prev_reject_line`) — отдельная функция.

    Ключа `auto_reject_cleared` в маркере статуса (`services/registration/reg_finalize.py::
    _auto_reject_cleared_marker`) нет -> `None` — карточка ведёт себя ровно как до этой фазы.
    Есть, но без `rule_field` (правило удалено/условия битые/правка не коснулась полей правила,
    например снялось из-за смены даты форума, а не ответа) -> строка БЕЗ детализации поля, сам
    факт «снялось» важнее подробностей — та же развилка, что в докстринге
    `_auto_reject_cleared_marker`.

    ВАЖНО: вызывающий обязан НЕ печатать `resubmit_line` одновременно с этой строкой — иначе
    менеджер увидит два противоречивых объяснения одного перехода `rejected -> pending`
    (Pitfall 2)."""
    tid = user.get("telegram_id")
    if tid is None:
        return None
    history = await get_answer_history(tid, limit=1)
    if not history:
        return None
    changes = history[0].get("changes") or []
    marker = next(
        (c for c in changes if c.get("column") == "status" and c.get("auto_reject_cleared")),
        None,
    )
    if marker is None:
        return None
    rule_field = marker.get("rule_field")
    if not rule_field:
        return "⚠️ Сменил ответ после автоотказа"
    field_label = COLUMN_TO_LABEL.get(rule_field, rule_field)
    old = marker.get("rule_field_old")
    new = marker.get("rule_field_new")
    return f"⚠️ Сменил ответ после автоотказа: {field_label} {old} → {new}"


async def prev_reject_line(user: dict, *, escape_reason: bool = False) -> str | None:
    """Quick 260904-liz: «🚫 Ранее отклонена: <причина>» для карточки повторно поданной заявки
    — читает `last_rejection_reason` по `user["telegram_id"]` (единый аксессор с экраном
    делегата, `miniapp/routers/hub.py::hub_status`). НЕ расширяет кортеж `edit_badges_for` —
    у той функции два вызывающих и сторожа паритета (T-23-28), отдельная функция дешевле, чем
    менять форму существующего контракта.

    `escape_reason=True` (карточка бота) — причина проходит `html_module.escape` ПЕРЕД
    подстановкой в шаблон: шаблон `reg_prev_reject_admin_label` — текст реестра менеджера, его
    экранировать нельзя (карточка бота печатает готовые строки как есть, тот же контракт, что
    у `edited_line`/`resubmit_line`). Карточка веба (`card_payload`, `escape_reason=False` по
    умолчанию) несёт ПЛОСКИЙ текст — экранирует только бот.

    Нет `telegram_id` или нет причины (её и не было, отказ отменён, или последнее решение —
    одобрение) -> None (бейджа/строки нет вовсе); пустой шаблон реестра — тот же дефолт-фолбэк
    в коде, что у `edit_badges_for` выше."""
    tid = user.get("telegram_id")
    if tid is None:
        return None
    reason = await last_rejection_reason(tid)
    if not reason:
        return None
    tmpl = await get_setting("reg_prev_reject_admin_label") or "🚫 Ранее отклонена: {reason}"
    shown_reason = html_module.escape(reason) if escape_reason else reason
    return tmpl.replace("{reason}", shown_reason)


async def _referrer_badge_line(user: dict) -> str | None:
    """Phase 32 (32-05, задача 3, T-32-05-04): «🤝 Пригласил(а) Имя Фамилия — уже N
    одобренных в этой волне» — ТОЛЬКО когда у заявки непустой `referrer_id`, пригласивший
    существует и он ПРЯМО СЕЙЧАС амбассадор (тот же гейт, что `services.game.referrals.
    credit_for_approved`, — обычный делегат со старой реф-ссылкой бейджа не порождает).
    Волна — `current_wave_for(город пригласившего)`, только если пригласивший в ней
    участвует (`wave_eligible`), иначе счётчик — вне волн (`wave_id=None`, общий зачёт).

    Fail-soft: любая ошибка — бейджа просто нет, карточка заявки не падает (та же
    дисциплина, что `referral_ratio_hint`, T-32-03-05)."""
    try:
        referrer_id = user.get("referrer_id")
        if not referrer_id:
            return None
        referrer = await get_user(int(referrer_id))
        if not referrer or int(referrer.get("is_ambassador") or 0) != 1:
            return None

        from services.amb.ambassador_waves import current_wave_for, wave_eligible
        from services.game.referrals import approved_referrals_in_wave

        wave_id = None
        wave = await current_wave_for(referrer.get("event_city"))
        if wave and wave_eligible(referrer, wave):
            wave_id = int(wave["id"])
        already = await approved_referrals_in_wave(int(referrer_id), wave_id)

        name = (referrer.get("full_name") or "").strip() or "Без имени"
        return f"🤝 Пригласил(а) {name} — уже {already} одобренных в этой волне"
    except Exception:
        return None


def _history_changes(raw_changes: list[dict] | None) -> list[dict]:
    """Одна запись `reg_answer_history.changes` -> `[{label, old, new}]` для «было → стало»
    (D-03, Known Stub #1 из 23-05). Дословно правило `handlers/applications/admin_moderation.py::appr_history`:
    служебный маркер повторной подачи (`column == "status"`) не поле анкеты — пропускается (D-10,
    уже показан отдельным бейджем `resubmit`); колонка без подписи в `COLUMN_TO_LABEL` тоже
    пропускается — показать код менеджеру вместо слова запрещает CLAUDE.md, а не показать одну
    строку истории безопаснее второй копии словаря переводов в JS."""
    out: list[dict] = []
    for ch in raw_changes or []:
        column = ch.get("column")
        if column == "status":
            continue
        label = COLUMN_TO_LABEL.get(column)
        if not label:
            continue
        old = ch.get("old")
        new = ch.get("new")
        out.append({
            "label": label,
            "old": old if old not in (None, "") else None,
            "new": new if new not in (None, "") else None,
        })
    return out


def _history_entry(row: dict) -> dict | None:
    """Одна строка `get_answer_history` -> `{when, source_label, changes}` для карточки веба.
    `None`, если после фильтра `_history_changes` не осталось ни одной строки (та же строка
    бота в этом случае тоже не печатает ничего — запись с одним только маркером `status`)."""
    changes = _history_changes(row.get("changes"))
    if not changes:
        return None
    return {
        "when": format_edited_date(row.get("changed_at"), stored_utc=True),
        "source_label": EDITED_SOURCE_LABELS.get(row.get("source"), row.get("source") or ""),
        "changes": changes,
    }


# ── Скоуп менеджера (D-08, форма miniapp/routers/review.py::manager_scope) ──────────────────

async def manager_scope(city: str | None):
    """`city_scope` для SQL-очереди заявок: модуль городов выключен или привязки нет -> None
    (без фильтра). `city` — уже резолвленная привязка вызывающей стороны (`Principal.city` у
    веба, выбор админа у бота), сервис намеренно не знает про `Principal`."""
    if not await cities_module_on() or city is None:
        return None
    return city_scope(normalize_city(city))


async def out_of_scope(city: str | None, telegram_id: int) -> bool:
    """Дословное правило `handlers/settings/admin_core.py::_card_out_of_scope`, но от переданной
    привязки менеджера, а не от `admin_id`: модуль городов выключен или привязки нет -> False."""
    if not await cities_module_on() or city is None:
        return False
    user = await get_user(telegram_id)
    return normalize_city((user or {}).get("event_city")) != normalize_city(city)


# ── Очередь (D-08) ────────────────────────────────────────────────────────────────────────

MESSENGER_LABELS = {"telegram": "Telegram", "vk": "ВК", "both": "Оба"}


def messenger_kind(user: dict) -> str:
    """Откуда у заявки номера. Ник анкеты номером не считается.
    Нет ни одного номера — считаем Telegram: так очередь жила до сообщества ВК."""
    has_tg = user.get("telegram_id") is not None
    has_vk = user.get("vk_id") is not None
    if has_tg and has_vk:
        return "both"
    if has_vk:
        return "vk"
    return "telegram"


async def queue_page(*, scope, offset: int = 0, track: str | None = None,
                      changed_only: bool = False, flagged_only: bool = False,
                      messenger: str | None = None, status: str = "pending") -> tuple[dict | None, int]:
    """Одна карточка очереди + общий счётчик — СЧЁТЧИК И ВЫБОРКА идут по ОДНОМУ набору
    фильтров (T-23-04), иначе «Осталось: N» врёт. `None` в первом элементе — очередь пуста
    на этом offset (конец очереди или пустой скоуп).

    Phase 28 (28-08, SU-08): тумблер `apps_queue_sort_by_score` читается ЗДЕСЬ (вызывающий),
    не в `database.db.get_pending_users` — та в реестр не ходит. Счётчик от порядка не
    зависит, второго похода в реестр для него не нужно.

    Phase 31 (31-09, D-20): `flagged_only=True` — очередь «только помеченные правилами» (то же
    имя и та же ветка, что уже течёт через `changed_only` в `database.db.get_pending_users`/
    `get_pending_count`). Дефолт `False` оставляет существующих вызывающих байт-в-байт."""
    total = await get_pending_count(
        city_scope=scope, track=track, changed_only=changed_only, flagged_only=flagged_only,
        messenger=messenger, status=status,
    )
    if total == 0 or offset >= total:
        return None, total
    order_by_score = await get_setting_typed("apps_queue_sort_by_score") == "on"
    rows = await get_pending_users(
        limit=1, offset=offset, city_scope=scope, track=track, changed_only=changed_only,
        order_by_score=order_by_score, flagged_only=flagged_only, messenger=messenger,
        status=status,
    )
    return (rows[0] if rows else None), total


# ── Карточка (D-01/D-02/D-03) ────────────────────────────────────────────────────────────

async def card_payload(user: dict) -> dict:
    """Карточка заявки для веба. Значения — ЧИСТЫЙ текст (HTML-экранирование делает только
    карточка бота, JSON его не несёт — тот же принцип, что `settings_ops.plain_text`).

    `main_fields` — ответы по `moderation_card.enabled_steps(modcard_fields)` (минус шаг
    `resume` — у него свой блок), обрезка по `modcard_answer_limit`.
    `extra_fields` — ВСЕ остальные непустые ответы `moderation_card.CARD_STEPS` (минус то же
    `resume`) в порядке анкеты, БЕЗ обрезки — «Показать всё» (D-01); не пересекается с
    `main_fields`.
    `badges` — `[{kind, text}]`: трек (`TRACK_LABELS`), `application_season` — «⚠️ Прошлый
    сезон: … — сейчас …» по `users.season`, если он задан и не равен текущему `event_season`
    (не `prev_season`; пустой текущий сезон чипа не даёт), «🔁 Повторный …» (`prev_season`, тот же
    разбор служебного литерала `legacy`, что и у карточки бота), `score`/`it_3plus` (Phase
    28-07, SU-08 — только при включённом скоринге и непустом `score`; `it_3plus` только при
    истинном признаке), `edited`/`resubmit` (`edit_badges_for`), `prev_reject` — «🚫 Ранее
    отклонена: <причина>» (`prev_reject_line`, quick 260904-liz), ПОСЛЕ `resubmit` и ПЕРЕД
    `consent` — строка согласия ВСЕГДА последней.
    `resume` — `{kind: "file"|"link"|"text"|"mini"|"none", file_id, text, url, mini, warning}`
    (приёмка 17.09, п.2: паритет с бото́м расширен на развилку резюме R2b — ссылка `resume_link`
    и Nextcloud-ссылка `resume_url` на файл, ни та ни другая раньше в карточке веба не
    показывались вовсе; приёмка 19.09, находки №2/№3: `kind="mini"` — ветка мини-профиля,
    `mini` — `[{label, value}]` трёх подполей (`moderation_card.mini_resume_fields`); `warning`
    — `resume_type` задан, но ни одно поле не заполнено, см. `moderation_card.resume_summary`).
    `history` — до 5 записей `get_answer_history` (D-03), КАЖДАЯ уже переведена в
    `{when, source_label, changes:[{label, old, new}]}` — `_history_entry` (найдено планом
    23-05 как Known Stub: до 23-06 фронт получал сырые `column`/`source` литералы).
    `show_resume` — включён ли шаг `resume` в наборе полей карточки."""
    steps = moderation_card.enabled_steps(await get_setting_typed("modcard_fields"))
    answer_limit = await get_setting_typed("modcard_answer_limit")
    enabled_set = set(steps)
    # Приёмка 17.09 (п.2): `resume_link` — тот же шаг развилки резюме, что и `resume` (SU-04
    # R2b), у него теперь тоже свой блок ниже — исключаем из построчных полей карточки той же
    # логикой, что уже исключает `resume`, иначе ссылка печаталась бы дважды (обычной строкой
    # ЗДЕСЬ и ссылкой в `resume`-блоке). Приёмка 19.09 (находки №2/№3): три шага мини-профиля —
    # тот же приём, свой блок `resume.mini` ниже, второй раз строкой здесь не печатаем.
    _RESUME_STEPS = ("resume", "resume_link", "mini_projects", "mini_portfolio", "mini_direction")
    main_steps = [s for s in steps if s not in _RESUME_STEPS]
    main_fields = moderation_card.card_answers(user, main_steps, answer_limit)
    # Приёмка 19.09 (находка №1): `age`/`birth_date` — если один из них уже в `main_fields`,
    # второй в `extra_fields` не идёт — иначе `moderation_card.card_answers` вызывается ДВУМЯ
    # отдельными проходами (main/extra) и не видит собственный дедуп друг друга: та же
    # реципрокная строка «Возраст: N» напечаталась бы дважды — один раз в основных полях, один
    # раз в «Показать всё».
    # Локальная копия пары `age`/`birth_date` — тот же приём, что `_RESUME_STEPS` выше (своя
    # копия служебной группы шагов в этом файле, не тянем приватное имя из moderation_card).
    _AGE_BIRTH_STEPS = ("age", "birth_date")
    _extra_exclude = set(_RESUME_STEPS)
    if enabled_set & set(_AGE_BIRTH_STEPS):
        _extra_exclude |= set(_AGE_BIRTH_STEPS)
    extra_steps = [s for s in moderation_card.CARD_STEPS if s not in enabled_set and s not in _extra_exclude]
    extra_fields = moderation_card.card_answers(user, extra_steps, None)

    badges: list[dict] = []
    kind = messenger_kind(user)
    badges.append({"kind": "messenger", "text": MESSENGER_LABELS[kind]})
    track = user.get("participant_type") or "full"
    if track != "full":
        track_text = TRACK_LABELS.get(track, f"🎉 Трек: {track}")
        badges.append({"kind": "track", "text": track_text})
    # Сезон этой заявки — до бейджа возвращенца: тот читает prev_season.
    season_badge = await application_season_badge_for(user)
    if season_badge:
        badges.append(season_badge)
    prev_season_raw = (user.get("prev_season") or "").strip()
    if prev_season_raw:
        if prev_season_raw == "legacy":
            badges.append({"kind": "prev_season", "text": "🔁 Повторный: был(а) на прошлом событии"})
        else:
            badges.append({"kind": "prev_season", "text": f"🔁 Повторный: был(а) в {prev_season_raw}"})
    # Phase 28 (28-07, SU-08): балл/IT 3+ — ПЕРЕД edited/resubmit/prev_reject (28-UI-SPEC §7:
    # сигнал качества заявки виден раньше пометок правки), нейтральный chip (kind не входит в
    # EDITED_BADGE_KINDS фронта). Гейт — включённый скоринг И непустой score (D-06): пока
    # скоринг выключен, score всегда None (finalize его не считает), бейджа нет вовсе.
    if await get_setting_typed_for_city("reg_scoring_enabled", user.get("event_city")):
        score = user.get("score")
        if score is None:
            badges.append({"kind": "score", "text": "Балл: не считался"})
        else:
            badges.append({"kind": "score", "text": score_badge_text(score)})
            if user.get("is_it_3plus"):
                badges.append({"kind": "it_3plus", "text": IT_3PLUS_BADGE_TEXT})
    # Phase 31 (31-09, D-20): бейджи пометки/автоотказа — ПЕРЕД edited/resubmit, причина
    # попадания заявки в очередь важнее пометки о правке.
    for kind, text in await _rule_badge_entries(user):
        badges.append({"kind": kind, "text": text})
    edited_line, resubmit_line, _has_history = await edit_badges_for(user)
    if edited_line:
        badges.append({"kind": "edited", "text": edited_line})
    # Phase 31 (31-09, D-23): «сменил ответ после автоотказа» печатается ВМЕСТО «🔁 Повторная
    # подача», когда она непуста — два противоречивых объяснения одного перехода не показываем.
    cleared_line = await auto_reject_cleared_line(user)
    if cleared_line:
        badges.append({"kind": "auto_reject_cleared", "text": cleared_line})
    elif resubmit_line:
        badges.append({"kind": "resubmit", "text": resubmit_line})
    prev = await prev_reject_line(user)
    if prev:
        badges.append({"kind": "prev_reject", "text": prev})
    consent_line = await consent_card_line(user.get("telegram_id"))
    if consent_line:
        badges.append({"kind": "consent", "text": consent_line})

    # Phase 32 (32-05, задача 3, T-32-05-04): подсказка модератору ДО одобрения — кто
    # пригласил и сколько уже одобренных приглашённых у этого амбассадора в текущей волне.
    # Единственная защита против накрутки альт-аккаунтами, раз баллы после начисления не
    # отзываются (D-22) — значит рычаг должен стоять строго до клика «Одобрить». Fail-soft:
    # любая ошибка — бейджа просто нет, карточка не падает.
    referrer_line = await _referrer_badge_line(user)
    if referrer_line:
        badges.append({"kind": "referrer", "text": referrer_line})

    # Приёмка 17.09 (п.2)/19.09 (находки №2/№3): порядок — файл (самый информативный артефакт)
    # -> ссылка (R2b) -> текст -> мини-профиль -> нет; `moderation_card.resume_summary` —
    # единая точка правды (та же, что зовёт `handlers/applications/admin_moderation.py`, паритет бот/веб).
    # `url` для "file" — прямая Nextcloud-ссылка (`resume_url`), если загрузка удалась; `None`,
    # если файл лежит только в Telegram (`resume_file_id`) — веб-роутер тогда соберёт безопасную
    # ссылку через file-токен (`miniapp/file_tokens.py`), сюда сырой `file_id` НЕ подмешивается
    # (T-6i9-01, тот же принцип, что `profile.py::_resume_display`).
    resume_kind = moderation_card.resume_summary(user)
    if resume_kind["kind"] == "file":
        resume = {
            "kind": "file", "file_id": user["resume_file_id"], "text": None,
            "url": user.get("resume_url") or None, "mini": [], "warning": False,
        }
    elif resume_kind["kind"] == "link":
        resume = {
            "kind": "link", "file_id": None, "text": None, "url": user["resume_link"],
            "mini": [], "warning": False,
        }
    elif resume_kind["kind"] == "text":
        resume = {
            "kind": "text", "file_id": None, "text": user["resume_text"], "url": None,
            "mini": [], "warning": False,
        }
    elif resume_kind["kind"] == "mini":
        resume = {
            "kind": "mini", "file_id": None, "text": None, "url": None,
            "mini": [{"label": label, "value": value} for label, value in resume_kind["mini_fields"]],
            "warning": False,
        }
    else:
        resume = {
            "kind": "none", "file_id": None, "text": None, "url": None, "mini": [],
            "warning": resume_kind["warning"],
        }

    tid = user.get("telegram_id")
    history_raw = await get_answer_history(tid) if tid is not None else []
    history = [entry for entry in (_history_entry(row) for row in history_raw) if entry is not None]

    return {
        "main_fields": main_fields,
        "extra_fields": extra_fields,
        "badges": badges,
        "resume": resume,
        "history": history,
        "show_resume": "resume" in enabled_set,
    }


# ── Решения (D-06/D-07): тонкие обёртки над атомарными UPDATE ───────────────────────────────
#
# D-10 (23.1-CONTEXT.md O-2): `users.approved_at` стамповать здесь, вторым запросом, было бы
# неверно — `database.db.approve_user_atomic`/`approve_all_pending` уже пишут его в ТОЙ ЖЕ
# атомарной `UPDATE`, что и `status` (одна запись, не гонка approve/read). Ниже — тонкие
# обёртки, approved_at уже приехал вместе со status.

async def claim_approve(telegram_id: int) -> bool:
    """Правило «выигрывает ровно один» — одно имя для бота и веба. approved_at ставит
    `approve_user_atomic` в той же атомарной записи, что и status (D-10).

    Начисление баллов амбассадору за приглашённого раньше происходило прямо здесь при
    выигранном флипе (Phase 32, 32-05, D-20). Фикс WR-02 фазы 32 перенёс его в
    `record_decision`/`flush_due_decisions`: бот-путь применяет эффекты решения сразу же
    после этого вызова и без окна отмены, так что для него ничего не поменялось по факту —
    начисление просто происходит на пару строк позже, тем же тактом. Веб-путь получил
    5-секундное окно «Отменить» решения (D-06/D-09): без переноса начисление тут случалось
    ДО того, как решение стало окончательным, и промах менеджера («Одобрить», затем сразу
    «Отменить», затем «Отклонить») навсегда дарил амбассадору баллы за делегата, который
    так и не был одобрен ни секунды (D-22 запрещает их снять)."""
    return await approve_user_atomic(telegram_id)


async def claim_reject(telegram_id: int) -> bool:
    return await reject_user(telegram_id)


def _plain_notice(raw: str) -> str:
    """Текст решения без тегов: во ВК уходит обычная строка, не HTML Telegram."""
    import re
    text = re.sub(r"<[^>]+>", "", raw or "")
    return (
        text.replace("&lt;", "<").replace("&gt;", ">")
        .replace("&amp;", "&").replace("&quot;", '"').strip()
    )


async def _vk_decision_source(vk_id: int, status: str) -> str:
    """Одобрение и отказ во ВК читают текст города карточки.
    Пустой текст вечеринки падает в основной текст одобрения этого города."""
    user = await get_vk_user(int(vk_id))
    city = None if user is None else user.get("event_city")
    if status == "approved":
        if user is not None and _is_party_track(user.get("participant_type")):
            party = await get_setting_for_city("approve_text__party", city)
            if party:
                return party
        value = await get_setting_typed_for_city("approve_text", city)
        return "" if value is None else str(value)
    if status == "rejected":
        value = await get_setting_typed_for_city("reject_text", city)
        return "" if value is None else str(value)
    if status == "waitlist":
        value = await get_setting_typed_for_city("waitlist_delegate_text", city)
        return "" if value is None else str(value)
    return ""


async def notify_vk_decision(vk_id: int, status: str, reason: str | None) -> None:
    """Письмо о решении на карточку только из ВК. Сбой отправки решение не откатывает."""
    from services.vk.vk_api_client import send_vk_message

    raw = await _vk_decision_source(vk_id, status)
    if status not in ("approved", "rejected", "waitlist"):
        return
    if status == "rejected" and reason:
        raw = f"{raw}\n\n{reason}" if raw else reason
    text = _plain_notice(raw)
    if not text:
        return
    try:
        await send_vk_message(int(vk_id), text)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "vk decision notify failed: %s", type(exc).__name__,
        )


async def vk_decision_target(vk_id: int) -> tuple[str, dict | None]:
    """missing — карточки нет, linked — есть Telegram, ok — решать здесь."""
    user = await get_vk_user(int(vk_id))
    if user is None:
        return "missing", None
    if user.get("telegram_id") is not None:
        return "linked", user
    return "ok", user


async def vk_row_out_of_scope(city: str | None, user: dict | None) -> bool:
    if not await cities_module_on() or city is None:
        return False
    return normalize_city((user or {}).get("event_city")) != normalize_city(city)


def _person_key(user: dict) -> tuple:
    tid = user.get("telegram_id")
    if tid is not None:
        return ("tg", int(tid))
    vk = user.get("vk_id")
    return ("vk", int(vk) if vk is not None else 0)


async def duplicate_peers(user: dict, *, city: str | None = None,
                          pending_only: bool = False) -> list[dict]:
    """Другие анкеты с тем же именем и телефоном. Ник и номер ВК сами по себе не пара.
    Городской менеджер не видит чужой город."""
    rows = await users_with_name_and_phone(user.get("full_name") or "", user.get("phone") or "")
    mine = _person_key(user)
    scoped = city is not None and await cities_module_on()
    out = []
    for row in rows:
        if _person_key(row) == mine:
            continue
        if pending_only and row.get("status") not in ("pending", "waitlist"):
            continue
        if scoped and normalize_city(row.get("event_city")) != normalize_city(city):
            continue
        out.append(row)
    return out


async def duplicate_hint(user: dict, *, city: str | None = None) -> dict | None:
    peers = await duplicate_peers(user, city=city, pending_only=False)
    if not peers:
        return None
    pending = [row for row in peers if row.get("status") in ("pending", "waitlist")]
    hint = {"warning": "Возможный дубль"}
    if pending:
        hint["keep_button"] = "Оставить эту"
        hint["confirm_button"] = "Отклонить другие"
        hint["confirm"] = (
            f"Других заявок с тем же именем и телефоном в очереди: {len(pending)}. "
            "Они будут отклонены, людям уйдёт отказ. Эта заявка останется."
        )
    else:
        hint["note"] = (
            "Есть ещё анкета с тем же именем и телефоном. "
            "Она уже решена, эта кнопка её не трогает."
        )
    return hint


_KEEP_REASON = "Оставили другую анкету"


async def load_kept_user(telegram_id: int | None, vk_id: int | None) -> dict | None:
    if telegram_id is not None:
        return await get_user(int(telegram_id))
    if vk_id is not None:
        return await get_vk_user(int(vk_id))
    return None


async def reject_other_applications(user: dict, *, city: str | None, by: int, now) -> dict:
    """Отклоняет другие заявки в очереди. Эту не трогает. Уже решённые не трогает."""
    peers = await duplicate_peers(user, city=city, pending_only=True)
    decision_ids = []
    vk_rejected = 0
    for peer in peers:
        tid = peer.get("telegram_id")
        if tid is not None:
            decision_id = await claim_web_decision(
                int(tid), "rejected", _KEEP_REASON, by, now,
            )
            if decision_id:
                decision_ids.append(decision_id)
        elif peer.get("vk_id") is not None:
            if await claim_vk_decision(int(peer["vk_id"]), "rejected", _KEEP_REASON):
                vk_rejected += 1
    return {"decision_ids": decision_ids, "vk_rejected": vk_rejected}


async def claim_vk_decision(vk_id: int, decision: str, reason: str | None) -> bool:
    """Статус карточки без Telegram и текст во ВК. Журнала с окном «Отменить» нет:
    ему нужен telegram_id. Шаг оплаты Telegram не открывается."""
    flipped = await decide_vk_only(int(vk_id), decision)
    if not flipped:
        return False
    await notify_vk_decision(int(vk_id), decision, reason)
    return True


async def claim_waitlist(telegram_id: int) -> bool:
    """Лист ожидания — единственная запись users.status = waitlist из бота.
    Только pending и не walk-in. True, если этот вызов выиграл флип."""
    return await claim_waitlist_from_pending(telegram_id)


async def claim_approve_all_with_credits(scope, messenger: str | None = None) -> tuple[list[int], dict]:
    """Массовое одобрение + начисление рефералки ОДНИМ швом (32-05, D-20/D-22) — единственная
    точка, которую зовут И бот (`handlers/applications/admin_moderation.py::appr_all_yes`), И веб, так что
    бот-путь и веб-путь структурно не могут разъехаться по начислению (раньше бот звал
    `approve_all_pending` напрямую, минуя `claim_approve_all`). approved_at ставит
    `approve_all_pending` в той же атомарной записи, что и status (D-10). Здесь же — проверка
    ступеней амбассадоров (`services.amb.amb_tiers`)."""
    ids = await approve_all_pending(city_scope=scope, messenger=messenger)
    if not ids:
        return ids, {"credited": 0, "coins": 0, "ambassadors": 0}
    # Журнал зачётов + баллы + ступени + место в лимите — одной точкой (сама не бросает).
    from services.amb.amb_journal import on_invitees_approved
    summary = await on_invitees_approved(ids)
    return ids, summary


async def claim_approve_all(scope) -> list[int]:
    """«Принять всех» веб-слоя — тонкая обёртка над `claim_approve_all_with_credits`,
    возвращает только `ids` (сигнатура не меняется, веб-вызов
    `miniapp/routers/applications.py` эту функцию не трогает)."""
    ids, _credit_summary = await claim_approve_all_with_credits(scope)
    return ids


# ── Журнал отмены (D-06) ─────────────────────────────────────────────────────────────────

def _stamp(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


async def record_decision(telegram_id: int, decision: str, reason: str | None, by: int,
                           now: datetime, *, effects_already_sent: bool = False) -> int:
    """Пишет решение в журнал; `effects_due_at = now + UNDO_WINDOW_SECONDS` — эффекты
    (приветствие/отказ/лист) остаются отложенными до истечения окна отмены.

    `effects_already_sent` (quick 260904-liz, keyword-only) — для бот-пути
    (`handlers/applications/admin_moderation.py::appr_reject_reason`/`appr_approve`): бот применяет эффекты
    СИНХРОННО и САМ (`_spawn(apply_decision_effects(...))`), ДО вызова этой функции, поэтому
    строка журнала обязана родиться УЖЕ помеченной отправленной (`effects_sent_at = _stamp(now)`)
    — живая строка (`effects_sent_at IS NULL`) означала бы, что `claim_due_application_decisions`
    рано или поздно заберёт её и один из двух сметателей (`miniapp/outbox.py::
    flush_application_decisions` в веб-процессе или `services/scheduler.py::
    _flush_due_application_decisions` в бот-процессе — сметателей ДВА, оба слушают одну и ту же
    таблицу) отправит делегату сообщение об отказе/приветствие ВТОРОЙ раз. `effects_due_at`
    в этом случае тоже ставится в `_stamp(now)` — значение уже не имеет смысла (эффекты не ждут
    его), но колонка NOT NULL. Журнал бот-пути пишется РАДИ ИСТОРИИ (чтобы
    `last_rejection_reason` видел причину независимо от того, кто принял решение), не ради
    доставки — доставка уже случилась синхронно, до этого вызова.

    Фикс WR-02 (фаза 32): начисление амбассадору за приглашённого (`claim_approve` раньше
    делал это само, см. его докстринг) для решения `approved` без окна отмены происходит
    ИМЕННО здесь — синхронно, тем же вызовом, каким бот-путь помечает эффекты уже
    отправленными; решение уже необратимо, откладывать нечего. Там же — проверка ступеней
    амбассадоров (`services.amb.amb_tiers`)."""
    decided_at = _stamp(now)
    if effects_already_sent:
        sent_at = _stamp(now)
        # Строка журнала — ПЕРВОЙ (ревью 28.09): сбой начисления амбассадору не должен
        # стирать из истории, кто принял решение. Начисление — своим try, сбой в лог.
        decision_id = await record_application_decision(
            telegram_id, decision, reason, by, decided_at, sent_at, effects_sent_at=sent_at,
        )
        if decision == "approved":
            # Бот-одиночное и вход на площадке — решение уже необратимо. Журнал, баллы,
            # ступени и место — одной точкой (сама не бросает).
            from services.amb.amb_journal import on_invitees_approved
            await on_invitees_approved([telegram_id])
        else:
            from services.amb.amb_status import on_applications_unapproved
            await on_applications_unapproved([telegram_id])
        # Успех только у намерения, которое этот запрос уже записал в журнал и
        # положил в контекст. Автоправило (by < 0) и вызов без этого следа
        # сюда не попадают: иначе серверный успех становится чужим тапом.
        linked = _flow_link.get()
        if (
            isinstance(linked, str) and linked
            and isinstance(by, int) and not isinstance(by, bool) and by > 0
        ):
            await product_emit(
                by, "application_decision", "succeeded", channel="telegram",
                operation=f"decision:{decision_id}", step="decision",
                flow_id=linked,
            )
        return decision_id
    effects_due_at = _stamp(now + timedelta(seconds=UNDO_WINDOW_SECONDS))
    return await record_application_decision(telegram_id, decision, reason, by, decided_at, effects_due_at)


async def claim_web_decision(telegram_id: int, decision: str, reason: str | None, by: int,
                             now: datetime) -> int | None:
    """Веб-путь (Mini App) с окном отмены: флип статуса и живая строка журнала одной
    транзакцией (`claim_decision_with_undo_row`). Двумя шагами (`claim_approve` +
    `record_decision`) между коммитами одобрение было видно без строки окна отмены, и
    подсчёт ступеней амбассадоров засчитывал решение, которое ещё можно отменить. Возвращает
    id решения или `None`, если заявку уже решили."""
    decision_id = await claim_decision_with_undo_row(
        telegram_id, decision, reason, by, _stamp(now),
        _stamp(now + timedelta(seconds=UNDO_WINDOW_SECONDS)),
    )
    return decision_id


async def get_decision(decision_id: int) -> dict | None:
    """Read-only lookup — плана 23-04, ownership/state проверка ДО `undo_decision` (T-23-17):
    веб-роутер обязан отказать чужому/уже разрешённому `decision_id`, не потратив claim."""
    return await get_application_decision(decision_id)


async def last_rejection_reason(telegram_id: int) -> str | None:
    """Quick 260904-liz: причина ПОСЛЕДНЕГО НЕ отменённого отказа делегата — обёртка над
    `get_last_application_decision`. `None`, если: отказов не было, последнее решение —
    одобрение, у отказа пустая причина (`"-"` менеджер вводит явно за «без причины», но здесь
    достаточно общей проверки `.strip()`), или последний отказ отменён (уже отфильтровано SQL
    в `get_last_application_decision`). Единая точка правды и для экрана делегата
    (`miniapp/routers/hub.py::hub_status`), и для карточки менеджера
    (`prev_reject_line` ниже) — обе поверхности не должны разъезжаться в трактовке «была ли
    причина»."""
    row = await get_last_application_decision(telegram_id)
    if row is None or row.get("decision") != "rejected":
        return None
    reason = (row.get("reason") or "").strip()
    return reason or None


async def undo_decision(decision_id: int, *, via: str | None = None) -> dict:
    """Заявляет отмену (`claim_application_undo`), затем откатывает `users.status`
    (`revert_user_to_pending`). Откат не сработал (или отмену уже заявили/эффекты уже ушли) —
    `{"ok": False, "reason": "already"}`: решение считается состоявшимся, второй попытки нет.

    Канал веб-окна — miniapp. Автор — `decided_by` выигравшей строки, не тот, кто открыл карточку.
    `via` передаёт вызывающий только когда сессия этого запроса доказуема."""
    claimed = await claim_application_undo(decision_id)
    if claimed is None:
        return {"ok": False, "reason": "already"}
    telegram_id = claimed["telegram_id"]
    from_status = claimed["decision"]
    actor = decision_actor(claimed)
    reverted = await revert_user_to_pending(telegram_id, from_status)
    if not reverted:
        await product_emit(
            actor, "application_decision", "already_processed", channel="miniapp",
            operation=f"decision:{decision_id}", step="decision", via=via,
        )
        return {"ok": False, "reason": "already"}
    await product_emit(
        actor, "application_decision", "cancelled", channel="miniapp",
        operation=f"decision:{decision_id}", step="cancel", via=via,
    )
    from services.amb.amb_status import on_applications_unapproved
    await on_applications_unapproved([telegram_id])
    return {"ok": True, "telegram_id": telegram_id}


async def flush_due_decisions(now: datetime, enqueue) -> int:
    """Забирает все просроченные живые решения (`claim_due_application_decisions`) и на каждую
    выигранную строку зовёт переданный `enqueue(kind, payload)`. Колбэк ВНЕДРЯЕТСЯ параметром —
    модуль остаётся свободен и от `miniapp.outbox`, и от `services.*`-цикла очереди.

    Фикс WR-02 (фаза 32): для `decision == "approved"` — начисление амбассадору за
    приглашённого (см. докстринг `claim_approve`) происходит ИМЕННО здесь, когда решение уже
    пережило 5-секундное окно «Отменить» неотменённым — `claim_due_application_decisions`
    физически не может вернуть строку с `undone_at IS NOT NULL` (T-23-01), так что до этой
    строки кода доходят только решения, которые никто не откатил. `credit_for_approved` сам
    перепроверяет `status == "approved"` — повторное решение по тому же делегату (гонка с
    другим менеджером) начисления не даст. Ступени амбассадоров проверяются здесь же, по той
    же причине: до окна отмены одобрение Mini App не засчитывается."""
    due = await claim_due_application_decisions(_stamp(now))
    if due:
        # Одобрение Mini App засчитывается только сейчас, когда окно отмены прошло
        # (отменённое сюда не доходит). Одним вызовом на всю пачку.
        approved_ids = [row["telegram_id"] for row in due if row["decision"] == "approved"]
        if approved_ids:
            from services.amb.amb_journal import on_invitees_approved
            await on_invitees_approved(approved_ids)
        # waitlist — не отказ: слот амбассадора из-за листа ожидания не снимаем.
        rejected_ids = [
            row["telegram_id"] for row in due
            if row["decision"] not in ("approved", "waitlist")
        ]
        if rejected_ids:
            from services.amb.amb_status import on_applications_unapproved
            await on_applications_unapproved(rejected_ids)
    for row in due:
        enqueue(row["decision"], row)
        await product_emit(
            decision_actor(row), "application_decision", "succeeded", channel="miniapp",
            operation=f"decision:{row['id']}", step="decision",
        )
    return len(due)


# ── Текст отказа (D-05) ──────────────────────────────────────────────────────────────────

async def reject_message_text(
    reason: str | None, lang: str = "ru", tr_map: dict | None = None,
    city_code: str | None = None,
) -> str:
    """Единственная точка правды по тексту отказа делегату: `reject_text`-префикс (или
    дефолт) + `\\n\\n` + причина, экранирование — как в боте. Пустая/отсутствующая причина —
    только префикс, без хвоста.

    Квик 260917-en (приёмка 17.09, п.4): `lang`/`tr_map` — необязательные (byte-compat со всеми
    существующими вызовами, включая Mini App, если он когда-нибудь позовёт эту функцию
    напрямую), переводят ТОЛЬКО префикс (`reject_text`, group "reg", уже в делегатском
    корпусе) через `services.i18n.i18n.tr` — этот модуль aiogram-free
    (`test_applications_module_does_not_load_aiogram`), поэтому `handlers.i18n.reg_i18n.tr_text`
    (тянет aiogram-типы) сюда импортировать нельзя; `tr()` без символьного сплита достаточно —
    `reject_text` не несёт эмодзи-префикса в объявлении реестра. `reason` (причина отказа,
    введённая менеджером на КОНКРЕТНУЮ заявку) НЕ переводится — тот же принцип, что у
    `coins_manual_notify_text`/{reason} в user_actions.py: заранее неизвестный текст менеджера
    вне делегатского корпуса."""
    from services.i18n.i18n import tr as _tr
    prefix = await get_setting_typed_for_city("reject_text", city_code) or SETTINGS_SCHEMA["reject_text"]["default"]
    prefix = _tr(prefix, lang, tr_map or {})
    text = html_module.escape(prefix)
    if reason:
        text = f"{text}\n\n{html_module.escape(reason)}"
    return text


async def reject_reason_templates() -> list[str]:
    """Шаблоны причин отказа для шторки Mini App (D-05) — ключ реестра `reject_reason_templates`."""
    return await get_setting_typed("reject_reason_templates") or []
