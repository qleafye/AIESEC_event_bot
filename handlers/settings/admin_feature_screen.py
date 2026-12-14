"""Экран одной фичи: подключено, включено, пустые тексты и три кучи.

Редкое открывается отдельно. Строки «наполовину» этот модуль не рисует.
Городское переопределение поведения сюда не входит — шапка города только
показывает уже сохранённое значение, как соседние экраны настроек.
"""
import html as html_module
from dataclasses import dataclass
from html.parser import HTMLParser

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database.db import get_setting
from domain.cities import (
    ALL_CITIES,
    admin_selected_city,
    cities_module_on,
    city_label,
    city_override_codes,
    is_per_city,
    per_city_key,
)
from domain.settings.schema import (
    EMPTY_PILE_TEXT,
    FEATURE_SWITCH,
    PILE_LABELS,
    PILE_SERVICE,
    PILE_WORK,
    PILES,
    SETTINGS_SCHEMA,
    feature_status_lines,
    is_wiring_key,
    setting_pile,
    setting_rare,
    switch_phrase,
)
from services.forum.program import own_program_photo

# Кнопка выключателя на экране фичи. Оплата из бота уехала в приложение — там только строка.
_SWITCH_BUTTON = {
    "reg": "settings_toggle_reg",
    "party": "toggle_party_enabled",
    "consent": "toggle_consent_enabled",
}


def _settings():
    from handlers.settings import admin_settings
    return admin_settings


def _label(st, key: str) -> str:
    for field_key, label, _prompt in st.SETTINGS_FIELDS:
        if field_key == key:
            return label
    meta = SETTINGS_SCHEMA.get(key) or {}
    return meta.get("label") or "Настройка"


async def _header(admin_id):
    header_code = await admin_selected_city(admin_id) if admin_id is not None else None
    per_city_ctx = bool(header_code and header_code != ALL_CITIES)
    return header_code, per_city_ctx


async def _stored(key: str, header_code, per_city_ctx):
    if per_city_ctx and is_per_city(key):
        own_key = per_city_key(key, header_code)
        own_value = await get_setting(own_key) if own_key else None
        if own_value:
            return own_value, True
    return await get_setting(key), False


async def _flag_line(st, key: str, label: str, header_code, per_city_ctx, city_module_on: bool) -> str:
    label = html_module.escape(label or "")
    if per_city_ctx and is_per_city(key):
        _value, own = await _stored(key, header_code, True)
        if own:
            return f"{label}: ✏️ своё"
        value = await get_setting(key)
        if value:
            common = "задано"
        elif key in st._SETTINGS_DISPLAY_DEFAULTS:
            common = "по умолчанию"
        else:
            common = "не задано"
        return f"{label}: как везде · {common}"
    value, _own = await _stored(key, header_code, False)
    if value:
        flag = "✏️ задано"
    elif key in st._SETTINGS_DISPLAY_DEFAULTS:
        flag = "<i>по умолчанию</i>"
    else:
        flag = "<i>— не задано</i>"
    city_suffix = ""
    if city_module_on and is_per_city(key):
        codes = await city_override_codes(key)
        if codes:
            city_suffix = f" · 🏙 {len(codes)}"
    return f"{label}: {flag}{city_suffix}"


async def _effectively_set(st, key: str, header_code, per_city_ctx) -> bool:
    value, own = await _stored(key, header_code, per_city_ctx)
    if own or value:
        return True
    return key in st._SETTINGS_DISPLAY_DEFAULTS


async def _status(st, token: str, keys: list[str], header_code, per_city_ctx) -> list[str]:
    wiring = [key for key in keys if is_wiring_key(key)]
    connected = True
    if wiring:
        connected = False
        for key in wiring:
            if await _effectively_set(st, key, header_code, per_city_ctx):
                connected = True
                break
    switch = FEATURE_SWITCH.get(token)
    raw = None
    if switch:
        raw, _own = await _stored(switch, header_code, per_city_ctx)
    missing = []
    for key in keys:
        if setting_pile(key) != "delegate":
            continue
        meta = SETTINGS_SCHEMA.get(key) or {}
        if meta.get("type") != "text":
            continue
        if await _effectively_set(st, key, header_code, per_city_ctx):
            continue
        missing.append(_label(st, key))
    return feature_status_lines(connected, switch_phrase(switch, raw), missing)


