"""Анкета ВК поверх того же движка, что анкета Telegram.

Согласия ВК привязаны к отправителю и редакции документа.
Вилка вечеринки спрашивается, только если модуль её включил. Город решает city_gate.
"""
from __future__ import annotations

import contextvars
import logging
import secrets

from database.db import create_vk_user, get_vk_user, update_vk_user
from domain.regform.engine import (
    DRAFT_ONLY_COLUMNS,
    REG_STEP_TYPES,
    STEP_TO_COLUMN,
    apply_answer,
    city_fork_options,
    city_gate,
    columns_for_step,
    enabled_steps,
    options,
    party_track_options,
    pre_flow,
    prompt,
    studying_statuses,
    validate_answer,
    validate_city_choice,
    validate_track_choice,
)
from domain.settings.schema import get_setting_typed
from keyboards.vk_builders import (
    vk_choice_keyboard,
    vk_consent_keyboard,
    vk_main_menu_keyboard,
    vk_multi_keyboard,
    vk_start_keyboard,
)
from services.infra.timeutil import msk_now
from services.registration.consent import recollect_gate_on
from services.vk.consent import pending_consent, record_consent
from services.vk.vk_api_client import keyboard_for_send, send_vk_message
from services.vk.vk_fsm import (
    clear_vk_fsm_state,
    get_vk_fsm_data,
    get_vk_fsm_state,
    set_vk_fsm_data,
    set_vk_fsm_state,
)

logger = logging.getLogger(__name__)

# Идентификатор доставки приходит снаружи. Константа сюда не подставляется.
_DELIVERY: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "vk_analytics_delivery", default=None,
)


def _bind_delivery(delivery_key: str | None):
    text = str(delivery_key or "").strip()
    if not text or text in {"vk-registration", "vk-registration-open"}:
        text = None
    return _DELIVERY.set(text)


def _link_proof(user) -> dict:
    """Склейка только если сервер уже записал telegram_id. Совпадение имён не доказательство."""
    if not user:
        return {}
    telegram_id = user.get("telegram_id")
    if isinstance(telegram_id, str) and telegram_id.isdigit():
        telegram_id = int(telegram_id)
    if isinstance(telegram_id, int) and telegram_id > 0:
        return {"link_confirmed": True, "linked_telegram_id": telegram_id}
    return {}


async def _track_vk(
    vk_id: int, *, entry_type: str, outcome: str, step: str, button: str = "vk_start",
) -> None:
    from services.product_chat import _recording_on, track

    if not _recording_on():
        return
    try:
        user = await get_vk_user(vk_id)
    except Exception:
        logger.warning("VK analytics link proof skipped")
        user = None
    await track(
        surface="vk_registration", channel="vk", raw_id=vk_id,
        goal="registration", entry_type=entry_type, outcome=outcome,
        button=button, screen="vk_registration", step=step,
        delivery_key=_DELIVERY.get(),
        **_link_proof(user),
    )

_DONE = "Анкета отправлена."
_START_HINT = "Нажмите кнопку „Начать“ или напишите „Начать“, чтобы заполнить анкету."
_ALREADY = "У вас уже есть анкета."
_CITY_HINT = "Напишите город из списка."
_TRACK_HINT = "Напишите формат участия из списка."
_MULTI_HINT = (
    "Напишите один или несколько вариантов через запятую. "
    "Пункты можно нажать и сдать кнопкой «Готово»."
)


async def start_vk_registration(vk_id: int, delivery_key: str | None = None) -> None:
    """Начать или продолжить анкету. Сданная анкета второй раз не открывается."""
    token = _bind_delivery(delivery_key)
    try:
        await _start_vk_registration(vk_id)
    finally:
        _DELIVERY.reset(token)


