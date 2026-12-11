"""UAT-9: city audience, skip versus failure, RU/EN, long alerts, blocked retry, uncertain.

Normal handler entry. pytest-asyncio is not installed, so each test uses asyncio.run.
"""
import asyncio
from types import SimpleNamespace

from aiogram.exceptions import TelegramForbiddenError

from config import config
from database import db
from handlers.states import Broadcast
from services.applications.decision_delivery import UNCERTAIN_OUTCOME
from services.comms.broadcast_lang import prepare_translation
from tests._dbtpl import fast_init_db


def _isolate(tmp_path, name="uat9.db"):
    config.DB_PATH = str(tmp_path / name)


async def _user(tid, city, status="approved", lang=None):
    await db.add_user({
        "telegram_id": tid,
        "full_name": f"User {tid}",
        "registration_date": "2026-01-01 09:00:00",
        "event_city": city,
    })
    async with db._connect() as conn:
        await conn.execute(
            "UPDATE users SET status = ?, lang = ? WHERE telegram_id = ?",
            (status, lang, tid),
        )
        await conn.commit()


class _State:
    def __init__(self, **data):
        self._data = dict(data)
        self.state = None
        self.cleared = False

    async def get_data(self):
        return dict(self._data)

    async def update_data(self, **kwargs):
        self._data.update(kwargs)
        return self._data

    async def set_state(self, state):
        self.state = state

    async def clear(self):
        self._data = {}
        self.cleared = True
        self.state = None


class _User:
    def __init__(self, uid):
        self.id = uid
        self.language_code = None


class _Msg:
    def __init__(self):
        self.texts = []
        self.markups = []
        self.chat = SimpleNamespace(id=1)
        self.reply_markup = None
        self.bot = None

    async def edit_text(self, text, reply_markup=None):
        self.texts.append(text)
        self.markups.append(reply_markup)

    async def edit_reply_markup(self, reply_markup=None):
        self.markups.append(reply_markup)

    async def answer(self, text, reply_markup=None):
        self.texts.append(text)
        return SimpleNamespace(message_id=len(self.texts))

    async def delete(self):
        return None


class _Cb:
    def __init__(self, data, uid=1):
        self.data = data
        self.from_user = _User(uid)
        self.message = _Msg()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


class _Bot:
    def __init__(self, fail_ids=()):
        self.sent = []
        self.fail_ids = set(fail_ids)

    async def send_message(self, chat_id, text, reply_markup=None):
        if chat_id in self.fail_ids:
            raise TelegramForbiddenError(method=None, message="bot was blocked by the user")
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=5000 + int(chat_id))

    async def copy_message(self, chat_id, from_chat_id, message_id, caption=None, reply_markup=None):
        self.sent.append((chat_id, caption))
        return SimpleNamespace(message_id=6000 + int(chat_id))


def _fast_sleep(monkeypatch):
    from services.comms import broadcast_run as br

    async def _noop(_seconds):
        return None

    monkeypatch.setattr(br.asyncio, "sleep", _noop)


def test_known_city_blank_row_joins_target_and_legacy_null_stays_default(tmp_path):
    """Approved attendee with a blank users.event_city but a current-season city is in that city.

    A true NULL with no other city stays in the default city only. Padding is trimmed.
    A non-blank city is not replaced by a draft. A past-season city is not reused.
    """
    _isolate(tmp_path)

    async def go():
        fast_init_db()
        await db.set_setting("event_season", "2026")
        await _user(1, None)  # current-season spb, blank on the user row
        await _user(2, None)  # legacy NULL
        await _user(3, "spb ")  # padded code
        await _user(4, "msk")  # real city, draft must not override
        await _user(5, None)  # only a past-season city
        await _user(6, "spb")
        await _user(7, None, status="pending")  # known spb, not approved
        await db.record_reg_event(1, "form_completed", event_city="spb", season="2026")
        await db.record_reg_event(5, "form_completed", event_city="spb", season="2020")
        await db.record_reg_event(7, "form_completed", event_city="spb", season="2026")
        async with db._connect() as conn:
            await conn.execute(
                "INSERT INTO reg_drafts (telegram_id, kind, event_city, updated_by, updated_at, created_at) "
                "VALUES (?, 'reg', 'spb', 'test', '2026-01-01 00:00:00', '2026-01-01 00:00:00')",
                (4,),
            )
            await conn.commit()
        default = [{"field": "status", "value": "approved"}, {
            "field": "event_city", "value": "msk", "exclude": ["spb", "tyumen"],
        }]
        spb = [{"field": "status", "value": "approved"}, {
            "field": "event_city", "value": "spb", "exclude": [],
        }]
        assert set(await db.count_and_list_filtered(default)) == {2, 4, 5}
        assert set(await db.count_and_list_filtered(spb)) == {1, 3, 6}
        bare = [{"field": "event_city", "value": "msk", "exclude": ["spb", "tyumen"]}]
        bare_spb = [{"field": "event_city", "value": "spb", "exclude": []}]
        assert set(await db.count_and_list_filtered(bare)) == {2, 4, 5}
        assert 7 in set(await db.count_and_list_filtered(bare_spb))

    asyncio.run(go())