async def _photo_lines(st, header_code, per_city_ctx) -> list[str]:
    lines = []
    for prefix, label, _prompt in st.PHOTO_FIELDS:
        own = prefix == "program" and per_city_ctx
        photo = await (own_program_photo(header_code) if own else get_setting(f"{prefix}_photo_file_id"))
        safe = html_module.escape(label)
        lines.append(f"{safe}: {'✅ загружена' if photo else '<i>— не задано</i>'}")
    for prefix, label, _prompt in st.FILE_FIELDS:
        photo = await get_setting(f"{prefix}_photo_file_id")
        doc = await get_setting(f"{prefix}_doc_file_id")
        safe = html_module.escape(label)
        lines.append(f"{safe}: {'✅ загружен' if (photo or doc) else '<i>— не задано</i>'}")
    return lines


def _photo_buttons(st, filled: dict[str, bool]) -> list:
    buttons = []
    for prefix, label, _prompt in st.PHOTO_FIELDS:
        buttons.append(InlineKeyboardButton(
            text=f"📷 {label}", callback_data=f"settings_photo:{prefix}",
        ))
    for prefix, label, _prompt in st.FILE_FIELDS:
        buttons.append(InlineKeyboardButton(
            text=f"📎 {label}", callback_data=f"settings_file:{prefix}",
        ))
    return buttons


# Запас под подтверждение и предупреждение после правки. Количества кнопок
# недостаточно: в «Заявках» 86 кнопок занимали почти 12 КБ без текста сообщения.
TG_TEXT_LIMIT = 3500
TG_BUTTON_LIMIT = 40
MARKUP_BUDGET = 6000  # байт UTF-8 в компактном JSON
# Запас на «Часть n из m»: настоящая строка не длиннее этой, пока страниц не больше 1000.
_PART_RESERVE = "Часть 1000 из 1000"
_NAV_PREV = "← Предыдущие"
_NAV_NEXT = "Ещё →"
# Подпись города в шапке. Обычные имена (до 64) не трогаем; длинное значение в реестре остаётся.
_HEADER_LABEL_LIMIT = 64


class _VisibleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def visible_text(text: str) -> str:
    parser = _VisibleText()
    parser.feed(text)
    return "".join(parser.parts)


def visible_text_length(text: str) -> int:
    return len(visible_text(text))


def visible_utf16_length(text: str) -> int:
    return len(visible_text(text).encode("utf-16-le")) // 2


def _text_units(text: str) -> tuple[int, int]:
    parsed = visible_text(text)
    return len(parsed), len(parsed.encode("utf-16-le")) // 2


def _button_count(kb: InlineKeyboardMarkup) -> int:
    return sum(len(row) for row in kb.inline_keyboard)


def _within_limits(text: str, kb: InlineKeyboardMarkup, text_limit: int, button_limit: int) -> bool:
    if _button_count(kb) > button_limit:
        return False
    code_points, utf16_units = _text_units(text)
    return (code_points <= text_limit and utf16_units <= text_limit
            and len(kb.model_dump_json(exclude_none=True).encode()) <= MARKUP_BUDGET)


def clip_header_label(label: str, limit: int = _HEADER_LABEL_LIMIT) -> str:
    """Короче только показ. Режем по кодовым точкам до экранирования, эмодзи не рвём."""
    utf16_units = len(label.encode("utf-16-le")) // 2
    if len(label) <= limit and utf16_units <= limit:
        return label
    kept: list[str] = []
    used = 1  # место под «…»
    for char in label:
        units = len(char.encode("utf-16-le")) // 2
        if len(kept) + 2 > limit or used + units > limit:
            break
        kept.append(char)
        used += units
    return "".join(kept) + "…"


