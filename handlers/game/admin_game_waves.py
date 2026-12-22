"""Phase 32 (32-10, D-06/D-09/D-10/D-11/D-13): админка амбассадорских волн — отдельный шов,
своего `Router()` НЕТ, декорирует ОБЩИЙ `handlers.admin.router` (та же техника 13-02, что у
`handlers/game/admin_game_tasks.py`/`handlers/reg/reg_ambassador.py`).

Почему отдельный файл: `handlers/game/admin_gamification.py` стоит вплотную к потолку размера
(`tests/test_module_size_convention_260816.py`), новый экран волн туда не помещается —
тот же аргумент, что у `handlers/game/admin_game_tasks.py`.

Почему импортируется В ХВОСТЕ `handlers/game/admin_game_tasks.py` (см. последнюю строку того
файла): золотой снимок порядка регистрации (`tests/test_refac_snapshot_260816.py`) только
дополняется, независимо от того, какой модуль импортировали первым в тестах.

Состав экранов: список волн (`show_wave_list`), карточка волны с правкой полей/активацией/
удалением/копией (задача 3), экран итогов (план 32-11, `_wave_finish_screen`/`wavefin*`).

Ревизия 32-FIX (CR-04/WR-06/WR-07/WR-13/WR-16): визард создания/копии/правки волны (FSM
`WaveCreate`/`WaveEdit`, обработчики `wavenew`/`wavecopy*`/`waveedit*`/`wc*`) вынесен в
`handlers/game/admin_game_wave_wizard.py` — этот файл подошёл вплотную к потолку размера
(`tests/test_module_size_convention_260816.py`), а сами правки визарда (перепроверка права и
состава на каждом шаге, обработчик «Отмена») сюда уже не помещались. Импортирован В ХВОСТЕ
этого файла — та же дисциплина, что у соседних швов: золотой снимок регистрации только
перегруппировывается одним блоком, ни один хендлер не теряется (drift note в
`tests/test_refac_snapshot_260816.py`). WR-13: удаление волны (`wave_delete_go`) больше не
снимает напоминания о дедлайне у её заданий — они остаются жить «вне волн» со своим сроком.

Право на КАЖДОЕ изменяющее действие — `services.amb.ambassador_waves.can_edit_wave`/
`editable_city_codes` (per_city_visible_codes) ПЕРЕД чтением и записью — кнопка могла быть
нарисована до привязки менеджера к городу (T-32-10-01).
"""
import html as html_module
from datetime import datetime

from aiogram import F, types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import domain.cities as cities
from domain.cities import ALL_CITIES_LABEL, admin_selected_city
from database.db import (
    delete_wave,
    get_setting,
    get_wave,
    get_wave_results,
    list_wave_tasks,
    list_waves,
    set_wave_state,
    task_title,
)
from domain.game.labels import task_deadline, task_deadline_admin, task_has_deadline
from services.amb import ambassador_waves as aw
from services.scheduler import (
    cancel_wave_jobs,
    schedule_task_deadline_reminder,
    schedule_wave_end,
    schedule_wave_results_broadcast,
    schedule_wave_start_for_all,
)
from services.infra.timeutil import msk_now
from handlers.access.admin_caps import has_capability
from handlers.admin import router
# Модульная ссылка (не `from ... import name`): та же осторожность с порядком импорта, что у
# handlers/game/admin_game_tasks.py::_ag — на момент импорта этого файла admin_gamification может
# быть ещё частично инициализирован.
from handlers.game import admin_gamification as _ag

_STATE_LABELS = {
    "draft": "черновик",
    "active": "идёт",
    "closing": "ждёт итогов",
    "announced": "итоги объявлены",
}


def _fmt(iso: str | None) -> str:
    """ISO «%Y-%m-%d %H:%M:%S» -> «ДД.ММ.ГГГГ»; мусор — как есть (fail-soft)."""
    try:
        return datetime.strptime(str(iso), "%Y-%m-%d %H:%M:%S").strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return str(iso or "—")