async def _start_vk_registration(vk_id: int) -> None:
    user = await get_vk_user(vk_id)
    if user and user.get("status") in ("approved", "pending"):
        if await _consent_gate(vk_id, "registered", {"answers": {"event_city": user.get("event_city")}}):
            return
        await _track_vk(
            vk_id, entry_type="request_repeat", outcome="already_processed", step="start",
        )
        await send_vk_message(vk_id, _ALREADY)
        return
    data = await get_vk_fsm_data(vk_id)
    answers = dict(data.get("answers") or {})
    state = await get_vk_fsm_state(vk_id)
    if state and state != "city_fork" and await _consent_gate(vk_id, state, data):
        return
    if state == "vk":
        await _ask_next(vk_id, answers)
    elif state:
        await _ask_current(vk_id, state, answers, _stored_picks(data))
    else:
        await _track_vk(vk_id, entry_type="command", outcome="started", step="start")
        await _begin(vk_id, answers)


async def process_vk_registration_step(
    vk_id: int, text: str, payload: dict | None = None, delivery_key: str | None = None,
) -> None:
    """Ответ на текущий вопрос. Без шага «Начать» открывает анкету, иначе — подсказка.

    Кнопка другого шага не пишется в ответы. Нет payload — прежний разбор текста.
    Принятый ответ пишется в журнал только после сохранения на сервере.
    """
    token = _bind_delivery(delivery_key)
    try:
        await _process_vk_registration_step(vk_id, text, payload)
    finally:
        _DELIVERY.reset(token)


async def _process_vk_registration_step(
    vk_id: int, text: str, payload: dict | None,
) -> None:
    text = (text or "").strip()
    if not isinstance(payload, dict) or not payload:
        payload = None
    state = await get_vk_fsm_state(vk_id)
    if not state:
        if text.casefold() == "начать":
            await start_vk_registration(vk_id)
            return
        await send_vk_message(vk_id, _START_HINT, vk_start_keyboard())
        return
    data = await get_vk_fsm_data(vk_id)
    if state != "city_fork" and await _consent_gate(vk_id, state, data, payload):
        return
    if state == "vk":
        await start_vk_registration(vk_id)
        return
    answers = dict(data.get("answers") or {})
    picks = _stored_picks(data)
    if payload is not None and _other_step(payload, state):
        await _track_vk(vk_id, entry_type="button", outcome="denied", step="fail")
        await _ask_current(vk_id, state, answers, picks)
        return
    if state == "city_fork":
        await _take_city(vk_id, text, answers, payload)
        return
    if state == "party_fork":
        await _take_track(vk_id, text, answers, payload)
        return
    if REG_STEP_TYPES.get(state) == "multi":
        await _take_multi(vk_id, state, text, answers, picks, payload)
        return
    if payload is not None:
        choice = await options(state, answers.get("event_city"))
        value = payload.get("value")
        if not isinstance(value, str) or value not in choice:
            await _track_vk(vk_id, entry_type="button", outcome="denied", step="fail")
            await _ask_current(vk_id, state, answers)
            return
        raw = value
    else:
        raw = text
    value, error = validate_answer(state, raw)
    if error:
        await _track_vk(vk_id, entry_type="accepted_step", outcome="failed", step="fail")
        await send_vk_message(vk_id, error, await _reply_keyboard(state, answers))
        return
    statuses = await studying_statuses(answers.get("event_city"))
    answers = apply_answer(answers, state, value, studying_statuses=statuses)
    await _save(vk_id, answers)
    await _ask_next(vk_id, answers)


async def _begin(vk_id: int, answers: dict) -> None:
    kind, code = await city_gate(answers.get("event_city"))
    if kind in ("closed", "all_closed"):
        await _track_vk(vk_id, entry_type="accepted_step", outcome="failed", step="fail")
        await send_vk_message(vk_id, await _closed_text(kind, code))
        return
    if kind == "fork":
        await _remember(vk_id, "city_fork", answers)
        await _ask_city(vk_id)
        return
    if code and not answers.get("event_city"):
        answers["event_city"] = code
    await _after_city(vk_id, answers)


