"""Phase 23.1 (UI-REDESIGN-02): хаб делегата — тексты и факты первого экрана. Только чтение.
С плана 23.1-06 — официально ручка делегатской обвязки: подписи плиты зовут отсюда не только
хаб, но и три списочных экрана (задания/монеты/рейтинг), четвёртый независимый источник
подписей заводить нельзя.

Клиенту достаточно ОДНОГО запроса, чтобы получить все надписи и посчитанные факты плиты —
подстановка `{done}`/`{total}`/`{days}` делается ЗДЕСЬ, на сервере: `hub.js` ничего не
форматирует (D-06 — тексты хаба это реестр, не литералы JS). `done`/`total` — тот же
источник правды, что список заданий (`miniapp.routers.tasks.tasks_progress`, тот же
`list_active_tasks(city_scope=…)`), `event_dates` — сверка свободной даты с датой
форума города (`delegate_event_date`), затем перевод; `event_place` — ключ
`event_place_name` с городским скоупом делегата.
`rank_unit` — подпись места в рейтинге с уже подставленным `{total}` (число участников,
`miniapp.routers.coins.count_participants` — тот же источник, что у самого рейтинга и
у баланса монет).

Гейт — `delegate_gate` (тот же приём, что у `miniapp/routers/coins.py`): у хаба нет своего
раздела-чекбокса в `SECTIONS` (он и есть дом приложения), поэтому `require_section` здесь
не нужен — только принадлежность к одобренным делегатам.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime

from fastapi import APIRouter, Depends, Request

from database import certificates_db as cdb
from domain.cities import cities_module_on, get_city, get_setting_typed_for_city, is_city_enabled
from database.db import get_checkin_status, get_referrals, get_user, settings_snapshot
from domain.payment import EXPIRED_LABEL, EXPIRED_NEXT_STEP, delegate_payment_expired, parse_options
from domain.regform.labels import PAYMENT_STATUS_LABELS
import domain.regform.engine as reg_engine
from services.amb import amb_progress, amb_screen, invite_threshold
from services.applications import applications
from services.bot.menu_labels import caption_for
from services.i18n import i18n
from services.forum import certificates as certs
from services.forum.checkin import physical_entry_denial
from services.forum.forum_days import forum_window
from services.game.city_texts import city_text  # тексты геймы и волн города делегата + {chat}
from services.payment_display import deadline_for_display
from services.registration import reg_edit_policy
from domain.settings.schema import SETTINGS_SCHEMA, get_setting_typed
from domain.settings.template_guard import after_translation
from services.comms.text_fill import fill_collapsing

from dashboard.db import read_conn
from miniapp.deps import Principal, delegate_gate, form_gate, game_denial
from miniapp.routers.coins import count_participants
from miniapp.routers.tasks import delegate_city_scope, tasks_progress
from miniapp.timeutil import today_msk

router = APIRouter()


# ── Phase 30 (30-05, задача 3, A2-07): экран статуса заявки + плита-ссылка на хабе ──────────
#
# Расширяет `/app/api/hub/status`, новую ручку не заводит (`<interfaces>` 30-05-PLAN.md).
# Поля до этой фазы (`status/heading/body/days/cta_text/event_dates/event_place/reason_line`)
# НЕ трогаются — старый клиент (тумблер `reg_form_status_screen` выключен, дефолт) получает
# байт-в-байт прежний ответ; новые поля ниже читаются ТОЛЬКО когда `status_screen_enabled`
# истинен — `screens/status.js`/расширённая плита `hub.js` проверяют именно этот флаг, не
# наличие отдельных полей поодиночке.


_STATUS_SCREEN_EXTRAS_OFF: dict = {
    "badge": None, "title": None, "screen_body": None,
    "next_steps_eyebrow": None, "next_steps": [],
    "edit_button_text": None, "payment": None, "pay_button_text": None,
    "reason_eyebrow": None, "reason_text": None, "reason_date": None,
    "fix_eyebrow": None, "fix_fields": None, "saved_answers_label": None,
    "resubmit_button_text": None, "tile_text": None,
}

_PAYMENT_COPY = re.compile(
    r"\b(?:оплат\w*|заплат\w*|плат[её]ж\w*|реквизит\w*|чек(?:а|ом|и|ов|у)?(?!-ин)"
    r"|pay(?:ment|ing)?s?|paid|receipts?|bank details)\b",
    re.IGNORECASE,
)
_PAYMENT_NEXT_STEPS = {
    "receipt_sent": "Чек получен и ожидает проверки.",
    "paid": "Оплата подтверждена. Дополнительных действий по оплате нет.",
}


async def _status_text(key: str, city: str | None, lang: str, tr_map: dict[str, str]) -> str | None:
    """Сохраняет организационные тексты в полях с заводским платёжным вариантом."""
    value = await get_setting_typed_for_city(key, city)
    if not value:
        return value
    translated = after_translation(key, value, i18n.tr(value, lang, tr_map))
    schema = SETTINGS_SCHEMA[key]
    free = schema.get("default_free")
    if free:
        if value == schema["default"] or _PAYMENT_COPY.search(value) or _PAYMENT_COPY.search(translated):
            return i18n.tr(free, lang, tr_map)
    return translated


async def _next_steps(
    prefix: str, lang: str, tr_map: dict[str, str], event_city: str | None,
) -> list[dict]:
    """Три шага «Что дальше» одного состояния — `reg_status_{prefix}_step{1..3}_title_text`/
    `_body_text`, тот же реестровый шаблон для review/approved (30-UI-SPEC.md таблицы).
    Город — тот же `event_city`, что у карточки оплаты на этом экране."""
    steps = []
    for i in (1, 2, 3):
        title = await _status_text(f"reg_status_{prefix}_step{i}_title_text", event_city, lang, tr_map)
        body = await _status_text(f"reg_status_{prefix}_step{i}_body_text", event_city, lang, tr_map)
        if title or body:
            steps.append({"title": title, "body": body})
    return steps


def _fill_payment_due(template: str, due_date: str, due_display: str) -> str:
    if "{дата}" in template:
        return template.replace("{дата}", due_display or due_date)
    if not due_display:
        return template
    return f"{template} · {due_display}" if template else due_display


def _settled_payment_card(status: str, lang: str, tr_map: dict[str, str]) -> dict:
    return {
        "status_label": i18n.tr(PAYMENT_STATUS_LABELS[status], lang, tr_map),
        "next_step": i18n.tr(_PAYMENT_NEXT_STEPS[status], lang, tr_map),
    }


@settings_snapshot()
async def _payment_card(
    user: dict, lang: str, tr_map: dict[str, str], *, bot_username: str | None = None,
) -> dict | None:
    """Показывает принятый чек или сохранённый тариф участника."""
    pay_city = user.get("event_city")
    if user.get("delegation_answer_id") or await get_setting_typed_for_city("payment_enabled", pay_city) != "on":
        return None
    payment_status = user.get("payment_status") or "not_paid"
    if payment_status in _PAYMENT_NEXT_STEPS:
        return _settled_payment_card(payment_status, lang, tr_map)
    if payment_status not in ("not_paid", "overdue"):
        return None
    option_label = user.get("payment_option")
    payment_due = str(user.get("payment_due") or "").split()
    if not option_label or not payment_due:
        return None

    raw_opts = await get_setting_typed_for_city("payment_options", pay_city)
    opts_text = "\n".join(raw_opts) if isinstance(raw_opts, list) else (raw_opts or "")
    track = user.get("participant_type") or "full"
    prices = {price for label, price, tracks in parse_options(opts_text)
              if label == option_label and (tracks is None or track in tracks)}
    if len(prices) != 1 or 0 in prices:
        return None
    amount = prices.pop()
    deadline = await get_setting_typed_for_city("payment_deadline", pay_city)
    due_date = deadline.strftime("%d.%m.%Y") if deadline else payment_due[0]
    deadline_text = deadline.strftime("%d.%m.%Y %H:%M") if deadline else ""
    due_display = deadline_for_display(deadline_text, lang, tr_map)
    expired = await delegate_payment_expired(user)
    reminder_note = None
    if expired:
        due_label = i18n.tr(EXPIRED_LABEL, lang, tr_map)
        reminder_note = i18n.tr(EXPIRED_NEXT_STEP, lang, tr_map)
    elif deadline:
        due_label_tpl = await i18n.tr_setting_for_city(
            "reg_status_payment_due_label_text", pay_city, lang, tr_map,
        )
        due_label = _fill_payment_due(due_label_tpl or "", due_date, due_display) or None
        reminder_key = "reg_status_payment_reminder_note_text"
        reminder = await get_setting_typed_for_city(reminder_key, pay_city)
        if reminder != SETTINGS_SCHEMA[reminder_key]["default"]:
            reminder_note = i18n.tr(reminder, lang, tr_map)
    else:
        due_label = i18n.tr("Дата в заявке: {дата}", lang, tr_map).replace("{дата}", due_date)
    card = {
        "amount": amount,
        "due_date": due_date,
        "due_label": due_label,
        "reminder_note": reminder_note,
        "expired": expired,
    }
    if due_display:
        card["due_display"] = due_display
        if expired:
            card["next_step"] = due_display
    if amount > 0:
        if not expired:
            menu = await caption_for("menu_payment", pay_city, lang)
            hint = i18n.tr("Если в меню бота есть «{menu}», откройте этот раздел.", lang, tr_map)
            card["next_step"] = hint.replace("{menu}", menu)
            if not deadline:
                clarify = i18n.tr("Уточните актуальный срок оплаты у организаторов.", lang, tr_map)
                card["next_step"] = f"{clarify} {card['next_step']}"
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", bot_username or ""):
            card["bot_url"] = f"https://t.me/{bot_username}"
            card["bot_link_label"] = i18n.tr("Открыть в Телеграме", lang, tr_map)
    return card


# ── Идея №4 бэклога чек-ина: «✅ Ты отмечен» в хабе Mini App ─────────────────────────────────
# Координация владельца 24.09: ОДНА функция чтения (`database.db.get_checkin_status`), общая с
# ботовской кнопкой «🎟 Мой QR» (`handlers/user_actions.py::show_my_checkin_qr`) — второй копии
# SQL/логики здесь нет. Строка видна ТОЛЬКО когда включён `checkin_qr_enabled` (тот же
# мастер-тумблер, что у самой кнопки QR) — показ факта отметки без выданного QR не имеет
# смысла и не запрошен.
async def _checkin_status_fact(status: dict | None, lang: str, tr_map: dict[str, str]) -> str | None:
    if status is None:
        return None
    template = await i18n.tr_setting("checked_in_status_text", lang, tr_map)
    if not template:
        return None
    time_label = status.get("time_label") or "—"
    # `.replace`, не `.format` — та же защита от посторонних `{}` в тексте менеджера, что у
    # `reg_i18n.tr_fmt` (T-073-03-05); подстановка ПОСЛЕ перевода — `template` уже переведён.
    return template.replace("{time}", time_label).replace("{sessions}", str(status.get("sessions_count", 0)))


async def _pass_caption(user: dict, entry: dict | None, lang: str, tr_map: dict[str, str]) -> str | None:
    if entry and entry["is_today"]:
        return None
    city = None
    if await cities_module_on():
        city = user.get("event_city")
        if not city or not get_city(city) or not await is_city_enabled(city):
            return None
    if await get_setting_typed_for_city("menu_checkin_qr", city) != "on":
        return None
    window = await forum_window(city)
    if not window or not window[0] <= today_msk() <= window[1] or await physical_entry_denial(user):
        return None
    payment = await _payment_card(user, lang, tr_map)
    if payment and (payment.get("amount", 0) > 0 or user.get("payment_status") == "receipt_sent"):
        return None
    if await delegate_payment_expired(user):
        return None
    return await caption_for("menu_checkin_qr", city, lang)


async def _visit_action(
    request: Request, p: Principal, user: dict | None, *, qr_on: bool,
    entry: dict | None, lang: str, tr_map: dict[str, str],
) -> dict | None:
    if not user or request.headers.get("x-staff-preview") or request.cookies.get("staff_preview"):
        return None

    try:
        caption = await _pass_caption(user, entry, lang, tr_map) if qr_on else None
        if caption:
            kind = "pass"
            title = "Your pass" if lang == "en" else "Пропуск на форум"
            text = (
                f"Choose “{caption}” in the bot’s menu to show your QR code at the entrance."
                if lang == "en" else f"В меню бота нажмите «{caption}», чтобы показать QR на входе."
            )
        elif await certs.is_open():
            entitled = await certs.entitlements(p.telegram_id, p.username)
            templates = await cdb.list_templates() if entitled else {}
            if not any(certs.pick_template(templates, kind, variant) for kind, variant in entitled):
                return None
            kind = "certificate"
            title = "Your certificate" if lang == "en" else "Сертификат"
            if await cdb.sent_kinds(p.telegram_id):
                text = (
                    "Send /certificate in the bot. You can also correct your name there."
                    if lang == "en" else "Отправьте /certificate в боте. Там же можно исправить имя."
                )
            else:
                text = (
                    "Send /certificate in the bot, then check and confirm your name."
                    if lang == "en" else "Отправьте /certificate в боте, проверьте и подтвердите имя."
                )
        else:
            return None
    except Exception:
        logging.getLogger(__name__).warning("hub: подсказка о визите недоступна")
        return None

    bot_username = request.app.state.cfg.bot_username
    bot_url = None
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", bot_username or ""):
        bot_url = f"https://t.me/{bot_username}"
    return {
        "kind": kind,
        "title": title,
        "text": text,
        "bot_url": bot_url,
        "bot_link_label": "Open bot in Telegram" if lang == "en" else "Открыть бот в Телеграме",
    }


def _days_until(raw: str | None) -> int | None:
    """Целое число полных дней от московского «сегодня» (`miniapp.timeutil.today_msk` —
    план 23.1-05 вынес общий помощник отсюда, чтобы `tasks.py` не заводил второй литерал
    часового пояса) до даты `raw` (строго ДД.ММ.ГГГГ). Дата не задана, не разбирается или уже
    прошла (строго меньше сегодняшней) -> `None`."""
    if not raw:
        return None
    try:
        target = datetime.strptime(raw.strip(), "%d.%m.%Y").date()
    except ValueError:
        return None
    delta = (target - today_msk()).days
    return delta if delta >= 0 else None


async def _amb_lines(
    telegram_id: int, lang: str, tr_map: dict, user: dict | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Строки статуса, баллов и места в волне — из той же `amb_screen.delegate_view`, что и «Моя
    ссылка» в боте. Сбой — все три `None`, хаб остаётся как был."""
    try:
        view = await amb_screen.delegate_view(telegram_id, user=user, need_state=False)
        status = None
        if view.get("status_key"):
            who = dict(user) if user is not None else telegram_id  # строка статуса — города делегата
            status = await city_text(view["status_key"], who, lang=lang, tr_map=tr_map) or None
        points = None
        if view.get("referral_points") is not None:
            tpl = await i18n.tr_setting_for_city(
                "amb_referral_points_text", (user or {}).get("event_city"), lang, tr_map,
            )
            points = _fill(tpl, points=view["referral_points"]) if tpl else None
        wave_text = None
        wp = view.get("wave_place")
        if wp:
            tpl = await i18n.tr_setting_for_city(
                "amb_wave_place_text", (user or {}).get("event_city"), lang, tr_map,
            )
            wave = i18n.tr(str(wp["wave"]), lang, tr_map)
            wave_text = _fill(tpl, wave=wave, place=wp["place"], total=wp["total"]) if tpl else None
        return status, points, wave_text
    except Exception:
        logging.getLogger(__name__).exception("hub: экран амбассадора не собран (tid=%s)", telegram_id)
        return None, None, None


