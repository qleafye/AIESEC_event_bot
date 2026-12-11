"""RU/EN body of one broadcast draft.

The event setting picks the base language of a new draft. The author can switch
that draft, prepare a translation, type one, or send the original to everyone.
One recipient gets one body: the translation only when their language is the
other language. Module off, ask, and anything else keep the original.
"""
from aiogram.types import InlineKeyboardButton

from domain.settings.schema import get_setting_typed
from services.scheduler import apply_important_prefix


def other_lang(base: str) -> str:
    return "en" if (base or "ru") == "ru" else "ru"


async def event_base_lang() -> str:
    raw = await get_setting_typed("broadcast_base_lang")
    return raw if raw in ("ru", "en") else "ru"


def lang_button_label(data: dict, scheduled: bool = False) -> str:
    base = (data.get("bc_base_lang") or "ru").upper()
    if base not in ("RU", "EN"):
        base = "RU"
    if scheduled:
        approved = bool(data.get("sched_lang_approved") and data.get("sched_text_alt"))
        alt = (data.get("sched_alt_lang") or "").upper()
    else:
        approved = bool(data.get("bc_lang_approved") and (data.get("bc_alt_html") or _album_has_alt(data)))
        alt = (data.get("bc_alt_lang") or "").upper()
    if approved and alt:
        return f"🌐 {alt} готов"
    return f"🌐 Язык: {base}"


def _album_has_alt(data: dict) -> bool:
    album = data.get("bc_album") or []
    return any(isinstance(item, dict) and item.get("caption_alt") for item in album)


async def lang_button_rows(state, callback_data: str = "bc_lang"):
    data = await state.get_data()
    label = lang_button_label(data, scheduled=callback_data == "sched_lang")
    return [[InlineKeyboardButton(text=label, callback_data=callback_data)]]


def sched_lang_kwargs(data: dict) -> dict:
    approved = bool(data.get("sched_lang_approved"))
    return {
        "text_alt": data.get("sched_text_alt") if approved else None,
        "base_lang": data.get("bc_base_lang") or None,
        "alt_lang": data.get("sched_alt_lang") if approved else None,
    }


def approved_alt(data: dict) -> tuple[str | None, str | None, str]:
    """(alt html or None, alt lang or None, base lang). No alt means one original body."""
    base = data.get("bc_base_lang") or "ru"
    if not data.get("bc_lang_approved"):
        return None, None, base
    html = data.get("bc_alt_html") or None
    lang = data.get("bc_alt_lang") or None
    if not html and _album_has_alt(data):
        for item in data.get("bc_album") or []:
            if isinstance(item, dict) and item.get("caption_alt"):
                html = item.get("caption_alt")
                break
    if not html or not lang:
        return None, None, base
    return html, lang, base


def _body_lang(langs, chat_id: int) -> str | None:
    """ru/en only when the language module is on and the person chose one of those.

    Module off resolves to ru for every chat. That must not swap in a translation.
    ask and any other code keep the original.
    """
    if langs is None or not getattr(langs, "_module_on", False):
        return None
    lang, _tr = langs.context(int(chat_id))
    if lang in ("ru", "en"):
        return lang
    return None


def chosen_text(langs, chat_id, original, alt, alt_lang):
    lang = _body_lang(langs, chat_id)
    if alt and alt_lang and lang == alt_lang:
        return alt
    return original


def copy_caption(langs, chat_id, original, alt, alt_lang, important: bool, prefix: str):
    """None keeps the copied message's own caption. An alt or the important mark replaces it."""
    lang = _body_lang(langs, chat_id)
    use_alt = bool(alt and alt_lang and lang == alt_lang)
    if not use_alt and not important:
        return None
    body = alt if use_alt else original
    return apply_important_prefix(body, important, prefix)


def album_for(album, langs, chat_id, alt_lang):
    if not album or not alt_lang or _body_lang(langs, chat_id) != alt_lang:
        return album
    out = []
    for item in album:
        if isinstance(item, dict) and item.get("caption_alt"):
            out.append({**item, "caption": item["caption_alt"]})
        else:
            out.append(item)
    return out


async def prepare_translation(text: str | None, base: str) -> str:
    """RU to EN through the existing driver and glossary. EN base is not auto-translated."""
    if (base or "ru") != "ru":
        return ""
    if not text or not str(text).strip():
        return ""
    from services.i18n.i18n_engine import get_driver
    from services.i18n.i18n_glossary import (
        apply, join_soft_wraps, protect, split_leading_symbols, split_trailing_symbols,
    )

    # Tags and placeholders first. A leading "<b>" is not an emoji prefix: peeling
    # it before protect splits the tag and the glossary cannot put it back.
    joined = join_soft_wraps(text)
    protected, mapping = protect(joined)
    prefix, rest = split_leading_symbols(protected)
    core, suffix = split_trailing_symbols(rest)
    driver = await get_driver()
    batch = driver.translate_batch([core])
    translated = batch[0] if batch else ""
    if not translated:
        return ""
    whole = f"{prefix}{translated}{suffix}"
    if not mapping:
        return whole
    restored = apply(protected, whole, mapping)
    return restored or ""
