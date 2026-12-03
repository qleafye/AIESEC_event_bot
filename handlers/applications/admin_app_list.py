"""Квик 260914-rgq (RGQ-01): экран «📇 Список заявок» в разделе «📋 Заявки» — менеджер видит
постранично одобренных/отклонённых/ожидающих делегатов: кликабельное имя — ник — дата решения,
чтобы не терять людей между решением и заездом (запрос менеджера RealTalk 14.09).

Форма шва — Phase 13 (REFAC-01): своего `Router()` нет, хендлеры декорируют ОБЩИЙ
`handlers.admin.router`; модуль подключается ХВОСТОМ `handlers/settings/admin_sections.py` (см. импорт
СРАЗУ ПОСЛЕ `admin_lookup` там же). `admin_core` на уровне модуля безопасен, `admin_sections`
даёт цикл и потому лениво внутри функции — тот же приём, что у каждого другого шва этого
раздела (`handlers/comms/admin_questions.py`, копия формы которого этот модуль почти дословно
повторяет)."""
import html as html_module
import logging
from datetime import datetime

from aiogram import F, types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database.db import (
    count_applications, get_setting, get_user, list_applications_page, resolve_decision_managers,
)
from handlers.admin import router
from handlers.settings.admin_core import _admin_city_view
from handlers.states import Approval
from services.applications.reject_journal import AUTO_DECIDED_BY

logger = logging.getLogger(__name__)

PAGE = 15
_ALREADY = "Уже обработано"
_WAITLIST_OFF = (
    "Лист ожидания выключен. Включите «📋 Лист ожидания» в разделе «📋 Заявки»."
)

# Коды статусов менеджеру нигде не показываются — только подписи (CLAUDE.md: кодовые значения
# человеку вводить/видеть не даём).
STATUS_LABELS = {
    "approved": "✅ Одобренные",
    "rejected": "❌ Отклонённые",
    "pending": "⏳ Ожидают",
    "waitlist": "📋 Лист ожидания",
}
_STATUS_ORDER = ("approved", "rejected", "pending")


def _parse_stamp(raw):
    """Метка уже московская. Пустая или нераспознанная — None, не исключение."""
    if not raw:
        return None
    text = str(raw)[:19]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _short_stamp(raw, *, seconds: bool = False) -> str:
    """`ДД.ММ ЧЧ:ММ` из метки, которая УЖЕ московская (нет сдвига — `services.comms.questions.
    format_stamp` здесь неприменима, она двигает UTC -> МСК, а `decided_at`/`registration_date`
    в этой семье пишутся `timeutil.msk_now`, второй сдвиг дал бы «будущее»). Секунды — только
    когда на странице два человека без ника с одной и той же минутой: иначе строки нечем
    различить, а голый id в список не добавляем. Фейл-софт: «—», а не исключение."""
    stamp = _parse_stamp(raw)
    if stamp is None:
        return "—"
    return stamp.strftime("%d.%m %H:%M:%S" if seconds else "%d.%m %H:%M")


def _bare_username(raw) -> str:
    """Пусто и служебное «-» анкеты без ника — оба «ника нет»."""
    text = str(raw or "").strip().lstrip("@")
    if text == "-":
        return ""
    return text


def _username(raw) -> str:
    text = _bare_username(raw)
    if not text:
        return "(без ника)"
    return html_module.escape("@" + text)


# Владелец 16.09: строка списка называет, КТО принял решение — глагол здесь ровно тот, что
# просил владелец («приняла»/«отклонил(а)»), без согласования по роду — подпись рядом уже
# несёт имя менеджера, это не текст делегату. Статусы без своего глагола (pending) суффикса
# не получают вовсе — решения ещё нет.
_DECISION_VERB = {
    "approved": "приняла",
    "rejected": "отклонил(а)",
}


