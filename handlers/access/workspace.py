"""Role-specific entry points. Preview navigation carries no participant FSM state."""
import html
import time

from aiogram.types import InlineKeyboardButton as Button, InlineKeyboardMarkup, WebAppInfo

from database import db
from domain.access.assignments import load_access
from domain.cities import city_label
from handlers.settings.admin_core import _public_app_base, build_admin_keyboard
from services.access import workspace as desk
from services.forum.calendar_file import event_card
from services.registration.manager_preview import scenario

# Callback -> emoji for desk task buttons. A chosen city uses 📍, not the 🌍 entry.
DESK_TASK_EMOJI = {
    "admin_city_switch": "🌍",
    "admin_applications": "📋",
    "admin_questions": "💬",
    "admin_receipts": "🧾",
    "admin_checkin": "📷",
    "admin_program": "🗓",
    "admin_sos": "🆘",
    "lost_found_new": "🔎",
    "admin_game_review": "🏆",
    "srclink_new": "➕",
    "desk:mine": "🔗",
    "admin_source_stats": "📊",
    "admin_broadcast": "📣",
    "admin_amb_candidates": "🤝",
    "admin_stats": "📈",
    "desk:preview": "🧪",
    "desk:event": "🕒",
    "admin_settings": "⚙️",
    "desk:visibility": "👁",
    "desk:team": "👥",
}
CHOSEN_CITY_EMOJI = "📍"
DESK_MINI_APP_EMOJI = "📱"


def desk_task_text(callback, text, *, chosen_city=False):
    emoji = CHOSEN_CITY_EMOJI if chosen_city else DESK_TASK_EMOJI[callback]
    return f"{emoji} {text}"