def _fill(template: str, **subs) -> str:
    try:
        return template.format(**subs)
    except (KeyError, IndexError, ValueError):
        return template


# ── Приёмка 17.09 (п.1): постоянное место реф-ссылки в хабе ─────────────────────────────────
#
# Правило видимости — ТО ЖЕ, что у кнопки чата «🔗 Моя реферальная ссылка»
# (`keyboards/builders.py::MENU_BUTTONS`, тумблер `menu_referral`): маршрут уже требует
# `delegate_gate` (аналог `ensure_registered` — одобренная заявка, любой legacy-статус без
# записи трактуется как approved), здесь дополнительно тот же тумблер `menu_referral`
# (per_city) — выключен для города делегата -> `referral: None`, блока в хабе нет вовсе
# (то же самое «кнопки нет» на клавиатуре бота). Число приглашённых — второй, независимый
# тумблер `menu_invites` (кнопка «👥 Мои приглашённые»): выключен -> ссылка остаётся,
# `invites_text` пуст. Ссылка строится в ТОМ ЖЕ формате, что и ботовская кнопка меню
# (`https://t.me/<bot>?start=<telegram_id>`, БЕЗ префикса `amb_` — это формат другого,
# отдельного потока «Хочу свою ссылку» на финальном экране анкеты, `handlers/reg/reg_ambassador.py`,
# сюда не переносится: делаем ровно то же самое, что видит делегат по кнопке меню).
async def _referral_block(
    telegram_id: int, event_city: str | None, bot_username: str | None,
    lang: str = "ru", tr_map: dict | None = None, user: dict | None = None,
) -> dict | None:
    if await get_setting_typed_for_city("menu_referral", event_city) != "on":
        return None
    if not bot_username:
        return None
    async def tr_key(key: str) -> str:  # колбэк перевода для services.amb.amb_progress
        return await i18n.tr_setting_for_city(key, event_city, lang, tr_map or {})

    # Ступени амбассадоров СкиллАп: амбассадору вместо счётчика — прогресс цифрами (часть блока
    # ссылки, поэтому от `menu_invites` не зависит). Программа выключена — прежний счётчик.
    # Fail-soft: сбой БД (например, таблиц ступеней ещё нет) не роняет хаб — прежний счётчик.
    try:
        invites_text = await amb_progress.render_progress(telegram_id, tr_key, user)
    except Exception:
        logging.getLogger(__name__).exception("hub: прогресс амбассадора не посчитан (tid=%s)", telegram_id)
        invites_text = None
    referrals = None
    if invites_text is None and await get_setting_typed_for_city("menu_invites", event_city) == "on":
        referrals = await get_referrals(telegram_id)
        count = len(referrals)
        invites_tpl = await i18n.tr_setting_for_city(
            "miniapp_hub_referral_invites_text", event_city, lang, tr_map or {}
        )
        invites_text = invites_tpl.format(count=count) if invites_tpl else None
    if invites_text:
        extra = await invite_threshold.threshold_line(
            telegram_id, progress_shown=True, tr=tr_key, referrals=referrals,
        )
        if extra:
            invites_text = f"{invites_text}\n\n{extra}"
    status_text, points_text, wave_text = await _amb_lines(telegram_id, lang, tr_map or {}, user)
    return {
        "status_text": status_text,
        "points_text": points_text,
        "wave_text": wave_text,
        "label": await i18n.tr_setting_for_city(
            "miniapp_hub_referral_label_text", event_city, lang, tr_map or {}
        ),
        "link": reg_engine.build_referral_link(bot_username, telegram_id),
        "copy_button": await i18n.tr_setting_for_city(
            "miniapp_form_ambassador_copy_button_text", event_city, lang, tr_map or {}
        ),
        "copied_toast": await i18n.tr_setting_for_city(
            "miniapp_form_ambassador_copied_toast_text", event_city, lang, tr_map or {}
        ),
        "invites_text": invites_text,
    }


