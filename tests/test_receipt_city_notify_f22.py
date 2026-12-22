"""F22: уведомление о чеке не отдаёт личность плательщика менеджеру другого города.

Штатный вход — загрузка PDF. Транспорт фальшивый: бот только запоминает исходящие.
Имена и номера синтетические. Подписи городов в журнал не пишутся.
"""
import asyncio
from collections import Counter
from types import SimpleNamespace

from config import config
from database import db
from domain.settings.schema import SETTINGS_SCHEMA
from handlers import payment as pay_mod
from tests._dbtpl import fast_init_db

OWNER = 220001
HOME_MGR = 220002
OTHER_MGR = 220003
HOME = "spb"
OTHER = "msk"
RECEIPT_REPLY = SETTINGS_SCHEMA["payment_receipt_received_text"]["default"]


def _ready(tmp_path):
    config.DB_PATH = str(tmp_path / "receipt-city-f22.db")
    fast_init_db()
    config.ADMIN_IDS = [OWNER]
    pay_mod._last_receipt_upload.clear()


def _enable_cities():
    asyncio.run(db.set_setting("event_city_enabled", "on"))


def _staff():
    asyncio.run(db.add_staff(HOME_MGR, "reg_manager", OWNER))
    asyncio.run(db.set_staff_city(HOME_MGR, HOME))
    asyncio.run(db.add_staff(OTHER_MGR, "reg_manager", OWNER))
    asyncio.run(db.set_staff_city(OTHER_MGR, OTHER))


class _Doc:
    def __init__(self, file_id):
        self.file_id = file_id
        self.mime_type = "application/pdf"
        self.file_size = 2048


class _User:
    def __init__(self, uid):
        self.id = uid


class _Bot:
    def __init__(self, fail_ids=()):
        self.sent = []
        self.fail_ids = set(fail_ids)

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        if chat_id in self.fail_ids:
            raise RuntimeError("transport down")
        self.sent.append((chat_id, text))


class _Msg:
    def __init__(self, uid, file_id, bot):
        self.from_user = _User(uid)
        self.document = _Doc(file_id)
        self.bot = bot
        self.answers = []

    async def answer(self, text, parse_mode=None, reply_markup=None):
        self.answers.append(text)


class _State:
    def __init__(self):
        self.cleared = False

    async def clear(self):
        self.cleared = True


def _seed(payer, event_city, name):
    asyncio.run(db.add_user({
        "telegram_id": payer,
        "full_name": name,
        "event_city": event_city,
        "registration_date": "2026-12-02",
    }))


def _upload(payer, event_city, name, bot=None, file_id=None):
    """Один штатный PDF. Возвращает бота и состояние участника после вызова."""
    bot = bot or _Bot()
    file_id = file_id or f"file-{payer}"
    _seed(payer, event_city, name)
    before = asyncio.run(db.get_user(payer))
    msg = _Msg(payer, file_id, bot)
    state = _State()
    asyncio.run(pay_mod.process_receipt_document(msg, state))
    after = asyncio.run(db.get_user(payer))
    grouped = {}
    for uid, text in bot.sent:
        grouped.setdefault(uid, []).append(text)
    return {
        "before_status": before.get("payment_status"),
        "status": after.get("payment_status"),
        "file_id": after.get("receipt_file_id"),
        "expected_file": file_id,
        "reply": msg.answers,
        "cleared": state.cleared,
        "sent": bot.sent,
        "grouped": grouped,
        "recipients": set(grouped),
        "bot": bot,
        "payer": payer,
        "name": name,
    }


def _blob(grouped, uid):
    return "\n".join(grouped.get(uid, []))


def test_recipient_sets_for_two_cities_owner_and_unknown(tmp_path):
    """Два города, владелец и неизвестный город: чужой менеджер не видит личность."""
    _ready(tmp_path)
    _enable_cities()
    _staff()

    home = _upload(221101, HOME, "F22HomePayer")
    assert home["before_status"] != "receipt_sent"
    assert home["status"] == "receipt_sent"
    assert home["file_id"] == home["expected_file"]
    assert home["reply"] == [RECEIPT_REPLY]
    assert home["cleared"] is True
    assert home["recipients"] == {OWNER, HOME_MGR}
    assert Counter(uid for uid, _ in home["sent"]) == {OWNER: 1, HOME_MGR: 1}
    assert "F22HomePayer" in _blob(home["grouped"], OWNER)
    assert "F22HomePayer" in _blob(home["grouped"], HOME_MGR)
    assert "F22HomePayer" not in _blob(home["grouped"], OTHER_MGR)

    away = _upload(221102, OTHER, "F22AwayPayer")
    assert away["status"] == "receipt_sent"
    assert away["reply"] == [RECEIPT_REPLY]
    assert away["recipients"] == {OWNER, OTHER_MGR}
    assert "F22AwayPayer" in _blob(away["grouped"], OWNER)
    assert "F22AwayPayer" in _blob(away["grouped"], OTHER_MGR)
    assert "F22AwayPayer" not in _blob(away["grouped"], HOME_MGR)
    assert str(221102) not in _blob(away["grouped"], HOME_MGR)

    for payer, city in ((221103, None), (221104, "no-such-city")):
        name = f"F22Hidden{payer}"
        hidden = _upload(payer, city, name)
        assert hidden["status"] == "receipt_sent"
        assert hidden["file_id"] == hidden["expected_file"]
        assert hidden["reply"] == [RECEIPT_REPLY]
        assert hidden["recipients"] == {OWNER}
        note = _blob(hidden["grouped"], OWNER)
        assert name not in note
        assert str(payer) not in note
        assert len(hidden["sent"]) == 1