ZERO_REFERRAL_WARNING = (
    "⚠️ Баллов за приглашённого — 0. Пока ставка равна нулю, новые приглашения "
    "баллов не принесут."
)
SET_REFERRAL_COINS_BUTTON = "💰 Задать баллы"
_REFERRAL_COINS = "ambassador_referral_coins"
_SCORING = (
    "В зачёт идут баллы за одобренные заявки по ссылкам амбассадоров "
    "и за зачтённые задания этой волны."
)


async def _referral_setup(admin_id: int, wave: dict) -> tuple[str, list[InlineKeyboardButton]]:
    """Показывает действующие ставки. Кнопка баллов редактирует общий ключ."""
    try:
        city = wave.get("event_city")
        cities_on = await cities.cities_module_on()
        scopes = [city]
        if cities_on and city is None:
            scopes.extend(cities.city_codes())
        rates = {
            scope: int(await cities.get_setting_typed_for_city(_REFERRAL_COINS, scope) or 0)
            for scope in scopes
        }
        zero_scopes = [scope for scope, rate in rates.items() if rate <= 0]
        zero_override = any([
            await get_setting(cities.per_city_key(_REFERRAL_COINS, scope))
            for scope in zero_scopes if scope and cities_on
        ])
    except Exception:
        return "Не удалось проверить баллы за приглашённого. Откройте волну ещё раз.", []
    if not zero_scopes:
        rate = str(rates[city]) if len(set(rates.values())) == 1 else "по настройкам города"
        return f"Баллов за одобренного приглашённого: {rate}.", []
    warning = ZERO_REFERRAL_WARNING if len(zero_scopes) == len(rates) else (
        "⚠️ В части настроек ставка за приглашённого равна нулю."
    )
    if zero_override:
        return f"{warning} Для конкурса проверьте городские ставки.", []
    if await has_capability(admin_id, "moderate_amb"):
        return warning, [InlineKeyboardButton(
            text=SET_REFERRAL_COINS_BUTTON, callback_data="admin_amb_points",
        )]
    return f"{warning} Попросите менеджера амбассадоров задать баллы.", []


async def _city_display(city: str | None) -> str:
    return ALL_CITIES_LABEL if city is None else html_module.escape(await cities.city_label(city))


def _state_label(wave: dict) -> str:
    state = wave["state"]
    if state == "active":
        try:
            if _wave_time(wave["starts_at"]) > msk_now():
                return "старт запланирован"
        except (TypeError, ValueError):
            pass
    return _STATE_LABELS.get(state, state)


def _wave_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")


# ── карточка волны (задача 3): правка полей, активация, удаление, копия «с карточки» ────────

