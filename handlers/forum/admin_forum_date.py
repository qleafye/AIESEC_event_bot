"""Дата и длина форума — всегда для конкретного города.

Форумные джобы (QR накануне, утренний повтор, шпаргалка волонтёрам, опрос неявившихся, отчёт
дня, меню дня форума, SOS) читают ТОЛЬКО свою дату города (`services.applications.reject_rules.forum_date_for`).
Раньше «🗓 Задать дату форума» с шапкой «🌍 Все города» молча писала общий `forum_date`, и его
наследовал каждый город без своей даты — Москве уходил QR «Завтра форум!» за чужой
региональный форум. Поэтому:

- с шапкой «🌍 Все города» правка даты не начинается сразу, а сначала просит выбрать город
  кнопками (рядом видно, у кого какая дата уже стоит); так же — длина форума и часовой пояс:
  их общее значение наследует каждый город без своего (`CITY_PICK_KEYS`);
- кнопки светофора «🚦 Готовность» несут город светофора в callback
  (`settings_edit_city:<ключ>@<код>`), а не полагаются на шапку админки: светофор Тюмени при
  шапке «СПб» правит Тюмень.

Выбор города переключает шапку админки на этот город: проверка права при сохранении
(`handlers/admin_settings.settings_edit_value`) сверяет город правки с шапкой, а менеджер видит,
в каком городе он теперь работает. Своих хендлеров у модуля нет: кнопки ведут в
`handlers/admin_settings.settings_edit_city` — то же право «Настройки», что у экрана настройки."""
from __future__ import annotations

from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from domain.cities import (
    admin_selected_city,
    cities_module_on,
    city_codes,
    city_label,
    enabled_cities,
    set_admin_city,
)
from services.applications.reject_rules import forum_date_for
from domain.settings.callback_token import city_reset_callback
from domain.settings.ops import per_city_visible_codes

# Ключи, которые светофор и выбор города правят «для города»: оба per_city в реестре.
CITY_FORUM_KEYS = ("forum_date", "sos_active_days", "forum_time", "forum_end_time", "forum_timezone")
# Ключи, которые с шапкой «🌍 Все города» не правятся «для всех»: общее значение длины форума и
# часового пояса наследует каждый город без своего — регион, поставивший «1 день» или «МСК+2»
# из «Все города», делал Москву однодневной (31.10 сканер не пускает никого) или сдвигал ей QR.
# Время и пояс календаря — туда же: иначе файл .ics Москвы взял бы чужое время.
CITY_PICK_KEYS = (*CITY_FORUM_KEYS, "city_tz_offset")

_PICK_TITLES = {
    "forum_date": "🗓 <b>Дата форума — для какого города?</b>",
    "sos_active_days": "🗓 <b>Сколько дней идёт форум — для какого города?</b>",
    "forum_time": "🕙 <b>Начало в календаре — для какого города?</b>",
    "forum_end_time": "🕙 <b>Конец в календаре — для какого города?</b>",
    "forum_timezone": "🌍 <b>Пояс календаря — для какого города?</b>",
    "city_tz_offset": "🕐 <b>Часовой пояс — для какого города?</b>",
}
_PICK_BODY = {
    "forum_date": (
        "У каждого города своя дата: по ней городу уходят QR накануне, утренний повтор, "
        "шпаргалка волонтёрам, отчёт и опрос после форума. Город без своей даты ничего этого "
        "не получит — общей даты «для всех» нет, чтобы QR не ушёл Москве за чужой форум. "
        "После одобрения делегат получит файл календаря (.ics) с этой датой: время и пояс "
        "календаря задаются рядом, на готовности форума."
    ),
    "forum_time": (
        "Во сколько начинается форум в файле календаря этого города. Например, 10:00. "
        "Общее значение получил бы каждый город без своего."
    ),
    "forum_end_time": (
        "Когда форум заканчивается. Без этого значения файл не задаёт окончание. "
        "Общее значение получил бы каждый город без своего."
    ),
    "forum_timezone": (
        "Пояс файла календаря, например Europe/Moscow. Это не сдвиг QR от Москвы. "
        "Общее значение получил бы каждый город без своего."
    ),
    "sos_active_days": (
        "У каждого города своя длина форума: по ней сканер пускает на вход, работают SOS, меню "
        "дня форума и отчёт дня. Общее значение получил бы каждый город без своего — "
        "«1 день» для регионов закрыл бы Москве второй день."
    ),
    "city_tz_offset": (
        "У каждого города свой часовой пояс: по нему уходят QR и считаются сессии. Общее "
        "значение получил бы каждый город без своего — Москва ушла бы в чужой пояс."
    ),
}