def test_phase72_seed_membership_unchanged(tmp_path):
    _isolate(tmp_path, "phase72.db")

    async def go():
        fast_init_db()
        for tid, city in ((1, None), (2, "msk"), (3, "spb"), (4, "spb"), (5, "tyumen")):
            await db.add_user({
                "telegram_id": tid,
                "full_name": f"User {tid}",
                "registration_date": f"2026-01-01 09:{tid:02d}:00",
                "event_city": city,
            })
        default = await db.count_and_list_filtered([
            {"field": "event_city", "value": "msk", "exclude": ["spb", "tyumen"]},
        ])
        spb = await db.count_and_list_filtered([
            {"field": "event_city", "value": "spb", "exclude": []},
        ])
        assert set(default) == {1, 2}
        assert set(spb) == {3, 4}

    asyncio.run(go())


def test_confirm_names_skips_and_zero_skip_cancel_stays_exact(tmp_path, monkeypatch):
    _isolate(tmp_path)
    from handlers.comms import admin_broadcasts as ab

    async def go():
        fast_init_db()
        state = _State(bc_scope_dropped=2, bc_users=[1, 2, 3], bc_important=False)
        bot = _Bot()
        await ab._send_confirm_prompt(bot, 1, state, 3, [1, 2, 3])
        text = bot.sent[-1][1]
        assert "Отправить это 3 пользователям?" in text
        assert "Пропуск (не сбой)" in text
        assert "тихий режим 0" in text
        assert "другой город 2" in text
        assert "Сбой доставки: 0" in text
        quiet = _State()
        bot2 = _Bot()
        await ab._send_confirm_prompt(bot2, 1, quiet, 1, [1])
        assert "Пропуск (не сбой)" not in bot2.sent[-1][1]
        assert bot2.sent[-1][1].endswith("Отправить это 1 пользователям?")
        cb = _Cb("bc_no")
        await ab.bc_no(cb, _State())
        assert cb.message.texts == ["Рассылка отменена."]
        dropped = _State(bc_scope_dropped=2, bc_users=[1, 2, 3])
        cb2 = _Cb("bc_no")
        await ab.bc_no(cb2, dropped)
        assert cb2.message.texts[0].startswith("Рассылка отменена.\n")
        assert "другой город 2" in cb2.message.texts[0]

    asyncio.run(go())


def test_en_base_does_not_call_driver_and_ru_keeps_markup(tmp_path, monkeypatch):
    _isolate(tmp_path)

    async def go():
        fast_init_db()
        called = {"n": 0}

        async def _driver():
            called["n"] += 1
            raise AssertionError("en base must not translate")

        monkeypatch.setattr("services.i18n.i18n_engine.get_driver", _driver)
        assert await prepare_translation("Hello <b>there</b>", "en") == ""
        assert called["n"] == 0

        class _Driver:
            def translate_batch(self, texts):
                return list(texts)

        async def _ok():
            called["n"] += 1
            return _Driver()

        monkeypatch.setattr("services.i18n.i18n_engine.get_driver", _ok)
        source = "<b>Привет</b> {name} @nick"
        assert await prepare_translation(source, "ru") == source
        assert called["n"] == 1
        assert await db.get_setting("broadcast_base_lang") is None
        from services.comms.broadcast_lang import event_base_lang
        assert await event_base_lang() == "ru"
        await db.set_setting("broadcast_base_lang", "en")
        assert await event_base_lang() == "en"

    asyncio.run(go())


