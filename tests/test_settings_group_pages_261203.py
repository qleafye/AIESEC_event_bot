"""D011: длинный экран группы настроек не упирается в 4096 и не теряет ключи.

Страницы включаются только когда целый экран не влезает. Колбэк правки ключа
не меняется, «← Назад» по-прежнему ведёт в раздел.
"""
import asyncio
from html.parser import HTMLParser

from aiogram.types import InlineKeyboardButton

from config import config
from database import db
from domain.cities import ALL_CITIES, is_per_city, per_city_key, set_admin_city
from domain.settings.schema import PILES, SETTINGS_SCHEMA, setting_pile, setting_rare
from handlers.settings import admin_settings
from handlers.settings.admin_feature_screen import (
    GroupPiece,
    _PART_RESERVE,
    _render,
    _reserve_nav,
    clip_visible_html,
    group_page_callback,
    pack_group_pages,
    parse_group_callback,
    visible_text_length,
)
from handlers.settings.admin_sections import SETTINGS_MOVED_TEXT, owner_back_button, show_admin_section
from domain.settings.callback_token import view_cancel_callback
from handlers.settings.admin_settings import (
    cancel_city_view_callback,
    settings_edit_start,
    show_settings_group,
)
from tests._dbtpl import fast_init_db


ADMIN_ID = 900001
TG_TEXT = 4096
TG_BUTTONS = 100
CB_BYTES = 64


def _ready(tmp_path, name):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()
    config.ADMIN_IDS = [ADMIN_ID]
    asyncio.run(db.set_setting("event_city_enabled", "on"))


class _User:
    def __init__(self, uid):
        self.id = uid


class _Message:
    def __init__(self):
        self.text = None
        self.markup = None
        self.calls = 0

    async def edit_text(self, text, parse_mode=None, reply_markup=None, **kwargs):
        self.text = text
        self.markup = reply_markup
        self.calls += 1


class _Callback:
    def __init__(self, data, user_id=ADMIN_ID):
        self.data = data
        self.from_user = _User(user_id)
        self.message = _Message()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


class _State:
    def __init__(self):
        self.data = {}
        self.state = None

    async def clear(self):
        self.data = {}
        self.state = None

    async def set_state(self, state):
        self.state = state

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def get_data(self):
        return dict(self.data)

    async def get_state(self):
        return self.state


def _visible(text: str) -> str:
    """Та же мера, что у verify_game_group.py: текст после разбора HTML."""
    class Parser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parts = []

        def handle_data(self, data):
            self.parts.append(data)

    parser = Parser()
    parser.feed(text)
    return "".join(parser.parts)


def _buttons(kb):
    return [button for row in kb.inline_keyboard for button in row]


def _edit_label(key: str) -> str:
    for field_key, label, _prompt in admin_settings.SETTINGS_FIELDS:
        if field_key == key:
            return label
    return (SETTINGS_SCHEMA.get(key) or {}).get("label") or "Настройка"


def _ordered_keys(token: str, *, rare: bool) -> list[str]:
    keys = [
        key for key in admin_settings._settings_group_keys(token)
        if setting_rare(key) is rare
    ]
    if rare:
        return keys
    ordered = []
    for pile in PILES:
        ordered.extend(key for key in keys if setting_pile(key) == pile)
    return ordered


def _utf16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _assert_screen(text: str, kb, where: str) -> str:
    visible = _visible(text)
    buttons = _buttons(kb)
    assert text, where
    assert 0 < len(visible) <= TG_TEXT, (where, len(visible))
    assert _utf16(visible) <= TG_TEXT, (where, _utf16(visible), len(visible))
    assert visible_text_length(text) == len(visible), where
    assert len(buttons) <= TG_BUTTONS, (where, len(buttons))
    assert len(kb.model_dump_json(exclude_none=True).encode()) <= 6000, where
    assert max((len(row) for row in kb.inline_keyboard), default=0) <= 8, where
    for button in buttons:
        raw = button.callback_data or ""
        assert len(raw.encode()) <= CB_BYTES, (where, raw)
        if raw.startswith("settings_edit:"):
            key = raw.split(":", 1)[1]
            assert button.text == f"✏️ {_edit_label(key)}", (where, button.text)
    return visible