async def calendar_preview(code: str | None) -> str:
    from services.forum.calendar_file import calendar_hours

    if not await forum_date_for(code):
        return "Файл календаря не отправится, пока не задана дата начала форума."
    start, end = await calendar_hours(code)
    if not start:
        return "В новых файлах календаря будет только дата. Укажите «Начало в календаре»."
    if not end:
        return f"В новых файлах календаря начало в {start:%H:%M}. Уточните «Конец в календаре»."
    return f"Время форума в новых файлах календаря — с {start:%H:%M} до {end:%H:%M}."


def city_edit_callback(key: str, code: str) -> str:
    """Кнопка правки `key` для города `code` — тот же `settings_edit_city`, что у экрана
    настройки (и то же право «Настройки»), но с городом в самой кнопке."""
    return f"settings_edit_city:{key}@{code}"


async def _city_value_text(key: str, code: str) -> str:
    if key == "forum_date":
        return await forum_date_for(code) or "дата не задана"
    from domain.cities import get_setting_typed_for_city
    value = await get_setting_typed_for_city(key, code)
    if key == "city_tz_offset":
        from services.infra.timeutil import clamp_offset, offset_label
        return offset_label(clamp_offset(value))
    if key in ("forum_time", "forum_end_time", "forum_timezone"):
        text = str(value).strip() if value else ""
        return text or "не задано"
    return f"дней: {value}"


async def forum_date_city_picker(admin_id: int, key: str = "forum_date") -> tuple[str, InlineKeyboardMarkup]:
    """Экран «для какого города?» — по кнопке на каждый включённый город, который этот
    админ вправе править, с уже заданным значением рядом."""
    visible = set(await per_city_visible_codes(admin_id))
    rows: list[list[InlineKeyboardButton]] = []
    for c in await enabled_cities():
        code = c["code"]
        if code not in visible:
            continue
        label = await city_label(code)
        rows.append([InlineKeyboardButton(
            text=f"🏙 {label} — {await _city_value_text(key, code)}",
            callback_data=city_edit_callback(key, code),
        )])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="settings_cancel")])
    text = f"{_PICK_TITLES[key]}\n\n{_PICK_BODY[key]}\n\nВыберите город — шапка админки переключится на него."
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def show_forum_date_city_picker(callback: types.CallbackQuery, state: FSMContext, key: str = "forum_date") -> None:
    # Ни один ввод не должен лечь в общий ключ, пока город не выбран; присланное текстом
    # получает ответ «сначала выберите город» (handlers/admin_settings.settings_edit_value).
    from handlers.states import EditSetting
    await state.clear()
    await state.set_state(EditSetting.waiting_for_value)
    await state.set_data({"forum_date_pick_city": True})
    text, kb = await forum_date_city_picker(callback.from_user.id, key)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()


async def switch_header_to_button_city(callback: types.CallbackQuery, raw: str) -> str | None:
    """`settings_edit_city:<ключ>@<код>` — кнопка несёт город. Переключает шапку админки на этот
    город (проверка права при сохранении сверяет город правки с шапкой) и возвращает ключ;
    `None` — отказ уже показан алертом."""
    key, _, code = raw.partition("@")
    admin_id = callback.from_user.id
    if key not in CITY_PICK_KEYS:
        await callback.answer("Неизвестная кнопка", show_alert=True)
        return None
    if not await cities_module_on():  # светофор без городов шлёт обычный settings_edit:<ключ>
        await callback.answer("Города выключены", show_alert=True)
        return None
    if code not in city_codes() or code not in await per_city_visible_codes(admin_id):
        await callback.answer("Этот город правит суперадмин.", show_alert=True)
        return None
    if await admin_selected_city(admin_id) != code and not await set_admin_city(admin_id, code):
        await callback.answer("Не получилось переключиться на этот город.", show_alert=True)
        return None
    return key


