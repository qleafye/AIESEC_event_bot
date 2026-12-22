"""Display the payment module's Moscow clock on delegate surfaces."""

from services.i18n.i18n import tr


def deadline_for_display(value: str, lang: str, tr_map: dict[str, str]) -> str:
    if not value:
        return ""
    return f"{value} {tr('МСК', lang, tr_map)}"
