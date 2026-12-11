"""Короткий устойчивый токен вместо полного Telegram id в операционных логах.

Полный числовой id в логе — это сам идентификатор человека. Последние цифры вместе с
обратимой функцией их восстанавливают, поэтому токен — усечённый sha256, без хвоста id.
Один и тот же id всегда даёт один и тот же токен: по логам видно, что это один человек,
а сам id из токена не собирается.
"""
from __future__ import annotations

import hashlib
import re


def mask_telegram_id(value) -> str:
    """«tg·» и 8 hex-символов sha256. Нечисловое значение — «tg·?»."""
    try:
        number = abs(int(value))
    except (TypeError, ValueError):
        return "tg·?"
    digest = hashlib.sha256(str(number).encode("ascii")).hexdigest()[:8]
    return f"tg·{digest}"


def mask_telegram_id_in_text(text, *ids) -> str:
    """Заменяет точные десятичные id в тексте (например, в str(exception)). Соседние цифры не трогает."""
    out = "" if text is None else str(text)
    for raw in ids:
        try:
            number = str(abs(int(raw)))
        except (TypeError, ValueError):
            continue
        if not number:
            continue
        out = re.sub(
            rf"(?<!\d){re.escape(number)}(?!\d)",
            mask_telegram_id(number),
            out,
        )
    return out
