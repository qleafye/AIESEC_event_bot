"""Хвост делегата, который переживал purge_user: журнал «+N», напоминания, необработанный outbox."""
from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import aiosqlite

from config import config
from database import db as bot_db


def _run(coro):
    return asyncio.run(coro)


def test_purge_user_drops_award_remind_and_pending_outbox_for_that_person_only(tmp_path):
    path = str(tmp_path / "forum.db")
    config.DB_PATH = path
    _run(bot_db.init_db())

    async def scenario():
        async with aiosqlite.connect(path) as conn:
            await conn.executemany(
                "INSERT INTO chat_coin_awards "
                "(chat_id, message_id, user_id, amount, awarded_by, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (1, 10, 20, 5, 99, "2026-11-09 12:00:00"),
                    (1, 11, 21, 3, 20, "2026-11-09 12:00:00"),
                ],
            )
            await conn.executemany(
                "INSERT INTO session_remind_sends (telegram_id, kind, ref, sent_at) "
                "VALUES (?, ?, ?, ?)",
                [
                    (20, "remind", "1", "2026-11-09 12:00:00"),
                    (21, "morning", "msk:2026-11-09", "2026-11-09 12:00:00"),
                ],
            )
            await conn.executemany(
                "INSERT INTO miniapp_outbox (kind, payload, created_at, processed_at) "
                "VALUES (?, ?, ?, ?)",
                [
                    ("submit", json.dumps({"user_id": 20}), "2026-11-09 12:00:00", None),
                    ("submit", json.dumps({"telegram_id": 21}), "2026-11-09 12:00:00", None),
                    (
                        "submit",
                        json.dumps({"user_id": 20}),
                        "2026-11-09 12:00:00",
                        "2026-11-09 12:05:00",
                    ),
                ],
            )
            await conn.executemany(
                "INSERT INTO reserve_invites (telegram_id, day, city, invited_by, invited_at) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (20, "2026-11-09", "msk", 99, "2026-11-09 12:00:00"),
                    (21, "2026-11-09", "msk", 99, "2026-11-09 12:00:00"),
                ],
            )
            await conn.executemany(
                "INSERT INTO training_scan_log "
                "(telegram_id, day, scanned_at, city, by_staff_id) VALUES (?, ?, ?, ?, ?)",
                [
                    (20, "2026-11-09", "2026-11-09 12:00:00", "msk", 99),
                    (21, "2026-11-09", "2026-11-09 12:00:00", "msk", 99),
                ],
            )
            await conn.commit()

        before = await bot_db.count_user_footprint(20)
        assert before["coins"] == 1
        assert before["queue"] == 2
        assert before["checkin"] == 2
        removed = await bot_db.purge_user(20)
        assert removed["coins"] == 1
        assert removed["queue"] == 2
        assert removed["checkin"] == 2

        async with aiosqlite.connect(path) as conn:
            async with conn.execute(
                "SELECT user_id, awarded_by FROM chat_coin_awards ORDER BY user_id"
            ) as cursor:
                awards = await cursor.fetchall()
            async with conn.execute(
                "SELECT telegram_id FROM session_remind_sends ORDER BY telegram_id"
            ) as cursor:
                reminds = [row[0] for row in await cursor.fetchall()]
            async with conn.execute(
                "SELECT payload, processed_at FROM miniapp_outbox ORDER BY id"
            ) as cursor:
                outbox = [(json.loads(row[0]), row[1]) for row in await cursor.fetchall()]

            async with conn.execute(
                "SELECT telegram_id FROM reserve_invites ORDER BY telegram_id"
            ) as cursor:
                invites = [row[0] for row in await cursor.fetchall()]
            async with conn.execute(
                "SELECT telegram_id FROM training_scan_log ORDER BY telegram_id"
            ) as cursor:
                scans = [row[0] for row in await cursor.fetchall()]

        assert awards == [(21, 20)]
        assert reminds == [21]
        assert invites == [21]
        assert scans == [21]
        assert outbox == [
            ({"telegram_id": 21}, None),
            ({"user_id": 20}, "2026-11-09 12:05:00"),
        ]
        kept = await bot_db.count_user_footprint(21)
        assert kept["coins"] == 1
        assert kept["queue"] == 2
        assert kept["checkin"] == 2
        gone = await bot_db.count_user_footprint(20)
        assert gone["coins"] == 0
        assert gone["queue"] == 0
        assert gone["checkin"] == 0

    _run(scenario())