async def _wave_card_screen(admin_id: int, wave: dict) -> tuple[str, InlineKeyboardMarkup]:
    """Кнопки строятся ровно по `wave_editable_fields` — недоступную в текущем состоянии
    кнопку не рисуем вовсе (правило проекта: менеджеру не показывают заведомо отказывающую
    кнопку), а под запертыми полями активной волны печатаем одну строку объяснения."""
    tasks = await list_wave_tasks(wave["id"], active_only=False)
    editable = aw.wave_editable_fields(wave)
    intro = wave.get("intro_text")
    prize = wave.get("prize_places")

    lines = [
        f"<b>{aw.wave_number_label(wave)} · {_state_label(wave)}</b>",
        f"Область волны: {await _city_display(wave.get('event_city'))}",
        f"{_fmt(wave['starts_at'])}–{_fmt(wave['ends_at'])}",
        f"Вводный текст: {intro if intro else 'нет'}",
        f"Призовых мест: {prize if prize else 'по общей настройке'}",
    ]
    if tasks:
        # WR-12: `task_deadline_admin` для задания без срока уже возвращает готовое «без
        # срока» — приклеенное безусловно «до » давало менеджеру «до без срока».
        task_lines = [
            (
                f"• {html_module.escape(str(task_title(t)))} — {t['coins']}🪙, "
                f"{'до ' + task_deadline_admin(t) if task_has_deadline(t) else task_deadline_admin(t)}"
            )
            for t in tasks
        ]
        lines.append("Задания волны:\n" + "\n".join(task_lines))
    else:
        lines.append("Заданий в волне пока нет.")
    if wave["state"] == "announced":
        winners = await get_wave_results(wave["id"])
        lines.append(f"Призёров в итогах: {len(winners)}")
    else:
        lines.append(f"Участников: {len(await aw.wave_rating(wave['id']))}")
    if wave["state"] == "active" and wave.get("started_notified_at"):
        lines.append(
            "📌 Стартовое сообщение уже отправлено — даты и состав заданий менять больше "
            "нельзя."
        )

    buttons: list[list[InlineKeyboardButton]] = []
    coins_row = []
    if wave["state"] in {"draft", "active"}:
        referral_text, coins_row = await _referral_setup(admin_id, wave)
        lines.append(referral_text)
    if wave["state"] == "draft":
        if _wave_time(wave["ends_at"]) <= msk_now():
            lines.append("Дата конца уже прошла. Измените даты, чтобы запустить волну.")
        elif not any(t.get("archived_at") is None for t in tasks):
            selection = "эту волну"
            if await cities.cities_module_on() and wave.get("event_city"):
                selection = "город волны, затем саму волну"
            lines.append(
                f"Добавьте хотя бы одно активное задание. В мастере задания выберите {selection}. "
                "После публикации вернитесь к черновику."
            )
            buttons.append([InlineKeyboardButton(text="➕ Добавить задание", callback_data="gtnew")])
        else:
            lines.append("Черновик сохранён. Запуск нужно подтвердить отдельно.")
            buttons.append([InlineKeyboardButton(
                text="▶️ Запустить волну", callback_data=f"waveactivate:{wave['id']}",
            )])
    if wave["state"] == "closing":
        buttons.append([InlineKeyboardButton(text="🏁 Итоги волны", callback_data=f"wavefin:{wave['id']}")])
    if wave["state"] == "announced":
        lines.append("Список призёров зафиксирован. Призы выдаёт организатор.")
    if "dates" in editable:
        buttons.append([InlineKeyboardButton(text="📅 Даты", callback_data=f"waveedit:{wave['id']}:dates")])
    if coins_row:
        buttons.append(coins_row)
    if "intro_text" in editable:
        buttons.append([InlineKeyboardButton(text="📝 Вводный текст", callback_data=f"waveedit:{wave['id']}:intro_text")])
    if "prize_places" in editable:
        buttons.append([InlineKeyboardButton(text="🏅 Призовых мест", callback_data=f"waveedit:{wave['id']}:prize_places")])
    if wave["state"] != "announced":
        buttons.append([InlineKeyboardButton(text="📋 Скопировать эту волну", callback_data=f"wavecopy:{wave['id']}")])
        buttons.append([InlineKeyboardButton(text="🗑 Удалить", callback_data=f"wavedel:{wave['id']}")])
    buttons.append([InlineKeyboardButton(text="← К списку волн", callback_data="admin_game_waves")])
    return "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


async def _wave_from_prefix(callback: types.CallbackQuery, prefix: str) -> tuple[int | None, dict | None]:
    """`<prefix><id>` -> (id, wave) с проверкой прав ПЕРЕД любым чтением/записью (T-32-10-01) —
    единая точка входа для всех изменяющих обработчиков карточки волны."""
    try:
        wave_id = int(callback.data[len(prefix):])
    except ValueError:
        await callback.answer("Некорректная волна", show_alert=True)
        return None, None
    wave = await get_wave(wave_id)
    if wave is None:
        await callback.answer("Волна не найдена — возможно, её уже удалили", show_alert=True)
        return None, None
    if not await aw.can_edit_wave(callback.from_user.id, wave):
        # IN-05а: городской менеджер видит в списке и общую волну (`event_city is None`),
        # ждущую главного менеджера, — «Эта волна другого города» вводила его в заблуждение,
        # будто где-то есть «правильный» город для неё.
        if wave.get("event_city") is None:
            await callback.answer(
                "Это общая волна для всех городов — её правит главный менеджер", show_alert=True,
            )
        else:
            await callback.answer("Эта волна другого города — доступа нет", show_alert=True)
        return None, None
    return wave_id, wave


