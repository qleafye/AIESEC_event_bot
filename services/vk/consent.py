"""Согласия ВК привязаны к отправителю, городу и показанной редакции документа."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from config import config
from database import db
from domain.cities import current_consent_version, get_setting_typed_for_city
from domain.regform.consent_pdf import consent_pdf_id, public_url
from domain.regform.engine import registration_consent_entries
from services.infra.timeutil import msk_now


@dataclass(frozen=True)
class Consent:
    city: str
    key: str
    version: str
    document_hash: str
    text: str
    button: str
    url: str | None


async def pending_consent(vk_id: int, city: str | None) -> Consent | None:
    if await get_setting_typed_for_city("consent_enabled", city) != "on":
        return None
    version = await current_consent_version(city)
    async with db._connect() as conn:
        rows = await conn.execute_fetchall(
            "SELECT document_hash FROM vk_consents WHERE vk_id=? AND event_city=? AND consent_version=?",
            (vk_id, city or "", version),
        )
    signed = {row[0] for row in rows}
    button = (await get_setting_typed_for_city("consent_button_text", city) or "").strip() or "Согласен(-на)"
    for label, key in await registration_consent_entries(city):
        file_id = await consent_pdf_id(key, city) or ""
        text = await db.get_setting(f"reg_prompt_consent_{key}") or label or key
        snapshot = json.dumps([city or "", key, version, text, file_id], ensure_ascii=False)
        digest = hashlib.sha256(snapshot.encode()).hexdigest()
        if digest not in signed:
            return Consent(city or "", key, version, digest, text, button,
                           public_url(config.DASHBOARD_PUBLIC_URL, key, file_id, city))
    return None


async def record_consent(vk_id: int, item: Consent, raw_button: str) -> None:
    async with db._connect() as conn:
        await conn.execute(
            """INSERT OR IGNORE INTO vk_consents
               (vk_id, event_city, consent_key, consent_version, document_hash, raw_button, accepted_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (vk_id, item.city, item.key, item.version, item.document_hash, raw_button,
             msk_now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        await conn.commit()