async def _participant_event_dates(event_city, lang, tr_map):
    """Дата для делегата: сначала сверка с датой форума города, потом перевод готовой строки."""
    from services.forum.event_info import delegate_event_date

    shown = await delegate_event_date(event_city)
    if not shown:
        return None
    return i18n.tr(shown, lang, tr_map) or None


@router.get("/app/api/hub")
async def hub(request: Request, p: Principal = Depends(delegate_gate)) -> dict:
    # Perf (замер 260917): ~12 последовательных get_setting_typed на один ответ — снимок
    # bot_settings на весь рендер (тот же приём, что у settings_all/_draft_response); ни
    # `tasks_progress`, ни `count_participants`, ни `get_referrals` не порождают create_task.
    async with settings_snapshot():
        return await _hub_impl(request, p)


async def _hub_impl(request: Request, p: Principal) -> dict:
    user = await get_user(p.telegram_id)
    event_city = user.get("event_city") if user else None
    lang, tr_map = await i18n.context(p.telegram_id)
    lang = lang if lang in ("ru", "en") else "ru"

    # Делегация вуза при выключенной геме: ни числа заданий, ни числа участников рейтинга хаб
    # не отдаёт — иначе плиты показывали бы игру, которой для этого человека нет.
    with read_conn(request.app.state.cfg.db_path) as conn:
        game_off = game_denial(conn, p) is not None

    tasks_fact = None
    if not game_off:
        done, total = await tasks_progress(
            p.telegram_id, await delegate_city_scope(p.telegram_id), user,
        )
        tasks_fact_text = await i18n.tr_setting_for_city(
            "miniapp_hub_tasks_fact_text", event_city, lang, tr_map,
        )
        tasks_fact = tasks_fact_text.format(done=done, total=total) if tasks_fact_text else None

    countdown_date = await get_setting_typed_for_city("miniapp_hub_countdown_date", event_city)
    days = _days_until(countdown_date)
    days_fact_text = await i18n.tr_setting_for_city(
        "miniapp_hub_days_fact_text", event_city, lang, tr_map,
    )
    days_fact = days_fact_text.format(days=days) if (days is not None and days_fact_text) else None

    event_dates = await _participant_event_dates(event_city, lang, tr_map)
    event_place = await i18n.tr_setting_for_city("event_place_name", event_city, lang, tr_map) or None

    # Плита списочного экрана «Рейтинг» (план 23.1-06): «из {total}» подставляется здесь —
    # число участников известно ручке (тот же count_participants, что у /coins/balance и
    # /leaderboard), отдавать шаблон с недоставленной подстановкой нельзя.
    rank_unit = None
    if not game_off:
        rank_unit_text = await i18n.tr_setting_for_city(
            "miniapp_leaderboard_plate_unit", event_city, lang, tr_map,
        )
        total_participants = await count_participants()
        rank_unit = rank_unit_text.format(total=total_participants) if rank_unit_text else None

    referral = await _referral_block(p.telegram_id, event_city, request.app.state.cfg.bot_username, lang, tr_map, user)

    qr_on = await get_setting_typed("checkin_qr_enabled") == "on"
    entry = await get_checkin_status(p.telegram_id) if qr_on else None
    checkin_status_fact = await _checkin_status_fact(entry, lang, tr_map)
    visit_action = await _visit_action(request, p, user, qr_on=qr_on, entry=entry, lang=lang, tr_map=tr_map)

    return {
        "balance_eyebrow": await i18n.tr_setting_for_city(
            "miniapp_hub_balance_eyebrow", event_city, lang, tr_map,
        ),
        "balance_unit": await i18n.tr_setting_for_city(
            "miniapp_hub_balance_unit", event_city, lang, tr_map,
        ),
        "next_eyebrow": await i18n.tr_setting_for_city(
            "miniapp_hub_next_eyebrow", event_city, lang, tr_map,
        ),
        "sections_eyebrow": await i18n.tr_setting_for_city(
            "miniapp_hub_sections_eyebrow", event_city, lang, tr_map,
        ),
        "tasks_fact": tasks_fact,
        "days_fact": days_fact,
        "event_dates": event_dates,
        "event_place": event_place,
        "tasks_eyebrow": await i18n.tr_setting_for_city(
            "miniapp_tasks_plate_eyebrow", event_city, lang, tr_map,
        ),
        "rank_eyebrow": await i18n.tr_setting_for_city(
            "miniapp_leaderboard_plate_eyebrow", event_city, lang, tr_map,
        ),
        "rank_unit": rank_unit,
        "referral": referral,
        "checkin_status_fact": checkin_status_fact,
        "visit_action": visit_action,
    }


