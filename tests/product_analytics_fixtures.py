"""Общие фикстуры фазы 66: часы, роли, город, схема и выключенные внешние отправки.

Их импортируют тесты 66-01 и следующие планы. Здесь нет сети, секретов и боевых баз.
Ожидаемые числа метрик живут в тестах, не в этих данных.
"""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo("Europe/Moscow")
AS_OF = date(2026, 1, 10)
PERIOD_START = date(2026, 1, 1)
PERIOD_END = date(2026, 1, 10)
AS_OF_AT = datetime(2026, 1, 10, 23, 59, 59, tzinfo=MOSCOW)
CITY = "spb"
OTHER_CITY = "msk"
SEASON = "yl26"
OTHER_SEASON = "yl25"
EVENT_CODE = "youlead"
ROLE_PARTICIPANT = "participant"
ROLE_ORGANIZER = "organizer"
# Не секрет продукта: ключ только для тестов. Боевой ключ приходит из окружения.
TEST_HMAC_KEY = b"phase66-test-hmac-key"
UI_VERSION = "test-ui"
RETENTION_NOW = datetime(2026, 4, 1, 0, 0, 0, tzinfo=MOSCOW)


@dataclass(frozen=True)
class FrozenClock:
    moment: datetime = AS_OF_AT

    def now(self) -> datetime:
        return self.moment


@dataclass(frozen=True)
class ExternalSends:
    """Заглушка Telegram, Sheets и VK. Живой клиент сюда подставлять нельзя."""

    telegram: None = None
    sheets: None = None
    vk: None = None


def disabled_external_sends() -> ExternalSends:
    return ExternalSends()


def _person(person: str, events: list[dict], **extra) -> dict:
    row = {
        "person": person,
        "role": ROLE_PARTICIPANT,
        "city": CITY,
        "season": SEASON,
        "ui_version": UI_VERSION,
        "events": events,
    }
    row.update(extra)
    return row


def metrics_sample() -> list[dict]:
    """Пять человек из 66-METRICS.md плюс шум, который не должен менять базу B."""
    return [
        _person("A", [{"kind": "chat", "on": date(2026, 1, 1), "visit_id": "a-chat"}]),
        _person("B", [{"kind": "open", "on": date(2026, 1, 1), "visit_id": "b1"}]),
        _person(
            "C",
            [
                {"kind": "chat", "on": date(2026, 1, 1), "visit_id": "c-chat"},
                {"kind": "open", "on": date(2026, 1, 1), "visit_id": "c1"},
                {"kind": "useful", "on": date(2026, 1, 1), "visit_id": "c1"},
                {"kind": "open", "on": date(2026, 1, 5), "visit_id": "c2"},
                {"kind": "useful", "on": date(2026, 1, 5), "visit_id": "c2"},
                {"kind": "delivery", "on": date(2026, 1, 1), "visit_id": "c-mail"},
            ],
        ),
        _person(
            "D",
            [
                {"kind": "open", "on": date(2026, 1, 2), "visit_id": "d1"},
                {"kind": "useful", "on": date(2026, 1, 2), "visit_id": "d1"},
                {"kind": "useful", "on": date(2026, 1, 2), "visit_id": "d1"},
            ],
        ),
        _person(
            "E",
            [
                {"kind": "chat", "on": date(2026, 1, 9), "visit_id": "e-chat"},
                {"kind": "open", "on": date(2026, 1, 9), "visit_id": "e1"},
                {"kind": "useful", "on": date(2026, 1, 9), "visit_id": "e1"},
            ],
        ),
        _person("vk", [{"kind": "vk", "on": date(2026, 1, 1), "visit_id": "vk1"}]),
        _person("browser", [{"kind": "browser", "on": date(2026, 1, 1), "visit_id": "br1"}]),
        _person("cookie", [{"kind": "cookie", "on": date(2026, 1, 1), "visit_id": "ck1"}]),
        _person("mail", [{"kind": "delivery", "on": date(2026, 1, 1), "visit_id": "mail"}]),
        _person("repeat", [{"kind": "repeat_request", "on": date(2026, 1, 1), "visit_id": "rq"}]),
        _person("hidden", [{"kind": "hidden", "on": date(2026, 1, 1), "visit_id": "hid"}]),
        _person("render", [{"kind": "render", "on": date(2026, 1, 1), "visit_id": "rnd"}]),
    ]


