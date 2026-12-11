"""Обзор чата делегатов и ссылки в уже существующие экраны бота.

Право settings открывает действия. Право stats открывает числа и страницу дашборда.
Живой Telegram отсюда не вызывается.
"""
from __future__ import annotations

from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request

from dashboard.access import viewer_scope
from dashboard.db import read_conn
from dashboard.queries import chat_bindings, chat_overview
from miniapp.deps import Principal, principal, read_setting

router = APIRouter()

_LABELS = (
    ("chatcity", "Чат города"),
    ("chatrating", "Рейтинг чата"),
    ("chatclean", "Служебные сообщения"),
    ("chatreconcile", "Сверить состав чата"),
)


def _public_http(raw: str | None) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return text.rstrip("/")
    return None


@router.get("/app/api/chat/home")
async def chat_home(request: Request, p: Principal = Depends(principal)) -> dict:
    cfg = request.app.state.cfg
    with read_conn(cfg.db_path) as conn:
        settings_on = read_setting(conn, "miniapp_section_settings") == "on"
        stats_on = read_setting(conn, "miniapp_section_stats") == "on"
        manage = "settings" in p.caps and settings_on
        overview_ok = "stats" in p.caps and stats_on
        if not manage and not overview_ok:
            if "settings" in p.caps or "stats" in p.caps:
                section = "settings" if "settings" in p.caps else "stats"
                raise HTTPException(403, {"reason": "section_off", "section": section})
            raise HTTPException(403, {"reason": "no_cap", "cap": "settings"})
        scope = viewer_scope(conn, p.telegram_id, cfg.admin_ids, None)
        bindings = chat_bindings(conn)
        chats = []
        if overview_ok:
            for chat in bindings:
                if scope.city is not None and chat["city"] != scope.city:
                    continue
                numbers = chat_overview(conn, scope, chat)
                title = chat["title"] or chat["label"]
                chats.append({
                    "label": chat["label"],
                    "title": title,
                    "approved": numbers["approved"],
                    "in_chat": numbers["in_chat"],
                    "not_in_chat": numbers["not_in_chat"],
                    "unknown_members": numbers["unknown_members"],
                    "summary": (
                        f"{title}: одобрено {numbers['approved']}, "
                        f"в чате {numbers['in_chat']}, не в чате {numbers['not_in_chat']}"
                    ),
                })
        bound = bool(bindings)
    actions = []
    if manage and cfg.bot_username:
        for token, label in _LABELS:
            if token == "chatreconcile" and not bound:
                continue
            actions.append({
                "token": token,
                "label": label,
                "url": f"https://t.me/{cfg.bot_username}?start={token}",
            })
    public = _public_http(cfg.public_url)
    overview_url = f"{public}/chat" if public and overview_ok else None
    return {
        "title": "Чат города" if (actions or chats or overview_url) else "",
        "overview_label": "Обзор чата" if overview_url else "",
        "actions": actions,
        "chats": chats,
        "overview_url": overview_url,
    }