@router.callback_query(F.data.startswith("wave:"))
async def show_wave_card(callback: types.CallbackQuery, state: FSMContext):
    wave_id, wave = await _wave_from_prefix(callback, "wave:")
    if wave is None:
        return
    await state.clear()
    text, kb = await _wave_card_screen(callback.from_user.id, wave)
    await _ag._edit_or_send_screen(callback.message, text, kb)
    await callback.answer()


# ── активация ─────────────────────────────────────────────────────────────────────────────

async def _wave_activation_blocker(wave_id: int, wave: dict) -> str | None:
    """WR-16 (остаток): общая проверка «можно ли вообще запускать эту волну» — общая для
    экрана подтверждения (`wave_activate_confirm`) и самого нажатия «Да, запустить»
    (`wave_activate_go`). Между показом экрана и нажатием кнопки состав заданий или даты волны
    могли смениться (менеджер Б успел вмешаться, старое сообщение с кнопкой ещё живо) — раньше
    это перепроверял только экран подтверждения, а сам запуск проверял только состояние волны.
    Возвращает готовое человеческое объяснение отказа, или `None`, если запускать можно."""
    if not await list_wave_tasks(wave_id, active_only=True):
        return f"Сначала добавьте задания: «🎯 Задания» → «➕ Новое» → {aw.wave_number_label(wave)}"
    ends_dt = _wave_time(wave["ends_at"])
    if ends_dt <= msk_now():
        return "Дата конца волны уже прошла — поправьте даты и запустите снова"
    return None


@router.callback_query(F.data.startswith("waveactivate:"))
async def wave_activate_confirm(callback: types.CallbackQuery, state: FSMContext):
    wave_id, wave = await _wave_from_prefix(callback, "waveactivate:")
    if wave is None:
        return
    if wave["state"] != "draft":
        await callback.answer("Волну уже нельзя запустить из этого состояния", show_alert=True)
        return
    blocker = await _wave_activation_blocker(wave_id, wave)
    if blocker:
        await callback.answer(blocker, show_alert=True)
        return
    now = msk_now()
    starts_dt = _wave_time(wave["starts_at"])
    when_text = (
        f"на {starts_dt:%d.%m.%Y в %H:%M} (мск)"
        if starts_dt > now else "в течение минуты"
    )
    rows = [
        [InlineKeyboardButton(text="▶️ Да, запустить", callback_data=f"waveactivate_go:{wave_id}")],
        [InlineKeyboardButton(text="← Отмена", callback_data=f"wave:{wave_id}")],
    ]
    referral_text, coins_row = await _referral_setup(callback.from_user.id, wave)
    if coins_row:
        rows.insert(1, coins_row)
    await _ag._edit_or_send_screen(
        callback.message,
        f"▶️ <b>Запустить {aw.wave_number_label(wave)}?</b>\n"
        f"Область волны: {await _city_display(wave.get('event_city'))}\n\n"
        f"Бот запланирует стартовое сообщение участникам {when_text}. "
        f"Даты и задания можно менять до отправки.\n\n{referral_text}",
        InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("waveactivate_go:"))