_BUTTON_TEXT_LIMIT = 64


def _fit_keyboard(kb: InlineKeyboardMarkup) -> InlineKeyboardMarkup:
    """Подпись кнопки Telegram — не длиннее 64 единиц UTF-16. callback_data не режем."""
    changed = False
    rows = []
    for row in kb.inline_keyboard:
        new_row = []
        for button in row:
            short = clip_header_label(button.text or "", _BUTTON_TEXT_LIMIT)
            if short != (button.text or ""):
                changed = True
                button = button.model_copy(update={"text": short})
            new_row.append(button)
        rows.append(new_row)
    if not changed:
        return kb
    return InlineKeyboardMarkup(inline_keyboard=rows)


def clip_visible_html(src: str, max_units: int) -> str:
    """Укоротить видимый текст, не разрывая сущность, тег и символ вне BMP."""
    if max_units < 1:
        max_units = 1
    out: list[str] = []
    stack: list[str] = []
    code_points = 0
    utf16_units = 0
    index = 0
    size = len(src)
    cut = False

    def room(extra_cp: int, extra_u16: int, reserve_ellipsis: bool) -> bool:
        ellipsis = 1 if reserve_ellipsis else 0
        return (
            code_points + extra_cp + ellipsis <= max_units
            and utf16_units + extra_u16 + ellipsis <= max_units
        )

    while index < size:
        char = src[index]
        if char == "<":
            end = src.find(">", index)
            if end < 0:
                cut = True
                break
            tag = src[index:end + 1]
            out.append(tag)
            inner = tag[1:-1].strip()
            if inner.startswith("/"):
                name = inner[1:].split()[0].lower()
                if stack and stack[-1] == name:
                    stack.pop()
            elif not inner.endswith("/") and not inner.startswith(("!", "?")) and inner:
                stack.append(inner.split()[0].lower())
            index = end + 1
            continue
        if char == "&":
            end = src.find(";", index)
            if end < 0 or end - index > 12:
                token, decoded, step = "&", "&", 1
            else:
                token = src[index:end + 1]
                decoded = html_module.unescape(token)
                step = len(token)
            extra_cp = len(decoded)
            extra_u16 = len(decoded.encode("utf-16-le")) // 2
            more = index + step < size or bool(stack)
            if not room(extra_cp, extra_u16, more):
                cut = True
                break
            out.append(token)
            code_points += extra_cp
            utf16_units += extra_u16
            index += step
            continue
        units = len(char.encode("utf-16-le")) // 2
        more = index + 1 < size or bool(stack)
        if not room(1, units, more):
            cut = True
            break
        out.append(char)
        code_points += 1
        utf16_units += units
        index += 1
    if cut or index < size:
        out.append("…")
        for name in reversed(stack):
            out.append(f"</{name}>")
    return "".join(out)


@dataclass
class GroupPiece:
    lines: list[str]
    rows: list[list[InlineKeyboardButton]]
    pile: str | None = None


def group_page_callback(token: str, page: int, rare: bool) -> str:
    parts = [token]
    if rare:
        parts.append("rare")
    if page > 0:
        parts.append(str(page))
    return "settings_group:" + ":".join(parts)


def parse_group_callback(data: str) -> tuple[str, bool, int]:
    raw = data.split(":", 1)[1] if data.startswith("settings_group:") else data
    parts = [part for part in raw.split(":") if part]
    token = parts[0] if parts else ""
    rare = False
    page = 0
    for part in parts[1:]:
        if part == "rare":
            rare = True
        elif part.isdigit():
            page = int(part)
    return token, rare, page


def _edit_row(st, key: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=f"✏️ {_label(st, key)}", callback_data=f"settings_edit:{key}")]