async def _consent_gate(vk_id: int, state: str, data: dict, payload: dict | None = None) -> bool:
    """Перехватить черновик до следующего ответа и вернуть на прерванный вопрос."""
    answers = data.get("answers") or {}
    city = answers.get("event_city")
    resume = data.get("resume", "after_city") if state == "consent" else state
    renew = resume == "registered"
    required = not renew or await recollect_gate_on(city)
    item = await pending_consent(vk_id, city) if required else None
    if (item and item.url and state == "consent" and payload
            and payload.get("step") == "consent" and data.get("offer")
            and payload.get("accept") == data["offer"]
            and data.get("document_hash") == item.document_hash
            and data.get("button") == item.button):
        await record_consent(vk_id, item, data["shown_button"])
        await _track_vk(vk_id, entry_type="accepted_step", outcome="stepped", step="confirm")
        item = await pending_consent(vk_id, city)

    if item:
        waiting = {"answers": answers, "resume": resume, "picks": _stored_picks(data)}
        keyboard = None
        if item.url:
            offer = secrets.token_hex(16)
            keyboard, shown = vk_consent_keyboard(item.url, item.button, offer)
            waiting.update(offer=offer, document_hash=item.document_hash, button=item.button,
                           shown_button=shown)
            message = (f"{item.text}\n\nОткройте PDF и прочитайте документ. "
                       f"Если согласны, нажмите «{shown}».")
        else:
            message = ("Документ согласия пока недоступен. Сообщите организаторам. "
                       "Когда документ появится, напишите «Начать».")
        await set_vk_fsm_data(vk_id, waiting)
        await set_vk_fsm_state(vk_id, "consent")
        await send_vk_message(vk_id, message, keyboard)
        return True

    if state != "consent":
        return False
    if renew:
        await clear_vk_fsm_state(vk_id)
        await send_vk_message(vk_id, _ALREADY)
    elif resume == "after_city":
        await _after_consent(vk_id, answers)
    elif resume == "vk":
        await _ask_next(vk_id, answers)
    else:
        picks = _stored_picks(data)
        await _remember(vk_id, resume, answers, picks)
        await _ask_current(vk_id, resume, answers, picks)
    return True


async def _after_city(vk_id: int, answers: dict) -> None:
    if not await _consent_gate(vk_id, "after_city", {"answers": answers}):
        await _after_consent(vk_id, answers)


async def _after_consent(vk_id: int, answers: dict) -> None:
    if answers.get("event_city"):
        await _save(vk_id, answers)
    screens = await pre_flow(answers, {
        "event_city": answers.get("event_city"),
        "is_registered": False,
        "party_track": answers.get("participant_type"),
    })
    if "party_fork" in screens and not answers.get("participant_type"):
        await _remember(vk_id, "party_fork", answers)
        await _ask_track(vk_id, answers.get("event_city"))
        return
    await _ask_next(vk_id, answers)


async def _take_city(vk_id: int, text: str, answers: dict, payload: dict | None = None) -> None:
    choices = await city_fork_options()
    rows = _city_rows(choices)
    known = {row["code"] for row in rows}
    if payload is not None:
        code = payload.get("code")
        if not isinstance(code, str) or code not in known:
            await _track_vk(vk_id, entry_type="button", outcome="denied", step="fail")
            await _ask_city(vk_id)
            return
    else:
        code = _match_city(text, choices)
        if code is None:
            await _track_vk(vk_id, entry_type="accepted_step", outcome="failed", step="fail")
            await send_vk_message(vk_id, _city_miss_text(text, choices))
            await _ask_city(vk_id)
            return
    chosen, error = await validate_city_choice(code)
    if error or not chosen:
        await _track_vk(vk_id, entry_type="accepted_step", outcome="failed", step="fail")
        await send_vk_message(vk_id, error or _CITY_HINT, vk_choice_keyboard("city_fork", rows))
        return
    answers["event_city"] = chosen
    await _after_city(vk_id, answers)