async def wave_activate_go(callback: types.CallbackQuery, state: FSMContext):
    wave_id, wave = await _wave_from_prefix(callback, "waveactivate_go:")
    if wave is None:
        return
    # WR-16 (остаток): между экраном подтверждения и этим нажатием состав заданий или даты
    # волны могли смениться — та же проверка, что показывала экран подтверждения.
    blocker = await _wave_activation_blocker(wave_id, wave)
    if blocker:
        await callback.answer(blocker, show_alert=True)
        text, kb = await _wave_card_screen(callback.from_user.id, wave)
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
        return
    ok = await set_wave_state(wave_id, "active", expected_state="draft")
    if not ok:
        await callback.answer("Волна уже запущена", show_alert=True)
        updated = await get_wave(wave_id)
        text, kb = await _wave_card_screen(callback.from_user.id, updated)
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
        return

    await schedule_wave_start_for_all(wave_id)
    ends_dt = datetime.strptime(wave["ends_at"], "%Y-%m-%d %H:%M:%S")
    schedule_wave_end(wave_id, ends_dt)
    for t in await list_wave_tasks(wave_id, active_only=True):
        dl = task_deadline(t)
        if dl is not None:
            schedule_task_deadline_reminder(t["id"], dl)

    notice = "Старт запланирован" if _wave_time(wave["starts_at"]) > msk_now() else "Волна запущена"
    await callback.answer(notice)
    updated = await get_wave(wave_id)
    text, kb = await _wave_card_screen(callback.from_user.id, updated)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)


# ── удаление ──────────────────────────────────────────────────────────────────────────────

@router.callback_query(F.data.startswith("wavedel:"))
async def wave_delete_confirm(callback: types.CallbackQuery, state: FSMContext):
    wave_id, wave = await _wave_from_prefix(callback, "wavedel:")
    if wave is None:
        return
    if wave["state"] == "announced":
        await callback.answer("Волна с объявленными итогами не удаляется", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 Да, удалить", callback_data=f"wavedel_go:{wave_id}")],
        [InlineKeyboardButton(text="← Отмена", callback_data=f"wave:{wave_id}")],
    ])
    await callback.message.edit_text(
        f"🗑 <b>Удалить {aw.wave_number_label(wave)}?</b>\n\n"
        "Пропадёт сама волна и её рейтинг. Задания волны останутся — они станут заданиями "
        "вне волн, уже начисленные баллы никуда не денутся.",
        parse_mode="HTML", reply_markup=kb,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("wavedel_go:"))
async def wave_delete_go(callback: types.CallbackQuery, state: FSMContext):
    wave_id, wave = await _wave_from_prefix(callback, "wavedel_go:")
    if wave is None:
        return
    if wave["state"] == "announced":
        await callback.answer("Волна с объявленными итогами не удаляется", show_alert=True)
        return

    # WR-13: снимаем ТОЛЬКО волновые джобы (старт/конец/итоги) — они привязаны к самой волне и
    # без неё бессмысленны. Задания волны переживают удаление (`delete_wave`: их `wave_id`
    # обнуляется, срок остаётся их собственным) и становятся заданиями «вне волн» — их
    # напоминание о дедлайне (D-26) снимать нельзя, иначе оно тихо потеряется навсегда, хотя
    # карточка удаления честно предупреждает, что задания останутся жить дальше.
    cancel_wave_jobs(wave_id)
    await delete_wave(wave_id)
    await callback.answer("Волна удалена")
    text, kb = await _wave_list_screen(callback.from_user.id)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)


# ── список волн ───────────────────────────────────────────────────────────────────────────

