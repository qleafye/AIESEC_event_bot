"""Phase 21 (21-08, FORM-SYNC-02/04, Pattern 4 «данные синхронно, эффекты асинхронно») —
общий финал анкеты для бота и Mini App.

До этого плана `handlers/registration.py::finalize_registration` был единственной реализацией
сохранения анкеты. Mini App без общего финала получила бы вторую реализацию — с другими
дефолтами, другим расчётом статуса и вторым (append-only) путём в Google Sheets — то есть
ИМЕННО тот «второй движок», которого фаза 21 избегает (RESEARCH «Anti-Patterns to Avoid»).

Разрез на два шага:

- `finalize_data(telegram_id, username, draft)` — ТОЛЬКО данные: `users`/`reg_answer_history`,
  статус, `reg_drafts`. Вызывается ПОСЛЕ успешного `database.db.claim_reg_draft` (проигравший
  двойной финал получает `None` от claim и вообще не зовёт эту функцию — T-21-02). Любое
  исключение внутри освобождает claim (`release_reg_draft`) и пробрасывается наверх — иначе
  черновик навсегда остался бы «в отправке» (T-21-24).
- `post_finalize(bot, telegram_id, mode, ...)` — эффекты, которые обязаны идти через бота:
  Nextcloud (резюме), Google Sheets (append для новой анкеты, `update_row_by_id` для правки),
  уведомление менеджерам по capability, приветственный скрипт при auto-approve. Зовут её ОБА
  вызывающих с одинаковым журналом Sheets/уведомлений: бот — сразу после `finalize_data`
  (`handlers/registration.py::finalize_registration`), джоба очереди — по kind
  `reg_finalized`/`reg_edited` (`services/infra/miniapp_outbox.py::_handle_row`), когда Mini App
  поставит эти события (планы 21-09..21-11).

Текст-подтверждение делегату В ЧАТЕ (`reg_complete_text` и его правочные аналоги) отправляет
САМА `finalize_registration` — она держит живой `message` (правильный чат, тот же тап «Всё
верно»), а не только `telegram_id`. Если бы это же делал `post_finalize`, прямой вызов из бота
отправил бы делегату сообщение ДВАЖДЫ. `resolve_delegate_text` ниже — общая точка правды для
режима `edit` (заголовки D-10/D-12), которую использует и бот, и (когда появится) веб-финал
Mini App; режим `new` продолжает резолвиться самой `finalize_registration` — так сохраняется её
собственный try/except-фоллбэк на глобальный `reg_complete_text` при сбое резолвера.

Модуль без телеграм-фреймворка, кроме одного нетипизированного параметра `bot` у
`post_finalize` (сам файл не импортирует этот фреймворк ни разу — грепается тестом плана).
Вызовы `handlers.registration`/`handlers.reg.reg_schema`/`handlers.access.admin_caps` внутри
`post_finalize` — ЛОКАЛЬНЫЕ (внутри функции):
`handlers/registration.py` импортирует `finalize_data`/`post_finalize` из ЭТОГО модуля на своём
верхнем уровне, поэтому обратный импорт на уровне модуля дал бы цикл при загрузке пакета
`handlers` (тот же приём уже используют `handlers/reg/reg_schema.py::approve_user`/
`incomplete_city_batches` — «function-body-local import» дословно оттуда).
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
from datetime import datetime, timedelta

import domain.regform.engine as reg_engine
from domain.regform.event_city import FORUM_CITY_LABEL, event_city_heading
from domain.regform.labels import REG_LABELS
from domain.cities import city_label, get_setting_for_city, get_setting_typed_for_city
from config import config
from database.db import (
    add_user,
    get_user,
    get_setting,
    set_user_status,
    set_user_subscribed,
    clear_reg_started,
    reset_payment_for_new_season,
    record_reg_event,
    update_user_answers,
    record_answer_history,
    mark_user_edited,
    commit_rejected_resubmit,
    delete_reg_draft,
    release_reg_draft,
    get_resume_upload_backlog,
    settings_snapshot,
)
from domain.settings.schema import get_setting_typed
from services.infra.timeutil import msk_now

logger = logging.getLogger(__name__)

_REVIEW_MARKERS = (
    "рассмотр",
    "провер",
    "under review",
    "we'll review",
    "we’ll review",
    "we will review",
    "being reviewed",
)
_PENDING_REVIEW_SENTENCE = "Заявка на проверке: мы посмотрим её и напишем тебе."
_PENDING_REVIEW_SENTENCE_EN = "Your application is under review: we'll look at it and write to you."


def _has_cyrillic(text: str) -> bool:
    return any(("А" <= ch <= "я") or ch in "Ёё" for ch in text)


def _already_under_review(text: str) -> bool:
    folded = text.lower()
    return any(marker in folded for marker in _REVIEW_MARKERS)


def _review_sentence(lang: str, tr_map: dict | None, sample: str) -> str:
    """Фраза «на проверке» на языке уже переведённого текста. Кириллица остаётся русской."""
    if lang == "en" and not _has_cyrillic(sample or ""):
        from services.i18n import i18n

        translated = i18n.tr(_PENDING_REVIEW_SENTENCE, "en", tr_map or {})
        if (
            isinstance(translated, str)
            and translated != _PENDING_REVIEW_SENTENCE
            and not _has_cyrillic(translated)
        ):
            return translated
        return _PENDING_REVIEW_SENTENCE_EN
    return _PENDING_REVIEW_SENTENCE


def ensure_pending_review(text: str | None, *, lang: str = "ru", tr_map: dict | None = None) -> str:
    """Pending completion copy must say the application is under review."""
    body = text or ""
    if _already_under_review(body):
        return body
    sentence = _review_sentence(lang, tr_map, body)
    if not body:
        return sentence
    return f"{body}\n\n{sentence}"


def pending_review_pair(
    heading: str | None,
    body: str | None,
    *,
    lang: str = "ru",
    tr_map: dict | None = None,
) -> tuple[str | None, str | None]:
    combined = f"{heading or ''}\n{body or ''}"
    if _already_under_review(combined):
        return heading, body
    sentence = _review_sentence(lang, tr_map, combined)
    if body:
        return heading, f"{body}\n\n{sentence}"
    return heading, sentence


def _resubmit_denied_result(status, mode: str) -> dict:
    return {
        "status": status,
        "mode": mode,
        "changed_columns": [],
        "remoderated": False,
        "resubmitted": False,
        "resume_file_id": None,
        "resume_file_name": None,
        "auto_rejected": False,
        "flagged_rule_ids": [],
        "resubmit_denied": True,
    }


async def _take_resubmit_grant(user_row: dict | None) -> str:
    """Решение по повторной подаче. Исключение здесь не гасится — его забирает та же
    транзакция, что пишет анкету.

    skip — это не отказ текущего сезона (другой статус или прошлая анкета).
    deny — политика «нельзя» и живого неиспользованного исключения нет.
    grant — политика «нельзя», живое исключение есть; его надо забрать вместе с записью.
    allow — политика не «нельзя». Живое исключение, если оно есть, забирается вместе с записью.

    Сбой чтения политики пробрасывается. Подставлять «можно» нельзя: иначе отказ
    превращается в разрешение, а одноразовое исключение гасится вхолостую.
    """
    if not user_row or user_row.get("status") != "rejected":
        return "skip"
    telegram_id = user_row.get("telegram_id")
    if telegram_id is None:
        return "skip"
    try:
        season = await get_setting_typed("event_season") or None
        if reg_engine.is_past_season_row(user_row, season):
            return "skip"
        policy = await get_setting_typed_for_city(
            "reg_resubmit_after_reject", user_row.get("event_city"),
        )
    except Exception:
        logger.error("resubmit grant: settings read failed for %s", telegram_id, exc_info=True)
        raise
    if policy != "deny":
        return "allow"
    from services.applications import delegate_overrides
    active = await delegate_overrides.active_override(
        telegram_id, delegate_overrides.KIND_RESUBMIT,
    )
    if not active:
        return "deny"
    return "grant"


async def _resume_field_patch(resume_type_val, resume_link_val) -> dict:
    """Phase 28 (28-04, SU-04): пересчитывает `resume_type`/`link_verified` для узкого UPDATE
    после `add_user` (эталон — `source_from_tag` выше, `resume_url` в `post_finalize` ниже) —
    большой INSERT не трогаем (RESEARCH Anti-Pattern). `link_verified` — ВСЕГДА серверный
    расчёт по актуальному вайтлисту (T-28-04-01): присланное клиентом значение НИКОГДА не
    участвует, эта функция его даже не принимает на вход."""
    patch: dict = {}
    if resume_type_val not in (None, ""):
        patch["resume_type"] = resume_type_val
    if resume_link_val not in (None, "", "-"):
        whitelist = await reg_engine.resume_link_whitelist()
        _, verified, _ = reg_engine.validate_resume_link(resume_link_val, whitelist)
        patch["link_verified"] = 1 if verified else 0
    elif resume_type_val == "link":
        # Развилка привела на R2b, но ссылки почему-то нет (edit стёр её пустым патчем) —
        # признак «проверено» не может пережить саму ссылку.
        patch["link_verified"] = 0
    return patch


async def _score_patch(answers: dict, city_code: str | None = None) -> dict:
    """Phase 28 (28-07, SU-08, A-04, OQ-4): безусловный пересчёт балла — узкий UPDATE после
    `add_user` (new) и в ветке `edit`, тот же приём, что `_resume_field_patch` выше. Выключенный
    для этого города `reg_scoring_enabled` -> `{}` СРАЗУ (T-28-07-05): ни одного похода в реестр
    за правилами, ни одной записи. Пустое поле города и город None читают общий тумблер.
    Сбой скоринга не имеет права потерять заявку (T-28-07-03) — свой try/except с логом,
    возврат `{}` (заявка сохраняется без балла). Город берётся только из аргумента.
    Пустая строка — не Москва: читается общее значение."""
    if not city_code:
        city_code = None
    if not await get_setting_typed_for_city("reg_scoring_enabled", city_code):
        return {}
    try:
        rules = await reg_engine.scoring_rules(city_code)
        score, is_it_3plus = reg_engine.compute_score(answers, rules)
        return {"score": score, "is_it_3plus": int(is_it_3plus)}
    except Exception as e:
        logger.error(f"Scoring failed, application preserved without score: {e}")
        return {}


def _auto_rule_label(rule_id, rules_by_id: dict) -> str:
    """Человеческая подпись сработавшего правила для колонки «Детали»/уведомления менеджеру —
    своё имя правила (D-10), если менеджер его задал, иначе первые слова текста отказа. Ни id,
    ни код условия сюда не попадают (CLAUDE.md «бот для людей»)."""
    rule = rules_by_id.get(rule_id) or {}
    name = str(rule.get("name") or "").strip()
    if name:
        return name
    text = str(rule.get("reject_text") or "").strip()
    if not text:
        return "без описания"
    words = text.split()
    short = " ".join(words[:6])
    return short + "…" if len(words) > 6 else short


async def _auto_reject_patch(telegram_id: int, answers: dict) -> dict:
    """Phase 31 (31-06, D-01..D-32): оценка правил автоотказа — рядом с `_score_patch`, по её
    образцу. Гейт первым действием: `active_rules` вернул пустой список (общий рубильник
    `reject_rules_enabled` выключен или для этого города/трека нет активных правил) -> `{}`
    СРАЗУ, ни одного лишнего похода в базу.

    Вызывается ПОСЛЕ `decide_status`/`set_user_status` в ветке новой заявки и ПОСЛЕ того, как
    `add_user` уже сохранил ВСЕ ответы делегата (D-14 фазы «Правила автоотказа»: заявка
    принимается ЦЕЛИКОМ — ни один вопрос анкеты не пропускается, делегат доходит до конца — и
    только ПОТОМ правило может её отклонить); в ветке `edit` — после полного пересчёта текущих
    ответов (план 31-06, задача 3).

    Весь блок — собственный try/except с `logger.error`: сбой оценки правил (сеть, битые
    условия правила, что угодно) не имеет права потерять заявку — анкета сохраняется обычным
    путём, та же дисциплина, что у `_score_patch`/резолва season выше в этом файле.

    Возвращает пустой словарь при отсутствии срабатывания, иначе словарь с колонками для
    узкого UPDATE (`auto_reject_rule_ids`, `auto_rejected_at`, `flagged_rule_ids`,
    `auto_rule_note`, и `rejected_at` — только когда сработал отказ) плюс хвостовые ключи для
    вызывающего (`status_override`, `reject_rule_ids`, `reject_texts`), которые в narrow UPDATE
    не идут."""
    from services.applications.reject_rules import active_rules, forum_date_for

    try:
        rules = await active_rules(
            event_city=answers.get("event_city"),
            participant_type=answers.get("participant_type"),
        )
        if not rules:
            return {}

        forum_date = await forum_date_for(answers.get("event_city"), inherit_common=True)
        result = reg_engine.evaluate_reject_rules(
            answers, rules,
            birth_date=answers.get("birth_date"), forum_date=forum_date,
        )
        reject_rule_ids = result["reject_rule_ids"]
        reject_texts = result["reject_texts"]
        flag_rule_ids = result["flag_rule_ids"]
        if not reject_rule_ids and not flag_rule_ids:
            return {}

        rules_by_id = {r.get("id"): r for r in rules}
        now_stamp = msk_now().strftime("%Y-%m-%d %H:%M:%S")
        if reject_rule_ids:
            label = _auto_rule_label(reject_rule_ids[0], rules_by_id)
            note = f"🤖 Автоотказ {msk_now().strftime('%d.%m')} (правило: {label})"
        else:
            label = _auto_rule_label(flag_rule_ids[0], rules_by_id)
            note = f"⚠️ Помечена правилом: {label}"

        patch: dict = {
            "auto_reject_rule_ids": (
                json.dumps(reject_rule_ids, ensure_ascii=False) if reject_rule_ids else None
            ),
            "auto_rejected_at": now_stamp if reject_rule_ids else None,
            "flagged_rule_ids": (
                json.dumps(flag_rule_ids, ensure_ascii=False) if flag_rule_ids else None
            ),
            "auto_rule_note": note,
            "status_override": result["status_override"],
            "reject_rule_ids": reject_rule_ids,
            "reject_texts": reject_texts,
            "flag_rule_ids": flag_rule_ids,
        }
        if reject_rule_ids:
            patch["rejected_at"] = now_stamp
        return patch
    except Exception as e:
        logger.error(
            f"Auto-reject rules evaluation failed for {telegram_id}, application preserved "
            f"without auto-reject: {e}"
        )
        return {}


async def _auto_reject_cleared_marker(old_rule_ids_raw: str | None, changes: list[dict]) -> dict:
    """Phase 31 (31-06, D-23, Pitfall 2): маркер статус-перехода `rejected -> pending`,
    расширяющий СУЩЕСТВУЮЩИЙ маркер (`{"column": "status", "old": "rejected", "new":
    "pending"}`) ключом `auto_reject_cleared` — та же форма, что «🔁 Повторная подача», но
    отличимая ей самой сиблингом: `admin_moderation.py::_edit_badges_for` обязан различать их
    ПО ЭТОМУ ключу, иначе снявшая правило правка выглядела бы как обычная переподача.

    `rule_field`/`rule_field_old`/`rule_field_new` — какое ИМЕННО изменённое поле относится к
    условиям правила, которое раньше отклоняло заявку (для бейджа «⚠️ сменил ответ после
    автоотказа: Курс 1 → 3»). Первое из `changes`, чей column встречается в условиях ЛЮБОГО из
    старых сработавших правил — этого достаточно для человекочитаемого бейджа. Правило
    удалено/условия битые/правки не коснулись полей правила (например снялось из-за смены
    forum_date, не ответа) -> маркер всё равно ставится, просто без `rule_field` — сам факт
    «снялось» важнее детализации."""
    from database.db import get_reject_rule
    from services.applications.applications import coerce_rule_ids

    marker: dict = {"column": "status", "old": "rejected", "new": "pending", "auto_reject_cleared": True}
    try:
        parsed = json.loads(old_rule_ids_raw) if old_rule_ids_raw not in (None, "") else []
    except (TypeError, ValueError):
        parsed = old_rule_ids_raw
    old_rule_ids = coerce_rule_ids(parsed)

    steps_in_rules: set = set()
    for rule_id in old_rule_ids:
        try:
            row = await get_reject_rule(rule_id)
        except Exception:
            row = None
        if not row:
            continue
        try:
            conditions = json.loads(row.get("conditions") or "[]") or []
        except (TypeError, ValueError):
            conditions = []
        for group in conditions:
            for cond in group or []:
                step = (cond or {}).get("step")
                if step:
                    steps_in_rules.add(step)

    for change in changes:
        column = change.get("column")
        step = reg_engine.column_to_step(column) if column else None
        if step and step in steps_in_rules:
            marker["rule_field"] = column
            marker["rule_field_old"] = change.get("old")
            marker["rule_field_new"] = change.get("new")
            break
    return marker


async def _amb_form_yes(telegram_id: int) -> None:
    """Ответ «да» на вопрос «Хочешь стать амбассадором?». В режиме отбора делегат становится
    кандидатом — отдельной записью статуса (`is_ambassador_candidate` остаётся ответом анкеты
    и переподачей перезаписывается, статус кандидата — нет). В режиме «сразу» — как раньше:
    в команду ведёт кнопка после анкеты. Отказанного/уже кандидата `request_join` не трогает.
    Сбой не роняет уже сохранённую заявку."""
    try:
        from services.amb import amb_status
        if await amb_status.join_mode() == amb_status.MODE_SELECTION:
            await amb_status.request_join(telegram_id, source="form")
    except Exception as e:
        logger.error(f"amb_status.request_join(form) failed for {telegram_id}: {e}")


async def _amb_unapproved(telegram_id: int) -> None:
    """Заявка перестала быть одобренной (повторная модерация после правки, автоотказ,
    переподача) — место амбассадора без выданного пакета снимается."""
    try:
        from services.amb import amb_status
        await amb_status.on_applications_unapproved([telegram_id])
    except Exception as e:
        logger.error(f"on_applications_unapproved failed for {telegram_id}: {e}")


async def _note_registration_saved(telegram_id, mode, status, auto_rejected, draft, answers, *, season=None) -> None:
    """Успех только после записи новой заявки. Правка, отказ и автоотказ сюда не входят."""
    if mode != "new" or auto_rejected or status not in ("pending", "approved"):
        return
    meta = draft.get("meta") or {}
    flow_id = meta.get("analytics_flow_id")
    channel = meta.get("analytics_channel") if meta.get("analytics_channel") in ("telegram", "miniapp", "vk") else "telegram"
    via = meta.get("analytics_via") if meta.get("analytics_via") == "cookie" else None
    city = answers.get("event_city") if isinstance(answers.get("event_city"), str) else None
    try:
        from services.product_analytics import enabled_from_env
        if not enabled_from_env():
            return
        from services.product_flows import emit
        await emit(
            telegram_id, "registration", "succeeded",
            channel=channel, role="participant", operation=None,
            flow_id=flow_id, city=city, season=season, step="submit", screen="registration",
            entry_type="server_result", via=via,
        )
    except Exception:
        logger.warning("registration result event dropped")


async def finalize_data(telegram_id: int, username: str | None, draft: dict) -> dict:
    """Синхронная (в смысле «сразу», не «эффекты потом») часть финала — вызывается ПОСЛЕ
    `database.db.claim_reg_draft`. `draft` — строка `reg_drafts` (или псевдо-черновик,
    собранный вызывающим из FSM-данных чата, пока бот сам не пишет в `reg_drafts`).

    Возвращает `{"status", "mode", "changed_columns", "remoderated", "resubmitted",
    "resume_file_id", "resume_file_name", "auto_rejected", "flagged_rule_ids"}` — этого
    достаточно и боту, и (в будущем) роутеру Mini App, чтобы решить, какой текст показать и
    что передать в `post_finalize`. Два последних ключа (Phase 31, 31-06) — хвостовые,
    существующие вызывающие их просто не читают.

    Perf (замер 260917): десяток последовательных get_setting/get_setting_typed (season,
    scoring, registration_mode, full/short/party_approval и т.д.) — ни одного сетевого
    вызова и ни одного create_task в этой функции (только `add_user`/`update_user_answers`/
    учёт истории — свои соединения, снимок их не трогает), поэтому снимок безопасно
    накрывает функцию целиком. `post_finalize` (Sheets/Nextcloud/уведомления — сеть) снимком
    НЕ оборачивается — там держать его открытым поперёк секунд сетевого ожидания уже не
    стоит той крохи, что он экономит."""
    async with settings_snapshot():
        return await _finalize_data_impl(telegram_id, username, draft)


async def _finalize_data_impl(telegram_id: int, username: str | None, draft: dict) -> dict:
    mode = draft.get("kind") or "new"
    raw_answers = draft.get("answers") or {}

    # Хотфикс 06.09 (с b460826 обёртка передаёт СЮДА реальный черновик `reg_drafts`, а не
    # FSM-словарь): город и трек анкеты живут в КОЛОНКАХ черновика (`event_city`,
    # `participant_type`), а признак «пришёл по деп-линку» (`source`/`referrer_id`) — в
    # `draft["meta"]` (`handlers/registration.py::_start_registration_flow`, `meta_patch`).
    # Ни то ни другое не попадает в `draft["answers"]` — до b460826 всё это лежало прямо в
    # FSM `data`, которую обёртка и передавала сюда как "answers". Подмешиваем ПОД реальные
    # ответы (те, что делегат заполнил сам, — например руками ответил на «Источник» — обязаны
    # победить черновиковые/деп-линковые значения), иначе `event_city` уходит в users как NULL,
    # а `with_defaults` подставляет «Вопрос не задавался» вместо настоящей метки кампании.
    # Пседво-черновик (fallback из FSM, см. `finalize_registration`) этих ключей на верхнем
    # уровне не имеет — `draft.get(...)` вернёт `None`, слияние станет no-op.
    draft_level: dict = {}
    for col in ("event_city", "participant_type"):
        if draft.get(col):
            draft_level[col] = draft[col]
    meta = draft.get("meta") or {}
    for key in ("source", "referrer_id"):
        if meta.get(key) not in (None, ""):
            draft_level[key] = meta[key]
    raw_answers = {**draft_level, **raw_answers}

    changed_columns: list[str] = []
    remoderated = False
    resubmitted = False
    status = None
    answers = raw_answers
    # Phase 31 (31-06): хвостовые ключи возвращаемого словаря — существующие вызывающие их
    # просто не читают (byte-compat), план 31-08/31-11 читает через finalize_data напрямую.
    auto_rejected = False
    flagged_rule_ids_out: list = []
    pre_row = None

    try:
        if mode != "edit":
            # A stale FSM/draft saved as kind=new must not run the new-application
            # status write over an already submitted current-season anketa.
            try:
                pre_row = await get_user(telegram_id)
                promote_season = (await get_setting("event_season") or "").strip() or None
            except Exception as e:
                logger.error(f"finalize kind resolve failed for {telegram_id}: {e}")
                raise
            if meta.get("natco_second"):
                if meta["natco_second"] != "full" or draft.get("participant_type") != "full":
                    raise ValueError("Invalid secondary draft")
            elif reg_engine.has_submitted_anketa(pre_row, promote_season):
                mode = "edit"
        if mode == "edit":
            # T-21-19: `raw_answers` из правки МОЖЕТ быть partial patch'ем (только точечно
            # тронутые поля, D-26 "касание поля открывает шаг мастера только для него") — если
            # звать reg_engine.diff/with_defaults прямо на нём, каждое НЕтронутое поле анкеты
            # (отсутствующее в patch) выглядело бы как «изменено на пусто». Поэтому сперва
            # достраиваем ПОЛНЫЙ набор текущих ответов из уже сохранённой строки users, и
            # только патч побеждает поверх него (D-19, per-field LWW) — diff() после этого
            # видит изменившимся ровно то, что реально изменилось.
            old = await get_user(telegram_id) or {}
            status = old.get("status")
            base = {col: old.get(col) for col in reg_engine.answer_columns()}
            answers = {**base, **raw_answers}
            changes = reg_engine.diff(old, answers)
            changed_columns = [c["column"] for c in changes]
            source = draft.get("updated_by") or "bot"
            season = old.get("season")
            # Phase 31 (31-06, D-23): считаем ДО ветвления ниже — правка отклонённой автоправилом
            # заявки НЕ проходит по маршруту обычной «🔁 Повторная подача» (Pitfall 2: тот же
            # плоский маркер `{"column": "status", "old": "rejected", ...}` иначе достался бы
            # ОБОИМ переходам неразличимо). Статус остаётся "rejected" здесь — решает блок
            # автоотказа ниже (после пересчёта балла), он же пишет единственный маркер истории.
            was_auto_rejected = status == "rejected" and bool(old.get("auto_reject_rule_ids"))

            if changes:
                resubmit_decision = "skip"
                if status == "rejected" and not was_auto_rejected:
                    resubmit_decision = await _take_resubmit_grant(old)
                    if resubmit_decision == "deny":
                        await release_reg_draft(telegram_id)
                        return _resubmit_denied_result(status, mode)
                committed_resubmit = False
                if resubmit_decision in ("allow", "grant"):
                    from services.applications import delegate_overrides
                    outcome = await commit_rejected_resubmit(
                        telegram_id,
                        patch={c["column"]: answers.get(c["column"]) for c in changes},
                        allowed_columns=reg_engine.answer_columns(),
                        changes=changes,
                        source=source,
                        season=season,
                        require_grant=resubmit_decision == "grant",
                        grant_kind=delegate_overrides.KIND_RESUBMIT,
                    )
                    if outcome == "denied":
                        await release_reg_draft(telegram_id)
                        return _resubmit_denied_result(status, mode)
                    if outcome == "committed":
                        committed_resubmit = True
                        resubmitted = True
                        status = "pending"
                    else:
                        fresh = await get_user(telegram_id) or {}
                        status = fresh.get("status")
                        was_auto_rejected = status == "rejected" and bool(fresh.get("auto_reject_rule_ids"))
                        season = fresh.get("season")
                if committed_resubmit:
                    if "is_ambassador_candidate" in changed_columns and answers.get("is_ambassador_candidate"):
                        await _amb_form_yes(telegram_id)
                    # Исключение «открыть правку» гасится после записи, отдельно от одноразовой
                    # повторной подачи: ту уже забрала транзакция выше, второй раз её гасить нельзя.
                    try:
                        from services.applications import delegate_overrides
                        await delegate_overrides.consume_override(telegram_id, delegate_overrides.KIND_EDIT)
                    except Exception as e:
                        logger.error(f"сбой погашения исключения edit для {telegram_id}: {e}")
                else:
                    patch = {c["column"]: answers.get(c["column"]) for c in changes}
                    await record_answer_history(telegram_id, changes, source, season)
                    await update_user_answers(
                        telegram_id, patch, allowed_columns=reg_engine.answer_columns()
                    )
                    await mark_user_edited(telegram_id, source)
                    if "is_ambassador_candidate" in changed_columns and answers.get("is_ambassador_candidate"):
                        await _amb_form_yes(telegram_id)
                    # Phase 33 (задача 3): любая РЕАЛЬНО применённая правка гасит личное исключение
                    # «✏️ Открыть правку после решения» (handlers/applications/admin_edit_grant.py), безусловно
                    # — не только когда именно оно разрешило эту правку (обычная правка pending-
                    # делегата без исключения гасит несуществующее активное = безвредный no-op).
                    try:
                        from services.applications import delegate_overrides
                        await delegate_overrides.consume_override(telegram_id, delegate_overrides.KIND_EDIT)
                    except Exception as e:
                        logger.error(f"сбой погашения исключения edit для {telegram_id}: {e}")

                    if status == "rejected" and not was_auto_rejected:
                        # D-10: прошлый сезон (текущий сезон ушёл в транзакцию выше). Повторная
                        # подача -> pending и отдельная запись истории статуса. Исключение
                        # гасится только после этой записи, один раз.
                        resubmitted = True
                        status = "pending"
                        await record_answer_history(
                            telegram_id,
                            [{"column": "status", "old": "rejected", "new": "pending"}],
                            source, season,
                        )
                        await set_user_status(telegram_id, status)
                        try:
                            from services.applications import delegate_overrides
                            await delegate_overrides.consume_override(
                                telegram_id, delegate_overrides.KIND_RESUBMIT,
                            )
                        except Exception as e:
                            logger.error(f"сбой погашения исключения resubmit для {telegram_id}: {e}")
                    elif status != "rejected" and await get_setting_typed("toggle_reg_edit_remoderation") == "on":
                        # D-12: тумблер «Изменённая анкета — снова на модерацию».
                        remoderated = True
                        status = "pending"
                        await set_user_status(telegram_id, status)
            # Пустой diff (D-14): истории нет, edited_at не выставлен, статус не трогаем —
            # правка без фактических изменений — не событие.

            # Phase 28 (28-04, SU-04): resume_type/link_verified — производные поля, не
            # входят в `answer_columns()`/`diff()` (комментарий 28-01: сознательно НЕ в
            # add_user INSERT), поэтому пересчитываются здесь отдельно, а не через `patch`
            # выше. Гейт по присутствию ключа в самом патче правки (не в `changes`) — правка,
            # не тронувшая развилку резюме, не должна слать лишний UPDATE (дух D-14).
            if "resume_type" in raw_answers or "resume_link" in raw_answers:
                resume_type_val = raw_answers.get("resume_type", old.get("resume_type"))
                resume_link_val = answers.get("resume_link")
                resume_patch = await _resume_field_patch(resume_type_val, resume_link_val)
                if resume_patch:
                    await update_user_answers(
                        telegram_id, resume_patch,
                        allowed_columns=["resume_type", "link_verified"],
                    )

            # Phase 28 (28-07, SU-08, OQ-4): пересчёт БЕЗУСЛОВНЫЙ (не только когда diff задел
            # влияющие поля) — поле не должно протухать при частичном патче. Запись — только
            # если значения реально изменились (D-14: «правка без изменений» остаётся
            # не-событием, тот же принцип, что у diff() выше).
            score_patch = await _score_patch(answers, old.get("event_city"))
            if score_patch and (
                score_patch["score"] != old.get("score")
                or score_patch["is_it_3plus"] != old.get("is_it_3plus")
            ):
                await update_user_answers(
                    telegram_id, score_patch, allowed_columns=["score", "is_it_3plus"]
                )

            # Phase 31 (31-06, D-23/D-24): повторная оценка правил автоотказа по ПОЛНОМУ
            # текущему набору ответов (`answers`, не по патчу) — тем же `_auto_reject_patch`,
            # что и ветка новой заявки (D-07: один класс функции). Место — ПОСЛЕ применения
            # патча и пересчёта балла (answers уже содержит актуальные значения ВСЕХ полей, не
            # только тронутых этим вызовом patch'ем). `event_city`/`participant_type` НЕ входят
            # в `answer_columns()` (метаданные заявки, не шаги анкеты) — добавляем их из `old`
            # явно, иначе `active_rules()` увидит `event_city=None` и потеряет городской скоуп.
            # (`was_auto_rejected` уже вычислен выше, до ветки резаба/ремодерации.)
            eval_answers = {
                **answers,
                "event_city": old.get("event_city"),
                "participant_type": old.get("participant_type"),
            }
            auto_patch = await _auto_reject_patch(telegram_id, eval_answers)
            rejects_again = bool(auto_patch) and auto_patch["status_override"] == "rejected"
            # Одобрение менеджера держится, пока набор правил отказа не вырос.
            # Незаметная правка и правка, после которой правило больше не подходит,
            # не шлют автоотказ и не пишут маркер «сняли отказ». Правило, которого
            # не было на сохранённых ответах, по-прежнему отказывает.
            kept_approval = old.get("status") == "approved"
            if kept_approval and changes and rejects_again:
                prior_patch = await _auto_reject_patch(telegram_id, {
                    **base,
                    "event_city": old.get("event_city"),
                    "participant_type": old.get("participant_type"),
                })
                kept_approval = set(auto_patch["reject_rule_ids"]).issubset(prior_patch.get("reject_rule_ids", ()))

            if rejects_again and not kept_approval:
                # Исход 1 (D-24): правило снова сработало (или впервые — на правке ранее
                # не отклонённой заявки) — тот же отказ, лимита попыток нет;
                # record_auto_reject растит счётчик живой строки журнала.
                column_patch = {
                    "auto_reject_rule_ids": auto_patch["auto_reject_rule_ids"],
                    "auto_rejected_at": auto_patch["auto_rejected_at"],
                    "flagged_rule_ids": auto_patch["flagged_rule_ids"],
                    "auto_rule_note": auto_patch["auto_rule_note"],
                }
                if "rejected_at" in auto_patch:
                    column_patch["rejected_at"] = auto_patch["rejected_at"]
                await update_user_answers(
                    telegram_id, column_patch,
                    allowed_columns=["auto_reject_rule_ids", "auto_rejected_at", "flagged_rule_ids", "auto_rule_note", "rejected_at"],
                )
                status = "rejected"
                auto_rejected = True
                await set_user_status(telegram_id, status)
                from services.applications.reject_journal import record_auto_reject
                await record_auto_reject(
                    telegram_id, auto_patch["reject_rule_ids"], auto_patch["reject_texts"],
                )
                flagged_rule_ids_out = auto_patch["flag_rule_ids"]
            elif was_auto_rejected:
                # Исход 2 (D-23, дефект-фикс ревью): делегат БЫЛ автоотклонён, и повторная
                # оценка больше НЕ отклоняет — статус ВСЕГДА pending, даже если осталось
                # правило-пометка (тогда `auto_patch` здесь truthy, но `status_override` не
                # "rejected") и даже при включённом автоодобрении события: решает человек,
                # оценщик структурно не умеет вернуть "approved" (план 31-01). Раньше живой
                # флаг-рул уводил выполнение в ветку «Пометка» выше и НИКОГДА не доходил сюда —
                # делегат навсегда оставался в статусе "rejected" без пути на модерацию (баг).
                # Колонки автоотказа обнуляются; если пометка ещё держится — её свежие
                # flagged_rule_ids/auto_rule_note пишутся В ТОМ ЖЕ узком UPDATE поверх
                # обнуления, чтобы модератор увидел ОБА бейджа сразу: маркер истории «сменил
                # ответ после автоотказа» (ниже) и пометку правила.
                status = "pending"
                await set_user_status(telegram_id, status)
                clear_patch = {
                    "auto_reject_rule_ids": None, "auto_rejected_at": None,
                    "flagged_rule_ids": None, "auto_rule_note": None,
                }
                if auto_patch:
                    clear_patch["flagged_rule_ids"] = auto_patch["flagged_rule_ids"]
                    clear_patch["auto_rule_note"] = auto_patch["auto_rule_note"]
                    flagged_rule_ids_out = auto_patch["flag_rule_ids"]
                await update_user_answers(
                    telegram_id, clear_patch,
                    allowed_columns=[
                        "auto_reject_rule_ids", "auto_rejected_at", "flagged_rule_ids", "auto_rule_note",
                    ],
                )
                cleared_marker = await _auto_reject_cleared_marker(
                    old.get("auto_reject_rule_ids"), changes,
                )
                await record_answer_history(telegram_id, [cleared_marker], source, season)
            elif kept_approval and old.get("auto_reject_rule_ids"):
                # Старые id остались после человеческого одобрения. Снимаем их без
                # смены статуса и без маркера «rejected → pending».
                quiet_patch = {
                    "auto_reject_rule_ids": None,
                    "auto_rejected_at": None,
                    "auto_rule_note": None,
                    "flagged_rule_ids": None,
                }
                if auto_patch and auto_patch.get("flag_rule_ids"):
                    quiet_patch["flagged_rule_ids"] = auto_patch["flagged_rule_ids"]
                    if not auto_patch.get("reject_rule_ids"):
                        quiet_patch["auto_rule_note"] = auto_patch["auto_rule_note"]
                    flagged_rule_ids_out = auto_patch["flag_rule_ids"]
                await update_user_answers(
                    telegram_id, quiet_patch,
                    allowed_columns=[
                        "auto_reject_rule_ids", "auto_rejected_at", "flagged_rule_ids", "auto_rule_note",
                    ],
                )
            elif auto_patch and not (kept_approval and rejects_again):
                # Исход 3: делегат НЕ был автоотклонён, сработала только пометка (reject_rule_ids
                # пуст — иначе `rejects_again` был бы истинным) — статус не меняется, заявка
                # остаётся на обычной модерации/своём статусе с бейджем.
                column_patch = {
                    "flagged_rule_ids": auto_patch["flagged_rule_ids"],
                    "auto_rule_note": auto_patch["auto_rule_note"],
                }
                await update_user_answers(
                    telegram_id, column_patch,
                    allowed_columns=["flagged_rule_ids", "auto_rule_note"],
                )
                flagged_rule_ids_out = auto_patch["flag_rule_ids"]
            # Исход 4: делегат не был автоотклонён, и правило не сработало вовсе — поведение
            # ветки `edit` байт-в-байт прежнее (auto_patch пуст, was_auto_rejected ложно).
            if old.get("status") == "approved" and status != "approved":
                await _amb_unapproved(telegram_id)
        else:
            resubmit_decision = await _take_resubmit_grant(pre_row)
            if resubmit_decision == "deny":
                await release_reg_draft(telegram_id)
                return _resubmit_denied_result((pre_row or {}).get("status"), mode)
            answers = reg_engine.with_defaults(raw_answers)
            data = dict(answers)
            data["telegram_id"] = telegram_id
            data["username"] = username or "-"
            data["registration_date"] = msk_now().strftime("%Y-%m-%d %H:%M:%S")
            # Phase 5 (D-01): a flow that never saw a party link writes the default explicitly.
            data.setdefault("participant_type", "full")

            # Phase 07.3 (RET-01/RET-02): season/prev_season resolved BEFORE add_user, in its
            # own fail-soft try/except -- a season-resolve error must never lose an
            # already-collected application (T-073-04-07). `_prior_answers` is deliberately
            # NEVER stored in reg_drafts (RESEARCH anti-pattern) -- it only ever arrives here
            # via the chat wrapper's FSM-sourced pseudo-draft; a Mini App draft simply won't
            # have it, so `prior` is `{}` and this whole block is a no-op for that surface.
            prior = raw_answers.get("_prior_answers") or {}
            season = None
            try:
                season = (await get_setting("event_season") or "").strip() or None
                data["season"] = season
                # Квик 260914-k74 (LEAK-01): снимок со сводки («Изменить») несёт маркер
                # `_from_confirm` — это ТЕКУЩИЕ ответы этой же анкеты, а не прошлый сезон.
                # Без этой проверки делегат, просто поправивший поле на сводке, получал
                # «🔁 Повторный: был(а) на прошлом событии» в карточке модерации
                # (handlers/applications/admin_moderation.py, services/applications/applications.py) — настоящий
                # возвращенец (rereg_start / ?start=edit / admin_rereg) маркера не несёт,
                # для него ветка не меняется.
                if prior and not prior.get("_from_confirm"):
                    data["prev_season"] = (prior.get("season") or "").strip() or "legacy"
            except Exception as e:
                logger.error(f"Season resolve failed for {telegram_id}: {e}")
                season = None
                data["season"] = None

            # Квик 27.09: подача без города (обходной вход, приложение) наследует уже известный
            # город заявки — иначе лист/уведомления/`form_completed` уходят без города, а
            # `add_user` его бы и так не затёр (COALESCE), но всё остальное по пути — да.
            if not data.get("event_city"):
                try:
                    _old_row = await get_user(telegram_id)
                    if _old_row and _old_row.get("event_city"):
                        data["event_city"] = _old_row["event_city"]
                except Exception as e:
                    logger.error(f"event_city inherit failed for {telegram_id}: {e}")
            # 01.10: новой подаче без города прежней строки users нет — город добираем из того,
            # что уже известно (черновик -> reg_started -> воронка сезона). Без этого правила
            # автоотказа видели «город не известен» = Москва и московское правило отклоняло
            # анкеты СПб/Тюмени (прод 25.09/27.09).
            if not data.get("event_city"):
                try:
                    from domain.cities import cities_module_on
                    if await cities_module_on():
                        from services.cities.known_city import known_city
                        _known = await known_city(telegram_id)
                        if _known:
                            data["event_city"] = _known
                except Exception as e:
                    logger.error(f"event_city known_city failed for {telegram_id}: {e}")

            # Ночное ревью, находка #4: падение add_user пробрасывается в общий except ниже.
            # Делегат не должен решить, что заявка сохранилась, если строки нет.
            if resubmit_decision == "grant":
                # «Нельзя» без живого исключения уже вернулось выше. Здесь оно есть:
                # гасим до записи. Проигравшая гонка анкету не пишет.
                from services.applications import delegate_overrides
                if not await delegate_overrides.consume_override(
                    telegram_id, delegate_overrides.KIND_RESUBMIT,
                ):
                    await release_reg_draft(telegram_id)
                    return _resubmit_denied_result((pre_row or {}).get("status"), mode)
            try:
                # Отличаем отрицательный ответ от вопроса, которого в анкете не было.
                await add_user({**data, "_natco_add_full": meta.get("natco_second") == "full",
                                "work_status": raw_answers.get("work_status"),
                                "is_ambassador_candidate": raw_answers.get("is_ambassador_candidate")})
            except Exception:
                if resubmit_decision == "grant":
                    try:
                        from services.applications import delegate_overrides
                        await delegate_overrides.restore_override(
                            telegram_id, delegate_overrides.KIND_RESUBMIT,
                        )
                    except Exception:
                        logger.exception("resubmit grant was not restored for %s", telegram_id)
                raise
            if resubmit_decision == "allow":
                # Политика «можно»: живое исключение гасится после записи и не решает исход.
                try:
                    from services.applications import delegate_overrides
                    await delegate_overrides.consume_override(
                        telegram_id, delegate_overrides.KIND_RESUBMIT,
                    )
                except Exception as e:
                    logger.error(f"сбой погашения исключения resubmit для {telegram_id}: {e}")

            if data.get("is_ambassador_candidate"):
                await _amb_form_yes(telegram_id)

            # Quick 260904-aup (D5, «Источник»): узкий UPDATE — тот же приём, которым ниже по
            # этой же функции post_finalize дописывает `resume_url` (не разрастание большого
            # INSERT в add_user). `draft["meta"]` — единственное место, где ещё жив признак
            # «источник — из деп-линка», к моменту delete_reg_draft ниже он исчезнет.
            if (draft.get("meta") or {}).get("source_from_tag"):
                await update_user_answers(
                    telegram_id, {"source_from_tag": 1}, allowed_columns=["source_from_tag"]
                )

            # Phase 28 (28-04, SU-04): resume_type/link_verified — узкий UPDATE, тот же приём.
            _resume_type_val = data.get("resume_type")
            if not _resume_type_val:
                # Режим «Без резюме — только мини-анкета»: способ резюме не выбирался, но
                # мини-профиль заполнен — колонка листа и карточка должны это показать.
                try:
                    from domain.regform.engine import resume_mode
                    if await resume_mode(data.get("event_city")) == "mini":
                        _resume_type_val = "mini"
                except Exception as e:
                    logger.error(f"resume_mode for {telegram_id} failed: {e}")
            resume_patch = await _resume_field_patch(
                _resume_type_val, data.get("resume_link")
            )
            if resume_patch:
                await update_user_answers(
                    telegram_id, resume_patch, allowed_columns=["resume_type", "link_verified"]
                )

            # Phase 28 (28-07, SU-08, OQ-4): узкий UPDATE, тот же приём, что resume_type/
            # link_verified/source_from_tag выше — большой INSERT в add_user не трогаем
            # (RESEARCH Anti-Pattern).
            score_patch = await _score_patch(data, data.get("event_city"))
            if score_patch:
                await update_user_answers(
                    telegram_id, score_patch, allowed_columns=["score", "is_it_3plus"]
                )

            app_city = data.get("event_city")
            reg_mode = await get_setting_typed_for_city("registration_mode", app_city)
            full_setting = await get_setting_typed_for_city("full_approval", app_city)
            short_setting = await get_setting_typed_for_city("short_approval", app_city)
            party_setting = await get_setting_typed_for_city("party_approval", app_city)
            status = reg_engine.decide_status(
                reg_mode, full_setting, short_setting,
                participant_type=data.get("participant_type", "full"),
                party_setting=party_setting,
            )
            try:
                await set_user_status(telegram_id, status)
            except Exception as e:
                logger.error(f"Failed to set status for {telegram_id}: {e}")

            # Phase 31 (31-06, D-14 фазы): оценка правил автоотказа — ПОСЛЕ decide_status/
            # set_user_status и после того, как add_user уже сохранил ВСЕ ответы делегата
            # (заявка принимается ЦЕЛИКОМ, ни один вопрос анкеты не пропускается) — и только
            # теперь правило может её отклонить. Данные — синхронно, здесь; эффекты делегату/
            # менеджеру/лист — в post_finalize (Pattern 4 «данные синхронно, эффекты async»).
            auto_patch = await _auto_reject_patch(telegram_id, data)
            if auto_patch:
                column_patch = {
                    "auto_reject_rule_ids": auto_patch["auto_reject_rule_ids"],
                    "auto_rejected_at": auto_patch["auto_rejected_at"],
                    "flagged_rule_ids": auto_patch["flagged_rule_ids"],
                    "auto_rule_note": auto_patch["auto_rule_note"],
                }
                if "rejected_at" in auto_patch:
                    column_patch["rejected_at"] = auto_patch["rejected_at"]
                await update_user_answers(
                    telegram_id, column_patch,
                    allowed_columns=["auto_reject_rule_ids", "auto_rejected_at", "flagged_rule_ids", "auto_rule_note", "rejected_at"],
                )
                flagged_rule_ids_out = auto_patch["flag_rule_ids"]
                if auto_patch["status_override"] == "rejected":
                    status = "rejected"
                    auto_rejected = True
                    await set_user_status(telegram_id, status)
                    from services.applications.reject_journal import record_auto_reject
                    await record_auto_reject(
                        telegram_id, auto_patch["reject_rule_ids"], auto_patch["reject_texts"],
                    )
                else:
                    # Дефект (найден ревью): чистая пометка (reject_rule_ids пуст, гейт
                    # `_auto_reject_patch` гарантирует непустой flag_rule_ids в этой ветке) НЕ
                    # отклоняет — но и не имеет права проскочить дальше на автоодобрение. По
                    # тому же принципу, что D-23 у снятия автоотказа в правке (решает человек,
                    # оценщик структурно не умеет вернуть "approved"): помеченная правилом
                    # заявка всегда уходит на ручную модерацию, даже если `full_approval`/
                    # `short_approval`/`party_approval` события — "auto". Без этого `status`
                    # остаётся тем, что вернул decide_status выше (может быть "approved"), и
                    # ветка автоприёма в конце post_finalize отправляет делегату «заявка
                    # принята», а бейдж пометки никто из менеджеров не видит.
                    if status != "pending":
                        status = "pending"
                        await set_user_status(telegram_id, status)

            # Phase 32 (32-05, D-20): путь `full_approval=auto`/`short_approval=auto`/
            # `party_approval=auto` — единственное место, где заявка становится `approved`
            # МИМО и claim_approve, и claim_approve_all_with_credits (32-RESEARCH.md,
            # Pitfall 2: единого шва «заявку одобрили» в проекте нет). `status` здесь уже
            # финальный (после decide_status и всей ветки автоотказа выше). try/except
            # отдельно от самого одобрения — сбой начисления не имеет права откатить уже
            # записанный статус (T-32-05-05).
            if status == "approved":
                try:
                    from services.amb.amb_journal import on_invitees_approved
                    await on_invitees_approved([telegram_id])
                except Exception as e:
                    logger.error(f"on_invitees_approved failed for {telegram_id}: {e}")
            else:
                # Переподача одобренного делегата (новая анкета поверх строки) — одобрения
                # больше нет, место амбассадора без пакета снимается. Новому — no-op.
                await _amb_unapproved(telegram_id)

            try:
                await record_reg_event(
                    telegram_id, "form_completed",
                    event_city=data.get("event_city"), season=season,
                )
            except Exception as e:
                logger.error(f"record_reg_event(form_completed) failed for {telegram_id}: {e}")

            try:
                await clear_reg_started(telegram_id)
            except Exception as e:
                logger.error(f"Failed to clear reg_started for {telegram_id}: {e}")

            if prior and season and (prior.get("season") or "").strip() != season:
                try:
                    await reset_payment_for_new_season(telegram_id)
                except Exception as e:
                    logger.error(f"reset_payment_for_new_season failed for {telegram_id}: {e}")

        await delete_reg_draft(telegram_id)
        if mode == "new":
            # Город и сезон из той же записи, что и у form_completed.
            await _note_registration_saved(
                telegram_id, mode, status, auto_rejected, draft, data, season=season,
            )
    except Exception as e:
        logger.warning(f"finalize_data failed for {telegram_id}, releasing draft claim: {e}")
        await release_reg_draft(telegram_id)
        raise

    return {
        "status": status,
        "mode": mode,
        "changed_columns": changed_columns,
        "remoderated": remoderated,
        "resubmitted": resubmitted,
        "resume_file_id": answers.get("resume_file_id"),
        "resume_file_name": answers.get("resume_file_name"),
        # Phase 31 (31-06): хвостовые ключи — существующие вызывающие их просто не читают.
        "auto_rejected": auto_rejected,
        "flagged_rule_ids": flagged_rule_ids_out,
        "resubmit_denied": False,
    }


def _resume_file_stem(full: dict, telegram_id: int, mode: str = "full") -> str:
    from handlers.registration import _resume_file_stem as _stem
    return _stem({**full, "telegram_id": telegram_id}, mode=mode)


async def _resume_filename_mode() -> str:
    """Phase 28 (28-09, SU-10, Pitfall 4): реестровый тумблер `resume_filename_short_mode`
    (enum on/off, дефолт "off" — прежнее имя байт-в-байт) -> режим `_resume_file_stem`.
    Читается ЗДЕСЬ (async-вызывающий), не самой `_resume_file_stem` — она остаётся чистой
    sync-функцией без обращений к БД."""
    return "id" if await get_setting_typed("resume_filename_short_mode") == "on" else "full"


def _column_label(column: str) -> str:
    step = reg_engine.column_to_step(column)
    if step:
        label = REG_LABELS.get(f"reg_q_{step}")
        if label:
            return label
    if column in ("resume_file_id", "resume_file_name", "resume_text"):
        return REG_LABELS.get("reg_q_resume", "Резюме")
    return column


def _edited_note(changed_columns: list[str], edited_at: str | None) -> str:
    """D-16: строка для колонки «Детали» — «✏️ Изменена дд.мм (поля: ...)», человеческие
    подписи полей из REG_LABELS (через reg_engine.column_to_step), без новых колонок листа."""
    date_part = ""
    if edited_at:
        try:
            date_part = datetime.strptime(str(edited_at), "%Y-%m-%d %H:%M:%S").strftime("%d.%m")
        except ValueError:
            date_part = str(edited_at)
    note = "✏️ Изменена"
    if date_part:
        note += f" {date_part}"
    labels = ", ".join(_column_label(c) for c in changed_columns)
    if labels:
        note += f" (поля: {labels})"
    return note


def full_application_messages(
    user: dict, *, detail: bool = False, city_heading: str = FORUM_CITY_LABEL,
) -> list[str]:
    """Все заполненные ответы, включая длинные. Экранируем уже после разбивки."""
    from domain.regform.moderation_card import CARD_STEPS, card_answers

    uid = user["telegram_id"]
    heading = "📄 Полная анкета" if detail else f"Новая регистрация · {uid}"
    lines = [heading, str(user.get("full_name") or "-")]
    for key, label in (("username", "Telegram"), ("event_city", city_heading),
                       ("participant_type", "Тип заявки"), ("season", "Сезон")):
        if detail and key == "participant_type":
            from services.applications.applications import TRACK_LABELS
            track = TRACK_LABELS.get(user.get(key))
            if track:
                lines.append(track)
            continue
        if user.get(key) not in (None, "", "-"):
            lines.append(f"{label}: {user[key]}")
    if user.get("status") == "pending" and not detail:
        lines.append("⏳ Ожидает одобрения (/admin → Заявки)")
    steps = [key for key in CARD_STEPS if key != "work_status" or user.get("work_status") is not None]
    lines.extend(f"{label}: {value}" for label, value in card_answers(user, steps, None))
    if user.get("is_ambassador_candidate") == 0:
        lines.append("Амбассадор: Нет")
    if user.get("resume_file_id"):
        lines.append(
            "📎 Файл доступен по кнопке «Резюме» в карточке."
            if detail
            else "Резюме приложено файлом. Откройте карточку заявки."
        )
    parts = []
    chunk = []
    size = 0
    for char in "\n".join(lines):
        escaped = html.escape(char, quote=False)
        width = max(len(escaped), 2 if ord(char) > 0xffff else 1)
        if size + width > 3900:
            parts.append("".join(chunk))
            chunk = [f"Анкета · {uid} (продолжение)\n"]
            size = len(chunk[0])
        chunk.append(escaped)
        size += width
    parts.append("".join(chunk))
    return parts


async def full_application_messages_for_event(user: dict, *, detail: bool = False) -> list[str]:
    city = user.get("event_city")
    if city in (None, "", "-"):
        return full_application_messages(user, detail=detail)
    return full_application_messages(
        {**user, "event_city": await city_label(city)},
        detail=detail, city_heading=await event_city_heading(),
    )


def _new_admin_text(full: dict, status: str) -> str:
    """Дословный перенос текста уведомления менеджерам о НОВОЙ заявке из прежней
    `finalize_registration` (тот же формат, та же экранировка)."""
    safe_name = html.escape(str(full.get("full_name") or "-"))
    safe_username = html.escape(str(full.get("username") or "-"))
    admin_text = (
        f"\U0001f195 <b>Новая регистрация!</b>\n"
        f"\U0001f464 {safe_name} ({safe_username})"
    )
    if status == "pending":
        admin_text += "\n⏳ Ожидает одобрения (/admin → Заявки)"
    if full.get("local_committee") and full["local_committee"] != "-":
        admin_text += f"\n\U0001f3e2 {html.escape(str(full['local_committee']))}"
    if full.get("position") and full["position"] != "-":
        admin_text += f"\n\U0001f454 {html.escape(str(full['position']))}"
    if full.get("age"):
        admin_text += f"\n\U0001f382 {full['age']}"
    safe_source = html.escape(str(full.get("source") or "-"))
    if safe_source != "-":
        admin_text += f"\n\U0001f4dd {safe_source}"
    return admin_text


def _edit_admin_text(full: dict, resubmitted: bool) -> str:
    """D-10/D-12: уведомление менеджерам «как о новой заявке» при повторной подаче
    отклонённой анкеты или при включённой повторной модерации. Обычная правка (ни то ни
    другое) уведомления не вызывает вовсе (D-14) — эта функция для неё не зовётся."""
    safe_name = html.escape(str(full.get("full_name") or "-"))
    safe_username = html.escape(str(full.get("username") or "-"))
    heading = (
        "\U0001f501 <b>Повторная подача анкеты!</b>" if resubmitted
        else "✏️ <b>Анкета изменена — снова на модерации</b>"
    )
    return f"{heading}\n\U0001f464 {safe_name} ({safe_username})"


def _auto_reject_admin_text(full: dict, reject_texts: list, rule_name: str | None = None) -> str:
    """D-17: короткое уведомление менеджерам об автоотказе — «🤖 Автоотказ: ФИО (ник) —
    правило «...»». Подпись — имя правила, которое задал менеджер (`rule_name`, читается из
    живого правила); без имени или если правило уже удалено — первое предложение первого
    сработавшего текста, обрезка
    до 60 символов, тот же приём, что `services.applications.reject_journal._rule_label` (журнал не хранит
    отдельного поля «имя правила» в снимке — своя копия здесь, тот модуль aiogram-free и не
    импортирует приватные имена соседа)."""
    safe_name = html.escape(str(full.get("full_name") or "-"))
    safe_username = html.escape(str(full.get("username") or "-"))
    first = (rule_name or "").strip() or (reject_texts[0] if reject_texts else "").strip()
    for sep in (() if (rule_name or "").strip() else (".", "!", "?")):
        idx = first.find(sep)
        if idx != -1:
            first = first[: idx + 1]
            break
    if len(first) > 60:
        first = first[:57].rstrip() + "…"
    safe_label = html.escape(first or "-")
    return f"🤖 <b>Автоотказ:</b> {safe_name} ({safe_username}) — правило «{safe_label}»"


async def _first_rule_name(full: dict) -> str | None:
    """Имя первого сработавшего правила из живой строки `reject_rules`; None — имени нет,
    правило удалено или id не разобрать (тогда подпись строится из текста отказа)."""
    from database.db import get_reject_rule

    try:
        rule_ids = json.loads(full.get("auto_reject_rule_ids") or "[]") or []
        rule = await get_reject_rule(rule_ids[0]) if rule_ids else None
    except Exception:
        return None
    return str((rule or {}).get("name") or "").strip() or None


async def _resolve_update_tab(event_city: str | None, participant_type: str | None) -> str | None:
    """Имя вкладки для `update_row_by_id` — тот же маршрут, что и append при регистрации
    (`city_row_tab`), с фоллбэком на party/short вкладку ПО УМОЛЧАНИЮ, когда `city_row_tab`
    вернул `None` (в append-пути `None` там означает «используй дефолтный аппендер трека»,
    а не «главный лист» — для party/short это РАЗНЫЕ вкладки, не главный лист)."""
    from handlers.registration import PARTY_SHEET_TAB_DEFAULT, SHORT_SHEET_TAB_DEFAULT, city_row_tab

    tab = await city_row_tab(event_city, participant_type)
    if tab is not None:
        return tab
    if reg_engine._is_party_track(participant_type):
        return await get_setting("party_sheet_tab") or PARTY_SHEET_TAB_DEFAULT
    if reg_engine._is_short_track(participant_type):
        return await get_setting("short_sheet_tab") or SHORT_SHEET_TAB_DEFAULT
    return None


async def resolve_delegate_text(
    mode: str, *, remoderated: bool = False, resubmitted: bool = False,
    event_city: str | None = None,
) -> str | None:
    """Текст-подтверждение делегату для режима `edit` (D-10/D-12) — общая точка правды для
    чата и будущего веб-финала Mini App. Режим `new` возвращает `None` намеренно:
    `finalize_registration` резолвит `reg_complete_text` сама (сохраняет свой собственный
    try/except-фоллбэк на глобальный текст при сбое резолвера — дублировать его здесь незачем
    и рискованно расходиться с ним)."""
    if mode != "edit":
        return None
    if resubmitted:
        key, default = "reg_form_resubmit_heading_text", "Заявка отправлена заново"
    elif remoderated:
        key, default = "reg_form_edited_pending_heading_text", "Анкета снова на проверке"
    else:
        key, default = "reg_form_edited_heading_text", "Изменения отправлены"
    try:
        return await get_setting_for_city(key, event_city) or default
    except Exception as e:
        logger.error(f"resolve_delegate_text({key}) failed: {e}")
        return default


async def _registration_sheet_payload(full: dict, city: str | None) -> tuple[list, list]:
    """Project onto one live header, verified by update_row_by_id before any write."""
    from handlers.registration import _sheet_headers_fn, PARTY_SHEET_COLUMNS
    from handlers.reg.reg_schema import _sheet_kind, _sheet_value_map, with_sheet_cells

    track = full.get("participant_type")
    headers = await _sheet_headers_fn(track)(city)
    data = await with_sheet_cells(full)
    if _sheet_kind(track) == "party":
        values = {label: fn(data) for label, _, fn in PARTY_SHEET_COLUMNS}
    else:
        values = _sheet_value_map(data)
    return headers, [values[h] for h in headers]


async def write_sheet_row(telegram_id: int, full: dict, mode: str) -> None:
    """Строка анкеты в Google-листе: обновить на месте, если есть, иначе дописать (`mode="new"` —
    во вкладку города/трека, `"edit"` — во вкладку обновления). Вынесено из `post_finalize` без
    изменения поведения — тем же маршрутом пишет строку и регистрация на месте
    (`services.forum.onsite_reg.after_onsite_approved`). Fail-soft: сбой листа только логируется."""
    from handlers.registration import (
        _sheet_dispatch, append_to_named_sheet, city_row_tab,
    )
    from handlers.reg.reg_schema import sheet_city_code
    from services.sheets.sheets import update_row_by_id

    try:
        _, append_fn = _sheet_dispatch(full.get("participant_type"))
        # Phase 25 (CITYQ-03): резолвим город ОДИН раз на путь (не по разу на ветку
        # new/edit) — sheet_city_code и city_row_tab/_resolve_update_tab построены на
        # одних и тех же трёх ранних выходах (инвариант зафиксирован докстрингом
        # sheet_city_code), сверять их результат друг с другом не нужно.
        city = await sheet_city_code(full.get("event_city"))
        headers, row = await _registration_sheet_payload(full, city)
        # Инцидент 13.09: mode="new" описывает ПУТЬ анкеты (обычная регистрация ИЛИ
        # повторная подача — отклонённый после /start, делегат прошлого сезона
        # is_returning_row, человек после /delete_user), а НЕ факт отсутствия строки в
        # таблице. Старый код аппендил всегда для mode="new" — три источника повторной
        # подачи копили дубли по ID (в листе МСК до 5 на делегата). Теперь наличие строки
        # спрашиваем у самой таблицы: сначала update_row_by_id в ту же вкладку, куда ушёл
        # бы append (_resolve_update_tab повторяет маршрут city_row_tab), и только если
        # строки там нет — append. Старая строка делегата на ДРУГОЙ вкладке (главный лист
        # для легаси-строк до разбивки по городам, или прежний город) находится и правится
        # на месте сама (координатор 25.09, см. sheets.update_row_by_id's docstring) — но
        # ТОЛЬКО если её шапка совпадает с шапкой этой строки; откат на чужую вкладку вслепую
        update_tab = await _resolve_update_tab(full.get("event_city"), full.get("participant_type"))
        found = await update_row_by_id(update_tab, telegram_id, row, expected_header=headers)
        if not found:
            if mode == "new":
                tab = await city_row_tab(full.get("event_city"), full.get("participant_type"))
                if tab is None:
                    await append_fn(row)
                else:
                    await append_to_named_sheet(tab, row, headers)
            else:
                if update_tab is None:
                    await append_fn(row)
                else:
                    await append_to_named_sheet(update_tab, row, headers)
    except Exception as e:
        logger.error(f"Failed to write sheet row for {telegram_id}: {e}")


async def post_finalize(
    bot,
    telegram_id: int,
    mode: str,
    *,
    changed_columns: list | None = None,
    remoderated: bool = False,
    resubmitted: bool = False,
    resume_file_id: str | None = None,
    resume_file_name: str | None = None,
    resume_text: str | None = None,
) -> None:
    """Хвост финала: Nextcloud (резюме) -> Sheets (append для `new`, `update_row_by_id` для
    `edit`) -> уведомление менеджерам по capability -> приветственный скрипт при auto-approve.
    Зовётся и ботом напрямую (сразу после `finalize_data`), и джобой очереди по kind
    `reg_finalized`/`reg_edited` (`services/infra/miniapp_outbox.py`) — один и тот же журнал вызовов
    Sheets/уведомлений для обеих поверхностей (T-21-02, Task 3 acceptance)."""
    from handlers.registration import _normalize_channel_ref, approve_user, is_subscribed
    from services.registration.nextcloud import upload_resume, upload_text_resume

    resume_url = None
    if resume_file_id:
        try:
            stem_mode = await _resume_filename_mode()
            stem = _resume_file_stem(await get_user(telegram_id) or {}, telegram_id, mode=stem_mode)
            ext = os.path.splitext(resume_file_name or "")[1]
            resume_url = await asyncio.wait_for(
                upload_resume(bot, resume_file_id, f"{stem}{ext}"), timeout=20
            )
        except Exception as e:
            logger.error(f"Nextcloud resume upload failed for {telegram_id}: {e}")
    elif resume_text and reg_engine.is_resume_fork_code(resume_text):
        # Квик 27.09: код кнопки развилки («mini», «link»…) — не резюме, в облако не льём.
        logger.warning(f"post_finalize: у делегата {telegram_id} вместо резюме код кнопки развилки, не выгружаем")
    elif resume_text:
        try:
            stem_mode = await _resume_filename_mode()
            stem = _resume_file_stem(await get_user(telegram_id) or {}, telegram_id, mode=stem_mode)
            resume_url = await asyncio.wait_for(
                upload_text_resume(resume_text, f"{stem}.txt"), timeout=20
            )
        except Exception as e:
            logger.error(f"Nextcloud text resume upload failed for {telegram_id}: {e}")
    if resume_url:
        await update_user_answers(telegram_id, {"resume_url": resume_url}, allowed_columns=["resume_url"])

    full = await get_user(telegram_id) or {}
    if mode == "edit" and changed_columns:
        full = dict(full)
        full["_edited_note"] = _edited_note(changed_columns, full.get("edited_at"))

    # D-14 / plan behavior #3: правка без фактических изменений не трогает Sheets вовсе — не
    # только не пишет диф, но и не делает лишний update-запрос впустую.
    touches_sheet = mode == "new" or bool(changed_columns)
    if touches_sheet:
        await write_sheet_row(telegram_id, full, mode)

    # Phase 31 (31-06, D-21/D-22/D-25): ветка автоотказа — сообщение делегату, строка
    # application_decisions с сентинелом, снимок текстов правил. Мод-агностична (не завязана
    # на `mode`): правка, снявшая правило и сработавшая заново (план 31-06, задача 3), даёт тот
    # же эффект, что и новая заявка.
    #
    # Гейт идемпотентности (T-31-06-03): ветка выполняется, только если у делегата ЕСТЬ
    # непустой `auto_reject_rule_ids` И последнее НЕ отменённое решение делегата — НЕ уже
    # отправленный автоотказ ЭТОЙ ЖЕ волны (сравнение `decided_at` живой строки
    # `application_decisions` с `users.auto_rejected_at`). Хвост финала зовётся и ботом
    # напрямую, и джобой очереди Mini App — при ретрае повторный вызов не имеет права отправить
    # делегату второе сообщение об отказе.
    is_new_auto_reject = False
    auto_reject_texts: list = []
    if full.get("auto_reject_rule_ids"):
        from database.db import get_last_application_decision, get_live_auto_reject_log_entry
        from services.applications.reject_journal import AUTO_DECIDED_BY

        auto_rejected_at = full.get("auto_rejected_at")
        last_decision = await get_last_application_decision(telegram_id)
        already_sent = bool(
            last_decision
            and last_decision.get("decision") == "rejected"
            and last_decision.get("decided_by") == AUTO_DECIDED_BY
            and auto_rejected_at
            and (last_decision.get("decided_at") or "") >= auto_rejected_at
        )
        if not already_sent:
            is_new_auto_reject = True
            # Снимок текстов правил берётся из ЖИВОЙ строки журнала (её записала задача 1), не
            # пересчитывается повторной оценкой — тексты правила могли измениться между
            # подачей и хвостом (сам журнал хранит их снимком на момент срабатывания).
            entry = await get_live_auto_reject_log_entry(telegram_id)
            if entry and entry.get("reject_texts"):
                try:
                    auto_reject_texts = json.loads(entry["reject_texts"]) or []
                except (TypeError, ValueError) as exc:
                    logger.error(
                        f"post_finalize: битый снимок reject_texts в журнале {telegram_id}: {exc}"
                    )

    if is_new_auto_reject:
        try:
            from services.i18n.i18n import context as _i18n_context, tr as _i18n_tr
            from services.applications.application_effects import apply_decision_effects
            from services.applications.applications import record_decision
            from services.applications.reject_journal import AUTO_DECIDED_BY

            lang, tr_map = await _i18n_context(telegram_id)
            # D-25/Pitfall 5: перевод ЗДЕСЬ, а не в reject_message_text — та функция уже имеет
            # существующего вызывающего (ручной отказ), которому перевод причины НЕ нужен
            # (свободный текст менеджера вне делегатского корпуса). Тексты правил — governed
            # corpus (D-25), переводятся так же, как остальной делегатский текст: перевод есть
            # -> он; перевода нет -> русский текст, никогда не пустота.
            reason = (
                "\n\n".join(_i18n_tr(t, lang, tr_map) for t in auto_reject_texts)
                if auto_reject_texts else None
            )
            # sheet=False: строка листа уже записана выше в этом же вызове.
            await apply_decision_effects(bot, telegram_id, "rejected", reason, notify=True, sheet=False)
            # effects_already_sent=True — без него один из двух сметателей application_
            # decisions отправит делегату отказ ВТОРОЙ раз (тот же приём, что бот-путь ручного
            # отказа). decided_at = auto_rejected_at (та же метка) — идемпотентность выше
            # сравнивает именно эти два значения на равенство при ретрае.
            decided_at_dt = datetime.strptime(
                full["auto_rejected_at"], "%Y-%m-%d %H:%M:%S",
            )
            await record_decision(
                telegram_id, "rejected", reason, AUTO_DECIDED_BY, decided_at_dt,
                effects_already_sent=True,
            )
        except Exception as e:
            logger.error(f"Auto-reject effects failed for {telegram_id}: {e}")

    status = full.get("status")
    if mode == "new":
        notify_admins = status == "approved" or (
            status == "pending" and await get_setting_typed_for_city(
                "pending_notify_mode", full.get("event_city"),
            ) == "instant"
        ) or (status == "rejected" and is_new_auto_reject)
        if status == "rejected" and is_new_auto_reject:
            admin_text = _auto_reject_admin_text(full, auto_reject_texts, await _first_rule_name(full))
        else:
            admin_text = _new_admin_text(full, status) if notify_admins else None
    else:
        # D-14: обычная правка НЕ уведомляет менеджеров — только пометка в карточке/«Детали».
        notify_admins = remoderated or resubmitted
        admin_text = _edit_admin_text(full, resubmitted) if notify_admins else None

    if config.ADMIN_IDS and notify_admins and admin_text:
        # Квик 260916: ЕДИНСТВЕННАЯ дверь уведомления менеджерам о поданной анкете — и для
        # чата, и для Mini App (её submit приезжает сюда же через miniapp_outbox). Режим
        # «каждую отдельно / пачкой» и маршрутизация по городу живут в services/reg_digest.py;
        # прямой notify_by_capability отсюда убран намеренно — иначе настройка режима молча
        # перестала бы действовать на одном из двух путей. `is_new` отделяет НОВУЮ заявку
        # (может уйти пачкой) от правки/переподачи (всегда сразу: это не «новая заявка», и
        # менеджеру нужен текст «что изменилось», а не строчка в счётчике).
        from services.reg_digest import notify_application  # локальный импорт, как соседи
        await notify_application(
            bot, telegram_id=telegram_id, admin_text=admin_text,
            city_raw=full.get("event_city"), is_new=(mode == "new"),
            auto_rejected=(status == "rejected" and is_new_auto_reject),
        )

    # HG-01: subscription flag persisted AFTER the row definitely exists (fail-soft + fail-open).
    try:
        sub_channel = _normalize_channel_ref(await get_setting("contact_tg"))
        if sub_channel is not None:
            sub_result = await is_subscribed(bot, sub_channel, telegram_id)
            if sub_result is not None:
                await set_user_subscribed(telegram_id, sub_result)
    except Exception as e:
        logger.warning(f"Subscription persist skipped for {telegram_id}: {e}")

    if mode == "new" and status == "approved":
        # Quick 260904-3vm (E2): статус решён ЗДЕСЬ, сразу на подаче — значит модерации не
        # было (иначе status был бы "pending", а approve_user на одобрение позвал бы отдельный
        # путь менеджера — services/applications/applications.py/admin_moderation.py). Делегат читает
        # «заявка принята», а не «прошёл отбор» — отбора не было. Покрывает и чат, и Mini App
        # (submit из приложения приходит сюда же через outbox reg_finalized).
        send_err = await approve_user(bot, telegram_id, auto_approved=True)
        # Учёт доставки и для автоодобрения на подаче — мимо apply_decision_effects: именно
        # этот путь дал 38 одобренных без письма (инцидент 06.09), «Сверить с БД» должна их видеть.
        from services.applications.application_effects import _record_delivery_fail_soft
        await _record_delivery_fail_soft(
            telegram_id, "approved", "failed" if send_err else "delivered", send_err,
        )
        # Краткая анкета уже одобрена. Письмо решения могло уйти внутри approve_user
        # и захватить чек-лист; если ушло в оплату — чек-лист уходит здесь. Флаг не даёт дважды.
        from services.registration.checklist_send import send_manager_checklist
        await send_manager_checklist(bot, telegram_id)


async def derive_edit_facts(telegram_id: int, full: dict) -> tuple[list, bool, bool]:
    """(changed_columns, remoderated, resubmitted) для `kind=reg_edited`, разобранного из
    очереди (T-21-08: payload несёт только `telegram_id`, НЕ ответы анкеты — эти факты уже
    записаны `finalize_data` в `reg_answer_history`/`users.status`, здесь их только читаем).

    `finalize_data` пишет РОВНО ОДНУ запись истории для обычной правки (поля) и ДВЕ для
    повторной подачи отклонённой (поля, затем отдельно маркер `{"column": "status", "old":
    "rejected", ...}` — тот же приём, что уже умеет распознавать `admin_moderation.py::
    _edit_badges_for`, план 21-07). `remoderated` не пишется отдельным маркером — выводится
    из того, что статус стал `pending` при непустом diff и это НЕ повторная подача."""
    from database.db import get_answer_history

    history = await get_answer_history(telegram_id, limit=2)
    changed_columns: list[str] = []
    resubmitted = False
    for row in history:
        changes = row.get("changes") or []
        if any(c.get("column") == "status" and c.get("old") == "rejected" for c in changes):
            resubmitted = True
            continue
        if not changed_columns:
            changed_columns = [c["column"] for c in changes if c.get("column")]
    remoderated = (not resubmitted) and full.get("status") == "pending" and bool(changed_columns)
    return changed_columns, remoderated, resubmitted


async def _apply_resume_url(telegram_id: int, full: dict, url: str | None) -> None:
    """Общий хвост записи ссылки на резюме: узкий UPDATE `resume_url` в `users` + обновление
    ячейки «Резюме (ссылка)» в Google Sheets той же `update_row_by_id`. Используется и
    моментальной догрузкой из Mini App (`handle_resume_upload`), и фоновой джобой повтора
    (`retry_pending_resume_uploads`), и очисткой дропзоны резюме в Mini App
    (`miniapp/routers/form.py::draft_patch`, квик 260915-4mv, `url=None`) — единый путь,
    чтобы поведение (какая ячейка листа обновляется, какая вкладка резолвится) не расходилось
    между вызывающими. `url=None` пишет `NULL` в `users.resume_url` и «-» в ячейку листа
    (`row_fn` уже умеет рендерить пустую ссылку) — файл в Некстклауде при этом НЕ удаляется,
    ссылка просто перестаёт где-либо отображаться (гигиена хранилища — отдельная тема).
    Сбой Sheets — `logger.error`, без проброса: ссылка в БД уже обновлена, лист догонит
    «Синхронизацией» (та же дисциплина, что и раньше в `handle_resume_upload`)."""
    from handlers.reg.reg_schema import sheet_city_code
    from services.sheets.sheets import update_row_by_id

    await update_user_answers(telegram_id, {"resume_url": url}, allowed_columns=["resume_url"])
    try:
        city = await sheet_city_code(full.get("event_city"))
        headers, row = await _registration_sheet_payload({**full, "resume_url": url}, city)
        tab = await _resolve_update_tab(full.get("event_city"), full.get("participant_type"))
        await update_row_by_id(tab, telegram_id, row, expected_header=headers)
    except Exception as e:
        logger.error(f"Failed to update resume cell for {telegram_id}: {e}")


async def handle_resume_upload(bot, telegram_id: int, file_id: str, filename: str | None) -> None:
    """kind=`reg_resume_upload` (D-05, Pattern 5): резюме, прикреплённое в Mini App — Nextcloud,
    запись `resume_url` узким UPDATE, обновление ячейки «Резюме (ссылка)» той же
    `update_row_by_id` (через `_apply_resume_url`), копия файла делегату в чат (подпись —
    `miniapp_upload_caption_resume`, тот же приём, что и у копии сдачи геймы, план 19-05)."""
    from services.registration.nextcloud import upload_resume

    full = await get_user(telegram_id) or {}
    try:
        stem_mode = await _resume_filename_mode()
        stem = _resume_file_stem(full, telegram_id, mode=stem_mode)
        ext = os.path.splitext(filename or "")[1]
        url = await asyncio.wait_for(upload_resume(bot, file_id, f"{stem}{ext}"), timeout=20)
    except Exception as e:
        logger.error(f"Nextcloud resume upload (miniapp) failed for {telegram_id}: {e}")
        url = None

    if url:
        await _apply_resume_url(telegram_id, full, url)

    try:
        caption = await get_setting("miniapp_upload_caption_resume") or "\U0001f4ce Резюме получено"
        await bot.send_document(telegram_id, file_id, caption=caption)
    except Exception as e:
        logger.error(f"Failed to forward resume copy to {telegram_id}: {e}")


# Quick 260907-4ai (P0 SkillUp5): строки, чей файл Telegram уже не отдаёт («file not found» /
# «wrong file_id»), помечаются здесь на время жизни ПРОЦЕССА, чтобы очередь ретрая не крутилась
# вечно — перезапуск бота сбрасывает пометку намеренно (файл мог вернуться, а не только
# отвалиться навсегда).
_resume_retry_dead: set[int] = set()

# Финал грузит резюме под `asyncio.wait_for(timeout=20)` — строка моложе двух минут может быть
# ещё «в полёте» там; трогать её ретраем рано (двойная параллельная загрузка одного файла).
_RESUME_RETRY_MIN_AGE_MINUTES = 2


async def retry_pending_resume_uploads(bot, limit: int = 20) -> int:
    """Interval-джоба (services/scheduler.py::resume_upload_retry_job): резюме, не улетевшее в
    Nextcloud на финале (облако лежало/таймаут) — догружается сюда без участия делегата и
    менеджера. Делегату НИЧЕГО не шлём (в отличие от `handle_resume_upload` — там копия файла
    в чат уместна, потому что делегат только что сам её прислал; здесь же файл был прислан
    давно, повторное сообщение было бы для него неожиданным).

    Гейт ДО любого обращения к БД и боту — на стендах без настроенного Nextcloud (например
    тестовый стенд) тик джобы не стоит ни одного запроса."""
    from services.registration.nextcloud import _resume_max_bytes, is_configured, upload_resume, upload_text_resume

    if not is_configured():
        return 0

    cutoff = (
        msk_now() - timedelta(minutes=_RESUME_RETRY_MIN_AGE_MINUTES)
    ).strftime("%Y-%m-%d %H:%M:%S")
    rows = await get_resume_upload_backlog(cutoff, limit)
    if not rows:
        return 0
    # Тумблер не меняется посреди одного тика джобы — читаем один раз на прогон, тот же
    # приём, что `kb`/`text` в nudge_incomplete_registrations (services/scheduler.py).
    stem_mode = await _resume_filename_mode()

    done = 0
    for row in rows:
        tid = row["telegram_id"]
        if tid in _resume_retry_dead:
            continue
        try:
            stem = _resume_file_stem(row, tid, mode=stem_mode)
            url = None
            file_id = row.get("resume_file_id")
            if file_id:
                try:
                    tg_file = await bot.get_file(file_id)
                except Exception as e:
                    text = str(e).lower()
                    if "file not found" in text or "wrong file_id" in text:
                        logger.warning(f"resume_upload_retry: файл делегата {tid} больше недоступен в Telegram")
                        _resume_retry_dead.add(tid)
                        continue
                    raise
                # Файл больше лимита облако не примет никогда (upload_resume вернёт None
                # каждый тик) — помечаем, как и недоступный файл, чтобы не шуметь в логах
                # каждые N минут одной и той же строкой.
                size = getattr(tg_file, "file_size", None)
                if size is not None and size > _resume_max_bytes():
                    logger.warning(f"resume_upload_retry: файл делегата {tid} больше лимита размера, пропускаем")
                    _resume_retry_dead.add(tid)
                    continue
                ext = os.path.splitext(tg_file.file_path or "")[1] or ".pdf"
                url = await asyncio.wait_for(upload_resume(bot, file_id, f"{stem}{ext}"), timeout=20)
            elif row.get("resume_text") and reg_engine.is_resume_fork_code(row["resume_text"]):
                # Квик 27.09: код кнопки развилки вместо резюме — не выгружаем и не берём
                # эту строку каждый тик.
                logger.warning(f"resume_upload_retry: у делегата {tid} вместо резюме записан код кнопки развилки, пропускаем")
                _resume_retry_dead.add(tid)
                continue
            elif row.get("resume_text"):
                url = await asyncio.wait_for(
                    upload_text_resume(row["resume_text"], f"{stem}.txt"), timeout=20
                )

            if url:
                await _apply_resume_url(tid, row, url)
                logger.info(f"resume_upload_retry: резюме {tid} догружено")
                done += 1
            else:
                logger.warning(f"resume_upload_retry: выгрузка резюме {tid} не удалась, повторим позже")
        except Exception as e:
            logger.error(f"resume_upload_retry: строка {tid} упала: {e}")
        await asyncio.sleep(0.05)

    return done


__all__ = [
    "finalize_data", "post_finalize", "resolve_delegate_text",
    "derive_edit_facts", "handle_resume_upload", "retry_pending_resume_uploads",
]