def _body(pieces: list[GroupPiece]) -> tuple[list[str], list[list[InlineKeyboardButton]]]:
    lines: list[str] = []
    rows: list[list[InlineKeyboardButton]] = []
    prev = None
    for piece in pieces:
        if piece.pile is not None and piece.pile != prev:
            lines.append(f"<b>{PILE_LABELS[piece.pile]}</b>")
            rows.append([InlineKeyboardButton(text=PILE_LABELS[piece.pile], callback_data="settings_group_noop")])
            prev = piece.pile
        lines.extend(piece.lines)
        rows.extend(piece.rows)
    return lines, rows


def _header_with_part(header: list[str], part: str | None) -> list[str]:
    lines = list(header)
    if not part:
        return lines
    for index, line in enumerate(lines):
        if line.startswith("⚙️"):
            lines.insert(index + 1, part)
            return lines
    return [part, *lines]


def _render(header, pieces, tail_rows, *, part, nav_rows):
    body_lines, body_rows = _body(pieces)
    text = "\n".join(_header_with_part(header, part) + body_lines)
    rows = [*body_rows, *nav_rows, *tail_rows]
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    return text, kb


def _reserve_nav() -> list[list[InlineKeyboardButton]]:
    return [[
        InlineKeyboardButton(text=_NAV_PREV, callback_data="settings_group:".ljust(64, "_")),
        InlineKeyboardButton(text=_NAV_NEXT, callback_data="settings_group:".ljust(64, "_")),
    ]]


def _trial_fits(header, pieces, tail_rows, text_limit: int, button_limit: int) -> bool:
    text, kb = _render(header, pieces, tail_rows, part=_PART_RESERVE, nav_rows=_reserve_nav())
    return _within_limits(text, kb, text_limit, button_limit)


def _fit_lone_piece(header, piece: GroupPiece, tail_rows, text_limit: int, button_limit: int) -> GroupPiece:
    """Кусок с лишними кнопками остаётся целиком. Длинную строку показываем короче, кнопки те же."""
    if _trial_fits(header, [piece], tail_rows, text_limit, button_limit):
        return piece
    text, kb = _render(header, [piece], tail_rows, part=_PART_RESERVE, nav_rows=_reserve_nav())
    code_points, utf16_units = _text_units(text)
    if _button_count(kb) > button_limit and code_points <= text_limit and utf16_units <= text_limit:
        return piece
    if not piece.lines:
        return piece
    index = max(range(len(piece.lines)), key=lambda item: visible_text_length(piece.lines[item]))
    full = max(visible_text_length(piece.lines[index]), visible_utf16_length(piece.lines[index]))
    short = list(piece.lines)
    short[index] = clip_visible_html(piece.lines[index], 1)
    best = GroupPiece(short, piece.rows, piece.pile)
    low, high = 1, full
    while low <= high:
        mid = (low + high) // 2
        lines = list(piece.lines)
        lines[index] = clip_visible_html(piece.lines[index], mid)
        trial = GroupPiece(lines, piece.rows, piece.pile)
        if _trial_fits(header, [trial], tail_rows, text_limit, button_limit):
            best = trial
            low = mid + 1
        else:
            high = mid - 1
    return best


def pack_group_pages(header, pieces, tail_rows, *, text_limit: int, button_limit: int) -> list[list[GroupPiece]]:
    """Собрать куски в страницы. Одиночная строка длиннее предела укорачивается, кнопки остаются."""
    if not pieces:
        return [[]]
    pages: list[list[GroupPiece]] = []
    current: list[GroupPiece] = []

    def take(piece: GroupPiece) -> GroupPiece:
        if _trial_fits(header, [piece], tail_rows, text_limit, button_limit):
            return piece
        return _fit_lone_piece(header, piece, tail_rows, text_limit, button_limit)

    for piece in pieces:
        if not current:
            current = [take(piece)]
            continue
        if _trial_fits(header, [*current, piece], tail_rows, text_limit, button_limit):
            current.append(piece)
            continue
        pages.append(current)
        current = [take(piece)]
    if current:
        pages.append(current)
    return pages


