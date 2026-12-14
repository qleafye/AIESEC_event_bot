"""Публичный адрес редакции согласия. Идентификатор файла остаётся на сервере."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import quote, urlsplit


def revision(file_id: str) -> str:
    return hashlib.sha256(file_id.encode()).hexdigest()[:20]


def public_url(base: str, key: str, file_id: str) -> str | None:
    base = base.strip().rstrip("/")
    if not base.startswith("https://") or not urlsplit(base).hostname:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,200}", file_id) or "/" in key:
        return None
    return f"{base}/app/consents/{quote(key, safe='')}.pdf?rev={revision(file_id)}"