async def _take_track(vk_id: int, text: str, answers: dict, payload: dict | None = None) -> None:
    city = answers.get("event_city")
    choices = await party_track_options(city)
    known = {str(item.get("code") or "") for item in choices if item.get("code")}
    if payload is not None:
        code = payload.get("code")
        if not isinstance(code, str) or code not in known:
            await _track_vk(vk_id, entry_type="button", outcome="denied", step="fail")
            await _ask_track(vk_id, city)
            return
    else:
        code = await _match_choice(text, choices)
        if code is None:
            await _track_vk(vk_id, entry_type="accepted_step", outcome="failed", step="fail")
            await send_vk_message(vk_id, _TRACK_HINT)
            await _ask_track(vk_id, city)
            return
    track, error = await validate_track_choice(code, city)
    if error or not track:
        await _track_vk(vk_id, entry_type="accepted_step", outcome="failed", step="fail")
        await send_vk_message(vk_id, error or _TRACK_HINT, vk_choice_keyboard("party_fork", choices))
        return
    answers["participant_type"] = track
    await _save(vk_id, answers)
    await _ask_next(vk_id, answers)


async def _ask_next(vk_id: int, answers: dict) -> None:
    step = await _open_step(answers)
    if step == "vk":
        # Идентификатор отправителя ВК стабилен даже при смене короткого адреса.
        answers = apply_answer(answers, "vk", f"@id{vk_id}")
        step = await _open_step(answers)
        if step is not None:
            await _save(vk_id, answers)
    if step is None:
        await _finalize(vk_id, answers)
        return
    await _remember(vk_id, step, answers)
    await _send_question(vk_id, step, answers)


async def _ask_current(vk_id: int, state: str, answers: dict, picks: list[str] | None = None) -> None:
    if state == "city_fork":
        await _ask_city(vk_id)
        return
    if state == "party_fork":
        await _ask_track(vk_id, answers.get("event_city"))
        return
    await _send_question(vk_id, state, answers, picks)


async def _open_step(answers: dict) -> str | None:
    if not str(answers.get("full_name") or "").strip():
        return "full_name"
    enabled = await enabled_steps(answers, answers.get("event_city"))
    for step in enabled:
        columns = [c for c in (columns_for_step(step) or [STEP_TO_COLUMN.get(step, step)])
                   if c not in DRAFT_ONLY_COLUMNS]
        if not any(answers.get(column) not in (None, "") for column in columns):
            return step
    return None


async def _send_question(
    vk_id: int, step: str, answers: dict, picks: list[str] | None = None,
) -> None:
    city = answers.get("event_city")
    text = await prompt(step, answers.get("participant_type"), city)
    choice = await options(step, city)
    lines = [text]
    keyboard = None
    if REG_STEP_TYPES.get(step) == "multi":
        owned = _owned_picks(picks, choice)
        if owned != _stored_picks({"picks": picks}):
            await _remember(vk_id, step, answers, owned)
        lines.append(_MULTI_HINT)
        if owned:
            lines.append("Уже выбрано: " + ", ".join(owned))
        keyboard = vk_multi_keyboard(step, choice, owned)
    elif choice:
        keyboard = vk_choice_keyboard(step, [{"code": item, "label": item} for item in choice])
    lines.extend(choice)
    await send_vk_message(vk_id, "\n".join(lines), keyboard)


async def _take_multi(
    vk_id: int, state: str, text: str, answers: dict, picks: list[str], payload: dict | None,
) -> None:
    """Несколько нажатий копят picks. «Готово» или текст через запятую сдают ответ."""
    choice = await options(state, answers.get("event_city"))
    owned = _owned_picks(picks, choice)
    if owned != picks:
        await _remember(vk_id, state, answers, owned)
    if payload is not None:
        if payload.get("done") is True:
            await _submit_multi(vk_id, state, answers, owned, choice)
            return
        pick = payload.get("pick")
        if not isinstance(pick, str) or pick not in set(choice):
            await _track_vk(vk_id, entry_type="button", outcome="denied", step="fail")
            await _send_question(vk_id, state, answers, owned)
            return
        if pick in owned:
            owned = [item for item in owned if item != pick]
        else:
            owned.append(pick)
        await _remember(vk_id, state, answers, owned)
        await _send_question(vk_id, state, answers, owned)
        return
    if text.casefold() == "готово":
        await _submit_multi(vk_id, state, answers, owned, choice)
        return
    raw = [part.strip() for part in text.split(",") if part.strip()]
    await _submit_multi(vk_id, state, answers, raw, choice)


