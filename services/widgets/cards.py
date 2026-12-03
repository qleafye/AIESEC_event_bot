"""Состояние карточки виджета. Личность человека сюда не пишется: её берём из апдейта."""
from __future__ import annotations

import json

import aiosqlite

from database.db import _connect

_DDL = (
    "CREATE TABLE IF NOT EXISTS widget_cards ("
    "chat_id INTEGER NOT NULL, "
    "message_id INTEGER NOT NULL, "
    "state_json TEXT NOT NULL, "
    "PRIMARY KEY (chat_id, message_id))"
)


async def ensure_widget_cards(conn: aiosqlite.Connection | None = None) -> None:
    if conn is not None:
        await conn.execute(_DDL)
        return
    async with _connect() as db:
        await db.execute(_DDL)
        await db.commit()


def initial_state() -> str:
    return '{"n":0}'


def public_state(n: int) -> str:
    text = json.dumps({"n": n}, separators=(",", ":"))
    if len(text.encode("utf-8")) > 1024:
        raise ValueError("Состояние карточки длиннее 1024 байт.")
    return text


async def create_card(chat_id: int, message_id: int) -> None:
    await ensure_widget_cards()
    async with _connect() as db:
        await db.execute(
            "INSERT OR REPLACE INTO widget_cards (chat_id, message_id, state_json) "
            "VALUES (?, ?, ?)",
            (chat_id, message_id, initial_state()),
        )
        await db.commit()


async def read_state(chat_id: int, message_id: int) -> dict | None:
    await ensure_widget_cards()
    async with _connect() as db:
        async with db.execute(
            "SELECT state_json FROM widget_cards WHERE chat_id = ? AND message_id = ?",
            (chat_id, message_id),
        ) as cursor:
            row = await cursor.fetchone()
    if row is None:
        return None
    try:
        state = json.loads(row[0])
    except json.JSONDecodeError:
        return {"n": 0}
    return state if isinstance(state, dict) else {"n": 0}


async def write_state(chat_id: int, message_id: int, state: dict) -> None:
    text = json.dumps(state, separators=(",", ":"))
    async with _connect() as db:
        await db.execute(
            "UPDATE widget_cards SET state_json = ? WHERE chat_id = ? AND message_id = ?",
            (text, chat_id, message_id),
        )
        await db.commit()