async def _assert_main_nav(buttons, token: str, *, paged: bool) -> None:
    """Возврат в раздел — кнопка «← Назад», не подпись чужого поля со словом «назад»."""
    expected = await owner_back_button(f"settings_group:{token}")
    backs = [button for button in buttons if button.text == "← Назад"]
    assert len(backs) == 1
    assert backs[0].callback_data == expected.callback_data
    labels = [button.text for button in buttons]
    for label in ("← Предыдущие", "Ещё →"):
        if label in labels:
            assert labels.index(label) < labels.index("← Назад")
    if not paged:
        assert "Ещё →" not in labels and "← Предыдущие" not in labels


async def _open(data: str):
    callback = _Callback(data)
    await show_settings_group(callback)
    return callback


async def _walk(data: str):
    """Реальный show_settings_group, дальше по кнопке «Ещё →»."""
    pages = [await _open(data)]
    seen = set()
    while len(pages) < 30:
        buttons = _buttons(pages[-1].message.markup)
        nxt = next((button for button in buttons if button.text == "Ещё →"), None)
        if nxt is None:
            return pages
        assert nxt.callback_data not in seen
        seen.add(nxt.callback_data)
        pages.append(await _open(nxt.callback_data))
    raise AssertionError(f"too many pages from {data}")


def _edits(pages) -> list[str]:
    found = []
    for page in pages:
        for button in _buttons(page.message.markup):
            raw = button.callback_data or ""
            if raw.startswith("settings_edit:"):
                found.append(raw.split(":", 1)[1])
    return found


async def _return_to_section(button, group_text: str) -> None:
    assert button.callback_data.startswith("admin_sec:")
    callback = _Callback(button.callback_data)
    await show_admin_section(callback)
    visible = _assert_screen(callback.message.text, callback.message.markup, button.callback_data)
    assert visible != _visible(group_text)
    assert callback.answers[-1] == (None, False)


def test_parse_group_callback_keeps_page_zero_unpaged():
    assert parse_group_callback("settings_group:game") == ("game", False, 0)
    assert parse_group_callback("settings_group:game:rare") == ("game", True, 0)
    assert parse_group_callback("settings_group:game:2") == ("game", False, 2)
    assert parse_group_callback("settings_group:chat_bind_texts:rare:3") == ("chat_bind_texts", True, 3)
    assert group_page_callback("game", 0, False) == "settings_group:game"
    assert group_page_callback("game", 1, False) == "settings_group:game:1"
    assert group_page_callback("game", 0, True) == "settings_group:game:rare"
    assert group_page_callback("chat_bind_texts", 2, True) == "settings_group:chat_bind_texts:rare:2"
    assert len(group_page_callback("chat_bind_texts", 1000, True).encode()) <= CB_BYTES


def test_pack_splits_on_buttons_and_keeps_a_fat_piece():
    header = ["⚙️ <b>Настройки → t</b>", ""]
    pieces = [
        GroupPiece(
            [f"k{i}: коротко"],
            [[InlineKeyboardButton(text=f"✏️ {i}", callback_data=f"settings_edit:k{i}")]],
            "work",
        )
        for i in range(4)
    ]
    tail = [[InlineKeyboardButton(text="← Назад", callback_data="admin_sec:game")]]
    pages = pack_group_pages(header, pieces, tail, text_limit=TG_TEXT, button_limit=5)
    assert [id(piece) for page in pages for piece in page] == [id(piece) for piece in pieces]
    assert len(pages) == 4
    for page in pages:
        _text, kb = _render(header, page, tail, part=_PART_RESERVE, nav_rows=_reserve_nav())
        assert sum(len(row) for row in kb.inline_keyboard) <= 5

    fat = GroupPiece(
        ["много кнопок"],
        [[InlineKeyboardButton(text=str(n), callback_data=f"c{n}")] for n in range(6)],
        "work",
    )
    packed = pack_group_pages(header, [pieces[0], fat], tail, text_limit=TG_TEXT, button_limit=5)
    assert [id(piece) for page in packed for piece in page] == [id(pieces[0]), id(fat)]
    assert packed[-1] == [fat]


