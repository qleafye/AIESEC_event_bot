"""PDF согласия для города мероприятия и публичная ссылка на его редакцию."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import quote, urlsplit

from database.db import get_setting
from domain.cities import PER_CITY_SEP, cities_module_on, per_city_key


def storage_key(key: str, city: str | None = None) -> str | None:
    """Динамический ключ вне SETTINGS_SCHEMA. Код города не может быть частью имени согласия."""
    if not key or PER_CITY_SEP in key:
        return None
    base = f"consent_pdf_{key}"
    return per_city_key(base, city) if city is not None else base


async def local_pdf_id(key: str, city: str | None) -> str | None:
    local = storage_key(key, city) if city else None
    if local and await cities_module_on():
        return await get_setting(local) or None
    return None


async def attachment(key: str, city: str | None) -> tuple[str | None, str]:
    """Файл и кнопка из одного чтения. Старый общий документ не подтверждает городской."""
    local = await local_pdf_id(key, city)
    if local:
        return local, "@" + revision(f"{city}:{key}:{local}")
    base = storage_key(key)
    return (await get_setting(base) if base else None), key


async def consent_pdf_id(key: str, city: str | None = None) -> str | None:
    file_id, _ = await attachment(key, city)
    return file_id


def revision(file_id: str) -> str:
    return hashlib.sha256(file_id.encode()).hexdigest()[:20]


def public_url(base: str, key: str, file_id: str, city: str | None = None) -> str | None:
    base = base.strip().rstrip("/")
    if not base.startswith("https://") or not urlsplit(base).hostname:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,200}", file_id) or "/" in key:
        return None
    url = f"{base}/app/consents/{quote(key, safe='')}.pdf?rev={revision(file_id)}"
    return f"{url}&city={quote(city, safe='')}" if city else url
