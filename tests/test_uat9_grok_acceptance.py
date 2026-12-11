"""Independent UAT replay for 261211-cub. Temporary SQLite, real handlers.

X56 — Telegram shop card: show 10, price becomes 12, old card does not charge,
the new card does, a second press does not charge again, a legacy button
without a price does not charge.

G12/G22/G42/G52 — proof types photo / pdf / link / text on the chat submit
handler and POST /app/api/submissions. A mismatch, including plain text where
the task wants something else, leaves the draft and the database as they were.

Y23 — a valid quiz preview stays unsaved; a binary file and a later bad table
must not let that preview replace the live questions.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import db, quiz_db as qdb, session_enroll_db as edb, shop_db
from handlers.forum import admin_quiz_import as quiz_import_handler
from handlers.game import shop_delegate
from handlers import user_actions
from handlers.states import GameSubmit, QuizImport
from miniapp.routers.submissions import make_part_token
from tests._dbtpl import fast_init_db
from tests._enroll38 import CITY, ready, run
from tests.test_admin_enroll_38 import FakeCallback, new_state, texts
from tests.test_admin_quiz_import_38 import DocMessage, FakeBot
from tests.test_miniapp_routes import (
    DELEGATE_ID,
    _cfg,
    _client,
    _hdr,
    _standard_seed,
    _use_tmp_db,
)

SHOP_UID = 56121101
CHAT_UID = 56121102
START_BALANCE = 30
SESSION_SECRET = "test-session-secret"
DEADLINE = "2099-06-01 12:00:00"

# G12 photo, G22 document (stored as pdf), G42 link, G52 text.
FORMATS = (
    ("G12", "photo", "photo", "📷 Скриншот/фото"),
    ("G22", "pdf", "document", "📄 PDF"),
    ("G42", "link", "link", "🔗 Ссылка"),
    ("G52", "text", "text", "✍️ Текст"),
)

VALID_QUIZ = (
    "вопрос;вариант;компетенция;баллы\n"
    "Новый вопрос;Берёт ответственность;Лидерство;4\n"
).encode("utf-8-sig")
BAD_QUIZ = (
    "вопрос;вариант;компетенция;баллы\n"
    "Новый вопрос;Берёт ответственность;Лидерство;абв\n"
).encode("utf-8")
BINARY_XLSX = b"PK\x03\x04" + bytes(range(256)) + b"\x00" * 128 + b"broken-quiz"


def _fsm(uid: int) -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=uid, user_id=uid))


def _hint(label: str) -> str:
    return f"Нужно прислать: {label}."


# ── X56 Telegram shop card ────────────────────────────────────────────────────────────


class _ShopMessage:
    def __init__(self):
        self.edits = []

    async def edit_text(self, text, parse_mode=None, reply_markup=None):
        self.edits.append((text, reply_markup))

    async def answer(self, *args, **kwargs):
        return None

    async def answer_photo(self, *args, **kwargs):
        return None


class _ShopCallback:
    def __init__(self, data: str, uid: int = SHOP_UID):
        self.data = data
        self.from_user = SimpleNamespace(id=uid, full_name="Анна")
        self.message = _ShopMessage()
        self.alerts = []
        self.bot = SimpleNamespace(send_message=self._send)

    async def _send(self, *args, **kwargs):
        return None

    async def answer(self, text=None, show_alert=False):
        self.alerts.append((text, show_alert))


def _shop_ready(tmp_path):
    config.DB_PATH = str(tmp_path / "uat9_shop.db")
    fast_init_db()
    run(db.add_user({
        "telegram_id": SHOP_UID,
        "full_name": "Анна",
        "username": "uat9_shop",
        "registration_date": "2026-01-01",
    }))
    run(db.add_coins(SHOP_UID, START_BALANCE, reason="задания", changed_by=1, source="manual"))
    run(shop_db.set_open(True))
    run(shop_db.set_reserve(True))
    return run(shop_db.add_item("Кружка", 10, None, None))


def _screen(callback: _ShopCallback):
    text, markup = callback.message.edits[-1]
    buttons = [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
        if button.callback_data and button.callback_data.startswith("shopv_go:")
    ]
    return text, buttons


def _reservations():
    return run(shop_db.list_user_reservations(SHOP_UID))


def _confirms_price(text, price, left):
    folded = text.casefold()
    assert str(price) in text
    assert str(left) in text
    assert "спиш" in folded
    assert "балл" in folded


def test_x56_old_card_does_not_charge_until_new_card_is_accepted(tmp_path):
    item = _shop_ready(tmp_path)
    state = _fsm(SHOP_UID)
    shown = _ShopCallback(f"shopv_take:{item}")
    run(shop_delegate.shop_take(shown, state))
    text, buttons = _screen(shown)
    _confirms_price(text, 10, 20)
    old_card = buttons[0]
    assert old_card.endswith(":10")
    nonce = run(state.get_data())["shopv_nonce"]
    assert old_card == f"shopv_go:{nonce}:10"

    run(shop_db.update_item(item, price=12))
    stale = _ShopCallback(old_card)
    run(shop_delegate.shop_take_go(stale, state))
    assert run(db.get_balance(SHOP_UID)) == START_BALANCE
    assert _reservations() == []
    refreshed, new_buttons = _screen(stale)
    _confirms_price(refreshed, 12, 18)
    new_card = new_buttons[0]
    assert new_card.endswith(":12") and new_card != old_card

    accepted = _ShopCallback(new_card)
    run(shop_delegate.shop_take_go(accepted, state))
    assert run(db.get_balance(SHOP_UID)) == START_BALANCE - 12
    mine = _reservations()
    assert len(mine) == 1 and mine[0]["price"] == 12
    assert "Списано 12" in accepted.message.edits[-1][0]

    for data in (new_card, old_card):
        replay = _ShopCallback(data)
        run(shop_delegate.shop_take_go(replay, state))
        assert replay.alerts[-1][0] == "Эта бронь уже выдана или отменена."
        assert run(db.get_balance(SHOP_UID)) == START_BALANCE - 12
        assert len(_reservations()) == 1


def test_x56_legacy_session_without_price_does_not_charge(tmp_path):
    item = _shop_ready(tmp_path)
    state = _fsm(SHOP_UID)
    shown = _ShopCallback(f"shopv_take:{item}")
    run(shop_delegate.shop_take(shown, state))
    _, buttons = _screen(shown)
    nonce = run(state.get_data())["shopv_nonce"]
    assert buttons[0] == f"shopv_go:{nonce}:10"
    run(shop_db.update_item(item, price=12))

    legacy = _ShopCallback(f"shopv_go:{nonce}")
    run(shop_delegate.shop_take_go(legacy, state))
    assert run(db.get_balance(SHOP_UID)) == START_BALANCE
    assert _reservations() == []
    text, buttons = _screen(legacy)
    _confirms_price(text, 12, 18)
    current = buttons[0]
    assert current.endswith(":12")

    again = _ShopCallback(f"shopv_go:{nonce}")
    run(shop_delegate.shop_take_go(again, state))
    assert again.alerts[-1][0] == "Эта бронь уже выдана или отменена."
    assert run(db.get_balance(SHOP_UID)) == START_BALANCE
    assert _reservations() == []

    accepted = _ShopCallback(current)
    run(shop_delegate.shop_take_go(accepted, state))
    assert run(db.get_balance(SHOP_UID)) == START_BALANCE - 12
    mine = _reservations()
    assert len(mine) == 1 and mine[0]["price"] == 12

    replay = _ShopCallback(current)
    run(shop_delegate.shop_take_go(replay, state))
    assert replay.alerts[-1][0] == "Эта бронь уже выдана или отменена."
    assert run(db.get_balance(SHOP_UID)) == START_BALANCE - 12
    assert len(_reservations()) == 1


# ── G12 / G22 / G42 / G52 ──────────────────────────────────────────────────────────────


class _ChatMessage:
    def __init__(self, uid, text=None, photo=None, document=None):
        self.text = text
        self.photo = photo
        self.document = document
        self.caption = None
        self.media_group_id = None
        self.from_user = SimpleNamespace(id=uid, full_name="Делегат")
        self.answers = []

    async def answer(self, text=None, reply_markup=None, **kwargs):
        self.answers.append(text)
        return SimpleNamespace(message_id=1)


class _ChatCallback:
    def __init__(self, data, uid):
        self.data = data
        self.from_user = SimpleNamespace(id=uid, full_name="Делегат")
        self.message = _ChatMessage(uid)
        self.alerts = []

    async def answer(self, text=None, show_alert=False):
        self.alerts.append((text, show_alert))


class _ChatBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, *args, **kwargs):
        self.sent.append(args)

    async def edit_message_text(self, *args, **kwargs):
        return None


def _chat_ready(tmp_path, proof: str, title: str) -> int:
    config.DB_PATH = str(tmp_path / f"uat9_chat_{title}.db")
    config.ADMIN_IDS = [1]
    fast_init_db()
    run(db.add_user({
        "telegram_id": CHAT_UID,
        "full_name": "Делегат",
        "username": "uat9_chat",
        "registration_date": "2026-01-01",
    }))
    return run(db.create_task(
        f"Сдача {title}", "Light", 5, proof, DEADLINE, None, title=title,
    ))


def _open_submit(task_id: int):
    state = _fsm(CHAT_UID)
    callback = _ChatCallback(f"mytask_submit:{task_id}", CHAT_UID)
    run(user_actions.mytask_submit_start(callback, state))
    assert run(state.get_state()) == GameSubmit.proof.state
    assert run(state.get_data())["gs_parts"] == []
    return state


def _valid_chat(kind: str) -> _ChatMessage:
    if kind == "photo":
        return _ChatMessage(CHAT_UID, photo=[SimpleNamespace(file_id="file-photo")])
    if kind == "document":
        return _ChatMessage(CHAT_UID, document=SimpleNamespace(file_id="file-doc"))
    if kind == "link":
        return _ChatMessage(CHAT_UID, text="https://example.com/proof")
    return _ChatMessage(CHAT_UID, text="вот мой ответ")


def _invalid_chat(kind: str) -> _ChatMessage:
    if kind == "text":
        return _ChatMessage(CHAT_UID, photo=[SimpleNamespace(file_id="file-photo")])
    return _ChatMessage(CHAT_UID, text="просто текст")


@pytest.mark.parametrize("case_id,proof,kind,label", FORMATS)
def test_chat_proof_format_rejects_mismatch_and_keeps_draft(tmp_path, case_id, proof, kind, label):
    task_id = _chat_ready(tmp_path, proof, case_id)
    state = _open_submit(task_id)
    bot = _ChatBot()
    rejected = _invalid_chat(kind)
    run(user_actions.receive_proof(rejected, bot, state))
    assert rejected.answers == [_hint(label)]
    assert run(state.get_data())["gs_parts"] == []
    assert run(state.get_state()) == GameSubmit.proof.state
    assert run(db.get_active_submission(task_id, CHAT_UID)) is None

    accepted = _valid_chat(kind)
    run(user_actions.receive_proof(accepted, bot, state))
    draft = run(state.get_data())["gs_parts"]
    assert [part["kind"] for part in draft] == [kind]
    assert accepted.answers == []
    assert run(db.get_active_submission(task_id, CHAT_UID)) is None

    again = _invalid_chat(kind)
    run(user_actions.receive_proof(again, bot, state))
    assert again.answers == [_hint(label)]
    assert [part["kind"] for part in run(state.get_data())["gs_parts"]] == [kind]
    assert run(db.get_active_submission(task_id, CHAT_UID)) is None

    done = _ChatCallback("gs_done", CHAT_UID)
    run(user_actions.finalize_game_submission(done, bot, state))
    assert run(state.get_state()) is None
    assert "Принято!" in done.message.answers[-1]
    saved = run(db.get_active_submission(task_id, CHAT_UID))
    assert saved is not None
    assert saved["content_type"] == ("pdf" if kind == "document" else kind)
    parts = run(db.list_submission_parts(saved["id"]))
    assert [part["kind"] for part in parts] == [kind]


@pytest.fixture
def api_client(tmp_path):
    path = _use_tmp_db(tmp_path, "uat9_api_tasks.db")
    _standard_seed()
    return _client(_cfg(path))


def _api_task(proof: str, title: str) -> int:
    deadline = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S")
    return run(db.create_task(
        f"Сдача {title}", "Light", 5, proof, deadline, None, title=title,
    ))


def _file_part(kind: str, file_id: str) -> dict:
    return {
        "kind": kind,
        "content": file_id,
        "part_token": make_part_token(SESSION_SECRET, DELEGATE_ID, kind, file_id),
    }


def _valid_api(kind: str) -> dict:
    if kind == "photo":
        return _file_part("photo", "AgACphoto")
    if kind == "document":
        return _file_part("document", "BQACdoc")
    if kind == "link":
        return {"kind": "text", "content": "https://example.com/proof"}
    return {"kind": "text", "content": "вот мой ответ"}


def _invalid_api(kind: str) -> dict:
    if kind == "text":
        return _file_part("photo", "AgACphoto")
    return {"kind": "text", "content": "просто текст"}


def _post(client, task_id: int, part: dict):
    return client.post(
        "/app/api/submissions",
        json={"task_id": task_id, "parts": [part]},
        headers=_hdr(DELEGATE_ID),
    )


@pytest.mark.parametrize("case_id,proof,kind,label", FORMATS)
def test_api_proof_format_rejects_mismatch_and_keeps_rows(
    api_client, case_id, proof, kind, label,
):
    task_id = _api_task(proof, case_id)
    rejected = _post(api_client, task_id, _invalid_api(kind))
    assert rejected.status_code == 400, rejected.text
    body = rejected.json()
    assert body["reason"] == "wrong_proof"
    assert body["hint"] == _hint(label)
    assert run(db.get_active_submission(task_id, DELEGATE_ID)) is None
    assert run(db.list_unprocessed_miniapp_outbox()) == []

    accepted = _post(api_client, task_id, _valid_api(kind))
    assert accepted.status_code == 200, accepted.text
    assert "Принято!" in accepted.json()["accepted_text"]
    saved = run(db.get_active_submission(task_id, DELEGATE_ID))
    assert saved is not None
    assert saved["content_type"] == ("pdf" if kind == "document" else kind)
    parts = run(db.list_submission_parts(saved["id"]))
    assert [part["kind"] for part in parts] == [kind]
    outbox = run(db.list_unprocessed_miniapp_outbox())
    assert len(outbox) == 1 and outbox[0]["kind"] == "submission_created"


# ── Y23 quiz import ────────────────────────────────────────────────────────────────────


def _unsaved_preview(tmp_path):
    ready(tmp_path, "uat9_quiz.db")
    run(edb.create_competency(CITY, "Лидерство"))
    quiz = run(qdb.get_or_create_quiz(CITY))
    run(qdb.create_question(quiz["id"], "Старый вопрос"))
    quiz = run(qdb.get_or_create_quiz(CITY))
    state = new_state()
    run(quiz_import_handler.prog_qzimp(FakeCallback("prog_qzimp:msk"), state))
    assert run(state.get_state()) == QuizImport.waiting_file.state
    preview = DocMessage(len(VALID_QUIZ))
    run(quiz_import_handler.prog_qzimp_file(preview, state, FakeBot(VALID_QUIZ)))
    assert "1 вопрос" in preview.answers_sent[0]
    assert "Будет заменено" in preview.answers_sent[0]
    assert "✅ Применить" in texts(preview.answer_markups[0])
    assert [row["text"] for row in run(qdb.list_questions(quiz["id"]))] == ["Старый вопрос"]
    assert run(state.get_data())["questions"][0]["text"] == "Новый вопрос"
    return state, quiz


def _send_replacement(state, raw: bytes):
    message = DocMessage(len(raw))
    try:
        run(quiz_import_handler.prog_qzimp_file(message, state, FakeBot(raw)))
    except Exception as exc:
        pytest.fail(
            f"quiz import raised {type(exc).__name__} instead of answering: {exc}"
        )
    assert message.answers_sent, "the file must get an actionable reply, not silence"
    reply = message.answers_sent[-1]
    assert reply.strip()
    assert "Тест обновлён" not in reply
    markup = message.answer_markups[-1]
    assert markup is None or "✅ Применить" not in texts(markup)
    assert run(state.get_state()) == QuizImport.waiting_file.state
    assert not run(state.get_data()).get("questions")
    return reply


def _apply_leaves_saved_quiz(state, quiz):
    version = quiz["content_version"]
    callback = FakeCallback("prog_qzapply:msk")
    run(quiz_import_handler.prog_qzapply(callback, state))
    assert [row["text"] for row in run(qdb.list_questions(quiz["id"]))] == ["Старый вопрос"]
    assert run(qdb.get_or_create_quiz(CITY))["content_version"] == version
    edited = callback.message.text_edited or ""
    assert "Тест обновлён" not in edited
    assert "Новый вопрос" not in edited


def test_y23_binary_after_unsaved_preview_does_not_apply(tmp_path):
    state, quiz = _unsaved_preview(tmp_path)
    reply = _send_replacement(state, BINARY_XLSX)
    assert any(token in reply.casefold() for token in ("ошиб", "csv", "таблиц", "не замен", "исправ"))
    _apply_leaves_saved_quiz(state, quiz)


def test_y23_bad_replacement_cannot_apply_previous_preview(tmp_path):
    state, quiz = _unsaved_preview(tmp_path)
    reply = _send_replacement(state, BAD_QUIZ)
    assert "абв" in reply
    assert "ничего не заменено" in reply
    _apply_leaves_saved_quiz(state, quiz)