def test_pack_splits_on_text_and_keeps_an_overlong_line():
    header = ["🏙 " + ("Я" * 64), "⚙️ <b>Настройки → Город</b>", "", "Подключено: да", ""]
    one = GroupPiece(["Первая: как везде · по умолчанию " + ("х" * 40)], [], "delegate")
    two = GroupPiece(["Вторая: как везде · по умолчанию " + ("х" * 40)], [], "delegate")
    giant = GroupPiece(["Г" * 5000], [], None)
    alone, _kb = _render(header, [one], [], part=_PART_RESERVE, nav_rows=[])
    pair, _kb = _render(header, [one, two], [], part=_PART_RESERVE, nav_rows=[])
    alone_visible = _visible(alone)
    pair_visible = _visible(pair)
    limit = max(len(alone_visible), _utf16(alone_visible))
    assert max(len(pair_visible), _utf16(pair_visible)) > limit
    pages = pack_group_pages(header, [one, two, giant], [], text_limit=limit, button_limit=TG_BUTTONS)
    assert pages[0] == [one]
    assert [piece.rows for page in pages for piece in page] == [one.rows, two.rows, giant.rows]
    for page in pages:
        text, _kb = _render(header, page, [], part=_PART_RESERVE, nav_rows=_reserve_nav())
        visible = _visible(text)
        assert len(visible) <= limit
        assert _utf16(visible) <= limit
    clipped = _render(header, pages[-1], [], part=_PART_RESERVE, nav_rows=_reserve_nav())[0]
    assert "Г" in clipped and "…" in clipped
    marked = clip_visible_html("<i>&lt;&amp;&gt;\U0001F680" + ("Я" * 80) + "</i>", 8)
    marked_visible = _visible(marked)
    assert len(marked_visible) <= 8 and _utf16(marked_visible) <= 8
    assert marked.count("<i>") == marked.count("</i>") == 1
    assert "&lt;&amp;&gt;" in marked and "\U0001F680" in marked
    wide = pack_group_pages(header, [one, two], [], text_limit=TG_TEXT, button_limit=TG_BUTTONS)
    assert wide == [[one, two]]
    text, kb = _render(header, wide[0], [], part=None, nav_rows=[])
    noop = [button for button in _buttons(kb) if button.callback_data == "settings_group_noop"]
    assert len(noop) == 1
    assert "Первая:" in text and "Вторая:" in text


def test_spb_game_pages_round_trip_and_edit(tmp_path):
    """Тот же путь, что verify_game_group.py, плюс остальные страницы и правка ключа не с первой."""
    _ready(tmp_path, "d011_game.db")

    async def check():
        await set_admin_city(ADMIN_ID, "spb")
        section = _Callback("admin_sec:game")
        await show_admin_section(section)
        section_text = section.message.text
        opened = next(
            button.callback_data
            for button in _buttons(section.message.markup)
            if "Тексты и настройки" in (button.text or "")
        )
        assert opened == "settings_group:game"
        pages = await _walk(opened)
        assert len(pages) > 1
        assert "Часть 1 из" in pages[0].message.text
        seen = []
        for index, page in enumerate(pages):
            _assert_screen(page.message.text, page.message.markup, f"game:{index}")
            buttons = _buttons(page.message.markup)
            await _assert_main_nav(buttons, "game", paged=True)
            seen.extend(_edits([page]))
            back = next(button for button in buttons if button.text == "← Назад")
            assert back.callback_data.endswith(":game"), back.callback_data
            await _return_to_section(back, page.message.text)
            restored = _Callback("admin_sec:game")
            await show_admin_section(restored)
            assert restored.message.text == section_text
        assert seen == _ordered_keys("game", rare=False)
        assert len(seen) == len(set(seen))

        page0 = pages[0].message.text
        assert "settings_group:game:0" not in [button.callback_data for button in _buttons(pages[0].message.markup)]
        prev = next(button for button in _buttons(pages[1].message.markup) if button.text == "← Предыдущие")
        assert prev.callback_data == "settings_group:game"
        back_to_first = await _open(prev.callback_data)
        assert back_to_first.message.text == page0
        stale = await _open("settings_group:game:999")
        assert stale.message.text == pages[-1].message.text

        rare_pages = await _walk("settings_group:game:rare")
        rare_edits = []
        for index, page in enumerate(rare_pages):
            _assert_screen(page.message.text, page.message.markup, f"game-rare:{index}")
            buttons = _buttons(page.message.markup)
            assert all(
                "назад" not in (button.text or "").lower()
                or (button.callback_data or "").startswith("settings_edit:")
                for button in buttons
            )
            home = next(button for button in buttons if button.callback_data == "settings_group:game")
            assert home.text == "← К экрану фичи"
            rare_edits.extend(_edits([page]))
        assert rare_edits == _ordered_keys("game", rare=True)
        home_screen = await _open("settings_group:game")
        assert home_screen.message.text == page0

        late = [key for key in seen if key not in set(_edits([pages[0]]))]
        key = next(
            key for key in reversed(late)
            if (SETTINGS_SCHEMA.get(key) or {}).get("type") == "text"
            and not (SETTINGS_SCHEMA.get(key) or {}).get("sensitive")
            and is_per_city(key)
        )
        value = "D011-VALUE-" + ("Я" * 180) + "-END"
        await db.set_setting(per_city_key(key, "spb"), value)
        found = None
        for page in await _walk("settings_group:game"):
            for button in _buttons(page.message.markup):
                if button.callback_data == f"settings_edit:{key}":
                    found = button
        assert found is not None
        assert found.text == f"✏️ {_edit_label(key)}"
        editor = _Callback(found.callback_data)
        await settings_edit_start(editor, _State())
        assert value in editor.message.text
        assert all(answer[0] != "Неизвестная кнопка" for answer in editor.answers)

    asyncio.run(check())