@router.get("/app/api/hub/status")
async def hub_status(request: Request, p: Principal = Depends(form_gate)) -> dict:
    """Плита состояния анкеты над плитками хаба (UAT D3, quick 260904-aup): pending/rejected
    делегату сегодня нечего показать (`delegate_gate` отдал бы ему 403), а `form_gate`
    пропускает ровно этих двоих плюс незарегистрированного/черновик — им ручка отвечает
    `heading: None`, клиент просто не рисует плиту. `require_section` не нужен — у хаба нет
    своего раздела-чекбокса (см. докстринг модуля выше)."""
    user = await get_user(p.telegram_id) or {}
    status = user.get("status") or "approved"
    event_city = user.get("event_city")
    lang, tr_map = await i18n.context(p.telegram_id)
    lang = lang if lang in ("ru", "en") else "ru"

    event_dates = await _participant_event_dates(event_city, lang, tr_map)
    event_place = await i18n.tr_setting_for_city("event_place_name", event_city, lang, tr_map) or None
    # Phase 30 (30-05, задача 3): выключенный тумблер -> ниже опубликованные поля пустые
    # (`status_screen_enabled: False`), клиент рисует ТОЛЬКО старые поля — сегодняшнее
    # поведение обеих поверхностей (плита хаба, экрана #/status ещё нет) без изменений.
    status_screen_on = await get_setting_typed_for_city("reg_form_status_screen", event_city) == "on"
    # Тумблер вибрации анкеты (30-03) — независим от status_screen: тап по плите хаба обязан
    # молчать при выключенной вибрации, тем же способом, что form_types.js::haptic (свой
    # локальный хелпер на файл, второй общий мотор не заводим).
    haptics_on = await get_setting_typed_for_city("reg_form_haptics", event_city) == "on"

    # Квик 260922-wrg (задача 2, B-2): ДО веток по статусу — делегат прошлого сезона (любой
    # статус) возвращенец, а не «Одобрена»/«Отклонена» — та же граница, что form_status
    # (`miniapp/deps.py`), read_engine.is_past_season_row, не is_returning_row (B-3: отклонённый
    # ТЕКУЩЕГО сезона обязан остаться в обычной ветке rejected ниже, с причиной отказа).
    # status_screen_enabled=False — «расширенного» экрана статуса для возвращенца нет, плита
    # ведёт делегата прямо на #/form (тот же приём, что rejected без status_screen_enabled,
    # см. renderTilesOnlyHub/renderDelegateHub в hub.js).
    event_season = await get_setting_typed("event_season") or None
    if reg_engine.is_past_season_row(user, event_season):
        prev_label = (user.get("season") or "").strip() or "прошлом событии"
        heading_tpl = await i18n.tr_setting("start_text_returning", lang, tr_map)
        heading = heading_tpl.replace("{season}", prev_label) if heading_tpl else None
        cta_text = await i18n.tr_setting_for_city("start_returning_cta_text", event_city, lang, tr_map)
        return {
            "status": "returning", "heading": heading, "body": None, "days": None,
            "cta_text": cta_text, "event_dates": event_dates, "event_place": event_place,
            "reason_line": None, "status_screen_enabled": False,
            "haptics_enabled": haptics_on, **_STATUS_SCREEN_EXTRAS_OFF,
            "tile_text": heading,
        }

    if status == "pending":
        heading = await i18n.tr_setting_for_city(
            "miniapp_hub_pending_heading_text", event_city, lang, tr_map,
        )
        body_tpl = await i18n.tr_setting_for_city(
            "miniapp_hub_pending_body_text", event_city, lang, tr_map,
        )
        days = await get_setting_typed_for_city("miniapp_hub_pending_days", event_city)
        # Та же подстановка, что applications.py::applications_next делает для «{count}» —
        # `.format()` уронил бы ручку, если менеджер случайно сотрёт фигурные скобки в тексте.
        body = body_tpl.replace("{days}", str(days)) if body_tpl else None
        extra = {
            "badge": await i18n.tr_setting_for_city(
                "reg_status_review_badge_text", event_city, lang, tr_map,
            ),
            "title": await i18n.tr_setting_for_city(
                "reg_status_review_title_text", event_city, lang, tr_map,
            ),
            "screen_body": await i18n.tr_setting_for_city(
                "reg_status_review_body_text", event_city, lang, tr_map,
            ),
            "next_steps_eyebrow": await i18n.tr_setting_for_city(
                "reg_status_next_eyebrow_text", event_city, lang, tr_map,
            ),
            "next_steps": await _next_steps("review", lang, tr_map, event_city),
            "edit_button_text": await i18n.tr_setting_for_city(
                "reg_status_edit_button_text", event_city, lang, tr_map,
            ),
            "payment": None, "pay_button_text": None,
            "reason_eyebrow": None, "reason_text": None, "reason_date": None,
            "fix_eyebrow": None, "fix_fields": None, "saved_answers_label": None,
            "resubmit_button_text": None,
            "tile_text": await i18n.tr_setting_for_city(
                "reg_status_tile_review_text", event_city, lang, tr_map,
            ),
        } if status_screen_on else _STATUS_SCREEN_EXTRAS_OFF
        return {
            "status": status, "heading": heading, "body": body, "days": days,
            "cta_text": None, "event_dates": event_dates, "event_place": event_place,
            "reason_line": None, "status_screen_enabled": status_screen_on,
            "haptics_enabled": haptics_on, **extra,
        }
    if status == "rejected":
        heading = await i18n.tr_setting_for_city(
            "miniapp_hub_rejected_heading_text", event_city, lang, tr_map,
        )
        body = await i18n.tr_setting_for_city(
            "miniapp_hub_rejected_body_text", event_city, lang, tr_map,
        )
        cta_text = await i18n.tr_setting_for_city(
            "miniapp_hub_rejected_cta_text", event_city, lang, tr_map,
        )
        # Quick 260904-liz: причина последнего НЕ отменённого отказа — `last_rejection_reason`
        # читает СТРОГО по `p.telegram_id` из `form_gate` (T-liz-02: чужую причину узнать
        # нельзя, параметра для этого в ручке нет). `.replace`, не `.format` — та же защита от
        # стёртых менеджером фигурных скобок, что и у `body` выше; строки нет вовсе, если нет
        # либо причины (старый отказ/отказ без причины), либо самого шаблона. Сама причина —
        # свободный текст менеджера (не в реестре) — machine-переводу не подвергается, тот же
        # fail-soft, что у остальных manager-written строк вне корпуса анкеты (D-04).
        reason = await applications.last_rejection_reason(p.telegram_id)
        reason_tpl = await i18n.tr_setting_for_city(
            "miniapp_hub_rejected_reason_text", event_city, lang, tr_map,
        )
        reason_line = reason_tpl.replace("{reason}", reason) if (reason and reason_tpl) else None
        # Квик 260922-wrg (задача 2, A-5): «нельзя» (reg_resubmit_after_reject=deny) у
        # отклонённого ТЕКУЩЕГО сезона (мы уже здесь — возвращенец прошлого сезона отфильтрован
        # веткой is_past_season_row выше) убирает ОБЕ кнопки повторной подачи — причина отказа и
        # остальные поля остаются как есть, делегат по-прежнему видит, почему его отклонили.
        resubmit_ok, _ = await reg_edit_policy.resubmit_gate(user)
        if not resubmit_ok:
            cta_text = None
        extra = {
            "badge": await i18n.tr_setting_for_city(
                "reg_status_rejected_badge_text", event_city, lang, tr_map,
            ),
            "title": await i18n.tr_setting_for_city(
                "reg_status_rejected_title_text", event_city, lang, tr_map,
            ),
            "screen_body": await i18n.tr_setting_for_city(
                "reg_status_rejected_body_text", event_city, lang, tr_map,
            ),
            "next_steps_eyebrow": None, "next_steps": [],
            "edit_button_text": None, "payment": None, "pay_button_text": None,
            "reason_eyebrow": await i18n.tr_setting_for_city(
                "reg_status_reason_eyebrow_text", event_city, lang, tr_map,
            ),
            # T-30-11/T-30-12 (threat register): причина строго СВОЯ (та же `last_rejection_
            # reason(p.telegram_id)`, что и `reason_line` выше — второй запрос не заводим), без
            # имени менеджера (30-CONTEXT.md решение владельца №5) — под текстом ТОЛЬКО дата
            # решения (`rejected_at`, план 30-05 задача 3).
            "reason_text": reason,
            "reason_date": applications.format_decision_date(user.get("rejected_at")),
            "fix_eyebrow": await i18n.tr_setting_for_city(
                "reg_status_fix_eyebrow_text", event_city, lang, tr_map,
            ),
            # Список проблемных полей — нет источника данных (менеджер пишет причину свободным
            # текстом, структурной разметки «какое поле не так» проект не ведёт): пусто, пока
            # такая функциональность не появится отдельным планом (см. SUMMARY, Known Stubs).
            "fix_fields": None,
            "saved_answers_label": await i18n.tr_setting_for_city(
                "reg_status_saved_answers_label_text", event_city, lang, tr_map,
            ),
            "resubmit_button_text": (
                await i18n.tr_setting_for_city(
                    "reg_status_resubmit_button_text", event_city, lang, tr_map,
                ) if resubmit_ok else None
            ),
            "tile_text": await i18n.tr_setting_for_city(
                "reg_status_tile_rejected_text", event_city, lang, tr_map,
            ),
        } if status_screen_on else _STATUS_SCREEN_EXTRAS_OFF
        return {
            "status": status, "heading": heading, "body": body, "days": None,
            "cta_text": cta_text, "event_dates": event_dates, "event_place": event_place,
            "reason_line": reason_line, "status_screen_enabled": status_screen_on,
            "haptics_enabled": haptics_on, **extra,
        }
    if status == "waitlist":
        heading = await i18n.tr_setting_for_city(
            "waitlist_heading_text", event_city, lang, tr_map,
        )
        body = await i18n.tr_setting("waitlist_delegate_text", lang, tr_map)
        return {
            "status": status, "heading": heading, "body": body, "days": None,
            "cta_text": None, "event_dates": event_dates, "event_place": event_place,
            "reason_line": None, "status_screen_enabled": False,
            "haptics_enabled": haptics_on, **_STATUS_SCREEN_EXTRAS_OFF,
        }
    if status == "approved" and status_screen_on:
        conference = await get_setting_typed("event_type") == "conference"
        receipt_pending = (conference and user.get("payment_status") == "receipt_sent"
                           and not user.get("delegation_answer_id"))
        if receipt_pending:
            payment = _settled_payment_card("receipt_sent", lang, tr_map)
        else:
            payment = await _payment_card(user, lang, tr_map, bot_username=request.app.state.cfg.bot_username)
        has_amount = payment is not None and "amount" in payment
        has_charge = has_amount and payment["amount"] > 0
        payment_confirmation_pending = receipt_pending or (conference and has_charge)
        body_key = "reg_status_approved_body_text"
        if has_charge:
            approved_body = await i18n.tr_setting_for_city(body_key, event_city, lang, tr_map)
        else:
            approved_body = await _status_text(body_key, event_city, lang, tr_map)

        next_steps = await _next_steps("approved", lang, tr_map, event_city)
        if receipt_pending:
            free_body = i18n.tr(SETTINGS_SCHEMA[body_key]["default_free"], lang, tr_map)
            if approved_body == free_body:
                approved_body = None
            next_steps = [step for step in next_steps if not _PAYMENT_COPY.search(
                f"{step['title'] or ''} {step['body'] or ''}",
            )]
        if payment_confirmation_pending:
            pending_title = "Участие ещё не подтверждено"
            title = i18n.tr(pending_title, lang, tr_map)
            if lang == "en" and title == pending_title:
                title = "Participation is not confirmed yet"
        else:
            title = (await i18n.tr_setting_for_city(
                "reg_status_approved_title_text", event_city, lang, tr_map,
            ) or "").replace("{имя}", user.get("full_name") or "")

        if has_amount and payment["expired"]:
            tile_text = f"{payment['due_label']} · {payment['due_display']} · {payment['reminder_note']}"
        elif has_amount:
            tile_key = "reg_status_tile_approved_text"
            tile_source = await get_setting_typed_for_city(tile_key, event_city)
            due_display = payment.get("due_display", "")
            if not due_display and tile_source == SETTINGS_SCHEMA[tile_key]["default"]:
                tile_template = i18n.tr("Одобрена · дата в заявке: {дата}", lang, tr_map)
            else:
                tile_template = after_translation(tile_key, tile_source, i18n.tr(tile_source, lang, tr_map))
            tile_text = _fill_payment_due(tile_template or "", payment["due_date"], due_display)
        elif payment:
            tile_text = payment["status_label"]
        else:
            tile_text = i18n.tr("Одобрена", lang, tr_map)

        extra = {
            "badge": await i18n.tr_setting_for_city(
                "reg_status_approved_badge_text", event_city, lang, tr_map,
            ),
            "title": title,
            # Пустые дата/место схлопываются вместе с предлогом: «…октября.», а не «…октября в .».
            "screen_body": fill_collapsing(approved_body or "", дата=event_dates, город=event_place),
            "next_steps_eyebrow": await i18n.tr_setting_for_city(
                "reg_status_next_eyebrow_text", event_city, lang, tr_map,
            ),
            "next_steps": next_steps,
            "edit_button_text": None,
            "payment": payment,
            "pay_button_text": None,
            "reason_eyebrow": None, "reason_text": None, "reason_date": None,
            "fix_eyebrow": None, "fix_fields": None, "saved_answers_label": None,
            "resubmit_button_text": None,
            "tile_text": tile_text,
        }
        if payment_confirmation_pending:
            extra["payment_confirmation_pending"] = True
        return {
            "status": status, "heading": None, "body": None, "days": None,
            "cta_text": None, "event_dates": event_dates, "event_place": event_place,
            "reason_line": None, "status_screen_enabled": True,
            "haptics_enabled": haptics_on, **extra,
        }
    return {
        "status": status, "heading": None, "body": None, "days": None,
        "cta_text": None, "event_dates": event_dates, "event_place": event_place,
        "reason_line": None, "status_screen_enabled": status_screen_on,
        "haptics_enabled": haptics_on, **_STATUS_SCREEN_EXTRAS_OFF,
    }
