"""Кнопка публичного Telegram-канала сразу после новой заявки.

Тумблер, подпись и ссылка — городские настройки (`reg_channel_*`). По умолчанию
кнопки нет. Ссылка принимается и показывается только как публичный адрес канала
`https://t.me/<имя>`. Приглашения, чужие сайты и битые значения не рисуются.
"""
from __future__ import annotations

import re

ENABLED_KEY = "reg_channel_enabled"
LABEL_KEY = "reg_channel_label"
URL_KEY = "reg_channel_url"
DEFAULT_LABEL = "Наш канал"
BUTTON_LABEL_LIMIT = 64

_CLEAR = frozenset({"нет", "без ссылки"})
_RESERVED = frozenset({
    "joinchat", "share", "iv", "proxy", "socks", "login", "invoice",
    "addstickers", "addemoji", "boost", "confirmphone", "setlanguage",
})
_URL_RE = re.compile(
    r"^(?:https?://)?(?:t\.me|telegram\.me)/(?:s/)?([A-Za-z][A-Za-z0-9_]{4,31})/?$",
    re.IGNORECASE | re.ASCII,
)
_AT_RE = re.compile(r"^@([A-Za-z][A-Za-z0-9_]{4,31})$")


def public_channel_url(value: str) -> str | None:
    """Публичный канал -> `https://t.me/<имя>`; пусто и «нет» -> `""`; иначе None.

    Имя — 5–32 символа, с буквы. Приглашение `t.me/+…`, пост канала и чужой сайт
    не проходят. `t.me/s/<имя>` — та же публичная страница, хранится без `/s/`.
    """
    stripped = (value or "").strip()
    if not stripped or stripped.lower() in _CLEAR:
        return ""
    match = _URL_RE.fullmatch(stripped) or _AT_RE.fullmatch(stripped)
    if not match:
        return None
    name = match.group(1)
    if name.lower() in _RESERVED:
        return None
    return f"https://t.me/{name}"


def normalize_channel_label(value: str) -> tuple[str | None, str | None]:
    """Подпись кнопки. Пустая строка законна (на экране будет подпись по умолчанию)."""
    text = (value or "").strip()
    if len(text) > BUTTON_LABEL_LIMIT:
        return None, (
            "Подпись кнопки — не длиннее 64 символов.\n\n"
            "Пришлите короче или «-», чтобы вернуть подпись по умолчанию."
        )
    return text, None


def _pack(label: str, url: str) -> dict:
    shown = label[:BUTTON_LABEL_LIMIT]
    return {
        "label": shown,
        "url": url,
        "visible": f"{shown}\n{url}",
        "reply_markup": {"inline_keyboard": [[{"text": shown, "url": url}]]},
    }


async def channel_cta(city: str | None) -> dict | None:
    """Кнопка города или None: выключено, пусто или ссылка не публичный канал.

    Даже уже записанное в базу значение проверяется ещё раз — в чат и на экран
    не попадает адрес, который не прошёл бы ввод менеджера.
    """
    from domain.cities import get_setting_typed_for_city

    if await get_setting_typed_for_city(ENABLED_KEY, city) != "on":
        return None
    url = public_channel_url(str(await get_setting_typed_for_city(URL_KEY, city) or ""))
    if not url:
        return None
    raw_label = await get_setting_typed_for_city(LABEL_KEY, city)
    label = (str(raw_label).strip() if raw_label else "") or DEFAULT_LABEL
    return _pack(label, url)