def test_purge_miniapp_outbox_strips_one_mass_recipient_and_keeps_the_tail(tmp_path):
    path = str(tmp_path / "forum.db")
    config.DB_PATH = path
    _run(bot_db.init_db())

    async def scenario():
        created = "2026-12-03 14:15:00"
        async with aiosqlite.connect(path) as conn:
            await conn.executemany(
                "INSERT INTO miniapp_outbox (kind, payload, created_at, processed_at) "
                "VALUES (?, ?, ?, ?)",
                [
                    (
                        "application_mass_approved",
                        json.dumps(
                            {"ids": [101002, 101001, 101003], "source": "desk"},
                            ensure_ascii=False,
                        ),
                        created,
                        None,
                    ),
                    (
                        "submit",
                        json.dumps({"telegram_id": 101002}),
                        created,
                        None,
                    ),
                ],
            )
            await conn.commit()

        preview = await bot_db.count_user_footprint(101001)
        assert preview["queue"] == 1
        removed = await bot_db.purge_miniapp_outbox_for_user(101001)
        assert removed == preview["queue"]
        again = await bot_db.purge_miniapp_outbox_for_user(101001)
        assert again == 0
        assert (await bot_db.count_user_footprint(101001))["queue"] == 0

        async with aiosqlite.connect(path) as conn:
            async with conn.execute(
                "SELECT kind, payload, processed_at FROM miniapp_outbox ORDER BY id"
            ) as cursor:
                rows = [(row[0], json.loads(row[1]), row[2]) for row in await cursor.fetchall()]
        assert rows == [
            (
                "application_mass_approved",
                {"ids": [101002, 101003], "source": "desk"},
                None,
            ),
            ("submit", {"telegram_id": 101002}, None),
        ]
        assert (await bot_db.count_user_footprint(101002))["queue"] == 2

    _run(scenario())


def test_purge_user_drops_empty_mass_batch_and_leaves_untouched_outbox(tmp_path):
    path = str(tmp_path / "forum.db")
    config.DB_PATH = path
    _run(bot_db.init_db())

    async def scenario():
        created = "2026-12-03 14:15:00"
        processed = "2026-12-03 14:16:00"
        foreign_ids = json.dumps({"ids": [101001, 101009]})
        broken = "{not-json"
        async with aiosqlite.connect(path) as conn:
            await conn.executemany(
                "INSERT INTO miniapp_outbox (kind, payload, created_at, processed_at) "
                "VALUES (?, ?, ?, ?)",
                [
                    (
                        "application_mass_approved",
                        json.dumps({"ids": [101001]}),
                        created,
                        None,
                    ),
                    (
                        "application_mass_approved",
                        json.dumps({"ids": [101001, 101003]}),
                        created,
                        processed,
                    ),
                    ("application_mass_approved", broken, created, None),
                    ("application_mass_approved", "", created, None),
                    ("application_mass_approved", json.dumps({"ids": "101001"}), created, None),
                    ("application_decided", foreign_ids, created, None),
                    ("submit", json.dumps({"telegram_id": 101009}), created, None),
                ],
            )
            await conn.commit()

        preview = await bot_db.count_user_footprint(101001)
        assert preview["queue"] == 1
        removed = await bot_db.purge_user(101001)
        assert removed["queue"] == preview["queue"]
        assert (await bot_db.purge_user(101001))["queue"] == 0
        assert (await bot_db.count_user_footprint(101001))["queue"] == 0

        async with aiosqlite.connect(path) as conn:
            async with conn.execute(
                "SELECT kind, payload, processed_at FROM miniapp_outbox ORDER BY id"
            ) as cursor:
                rows = [(row[0], row[1], row[2]) for row in await cursor.fetchall()]
        assert rows == [
            ("application_mass_approved", json.dumps({"ids": [101001, 101003]}), processed),
            ("application_mass_approved", broken, None),
            ("application_mass_approved", "", None),
            ("application_mass_approved", json.dumps({"ids": "101001"}), None),
            ("application_decided", foreign_ids, None),
            ("submit", json.dumps({"telegram_id": 101009}), None),
        ]

    _run(scenario())


def test_parallel_purge_miniapp_outbox_does_not_lose_the_second_recipient(tmp_path):
    path = str(tmp_path / "forum.db")
    config.DB_PATH = path
    _run(bot_db.init_db())

    async def scenario():
        async with aiosqlite.connect(path) as conn:
            await conn.execute(
                "INSERT INTO miniapp_outbox (kind, payload, created_at) VALUES (?, ?, ?)",
                (
                    "application_mass_approved",
                    json.dumps({"ids": [101003, 101004, 101005]}),
                    "2026-12-03 14:15:00",
                ),
            )
            await conn.commit()

        original = bot_db._unprocessed_outbox_ids_for_user
        first_read = asyncio.Event()
        release = asyncio.Event()

        async def read_then_wait(con, uid):
            plan = await original(con, uid)
            if uid == 101003:
                first_read.set()
                await release.wait()
            return plan

        with patch.object(bot_db, "_unprocessed_outbox_ids_for_user", read_then_wait):
            first = asyncio.create_task(bot_db.purge_miniapp_outbox_for_user(101003))
            await asyncio.wait_for(first_read.wait(), 5)
            second = asyncio.create_task(bot_db.purge_miniapp_outbox_for_user(101004))
            done, _pending = await asyncio.wait([second], timeout=0.4)
            assert second not in done
            release.set()
            assert await asyncio.gather(first, second) == [1, 1]

        async with aiosqlite.connect(path) as conn:
            async with conn.execute("SELECT payload FROM miniapp_outbox") as cursor:
                payload = json.loads((await cursor.fetchone())[0])
        assert payload["ids"] == [101005]

    _run(scenario())