# ── Экран даты города: общей даты нет, «↩️ Как везде» для неё — неправда ──────────────────
#
# При включённых городах форумные функции читают только дату города (`forum_date_for` без
# отката на общую). Обычный экран городской настройки писал «Как везде. Общий текст: 03.10» и
# предлагал «↩️ Как везде» — менеджер видел дату и считал город настроенным, а кнопка на деле
# стирала дату города и выключала ему QR, SOS и меню дня форума.

NO_CITY_DATE_LINE = ("Своей даты нет — QR накануне, SOS и меню дня форума этому городу "
                     "не включатся. Нажмите «✏️ Изменить…» и пришлите дату.")
CLEAR_CITY_DATE_BTN = "🗑 Стереть дату города"


def is_city_only_key(key: str) -> bool:
    """Ключ, у которого при включённых городах нет общего значения «как везде»."""
    return key == "forum_date"


def reset_city_button_text(key: str) -> str:
    return CLEAR_CITY_DATE_BTN if is_city_only_key(key) else "↩️ Как везде"


async def clear_city_date_confirm(key: str, code: str, current: str) -> tuple[str, InlineKeyboardMarkup]:
    """Подтверждение «🗑 Стереть дату города» — с тем, что у города выключится."""
    import html
    label = html.escape(await city_label(code))
    text = (
        f"🗑 Стереть дату форума города {label} (<b>{html.escape(current)}</b>)?\n\n"
        "Без даты этому городу перестанут работать: QR накануне и утренний повтор, кнопка "
        "«🆘 SOS», меню дня форума, шпаргалка волонтёрам, отчёт дня и опрос неявившихся. "
        "Общей даты «для всех» нет — город останется без форума, пока вы не зададите дату снова."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 Да, стереть дату", callback_data=city_reset_callback("go", key, code))],
        [InlineKeyboardButton(text="← Отмена", callback_data=city_reset_callback("back", key))],
    ])
    return text, kb


PICK_CITY_FIRST = ("Сначала выберите город кнопкой выше — эта настройка задаётся для города. "
                   "Передумали — нажмите «❌ Отмена».")


def clear_hint(key: str) -> str:
    """Подсказка под экраном правки поля города. У даты форума «-» ведёт на то же
    подтверждение, что «🗑 Стереть дату города», — стереть её одним символом нельзя."""
    if is_city_only_key(key):
        return ("\n\n<i>Пришлите новую дату сообщением. Стереть дату — «🗑 Стереть дату города» "
                "или «-» (бот переспросит).</i>")
    return "\n\n<i>Пришлите новое значение сообщением. Чтобы очистить поле — отправьте «-».</i>"


async def dash_clear_screen(base: str | None, composed: str, code: str) -> tuple[str, InlineKeyboardMarkup] | None:
    """«-» на экране даты города: вместо молчаливого удаления — подтверждение «🗑» (или
    объяснение, что стирать нечего). `None` — ключ не «только у города», обычный сброс."""
    if not base or not is_city_only_key(base):
        return None
    from database.db import get_setting
    current = await get_setting(composed)
    if not current:
        back = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="← Назад", callback_data=city_reset_callback("back", base))]])
        return "У города и так нет своей даты форума — стирать нечего.", back
    return await clear_city_date_confirm(base, code, current)


async def with_ready_button(kb: InlineKeyboardMarkup, key: str, code: str | None, admin_id: int) -> InlineKeyboardMarkup:
    """После сохранения даты/длины форума города — кнопка «🚦 К готовности форума» этого
    города (иначе пути назад в светофор нет). Право — то же, что у кнопки хаба (`forum_ready:*`)."""
    if key not in CITY_FORUM_KEYS or not code:
        return kb
    from handlers.access.admin_caps import _holds, required_capability, resolve_capabilities
    cb = f"forum_ready:{code}"
    cap = required_capability(callback_data=cb)
    if cap is None or not _holds(await resolve_capabilities(admin_id), cap):
        return kb
    btn = [InlineKeyboardButton(text="🚦 К готовности форума", callback_data=cb)]
    return InlineKeyboardMarkup(inline_keyboard=[btn, *kb.inline_keyboard])