def test_cities_off_keeps_standard_delivery(tmp_path):
    _ready(tmp_path)
    _staff()
    done = _upload(221201, HOME, "F22OpenPayer")
    assert done["recipients"] == {OWNER, HOME_MGR, OTHER_MGR}
    assert Counter(uid for uid, _ in done["sent"]) == {OWNER: 1, HOME_MGR: 1, OTHER_MGR: 1}
    for uid in (OWNER, HOME_MGR, OTHER_MGR):
        assert "F22OpenPayer" in _blob(done["grouped"], uid)
    assert done["status"] == "receipt_sent"
    assert done["reply"] == [RECEIPT_REPLY]


def test_empty_filter_fallback_hides_identity(tmp_path):
    """Фильтр города пуст — сообщение не теряется, но личность в него не попадает."""
    _ready(tmp_path)
    _enable_cities()
    config.ADMIN_IDS = []
    asyncio.run(db.add_staff(OTHER_MGR, "reg_manager", None))
    asyncio.run(db.set_staff_city(OTHER_MGR, OTHER))

    done = _upload(221301, HOME, "F22FallbackPayer")
    assert done["status"] == "receipt_sent"
    assert done["reply"] == [RECEIPT_REPLY]
    assert done["recipients"] == {OTHER_MGR}
    note = _blob(done["grouped"], OTHER_MGR)
    assert "F22FallbackPayer" not in note
    assert str(221301) not in note
    assert len(done["sent"]) == 1
    assert "Новый чек оплаты" in note


def test_transport_failure_keeps_receipt_and_reply(tmp_path):
    _ready(tmp_path)
    _enable_cities()
    _staff()
    done = _upload(221401, HOME, "F22DownPayer", bot=_Bot(fail_ids={OWNER, HOME_MGR}))
    assert done["sent"] == []
    assert done["status"] == "receipt_sent"
    assert done["file_id"] == done["expected_file"]
    assert done["reply"] == [RECEIPT_REPLY]


def test_one_failed_recipient_does_not_drop_the_other(tmp_path):
    _ready(tmp_path)
    _enable_cities()
    _staff()
    done = _upload(221501, HOME, "F22PartialPayer", bot=_Bot(fail_ids={OWNER}))
    assert done["recipients"] == {HOME_MGR}
    assert "F22PartialPayer" in _blob(done["grouped"], HOME_MGR)
    assert done["status"] == "receipt_sent"
    assert done["reply"] == [RECEIPT_REPLY]
    assert len(done["sent"]) == 1


def test_double_tap_does_not_duplicate_and_next_upload_is_single(tmp_path, monkeypatch):
    _ready(tmp_path)
    _enable_cities()
    _staff()
    started_at = now = 100.0
    monkeypatch.setattr(pay_mod, "time", SimpleNamespace(monotonic=lambda: now))
    payer = 221601
    bot = _Bot()
    first = _upload(payer, HOME, "F22RepeatPayer", bot=bot, file_id="file-repeat-1")
    assert first["recipients"] == {OWNER, HOME_MGR}
    assert len(bot.sent) == 2

    for elapsed in (0.001, 2.9999):
        now = started_at + elapsed
        msg = _Msg(payer, f"file-repeat-ignored-{elapsed}", bot)
        state = _State()
        asyncio.run(pay_mod.process_receipt_document(msg, state))
        assert len(bot.sent) == 2
        assert msg.answers == [SETTINGS_SCHEMA["payment_receipt_rate_limited_text"]["default"]]
        assert not state.cleared
    stayed = asyncio.run(db.get_user(payer))
    assert stayed["receipt_file_id"] == "file-repeat-1"
    assert stayed["payment_status"] == "receipt_sent"

    now = started_at + 3.0
    msg2 = _Msg(payer, "file-repeat-2", bot)
    state2 = _State()
    asyncio.run(pay_mod.process_receipt_document(msg2, state2))
    after = asyncio.run(db.get_user(payer))
    assert after["receipt_file_id"] == "file-repeat-2"
    assert after["payment_status"] == "receipt_sent"
    assert state2.cleared is True
    assert msg2.answers == [RECEIPT_REPLY]
    counts = Counter(uid for uid, _ in bot.sent)
    assert counts == {OWNER: 2, HOME_MGR: 2}
    assert all("F22RepeatPayer" in text for _uid, text in bot.sent)


def test_owner_who_also_holds_the_role_gets_one_copy(tmp_path):
    _ready(tmp_path)
    _enable_cities()
    _staff()
    asyncio.run(db.add_staff(OWNER, "reg_manager", OWNER))
    asyncio.run(db.set_staff_city(OWNER, HOME))
    done = _upload(221701, HOME, "F22OncePayer")
    assert done["recipients"] == {OWNER, HOME_MGR}
    assert Counter(uid for uid, _ in done["sent"]) == {OWNER: 1, HOME_MGR: 1}
    assert "F22OncePayer" not in _blob(done["grouped"], OTHER_MGR)
