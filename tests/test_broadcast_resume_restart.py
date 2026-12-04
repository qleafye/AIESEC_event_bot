"""Немедленная рассылка после рестарта досылает только тех, кого ещё нет в журнале.

Временная база, без Telegram. Отложенный путь сюда не входит.
"""
import asyncio
from types import SimpleNamespace

from config import config
from database import db
from services.comms import broadcast_run as br
from services.comms.broadcast_resume import resume_sending_broadcasts, save_immediate_resume
from tests._dbtpl import fast_init_db


def _isolate(tmp_path, monkeypatch):
    config.DB_PATH = str(tmp_path / "resume.db")

    async def _noop(_seconds):
        return None

    monkeypatch.setattr(br.asyncio, "sleep", _noop)


class _Bot:
    def __init__(self, on_send=None):
        self.sent = []
        self.on_send = on_send

    async def send_message(self, chat_id, text, reply_markup=None):
        if self.on_send is not None:
            await self.on_send(chat_id)
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=8000 + int(chat_id))


def test_restart_sends_only_those_missing_from_journal(tmp_path, monkeypatch):
    """Три получателя, в журнале уже один. После рестарта уходят двое, первый не повторяется."""
    _isolate(tmp_path, monkeypatch)

    async def go():
        fast_init_db()
        bid = await db.create_broadcast(1, "привет", 3)
        await save_immediate_resume(
            bid, [101, 102, 103], None, "text", "привет", None, None, None, False, 0,
        )
        await db.record_broadcast_deliveries([(bid, 101, 11, "2026-12-04 10:00:00")])
        seen = {}

        async def on_send(chat_id):
            if chat_id == 103:
                already = await db.delivered_broadcast_chat_ids(bid)
                seen["102-before-103"] = 102 in already

        bot = _Bot(on_send)
        await resume_sending_broadcasts(bot)
        assert [chat_id for chat_id, _text in bot.sent] == [102, 103]
        assert seen["102-before-103"] is True
        row = await db.get_broadcast(bid)
        assert row["status"] == "done"
        assert row["delivered"] == 3
        pairs = await db.list_broadcast_messages(bid)
        assert (101, 11) in pairs
        assert 101 not in [chat_id for chat_id, _text in bot.sent]

    asyncio.run(go())


def test_restart_rebuilds_important_album_for_recipient(tmp_path, monkeypatch):
    from services import scheduler

    _isolate(tmp_path, monkeypatch)

    async def render(_bot, chat_id, text):
        return text.replace("{chat}", f"https://example.invalid/{chat_id}")

    monkeypatch.setattr(scheduler, "_render_delegate_text", render)

    class AlbumBot(_Bot):
        async def send_media_group(self, chat_id, media):
            self.sent.append((chat_id, media))
            return [SimpleNamespace(message_id=81), SimpleNamespace(message_id=82)]

    async def go():
        fast_init_db()
        bid = await db.create_broadcast(1, "альбом", 2)
        album = [
            {"type": "photo", "file_id": "photo-id", "caption": "Чат {chat}"},
            {"type": "video", "file_id": "video-id", "caption": "Видео"},
        ]
        await save_immediate_resume(bid, [101, 102], album, "media", None, None, None, None, True, 0)
        await db.record_broadcast_deliveries([(bid, 101, 11, "2026-12-04 10:00:00")])
        bot = AlbumBot()

        await resume_sending_broadcasts(bot)

        [(chat_id, media)] = bot.sent
        assert chat_id == 102
        assert [item.media for item in media] == ["photo-id", "video-id"]
        prefix = await scheduler.important_prefix()
        assert [item.caption for item in media] == [f"{prefix}\n\nЧат https://example.invalid/102", "Видео"]
        assert [item.parse_mode for item in media] == ["HTML", "HTML"]
        assert set(await db.list_broadcast_messages(bid)) == {(101, 11), (102, 81), (102, 82)}
        assert (await db.get_broadcast(bid))["status"] == "done"

    asyncio.run(go())


def test_restart_marks_interrupted_and_tells_author_once(tmp_path, monkeypatch):
    """Снимка нет — продолжить нельзя. Статус interrupted, автору одно письмо, повтор молчит."""
    _isolate(tmp_path, monkeypatch)

    async def go():
        fast_init_db()
        bid = await db.create_broadcast(7, "привет", 3)
        await db.record_broadcast_deliveries([(bid, 101, 11, "2026-12-04 10:00:00")])
        bot = _Bot()
        await resume_sending_broadcasts(bot)
        await resume_sending_broadcasts(bot)
        row = await db.get_broadcast(bid)
        assert row["status"] == "interrupted"
        assert row["delivered"] == 1
        assert len(bot.sent) == 1
        chat_id, text = bot.sent[0]
        assert chat_id == 7
        assert "Уже ушло 1" in text
        assert "Хвост не дослан" in text

    asyncio.run(go())


def test_restart_skips_live_run_and_scheduled_log(tmp_path, monkeypatch):
    """Живой прогон и журнал отложенной рассылки рестарт немедленной не забирает."""
    _isolate(tmp_path, monkeypatch)

    async def go():
        fast_init_db()
        live = await db.create_broadcast(1, "идёт", 2)
        await save_immediate_resume(
            live, [201, 202], None, "text", "идёт", None, None, None, False, 0,
        )
        br._live.add(live)
        scheduled = await db.create_scheduled_broadcast(
            "позже", None, None, "2026-12-04 12:00:00", created_by=1,
        )
        log_id = await db.create_broadcast(1, "позже", 2)
        await db.set_scheduled_log_broadcast_id(scheduled, log_id)
        bot = _Bot()
        try:
            await resume_sending_broadcasts(bot)
        finally:
            br._live.discard(live)
        assert bot.sent == []
        assert (await db.get_broadcast(live))["status"] == "sending"
        assert (await db.get_broadcast(log_id))["status"] == "sending"

    asyncio.run(go())