async def _submit_multi(
    vk_id: int, state: str, answers: dict, chosen: list[str], choice: list[str],
) -> None:
    value, error = validate_answer(state, list(chosen))
    if error:
        await _track_vk(vk_id, entry_type="accepted_step", outcome="failed", step="fail")
        await send_vk_message(
            vk_id, error, vk_multi_keyboard(state, choice, _owned_picks(chosen, choice)),
        )
        return
    statuses = await studying_statuses(answers.get("event_city"))
    answers = apply_answer(answers, state, value, studying_statuses=statuses)
    await _save(vk_id, answers)
    await _ask_next(vk_id, answers)


async def _ask_city(vk_id: int) -> None:
    text = await get_setting_typed("city_fork_text") or "Напишите город."
    rows = _city_rows(await city_fork_options())
    labels = [row["label"] for row in rows if row["label"]]
    lines = [text, *labels, "Напишите название города. Если у города несколько дат, укажите всю строку с датой."]
    await send_vk_message(vk_id, "\n".join(lines), vk_choice_keyboard("city_fork", rows))


async def _ask_track(vk_id: int, city: str | None) -> None:
    text = await get_setting_typed("party_fork_text") or "Выбери формат участия:"
    items = await party_track_options(city)
    labels = [item["label"] for item in items]
    await send_vk_message(vk_id, "\n".join([text, *labels]), vk_choice_keyboard("party_fork", items))


async def _closed_text(kind: str, code: str | None) -> str:
    key = "city_reg_all_closed_text" if kind == "all_closed" else "city_reg_closed_text"
    text = await get_setting_typed(key) or "Регистрация закрыта."
    if code and "{city}" in text:
        from domain.cities import city_label
        text = text.replace("{city}", await city_label(code))
    return text


async def _finalize(vk_id: int, answers: dict) -> None:
    answers = dict(answers)
    answers["status"] = "pending"
    answers["registration_date"] = msk_now().strftime("%Y-%m-%d %H:%M:%S")
    season = await get_setting_typed("event_season")
    if season:
        answers["season"] = str(season)
    await _save(vk_id, answers, outcome="succeeded", step="submit")
    await clear_vk_fsm_state(vk_id)
    keyboard = keyboard_for_send(await vk_main_menu_keyboard(vk_id))
    text = _DONE
    try:
        from services.registration.channel import channel_cta
        cta = await channel_cta(answers.get("event_city"))
        if cta:
            text = f"{_DONE}\n\n{cta['visible']}"
    except Exception:
        logger.exception("VK channel cta failed for %s", vk_id)
    await send_vk_message(vk_id, text, keyboard)
    logger.info("VK registration submitted for %s", vk_id)


async def _emit_vk_saved(vk_id: int, *, step: str) -> bool:
    """Один успех VK. False — журнала целей нет, остаётся прежний track."""
    try:
        from services.product_analytics import enabled_from_env
        if not enabled_from_env():
            return False
        from services.product_flows import emit
    except Exception:
        return False
    try:
        await emit(
            vk_id, "registration", "succeeded",
            channel="vk", role="participant", operation=None,
            step=step if step in {"start", "save", "submit", "cancel", "fail", "confirm"} else None,
            screen="vk_registration", entry_type="accepted_step",
        )
    except Exception:
        logger.warning("VK registration result dropped")
    return True