def test_every_group_all_cities_and_one_long_city(tmp_path):
    """Все группы, оба заголовка. Подпись города на 64 символа и чужие переопределения."""
    _ready(tmp_path, "d011_all.db")

    async def check():
        label = "<" * 64
        await db.set_setting("city_label__spb", label)
        for _title, token, keys in admin_settings.SETTINGS_GROUPS:
            for key in keys:
                if not is_per_city(key):
                    continue
                for code in ("msk", "tyumen"):
                    composed = per_city_key(key, code)
                    assert composed
                    await db.set_setting(composed, f"ov-{code}")

        tokens = [token for _title, token, _keys in admin_settings.SETTINGS_GROUPS]
        if admin_settings._settings_group_keys("misc"):
            tokens.append("misc")
        paged = set()
        for code in (ALL_CITIES, "spb"):
            assert await set_admin_city(ADMIN_ID, code)
            for token in tokens:
                main = await _walk(f"settings_group:{token}")
                edits = []
                for index, page in enumerate(main):
                    visible = _assert_screen(page.message.text, page.message.markup, f"{code}:{token}:{index}")
                    buttons = _buttons(page.message.markup)
                    await _assert_main_nav(buttons, token, paged=len(main) > 1)
                    edits.extend(_edits([page]))
                    if index in (0, len(main) - 1):
                        back = next(button for button in buttons if button.text == "← Назад")
                        if back.callback_data.startswith("admin_sec:"):
                            await _return_to_section(back, page.message.text)
                assert edits == _ordered_keys(token, rare=False), token
                if len(main) > 1:
                    paged.add(token)
                    assert "Часть" in main[0].message.text
                if code == "spb":
                    assert label in _visible(main[0].message.text)
                if code == ALL_CITIES and token == "game":
                    assert " · 🏙 " in "\n".join(page.message.text for page in main)
                rare = await _walk(f"settings_group:{token}:rare")
                rare_edits = []
                for index, page in enumerate(rare):
                    _assert_screen(page.message.text, page.message.markup, f"{code}:{token}:rare:{index}")
                    buttons = _buttons(page.message.markup)
                    assert all(
                        "назад" not in (button.text or "").lower() or (button.callback_data or "").startswith("settings_edit:")
                        for button in buttons
                    )
                    home = next(button for button in buttons if button.text == "← К экрану фичи")
                    assert home.callback_data == f"settings_group:{token}"
                    rare_edits.extend(_edits([page]))
                assert rare_edits == _ordered_keys(token, rare=True), token
                restored = await _open(home.callback_data)
                assert restored.message.text == main[0].message.text

        assert "game" in paged and "apps" in paged
        party = await _walk("settings_group:party")
        assert len(party) == 1
        assert "Часть" not in party[0].message.text
        assert all(button.text != "Ещё →" for button in _buttons(party[0].message.markup))
        same = await _open("settings_group:party:5")
        assert same.message.text == party[0].message.text

    asyncio.run(check())