def markup(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def app_row(topic, label):
    base = _public_app_base()
    if not base:
        return []
    return [[Button(text=label, web_app=WebAppInfo(url=f"{base}/app#/desk/{topic}"))]]


# Callback рабочего стола -> код кнопки, которым этот же контрол уже пишется в чате.
# Чужие роли (программа делегата, магазин, оффер Mini App) и сырой callback сюда не входят.
_DESK_BUTTON_CODES = {
    "admin_settings": "settings_menu",
    "admin_lookup": "lookup",
    "admin_export_partner": "export_open",
    "settings_search": "settings_search",
    "checkin_test_start": "checkin_test",
}


def desk_shown_codes(reply_markup):
    rows = getattr(reply_markup, "inline_keyboard", None) or []
    codes = []
    seen = set()
    for row in rows:
        for button in row:
            code = _DESK_BUTTON_CODES.get(getattr(button, "callback_data", None))
            if code and code not in seen:
                seen.add(code)
                codes.append(code)
    return codes


async def emit_desk_buttons(uid, reply_markup):
    codes = desk_shown_codes(reply_markup)
    if not codes:
        return
    from services.product_chat import _recording_on, track

    if not _recording_on():
        return
    for code in codes:
        await track(
            surface="organizer_menu", channel="telegram", raw_id=uid,
            goal=None, entry_type="button_shown", outcome="rendered",
            button=code, screen="admin_menu", step="render",
        )


async def open_desk(message, access, caps, full, query):
    payload = await desk_message(message.from_user.id, access, caps, full, query)
    sent = await message.answer(**payload)
    await emit_desk_buttons(message.from_user.id, payload.get("reply_markup"))
    return sent


async def desk_message(uid, access, caps, full=False, query=""):
    scope = await desk.effective_scope(uid, access)
    name = "Все города" if scope == "*" else await city_label(scope)
    catalogue = await desk.tasks(caps, scope)
    rows = [[Button(text=desk_task_text("admin_city_switch", name, chosen_city=scope != "*"),
                    callback_data="admin_city_switch")]]
    search = "" if full else query.strip().lower()
    for task in catalogue:
        if search and search not in (task["title"] + " " + task["tags"]).lower():
            continue
        if not full and not search and task["group"] == "День форума" and len(catalogue) > 6:
            if task["callback"] in ("admin_sos", "lost_found_new") and catalogue[0]["group"] != "День форума":
                continue
        count = task["count"]
        text = desk_task_text(task["callback"], task["title"] + (f" · {count}" if count is not None else ""))
        rows.append([Button(text=text, callback_data=task["callback"])])
    if full:
        shown = {b.callback_data for row in rows for b in row}
        for row in (await build_admin_keyboard(uid, full=True)).inline_keyboard:
            extra = [b for b in row if not b.callback_data or b.callback_data not in shown]
            if extra:
                rows.append(extra)
                shown.update(b.callback_data for b in extra)
    rows.extend(app_row("home", f"{DESK_MINI_APP_EMOJI} Рабочий стол в Mini App"))
    title = "Инструменты" if full else "Рабочий стол"
    return dict(text=f"{title} · {name}\n{await desk.stage(scope)}\n/admin tools — все разделы\n/admin utm — поиск ссылок",
                         reply_markup=markup(rows))


async def return_to_desk(callback):
    uid = callback.from_user.id
    access = await load_access(uid)
    if not access.workspace:
        return False
    scope = await desk.effective_scope(uid, access)
    payload = await desk_message(uid, access, access.caps(scope))
    await callback.message.edit_text(**payload)
    await emit_desk_buttons(uid, payload.get("reply_markup"))
    return True


async def open_preview(message, uid, *, index=0, track="full", expires=None, version=None):
    access = await load_access(uid)
    scope = await desk.effective_scope(uid, access)
    now = int(time.time())
    expires = expires or now + 900
    if not access.workspace or not access.caps(scope).intersection({"settings", "preview"}):
        return await message.answer("Предпросмотр недоступен. Вернитесь в /admin.")
    if now >= expires or (version and version != access.version[:10]):
        return await message.answer("Сеанс завершён или изменился доступ. Снова откройте /preview.")
    if scope == "*":
        return await message.answer("Сначала выберите город в /admin.")
    season = await db.get_setting("event_season") or "YouLead 27"
    steps = await scenario(access, scope, track, season)
    if not 0 <= index < len(steps):
        return await message.answer("Сценарий изменился. Откройте /preview заново.")
    item = steps[index]

    def button(label, pos, kind=track):
        data = f"desk:p:{pos}:{kind}:{expires}:{access.version[:10]}"
        return Button(text=label, callback_data=data)

    rows = []
    if not index:
        rows.append([button("Полная", 0, "full"), button("Короткая", 0, "short"), button("Вечеринка", 0, "party")])
        rows.append([button("Начать регистрацию", 3)])
        rows.extend([[button(step["label"], i)] for i, step in enumerate(steps) if i and step["id"] in
                     {"registered", "past", "approved", "denied", "again", "closed"}])
    else:
        for dest in item["next"]:
            label = steps[dest]["label"] if len(item["next"]) > 1 else "Дальше · учебный ответ"
            rows.append([button(label, dest)])
        rows.append([button("Назад", item["back"]), button("К сценариям", 0)])
    if item.get("channel"):
        rows.insert(0, [Button(text=item["channel"]["label"], url=item["channel"]["url"])])
    rows.extend(app_row("preview", "Сценарии и редактор в Mini App"))
    rows.append([Button(text="Завершить просмотр", callback_data="desk:exit")])
    summary = f"Пробный режим · {await city_label(scope)} · {season} · {track}\n{item['label']}\n{item['text']}"
    for value in [item.get("origin"), item.get("help"), *item.get("consent", []), *item.get("choices", [])]:
        if value:
            summary += "\n" + str(value)
    return await message.answer(summary[:4000], reply_markup=markup(rows), parse_mode=None)


async def action(callback):
    from services.product_chat import telegram_transport, track

    uid = callback.from_user.id
    await track(
        surface="organizer_menu", channel="telegram", raw_id=uid,
        goal=None, entry_type="text_menu", outcome="stepped",
        button="menu_item", screen="admin_menu", step="open",
        delivery_key=telegram_transport(callback),
    )
    access = await load_access(uid)
    scope = await desk.effective_scope(uid, access)
    caps = access.caps(scope)
    topic = callback.data.split(":", 1)[1]
    await callback.answer()
    if not access.workspace:
        return await callback.message.answer("Меню изменилось. Откройте /admin.")
    if topic == "exit":
        return await callback.message.edit_text("Просмотр завершён. Ваш рабочий диалог сохранён.")
    if topic == "preview":
        return await open_preview(callback.message, uid)
    if topic.startswith("p:"):
        parts = topic.split(":")
        if len(parts) == 5 and parts[1].isdigit() and parts[2] in ("full", "short", "party") and parts[3].isdigit():
            return await open_preview(callback.message, uid, index=int(parts[1]), track=parts[2],
                                      expires=int(parts[3]), version=parts[4])
    if topic == "event" and caps.intersection({"event", "settings"}):
        text = await event_card(scope) if scope != "*" else "Выберите город в /admin."
    elif (topic == "mine" or topic.startswith("mine:")) and "source_links" in caps:
        from services.registration.source_links import build_link
        page = topic.partition(":")[2]
        offset = int(page) if page.isdigit() and len(page) < 9 else 0
        tags = await desk.my_links(uid, scope)
        username = (await callback.bot.get_me()).username if tags else ""
        links = [build_link(username, t) for t in tags[offset:offset+20]]
        text = "Мои ссылки\n" + ("\n".join(links) or "Пока нет ссылок. Используйте /create_link.")
        paging = []
        if offset:
            paging.append(Button(text="Назад", callback_data=f"desk:mine:{max(0,offset-20)}"))
        if offset + 20 < len(tags):
            paging.append(Button(text="Дальше", callback_data=f"desk:mine:{offset+20}"))
        rows = ([paging] if paging else []) + app_row("mine", "Открыть в Mini App")
        rows.append([Button(text="К меню", callback_data="admin_menu")])
        return await callback.message.answer(text, reply_markup=markup(rows), parse_mode=None)
    elif topic == "team" and caps.intersection({"team", "settings"}):
        text = "Команда и доступы · проверьте город и срок в карточке сотрудника."
    elif topic == "visibility" and "settings" in caps:
        text = "Показ блока UTM · изменяет только видимость статистики."
    else:
        return await callback.message.answer("Действие больше недоступно. Откройте /admin.")
    await callback.message.answer(html.escape(text), parse_mode="HTML",
                                  reply_markup=markup(app_row(topic, "Открыть в Mini App") +
                                                      [[Button(text="К меню", callback_data="admin_menu")]]))