async def _save(vk_id: int, answers: dict, *, outcome: str = "stepped", step: str = "save") -> None:
    await _remember(vk_id, await get_vk_fsm_state(vk_id) or "", answers)
    existing = await get_vk_user(vk_id)
    already = bool(
        existing and existing.get("registration_date")
        and existing.get("status") in ("pending", "approved")
    )
    if existing is None:
        await create_vk_user(vk_id, answers)
    else:
        await update_vk_user(vk_id, answers)
    if outcome == "succeeded":
        if already:
            await _track_vk(vk_id, entry_type="accepted_step", outcome="already_processed", step=step)
            return
        if await _emit_vk_saved(vk_id, step=step):
            return
    await _track_vk(vk_id, entry_type="accepted_step", outcome=outcome, step=step)


async def _remember(vk_id: int, state: str, answers: dict, picks: list[str] | None = None) -> None:
    data: dict = {"answers": answers}
    if REG_STEP_TYPES.get(state) == "multi" and picks:
        data["picks"] = list(picks)
    await set_vk_fsm_data(vk_id, data)
    if state:
        await set_vk_fsm_state(vk_id, state)


def _stored_picks(data: dict) -> list[str]:
    raw = data.get("picks") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, str)]


def _owned_picks(picks: list[str] | None, choice: list[str]) -> list[str]:
    """Оставляет только строки из текущего списка, в прежнем порядке, без повторов."""
    allowed = set(choice)
    kept: list[str] = []
    for item in picks or []:
        if isinstance(item, str) and item in allowed and item not in kept:
            kept.append(item)
    return kept


def _other_step(payload: dict, state: str) -> bool:
    """Кнопка без шага или с чужим шагом не является ответом на текущий вопрос."""
    step = payload.get("step")
    if isinstance(step, str):
        return step != state
    return True


async def _reply_keyboard(state: str, answers: dict, picks: list[str] | None = None) -> str | None:
    """Та же клавиатура, что у текущего вопроса. Свободный текст — без кнопок."""
    if state == "city_fork":
        return vk_choice_keyboard("city_fork", _city_rows(await city_fork_options()))
    if state == "party_fork":
        return vk_choice_keyboard("party_fork", await party_track_options(answers.get("event_city")))
    choice = await options(state, answers.get("event_city"))
    if REG_STEP_TYPES.get(state) == "multi":
        owned = _owned_picks(picks, choice)
        return vk_multi_keyboard(state, choice, owned)
    if not choice:
        return None
    return vk_choice_keyboard(state, [{"code": item, "label": item} for item in choice])


async def _match_choice(text: str, choices: list[dict]) -> str | None:
    folded = text.casefold()
    for item in choices:
        label = str(item.get("label") or "")
        code = str(item.get("code") or "")
        if folded and folded in (label.casefold(), code.casefold()):
            return code
    return None


def _city_rows(choices: list[dict]) -> list[dict]:
    """Код и полная подпись каждого города. Повтор кода не затирает первую подпись."""
    rows = []
    seen = set()
    for item in choices:
        code = str(item.get("code") or "").strip()
        label = str(item.get("label") or "").strip()
        if not code or code in seen:
            continue
        seen.add(code)
        rows.append({
            "code": code,
            "label": label,
            "name": label.split(",", 1)[0].strip(),
        })
    return rows


def _city_hits(text: str, choices: list[dict]) -> list[str]:
    folded = (text or "").strip().casefold()
    if not folded:
        return []
    found = []
    for row in _city_rows(choices):
        keys = {part.casefold() for part in (row["code"], row["label"], row["name"]) if part}
        if folded in keys:
            found.append(row["code"])
    return found


def _match_city(text: str, choices: list[dict]) -> str | None:
    """Один код: полная подпись, код или название до запятой.

    Регистр и крайние пробелы не учитываются. Два города с одним названием
    не выбираются.
    """
    found = _city_hits(text, choices)
    if len(found) == 1:
        return found[0]
    return None


def _city_miss_text(text: str, choices: list[dict]) -> str:
    if len(_city_hits(text, choices)) > 1:
        return "Есть несколько вариантов. Напишите строку целиком."
    return _CITY_HINT