def _decision_suffix(status: str, decided_by, manager_labels: dict[int, str]) -> str:
    """Пустая строка для pending. Три случая для approved/rejected:

    1. `decided_by == AUTO_DECIDED_BY` (отрицательный сентинел, `services.applications.reject_journal`) —
       решило правило автоотказа, не человек и не «решения нет» — «🤖 Автоправило». Ветка стоит
       ДО проверки falsy ниже — сентинел сам по себе truthy (отрицательное число), без отдельной
       ветки решение правила провалилось бы в фолбэк «менеджер #<сентинел>».
    2. Falsy `decided_by` (NULL) — живой строки в `application_decisions` нет: отменённое
       решение или автоодобрение без журнала (`services/registration/reg_finalize.py::post_finalize`) —
       «автоматически» без глагола, решение принял не человек.
    3. Иначе — глагол + подпись менеджера из `resolve_decision_managers` (уже содержит фолбэк
       `менеджер #<id>`, HTML экранируем здесь — имя менеджера может быть произвольным текстом
       из анкеты)."""
    verb = _DECISION_VERB.get(status)
    if not verb:
        return ""
    if decided_by == AUTO_DECIDED_BY:
        return " · 🤖 Автоправило"
    if not decided_by:
        return " · автоматически"
    label = manager_labels.get(decided_by, f"менеджер #{decided_by}")
    return f" · {verb} {html_module.escape(label)}"


def _row_text(number: int, row: dict, status: str, manager_labels: dict[int, str],
              *, seconds: bool = False) -> str:
    name = html_module.escape(str(row.get("full_name") or "") or "—")
    username = _username(row.get("username"))
    stamp = _short_stamp(row.get("decided_at"), seconds=seconds)
    tg_id = row["telegram_id"]
    suffix = _decision_suffix(status, row.get("decided_by"), manager_labels)
    return f'{number}. <a href="tg://user?id={tg_id}">{name}</a> — {username} — {stamp}{suffix}'


def _rows_needing_seconds(rows: list[dict]) -> set[int]:
    """Индексы строк страницы, где имя и минута совпали, а ника нет.
    Секунды уже лежат в метке списка — это не новое поле."""
    groups: dict[tuple[str, str], list[int]] = {}
    for index, row in enumerate(rows):
        if _bare_username(row.get("username")):
            continue
        name = str(row.get("full_name") or "").strip().casefold()
        groups.setdefault((name, _short_stamp(row.get("decided_at"))), []).append(index)
    hot: set[int] = set()
    for indexes in groups.values():
        if len(indexes) > 1:
            hot.update(indexes)
    return hot


def _list_callback(status: str, offset: int, all_seasons: bool) -> str:
    suffix = ":all" if all_seasons else ""
    return f"apl:{status}:{offset}{suffix}"


def _waitlist_decision_callback(kind: str, telegram_id: int, offset: int, all_seasons: bool) -> str:
    """`apl:y:` — одобрить, `apl:n:` — спросить причину. Хвост тот же, что у возврата в список."""
    suffix = ":all" if all_seasons else ""
    return f"apl:{kind}:{telegram_id}:{offset}{suffix}"


def _open_callback(telegram_id: int, status: str, offset: int, all_seasons: bool) -> str:
    suffix = ":all" if all_seasons else ""
    return f"apl:o:{telegram_id}:{status}:{offset}{suffix}"


def _open_button_text(number: int, row: dict, *, seconds: bool) -> str:
    """Подпись кнопки короче 64 символов. Ник, если он есть; иначе метка, которая уже
    в строке списка. Номер строки различает остаток. Telegram id в подпись не входит."""
    name = str(row.get("full_name") or "").strip() or "—"
    nick = _bare_username(row.get("username"))
    if nick:
        tail = " @" + nick
    else:
        tail = " · " + _short_stamp(row.get("decided_at"), seconds=seconds)
    prefix = f"{number}. "
    room = 64 - len(prefix) - len(tail)
    if room < 1:
        tail = ""
        room = 64 - len(prefix)
    if len(name) > room:
        name = (name[: max(0, room - 1)].rstrip() + "…") if room else ""
    return (prefix + name + tail)[:64]


_DATE_CAPTION = {
    "approved": "решение",
    "rejected": "решение",
    "pending": "подана",
    "waitlist": "подана",
}