async def _wave_list_screen(admin_id: int) -> tuple[str, InlineKeyboardMarkup]:
    header = await admin_selected_city(admin_id)
    waves = await list_waves(city_scope=cities.city_scope(header))
    scope = "Общая область · модуль городов выключен" if header is None else await _city_display(
        None if header == cities.ALL_CITIES else header,
    )
    lines = ["🌊 <b>Конкурс приглашений · Волны</b>", f"Панель менеджера · {scope}", _SCORING]
    allowed = set(await aw.editable_city_codes(admin_id))
    all_cities = allowed == set(cities.city_codes())
    can_create = all_cities if header in (None, cities.ALL_CITIES) else header in allowed
    wave_lines = []
    open_buttons: list[list[InlineKeyboardButton]] = []
    for w in waves:
        city = w.get("event_city")
        name = aw.wave_number_label(w)
        task_count = len(await list_wave_tasks(w["id"], active_only=False))
        can_open = city in allowed if city is not None else all_cities
        scope_label = await _city_display(city)
        wave_lines.append(
            f"{name} · {scope_label}\n{_fmt(w['starts_at'])}–{_fmt(w['ends_at'])} · "
            f"{_state_label(w)} · заданий {task_count}"
            + ("" if can_open else " · доступ у менеджера этой области")
        )
        if can_open:
            button_scope = f" · {html_module.unescape(scope_label)}" if city != header else ""
            open_buttons.append([InlineKeyboardButton(text=name + button_scope, callback_data=f"wave:{w['id']}")])
    buttons: list[list[InlineKeyboardButton]] = []
    if can_create:
        buttons.append([InlineKeyboardButton(text="➕ Новая волна", callback_data="wavenew")])
    elif header == cities.ALL_CITIES:
        lines.append("Для городской волны выберите свой город в шапке «Геймификации».")
    elif header is None:
        lines.append("Общую волну ведёт менеджер с доступом ко всем городам.")
    else:
        lines.append("Создать волну может менеджер с доступом к этому городу.")
    if open_buttons:
        lines.append("Откройте нужную волну, чтобы продолжить, или создайте новую для другого конкурса."
                     if can_create else "Откройте доступную волну, чтобы продолжить.")
        buttons = open_buttons + buttons
        buttons.append([InlineKeyboardButton(text="📋 Скопировать прошлую", callback_data="wavecopy")])
    elif not waves:
        lines.append("Волн пока нет. Для нового конкурса подготовьте дату начала и дату конца."
                     if can_create else "Волн пока нет.")
    lines.extend(wave_lines)
    from handlers.settings.admin_sections import owner_back_button  # ленивый шов: admin_sections тянет этот модуль

    buttons.append([await owner_back_button("admin_game_waves")])
    return "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


