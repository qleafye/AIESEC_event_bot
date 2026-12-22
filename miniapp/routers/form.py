"""Phase 21 (21-10, FORM-SYNC-03/04/05): HTTP-контракт анкеты Mini App — прочитать черновик со
спекой шагов (`reg_engine.form_spec`), записать ответы пофилевым слиянием (`version` +
`conflicts`), подписать согласия, отправить анкету. Один движок для чата бота и приложения
(T-21-05) — этот роутер не содержит НИ ОДНОЙ собственной проверки формата ввода: судья —
`reg_engine.validate_answer`, финал — `services.registration.reg_finalize.finalize_data`/`post_finalize`
(план 21-08), те же функции, что зовёт бот.

Права (RESEARCH § «Права / безопасность формы», T-21-01/T-21-19): `telegram_id` — только из
подписанного initData (`form_gate`, не `delegate_gate` — Pitfall 9: незарегистрированный
делегат с черновиком `kind='new'` обязан пройти), allowlist колонок PATCH —
`reg_engine.column_to_step`, ни один из маршрутов не принимает чужой `telegram_id` ни в пути,
ни в теле. Логи — только `telegram_id`/`step`/`version`/коды ошибок, НИКОГДА `answers` (T-21-08).

Phase 30 (30-02, A2-03): то же правило действует и у ручки поиска по справочнику (`reg_suggest`
ниже) — НИКОГДА `q` (поисковый текст делегата), только длина/факт запроса (T-30-06).

Веб-процесс не ходит в Telegram Bot API/Sheets сам (D-01 фазы 19): `submit`/резюме ставят
события в `miniapp.outbox`, их разбирает `services/infra/miniapp_outbox.py` в боте
(`post_finalize`/`handle_resume_upload`, план 21-08). Единственное исключение — мгновенный
ответ делегату в ЕГО ЖЕ чат через `telegram_api.send_message` (тот же приём, что
`miniapp/routers/review.py::_notify_delegate`) — не эффект над чужими данными, а копия того,
что уже отдано в ответе HTTP.

Phase 27 (27-04, LANG-02/LANG-06): `_draft_response`/`draft_patch` — вторая (после чата бота,
план 27-05) воронка вывода делегатского текста. `services.i18n.i18n.context()` грузит `(lang,
tr_map)` РОВНО ОДИН раз на запрос (не по разу на текст — см. докстринг `_draft_response`);
`reg_engine` о языках не знает (A-03, 27-CONTEXT.md) — перевод прогоняется НАД уже собранной
спекой (`prompt`/`help`/`label`/`options`), контракт JSON не меняется. `draft_patch`
канонизирует английскую подпись варианта в русский канон ДО `reg_engine.validate_answer`
(`_canonicalize_answer`, T-27-04-01) — иначе она молча уехала бы в `users`/Google-таблицу.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

import domain.regform.engine as reg_engine
from domain.regform.consent_pdf import consent_pdf_id
from services.game.city_texts import city_text  # тексты геймы и волн города делегата + {chat}
from domain.cities import (
    cities_module_on,
    city_label,
    current_consent_version,
    ensure_cities_fresh,
    get_setting_typed_for_city,
)
from database import db
from database.db import (
    fetch_manual_translations,
    claim_reg_draft,
    get_reg_draft,
    get_setting,
    get_user,
    get_user_consent_versions,
    record_user_consent,
    delete_reg_draft,
    enqueue_miniapp_outbox_once,
    set_reg_draft_surface,
    settings_snapshot,
    upsert_reg_draft,
    set_user_lang,
)
from domain.settings.schema import get_setting_typed
from services.i18n import i18n
from services.registration import reg_edit_policy
from services.registration.consent import outstanding_consents
from services.registration.lookup import enqueue_merge, search_lookup, top_chips
from services.registration import participation_withdraw
from services.registration.reg_finalize import finalize_data, pending_review_pair, resolve_delegate_text
from services.registration.reg_handoff import SURFACE_APP, SURFACE_BOT, draft_holder

from miniapp import telegram_api
from miniapp.deps import Principal, form_gate, require_section
from miniapp.outbox import enqueue
from miniapp.telegram_api import TelegramApiError

logger = logging.getLogger(__name__)
router = APIRouter()

_WITHDRAW_BUTTON = "Отменить изменения"
_WITHDRAW_ASK = "Удалить незавершённые правки? Заявка останется на проверке."
_WITHDRAW_DONE = "Изменения отменены — анкета осталась прежней."


# ── Контекст черновика: общий для GET/PATCH/submit ──────────────────────────────────────────

async def _manual_tr_map(lang: str) -> dict:
    """Карта только ручных переводов (`manual=1`) — для юридических текстов, которые
    машинным переводом не переводятся (LANG-09). Для русского — пустая, без похода в БД."""
    if lang != "en":
        return {}
    return await fetch_manual_translations(lang)


async def _forum_city_row(event_city: str | None, lang: str, tr_map: dict) -> dict | None:
    """Приёмка 09.10: строка «Город форума» для обзора анкеты перед отправкой — та же, что в
    сводке чата (`reg_engine.summary_fields`, подпись `reg_engine.FORUM_CITY_LABEL`). Модуль
    городов выключен или город не выбран — строки нет."""
    if not event_city or not await cities_module_on():
        return None
    from services.applications.reject_rules import forum_date_for
    from services.forum.event_info import city_name_without_stale_date
    label = city_name_without_stale_date(
        await city_label(event_city), await forum_date_for(event_city),
    )
    return {
        "label": i18n.tr(reg_engine.FORUM_CITY_LABEL, lang, tr_map),
        "value": i18n.tr(label, lang, tr_map),
    }


def _present(value) -> bool:
    """0 и False — заполненный ответ. Пусто только None, "" и прочерк."""
    return value not in (None, "", "-")


def _overlay_saved(saved: dict, draft_answers: dict) -> dict:
    """Черновик поверх сохранённой анкеты.

    JSON null — намеренная очистка и побеждает. "" и "-" не прячут уже записанную колонку.
    """
    out = dict(saved)
    for key, value in (draft_answers or {}).items():
        if value is None:
            out[key] = None
            continue
        if value in ("", "-") and _present(out.get(key)):
            continue
        out[key] = value
    return out


def _restore_node(node: dict, saved: dict, cleared: set) -> None:
    column = node.get("column")
    if not column or column == "resume_file_id" or column in cleared:
        return
    if _present(node.get("value")):
        return
    saved_value = saved.get(column)
    if not _present(saved_value):
        return
    node["value"] = saved_value
    if node.get("value_source") is None:
        node["value_source"] = "answer"
    values = node.get("values")
    if isinstance(values, dict) and not _present(values.get(column)):
        values[column] = saved_value


def _restore_published(spec: dict, saved: dict, cleared: set) -> None:
    """Пустой шаг уже включённого поля получает сохранённую колонку. Новый шаг не выдумывается."""
    progress = spec.get("progress") or {}
    for step in spec.get("steps") or []:
        was_empty = not _present(step.get("value"))
        _restore_node(step, saved, cleared)
        for part in ((step.get("composite") or {}).get("parts") or []):
            _restore_node(part, saved, cleared)
        if was_empty and _present(step.get("value")) and progress:
            progress["done"] = min(int(progress.get("done") or 0) + 1, int(progress.get("total") or 0))


async def _load_context(telegram_id: int) -> dict:
    """Один общий разбор «где сейчас черновик» — GET/PATCH обязаны видеть одно и то же
    состояние, иначе PATCH мог бы записать поверх track/city, которых GET не знал (T-21-19).
    Черновика может не быть вовсе — тогда `kind` выводится ТЕМ ЖЕ правилом, что
    `_start_registration_flow` бота (план 21-09, обновлено quick 260904-3vm D15): анкета
    ТЕКУЩЕГО сезона реально подана (непустой `registration_date`) -> `edit`, иначе (новичок /
    ещё не подавал / отклонён / прошлый сезон) -> `new` с префиллом (D-07)."""
    # Приёмка 16.09 («не показывается 4-й город»): справочник городов в веб-процессе
    # обновляет только эта строка — `reload_cities()` зовёт процесс бота, у веба своего
    # `main()` с ним нет, и развилка города рисовалась по холодному списку из `.env`.
    # См. докстринг `cities.ensure_cities_fresh` (TTL, fail-soft).
    await ensure_cities_fresh()
    draft = await get_reg_draft(telegram_id)
    user_row = await get_user(telegram_id)
    season = (await get_setting("event_season") or "").strip() or None
    is_returning = reg_engine.is_returning_row(user_row, season)

    submitted = reg_engine.has_submitted_anketa(user_row, season)
    if draft:
        kind = draft["kind"]
        answers = draft["answers"] or {}
        meta = draft["meta"] or {}
        participant_type = draft.get("participant_type")
        event_city = draft.get("event_city")
        version = draft["version"]
        step = draft.get("step")
        # Пустой kind=new поверх уже поданной анкеты не должен затирать её на экране.
        if submitted:
            kind = "edit"
            answers = _overlay_saved(
                reg_engine.answers_from_user_row(user_row), draft["answers"] or {},
            )
            if user_row:
                participant_type = participant_type or user_row.get("participant_type")
                event_city = event_city or user_row.get("event_city")
    else:
        # Quick 260904-3vm (D15): экран «Изменение анкеты» читает `users`, а черновик лежит в
        # `reg_drafts` — показать его делегату, который анкету ещё не подавал, значит показать
        # пустой экран поверх реально заполненного черновика. `has_submitted_anketa` — тот же
        # признак («подана» = непустой `registration_date`), что и у бота.
        kind = "edit" if reg_engine.has_submitted_anketa(user_row, season) else "new"
        # UAT 21-12 находка 4: правка уже поданной анкеты (D-26) без строки `reg_drafts` —
        # обзор обязан подставить текущие ответы из `users` тем же приёмом, что чат-recall
        # (reg_engine.prior_answers_for/STEP_TO_COLUMN), иначе form_spec видит answers={} и
        # каждое поле рисуется «Не заполнено», хотя users содержит реальные значения.
        answers = reg_engine.answers_from_user_row(user_row) if kind == "edit" else {}
        meta = {}
        # D-27: город/трек ПРОШЛОГО сезона у возвращенца (kind='new') сюда не переносятся —
        # так же, как rereg_start/`_city_fork_then_continue` бота никогда не подставляет
        # `user.event_city` в `effective_city`, а спрашивает город/трек заново (CONTEXT B:
        # «переспрашиваем всегда»). Иначе PATCH ловил бы 409 already_set на пустом месте, а
        # `should_show_city_fork` считал бы город уже известным и прятал развилку.
        participant_type = user_row.get("participant_type") if (kind == "edit" and user_row) else None
        event_city = user_row.get("event_city") if (kind == "edit" and user_row) else None
        version = 0
        step = None

    # Pitfall 5: prior — ТОЛЬКО на лету из users, никогда не персистится в reg_drafts.
    prior = reg_engine.prior_answers_for(user_row) if (kind == "new" and is_returning) else {}
    # D-27: прошлые город/трек возвращенца — ТОЛЬКО для предзаполнения пикера развилки
    # (`_pre_items`), не для `ctx["event_city"]`/`ctx["participant_type"]` (те решают
    # «уже известно» и гейтят PATCH 409 already_set — см. комментарий выше).
    prior_city = user_row.get("event_city") if (kind == "new" and is_returning and user_row) else None
    prior_track = user_row.get("participant_type") if (kind == "new" and is_returning and user_row) else None

    # Quick 260906-4rg: веб задавал вопрос «Источник» делегату, который уже пришёл по
    # рекламной метке (deep-link `src_*`) — бот тот же вопрос не задаёт. Правило пропуска шага
    # одно на оба клиента (`reg_engine.enabled_steps:348`), но живёт на признаке `_source_from_tag`
    # в `answers` — веб этот ключ не подмешивал. `meta["source_from_tag"]` (без `_`) — то же
    # самое поле под другим именем: `upsert_reg_draft` вырезает ключи с ведущим `_` при записи,
    # поэтому бот пишет маркер в meta без подчёркивания, а читает движок — с ним. Второй
    # источник признака — уже поданная анкета (`users.source_from_tag`), но ТОЛЬКО при
    # kind == "edit": у возвращенца (kind == "new", is_returning) `user_row` — от ПРОШЛОГО
    # сезона, и его пометка не означает метку в ТЕКУЩЕЙ сессии (бот в новой сессии без метки
    # вопрос задаёт — иначе разъедемся с ним).
    from_tag = bool(meta.get("source_from_tag")) or (
        kind == "edit" and bool(user_row) and bool(user_row.get("source_from_tag"))
    )
    if from_tag:
        answers = {**answers, "_source_from_tag": True}

    return {
        "draft": draft,
        "user_row": user_row,
        "kind": kind,
        "answers": answers,
        "meta": meta,
        "participant_type": participant_type,
        "event_city": event_city,
        "version": version,
        "step": step,
        "prior": prior,
        "prior_city": prior_city,
        "prior_track": prior_track,
        # Quick 260904-3vm (эстафета): кто владеет черновиком ПРЯМО СЕЙЧАС — "bot" | "app" |
        # None (ничей: пустой черновик, или уже отправляется). Питает и плиту GET-ответа
        # (`_draft_response["handoff"]`), и 409 в PATCH.
        "submitted": submitted,
        "holder": draft_holder(draft),
        # Quick 260904-3vm (D16): трек, разрешённый ТЕМ ЖЕ правилом, что `reg_engine.form_spec`
        # теперь применяет сама (resolve_track с пустым кандидатом). `participant_type` НЕ
        # заменяется этим значением нигде рядом — он гейтит 409 already_set/скрытие развилки,
        # смешивать эти две роли нельзя (см. комментарий у D-27 выше).
        "effective_track": participant_type or await reg_engine.resolve_track(None, event_city),
    }


async def _pre_items(
    pre_tokens: list[str], prior_city: str | None = None, prior_track: str | None = None,
    lang: str = "ru", tr_map: dict[str, str] | None = None, city_code: str | None = None,
) -> list[dict]:
    """Данные для рендера pre-flow экранов мастера (план 21-11): согласия — карточка с
    названием/PDF/подписью чекбокса; вилки города/трека — интерактивные пикеры: `field` —
    имя поля PATCH (`event_city`/`participant_type`), `options` — варианты с сервера (те же
    города и те же подписи, что в клавиатурах бота), выбор уходит `PATCH /app/api/reg/draft`
    в те же валидаторы, что у тапа в боте (`reg_engine.validate_city_choice`/
    `validate_track_choice`). Deep-link приоритетен: вилка приходит только когда значение
    ещё не задано (`pre_flow`), уже заданное отбивается 409 `already_set`. Экран не содержит
    своих текстов и не знает имён полей — только то, что вернула эта функция.

    D-27: `prior_city`/`prior_track` — прошлый город/трек возвращенца (`_load_context`,
    только когда `kind == "new" and is_returning` — тот же признак, что открывает `prior` для
    шагов анкеты); кладутся в `value`, который пикер уже умеет предвыбирать (`drawFork` в
    `miniapp/static/js/screens/form.js` ищет `options.find(o => o.code === item.value)`),
    JS не менялся.

    Phase 27 (27-04, LANG-02/LANG-09): `lang`/`tr_map` (одна карта на запрос, `_draft_response`
    её и загружает) переводят `text`/`options[].label` вилок города и трека — `options[].code`
    остаётся русским кодом всегда (PATCH шлёт `code`, не подпись, канонизация тут не нужна,
    см. `reg_engine.validate_city_choice`/`validate_track_choice`). Карточка согласия —
    ИСКЛЮЧЕНИЕ (LANG-09): `label` переводится ТОЛЬКО ярусом A (`i18n.tr(label, lang, {})` с
    пустым tr_map — тот же приём, что `handlers/registration.py::_ask_step`/
    `handlers/reg/reg_consent.py::_send_renew_card`, квик 260917-en): срабатывает исключительно
    точный рукописный литерал (`i18n_ui_en.UI_EN`) для НАЗВАНИЯ документа по умолчанию,
    машинный перевод (менеджерский legal-override) сюда не подключается ни при каких условиях
    — делегат видит его русским тем же fail-soft. `button_text` в разметке Mini App не
    рендерится (карточка использует чекбокс, не кнопку — см. `drawPre` в
    `miniapp/static/js/screens/form.js`), поэтому не переводится."""
    tr_map = tr_map or {}
    if not pre_tokens:
        return []
    items: list[dict] = []
    consent_tokens = [t for t in pre_tokens if t.startswith("consent:")]
    consent_labels = dict([(k, lbl) for lbl, k in await reg_engine.consent_entries(city_code)]) if consent_tokens else {}
    button_text = await get_setting_typed_for_city("consent_button_text", city_code) if consent_tokens else None
    for token in pre_tokens:
        if token.startswith("consent:"):
            key = token.split(":", 1)[1]
            label = consent_labels.get(key, key)
            # LANG-09: ярус A ТОЛЬКО с пустым tr_map -- машинный перевод (менеджерский текст)
            # сюда не подключается никогда, см. докстринг выше.
            items.append({
                "type": "consent",
                "key": key,
                "label": i18n.tr(label, lang, {}),
                # Приёмка 09.10: текст согласия, который менеджер задаёт для чата
                # (`reg_prompt_consent_<ключ>`, тот же override, что `handlers/registration.py::
                # _prompt`), — раньше приложение показывало одну галочку с названием документа.
                # Ревью 10.10: юридический текст переводится только рукописно — ярус A и
                # ручные переводы менеджера (`manual=1`), машинный перевод сюда не попадает
                # (LANG-09). Нет ручного перевода — делегат видит русский текст: известный
                # пробел, закрывается ручным переводом в админке. В чате (`_ask_step`) сейчас
                # только ярус A — ручной перевод там тоже стоит подключить.
                "text": i18n.tr(consent_text, lang, await _manual_tr_map(lang)) if (consent_text := await get_setting(f"reg_prompt_consent_{key}")) else None,
                "pdf_file_id": await consent_pdf_id(key, city_code),
                "button_text": button_text,
            })
        elif token == "city_fork":
            text = await get_setting_typed("city_fork_text")
            options = await reg_engine.city_fork_options()
            if lang != "ru":
                text = i18n.tr(text, lang, tr_map)
                options = [{**o, "label": i18n.tr(o["label"], lang, tr_map)} for o in options]
            items.append({
                "type": "city_fork", "field": "event_city",
                "text": text, "options": options, "value": prior_city,
            })
        elif token == "party_fork":
            text = await get_setting_typed("party_fork_text")
            options = await reg_engine.party_track_options(city_code)
            if lang != "ru":
                text = i18n.tr(text, lang, tr_map)
                options = [{**o, "label": i18n.tr(o["label"], lang, tr_map)} for o in options]
            items.append({
                "type": "party_fork", "field": "participant_type",
                "text": text, "options": options, "value": prior_track,
            })
    return items


async def _registration_closed(event_city: str | None) -> bool:
    """D-11 + квик 260923-p37 (D-08): «регистрация закрыта городом» — тот же судья, что у бота
    (`reg_engine.city_gate`), не своя копия правила. Модуль городов выключен -> `city_gate`
    всегда `("go", ...)` -> `False` (паритет с ботом: безгородской ивент нельзя закрыть
    переключателем города). `event_city` пуст И включённых-открытых городов 0 -> `"all_closed"`
    -> `True` (D-06: до этого квика пустой `event_city` никогда не считался закрытым — теперь
    считается, ровно как у бота, когда открытых городов не осталось)."""
    kind, _ = await reg_engine.city_gate(event_city)
    return kind in ("closed", "all_closed")


async def _edit_gate(ctx: dict) -> tuple[bool, str | None]:
    """Квик 260911-w2m + 260922-wrg (задача 2): можно ли делегату сейчас записать/отправить
    правку УЖЕ ПОДАННОЙ анкеты — тонкая обёртка над `services.registration.reg_edit_policy.open_gate`
    (edit_gate + resubmit_gate: правка одобренной/pending И повторная подача после отказа —
    одна точка входа на все три поверхности формы, T-wrg-02).

    Первичная подача (`ctx["kind"] != "edit"`) НЕ гейтится `edit_gate` (Р-1: `has_submitted_
    anketa` уже ложна) — но МОЖЕТ гейтиться `resubmit_gate`, если строка отклонена (именно
    поэтому у отклонённого делегата `kind` вообще становится "new" — has_submitted_anketa
    ложна для rejected). Короткое замыкание сохранено ТОЛЬКО для случая, когда `resubmit_gate`
    в принципе не наш гейт (строки нет вовсе ИЛИ статус ≠ rejected) — самый частый случай
    (первая регистрация с нуля) по-прежнему не платит лишним чтением реестра."""
    if ctx["kind"] == "edit":
        return await reg_edit_policy.open_gate(ctx["user_row"])
    user_row = ctx.get("user_row")
    if not user_row or (user_row.get("status") or "approved") != "rejected":
        return True, None
    return await reg_edit_policy.resubmit_gate(user_row)


def _continue_deeplink(bot_username: str | None) -> str | None:
    """D-17: «Продолжить в чате» — deep-link строится на сервере, тем же приёмом, что
    построение deep-link в `miniapp/routers/profile.py`; фронт не собирает `t.me/...` строкой
    сам — сторож `test_only_external_url_is_telegram_web_app_sdk` запрещает внешние
    URL-литералы в JS вне SDK Telegram."""
    return f"https://t.me/{bot_username}?start=continue" if bot_username else None


async def _draft_response(telegram_id: int, ctx: dict | None = None, *, bot_username: str | None = None) -> dict:
    # Perf (замер 260917): ~40 последовательных get_setting_typed (тексты экрана) + один
    # `reg_engine.form_spec` (сам делает ~50-60 соединений на форму без снимка) — итог до
    # фикса на GET/PATCH /app/api/reg/draft. Ни `_load_context`, ни `form_spec`, ни переводы
    # ниже не порождают asyncio.create_task — снимок безопасно накрывает всю функцию (тот же
    # приём, что у `miniapp/routers/settings.py::settings_all`).
    async with settings_snapshot():
        return await _draft_response_impl(telegram_id, ctx, bot_username=bot_username)


async def _draft_response_impl(telegram_id: int, ctx: dict | None, *, bot_username: str | None) -> dict:
    from miniapp.routers.page import (
        delegate_chrome, delegate_form_texts, onboarding_texts_for_city,
        screen_texts_for_city, section_labels,
    )

    ctx = ctx or await _load_context(telegram_id)
    # Phase 27 (27-04, LANG-02): ОДНА загрузка карты переводов на запрос (не по разу на каждый
    # шаг/текст — form_spec резолвит ~43 шага, наивная врезка удвоила бы число чтений реестра
    # на рендер формы, см. 27-04-PLAN.md). `"ask"` (язык ещё не выбран, делегат не отвечал на
    # экран выбора — Mini App его не показывает, это поверхность бота) трактуется как "ru" —
    # тот же фоллбэк, что `services.i18n.i18n.context` уже применяет к `tr_map` для этого случая.
    lang, tr_map = await i18n.context(telegram_id)
    lang = lang if lang in ("ru", "en") else "ru"
    closed = False
    if ctx["kind"] == "new":
        gate, city = await reg_engine.city_gate(ctx["event_city"])
        closed = gate in ("closed", "all_closed")
        if gate == "go" and city and not ctx["event_city"]:
            # Единственный открытый город попадёт в черновик с первым PATCH.
            ctx = {**ctx, "event_city": city}
    edit_can_edit, edit_closed_text = await _edit_gate(ctx)
    # UAT 21-12 находка 1: мастер переспрашивал согласие на КАЖДОЕ открытие, даже секунды
    # после подписи в чате той же сессией. `outstanding_consents` — тот же фильтр версий, что
    # уже использует гейт пересогласия (services/registration/consent.py) — подпись старой редакции ИЛИ
    # без подписи вовсе остаётся «pending» (экран нужен), подпись текущей редакции гасит
    # экран. Submit-гейт (D-23, ниже по файлу) не меняется — сверяет ЛЮБУЮ версию, это
    # отдельный жёсткий чек, не UI-удобство.
    pending_consents = [key for _label, key in await outstanding_consents(
        telegram_id, await reg_engine.consent_entries(ctx["event_city"]), ctx["event_city"],
    )]
    spec = await reg_engine.form_spec(
        ctx["answers"], ctx["participant_type"], ctx["event_city"], prior=ctx["prior"],
        pending_consent_keys=pending_consents,
        # Приёмка 16.09 (п.1): ФИО — первый шаг мастера. В чате его спрашивает
        # `_ask_full_name` ДО движка шагов (сразу после согласий), у приложения такого «до»
        # нет, и заявка уезжала в модерацию без имени. См. докстринг `form_spec`.
        ask_full_name=True,
    )
    if ctx.get("submitted"):
        draft_answers = (ctx["draft"] or {}).get("answers") or {} if ctx.get("draft") else {}
        cleared = {key for key, value in draft_answers.items() if value is None}
        _restore_published(spec, reg_engine.answers_from_user_row(ctx.get("user_row")), cleared)
    # D-13: город/трек/согласия не меняются при правке — «locked» решает сервер по спеке
    # (движок знает список REG_FLOW-шагов), а не экран по названию колонки (Task 2
    # acceptance: JS не содержит литералов "city"/"participant_type").
    for step_spec_row in spec["steps"]:
        # Квик 260912-l53 (задача 3): мёртвый ключ контракта убран — факт сохранённого резюме
        # несут `spec.values`/`spec.display` (квик 260911-2kb, пункт 4), отдельный булев флаг
        # фронт не читал ни разу (`grep has_prior_resume miniapp/static/js/` пуст). Функция
        # `reg_engine.has_prior_resume` не трогается — на ней чат-рекол бота и фильтр рассылки.
        step_spec_row["locked"] = ctx["kind"] == "edit" and step_spec_row["key"] in reg_engine.EDIT_LOCKED_STEPS
        # Phase 27 (27-04, LANG-02): перевод НАД уже собранной спекой — reg_engine сам о
        # языках не знает (A-03, 27-CONTEXT.md). Контракт не меняется: `options` остаётся
        # `list[str]` (те же строки, что options() и так уже вернула для этого шага, просто
        # прогнанные через tr() — второй поход в options() через option_pairs() не нужен).
        if lang != "ru":
            step_spec_row["prompt"] = i18n.tr(step_spec_row["prompt"], lang, tr_map)
            step_spec_row["help"] = i18n.tr(step_spec_row["help"], lang, tr_map)
            step_spec_row["label"] = i18n.tr(step_spec_row["label"], lang, tr_map)
            if step_spec_row["options"] is not None:
                step_spec_row["options"] = [
                    i18n.tr(opt, lang, tr_map) for opt in step_spec_row["options"]
                ]
            # Phase 30 (30-03, A2-08, задача 4): v2_texts/option_hints — тот же прогон, что
            # остальные текстовые поля спеки выше; иначе английская анкета показывала бы
            # русские тексты новых типов (select/lookup/multi/link) поверх переведённого
            # prompt/help/label/options.
            if step_spec_row.get("v2_texts"):
                step_spec_row["v2_texts"] = {
                    key: i18n.tr(text, lang, tr_map)
                    for key, text in step_spec_row["v2_texts"].items()
                }
            # Приёмка 15.09 (п.5): маркер плитки «свой вариант» — та же строка, что уже
            # переведена в `options` выше; без прогона плитка «Other» не совпала бы с русским
            # маркером и поле «впиши свой вариант» не раскрылось бы на английской анкете.
            if step_spec_row.get("other_option"):
                step_spec_row["other_option"] = i18n.tr(
                    step_spec_row["other_option"], lang, tr_map,
                )
            if step_spec_row.get("option_hints"):
                step_spec_row["option_hints"] = {
                    value: i18n.tr(text, lang, tr_map)
                    for value, text in step_spec_row["option_hints"].items()
                }
    user_row = ctx["user_row"]
    show_progress = await get_setting_typed("reg_show_progress") == "on"
    # Quick 260904-3vm (эстафета): плита «анкета сейчас в чате» — ТОЛЬКО когда держит бот;
    # владение приложением (или «ничей») ответ не отмечает — экран рисует обычный мастер/обзор.
    handoff = None
    if ctx["holder"] == SURFACE_BOT:
        handoff = {
            "held_by": "bot",
            "text": await i18n.tr_setting_for_city("reg_form_held_by_bot_text", ctx["event_city"], lang, tr_map),
            "takeover_text": await i18n.tr_setting_for_city("reg_form_takeover_cta_text", ctx["event_city"], lang, tr_map),
            "continue_text": await i18n.tr_setting_for_city("reg_form_continue_in_chat_text", ctx["event_city"], lang, tr_map),
            "deeplink": _continue_deeplink(bot_username),
        }
    # Приёмка 15.09 (п.3в «потом снова кинуло на новую анкету»): в `reg_drafts.step` лежит шаг
    # для ОБЕИХ поверхностей, а чат ведёт образование четырьмя отдельными вопросами (см.
    # `handlers/reg/reg_types_composite.py`) — значит там может стоять «university»/«course», шага
    # с таким ключом в новой анкете нет (карточка поглотила его), и `form.js::stepIndexFromKey`
    # на незнакомом ключе отдаёт 0 — мастер начинался заново с первого вопроса. Показываем
    # делегату шаг-карточку: он и есть то место, где эти вопросы задаются в приложении.
    shown_keys = {row["key"] for row in spec["steps"]}
    absorbed = {
        part: owner for part, owner in reg_engine.composite_absorbed_steps(
            spec["steps"][0]["flags"] if spec["steps"] else {},
        ).items()
        if owner in shown_keys and part not in shown_keys
    }
    shown_step = absorbed.get(ctx["step"], ctx["step"])
    # A chat step a conditional removed is not on the visible list. Open the next
    # visible step, or the submit screen, instead of index 0.
    if shown_step not in (None, reg_engine.STEP_DONE) and shown_step not in shown_keys:
        remapped = reg_engine.step_on_enabled_list(
            shown_step, [row["key"] for row in spec["steps"]],
        )
        if remapped:
            shown_step = remapped
    participation_request = None
    if ctx.get("submitted"):
        try:
            participation_request = await participation_withdraw.view(telegram_id)
        except Exception:
            logger.exception("participation request lookup failed telegram_id=%s", telegram_id)
    return {
        "exists": ctx["draft"] is not None,
        "form_v2_texts": await delegate_form_texts(ctx["event_city"], lang, tr_map),
        "screen_texts": await screen_texts_for_city(ctx["event_city"], lang, tr_map),
        "section_labels": {
            name: i18n.tr(text, lang, tr_map) for name, text in section_labels().items()
        },
        "chrome": delegate_chrome(lang, tr_map),
        "onboarding_texts": (
            await onboarding_texts_for_city(ctx["event_city"], lang, tr_map) if ctx["kind"] == "new" else {}
        ),
        "kind": ctx["kind"],
        "handoff": handoff,
        "step": shown_step,
        "version": ctx["version"],
        "pre": spec["pre"],
        "pre_items": await _pre_items(
            spec["pre"], ctx.get("prior_city"), ctx.get("prior_track"), lang, tr_map, ctx["event_city"],
        ),
        "steps": spec["steps"],
        "progress": spec["progress"],
        "closed": closed,
        "closed_text": (
            await i18n.tr_setting_for_city("reg_form_closed_text", ctx["event_city"], lang, tr_map)
            if closed else None
        ),
        # Квик 260911-w2m: отдельная пара «правка выключена» — своя причина и свой текст,
        # намеренно НЕ смешана с `closed`/`closed_text` выше (тот гейт закрыт сторожами
        # плана 21-10 и означает совсем другое — «регистрация закрыта режимом города»).
        "edit_closed": not edit_can_edit,
        "edit_closed_text": i18n.tr(edit_closed_text, lang, tr_map) if edit_closed_text else edit_closed_text,
        "prior_badge_text": (
            await i18n.tr_setting_for_city(
                "reg_form_prior_answer_badge_text", ctx["event_city"], lang, tr_map,
            ) if ctx["prior"] else None
        ),
        # Task 2 (обзор правки, D-26): статус нужен для баннера отклонённой заявки и для
        # решения, какой заголовок покажет submit (в edit-режиме статус не приходит нигде
        # больше — GET /app/api/reg/draft не отдавал его до этого плана).
        "status": (user_row.get("status") or "approved") if (ctx["kind"] == "edit" and user_row) else None,
        "rejected_banner_text": (
            await i18n.tr_setting_for_city(
                "reg_form_rejected_banner_text", ctx["event_city"], lang, tr_map,
            )
            if (ctx["kind"] == "edit" and user_row and user_row.get("status") == "rejected") else None
        ),
        "not_set_text": await i18n.tr_setting_for_city(
            "reg_form_not_set_text", ctx["event_city"], lang, tr_map,
        ),
        "submit_cta_text": await i18n.tr_setting_for_city(
            "reg_form_edit_submit_cta_text" if ctx["kind"] == "edit" else "reg_form_submit_cta_text",
            ctx["event_city"], lang, tr_map,
        ),
        "cancel_changes_text": await i18n.tr_setting_for_city(
            "reg_form_cancel_changes_text", ctx["event_city"], lang, tr_map,
        ),
        "cancel_changes_confirm_text": await i18n.tr_setting_for_city(
            "reg_form_cancel_changes_confirm_text", ctx["event_city"], lang, tr_map,
        ),
        "can_withdraw": bool(ctx.get("submitted") and ctx["draft"]),
        "can_cancel_edits": bool(ctx.get("submitted") and ctx["draft"]),
        "withdraw_text": _WITHDRAW_BUTTON if ctx.get("submitted") and ctx["draft"] else None,
        "withdraw_confirm_text": _WITHDRAW_ASK if ctx.get("submitted") and ctx["draft"] else None,
        "can_withdraw_participation": bool(ctx.get("submitted")),
        "participation_button": participation_withdraw.BUTTON if ctx.get("submitted") else None,
        "participation_confirm_text": participation_withdraw.ASK if ctx.get("submitted") else None,
        "participation_request": participation_request,
        "continue_in_chat_text": await i18n.tr_setting_for_city("reg_form_continue_in_chat_text", ctx["event_city"], lang, tr_map),
        # Phase 23.1 (UI-REDESIGN-04): подписи экрана мастера — надзаголовок списка
        # вопросов, «…и ещё N впереди», пометка сохранения черновика, кнопки дальше/назад.
        "questions_eyebrow": await i18n.tr_setting_for_city(
            "reg_form_questions_eyebrow", ctx["event_city"], lang, tr_map,
        ),
        "more_questions_text": await i18n.tr_setting_for_city(
            "reg_form_more_questions_text", ctx["event_city"], lang, tr_map,
        ),
        "draft_saved_text": await i18n.tr_setting_for_city(
            "reg_form_draft_saved_text", ctx["event_city"], lang, tr_map,
        ),
        "next_cta_text": await i18n.tr_setting_for_city(
            "reg_form_next_cta_text", ctx["event_city"], lang, tr_map,
        ),
        "back_cta_text": await i18n.tr_setting_for_city(
            "reg_form_back_cta_text", ctx["event_city"], lang, tr_map,
        ),
        "updated_in_chat_badge_text": await i18n.tr_setting_for_city(
            "reg_form_updated_in_chat_badge_text", ctx["event_city"], lang, tr_map,
        ),
        "conflict_text": await i18n.tr_setting_for_city("reg_form_conflict_text", ctx["event_city"], lang, tr_map),
        "consent_required_text": await i18n.tr_setting_for_city(
            "reg_form_consent_required_text", ctx["event_city"], lang, tr_map,
        ),
        "show_progress": show_progress,
        # UAT 21-12 находка 2: подпись «N из M» — шаблон из реестра, не литерал JS (D-25);
        # {step}/{total} подставляет фронт `.replace` (Pitfall 11), номер шага меняется без
        # похода на сервер. Только когда тумблер включён — незачем гонять текст, который
        # экран не покажет.
        "progress_text": (
            await i18n.tr_setting_for_city(
                "reg_form_progress_text", ctx["event_city"], lang, tr_map,
            )
        ) if show_progress else None,
        "continue_deeplink": _continue_deeplink(bot_username),
        # D9 (quick 260904-de4): фолбэк на загрузку резюме файлом, когда сервер не отдал
        # человеческий текст своим (`bad_type`/`too_large` дают его сами — см.
        # `submissions.py::_upload_resume`); отдельный литерал в JS не заводим.
        "resume_upload_error_text": await i18n.tr_setting_for_city(
            "reg_form_resume_upload_error_text", ctx["event_city"], lang, tr_map,
        ),
        # D13: подпись кнопки «Поделиться номером» на шаге телефона — из реестра, не литерал JS.
        "share_contact_text": await i18n.tr_setting_for_city(
            "reg_form_share_contact_text", ctx["event_city"], lang, tr_map,
        ),
        # Обзор правки: возврат к кнопкам развилки резюме после выбора «Файл»/«Текстом».
        "resume_other_way_text": await i18n.tr_setting_for_city(
            "reg_form_resume_other_way_text", ctx["event_city"], lang, tr_map,
        ),
        # Phase 30 (30-05, задача 4, A2-08): группа «Язык анкеты» в поповере настроек шапки
        # видна только при включённом модуле (фаза 27) — `lang` здесь ТОТ ЖЕ, что уже
        # резолвлен выше для перевода текстов спеки, второго похода в `i18n.context` не нужно.
        "lang_module_enabled": await get_setting_typed("delegate_lang_enabled") == "on",
        "lang": lang,
        "forum_city": await _forum_city_row(ctx["event_city"], lang, tr_map),
    }


# ── GET /app/api/reg/draft ───────────────────────────────────────────────────────────────

@router.get("/app/api/reg/draft")
async def draft_get(
    request: Request,
    p: Principal = Depends(form_gate), _: Principal = Depends(require_section("form")),
) -> dict:
    # Экран подтверждает POST /app/api/interaction. Этот GET ещё и фон/предпросмотр.
    return await _draft_response(p.telegram_id, bot_username=request.app.state.cfg.bot_username)


# ── PATCH /app/api/reg/draft ─────────────────────────────────────────────────────────────

class DraftPatch(BaseModel):
    version: int
    answers: dict[str, Any] = Field(default_factory=dict)
    step: str | None = None
    # Pre-flow выбор (gap closure, D-01): город/трек из пикеров мастера. Проверяются теми же
    # валидаторами, что тап по развилке в боте; уже заданное значение -> 409 already_set.
    event_city: str | None = None
    participant_type: str | None = None
    # Квик 260912-l53: СПИСОК КЛЮЧЕЙ ШАГОВ (не колонок) — «×» на дропзоне резюме и её
    # аналоги. Отдельное поле, а не `null` в `answers`: `null` уже занят под «Пропустить» для
    # `_NULL_SKIP_STEPS`, а для обязательного шага (например «resume») пустой ответ обязан
    # ловить валидацию, а не молча очищаться — «очистить» и «прислал пустой ввод» это разные
    # намерения. Клиент называет шаг, набор колонок для очистки разворачивает сервер
    # (`reg_engine.columns_for_step`) — клиент имён колонок не знает.
    clear: list[str] = Field(default_factory=list)


# (имя поля PATCH, валидатор движка) — порядок важен: трек резолвится с учётом города.
_PRE_CHOICE_VALIDATORS = (
    ("event_city", reg_engine.validate_city_choice),
    ("participant_type", reg_engine.validate_track_choice),
)


def _unwrap_other(raw: Any) -> Any:
    """Pitfall 10: веб шлёт `{"other": "текст"}` для choice-шагов с `other_allowed` вместо
    литерала «Другое» — движок про эту обёртку не знает, распаковка целиком на роутере.

    UAT 21-12 находка 5: та же история для шага «Резюме» — дропзона (`miniapp/static/js/
    form.js::fileControl`) шлёт текстовый ответ как `{"text": "..."}` (переключатель
    «ответить текстом» вместо загрузки файла), а `reg_engine.validate_answer("resume", ...)`
    ждёт голую строку и падает на `.strip()` словаря. Обёртка на этом же роутере, не в
    движке (T-21-05: движок не знает про формы JS)."""
    if isinstance(raw, dict):
        if "other" in raw:
            return raw["other"]
        if "text" in raw:
            return raw["text"]
    return raw


async def _canonicalize_answer(
    step_key: str, raw: Any, lang: str, tr_map: dict[str, str], city_code: str | None = None,
) -> Any:
    """Phase 27 (27-04, LANG-06, T-27-04-01): английская подпись варианта -> русский канон —
    ОБЯЗАТЕЛЬНО до `validate_answer`. Шаги `_CHOICE_STEPS`/`_BESPOKE_CHOICE`/`_MEMBERSHIP_STEPS`
    принимают любой текст и сохранили бы английскую подпись молча (без ошибки, но с
    расползанием базы и Google-таблицы на два языка). `option_pairs` на шаге без вариантов
    отдаёт `[]` -> `canonical_option` тривиально `None` -> `raw` без изменений (свободный
    текст/шаги без выбора не трогаются). Multi-шаги (список) канонизируются поэлементно —
    тождественно на каноне, если элемент и так канон (см. докстринг задачи 3 плана)."""
    pairs = await reg_engine.option_pairs(step_key, lang, tr_map, city_code=city_code)
    if not pairs:
        return raw
    if isinstance(raw, list):
        return [reg_engine.canonical_option(pairs, item) or item for item in raw]
    if isinstance(raw, str):
        canon = reg_engine.canonical_option(pairs, raw)
        return canon if canon is not None else raw
    return raw


@router.patch("/app/api/reg/draft")
async def draft_patch(
    body: DraftPatch,
    request: Request,
    p: Principal = Depends(form_gate),
    _: Principal = Depends(require_section("form")),
) -> dict:
    # Квик 260922-wrg (находка перф-сторожа tests/test_reg_miniapp_perf_260917.py): open_gate
    # (edit_gate + resubmit_gate, задача 2) удвоил число ранних, ДО этого квика не-снимковых
    # чтений реестра (_edit_gate ниже) — тот же класс N+1, что чинил квик 260917 у соседних
    # ручек (`_draft_response`/`hub`). Снимок на ВЕСЬ PATCH (не только на финальный
    # `_draft_response`, тот и так снимковый и реентерабелен) — тонкая обёртка/`_impl`-хвост,
    # тот же приём, что у `hub`/`_hub_impl` в `miniapp/routers/hub.py`.
    async with settings_snapshot():
        return await _draft_patch_impl(body, request, p)


def _analytics_on() -> bool:
    """Сбор выключен — не ходим в базу ради журнала."""
    from services.product_analytics import enabled_from_env

    return enabled_from_env()


def _visible_draft_change(
    ctx: dict,
    step_patch: dict,
    cleared_columns: list[str],
    pre_patch: dict,
    resume_type_patch: Any,
    conflicts: list,
) -> bool:
    """Дельта против того, что делегат уже видит. Бутстрап снимка и очистка пустого поля — не правка."""
    if conflicts:
        return False
    visible = ctx.get("answers") or {}
    for step_key, value in step_patch.items():
        column = reg_engine.STEP_TO_COLUMN.get(step_key, step_key)
        if visible.get(column) != value:
            return True
    if resume_type_patch is not None and visible.get("resume_type") != resume_type_patch:
        return True
    for column in cleared_columns:
        if visible.get(column) not in (None, ""):
            return True
    if pre_patch.get("event_city") not in (None, ctx.get("event_city")):
        return True
    if pre_patch.get("participant_type") not in (None, ctx.get("participant_type")):
        return True
    return False


_REG_STEP_CODES = frozenset({"start", "save", "submit", "cancel", "fail", "confirm"})


async def _reg_intent(
    actor, outcome: str, *, step: str | None, city: str | None, via: str | None,
    button: str | None = None, restart: bool = False,
):
    """Намерение анкеты в Mini App. GET и выключенный сбор сюда не доходят.

    operation не передаём: одна регистрация на владельца. Сезон в ключ попытки не входит.
    """
    try:
        from services.product_analytics import enabled_from_env
        if not enabled_from_env():
            return None
        from services.product_flows import emit
        return await emit(
            actor, "registration", outcome,
            channel="miniapp", role="participant", operation=None,
            step=step if step in _REG_STEP_CODES else None,
            screen="form", button=button, entry_type="accepted_step",
            city=city, restart=restart, via=via if via == "cookie" else None,
        )
    except Exception:
        logger.warning("miniapp registration intent dropped")
        return None


def _note_form_change(p: Principal, changed: bool) -> None:
    if not changed or not _analytics_on():
        return
    try:
        from miniapp.interaction import note_change
        note_change(p, "form", "nav_form", changed=True)
    except Exception:
        return


async def _draft_patch_impl(body: DraftPatch, request: Request, p: Principal) -> dict:
    ctx = await _load_context(p.telegram_id)
    # Phase 27 (задача «Mini App на английском»): одна загрузка карты переводов на весь PATCH —
    # ниже переиспользуется и для ранних 409/403 (владение/правка/закрытая регистрация), и для
    # канонизации ответов (было `answer_lang`/`answer_tr_map`, тот же вызов, второй не заводим).
    lang, tr_map = await i18n.context(p.telegram_id)
    lang = lang if lang in ("ru", "en") else "ru"
    # Quick 260904-3vm (эстафета): ПЕРВЫМ делом — владение. Бот держит анкету -> приложение не
    # пишет вообще ничего, даже до валидации/проверки «регистрация закрыта».
    if ctx["holder"] == SURFACE_BOT:
        raise HTTPException(409, {
            "reason": "held_by_bot",
            "text": await i18n.tr_setting_for_city("reg_form_held_by_bot_text", ctx["event_city"], lang, tr_map),
        })
    # Квик 260911-w2m: чужая поверхность (выше) -> правка выключена (здесь) -> регистрация
    # закрыта (ниже) — именно в этом порядке. 409, не 403 (Р-3 плана): `api.js` красит ЛЮБОЙ
    # 403 экраном «Нет доступа» поверх уже отрисованного, а `errorText()` уже достаёт текст
    # из `payload.text` для 409 — новых веток в JS заводить не нужно.
    edit_can_edit, edit_closed_text = await _edit_gate(ctx)
    if not edit_can_edit:
        raise HTTPException(409, {
            "reason": "edit_closed",
            "text": i18n.tr(edit_closed_text, lang, tr_map) if edit_closed_text else edit_closed_text,
        })
    if ctx["kind"] == "new" and await _registration_closed(ctx["event_city"]):
        raise HTTPException(403, {
            "reason": "registration_closed",
            "text": await i18n.tr_setting_for_city("reg_form_closed_text", ctx["event_city"], lang, tr_map),
        })

    errors: dict[str, str] = {}
    # Город/трек из пикеров pre-flow. T-21-32/D-13: deep-link и правка поданной анкеты
    # приоритетны — приложение не может перебить уже зафиксированное значение (409).
    pre_patch: dict[str, str] = {}
    for field, validator in _PRE_CHOICE_VALIDATORS:
        raw = getattr(body, field)
        if raw is None:
            continue
        if ctx["kind"] == "edit" or ctx[field] is not None:
            raise HTTPException(409, {"reason": "already_set", "field": field})
        if field == "participant_type":
            value, err = await validator(raw, pre_patch.get("event_city") or ctx["event_city"])
        else:
            value, err = await validator(raw)
        if err:
            errors[field] = i18n.tr(err, lang, tr_map)
        else:
            pre_patch[field] = value
    # Quick 260904-3vm (D16): ctx["effective_track"] уже резолвит промо-short так же, как
    # reg_engine.form_spec — иначе PATCH на пустом черновике мог бы провалидировать ответ по
    # "full" (дефолт до резолва), пока GET того же черновика уже отдаёт короткий набор шагов.
    effective_track = pre_patch.get("participant_type") or ctx["effective_track"]

    # Phase 27 (27-04, LANG-06, T-27-04-01): канонизация ДО validate_answer — см. докстринг
    # _canonicalize_answer. `lang`/`tr_map` уже загружены выше (была отдельная пара
    # `answer_lang`/`answer_tr_map` — тот же вызов `i18n.context`, второй заводить незачем).
    answer_lang, answer_tr_map = lang, tr_map

    # Phase 28 (28-05, SU-04, T-28-05-01, deviation Rule 3): выбор ветки развилки резюме
    # (`resume_type`) — закрытый словарь из трёх токенов, тот же контракт, что
    # `regfork:file|link|mini` в боте (handlers/reg/reg_resume_fork.py). Обрабатывается ОТДЕЛЬНО
    # от общего цикла ниже: `resume_type` НЕ REG_FLOW-шаг и не проходит через
    # `reg_engine.column_to_step`/`validate_answer` — попади он в общий цикл, схлопнулся бы в
    # 400 bad_field, как любая незнакомая колонка.
    resume_type_patch = body.answers.pop("resume_type", None)
    if resume_type_patch is not None and resume_type_patch not in ("file", "link", "mini", "text"):
        raise HTTPException(400, {"reason": "bad_field", "field": "resume_type"})

    # Квик 260912-l53: `clear` называет ШАГ, набор колонок для очистки — единственный источник
    # правды `reg_engine.columns_for_step` (тот же, которым живут `_sync_draft_in/out` и
    # `step_spec` в чате бота). Неизвестный/пустой шаг -> 400 bad_field, как и незнакомая
    # колонка в `answers` выше. `body.step` этой веткой не трогается: «×» шаг анкеты не
    # двигает, `resume_type` (выбранная ветка развилки) при очистке не сбрасывается —
    # делегат остаётся в ветке «файл», чтобы приложить другой.
    cleared_columns: list[str] = []
    for step_key in body.clear:
        cols = reg_engine.columns_for_step(step_key)
        if not cols:
            raise HTTPException(400, {"reason": "bad_field", "field": step_key})
        for col in cols:
            if col not in cleared_columns:
                cleared_columns.append(col)
    # Ревью 10.10: выбрали «Текстом» после загруженного файла — файл больше не ответ. Иначе
    # в листе «Текстом», в сводке «прикреплено файлом», в карточке модерации файл.
    if resume_type_patch == "text":
        for col in _RESUME_FILE_COLUMNS:
            if col not in cleared_columns:
                cleared_columns.append(col)

    step_patch: dict[str, Any] = {}
    for column, raw in body.answers.items():
        step_key = reg_engine.column_to_step(column)
        if step_key is None:
            raise HTTPException(400, {"reason": "bad_field", "field": column})
        unwrapped = _unwrap_other(raw)
        if answer_lang != "ru":
            unwrapped = await _canonicalize_answer(
                step_key, unwrapped, answer_lang, answer_tr_map, city_code=ctx["event_city"],
            )
        # Квик 27.09: код кнопки развилки («file»/«link»/«text»/«mini») — не резюме. Старые
        # закэшированные версии обзора правки слали его в resume_text; сервер отбивает сам,
        # независимо от версии клиента. Только в режиме `fork`: в других режимах кнопок
        # развилки нет, и «выбери кнопкой» там — тупик для делегата, ответившего «file».
        if (
            step_key == "resume"
            and reg_engine.is_resume_fork_code(unwrapped)
            and await reg_engine.resume_mode(pre_patch.get("event_city") or ctx["event_city"]) == "fork"
        ):
            errors[column] = await i18n.tr_setting_for_city(
                "reg_form_resume_fork_code_error_text", ctx["event_city"], lang, tr_map,
            )
            continue
        # Phase 28 (28-03, SU-02, T-28-03-01): второй барьер лимита мультивыбора — веб-PATCH
        # не проходит через `process_multi_toggle` (бот), поэтому здесь этот лимит и есть
        # единственный реальный гейт (клиентский дизейбл в form.js — только подсказка).
        max_select = None
        limit_error_text = None
        if reg_engine.REG_STEP_TYPES.get(step_key) == "multi":
            max_select = await reg_engine.multi_max(step_key)
            if max_select is not None:
                limit_error_text = await i18n.tr_setting_for_city("reg_multi_limit_error_text", ctx["event_city"], lang, tr_map)
        saved = ctx["answers"].get(column)
        if saved in (None, "") and ctx["kind"] == "edit" and ctx["user_row"]:
            saved = ctx["user_row"].get(column)
        value, err = reg_engine.validate_answer(
            step_key, unwrapped, participant_type=effective_track,
            max_select=max_select, limit_error_text=limit_error_text, surface="app",
            saved=saved,
        )
        if err:
            errors[column] = err
        else:
            step_patch[step_key] = value
    if errors:
        raise HTTPException(400, {"reason": "invalid", "errors": errors})

    field_versions = ctx["meta"].get("field_versions", {})
    # Очистка — такая же правка поля, как ответ: гонку с чатом (кто-то параллельно принёс
    # резюме в бота, пока делегат жал «×» в приложении) обязана показывать тоже она.
    touched_columns = [reg_engine.STEP_TO_COLUMN.get(sk, sk) for sk in step_patch] + cleared_columns
    conflicts = reg_engine.conflicts(field_versions, body.version, touched_columns)

    # Phase 28 (28-01, SU-03): множество «учусь» — реестровое, пусто = прежнее правило.
    edu_studying_set = await reg_engine.studying_statuses(ctx["event_city"])
    new_answers = reg_engine.apply_answers(
        ctx["answers"], step_patch, studying_statuses=edu_studying_set,
    )
    # Phase 28 (28-05, SU-04): `resume_type` кладётся В ОБХОД apply_answers (не REG_FLOW-шаг,
    # нет своей колонки/правила APPLY_GOLDEN) — сразу в merged-словарь, ДО расчёта delta, чтобы
    # он попал и в сохранённый патч, и в `enabled_now` ниже (условие resume_link/mini_* читает
    # именно это поле, reg_engine.enabled_steps).
    if resume_type_patch is not None:
        new_answers["resume_type"] = resume_type_patch
    # Квик 260912-l53: обнуляем ВЕСЬ набор колонок шага в объединённых ответах — до расчёта
    # `delta`, чтобы дальнейший код (spec/`enabled_now`) видел уже очищенное состояние.
    for col in cleared_columns:
        new_answers[col] = None
    # УАТ 10-11.09 (квик 260911-2kb, пункт 5): живой баг — первый PATCH из приложения по уже
    # поданной анкете (например `uploadResume` бутстрапит черновик `{version: 0, answers: {}}`)
    # обнулял анкету делегату. `_load_context` подставляет снимок ответов из `users`
    # (`answers_from_user_row`) ТОЛЬКО в ветке «строки `reg_drafts` нет вовсе» — `ctx["answers"]`
    # уже несёт этот снимок. Но раньше `delta` считалась ПРОТИВ него всегда, а
    # `upsert_reg_draft` на INSERT кладёт в `answers` НОВОЙ строки ровно `delta` (существующей
    # строки для слияния ещё нет) — снимок из `users` терялся, оставался только что отвеченный
    # шаг. База при этом была цела (`finalize_data` в режиме `edit` достраивает полный набор из
    # `users`), но делегат видел пустую анкету. Когда строка создаётся ЭТИМ запросом
    # (`ctx["draft"] is None`), базой для дельты берём ПУСТОЙ словарь — тогда весь снимок
    # (уже подмешанный в `new_answers` через `ctx["answers"]` выше) уезжает в `patch` и
    # персистится в новой строке. Когда строка уже есть — поведение прежнее байт-в-байт.
    baseline = ctx["answers"] if ctx["draft"] else {}
    delta = {col: val for col, val in new_answers.items() if baseline.get(col) != val}
    # Пункт 5 objective (квик 260912-l53): у делегата без строки `reg_drafts` `baseline` для
    # очищаемой колонки часто вообще НЕ содержит ключ (снимок из `users` без файла резюме) —
    # «не было ключа -> стало None» даёт `baseline.get(col) != val` == False, и очистка не
    # попала бы в `delta`, то есть не персистировалась бы. Кладём принудительно, после
    # расчёта дельты, а не полагаемся на сравнение со снимком.
    for col in cleared_columns:
        delta[col] = None

    # Quick 260904-3vm (D2): контракт `reg_drafts.step` = шаг, который ЕЩЁ НЕ ОТВЕЧЕН — ровно
    # то, что штампует бот последним действием хода (registration.py::_stamp_reg_step штампует
    # ЗАДАВАЕМЫЙ вопрос), и то, что читают reg_resume.py::resume_from_draft и
    # form.js::stepIndexFromKey. `body.step`, наоборот, приходит как ТОЛЬКО ЧТО ОТВЕЧЕННЫЙ шаг
    # (form.js::goNext) — переводим один в другой здесь, один раз, а не в каждом читателе.
    step_to_store = body.step
    if body.step:
        enabled_now = await reg_engine.enabled_steps({**new_answers, "participant_type": effective_track})
        # Приёмка 16.09 (п.1): порядок шагов приложения = `form_spec(ask_full_name=True)`, и
        # указатель «следующий шаг» обязан считаться по ТОМУ ЖЕ списку. Иначе ответ на ФИО
        # (шага нет в `enabled_steps` — он вне REG_FLOW) оставлял `step` == "full_name", и
        # мастер вечно переспрашивал имя.
        if reg_engine.FULL_NAME_STEP not in enabled_now:
            enabled_now = [reg_engine.FULL_NAME_STEP, *enabled_now]
        # Приёмка 15.09 (п.3б): карточка «Образование» отвечает на ВСЮ группу одним нажатием —
        # следующий вопрос обязан быть тем, что идёт ЗА группой, а не её же «ВУЗ» (иначе
        # мастер после карточки переспрашивал ВУЗ отдельным экраном). Считает `reg_engine`,
        # одним правилом с деградацией типа; карточка выключена -> `body.step` как раньше.
        anchor = reg_engine.advance_anchor(
            body.step, enabled_now, await reg_engine.form_v2_flags(ctx["event_city"]),
        )
        if anchor in enabled_now:
            idx = enabled_now.index(anchor)
            if idx + 1 < len(enabled_now):
                step_to_store = enabled_now[idx + 1]
            else:
                # UAT 07.09 (T-d6t-04): отвеченный шаг был последним включённым — «не отвечено
                # ничего» это МАРКЕР, а не последний отвеченный вопрос. Иначе бот, читающий
                # тот же столбец, переспрашивает уже отвеченное («✍️ Продолжить в чате»).
                step_to_store = reg_engine.STEP_DONE

    # Квик 260923-p37 (D-06): «единственный открытый город» подставляется и приложению — той же
    # логикой, что `_city_fork_then_continue` бота, когда развилка вообще не нужна (открыт ровно
    # один город). Только для НОВОЙ подачи и только когда город ещё не выбран ни через deep-
    # link, ни через PATCH этого запроса — правку (kind == "edit") это не касается.
    final_event_city = pre_patch.get("event_city") or ctx["event_city"]
    if ctx["kind"] == "new" and not final_event_city:
        try:
            gate_kind, gate_code = await reg_engine.city_gate(None)
            if gate_kind == "go" and gate_code:
                final_event_city = gate_code
        except Exception as e:
            logger.error("reg draft patch: city_gate auto-fill failed telegram_id=%s: %s", p.telegram_id, e)

    # Quick 260904-3vm (эстафета): "ничей" черновик (holder is None — пуст или только что
    # создаётся) занимается МОЛЧА приложением; уже занятый приложением — как раньше, без событий.
    silent_takeover = ctx["holder"] is None
    visible_change = _visible_draft_change(
        ctx, step_patch, cleared_columns, pre_patch, resume_type_patch, conflicts,
    )
    await upsert_reg_draft(
        p.telegram_id,
        kind=ctx["kind"],
        participant_type=effective_track,
        event_city=final_event_city,
        step=step_to_store,
        patch=delta,
        source="miniapp",
        active_surface=SURFACE_APP if silent_takeover else None,
    )
    if silent_takeover:
        # FSM бота могла остаться в анкете с прошлого захода (делегат начал в чате, ушёл, а
        # потом открыл пустой черновик в приложении) — сбрасываем на всякий случай.
        await enqueue("reg_fsm_reset", {"telegram_id": p.telegram_id, "reason": "takeover"})
    if visible_change and ctx["kind"] == "new":
        # Одна принятая правка — одно событие registration. Журнал черновика (03) для правки
        # уже поданной анкеты остаётся в note_change; для новой подачи его не дублируем.
        prior_answers = bool(ctx.get("answers"))
        await _reg_intent(
            p.telegram_id,
            "stepped" if prior_answers else "started",
            step="save" if prior_answers else "start",
            city=final_event_city,
            via=p.via,
            button="nav_form",
        )
    else:
        _note_form_change(p, visible_change)

    # Квик 260915-4mv: `resume` в `clear` обнуляет колонки-черновика выше (в `reg_drafts`),
    # но `users.resume_url` (ссылка Некстклауда) и ячейка «Резюме (ссылка)» в листе — за
    # пределами reg_drafts, их ставит только `_apply_resume_url` (тем же путём, что запись
    # ссылки при загрузке). Дёргаем его симметрично, только когда есть что чистить (нет
    # смысла звать Sheets впустую) — fail-soft: сбой не должен ломать ответ PATCH делегату.
    if "resume" in body.clear:
        user_row = ctx.get("user_row")
        if user_row and user_row.get("resume_url"):
            from services.registration.reg_finalize import _apply_resume_url
            try:
                await _apply_resume_url(p.telegram_id, user_row, None)
            except Exception as e:
                logger.error(f"Failed to clear resume_url for {p.telegram_id}: {e}")

    # T-21-08: в лог — только имена полей/колонок, значения не пишутся.
    logger.info(
        "reg draft patch telegram_id=%s step=%s base_version=%s pre=%s columns=%s cleared=%s",
        p.telegram_id, step_to_store, body.version, sorted(pre_patch), sorted(delta.keys()),
        sorted(cleared_columns),
    )
    resp = await _draft_response(p.telegram_id, bot_username=request.app.state.cfg.bot_username)
    resp["conflicts"] = conflicts
    return resp


# ── POST /app/api/reg/draft/takeover, /release ──────────────────────────────────────────────

@router.post("/app/api/reg/draft/takeover")
async def draft_takeover(
    request: Request,
    p: Principal = Depends(form_gate),
    _: Principal = Depends(require_section("form")),
) -> dict:
    """Кнопка «Забрать сюда» на плите «анкета сейчас в чате» — явный захват владения
    приложением. Черновика может не быть вовсе (мастер просто откроется пустым) — маршрут
    всё равно 200. Событие сброса FSM бота ставится ТОЛЬКО при реальной смене держателя
    (holder != app) — повторный тап по уже забранному черновику молчит: outbox
    (services/infra/miniapp_outbox.py::_reset_fsm) шлёт делегату сообщение о переносе анкеты на
    КАЖДУЮ такую строку, и без этого условия пять тапов подряд превращались в пять сообщений."""
    ctx = await _load_context(p.telegram_id)
    await set_reg_draft_surface(p.telegram_id, SURFACE_APP)
    if ctx["holder"] != SURFACE_APP:
        await enqueue("reg_fsm_reset", {"telegram_id": p.telegram_id, "reason": "takeover"})
    # `_draft_response` ниже намеренно зовётся БЕЗ `ctx` — второй `_load_context` внутри неё
    # стоит дороже, но контекст, снятый здесь (ДО `set_reg_draft_surface`), несёт старый
    # `holder`, и ответ соврал бы плитой «анкета в чате» делегату, который её только что забрал.
    return await _draft_response(p.telegram_id, bot_username=request.app.state.cfg.bot_username)


@router.post("/app/api/reg/draft/release")
async def draft_release(
    p: Principal = Depends(form_gate),
    _: Principal = Depends(require_section("form")),
) -> dict:
    """Кнопка «Продолжить в чате» — отдаёт владение ПЕРЕД тем, как приложение откроет
    deep-link, иначе гвард бота (handlers/reg/reg_handoff.py) отбил бы делегата же его собственным
    вводом. Без outbox: бот и так заберёт анкету по deep-link `?start=continue` через
    существующий экран «Продолжить / Заново» (D-17/D-18)."""
    await set_reg_draft_surface(p.telegram_id, SURFACE_BOT)
    return {"ok": True}


class WithdrawBody(BaseModel):
    confirm: bool = False


@router.post("/app/api/reg/draft/withdraw")
async def draft_withdraw(
    body: WithdrawBody | None = None,
    p: Principal = Depends(form_gate),
    _: Principal = Depends(require_section("form")),
) -> dict:
    """Drop the in-progress overlay only. The submitted application stays."""
    ctx = await _load_context(p.telegram_id)
    if not ctx.get("submitted"):
        raise HTTPException(409, {"reason": "nothing_to_keep"})
    if not (body and body.confirm):
        raise HTTPException(409, {"reason": "confirm_required", "text": _WITHDRAW_ASK})
    await delete_reg_draft(p.telegram_id)
    await enqueue("reg_fsm_reset", {"telegram_id": p.telegram_id, "reason": "withdraw"})
    status = (ctx["user_row"] or {}).get("status")
    return {"ok": True, "status": status, "text": _WITHDRAW_DONE}


@router.get("/app/api/reg/participation/withdraw")
async def participation_withdraw_get(
    p: Principal = Depends(form_gate),
    _: Principal = Depends(require_section("form")),
) -> dict:
    """Статус запроса организаторам. Заявку, явку и чужие строки не меняет."""
    ctx = await _load_context(p.telegram_id)
    status = (ctx["user_row"] or {}).get("status")
    if not ctx.get("submitted"):
        return {"request": None, "status": status, "can_withdraw_participation": False}
    return {
        "request": await participation_withdraw.view(p.telegram_id),
        "status": status,
        "can_withdraw_participation": True,
    }


@router.post("/app/api/reg/participation/withdraw")
async def participation_withdraw_post(
    body: WithdrawBody | None = None,
    p: Principal = Depends(form_gate),
    _: Principal = Depends(require_section("form")),
) -> dict:
    """Просьба больше не участвовать. Черновик правок и статус анкеты остаются."""
    from miniapp.timeutil import now_msk_naive

    ctx = await _load_context(p.telegram_id)
    if not ctx.get("submitted"):
        raise HTTPException(409, {"reason": "nothing_to_withdraw"})
    if not (body and body.confirm):
        raise HTTPException(409, {
            "reason": "confirm_required",
            "text": participation_withdraw.ASK,
        })
    opened = await participation_withdraw.open_request(p.telegram_id)
    await enqueue_miniapp_outbox_once(
        "participation_withdraw",
        {"telegram_id": p.telegram_id, "question_id": opened["question_id"]},
        now_msk_naive().strftime("%Y-%m-%d %H:%M:%S"),
    )
    status = (ctx["user_row"] or {}).get("status")
    return {
        "ok": True,
        "created": opened["created"],
        "text": opened["text"],
        "status": status,
        "request": await participation_withdraw.view(p.telegram_id),
    }


# ── POST /app/api/reg/consent/{key} ──────────────────────────────────────────────────────

@router.post("/app/api/reg/consent/{key}")
async def draft_consent(
    key: str,
    p: Principal = Depends(form_gate),
    _: Principal = Depends(require_section("form")),
) -> dict:
    ctx = await _load_context(p.telegram_id)
    consent_city = ctx["event_city"]
    if ctx["kind"] == "new" and not consent_city:
        gate, consent_city = await reg_engine.city_gate(None)
        if gate != "go":
            raise HTTPException(409, {"reason": "city_required"})
    valid_keys = {
        consent_key
        for _label, consent_key in await reg_engine.registration_consent_entries(consent_city)
    }
    if key not in valid_keys:
        raise HTTPException(400, {"reason": "bad_key"})
    # Quick 260907-4ai: в вебе разметки кнопки на сервере нет — снимок берём из той же
    # настройки, которой отрисована форма (см. строку ~189 этого же файла).
    raw_button = await get_setting_typed_for_city("consent_button_text", consent_city) or "Согласен(-на)"
    version = await current_consent_version(consent_city)
    await record_user_consent(
        p.telegram_id, key, consent_version=version,
        raw_button=raw_button, city_code=consent_city,
    )
    return {"ok": True, "key": key}


# ── POST /app/api/reg/lang (план 30-05, задача 4, A2-07) ─────────────────────────────────
#
# Настройки в шапке мастера: группа «Язык анкеты» видна только при включённом модуле
# (`delegate_lang_enabled`, фаза 27), переключение зовёт ТОТ ЖЕ `set_user_lang`, что бот
# (`handlers/reg/reg_lang.py`) — второй точки записи `users.lang` не заводим. `form_gate`, не
# `delegate_gate` — тот же гейт, что у остальных ручек анкеты (незарегистрированный делегат
# посреди мастера тоже может переключить язык).

class LangPatch(BaseModel):
    lang: str


@router.post("/app/api/reg/lang")
async def set_lang(
    body: LangPatch,
    p: Principal = Depends(form_gate),
    _: Principal = Depends(require_section("form")),
) -> dict:
    if await get_setting_typed("delegate_lang_enabled") != "on":
        raise HTTPException(403, {"reason": "lang_module_off"})
    if body.lang not in ("ru", "en"):
        raise HTTPException(400, {"reason": "bad_field", "field": "lang"})
    await set_user_lang(p.telegram_id, body.lang)
    # Те же две фразы, что handlers/reg/reg_lang.py::_LANG_CONFIRM. Импорт хендлера
    # сюда тянет регистрацию роутера бота.
    confirm = {
        "ru": "✅ Русский язык выбран.",
        "en": "✅ English selected.",
    }[body.lang]
    return {"lang": body.lang, "confirm": confirm}


# ── POST /app/api/reg/draft/submit ───────────────────────────────────────────────────────

# Колонки черновика, по которым видно, что в правке трогали резюме: выбор ветки развилки
# (`resume_type`), загрузка/удаление файла (`resume_file_id`; «×» очищает весь набор колонок
# шага) или текст резюме. Правка посторонних полей сюда не относится.
_RESUME_TOUCH_COLUMNS = ("resume_type", "resume_file_id", "resume_text")
# Колонки файла резюме: снимаются, когда резюме — текстом.
_RESUME_FILE_COLUMNS = ("resume_file_id", "resume_file_name")
# Ветки развилки, у которых резюме лежит не в файле и не в тексте, — гард их не трогает.
_RESUME_OTHER_TYPES = ("none", "link", "mini")


async def _resume_submit_check(ctx: dict) -> tuple[bool, dict]:
    """Гард резюме на подаче анкеты из приложения: `(missing, patch)`.

    `missing` — подавать нельзя: шаг «Резюме» включён, режим допускает файл (`fork`/
    `file_or_text`), а резюме нет ни файлом, ни текстом (квик 27.09: выбран «файл», файл не
    доехал; ревью 10.10: и без выбора/с «текстом», но пустым). Ветки `none`/`link`/`mini` не
    трогаются — у них ответ в других шагах.

    `patch` — правка черновика перед подачей (кладёт вызывающий):
    - тип «файл», файла нет, а в этой анкете есть текст (приёмка 09.10 — загрузка упала,
      делегат написал текстом) → тип «текст», в любом режиме, включая `text_only` (там старый
      `resume_type="file"` иначе уходил с «Файл» без файла);
    - тип «текст», а файл остался (загрузили, потом выбрали «Текстом») → файл снимается.

    В правке — только если в ЭТОЙ правке трогали резюме (`_RESUME_TOUCH_COLUMNS`): правка
    телефона не блокируется старой потерей файла. Значение из черновика правки побеждает
    `users` даже когда оно пустое — явное `None` после «×» значит «файл удалён». Файлом
    считается только `resume_file_id`: `resume_url` у текстового резюме — ссылка облака на .txt.
    Текст для смены типа берётся только из черновика: старый текст в `users` при выборе «файла»
    в правке не спасает (делегат сам выбрал файл)."""
    kind = ctx["kind"]
    if kind == "edit":
        # Без строки черновика `answers` — снимок `users`, а не правка; подавать там нечего
        # (submit ответит no_draft), гард не нужен.
        if not ctx["draft"]:
            return False, {}
        answers = ctx["answers"]
        if not any(column in answers for column in _RESUME_TOUCH_COLUMNS):
            return False, {}
        user_row = ctx["user_row"] or {}
    else:
        answers = ctx["answers"]
        user_row = {}

    mode = await reg_engine.resume_mode(ctx["event_city"])

    def _value(column: str):
        return answers[column] if column in answers else user_row.get(column)

    resume_type = _value("resume_type")
    has_file = bool(_value("resume_file_id"))
    draft_text = str(answers.get("resume_text") or "").strip()
    any_text = str(_value("resume_text") or "").strip()

    patch: dict = {}
    if resume_type == "file" and not has_file and draft_text:
        resume_type = "text"
        patch["resume_type"] = "text"
    if resume_type == "text" and has_file:
        has_file = False
        for column in _RESUME_FILE_COLUMNS:
            patch[column] = None

    if mode not in ("fork", "file_or_text") or resume_type in _RESUME_OTHER_TYPES:
        return False, patch
    if has_file or (resume_type != "file" and any_text):
        return False, patch

    snapshot = {**reg_engine.answers_from_user_row(ctx["user_row"] if kind == "edit" else None), **answers}
    enabled = await reg_engine.enabled_steps(
        {**snapshot, "participant_type": ctx["effective_track"]}, ctx["event_city"],
    )
    return "resume" in enabled, patch


# Текст sendMessage — не длиннее 4096. Кнопка канала в лимит текста не входит.
_TG_MESSAGE_LIMIT = 4096


def _channel_chat_payload(chat_text: str, channel: dict | None) -> tuple[str, dict | None]:
    """Видимая копия ссылки остаётся, пока сообщение влезает в лимит.

    Подпись кнопки — до 64 символов, и вместе со ссылкой она может перешагнуть
    4096. Тогда в чат уходит исходный текст, а ссылка остаётся на кнопке.
    """
    if not channel:
        return chat_text, None
    markup = channel.get("reply_markup")
    combined = f"{chat_text}\n\n{channel.get('visible') or ''}"
    if len(combined) <= _TG_MESSAGE_LIMIT:
        return combined, markup
    return chat_text, markup


@router.post("/app/api/reg/draft/submit")
async def draft_submit(
    request: Request,
    p: Principal = Depends(form_gate),
    _: Principal = Depends(require_section("form")),
) -> dict:
    # Квик 260911-w2m: ПЕРВОЕ действие функции — до согласий, обязательно до
    # `claim_reg_draft` (захваченный при отказе черновик остался бы залоченным). Маршрут не
    # собирал `ctx` сам до этого квика — один лишний проход по `_load_context` (тому же
    # источнику правды, что GET/PATCH), не вторая копия правила.
    ctx = await _load_context(p.telegram_id)
    lang, tr_map = await i18n.context(p.telegram_id)
    lang = lang if lang in ("ru", "en") else "ru"
    edit_can_edit, edit_closed_text = await _edit_gate(ctx)
    if not edit_can_edit:
        raise HTTPException(409, {
            "reason": "edit_closed",
            "text": i18n.tr(edit_closed_text, lang, tr_map) if edit_closed_text else edit_closed_text,
        })

    # T-21-05/D-23: серверная проверка обязательна — скрытия кнопки на фронте недостаточно.
    consent_steps = await reg_engine.get_consent_steps(ctx["event_city"])
    required_keys = [step_key.split(":", 1)[1] for step_key in consent_steps]
    if required_keys:
        try:
            version = await current_consent_version(ctx["event_city"])
            signed = {
                key for key, ver in await get_user_consent_versions(p.telegram_id)
                if ver == version
            }
        except Exception:
            # A failed version read must not look like "everything is signed".
            logger.error("consent version read failed telegram_id=%s", p.telegram_id)
            signed = set()
        missing = [key for key in required_keys if key not in signed]
        if missing:
            raise HTTPException(409, {
                "reason": "consent_required",
                "keys": missing,
                "text": await i18n.tr_setting_for_city(
                    "reg_form_consent_required_text", ctx["event_city"], lang, tr_map,
                ),
            })

    # Приёмка 16.09 (п.1): ФИО — обязательный ответ, но он не запись REG_FLOW, и общего
    # серверного гейта обязательных шагов у submit нет. Судья формата тот же, что у чата и у
    # PATCH (`reg_engine.validate_answer`) — текст ошибки не переписывается здесь. Проверка
    # стоит ДО `claim_reg_draft`: захваченный при отказе черновик остался бы залоченным.
    # При правке уже поданной анкеты имя может лежать ТОЛЬКО в `users` (черновик правки несёт
    # одно изменённое поле) — там же его берёт и `finalize_data` в режиме `edit`; требовать
    # его в черновике значило бы отбивать правку телефона у делегата с заполненным ФИО.
    name_value = ctx["answers"].get("full_name")
    if not name_value and ctx["kind"] == "edit" and ctx["user_row"]:
        name_value = ctx["user_row"].get("full_name")
    _name, name_error = reg_engine.validate_answer(reg_engine.FULL_NAME_STEP, name_value)
    if name_error:
        raise HTTPException(400, {
            "reason": "invalid",
            "errors": {"full_name": name_error},
        })

    # Квик 27.09: выбран «файл», а файла на сервере нет (мастер не дождался загрузки) —
    # не подаём анкету: после подачи загрузка получает 403 и файл теряется. Тоже ДО claim.
    resume_missing, resume_patch = await _resume_submit_check(ctx)
    if resume_missing:
        logger.info("reg draft submit refused telegram_id=%s reason=resume_file_missing", p.telegram_id)
        raise HTTPException(400, {
            "reason": "resume_file_missing",
            "text": await i18n.tr_setting_for_city(
                "reg_form_resume_file_missing_text", ctx["event_city"], lang, tr_map,
            ),
        })
    if resume_patch:
        # Тип и файл резюме приводим к правде до подачи, иначе в листе и карточке модерации
        # стоит «Файл» без файла или «Текстом» с файлом.
        await upsert_reg_draft(p.telegram_id, kind=ctx["kind"], patch=resume_patch, source="miniapp")

    # Квик 27.09: новая анкета без города при нескольких открытых городах доходила до users с
    # NULL. Город берём из уже известного (та же цепочка, что у бота), один открытый —
    # подставляем, иначе возвращаем делегата к выбору города. Тоже ДО claim.
    if ctx["kind"] == "new" and ctx["draft"] and not ctx["event_city"] and await cities_module_on():
        from services.cities.known_city import known_city
        city_kind, city_code = await reg_engine.city_gate(await known_city(p.telegram_id))
        if city_kind == "go" and city_code:
            await upsert_reg_draft(p.telegram_id, kind="new", event_city=city_code, source="miniapp")
        elif city_kind in ("fork", "closed"):
            logger.info("reg draft submit refused telegram_id=%s reason=city_required", p.telegram_id)
            raise HTTPException(409, {
                "reason": "city_required",
                "text": i18n.tr(await get_setting_typed("city_fork_text"), lang, tr_map),
            })

    # Ссылка попытки до удаления черновика. Ответы в неё не входят.
    flow_id = None
    if ctx["kind"] == "new":
        flow_id = await _reg_intent(
            p.telegram_id, "stepped", step="submit", city=ctx.get("event_city"), via=p.via,
        )
    # T-21-02: claim перед финалом — второй submit (гонка с чатом) получает 409, не вторую запись.
    draft = await claim_reg_draft(p.telegram_id)
    if draft is None:
        # UAT 21-12 находка 1 (round 2): claim ничего не нашёл по ДВУМ разным причинам —
        # строки `reg_drafts` вообще нет (обзор правки не PATCH-ил ни одного поля перед
        # отправкой, D-26) или строка есть, но уже отправляется (гонка с чатом, T-21-02).
        # Раньше обе ветки отвечали одним и тем же вводящим в заблуждение `already_submitting`
        # — делегат читал «уже отправляется», хотя правка просто не сохранилась.
        if await get_reg_draft(p.telegram_id) is None:
            raise HTTPException(409, {
                "reason": "no_draft",
                "text": await i18n.tr_setting_for_city("reg_form_no_draft_text", ctx["event_city"], lang, tr_map),
            })
        raise HTTPException(409, {"reason": "already_submitting"})

    if flow_id:
        meta = dict(draft.get("meta") or {})
        meta["analytics_flow_id"] = flow_id
        meta["analytics_channel"] = "miniapp"
        if p.via == "cookie":
            meta["analytics_via"] = "cookie"
        draft = {**draft, "meta": meta}
    try:
        result = await finalize_data(p.telegram_id, p.username, draft)
    except Exception:
        # finalize_data сама освобождает claim (release_reg_draft) перед пробросом исключения.
        logger.exception("reg draft submit: finalize_data failed telegram_id=%s", p.telegram_id)
        raise HTTPException(500, {"reason": "server_error"})

    if result.get("resubmit_denied"):
        _ok, closed = await reg_edit_policy.resubmit_gate(ctx.get("user_row"))
        raise HTTPException(409, {
            "reason": "edit_closed",
            "text": i18n.tr(closed, lang, tr_map) if closed else closed,
        })

    event_city = draft.get("event_city")
    auto_rejected = bool(result.get("auto_rejected"))
    if not auto_rejected:
        try:
            await _queue_lookup_answers(p.telegram_id, draft)
        except Exception:
            logger.exception("reg submit: lookup moderation unavailable")
    pending_new = False
    if auto_rejected:
        # Правило автоотказа уже отклонило заявку; текст отказа делегату в чат пришлёт бот
        # (post_finalize из очереди). Экран показывает тот же текст из журнала, а не «Заявка
        # принята», и без оффера реф-ссылки.
        entry = await db.get_live_auto_reject_log_entry(p.telegram_id)
        try:
            texts = [t for t in json.loads((entry or {}).get("reject_texts") or "[]") if t]
        except (TypeError, ValueError):
            texts = []
        heading = "\n\n".join(texts) or await get_setting_typed_for_city("reject_text", event_city)
        body = None
    elif result["mode"] == "new":
        heading = await get_setting_typed_for_city("reg_form_complete_heading_text", event_city)
        body = await get_setting_typed_for_city("reg_form_complete_body_text", event_city)
        pending_new = result.get("status") == "pending"
    else:
        heading = await resolve_delegate_text(
            result["mode"],
            remoderated=result["remoderated"],
            resubmitted=result["resubmitted"],
            event_city=event_city,
        )
        body = None

    kind_event = "reg_finalized" if result["mode"] == "new" else "reg_edited"
    out_payload = {"telegram_id": p.telegram_id}
    if kind_event == "reg_finalized" and flow_id:
        out_payload["analytics"] = {
            "flow_id": flow_id, "role": "participant", "channel": "miniapp",
        }
    await enqueue(kind_event, out_payload)
    # Quick 260904-3vm (эстафета): второй слой к гварду бота (handlers/reg/reg_handoff.py) — гвард
    # закрывает окно до 30 с, пока эта джоба очереди не проснулась. Молча — приложение уже
    # показало делегату экран «Заявка принята», второе уведомление не нужно.
    await enqueue("reg_fsm_reset", {"telegram_id": p.telegram_id, "reason": "submitted"})
    logger.info(
        "reg draft submit telegram_id=%s mode=%s status=%s", p.telegram_id, result["mode"], result["status"],
    )

    # Задача «Mini App на английском»: уведомление в ЧАТ остаётся русским байт-в-байт (перевод
    # чата — зона другого исполнителя, LANG-08/договорённость плана) — chat_text строится из
    # НЕпереведённых heading/body. Фразу «на проверке» к чату клеим тоже по-русски.
    # Экран приложения сначала переводит исходную пару (фолбэк оставляет русский объект),
    # и только потом решает, нужна ли фраза «на проверке» — уже на языке этой пары.
    channel = None
    if result["mode"] == "new" and not auto_rejected:
        try:
            from services.registration.channel import channel_cta
            channel = await channel_cta(event_city)
        except Exception:
            logger.exception("reg channel cta failed telegram_id=%s", p.telegram_id)
    chat_heading, chat_body = heading, body
    if pending_new:
        chat_heading, chat_body = pending_review_pair(heading, body)
    chat_text = chat_heading if not chat_body else f"{chat_heading}\n{chat_body}"
    if chat_text and not auto_rejected:
        sent, markup = _channel_chat_payload(chat_text, channel)
        try:
            await telegram_api.send_message(
                request.app.state.cfg, p.telegram_id, sent, reply_markup=markup,
            )
        except TelegramApiError as exc:
            logger.warning(
                "reg draft submit: chat notify failed telegram_id=%s (%s)", p.telegram_id, exc.reason,
            )

    heading_app = i18n.tr(heading, lang, tr_map) if heading else heading
    body_app = i18n.tr(body, lang, tr_map) if body else body
    if pending_new:
        heading_app, body_app = pending_review_pair(heading_app, body_app, lang=lang, tr_map=tr_map)
    response = {
        "mode": result["mode"], "status": result["status"], "heading": heading_app, "body": body_app,
        # Квик 12.09 (UI-аудит, пункт 2): подпись кнопки выхода на терминальном экране —
        # раньше это была одна иконка check без текста и без aria-label (accessibility BLOCKER).
        "home_cta": await i18n.tr_setting_for_city(
            "miniapp_form_complete_home_cta_text", event_city, lang, tr_map,
        ),
    }
    if channel:
        response["channel"] = {"label": channel["label"], "url": channel["url"]}
    # Предложение реф-ссылки на экране «Заявка принята» (паритет с чатом бота). Правила входа —
    # services.amb.amb_status: при набранном лимите и у отказанного блока нет; кандидату (режим
    # отбора, «да» в анкете) — подтверждение и сразу его ссылка, независимо от тумблера.
    if result["mode"] == "new" and not auto_rejected:
        from services.amb import amb_status
        try:
            amb_state = await amb_status.delegate_state(p.telegram_id)
        except Exception:
            logger.exception("reg draft submit: delegate_state failed telegram_id=%s", p.telegram_id)
            amb_state = "open"
        if amb_state == "candidate":
            response["ambassador_note"] = await city_text("amb_candidate_ack_text", p.telegram_id, lang=lang, tr_map=tr_map)
            response["ambassador_link"] = await _ambassador_link_payload(request, p.telegram_id)
        elif amb_state not in ("full", "declined") and await get_setting_typed_for_city(
            "reg_offer_ref_link", event_city,
        ) == "on":
            response["ambassador"] = {
                "heading": await i18n.tr_setting_for_city(
                    "miniapp_form_ambassador_offer_heading_text", event_city, lang, tr_map,
                ),
                "body": await i18n.tr_setting_for_city(
                    "miniapp_form_ambassador_offer_body_text", event_city, lang, tr_map,
                ),
                "cta": await i18n.tr_setting_for_city(
                    "miniapp_form_ambassador_cta_text", event_city, lang, tr_map,
                ),
                "later": await i18n.tr_setting_for_city(
                    "miniapp_form_ambassador_later_text", event_city, lang, tr_map,
                ),
            }
    return response


# ── POST /app/api/reg/ambassador ─────────────────────────────────────────────────────────

async def _ambassador_link_payload(request: Request, telegram_id: int) -> dict:
    """Блок «Ваша ссылка»: ссылку строит сервер (`ref_code` = `telegram_id`), фронт её не
    собирает. `note` — где найти ссылку потом, `{section}` — подпись раздела хаба."""
    bot_username = request.app.state.cfg.bot_username
    link = reg_engine.build_referral_link(bot_username, telegram_id) if bot_username else None
    user = await get_user(telegram_id)
    event_city = user.get("event_city") if user else None
    lang, tr_map = await i18n.context(telegram_id)
    lang = lang if lang in ("ru", "en") else "ru"
    note_tpl = await i18n.tr_setting_for_city(
        "miniapp_form_ambassador_link_note_text", event_city, lang, tr_map,
    )
    section_label = await i18n.tr_setting_for_city(
        "miniapp_hub_referral_label_text", event_city, lang, tr_map
    )
    note = note_tpl.replace("{section}", section_label or "") if note_tpl else None
    return {
        "link": link,
        "heading": await i18n.tr_setting_for_city(
            "miniapp_form_ambassador_link_heading_text", event_city, lang, tr_map
        ),
        "copy_button": await i18n.tr_setting_for_city(
            "miniapp_form_ambassador_copy_button_text", event_city, lang, tr_map
        ),
        "copied_toast": await i18n.tr_setting_for_city(
            "miniapp_form_ambassador_copied_toast_text", event_city, lang, tr_map
        ),
        "note": note,
    }


@router.post("/app/api/reg/ambassador")
async def draft_ambassador(
    request: Request,
    p: Principal = Depends(form_gate),
    _: Principal = Depends(require_section("form")),
) -> dict:
    """«Хочу свою ссылку» — вход через `services.amb.amb_status.request_join` (`telegram_id` только
    из initData): `state` = active | candidate | full, при full ничего не пишется и ссылки нет."""
    from services.amb import amb_status
    result = await amb_status.request_join(p.telegram_id, source="button_app")
    if result.outcome in ("full", "declined"):
        lang, tr_map = await i18n.context(p.telegram_id)
        lang = lang if lang in ("ru", "en") else "ru"
        return {"state": "full", "message": await city_text("amb_slots_full_text", p.telegram_id, lang=lang, tr_map=tr_map)}
    payload = await _ambassador_link_payload(request, p.telegram_id)
    if result.outcome in ("candidate", "already_candidate"):
        lang, tr_map = await i18n.context(p.telegram_id)
        lang = lang if lang in ("ru", "en") else "ru"
        payload["state"] = "candidate"
        payload["status_note"] = await city_text("amb_candidate_ack_text", p.telegram_id, lang=lang, tr_map=tr_map)
    else:
        payload["state"] = "active" if result.outcome in ("active", "already_active") else "none"
    return payload


# ── Поиск по справочнику ВУЗ/город (A2-03) ──────────────────────────────────────────────────

# Phase 30 (30-02, A2-03): шаг -> вид справочника `services.registration.lookup` (закрытый словарь
# "university"/"city"). Кроме этих двух шагов у `step_type_v2` в этой фазе типа `lookup`
# нет (30-01-SUMMARY.md) — карта заведомо покрывает всё множество lookup-шагов сегодня, расти
# ей вместе с `_STEP_TYPE_V2_OVERRIDES` в `domain/regform/engine.py`, если появится третий.
_STEP_TO_LOOKUP_KIND = {"university": "university", "city": "city"}

# Короче двух символов — «поиск» по одной букве не сигнал, а лишняя нагрузка на БД на каждое
# нажатие клавиши (T-30-04); чипы всё равно отдаются.
_SUGGEST_MIN_QUERY_LEN = 2
_SUGGEST_CHIPS_LIMIT = 8
_SUGGEST_RESULTS_LIMIT = 10


async def _queue_lookup_answers(telegram_id: int, draft: dict) -> None:
    """Отправляем на разбор только окончательный ответ, а не промежуточный ввод."""
    answers = draft.get("answers") or {}
    flags = await reg_engine.form_v2_flags(draft.get("event_city"))
    if reg_engine.degrade_kind("lookup", flags) != "lookup":
        return
    for step, kind in _STEP_TO_LOOKUP_KIND.items():
        value = answers.get(reg_engine.STEP_TO_COLUMN[step])
        if not isinstance(value, str) or not value.strip():
            continue
        if not await reg_engine.lookup_other_allowed(step):
            continue
        if any((await reg_engine.lookup_render_flags(step, flags)).values()):
            await enqueue_merge(kind, value, step, telegram_id)


@router.get("/app/api/reg/suggest")
async def reg_suggest(
    step: str = "",
    q: str = "",
    p: Principal = Depends(form_gate),
    _: Principal = Depends(require_section("form")),
) -> dict:
    """Поиск по справочнику ВУЗ/город для типа шага `lookup` (A2-03, задача 4 плана 30-02) —
    рендер экрана делает план 30-03, здесь только данные. Судья формата — `services.registration.lookup`
    (нормализация/ранжирование/чипы), этот роутер не содержит собственных правил сравнения
    строк — та же дисциплина, что у `validate_answer` выше (T-21-05).

    `step` — ключ шага анкеты (не `kind` напрямую: фронт знает шаг, `kind` — закрытый словарь
    `services.registration.lookup`). Шаг ОБЯЗАН быть `reg_engine.step_type_v2(step) == "lookup"` — иначе
    (неизвестный шаг, шаг другого типа, делегат на устаревшей версии клиента после того, как
    менеджер выключил тумблер) отдаётся пустой ответ, НЕ 500 (T-30-04, тот же fail-soft
    принцип, что у `_STEP_TO_LOOKUP_KIND.get`).

    `q` обрезается по `reg_engine.MAX_LEN_DEFAULT` (T-30-04, DoS длинным `q`); короче
    `_SUGGEST_MIN_QUERY_LEN` символов — только чипы, без похода в `search_lookup` вовсе.
    `other_allowed` — план 30-07 задача 4: `reg_engine.lookup_other_allowed(step_key)` читает
    атрибут «свой вариант» списка-справочника (`<list_key>_other_allowed`), а не статический
    `reg_engine._OTHER_ALLOWED_STEPS` — тот теперь обслуживает только легаси choice-шаги.
    """
    step_key = (step or "").strip()
    kind = _STEP_TO_LOOKUP_KIND.get(step_key)
    if kind is None or reg_engine.step_type_v2(step_key) != "lookup":
        return {"chips": [], "results": [], "other_allowed": False}

    query_text = (q or "")[: reg_engine.MAX_LEN_DEFAULT]
    other_allowed = await reg_engine.lookup_other_allowed(step_key)

    # Контекст формы учитывает смену города в черновике и правку поданной
    # анкеты. Город прошлого сезона у возвращенца не наследуем.
    ctx = await _load_context(p.telegram_id)
    chips = await top_chips(kind, ctx["event_city"], limit=_SUGGEST_CHIPS_LIMIT)
    results: list[dict] = []
    if len(query_text.strip()) >= _SUGGEST_MIN_QUERY_LEN:
        results = await search_lookup(kind, query_text, limit=_SUGGEST_RESULTS_LIMIT)

    return {"chips": chips, "results": results, "other_allowed": other_allowed}


__all__ = ["router", "DraftPatch"]