async def render_app_list_screen(
    admin_id: int, status: str = "approved", offset: int = 0, all_seasons: bool = False
) -> tuple[str, InlineKeyboardMarkup]:
    """«Функция возвращает (text, kb)» idiom (форма `render_questions_screen`). WR-05: одно
    чтение города на экран — тот же scope уходит и в счётчики, и в выборку, иначе счётчик в
    шапке разойдётся со списком под ним."""
    waitlist_on = await get_setting("apps_waitlist_enabled") == "on"
    if status not in STATUS_LABELS or (status == "waitlist" and not waitlist_on):
        status = "approved"
    scope, label = await _admin_city_view(admin_id)
    # Сезон: по умолчанию только текущий (`event_season`), иначе импортированные делегаты
    # прошлого сезона попадают в «✅ одобрено». Сезон не задан — фильтровать не по чему.
    current_season = (await get_setting("event_season") or "").strip() or None
    season = None if all_seasons else current_season
    counts = await count_applications(city_scope=scope, season=season)
    rows = await list_applications_page(
        status=status, city_scope=scope, limit=PAGE, offset=offset, season=season
    )
    # Один запрос на страницу (WR-05-стиль): собрали неповторяющиеся decided_by СО страницы,
    # резолвим имена одним IN (...), а не дёргаем resolve_decision_managers на каждую строку.
    manager_labels = await resolve_decision_managers(
        [row.get("decided_by") for row in rows]
    )
    # Секунды только у столкнувшихся строк без ника. У остальных метка остаётся «ДД.ММ ЧЧ:ММ».
    precise = _rows_needing_seconds(rows)

    total = counts.get(status, 0)
    total_pages = max(1, (total + PAGE - 1) // PAGE)
    current_page = offset // PAGE + 1

    lines = ["📇 <b>Список заявок</b>"]
    header = f"✅ {counts['approved']} · ❌ {counts['rejected']} · ⏳ {counts['pending']}"
    if "waitlist" in counts:
        header += f" · 📋 {counts['waitlist']}"
    lines.append(header)
    if current_season:
        shown = "все сезоны" if all_seasons else current_season
        lines.append(f"Сезон: {html_module.escape(shown)}")
    if label:
        lines.append(html_module.escape(str(label)))
    lines.append(f"Показаны: {STATUS_LABELS[status]} ({_DATE_CAPTION[status]})")
    lines.append(f"Страница {current_page} из {total_pages}")

    if not rows:
        lines.append("")
        lines.append("Пока пусто.")
    else:
        for i, row in enumerate(rows):
            lines.append("")
            lines.append(_row_text(
                offset + i + 1, row, status, manager_labels, seconds=i in precise,
            ))

    lines.append("")
    lines.append("Найти конкретного делегата: /find @ник")

    text = "\n".join(lines)

    # Выбор сезона едет в callback_data (суффикс `:all`), в настройки не пишется.
    suffix = ":all" if all_seasons else ""
    buttons: list[list[InlineKeyboardButton]] = []
    chip_order = (*_STATUS_ORDER, "waitlist") if waitlist_on else _STATUS_ORDER
    status_row = [
        InlineKeyboardButton(
            text=("• " if opt == status else "") + STATUS_LABELS[opt],
            callback_data=f"apl:{opt}:0{suffix}",
        )
        for opt in chip_order
    ]
    buttons.append(status_row)
    for i, row in enumerate(rows):
        number = offset + i + 1
        buttons.append([InlineKeyboardButton(
            text=_open_button_text(number, row, seconds=i in precise),
            callback_data=_open_callback(row["telegram_id"], status, offset, all_seasons),
        )])

    nav_row: list[InlineKeyboardButton] = []
    if offset > 0:
        nav_row.append(InlineKeyboardButton(
            text="⬅️", callback_data=f"apl:{status}:{max(0, offset - PAGE)}{suffix}",
        ))
    if offset + PAGE < total:
        nav_row.append(InlineKeyboardButton(
            text="➡️", callback_data=f"apl:{status}:{offset + PAGE}{suffix}",
        ))
    if nav_row:
        buttons.append(nav_row)

    if current_season:
        buttons.append([
            InlineKeyboardButton(
                text=("✅ " if not all_seasons else "") + "🗓 Только текущий сезон",
                callback_data=f"apl:{status}:0",
            ),
            InlineKeyboardButton(
                text=("✅ " if all_seasons else "") + "Все сезоны",
                callback_data=f"apl:{status}:0:all",
            ),
        ])

    from handlers.settings.admin_sections import back_button  # ленивый шов: цикл на уровне модуля
    buttons.append([back_button("admin_app_list")])

    return text, InlineKeyboardMarkup(inline_keyboard=buttons)


def _parse_open(parts: list[str]) -> tuple[int, str, int, bool] | None:
    """`apl:o:{tid}:{status}:{offset}[:all]`. Чужой хвост и неизвестный статус — не страница."""
    if len(parts) not in (5, 6) or (len(parts) == 6 and parts[5] != "all"):
        return None
    if parts[3] not in STATUS_LABELS:
        return None
    try:
        telegram_id = int(parts[2])
        offset = int(parts[4])
    except ValueError:
        return None
    if telegram_id <= 0 or offset < 0:
        return None
    return telegram_id, parts[3], offset, len(parts) == 6


async def _outside_this_list(user: dict, status: str, all_seasons: bool) -> bool:
    """Та же корзина, что у страницы списка: статус, сезон, walk-in, тумблер листа.
    Город проверяется отдельно и тем же алертом, что карточка очереди."""
    if user.get("status") != status:
        return True
    if status == "waitlist" and await get_setting("apps_waitlist_enabled") != "on":
        return True
    if status == "pending" and (user.get("onsite_kind") or "") == "walkin":
        return True
    if not all_seasons:
        current = (await get_setting("event_season") or "").strip()
        own = str(user.get("season") or "").strip()
        if current and own and own != current:
            return True
    return False


async def _list_card_keyboard(user: dict, card, status: str, offset: int, all_seasons: bool):
    """Резюме, история и полная анкета — те же callback'и, что у очереди.
    Принять и отклонить есть только у листа ожидания и возвращают на эту же страницу.
    Одобренные, отклонённые и ожидающие остаются без кнопок решения."""
    tid = user["telegram_id"]
    extra: list[InlineKeyboardButton] = []
    if user.get("resume_file_id") or user.get("resume_text"):
        extra.append(InlineKeyboardButton(text="📎 Резюме", callback_data=f"appr_resume:{tid}"))
    if card.has_history:
        history_label = await get_setting("reg_edit_history_button_label") or "🕓 История"
        extra.append(InlineKeyboardButton(text=history_label, callback_data=f"appr_history:{tid}"))
    if card.overflow:
        extra.append(InlineKeyboardButton(text="📄 Полная анкета", callback_data=f"appr_full:{tid}"))
    rows: list[list[InlineKeyboardButton]] = []
    if status == "waitlist":
        rows.append([
            InlineKeyboardButton(
                text="✅ Одобрить",
                callback_data=_waitlist_decision_callback("y", tid, offset, all_seasons),
            ),
            InlineKeyboardButton(
                text="❌ Отклонить",
                callback_data=_waitlist_decision_callback("n", tid, offset, all_seasons),
            ),
        ])
    if extra:
        rows.append(extra)
    rows.append([InlineKeyboardButton(
        text="◀️ К списку",
        callback_data=_list_callback(status, offset, all_seasons),
    )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _parse_waitlist_decision(parts: list[str]) -> tuple[str, int, int, bool] | None:
    """`apl:y|n:{tid}:{offset}[:all]`. Чужой хвост — не решение."""
    if len(parts) not in (4, 5) or parts[1] not in ("y", "n"):
        return None
    if len(parts) == 5 and parts[4] != "all":
        return None
    try:
        telegram_id = int(parts[2])
        offset = int(parts[3])
    except ValueError:
        return None
    if telegram_id <= 0 or offset < 0:
        return None
    return parts[1], telegram_id, offset, len(parts) == 5


async def waitlist_card_block(admin_id: int, telegram_id: int | None) -> str | None:
    """Короткий отказ без имени и без чужого города. None — заявка всё ещё в листе этого города."""
    from handlers.settings.admin_core import _OUT_OF_SCOPE_ALERT, _card_out_of_scope

    if telegram_id is None:
        return _ALREADY
    if await _card_out_of_scope(admin_id, telegram_id):
        return _OUT_OF_SCOPE_ALERT
    if await get_setting("apps_waitlist_enabled") != "on":
        return _WAITLIST_OFF
    user = await get_user(telegram_id)
    if user is None or user.get("status") != "waitlist":
        return _ALREADY
    return None


async def _show_waitlist_page(callback: types.CallbackQuery, offset: int, all_seasons: bool) -> None:
    text, kb = await render_app_list_screen(
        callback.from_user.id, status="waitlist", offset=offset, all_seasons=all_seasons,
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)


async def _finish_list_decision(bot, admin_id: int, telegram_id: int, decision: str,
                                reason: str | None) -> str:
    """Эффекты и журнал очереди. Флип уже выигран: повторный разбор окна отмены письмо не шлёт."""
    from services.applications.application_effects import apply_decision_effects
    from services.applications.applications import record_decision
    from services.infra.background import spawn
    from services.scheduler import _now_moscow_naive

    spawn(apply_decision_effects(bot, telegram_id, decision, reason))
    try:
        await record_decision(
            telegram_id, decision, reason, admin_id, _now_moscow_naive(),
            effects_already_sent=True,
        )
    except Exception as e:
        logger.error(
            "admin=%s action=%s user=%s: не удалось записать журнал решения: %s",
            admin_id, decision, telegram_id, e,
        )
    from services.comms import quiet_hours
    notice = await quiet_hours.manager_notice(_now_moscow_naive(), telegram_id)
    if decision == "approved":
        return f"Одобрено · {notice}" if notice else "Одобрено"
    return f"Заявка отклонена. {notice}" if notice else "Заявка отклонена."


async def _approve_waitlist_from_list(
    callback: types.CallbackQuery, telegram_id: int, offset: int, all_seasons: bool,
) -> None:
    """Тот же атомарный флип, что у очереди: один победитель, повтор не шлёт письмо второй раз."""
    from services.applications.applications import claim_approve

    won = await claim_approve(telegram_id)
    if won:
        text = await _finish_list_decision(callback.bot, callback.from_user.id, telegram_id, "approved", None)
        await callback.answer(text)
    else:
        await callback.answer(_ALREADY)
    await _show_waitlist_page(callback, offset, all_seasons)


async def _answer_saved_waitlist(message: types.Message, data: dict) -> None:
    ret = data.get("apl_return") if isinstance(data, dict) else None
    if not isinstance(ret, dict):
        return
    try:
        offset = int(ret.get("offset") or 0)
    except (TypeError, ValueError):
        offset = 0
    if offset < 0:
        offset = 0
    text, kb = await render_app_list_screen(
        message.from_user.id,
        status="waitlist",
        offset=offset,
        all_seasons=bool(ret.get("all")),
    )
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


async def _ask_waitlist_reject(
    callback: types.CallbackQuery, state: FSMContext | None,
    telegram_id: int, offset: int, all_seasons: bool,
) -> None:
    """Та же причина и «Отмена», что у очереди. Возврат после ответа — на эту страницу списка."""
    if state is None:
        await callback.answer("Некорректная карточка", show_alert=True)
        return
    from domain.settings.schema import get_setting_typed
    from handlers.states import Approval
    from keyboards.builders import get_cancel_kb

    await state.update_data(
        apl_reject_id=telegram_id,
        apl_return={"status": "waitlist", "offset": offset, "all": all_seasons},
    )
    hint = await get_setting_typed("miniapp_applications_reject_hint_text")
    prompt = "Укажи причину отклонения:" + (f"\n{hint}" if hint else "")
    await callback.message.answer(prompt, reply_markup=get_cancel_kb())
    await state.set_state(Approval.list_reason)
    await callback.answer()


async def _decide_waitlist_from_list(
    callback: types.CallbackQuery, parts: list[str], state: FSMContext | None,
) -> None:
    parsed = _parse_waitlist_decision(parts)
    if parsed is None:
        await callback.answer("Некорректная карточка", show_alert=True)
        return
    kind, telegram_id, offset, all_seasons = parsed
    block = await waitlist_card_block(callback.from_user.id, telegram_id)
    if block:
        await callback.answer(block, show_alert=True)
        if block == _ALREADY:
            await _show_waitlist_page(callback, offset, all_seasons)
        return
    if kind == "n":
        await _ask_waitlist_reject(callback, state, telegram_id, offset, all_seasons)
        return
    await _approve_waitlist_from_list(callback, telegram_id, offset, all_seasons)


async def _open_from_list(callback: types.CallbackQuery, parts: list[str]) -> None:
    parsed = _parse_open(parts)
    if parsed is None:
        await callback.answer("Некорректная карточка", show_alert=True)
        return
    telegram_id, status, offset, all_seasons = parsed
    user = await get_user(telegram_id)
    if user is None:
        await callback.answer("Заявка не найдена. Обновите список.", show_alert=True)
        return
    # Лениво: карточка и городской гард живут в модулях, которые сами импортируют админку.
    from domain.cities import ALL_CITIES_LABEL, city_label, normalize_city
    from handlers.applications.admin_modcard_render import build_card_text
    from handlers.settings.admin_core import _OUT_OF_SCOPE_ALERT, _card_out_of_scope

    if await _card_out_of_scope(callback.from_user.id, telegram_id):
        await callback.answer(_OUT_OF_SCOPE_ALERT, show_alert=True)
        return
    if await _outside_this_list(user, status, all_seasons):
        await callback.answer("Этой заявки нет в этом списке. Обновите страницу.", show_alert=True)
        return
    _scope, label = await _admin_city_view(callback.from_user.id)
    card_label = label
    if label == ALL_CITIES_LABEL:
        card_label = await city_label(normalize_city(user.get("event_city")))
    card = await build_card_text(user, city_label_text=card_label)
    await callback.message.edit_text(
        card.text,
        parse_mode="HTML",
        reply_markup=await _list_card_keyboard(user, card, status, offset, all_seasons),
    )
    await callback.answer()


@router.callback_query(F.data == "admin_app_list")
async def admin_app_list_open(callback: types.CallbackQuery):
    text, kb = await render_app_list_screen(callback.from_user.id)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("apl:"))
async def apl_page(callback: types.CallbackQuery, state: FSMContext | None = None):
    parts = callback.data.split(":")
    # `apl:o:` — карточка, `apl:y:`/`apl:n:` — решение листа. Отдельный хендлер не регистрируем:
    # префикс остаётся `apl:`.
    if len(parts) >= 2 and parts[1] == "o":
        await _open_from_list(callback, parts)
        return
    if len(parts) >= 2 and parts[1] in ("y", "n"):
        await _decide_waitlist_from_list(callback, parts, state)
        return
    if len(parts) not in (3, 4) or (len(parts) == 4 and parts[3] != "all"):
        await callback.answer("Некорректная страница", show_alert=True)
        return
    all_seasons = len(parts) == 4
    _, status_raw, offset_raw = parts[:3]
    try:
        offset = int(offset_raw)
    except ValueError:
        offset = -1
    if offset < 0:
        await callback.answer("Некорректная страница", show_alert=True)
        return
    status = status_raw if status_raw in STATUS_LABELS else "approved"
    text, kb = await render_app_list_screen(
        callback.from_user.id, status=status, offset=offset, all_seasons=all_seasons
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()


@router.message(Approval.list_reason, F.text.in_({"Отмена"}) | F.text.startswith("/"))
async def apl_waitlist_reject_cancel(message: types.Message, state: FSMContext):
    """«Отмена» и команда с карточки списка не отклоняют и не открывают очередь."""
    from aiogram.types import ReplyKeyboardRemove

    data = await state.get_data()
    await state.set_state(None)
    await state.update_data(apl_return=None, apl_reject_id=None)
    text = (message.text or "").strip()
    if text not in ("Отмена", "/cancel"):
        note = "Отклонение отменено (введена команда). При необходимости повторите её."
    else:
        note = "Отклонение отменено."
    await message.answer(note, reply_markup=ReplyKeyboardRemove())
    await _answer_saved_waitlist(message, data)


@router.message(Approval.list_reason)
async def apl_waitlist_reject_reason(message: types.Message, state: FSMContext):
    """Причина — свободный текст, как в очереди. Повтор по уже решённой заявке ничего не шлёт."""
    from aiogram.types import ReplyKeyboardRemove
    from services.applications.applications import claim_reject

    data = await state.get_data()
    telegram_id = data.get("apl_reject_id")
    reason = message.text or "-"
    await state.set_state(None)
    await state.update_data(apl_return=None, apl_reject_id=None)
    block = await waitlist_card_block(message.from_user.id, telegram_id)
    if block:
        await message.answer(block, reply_markup=ReplyKeyboardRemove())
        await _answer_saved_waitlist(message, data)
        return
    ok = await claim_reject(telegram_id)
    if ok:
        text = await _finish_list_decision(
            message.bot, message.from_user.id, telegram_id, "rejected", reason,
        )
        await message.answer(text, reply_markup=ReplyKeyboardRemove())
    else:
        await message.answer("Заявка уже обработана.", reply_markup=ReplyKeyboardRemove())
    await _answer_saved_waitlist(message, data)