def test_long_city_name_is_display_only_and_pages_fit(tmp_path):
    """Почти 4000 символов, <&> и астральный эмодзи: реестр цел, страницы влезают."""
    _ready(tmp_path, "d011_long_city.db")
    emoji = "\U0001F680"
    label = "<&>" + emoji + ("Я" * (3950 - 4))
    assert len(label) == 3950
    assert _utf16(label) == 3951

    async def check():
        await db.set_setting("city_label__spb", label)
        await set_admin_city(ADMIN_ID, "spb")
        stored = await db.get_setting("city_label__spb")
        assert stored == label
        for token in ("party", "game"):
            pages = await _walk(f"settings_group:{token}")
            assert len(pages) < 10, (token, len(pages))
            edits = []
            for index, page in enumerate(pages):
                visible = _assert_screen(page.message.text, page.message.markup, f"long:{token}:{index}")
                assert label not in visible
                assert "<&>" not in page.message.text
                edits.extend(_edits([page]))
            assert edits == _ordered_keys(token, rare=False), token
            head = pages[0].message.text
            assert "&lt;&amp;&gt;" in head
            assert emoji in head
            assert head.count(emoji) == 1
        assert await db.get_setting("city_label__spb") == label

    asyncio.run(check())


def test_city_field_cancel_returns_to_the_page_that_shows_it(tmp_path):
    """admin_sec:game → тексты → поле со второй страницы → кнопка «❌ Отмена» этого экрана."""
    _ready(tmp_path, "d011_cancel.db")

    async def cancel_from(key: str, pages):
        found_at = next(
            index
            for index, page in enumerate(pages)
            if any(button.callback_data == f"settings_edit:{key}" for button in _buttons(page.message.markup))
        )
        before = await db.get_setting(per_city_key(key, "spb"))
        state = _State()
        editor = _Callback(f"settings_edit:{key}")
        await settings_edit_start(editor, state)
        assert state.state is None and state.data == {}
        assert await db.get_setting(per_city_key(key, "spb")) == before
        cancel_button = next(
            button for button in _buttons(editor.message.markup) if button.text == "❌ Отмена"
        )
        assert cancel_button.callback_data == view_cancel_callback(key)
        cancel = _Callback(cancel_button.callback_data)
        await cancel_city_view_callback(cancel, state)
        assert SETTINGS_MOVED_TEXT not in (cancel.message.text or "")
        assert cancel.message.text == pages[found_at].message.text
        assert any(
            button.callback_data == f"settings_edit:{key}"
            for button in _buttons(cancel.message.markup)
        )
        back = next(button for button in _buttons(cancel.message.markup) if button.text == "← Назад")
        assert back.callback_data.endswith(":game")
        assert state.state is None and state.data == {}
        assert await db.get_setting(per_city_key(key, "spb")) == before
        return found_at

    async def check():
        await set_admin_city(ADMIN_ID, "spb")
        section = _Callback("admin_sec:game")
        await show_admin_section(section)
        opened = next(
            button.callback_data
            for button in _buttons(section.message.markup)
            if "Тексты и настройки" in (button.text or "")
        )
        assert opened == "settings_group:game"
        pages = await _walk(opened)
        assert len(pages) >= 2
        later = next(
            button.callback_data.split(":", 1)[1]
            for button in _buttons(pages[1].message.markup)
            if (button.callback_data or "").startswith("settings_edit:") and is_per_city(button.callback_data.split(":", 1)[1])
        )
        assert await cancel_from(later, pages) == 1
        named = "game_task_list_page_label"
        assert any(
            button.callback_data == f"settings_edit:{named}"
            for page in pages
            for button in _buttons(page.message.markup)
        )
        await cancel_from(named, pages)

    asyncio.run(check())