def test_bc_go_sends_one_localized_body(tmp_path, monkeypatch):
    _isolate(tmp_path)
    _fast_sleep(monkeypatch)
    from handlers.comms import admin_broadcasts as ab

    async def _same(_bot, _chat_id, text):
        return text

    monkeypatch.setattr(ab, "_render_broadcast", _same)

    async def go():
        fast_init_db()
        await db.set_setting("delegate_lang_enabled", "on")
        await _user(11, "msk", lang="en")
        await _user(12, "msk", lang="ru")
        await _user(13, "msk", lang=None)
        state = _State(
            bc_users=[11, 12, 13], bc_kind="text", bc_content_html="<b>Привет</b>",
            bc_preview="Привет", bc_chat_id=1, bc_message_id=1,
            bc_lang_approved=True, bc_alt_html="<b>Hello</b>", bc_alt_lang="en",
            bc_base_lang="ru",
        )
        await state.set_state(Broadcast.confirm)
        cb = _Cb("bc_go", 1)
        bot = _Bot()
        spawned = []
        monkeypatch.setattr(ab, "_spawn", lambda coro: spawned.append(coro))
        await ab.bc_go(cb, state, bot)
        await spawned[0]
        assert bot.sent == [(11, "<b>Hello</b>"), (12, "<b>Привет</b>"), (13, "<b>Привет</b>")]

        await db.set_setting("delegate_lang_enabled", "off")
        state2 = _State(
            bc_users=[11], bc_kind="text", bc_content_html="<b>Привет</b>",
            bc_preview="Привет", bc_chat_id=1, bc_message_id=1,
            bc_lang_approved=True, bc_alt_html="<b>Hello</b>", bc_alt_lang="en",
            bc_base_lang="ru",
        )
        bot2 = _Bot()
        spawned.clear()
        await ab.bc_go(_Cb("bc_go", 1), state2, bot2)
        await spawned[0]
        assert bot2.sent == [(11, "<b>Привет</b>")]

    asyncio.run(go())


def test_blocked_attempt_is_visible_and_retry_skips_the_rest(tmp_path, monkeypatch):
    _isolate(tmp_path)
    _fast_sleep(monkeypatch)
    from handlers.comms import admin_broadcasts as ab

    async def _same(_bot, _chat_id, text):
        return text

    monkeypatch.setattr(ab, "_render_broadcast", _same)
    monkeypatch.setattr("services.scheduler._render_delegate_text", _same)

    async def go():
        fast_init_db()
        await _user(1, "spb")
        await _user(2, "spb")
        state = _State(
            bc_users=[1, 2], bc_kind="text", bc_content_html="Привет",
            bc_preview="Привет", bc_chat_id=9, bc_message_id=3,
        )
        cb = _Cb("bc_go", 9)
        bot = _Bot(fail_ids={2})
        spawned = []
        monkeypatch.setattr(ab, "_spawn", lambda coro: spawned.append(coro))
        await ab.bc_go(cb, state, bot)
        await spawned[0]
        assert [chat for chat, _text in bot.sent] == [1]
        row = (await db.list_recent_broadcasts(1))[0]
        assert row["delivered"] == 1
        assert row["blocked"] == 1
        assert 2 in await db.attempt_ids_in_state(row["id"], "blocked")
        assert UNCERTAIN_OUTCOME not in (cb.message.texts[-1] or "")
        assert "заблокировала" in cb.message.texts[-1]
        callbacks = [
            button.callback_data
            for row_buttons in cb.message.markups[-1].inline_keyboard
            for button in row_buttons
        ]
        assert f"bc_retry:{row['id']}" in callbacks

        from handlers.comms import admin_broadcast_retry as retry_mod
        retry_spawned = []
        monkeypatch.setattr(retry_mod, "_spawn", lambda coro: retry_spawned.append(coro))
        bot.fail_ids.clear()
        retry_cb = _Cb(f"bc_retry:{row['id']}", 9)
        retry_cb.message.bot = bot
        await retry_mod.bc_retry(retry_cb, bot)
        await retry_spawned[0]
        # The organizer also gets a receipt in this same chat. Only the broadcast bodies count.
        bodies = [(chat, text) for chat, text in bot.sent if text == "Привет"]
        assert bodies == [(1, "Привет"), (2, "Привет")]
        assert await db.attempt_ids_in_state(row["id"], "blocked") == []

    asyncio.run(go())