def _nav_rows(token: str, page: int, total: int, rare: bool) -> list[list[InlineKeyboardButton]]:
    if total <= 1:
        return []
    row = []
    if page > 0:
        row.append(InlineKeyboardButton(
            text=_NAV_PREV, callback_data=group_page_callback(token, page - 1, rare),
        ))
    if page + 1 < total:
        row.append(InlineKeyboardButton(
            text=_NAV_NEXT, callback_data=group_page_callback(token, page + 1, rare),
        ))
    return [row] if row else []


async def _collect(token: str, admin_id: int | None, *, rare_only: bool):
    st = _settings()
    header_code, per_city_ctx = await _header(admin_id)
    city_module_on = await cities_module_on()
    uni_hidden = await st.uni_controls_hidden_by_v2()
    raw_keys = list(st._settings_group_keys(token))
    all_keys = [key for key in raw_keys if not (uni_hidden and key == st.UNI_LIST_KEY)]
    group_label = st._settings_group_label(token)
    header: list[str] = []
    if per_city_ctx:
        header.append(f"🏙 {html_module.escape(clip_header_label(await city_label(header_code)))}")

    if rare_only:
        header += [f"⚙️ <b>Редкое → {html_module.escape(str(group_label))}</b>", ""]
        rare_keys = [key for key in all_keys if setting_rare(key)]
        pieces = []
        if not rare_keys:
            pieces.append(GroupPiece(["Редких настроек нет."], [], None))
        for key in rare_keys:
            pieces.append(GroupPiece(
                [await _flag_line(st, key, _label(st, key), header_code, per_city_ctx, city_module_on)],
                [_edit_row(st, key)],
                None,
            ))
        tail = [[InlineKeyboardButton(text="← К экрану фичи", callback_data=f"settings_group:{token}")]]
        return header, pieces, tail

    header += [f"⚙️ <b>Настройки → {html_module.escape(str(group_label))}</b>", ""]
    header += await _status(st, token, all_keys, header_code, per_city_ctx)
    header.append("")
    shown = [key for key in all_keys if not setting_rare(key)]
    switch = await _switch_button(st, token, header_code, per_city_ctx)
    pieces = []
    for pile in PILES:
        pile_keys = [key for key in shown if setting_pile(key) == pile]
        photo = pile == PILE_SERVICE and token == st.PHOTO_FILE_GROUP
        if not pile_keys and not photo:
            rows = [[switch]] if pile == PILE_WORK and switch is not None else []
            pieces.append(GroupPiece([EMPTY_PILE_TEXT], rows, pile))
        else:
            if pile == PILE_WORK and switch is not None:
                pieces.append(GroupPiece([], [[switch]], pile))
            for key in pile_keys:
                pieces.append(GroupPiece(
                    [await _flag_line(st, key, _label(st, key), header_code, per_city_ctx, city_module_on)],
                    [_edit_row(st, key)],
                    pile,
                ))
            if photo:
                pieces.append(GroupPiece(
                    await _photo_lines(st, header_code, per_city_ctx),
                    [[button] for button in _photo_buttons(st, {})],
                    pile,
                ))
    if token == "consent":
        extra = await st.consent_group_extra_lines()
        if extra:
            pieces.append(GroupPiece(list(extra), [], None))
    if token == "system":
        pieces.append(GroupPiece([await st._chat_status_line()], [], None))

    tail: list[list[InlineKeyboardButton]] = []
    if uni_hidden and st.UNI_LIST_KEY in raw_keys:
        tail.append([InlineKeyboardButton(text=st.UNI_V2_NOTE, callback_data="settings_group_noop")])
    if any(setting_rare(key) for key in all_keys):
        tail.append([InlineKeyboardButton(text="Редкое", callback_data=f"settings_group:{token}:rare")])
    if token == "game":
        tail.append([InlineKeyboardButton(
            text=await st.game_submit_notify_button_text(),
            callback_data="toggle_game_submit_notify",
        )])
        if admin_id is not None:
            from handlers.access.admin_caps import has_capability
            if await has_capability(admin_id, "moderate_amb"):
                from handlers.amb.admin_amb_section import selection_toggle_button
                tail.append([await selection_toggle_button()])
    if token == "amb":
        pieces.append(GroupPiece(
            [
                "🏅 Имена в рейтинге волны — тот же переключатель, что на экране "
                "«Баллы и приватность»: включение здесь меняет и тот экран.",
            ],
            [],
            None,
        ))
        tail.append([InlineKeyboardButton(
            text=await st._wave_rating_show_names_button_text(),
            callback_data="toggle_wave_rating_show_names",
        )])
    if token == "consent":
        tail += st.consent_group_extra_buttons()
    if token == "sheets":
        from handlers.sheets.admin_sheet_tabs import sheet_tabs_group_extra_buttons
        tail += sheet_tabs_group_extra_buttons()
    from handlers.settings.admin_sections import owner_back_button
    tail.append([await owner_back_button(f"settings_group:{token}")])
    return header, pieces, tail


