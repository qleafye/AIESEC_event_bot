"""Фильтр «ответили да в анкете» на экране «🙋 Кандидаты и команда».

Определения вливаются в SETTINGS_SCHEMA одним блоком перед `amb_join_mode`.
Этот модуль реестр не импортирует.
"""

INTEREST_FILTER = "interested"
LABEL_KEY = "amb_interest_label"
VISIBLE_KEY = "amb_interest_visible"
DEFAULT_LABEL = "Ответили «Да» в анкете"

AMB_INTEREST_SCHEMA = {
    "amb_interest_label": {
        "type": "text",
        "group": "amb",
        "label": "🏷 Подпись фильтра «да» в анкете",
        "prompt": (
            "Как называется кнопка фильтра на экране «Кандидаты и команда»: люди, "
            "которые ответили «да» на вопрос об амбассадорстве в анкете.\n\n"
            "По умолчанию: Ответили «Да» в анкете"
        ),
        "default": DEFAULT_LABEL,
        "per_city": True,
        "pile": "work",
    },
    "amb_interest_visible": {
        "type": "enum",
        "group": "amb",
        "label": "👀 Фильтр «да» в анкете на списке амбассадоров",
        "options": ["on", "off"],
        "option_labels": {"on": "Показывать", "off": "Скрыть"},
        "prompt": (
            "Показывать ли на экране «Кандидаты и команда» фильтр людей, которые "
            "ответили «да» в анкете. На статусы амбассадоров не влияет.\n\n"
            "Включено по умолчанию."
        ),
        "default": "on",
        "per_city": True,
    },
}


def label_text(raw: str | None) -> str:
    text = (raw or "").strip()
    return text or DEFAULT_LABEL


def visible_on(raw: str | None) -> bool:
    return raw == "on"


def button_label(text: str, *, selected: bool) -> str:
    """Подпись кнопки укладывается в лимит Telegram (64 символа)."""
    prefix = "• " if selected else ""
    room = 64 - len(prefix)
    body = text if len(text) <= room else text[: room - 1].rstrip() + "…"
    return prefix + body