def test_language_offer_does_not_replay_bulk_campaign_on_start(tmp_path, monkeypatch):
    _isolate(tmp_path)
    from handlers.reg.reg_lang import offer_language

    async def _same(_bot, _chat_id, text):
        return text

    monkeypatch.setattr("services.scheduler._render_delegate_text", _same)

    async def go():
        fast_init_db()
        await db.set_setting("delegate_lang_ask_on_start", "off")
        bid = await db.create_broadcast(9, "Привет", 1)
        await db.save_broadcast_resume(bid, {
            "audience": [4], "kind": "text", "html": "Привет", "important": False,
            "mute_skipped": 0,
        })
        await db.claim_broadcast_attempt(bid, 4)
        await db.set_broadcast_attempt(bid, 4, "blocked", "bot was blocked")
        bot = _Bot()
        message = _Msg()
        message.bot = bot
        message.from_user = _User(4)
        shown = await offer_language(message, _State(), None)
        assert shown is False
        assert bot.sent == []
        assert await db.attempt_ids_in_state(bid, "blocked") == [4]
        bot.sent.clear()
        assert await offer_language(message, _State(), None) is False
        assert bot.sent == []

    asyncio.run(go())


def test_crash_before_journal_is_not_resent(tmp_path, monkeypatch):
    _isolate(tmp_path, "crash.db")
    from services import scheduler as sched

    async def _all():
        return [1, 2]

    monkeypatch.setattr(db, "get_all_users_ids", _all)

    async def _same(_bot, _chat_id, text):
        return text

    monkeypatch.setattr(sched, "_render_delegate_text", _same)

    async def go():
        fast_init_db()
        bid = await db.create_scheduled_broadcast("hi", None, None, "2026-01-01 10:00:00", 1)
        real = sched._safe_send
        calls = {"n": 0}

        async def die_after_accept(factory, chat_id, on_permanent_failure=None):
            calls["n"] += 1
            if calls["n"] == 1:
                await factory(chat_id)
                raise RuntimeError("died before journal")
            return await real(factory, chat_id, on_permanent_failure)

        monkeypatch.setattr(sched, "_safe_send", die_after_accept)
        bot1 = _Bot()
        sched._bot = bot1
        await sched.send_scheduled_broadcast(bid)
        assert [chat for chat, _text in bot1.sent] == [1]
        row = await db.get_scheduled_broadcast(bid)
        assert row["status"] == "sending"
        log_bid = row["log_broadcast_id"]
        assert 1 in await db.attempt_ids_in_state(log_bid, "attempting")

        monkeypatch.setattr(sched, "_safe_send", real)
        from datetime import datetime, timedelta
        async with db._connect() as conn:
            old = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
            await conn.execute(
                "UPDATE scheduled_broadcasts SET sending_since = ? WHERE id = ?", (old, bid),
            )
            await conn.commit()
        assert await db.reclaim_stale_sending(sched._STALE_SENDING_MINUTES) == [bid]
        bot2 = _Bot()
        sched._bot = bot2
        await sched.send_scheduled_broadcast(bid)
        assert [chat for chat, _text in bot2.sent] == [2]
        assert 1 in await db.attempt_ids_in_state(log_bid, "uncertain")
        async with db._connect() as conn:
            cursor = await conn.execute(
                "SELECT reason FROM broadcast_attempts WHERE broadcast_id = ? AND chat_id = 1",
                (log_bid,),
            )
            reason = (await cursor.fetchone())[0]
        assert reason == UNCERTAIN_OUTCOME

    asyncio.run(go())


def test_long_mute_and_dry_run_alerts_show_full_text(tmp_path, monkeypatch):
    _isolate(tmp_path)

    async def go():
        fast_init_db()
        await _user(8, "msk")
        from handlers.user_actions import mute_broadcasts_today
        short = _Cb("bc_mute_today", 8)
        await mute_broadcasts_today(short)
        text, alert = short.answers[0]
        assert alert is True
        assert len(text) <= 200

        await db.set_setting("broadcast_mute_confirm_text", "Д" * 240)
        await db.set_daily_quiet(8, None, None)
        long_cb = _Cb("bc_mute_today", 8)
        await mute_broadcasts_today(long_cb)
        assert any(body == "Д" * 240 for body in long_cb.message.texts)
        assert ("Полный текст отправил сообщением.", False) in long_cb.answers

        from handlers.applications import admin_reject_cond as arc

        async def _rule(_rid):
            return {"id": 3, "city": None}

        async def _yes(*_a, **_k):
            return True

        async def _preview(_admin, _rule_row):
            return {"text": "О" * 220, "matched": 1}

        monkeypatch.setattr(arc, "_load_rule", _rule)
        monkeypatch.setattr(arc, "can_edit_city", _yes)
        monkeypatch.setattr(arc, "preview", _preview)
        dry = _Cb("arc_dry:3", 8)
        await arc.arc_dry(dry)
        assert any(len(body) > 200 for body in dry.message.texts)
        assert ("Полный текст отправил сообщением.", False) in dry.answers

    asyncio.run(go())