def continued_visit_person() -> dict:
    """Открытие до периода, полезное действие внутри периода, тот же визит."""
    return _person(
        "P",
        [
            {"kind": "open", "on": date(2025, 12, 30), "visit_id": "p1"},
            {"kind": "useful", "on": date(2026, 1, 3), "visit_id": "p1"},
        ],
    )


def lost_open_person() -> dict:
    return _person(
        "Q",
        [{"kind": "useful", "on": date(2026, 1, 4), "visit_id": "q1"}],
    )


def _step(at: datetime, channel: str, outcome: str) -> dict:
    return {"at": at, "channel": channel, "outcome": outcome}


def registration_cohort() -> list[dict]:
    """Четыре зрелые регистрации и одна сегодняшняя из 66-METRICS.md."""
    return [
        {
            "person": "A",
            "goal": "registration",
            "flow_id": "reg-a",
            "session_id": "sa",
            "started_at": datetime(2026, 1, 1, 10, 0, tzinfo=MOSCOW),
            "steps": [
                _step(datetime(2026, 1, 1, 10, 0, tzinfo=MOSCOW), "telegram", "started"),
                _step(datetime(2026, 1, 2, 10, 0, tzinfo=MOSCOW), "telegram", "succeeded"),
            ],
        },
        {
            "person": "B",
            "goal": "registration",
            "flow_id": "reg-b",
            "session_id": "sb",
            "started_at": datetime(2026, 1, 1, 11, 0, tzinfo=MOSCOW),
            "steps": [
                _step(datetime(2026, 1, 1, 11, 0, tzinfo=MOSCOW), "telegram", "started"),
                _step(datetime(2026, 1, 4, 11, 0, tzinfo=MOSCOW), "miniapp", "succeeded"),
                _step(datetime(2026, 1, 4, 11, 1, tzinfo=MOSCOW), "miniapp", "succeeded"),
            ],
        },
        {
            "person": "C",
            "goal": "registration",
            "flow_id": "reg-c",
            "session_id": "sc",
            "started_at": datetime(2026, 1, 1, 12, 0, tzinfo=MOSCOW),
            "steps": [
                _step(datetime(2026, 1, 1, 12, 0, tzinfo=MOSCOW), "telegram", "started"),
                _step(datetime(2026, 1, 2, 12, 0, tzinfo=MOSCOW), "telegram", "cancelled"),
            ],
        },
        {
            "person": "D",
            "goal": "registration",
            "flow_id": "reg-d",
            "session_id": "sd",
            "started_at": datetime(2026, 1, 1, 13, 0, tzinfo=MOSCOW),
            "steps": [
                _step(datetime(2026, 1, 1, 13, 0, tzinfo=MOSCOW), "telegram", "started"),
            ],
        },
        {
            "person": "E",
            "goal": "registration",
            "flow_id": "reg-e",
            "session_id": "se",
            "started_at": datetime(2026, 1, 10, 9, 0, tzinfo=MOSCOW),
            "steps": [
                _step(datetime(2026, 1, 10, 9, 0, tzinfo=MOSCOW), "telegram", "started"),
            ],
        },
    ]


def open_analytics_db(path: str) -> None:
    """Повторяемая схема журнала на временном файле. Полный init_db не нужен."""
    from database.db import ensure_analytics_schema_sync

    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    ensure_analytics_schema_sync(path)


def reg_events_ddl() -> str:
    return """
        CREATE TABLE IF NOT EXISTS reg_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL,
            event TEXT NOT NULL,
            event_city TEXT,
            season TEXT,
            ts TEXT NOT NULL,
            source_tag TEXT
        )
    """


def seed_reg_events(path: str) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute(reg_events_ddl())
        conn.commit()
    finally:
        conn.close()