def _page_containing(pages: list[list[GroupPiece]], focus_key: str | None) -> int | None:
    if not focus_key:
        return None
    targets = {f"settings_{kind}:{focus_key}" for kind in ("edit", "photo", "file")}
    for index, pieces in enumerate(pages):
        for piece in pieces:
            for row in piece.rows:
                for button in row:
                    if button.callback_data in targets:
                        return index
    return None


async def group_screen(
    token: str,
    admin_id: int | None,
    *,
    rare_only: bool = False,
    page: int = 0,
    focus_key: str | None = None,
):
    if focus_key and focus_key in _settings()._settings_group_keys(token) and setting_rare(focus_key):
        rare_only = True
    header, pieces, tail = await _collect(token, admin_id, rare_only=rare_only)
    text, kb = _render(header, pieces, tail, part=None, nav_rows=[])
    kb = _fit_keyboard(kb)
    if _within_limits(text, kb, TG_TEXT_LIMIT, TG_BUTTON_LIMIT) or not pieces:
        return text, kb
    pages = pack_group_pages(
        header, pieces, tail, text_limit=TG_TEXT_LIMIT, button_limit=TG_BUTTON_LIMIT,
    )
    found = _page_containing(pages, focus_key)
    if found is not None:
        page = found
    page = min(max(page, 0), len(pages) - 1)
    part = f"Часть {page + 1} из {len(pages)}" if len(pages) > 1 else None
    nav = _nav_rows(token, page, len(pages), rare_only)
    text, kb = _render(header, pages[page], tail, part=part, nav_rows=nav)
    return text, _fit_keyboard(kb)


async def render_group_text(
    token: str,
    admin_id: int | None,
    *,
    rare_only: bool = False,
    page: int = 0,
    focus_key: str | None = None,
) -> str:
    text, _kb = await group_screen(
        token, admin_id, rare_only=rare_only, page=page, focus_key=focus_key,
    )
    return text


async def _switch_button(st, token: str, header_code, per_city_ctx):
    callback = _SWITCH_BUTTON.get(token)
    switch = FEATURE_SWITCH.get(token)
    if not callback or not switch:
        return None
    raw, _own = await _stored(switch, header_code, per_city_ctx)
    phrase = switch_phrase(switch, raw)
    label = (SETTINGS_SCHEMA.get(switch) or {}).get("label") or "Включено"
    return InlineKeyboardButton(text=f"{label}: {phrase}", callback_data=callback)


async def build_group_keyboard(
    token: str,
    admin_id: int | None,
    *,
    rare_only: bool = False,
    page: int = 0,
    focus_key: str | None = None,
):
    _text, kb = await group_screen(
        token, admin_id, rare_only=rare_only, page=page, focus_key=focus_key,
    )
    return kb
