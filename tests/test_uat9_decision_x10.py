"""UAT X10: личное решение после блокировки, не повтор старых рассылок.

Реальный `apply_decision_effects` и реальный `cmd_start`. База — временная копия.
pytest-asyncio нет: каждый сценарий через `asyncio.run`.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from aiogram.exceptions import TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

import services.applications.application_effects as application_effects
import services.applications.decision_delivery as decision_delivery
import services.comms.broadcast_retry as broadcast_retry
from config import config
from database import db
from handlers.access.admin_caps import has_capability, required_capability
from handlers.comms import admin_broadcast_retry, admin_broadcasts
from handlers.reg.decision_on_start import deliver_pending_personal_decision
from services.comms.broadcast_card import annotate_card
from services.comms.broadcast_resume import save_immediate_resume
from tests._dbtpl import fast_init_db

MANAGER = 910010001
DELEGATE = 910010002
BLOCKED = TelegramForbiddenError(method=None, message="Forbidden: bot was blocked by the user")
APPROVE = "ОДОБРЕНО-X10"
REJECT = "ОТКАЗ-X10"
OLD_CAMPAIGN = "СТАРАЯ РАССЫЛКА"


def _run(coro):
    return asyncio.run(coro)


def _ready(tmp_path, name):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()
    config.ADMIN_IDS = [MANAGER]


def _state(uid):
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


class _StartMessage:
    def __init__(self, uid, text=None):
        self.from_user = SimpleNamespace(id=uid, username="u", language_code="ru")
        self.chat = SimpleNamespace(id=uid)
        self.text = text
        self.sent = []

    async def answer(self, text=None, **kwargs):
        self.sent.append(text or "")

    async def answer_photo(self, *args, **kwargs):
        self.sent.append("<photo>")


class _Command:
    def __init__(self, args=None):
        self.args = args


class _DecisionBot:
    def __init__(self):
        self.messages = []
        self.documents = []
        self.photos = []
        self.fail_next = None

    async def send_message(self, chat_id, text, **kwargs):
        if self.fail_next is not None:
            exc = self.fail_next
            self.fail_next = None
            raise exc
        self.messages.append((chat_id, text))
        return SimpleNamespace(message_id=len(self.messages))

    async def send_document(self, chat_id, document, **kwargs):
        self.documents.append((chat_id, getattr(document, "filename", None)))
        return SimpleNamespace(message_id=1000 + len(self.documents))

    async def send_photo(self, chat_id, photo, **kwargs):
        self.photos.append((chat_id, photo))
        return SimpleNamespace(message_id=2000 + len(self.photos))

    async def get_chat_member(self, *args, **kwargs):
        raise RuntimeError("no channel")


class _FindMessage:
    def __init__(self, uid, text):
        self.from_user = SimpleNamespace(id=uid, username="mgr")
        self.chat = SimpleNamespace(id=uid)
        self.text = text
        self.answers = []

    async def answer(self, text=None, **kwargs):
        self.answers.append(text or "")


class _BroadcastBot:
    def __init__(self):
        self.texts = []
        self.photos = []
        self.albums = []
        self.copies = []
        self.boom = set()

    async def send_message(self, chat_id, text, **kwargs):
        if chat_id in self.boom:
            raise TimeoutError("network")
        self.texts.append((chat_id, text))
        return SimpleNamespace(message_id=10 + len(self.texts))

    async def send_photo(self, chat_id, photo, **kwargs):
        self.photos.append((chat_id, photo))
        return SimpleNamespace(message_id=50 + len(self.photos))

    async def send_media_group(self, chat_id, media):
        self.albums.append((chat_id, [item.media for item in media]))
        return [SimpleNamespace(message_id=70), SimpleNamespace(message_id=71)]

    async def copy_message(self, chat_id, **kwargs):
        self.copies.append(chat_id)
        return SimpleNamespace(message_id=90)

    async def send_video(self, chat_id, video, **kwargs):
        return SimpleNamespace(message_id=91)

    async def send_document(self, chat_id, document, **kwargs):
        return SimpleNamespace(message_id=92)

    async def send_audio(self, chat_id, audio, **kwargs):
        return SimpleNamespace(message_id=93)


class _Callback:
    def __init__(self, data, uid):
        self.data = data
        self.from_user = SimpleNamespace(id=uid, username="mgr")
        self.message = SimpleNamespace(chat=SimpleNamespace(id=uid), message_id=1)
        self.answers = []

    async def answer(self, text=None, **kwargs):
        self.answers.append(text or "")


async def _person(tid, *, status="approved", season=None, city=None, name="Тест Тестов"):
    await db.add_user({
        "telegram_id": tid, "full_name": name, "username": f"u{tid}",
        "registration_date": "2026-01-01 00:00:00", "event_city": city, "season": season,
    })
    await db.set_user_status(tid, status)


async def _start(uid, bot, args=None):
    from handlers import registration as reg

    msg = _StartMessage(uid)
    await reg.cmd_start(msg, _state(uid), bot=bot, command=_Command(args))
    return msg


async def _blocked_attempt(bid, chat_id, state="blocked"):
    await db.claim_broadcast_attempt(bid, chat_id)
    await db.set_broadcast_attempt(bid, chat_id, state, state)


async def _campaign(admin, html, ids, *, status="done", important=False, consent_key=None,
                     kind="text", album=None, file_id=None, file_kind=None, attempt="blocked"):
    bid = await db.create_broadcast(
        admin, html[:80], len(ids), important=important, consent_key=consent_key,
    )
    await save_immediate_resume(
        bid, ids, album, kind, html, 9, 8, None, important, 0,
        file_id=file_id, file_kind=file_kind,
    )
    if status != "sending":
        await db.finish_broadcast(bid, status, 0, len(ids))
    for chat_id in ids:
        await _blocked_attempt(bid, chat_id, attempt)
    return bid


def test_start_delivers_only_current_decision_once(tmp_path):
    """Блокировка на одобрении видна менеджеру. Один /start отдаёт письмо и один ICS.
    Повторный /start и старая рассылка молчат."""
    _ready(tmp_path, "x10_decision.db")

    async def go():
        assert not hasattr(broadcast_retry, "deliver_unblocked")
        await db.set_setting("approve_text", APPROVE)
        await db.set_setting("forum_date", "11.12.2026")
        await db.set_setting("event_name", "Форум X10")
        await db.set_setting("reg_bonus_enabled", "on")
        await db.set_setting("reg_bonus_photo_file_id", "bonus-photo-x10")
        await db.set_setting("payment_enabled", "off")
        await db.set_setting("quiet_hours_enabled", "off")
        await db.set_setting("delegate_lang_enabled", "off")
        await _person(DELEGATE)
        old = await _campaign(MANAGER, OLD_CAMPAIGN, [DELEGATE])
        bot = _DecisionBot()
        bot.fail_next = BLOCKED
        await application_effects.apply_decision_effects(
            bot, DELEGATE, "approved", None, sheet=False,
        )
        user = await db.get_user(DELEGATE)
        assert user["decision_delivery_status"] == "failed"
        assert user["decision_delivery_error"] == decision_delivery.ERROR_BLOCKED
        assert bot.documents == []
        assert bot.photos == []
        assert await has_capability(MANAGER, "moderate_reg")
        from handlers import admin as admin_mod

        found = _FindMessage(MANAGER, f"/find {DELEGATE}")
        await admin_mod.cmd_find_user(found, None)
        assert any(
            "Письмо о решении не дошло: бот заблокирован делегатом" in text
            for text in found.answers
        )
        await _start(DELEGATE, bot, args="zzz_not_a_payload")
        assert bot.messages == []
        await _start(DELEGATE, bot)
        assert [chat for chat, _text in bot.messages] == [DELEGATE]
        assert APPROVE in bot.messages[0][1]
        assert OLD_CAMPAIGN not in bot.messages[0][1]
        assert bot.documents == [(DELEGATE, "forum.ics")]
        assert bot.photos == []
        await _start(DELEGATE, bot)
        assert len(bot.messages) == 1
        assert bot.documents == [(DELEGATE, "forum.ics")]
        fresh = await db.get_user(DELEGATE)
        assert fresh["decision_delivery_status"] == "delivered"
        assert fresh["decision_delivery_decision"] == "approved"
        assert DELEGATE in await db.attempt_ids_in_state(old, "blocked")

    _run(go())


def test_start_does_not_replay_uncertain_or_stale_letter(tmp_path):
    _ready(tmp_path, "x10_uncertain.db")

    async def go():
        await db.set_setting("approve_text", APPROVE)
        await db.set_setting("quiet_hours_enabled", "off")
        await db.set_setting("delegate_lang_enabled", "off")
        bot = _DecisionBot()
        network = 910010011
        await _person(network)
        await db.record_decision_delivery(
            network, "approved", "failed", decision_delivery.ERROR_BLOCKED,
        )
        bot.fail_next = OSError("timed out")
        await _start(network, bot)
        assert bot.messages == []
        row = await db.get_user(network)
        assert row["decision_delivery_status"] == "uncertain"
        assert row["decision_delivery_error"] == decision_delivery.UNCERTAIN_OUTCOME
        await _start(network, bot)
        assert bot.messages == []

        already = 910010012
        await _person(already)
        await db.record_decision_delivery(
            already, "approved", "uncertain", decision_delivery.UNCERTAIN_OUTCOME,
        )
        missing = 910010013
        await _person(missing)
        await db.record_decision_delivery(
            missing, "approved", "failed", decision_delivery.ERROR_CHAT_NOT_FOUND,
        )
        gone = 910010014
        await _person(gone)
        await db.record_decision_delivery(
            gone, "approved", "failed", decision_delivery.ERROR_DEACTIVATED,
        )
        stale = 910010015
        await _person(stale, status="approved")
        await db.record_decision_delivery(
            stale, "approved", "failed", decision_delivery.ERROR_BLOCKED,
        )
        await db.set_user_status(stale, "rejected")
        for tid in (already, missing, gone, stale):
            await _start(tid, bot)
        assert bot.messages == []
        assert (await db.get_user(already))["decision_delivery_status"] == "uncertain"
        assert (await db.get_user(missing))["decision_delivery_error"] == decision_delivery.ERROR_CHAT_NOT_FOUND
        assert (await db.get_user(gone))["decision_delivery_error"] == decision_delivery.ERROR_DEACTIVATED
        stale_row = await db.get_user(stale)
        assert stale_row["status"] == "rejected"
        assert stale_row["decision_delivery_status"] == "failed"
        assert stale_row["decision_delivery_decision"] == "approved"

    _run(go())


def test_rejected_letter_is_delivered_once_on_start(tmp_path):
    _ready(tmp_path, "x10_reject.db")

    async def go():
        await db.set_setting("reject_text", REJECT)
        await db.set_setting("forum_date", "11.12.2026")
        await db.set_setting("reg_bonus_enabled", "on")
        await db.set_setting("reg_bonus_photo_file_id", "bonus-photo-x10")
        await db.set_setting("quiet_hours_enabled", "off")
        await db.set_setting("delegate_lang_enabled", "off")
        tid = 910010021
        await _person(tid, status="rejected")
        bot = _DecisionBot()
        bot.fail_next = BLOCKED
        await application_effects.apply_decision_effects(
            bot, tid, "rejected", None, sheet=False,
        )
        assert (await db.get_user(tid))["decision_delivery_error"] == decision_delivery.ERROR_BLOCKED
        await _start(tid, bot)
        assert len(bot.messages) == 1
        assert REJECT in bot.messages[0][1]
        assert bot.documents == []
        assert bot.photos == []
        await _start(tid, bot)
        assert len(bot.messages) == 1
        assert (await db.get_user(tid))["decision_delivery_status"] == "delivered"

    _run(go())


def test_manual_retry_rechecks_recipient(tmp_path):
    _ready(tmp_path, "x10_retry.db")

    async def go():
        await db.set_setting("event_season", "YL 26/2")
        ok, muted, past, rejected, ghost, started, unsure = range(910020001, 910020008)
        await _person(ok, season="YL 26/2")
        await _person(muted, season="YL 26/2")
        await db.set_notice_flag(muted, "broadcasts", True)
        await _person(past, season="YL 26/1")
        await _person(rejected, status="rejected", season="YL 26/2")
        await db.mark_reg_started(started, "started")
        await _person(unsure, season="YL 26/2")
        ids = [ok, muted, past, rejected, ghost, started, unsure]
        bid = await _campaign(MANAGER, "СНИМОК-X10", ids, attempt="blocked")
        await db.set_broadcast_attempt(bid, unsure, "uncertain", decision_delivery.UNCERTAIN_OUTCOME)
        bot = _BroadcastBot()
        result = await broadcast_retry.retry_blocked(bot, bid, ids)
        sent = {chat for chat, text in bot.texts}
        assert sent == {ok, started}
        assert all("СНИМОК-X10" in text for _chat, text in bot.texts)
        assert result["delivered"] == 2
        assert result["skipped"] == 4
        assert result["uncertain"] == 0
        for chat_id in (muted, past, rejected, ghost):
            assert chat_id in await db.attempt_ids_in_state(bid, "blocked")
        assert unsure in await db.attempt_ids_in_state(bid, "uncertain")

        important = await _campaign(MANAGER, "ВАЖНО-X10", [muted], important=True)
        again = await broadcast_retry.retry_blocked(bot, important, [muted])
        assert again["delivered"] == 1
        assert any(chat == muted and "ВАЖНО-X10" in text for chat, text in bot.texts)

        stale = await _campaign(MANAGER, "СОГЛАСИЕ-X10", [ok], consent_key="photo")
        refused = await broadcast_retry.retry_blocked(bot, stale, [ok])
        assert refused["delivered"] == 0
        assert refused["skipped"] == 1
        assert ok in await db.attempt_ids_in_state(stale, "blocked")
        assert not any("СОГЛАСИЕ-X10" in text for _chat, text in bot.texts)
        await db.set_setting("consent_broadcast_list", "Согласие на съёмку|photo")
        allowed = await broadcast_retry.retry_blocked(bot, stale, [ok])
        assert allowed["delivered"] == 1
        assert any(chat == ok and "СОГЛАСИЕ-X10" in text for chat, text in bot.texts)

    _run(go())


def test_manual_retry_respects_city(tmp_path):
    _ready(tmp_path, "x10_city.db")

    async def go():
        author = 910030001
        own = 910030002
        other = 910030003
        config.ADMIN_IDS = [MANAGER]
        await db.set_setting("event_city_enabled", "on")
        await db.add_staff(author, "reg_manager", MANAGER, city="spb")
        await _person(own, city="spb")
        await _person(other, city="msk")
        bid = await _campaign(author, "ГОРОД-X10", [own, other])
        bot = _BroadcastBot()
        result = await broadcast_retry.retry_blocked(bot, bid, [own, other])
        assert [chat for chat, _text in bot.texts] == [own]
        assert result["skipped"] == 1
        assert other in await db.attempt_ids_in_state(bid, "blocked")

    _run(go())


def test_manual_retry_uses_frozen_body_and_finished_status(tmp_path):
    _ready(tmp_path, "x10_frozen.db")

    async def go():
        ok = 910040001
        other = 910040002
        await _person(ok)
        await _person(other)
        bot = _BroadcastBot()
        album = [
            {"type": "photo", "file_id": "alb-photo", "caption": "кадр"},
            {"type": "video", "file_id": "alb-video", "caption": "ролик"},
        ]
        album_id = await _campaign(MANAGER, "АЛЬБОМ-X10", [ok], album=album, kind="media")
        album_result = await broadcast_retry.retry_blocked(bot, album_id, [ok])
        assert album_result["delivered"] == 1
        assert bot.albums == [(ok, ["alb-photo", "alb-video"])]
        assert bot.copies == []

        photo_id = await _campaign(
            MANAGER, "ФОТО-X10", [ok], kind="media", file_id="frozen-photo", file_kind="photo",
        )
        photo_result = await broadcast_retry.retry_blocked(bot, photo_id, [ok])
        assert photo_result["delivered"] == 1
        assert bot.photos == [(ok, "frozen-photo")]
        assert bot.copies == []

        live = await _campaign(MANAGER, "ЖИВОЕ-X10", [ok], kind="media")
        live_result = await broadcast_retry.retry_blocked(bot, live, [ok])
        assert live_result["mutable_content"] is True
        assert live_result["delivered"] == 0
        assert bot.copies == []
        assert ok in await db.attempt_ids_in_state(live, "blocked")

        sending = await _campaign(MANAGER, "ИДЕТ-X10", [ok], status="sending")
        sending_result = await broadcast_retry.retry_blocked(bot, sending, [ok])
        assert sending_result["not_finished"] is True
        assert sending_result["delivered"] == 0

        revoked = await _campaign(MANAGER, "ОТОЗВАНО-X10", [ok], status="revoked")
        revoked_result = await broadcast_retry.retry_blocked(bot, revoked, [ok])
        assert revoked_result["not_finished"] is True
        assert ok in await db.attempt_ids_in_state(revoked, "blocked")

        stopped = await _campaign(MANAGER, "СТОП-X10", [ok], status="stopped")
        stopped_result = await broadcast_retry.retry_blocked(bot, stopped, [ok])
        assert stopped_result["delivered"] == 1
        assert any("СТОП-X10" in text for _chat, text in bot.texts)

        bot.boom.add(ok)
        burst = await _campaign(MANAGER, "ОБРЫВ-X10", [ok, other])
        burst_result = await broadcast_retry.retry_blocked(bot, burst, [ok, other])
        assert burst_result["uncertain"] == 1
        assert burst_result["delivered"] == 0
        assert ok in await db.attempt_ids_in_state(burst, "uncertain")
        assert other in await db.attempt_ids_in_state(burst, "blocked")
        assert not any("ОБРЫВ-X10" in text for _chat, text in bot.texts)

    _run(go())


def test_retry_button_tells_the_manager(tmp_path):
    _ready(tmp_path, "x10_button.db")

    async def go():
        from services.infra import background

        muted = 910050001
        await _person(muted)
        await db.set_notice_flag(muted, "broadcasts", True)
        bid = await _campaign(MANAGER, "КНОПКА-X10", [muted])
        assert required_capability(callback_data=f"bc_retry:{bid}") == "broadcast"
        assert await has_capability(MANAGER, "broadcast")
        bot = _BroadcastBot()
        await admin_broadcast_retry.bc_retry(_Callback(f"bc_retry:{bid}", MANAGER), bot)
        pending = [task for task in list(background._background_tasks) if not task.done()]
        if pending:
            await asyncio.gather(*pending)
        actor = [text for chat, text in bot.texts if chat == MANAGER]
        assert actor
        assert "Пропущено 1: сейчас им писать нельзя." in actor[-1]
        assert not any(chat == muted for chat, _text in bot.texts)

        live = await _campaign(MANAGER, "ЖИВАЯ-КНОПКА", [muted], kind="media")
        await admin_broadcast_retry.bc_retry(_Callback(f"bc_retry:{live}", MANAGER), bot)
        pending = [task for task in list(background._background_tasks) if not task.done()]
        if pending:
            await asyncio.gather(*pending)
        assert any("снимок текста или вложения не зафиксирован" in text for _chat, text in bot.texts)
        assert bot.copies == []

    _run(go())


def test_card_does_not_promise_ordinary_start():
    text, kb = annotate_card("карточка", None, {"id": 5, "attempt_blocked": 2})
    assert "/start" not in text
    assert "Кнопка повтора шлёт только эту рассылку" in text
    assert kb.inline_keyboard[-1][0].callback_data == "bc_retry:5"


def test_process_broadcast_freezes_file_id(tmp_path, monkeypatch):
    _ready(tmp_path, "x10_file.db")

    async def go():
        class _Photo:
            def __init__(self):
                self.from_user = SimpleNamespace(id=MANAGER, username="mgr")
                self.chat = SimpleNamespace(id=MANAGER)
                self.message_id = 4
                self.text = None
                self.caption = "подпись"
                self.html_text = "подпись"
                self.photo = [SimpleNamespace(file_id="photo-x10")]
                self.video = None
                self.document = None
                self.audio = None
                self.media_group_id = None
                self.reply_markup = None

            async def send_copy(self, chat_id):
                return None

            async def answer(self, *args, **kwargs):
                return None

        class _MemState:
            def __init__(self):
                self.data = {"target_type": "all"}
                self.state = None

            async def get_data(self):
                return dict(self.data)

            async def update_data(self, **kwargs):
                self.data.update(kwargs)

            async def set_state(self, state):
                self.state = state

            async def clear(self):
                self.data = {}

        class _Progress:
            def __init__(self):
                self.chat = SimpleNamespace(id=MANAGER)
                self.message_id = 7

            async def edit_text(self, *args, **kwargs):
                return None

            async def delete(self):
                return None

        class _Go:
            def __init__(self):
                self.data = "bc_go"
                self.from_user = SimpleNamespace(id=MANAGER)
                self.message = _Progress()

            async def answer(self, *args, **kwargs):
                return None

        state = _MemState()
        bot = _BroadcastBot()

        async def _ids():
            return [DELEGATE]

        monkeypatch.setattr(admin_broadcasts, "get_all_users_ids", _ids)
        await admin_broadcasts.process_broadcast(_Photo(), state, bot)
        assert state.data["bc_file_id"] == "photo-x10"
        assert state.data["bc_file_kind"] == "photo"

        def _close(coro):
            coro.close()

        monkeypatch.setattr(admin_broadcasts, "_spawn", _close)
        await admin_broadcasts.bc_go(_Go(), state, bot)
        rows = await db.list_recent_broadcasts(1)
        payload = json.loads(rows[0]["resume_json"])
        assert payload["file_id"] == "photo-x10"
        assert payload["file_kind"] == "photo"
        assert payload["kind"] == "media"

    _run(go())


def test_helper_ignores_a_start_without_a_person():
    async def go():
        await deliver_pending_personal_decision(SimpleNamespace(from_user=None), object())
        await deliver_pending_personal_decision(SimpleNamespace(from_user=SimpleNamespace(id=1)), None)

    _run(go())
