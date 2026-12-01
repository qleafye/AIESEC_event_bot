"""Новый форум собирается на пустой базе и не забирает чужое событие."""
from __future__ import annotations

import asyncio

from config import config
from database import db
from domain.settings.instance_preset import (
    NEUTRAL_PROMPTS,
    apply_new_forum_instance,
    forum_preset_writes,
    preview_new_forum,
    render_preview,
)
from tests._dbtpl import fast_init_db

OLD_MARKERS = (
    "@old_person",
    "https://vk.com/old_event",
    "https://t.me/old_event",
    "AgAC_old_file",
    "sheet-old-id",
    "Старый Делегат",
    "старое задание",
    "old-delivery-job",
)


def _use(tmp_path, name: str) -> str:
    path = str(tmp_path / name)
    config.DB_PATH = path
    return path


def _run(coro):
    return asyncio.run(coro)


async def _settings() -> dict[str, str]:
    async with db._connect() as conn:
        cursor = await conn.execute("SELECT key, value FROM bot_settings")
        rows = await cursor.fetchall()
    return {row[0]: row[1] for row in rows}


async def _plant_old_event() -> None:
    await db.add_user({
        "telegram_id": 910001,
        "full_name": "Старый Делегат",
        "registration_date": "2026-10-03 10:00:00",
        "season": "YL26",
    })
    await db.add_staff(910301, "reg_manager", added_by=910301)
    await db.set_staff_city(910301, "msk")
    await db.set_setting("contact_person", "@old_person")
    await db.set_setting("contact_vk", "https://vk.com/old_event")
    await db.set_setting("contact_tg", "https://t.me/old_event")
    await db.set_setting("contact_person__city__spb", "@old_person")
    await db.set_setting("start_photo_file_id", "AgAC_old_file")
    await db.set_setting("google_sheet_id", "sheet-old-id")
    async with db._connect() as conn:
        await conn.execute(
            "INSERT INTO coins (user_id, delta, source, reason, changed_by, timestamp) "
            "VALUES (910001, 15, 'manual', 'старое задание', 910301, '2026-10-03 10:00:00')"
        )
        await conn.execute(
            "INSERT INTO game_tasks (text, category, coins, proof_type, deadline_at, created_by, created_at) "
            "VALUES ('старое задание', 'Easy', 15, 'photo', '2026-10-03 18:00:00', 910301, '2026-10-01 10:00:00')"
        )
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS apscheduler_jobs (id TEXT PRIMARY KEY, job_state BLOB)"
        )
        await conn.execute(
            "INSERT INTO apscheduler_jobs (id, job_state) VALUES ('old-delivery-job', X'00')"
        )
        await conn.commit()


def test_preview_lists_every_carried_field_and_keeps_contacts_empty():
    lines = preview_new_forum(event_date="12.03.2027", event_place="")
    carried = [line for line in lines if line["how"] == "пресет"]
    assert [line["key"] for line in carried if line["key"] in dict(forum_preset_writes())] == [
        key for key, _value in forum_preset_writes()
    ]
    assert dict(forum_preset_writes())["event_type"] == "forum"
    assert dict(forum_preset_writes())["payment_enabled"] == "off"
    by_key = {line["key"]: line for line in lines if line["key"]}
    assert by_key["event_date"]["value"] == "12.03.2027"
    assert by_key["event_date"]["how"] == "заново"
    assert by_key["event_place_name"]["value"] == ""
    for key in ("contact_person", "contact_vk", "contact_tg"):
        assert by_key[key]["value"] == ""
        assert by_key[key]["how"] == "не переносим"
    labels = {line["label"] for line in lines}
    assert "Люди" in labels and "Роли и доступы" in labels and "Примеры заданий" in labels
    page = render_preview(lines)
    assert "12.03.2027" in page
    assert "пусто" in page
    for marker in OLD_MARKERS:
        assert marker not in page
    for text in NEUTRAL_PROMPTS.values():
        assert "http" not in text and "@" not in text


def test_old_event_is_refused_and_new_copy_stays_clean(tmp_path):
    old_path = _use(tmp_path, "old-event.db")
    fast_init_db()
    _run(_plant_old_event())

    try:
        _run(apply_new_forum_instance(event_date="12.03.2027", event_place=""))
    except RuntimeError as exc:
        assert "пустой базы" in str(exc)
    else:
        raise AssertionError("пресет записался в событие, где уже есть люди")

    assert _run(db.get_user(910001))["full_name"] == "Старый Делегат"

    _use(tmp_path, "new-forum.db")
    _run(db.init_db())
    first = _run(apply_new_forum_instance(event_date="12.03.2027", event_place=""))
    snap = _run(_settings())
    second = _run(apply_new_forum_instance(event_date="12.03.2027", event_place=""))
    assert [line["key"] for line in first] == [line["key"] for line in second]
    assert snap == _run(_settings())

    assert snap["event_type"] == "forum"
    assert snap["payment_enabled"] == "off"
    assert snap["event_date"] == "12.03.2027"
    assert snap["event_place_name"] == ""
    assert snap["contact_person"] == ""
    assert snap["contact_vk"] == ""
    assert snap["contact_tg"] == ""
    for key, value in NEUTRAL_PROMPTS.items():
        assert snap[key] == value
    blob = "\n".join(snap.values())
    for marker in OLD_MARKERS:
        assert marker not in blob

    async def counts():
        async with db._connect() as conn:
            found = {}
            for table in ("users", "staff", "coins", "game_tasks"):
                cursor = await conn.execute(f"SELECT COUNT(*) FROM {table}")
                found[table] = (await cursor.fetchone())[0]
            cursor = await conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='apscheduler_jobs'"
            )
            found["jobs"] = await cursor.fetchone()
        return found

    assert _run(counts()) == {"users": 0, "staff": 0, "coins": 0, "game_tasks": 0, "jobs": None}

    config.DB_PATH = old_path
    assert _run(db.get_user(910001))["full_name"] == "Старый Делегат"
    assert _run(db.get_setting("contact_vk")) == "https://vk.com/old_event"
