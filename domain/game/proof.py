"""Какая часть сдачи закрывает требуемый тип подтверждения задания.

Коды задания — `photo` / `pdf` / `text` / `link` (`GAME_PROOF_TYPES`).
Части сдачи — `photo` / `document` / `text` / `link` (`GAME_PART_KINDS`).

`pdf` на карточке — это PDF. Файл с mime или именем, из которых видно, что это не PDF,
к такому заданию не подходит. Документ без mime и без имени (старый `file_id`) по-прежнему
принимается: у него нечего сверить. Картинка, присланная как документ, закрывает требование
«фото», но остаётся документом — `file_id` документа нельзя отправить через `answer_photo`.
Пустой список типов значит «не важно»: подходит любая распознанная часть, в том числе
произвольный файл.
"""
from __future__ import annotations

import re

from database.db import parse_proof_types

_PROOF_KIND = {"photo": "photo", "pdf": "document", "text": "text", "link": "link"}
_IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff",
}


def text_part_kind(text: str) -> str:
    """Распознать адрес в начале сообщения, включая www без схемы."""
    return "link" if re.match(r"^(?:https?://|www\.)[^\s./?#]+", text.strip(), re.I) else "text"


def file_family(mime: str | None, filename: str | None) -> str | None:
    """`pdf`, `image`, `other` или `None`, если ни mime, ни имени нет."""
    mime_l = (mime or "").split(";", 1)[0].strip().lower()
    name = (filename or "").strip().lower()
    ext = ""
    if "." in name:
        ext = name[name.rfind("."):]
        if len(ext) > 8 or any(mark in ext for mark in "/\\"):
            ext = ""
    if mime_l == "application/pdf":
        return "pdf" if ext in ("", ".pdf") else "other"
    if mime_l.startswith("image/"):
        return "image"
    if mime_l not in ("", "application/octet-stream"):
        return "other"
    if ext == ".pdf":
        return "pdf"
    if ext in _IMAGE_EXTS:
        return "image"
    if mime_l or name:
        return "other"
    return None


def document_meta(document) -> tuple[str | None, str | None]:
    """mime и имя вложения Telegram. У фото-сообщения документа нет."""
    if document is None:
        return None, None
    return getattr(document, "mime_type", None), getattr(document, "file_name", None)


def part_matches_proof(
    proof_type: str | None, kind: str | None, *,
    mime: str | None = None, filename: str | None = None,
) -> bool:
    """True, если часть можно приложить к заданию с таким `proof_type`."""
    codes = parse_proof_types(proof_type)
    if not codes:
        return True
    family = file_family(mime, filename) if kind == "document" else None
    for code in codes:
        expected = _PROOF_KIND[code]
        if code == "pdf":
            if kind == "document" and family in (None, "pdf"):
                return True
            continue
        if kind == expected:
            return True
        if code == "photo" and kind == "document" and family == "image":
            return True
    return False


def clean_reason(raw) -> str:
    """Текст причины отказа. None и пробелы — пустая строка, не слово «None»."""
    if raw is None:
        return ""
    return str(raw).strip()
