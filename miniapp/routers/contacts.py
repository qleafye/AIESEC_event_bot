"""Плитка делегата «📞 Контакты»: те же поля, что кнопка меню бота.

Раздел вычисляемый, без чекбокса в SECTIONS. Виден, когда у города делегата
`menu_contacts` включён. Ссылки — только http/https; имя без адреса остаётся текстом.
"""
from __future__ import annotations

import logging
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException

from database.db import get_user
from domain.cities import (
    cities_module_on,
    get_setting_for_city,
    get_setting_typed,
    get_setting_typed_for_city,
    normalize_city,
)
from domain.settings.ui_text_fields import ui_text
from keyboards.builders import _normalize_url
from miniapp.deps import Principal, delegate_gate
from services.i18n import i18n

router = APIRouter()
logger = logging.getLogger(__name__)

_RETRY = "Не удалось загрузить контакты. Обновите экран через минуту."


async def _delegate_city(p: Principal) -> str | None:
    if not await cities_module_on():
        return None
    user = await get_user(p.telegram_id)
    return normalize_city(user.get("event_city") if user else None)


def _http_url(raw: str | None) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    low = text.lower()
    if low.startswith(("javascript:", "data:", "vbscript:")):
        return None
    normalized = _normalize_url(text)
    if not normalized or normalized.lower().startswith("tg://"):
        return None
    try:
        parsed = urlparse(normalized)
    except ValueError:
        return None
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return normalized
    return None


def _person_href(raw: str | None) -> str | None:
    text = (raw or "").strip()
    low = text.lower()
    if text.startswith("@") or low.startswith(("http://", "https://", "tg://", "t.me/", "www.")):
        return _http_url(text)
    return None


async def contacts_section_visible(p: Principal) -> bool:
    """Кнопка «📞 Контакты» в меню бота включена для города делегата. Сбой чтения прячет раздел."""
    try:
        return await get_setting_typed_for_city("menu_contacts", await _delegate_city(p)) == "on"
    except Exception:
        logger.error("contacts_section_visible: сбой чтения, раздел скрыт", exc_info=True)
        return False


@router.get("/app/api/contacts")
async def contacts_screen(p: Principal = Depends(delegate_gate)) -> dict:
    try:
        city = await _delegate_city(p)
        visible = await get_setting_typed_for_city("menu_contacts", city) == "on"
    except Exception:
        logger.error("contacts_screen: сбой чтения города", exc_info=True)
        raise HTTPException(503, {"reason": "retry", "text": _RETRY})
    if not visible:
        raise HTTPException(403, {"reason": "section_off", "section": "contacts"})

    person = (await get_setting_for_city("contact_person", city) or "").strip()
    vk = (await get_setting_for_city("contact_vk", city) or "").strip()
    tg = (await get_setting_for_city("contact_tg", city) or "").strip()
    lang, tr_map = await i18n.context(p.telegram_id)
    lang = lang if lang in ("ru", "en") else "ru"

    def tr(text: str) -> str:
        return i18n.tr(text, lang, tr_map)

    empty_raw = await get_setting_typed("contacts_empty_text") or ""
    return {
        "empty_text": tr(str(empty_raw)),
        "person_label": tr(await ui_text("contacts_person_label_text", city)),
        "groups_label": tr(await ui_text("contacts_groups_label_text", city)),
        "person": person,
        "person_href": _person_href(person),
        "vk_text": vk,
        "vk_href": _http_url(vk),
        "tg_text": tg,
        "tg_href": _http_url(tg),
    }
