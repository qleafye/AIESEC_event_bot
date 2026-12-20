"""Emoji prefixes on Telegram desk keyboards. No database."""
import asyncio

from aiogram.types import InlineKeyboardButton as Button, InlineKeyboardMarkup

from handlers.access import workspace as desk_ui
from services.access.workspace import TASKS

EXPECTED = {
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
HIDDEN_UNTIL_SEARCH_OR_TOOLS = {"admin_sos", "lost_found_new"}
APP_BASE = "https://desk.example"


def test_emoji_map_covers_every_desk_callback():
    callbacks = {row[3] for row in TASKS}
    assert set(desk_ui.DESK_TASK_EMOJI) == callbacks | {"admin_city_switch"}
    assert desk_ui.DESK_TASK_EMOJI == EXPECTED
    marks = [*EXPECTED.values(), desk_ui.CHOSEN_CITY_EMOJI, desk_ui.DESK_MINI_APP_EMOJI]
    assert len(marks) == len(set(marks))


def _catalogue():
    rows = []
    for group, title, _rights, callback, path, tags in TASKS:
        count = 5 if callback == "admin_applications" else None
        rows.append(dict(group=group, title=title, callback=callback, path=path, tags=tags, count=count))
    return rows


def _install(monkeypatch, scope):
    state = {"scope": scope}

    async def effective_scope(uid, access):
        return state["scope"]

    async def tasks(caps, scope):
        return _catalogue()

    async def stage(scope):
        return "Обзор городов" if scope == "*" else "Идёт набор"

    async def city_label(scope):
        return {"kzn": "Казань"}[scope]

    async def admin_keyboard(uid, full=False):
        return InlineKeyboardMarkup(inline_keyboard=[
            [Button(text="Заявки", callback_data="admin_applications")],
            [Button(text="Служебное", callback_data="admin_legacy")],
            [Button(text="Внешняя", url="https://example.test/doc")],
        ])

    monkeypatch.setattr(desk_ui.desk, "effective_scope", effective_scope)
    monkeypatch.setattr(desk_ui.desk, "tasks", tasks)
    monkeypatch.setattr(desk_ui.desk, "stage", stage)
    monkeypatch.setattr(desk_ui, "city_label", city_label)
    monkeypatch.setattr(desk_ui, "_public_app_base", lambda: APP_BASE)
    monkeypatch.setattr(desk_ui, "build_admin_keyboard", admin_keyboard)
    return state


def _flat(payload):
    return [button for row in payload["reply_markup"].inline_keyboard for button in row]


def _by_callback(payload):
    return {button.callback_data: button.text for button in _flat(payload) if button.callback_data}


def _message(title, name, stage):
    return f"{title} · {name}\n{stage}\n/admin tools — все разделы\n/admin utm — поиск ссылок"


def test_desk_message_renders_emoji_for_normal_search_and_tools(monkeypatch):
    state = _install(monkeypatch, "*")

    async def render(full=False, query=""):
        return await desk_ui.desk_message(1, None, set(), full=full, query=query)

    normal = asyncio.run(render())
    assert normal["text"] == _message("Рабочий стол", "Все города", "Обзор городов")
    normal_buttons = _by_callback(normal)
    assert normal_buttons["admin_city_switch"] == "🌍 Все города"
    for group, title, _rights, callback, _path, _tags in TASKS:
        if callback in HIDDEN_UNTIL_SEARCH_OR_TOOLS:
            assert callback not in normal_buttons
            continue
        suffix = " · 5" if callback == "admin_applications" else ""
        assert normal_buttons[callback] == f"{EXPECTED[callback]} {title}{suffix}"
    home = _flat(normal)[-1]
    assert home.text == "📱 Рабочий стол в Mini App"
    assert home.web_app.url == f"{APP_BASE}/app#/desk/home"
    assert [len(row) for row in normal["reply_markup"].inline_keyboard] == [1] * len(_flat(normal))

    search = asyncio.run(render(query="анкеты"))
    assert search["text"] == normal["text"]
    assert _by_callback(search) == {
        "admin_city_switch": "🌍 Все города",
        "admin_applications": "📋 Заявки · 5",
    }
    assert _flat(search)[-1].text == "📱 Рабочий стол в Mini App"
    found = asyncio.run(render(query="sos"))
    assert _by_callback(found)["admin_sos"] == "🆘 Запросы о помощи"
    assert "lost_found_new" not in _by_callback(found)

    state["scope"] = "kzn"
    tools = asyncio.run(render(full=True, query="zzzz-no-match"))
    assert tools["text"] == _message("Инструменты", "Казань", "Идёт набор")
    tools_buttons = _by_callback(tools)
    assert tools_buttons["admin_city_switch"] == "📍 Казань"
    for group, title, _rights, callback, _path, _tags in TASKS:
        suffix = " · 5" if callback == "admin_applications" else ""
        assert tools_buttons[callback] == f"{EXPECTED[callback]} {title}{suffix}"
    flat = _flat(tools)
    assert [button.callback_data for button in flat[:1 + len(TASKS)]] == [
        "admin_city_switch", *[row[3] for row in TASKS]
    ]
    assert flat[-3].text == "Служебное" and flat[-3].callback_data == "admin_legacy"
    assert flat[-2].text == "Внешняя" and flat[-2].url == "https://example.test/doc"
    assert flat[-1].text == "📱 Рабочий стол в Mini App"
    assert flat[-1].web_app.url == f"{APP_BASE}/app#/desk/home"
    assert "📋" not in flat[-3].text and "📋" not in flat[-2].text
