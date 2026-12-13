"""Слушатель сообщества: выключенный не открывает Long Poll, чужие события молчат."""
import asyncio
import logging
from types import SimpleNamespace

from vk_api.bot_longpoll import VkBotEventType

import handlers.vk.vk_bot as vk_bot
import services.vk.vk_api_client as vk_client
from handlers.vk.vk_bot import handle_vk_message, run_vk_listener, start_vk_listener
from keyboards.vk_builders import vk_start_keyboard

SECRET = "vk1.a.secret-token-value"


def _settings(mapping):
    async def _get(key):
        return mapping[key]

    return _get


def _forbid_network(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise AssertionError("long poll")

    monkeypatch.setattr(vk_bot, "VkBotLongPoll", _boom)
    monkeypatch.setattr(vk_client.vk_api, "VkApi", _boom)


def test_listener_disabled_when_off(monkeypatch, caplog):
    monkeypatch.setattr(
        "domain.settings.schema.get_setting_typed",
        _settings({
            "vk_enabled": "off",
            "vk_community_token": SECRET,
            "vk_community_id": "555",
        }),
    )
    _forbid_network(monkeypatch)
    with caplog.at_level(logging.INFO):
        scheduled = asyncio.run(run_vk_listener(max_checks=1))
    assert scheduled == 0
    assert SECRET not in caplog.text


def test_listener_disabled_without_key_or_number(monkeypatch):
    cases = (
        {"vk_enabled": "on", "vk_community_token": "", "vk_community_id": "555"},
        {"vk_enabled": "on", "vk_community_token": SECRET, "vk_community_id": "клуб"},
        {"vk_enabled": "on", "vk_community_token": "  ", "vk_community_id": "-555"},
    )
    for mapping in cases:
        monkeypatch.setattr("domain.settings.schema.get_setting_typed", _settings(mapping))
        _forbid_network(monkeypatch)
        assert asyncio.run(run_vk_listener(max_checks=1)) == 0


def test_listener_starts_when_enabled(monkeypatch, caplog):
    monkeypatch.setattr(
        "domain.settings.schema.get_setting_typed",
        _settings({
            "vk_enabled": "on",
            "vk_community_token": SECRET,
            "vk_community_id": "-555",
        }),
    )
    seen = {}

    class _Session:
        def __init__(self, token, config=None, **_kwargs):
            self.token = token
            self.config = config

    class _LongPoll:
        def __init__(self, vk, group_id, wait=25):
            seen["token"] = vk.token
            seen["group_id"] = group_id
            seen["config"] = vk.config.__name__

        def check(self):
            return [
                SimpleNamespace(
                    type=VkBotEventType.MESSAGE_NEW,
                    from_user=True,
                    message={"from_id": 42, "text": "привет", "out": 0, "ref": "link_abc"},
                ),
                SimpleNamespace(
                    type=VkBotEventType.MESSAGE_NEW,
                    from_user=True,
                    message={"from_id": 42, "text": "эхо", "out": 1},
                ),
                SimpleNamespace(
                    type=VkBotEventType.MESSAGE_NEW,
                    from_user=False,
                    message={"from_id": 42, "text": "чат", "out": 0},
                ),
                SimpleNamespace(
                    type=VkBotEventType.MESSAGE_REPLY,
                    from_user=True,
                    message={"from_id": 7, "text": "ответ", "out": 0},
                ),
            ]

    monkeypatch.setattr(vk_client.vk_api, "VkApi", _Session)
    monkeypatch.setattr(vk_bot, "VkBotLongPoll", _LongPoll)
    handled = []

    async def _handle(vk_id, text, payload=None, ref=None):
        handled.append((vk_id, text, ref))

    monkeypatch.setattr(vk_bot, "handle_vk_message", _handle)

    async def _run():
        scheduled = await run_vk_listener(max_checks=1)
        from services.infra.background import _background_tasks
        await asyncio.gather(
            *(task for task in list(_background_tasks) if not task.done()),
        )
        return scheduled

    with caplog.at_level(logging.INFO):
        scheduled = asyncio.run(_run())
    assert scheduled == 1
    assert handled == [(42, "привет", "link_abc")]
    assert seen == {"token": SECRET, "group_id": 555, "config": "MemoryConfig"}
    assert SECRET not in caplog.text
    assert "привет" not in caplog.text


def test_handle_message(monkeypatch, caplog, tmp_path):
    from config import config
    from database import db

    config.DB_PATH = str(tmp_path / "vk_listener.db")
    asyncio.run(db.init_db())
    sent = []

    async def _send(vk_id, text, keyboard_json=None):
        sent.append((vk_id, text, keyboard_json))

    monkeypatch.setattr("handlers.vk.vk_registration.send_vk_message", _send)
    with caplog.at_level(logging.INFO):
        asyncio.run(handle_vk_message(7, "секретное-слово"))
    assert sent == [(
        7,
        "Нажмите кнопку „Начать“ или напишите „Начать“, чтобы заполнить анкету.",
        vk_start_keyboard(),
    )]
    assert "секретное-слово" not in caplog.text


def test_native_start_button_enters_registration(monkeypatch):
    from unittest.mock import AsyncMock
    from vk_api.bot_longpoll import VkBotMessageEvent

    start = AsyncMock()
    monkeypatch.setattr("handlers.vk.vk_registration.start_vk_registration", start)
    event = VkBotMessageEvent({
        "type": "message_new", "group_id": 555,
        "object": {"message": {"from_id": 42, "peer_id": 42, "text": "Начать",
                               "payload": '{"command":"start"}'}},
    })
    asyncio.run(vk_bot._safe_handle(*vk_bot._incoming_user(event)))
    start.assert_awaited_once_with(42)


def test_start_text_without_payload_enters_registration(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock
    from vk_api.bot_longpoll import VkBotMessageEvent

    from config import config
    from database import db

    config.DB_PATH = str(tmp_path / "vk_listener_start.db")
    asyncio.run(db.init_db())
    start = AsyncMock()
    monkeypatch.setattr("handlers.vk.vk_registration.start_vk_registration", start)
    event = VkBotMessageEvent({
        "type": "message_new", "group_id": 555,
        "object": {"message": {"from_id": 42, "peer_id": 42, "text": "Начать"}},
    })
    asyncio.run(vk_bot._safe_handle(*vk_bot._incoming_user(event)))
    start.assert_awaited_once_with(42)


def test_same_vk_user_is_serial_other_user_overlaps(monkeypatch):
    """Один vk_id: enter A, exit A, enter B, exit B. Чужой входит, пока первый ещё внутри."""
    order = []

    async def _handle(vk_id, text, payload=None, ref=None):
        order.append(("enter", vk_id, text))
        await asyncio.sleep(0)
        order.append(("exit", vk_id, text))

    monkeypatch.setattr(vk_bot, "handle_vk_message", _handle)

    async def _run():
        await asyncio.gather(
            vk_bot._safe_handle(42, "A", None, None),
            vk_bot._safe_handle(42, "B", None, None),
            vk_bot._safe_handle(7, "C", None, None),
        )

    asyncio.run(_run())
    same_user = [step for step in order if step[1] == 42]
    assert same_user == [
        ("enter", 42, "A"),
        ("exit", 42, "A"),
        ("enter", 42, "B"),
        ("exit", 42, "B"),
    ]
    assert order.index(("enter", 7, "C")) < order.index(("exit", 42, "A"))

    import gc

    gc.collect()
    assert 42 not in vk_bot._user_locks
    assert 7 not in vk_bot._user_locks


def test_start_spawns_listener(monkeypatch):
    spawned = []

    def _spawn(coro):
        spawned.append(coro.cr_code.co_name)
        coro.close()

    monkeypatch.setattr(vk_bot, "spawn", _spawn)
    start_vk_listener()
    assert spawned == ["run_vk_listener"]