@router.callback_query(F.data == "admin_game_waves")
async def show_wave_list(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    text, kb = await _wave_list_screen(callback.from_user.id)
    await _ag._edit_or_send_screen(callback.message, text, kb)
    await callback.answer()


# ── план 32-11 (D-16/D-17): итоги волны — подготовленный топ, подтверждение менеджера ──────
# Кнопка `wavefin:{wave_id}` приходит из `services.scheduler.send_wave_end_ping` личным
# сообщением менеджеру (не через карточку волны в админке) — `_wave_from_prefix` даёт ту же
# проверку прав на город (T-32-11-03), что и у остальных изменяющих действий этого файла, и
# заодно человеческий ответ на устаревшую/чужую кнопку.

async def _wave_finish_screen(wave: dict) -> tuple[str, InlineKeyboardMarkup]:
    """Экран D-16: подготовленный ботом топ + число сдач на проверке. Кнопка перехода к очереди
    проверки печатается ТОЛЬКО когда очередь непустая — CLAUDE.md запрещает рисовать кнопку,
    которой сейчас нечего делать."""
    summary = await aw.wave_end_summary(wave["id"])
    top_lines = [
        f"{row['place']}. {html_module.escape(str(row.get('name') or row['user_id']))} — {row['points']}"
        for row in summary["top"]
    ]
    lines = [
        f"🏁 {aw.wave_number_label(wave)} закончилась",
        f"Область волны: {await _city_display(wave.get('event_city'))}",
        "Топ:\n" + ("\n".join(top_lines) if top_lines else "пока пусто"),
    ]
    pending = summary["pending"]
    buttons: list[list[InlineKeyboardButton]] = []
    if pending:
        lines.append(
            f"На проверке ещё {pending} сдач — их результат в призёры уже не попадёт, если "
            "объявить итоги сейчас. Сначала проверьте, потом объявляйте."
        )
        buttons.append([InlineKeyboardButton(
            text="📋 Открыть сдачи на проверке", callback_data="admin_game_review",
        )])
    else:
        lines.append("Проверьте рейтинг и нажмите «Объявить итоги».")
    buttons.append([InlineKeyboardButton(text="🏁 Объявить итоги", callback_data=f"wavefin_go:{wave['id']}")])
    buttons.append([InlineKeyboardButton(text="← К карточке волны", callback_data=f"wave:{wave['id']}")])
    return "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


@router.callback_query(F.data.startswith("wavefin:"))
async def wave_finish_screen(callback: types.CallbackQuery, state: FSMContext):
    wave_id, wave = await _wave_from_prefix(callback, "wavefin:")
    if wave is None:
        return
    if wave["state"] == "announced":
        await callback.answer("Итоги этой волны уже объявлены", show_alert=True)
        return
    if wave["state"] != "closing":
        await callback.answer("Волна ещё не закончилась", show_alert=True)
        return
    await state.clear()
    text, kb = await _wave_finish_screen(wave)
    await _ag._edit_or_send_screen(callback.message, text, kb)
    await callback.answer()


@router.callback_query(F.data.startswith("wavefin_go:"))
async def wave_finish_confirm(callback: types.CallbackQuery, state: FSMContext):
    wave_id, wave = await _wave_from_prefix(callback, "wavefin_go:")
    if wave is None:
        return
    if wave["state"] != "closing":
        await callback.answer(
            "Итоги этой волны уже объявлены" if wave["state"] == "announced" else "Волна ещё не закончилась",
            show_alert=True,
        )
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Да, объявить", callback_data=f"wavefin_do:{wave_id}")],
        [InlineKeyboardButton(text="← Отмена", callback_data=f"wave:{wave_id}")],
    ])
    lines = [
        f"🏁 <b>Объявить итоги {aw.wave_number_label(wave)}?</b>",
        f"Область волны: {await _city_display(wave.get('event_city'))}",
        "",
        "Список призёров после этого не изменится: сдача, которую проверят позже, в призы уже "
        "не попадёт. Всем участникам волны уйдёт сообщение с их местом, призёрам — отдельное "
        "поздравление. Призы выдаёт организатор.",
    ]
    # CR-07: при ничьей на границе призовых мест призёров окажется больше, чем самих мест —
    # менеджер должен узнать об этом ДО подтверждения, а не после (список призёров сразу
    # заперт, D-17).
    tie_note = await aw.prize_tie_note(wave_id)
    if tie_note:
        lines.append(tie_note)
    await callback.message.edit_text(
        "\n".join(lines), parse_mode="HTML", reply_markup=kb,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("wavefin_do:"))
async def wave_finish_go(callback: types.CallbackQuery, state: FSMContext):
    wave_id, wave = await _wave_from_prefix(callback, "wavefin_do:")
    if wave is None:
        return
    result = await aw.announce_results(wave_id)
    if result is None:
        await callback.answer("Итоги этой волны уже объявлены", show_alert=True)
    else:
        # CR-06: джоба читает снимок из БД сама — standings больше не передаётся аргументом.
        schedule_wave_results_broadcast(wave_id)
        await callback.answer("Итоги объявлены")
    updated = await get_wave(wave_id)
    text, kb = await _wave_card_screen(callback.from_user.id, updated)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)


__all__ = [
    "show_wave_card", "show_wave_list",
    "wave_activate_confirm", "wave_activate_go",
    "wave_delete_confirm", "wave_delete_go",
    "wave_finish_screen", "wave_finish_confirm", "wave_finish_go",
]

# Ревизия 32-FIX: визард создания/копии/правки волны — новый шов, импортирован В ХВОСТЕ этого
# файла (та же дисциплина, что у admin_game_tasks.py::admin_game_waves выше по цепочке) —
# золотой снимок порядка (tests/test_refac_snapshot_260816.py) видит чистое перемещение блока
# хендлеров, независимо от того, какой модуль импортировали первым в тестах.
from handlers.game import admin_game_wave_wizard  # noqa: E402,F401
