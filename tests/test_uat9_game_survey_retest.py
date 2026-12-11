"""Повтор UAT-9: принятая карточка, PDF по метаданным файла, маска числового имени,
кто видит свободный ответ анкеты, сезон в плитке чата, честный answer_full.

pytest-asyncio нет: async через asyncio.run(), БД — временный SQLite.
"""
from __future__ import annotations

import asyncio
import inspect

import httpx

from database import db
from database import survey_db as sdb
from domain.game.labels import profile_display_name, proof_types_label
from domain.game.proof import file_family, part_matches_proof
from handlers import user_actions as ua_mod
from handlers.states import GameSubmit
from miniapp import telegram_api
from miniapp.routers import submissions as upload_mod
from services.comms import survey_report
from services.comms import surveys as sv
from services.comms.broadcast_preview import skip_counts
from services.scheduler import send_wave_results
from services.telegram_alert import answer_full
from shared.survey_visibility import SURVEY_ANSWER_VISIBILITY
from tests._paths import REPO_ROOT
from tests.test_arrival_stats_260924 import _user
from tests.test_broadcast_mute_system_isolation_260924 import (
    _ALLOWED_OWNERS,
    _ALWAYS_FILES,
    _NOTICE_OWNERS,
)
from tests.test_dashboard_chat_260914 import (
    SPB_CHAT_ID,
    _seed as chat_seed,
    _use_tmp_db as chat_db,
)
from tests.test_dashboard_forum_stats_260926 import SEASON, _ready, _seed_cities
from tests.test_dashboard_polls_261028 import (
    _block,
    _deliver,
    _exec,
    _progress,
    _run,
    _survey,
)
from tests.test_gamification_delegate_phase9 import (
    FakeBot,
    FakeDocument,
    FakeMessage,
    _db_ready,
    _gs_done,
    _seed_delegate,
    _seed_task,
    _start_submission,
)
from tests.test_miniapp_routes import DELEGATE_ID, GAME_MANAGER_ID, _hdr
from tests.test_miniapp_submissions import _file_part, _submit, _upload
from tests.test_uat9_game_261211 import _app, _web_task

from dashboard import chat_rating
from dashboard import db as dash_db
from dashboard.queries import Scope, chat_not_joined, chat_overview, chat_who_breakdown

REASON = "не тот скрин"
CURRENT = "YL 26/2"
PAST = "YL 26/1"
NOTE = SURVEY_ANSWER_VISIBILITY


class _Doc:
    def __init__(self, file_id, mime_type=None, file_name=None):
        self.file_id = file_id
        self.mime_type = mime_type
        self.file_name = file_name


class _Tg:
    """Bot API-заглушка: у каждого файла свой file_id, чтобы метаданные не затирали друг друга."""

    def __init__(self):
        self.n = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.n += 1
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "sendPhoto":
            result = {"message_id": self.n, "photo": [{"file_id": f"photo-{self.n}"}]}
        else:
            result = {"message_id": self.n, "document": {"file_id": f"doc-{self.n}"}}
        return httpx.Response(200, json={"ok": True, "result": result})


class _Out:
    def __init__(self, boom=False):
        self.sent = []
        self.boom = boom

    async def answer(self, text, **kwargs):
        if self.boom:
            raise RuntimeError("telegram down")
        self.sent.append(text)


class _Cb:
    def __init__(self, message):
        self.message = message
        self.alerts = []

    async def answer(self, text=None, show_alert=False):
        self.alerts.append((text, show_alert))


class _State:
    def __init__(self, data):
        self.data = data

    async def get_data(self):
        return self.data


def _wire(monkeypatch) -> _Tg:
    api = _Tg()
    monkeypatch.setattr(
        telegram_api, "_make_client",
        lambda cfg, timeout: httpx.AsyncClient(transport=httpx.MockTransport(api.handler)),
    )
    return api


def _chat_doc(task_id, doc):
    state, started = _start_submission(task_id)
    message = FakeMessage(document=doc)
    asyncio.run(ua_mod.receive_proof(message, FakeBot(), state))
    return state, started, message


# ── A: принятая сдача после старого отказа ───────────────────────────────────

def test_web_approved_card_keeps_the_decision_and_the_old_rejection(tmp_path):
    client = _app(tmp_path)
    task_id = _web_task("photo", title="Стенд")
    rejected = _run(db.create_submission(
        task_id, DELEGATE_ID, "photo", "первая", "2026-08-01 10:00:00",
    ))
    assert _run(db.claim_submission(
        rejected, GAME_MANAGER_ID, "rejected", reject_reason=REASON,
    )) is True
    approved = _run(db.create_submission(
        task_id, DELEGATE_ID, "photo", "вторая", "2026-08-02 10:00:00",
    ))
    assert _run(db.claim_submission(
        approved, GAME_MANAGER_ID, "approved", coins_awarded=4,
    )) is True
    stored = _run(db.get_submission(approved))
    assert stored["status"] == "approved" and stored["coins_awarded"] == 4
    assert _run(db.count_rejected_submissions(task_id, DELEGATE_ID)) == 1

    card = client.get(f"/app/api/tasks/{task_id}", headers=_hdr(DELEGATE_ID))
    assert card.status_code == 200, card.text
    body = card.json()
    assert body["status"] == "approved"
    assert "принято" in body["status_line"] and "+4" in body["status_line"]
    assert "принято" in body["card_text"] and "+4" in body["card_text"]
    assert "Статус: новое" not in body["card_text"]
    assert REASON not in body["card_text"]
    assert body.get("reject_reason") in (None, "")
    row = next(
        item for item in client.get("/app/api/tasks", headers=_hdr(DELEGATE_ID)).json()["items"]
        if item["id"] == task_id
    )
    assert row["status"] == "approved"
    assert _run(db.get_submission(rejected))["status"] == "rejected"


# ── A: PDF по mime/имени, картинка документом, старый file_id ────────────────

def test_file_family_trusts_mime_over_the_extension():
    assert file_family("application/pdf", "notes.zip") == "other"
    assert file_family("image/jpeg", "report.pdf") == "image"
    assert file_family("application/zip", "notes.zip") == "other"
    assert file_family(None, None) is None
    assert part_matches_proof("pdf", "document", mime="application/zip", filename="a.zip") is False
    assert part_matches_proof("pdf", "document") is True
    assert part_matches_proof("photo", "document", mime="image/webp", filename="a.webp") is True
    assert part_matches_proof("", "document", mime="application/zip", filename="a.zip") is True


def test_chat_pdf_label_rejects_a_known_non_pdf_and_keeps_a_bare_file_id(tmp_path):
    _db_ready(tmp_path)
    _seed_delegate()
    assert asyncio.run(proof_types_label("pdf")) == "📄 PDF"
    assert asyncio.run(proof_types_label("")) == "не важно"
    task_id = _seed_task(proof_type="pdf", deadline_at="2026-12-31 23:59:00")

    state, started, message = _chat_doc(task_id, _Doc("zip-1", "application/zip", "notes.zip"))
    assert any("PDF" in (row[0] or "") for row in started.message.answers)
    assert message.answers[-1][0].startswith("Нужно прислать:")
    assert "PDF" in message.answers[-1][0]
    assert asyncio.run(state.get_data()).get("gs_parts") in (None, [])
    assert asyncio.run(state.get_state()) == GameSubmit.proof
    assert asyncio.run(db.list_all_submissions()) == []

    picture = _chat_doc(task_id, _Doc("pic-1", "image/jpeg", "report.pdf"))
    assert picture[2].answers[-1][0].startswith("Нужно прислать:")
    assert asyncio.run(picture[0].get_data()).get("gs_parts") in (None, [])

    conflict = _chat_doc(task_id, _Doc("zip-2", "application/pdf", "notes.zip"))
    assert asyncio.run(conflict[0].get_data()).get("gs_parts") in (None, [])
    ok, _started, _message = _chat_doc(task_id, _Doc("pdf-1", "application/pdf", "notes.pdf"))
    assert [p["kind"] for p in asyncio.run(ok.get_data())["gs_parts"]] == ["document"]

    bare, _started, _message = _chat_doc(
        _seed_task(proof_type="pdf", text="второй pdf", deadline_at="2026-12-31 23:59:00"),
        FakeDocument("legacy-file"),
    )
    done = _gs_done(bare)
    assert "Принято!" in done.message.answers[-1][0]
    rows = asyncio.run(db.list_all_submissions())
    stored = asyncio.run(db.list_submission_parts(rows[-1]["id"]))
    assert [p["kind"] for p in stored] == ["document"]


def test_chat_picture_document_matches_photo_without_becoming_a_photo(tmp_path):
    _db_ready(tmp_path)
    _seed_delegate()
    task_id = _seed_task(proof_type="photo", deadline_at="2026-12-31 23:59:00")
    state, _started, _message = _chat_doc(task_id, _Doc("img-1", "image/jpeg", "shot.jpg"))
    parts = asyncio.run(state.get_data())["gs_parts"]
    assert parts[0]["kind"] == "document"
    assert parts[0]["mime"] == "image/jpeg"
    done = _gs_done(state)
    assert "Принято!" in done.message.answers[-1][0]
    stored = asyncio.run(db.list_submission_parts(
        asyncio.run(db.list_all_submissions())[0]["id"],
    ))
    assert [p["kind"] for p in stored] == ["document"]

    free = _seed_task(proof_type="", text="любой файл", deadline_at="2026-12-31 23:59:00")
    any_state, _started, _message = _chat_doc(free, _Doc("zip-2", "application/zip", "a.zip"))
    assert [p["kind"] for p in asyncio.run(any_state.get_data())["gs_parts"]] == ["document"]


def test_miniapp_upload_record_decides_pdf_not_the_client_json(tmp_path, monkeypatch):
    _wire(monkeypatch)
    client = _app(tmp_path)
    pdf_task = _web_task("pdf", title="PDF")
    any_task = _web_task("", title="Любой")
    photo_task = _web_task("photo", title="Фото")
    assert "mime" not in upload_mod.PartIn.model_fields
    assert "filename" not in upload_mod.PartIn.model_fields

    zip_up = _upload(client, DELEGATE_ID, b"PK\x03\x04", name="notes.zip", ctype="application/zip")
    assert zip_up.status_code == 200, zip_up.text
    lied = dict(zip_up.json())
    lied["mime"] = "application/pdf"
    lied["filename"] = "real.pdf"
    refused = _submit(client, DELEGATE_ID, pdf_task, [lied])
    assert refused.status_code == 400
    assert refused.json()["reason"] == "wrong_proof"
    assert _run(db.list_all_submissions()) == []
    accepted_any = _submit(client, DELEGATE_ID, any_task, [zip_up.json()])
    assert accepted_any.status_code == 200, accepted_any.text

    from tests.test_certificate_markup_57 import _template

    disguised = _upload(client, DELEGATE_ID, b"PK\x03\x04", name="notes.pdf", ctype="application/pdf")
    refused = _submit(client, DELEGATE_ID, pdf_task, [disguised.json()])
    assert refused.status_code == 400 and refused.json()["reason"] == "wrong_proof"
    pdf_named_zip = _upload(client, DELEGATE_ID, _template(), name="notes.zip", ctype="application/pdf")
    assert pdf_named_zip.status_code == 200, pdf_named_zip.text
    ok = _submit(client, DELEGATE_ID, pdf_task, [pdf_named_zip.json()])
    assert ok.status_code == 200, ok.text
    stored = _run(db.list_submission_parts(ok.json()["submission_id"]))
    assert [p["kind"] for p in stored] == ["document"]

    webp = _upload(client, DELEGATE_ID, b"RIFF", name="shot.webp", ctype="image/webp")
    assert webp.json()["kind"] == "document"
    photo = _submit(client, DELEGATE_ID, photo_task, [webp.json()])
    assert photo.status_code == 200, photo.text
    photo_parts = _run(db.list_submission_parts(photo.json()["submission_id"]))
    assert [p["kind"] for p in photo_parts] == ["document"]

    jpeg_pdf = _upload(client, DELEGATE_ID, b"\xff\xd8", name="report.pdf", ctype="image/jpeg")
    assert jpeg_pdf.json()["kind"] == "photo"
    not_pdf = _submit(client, DELEGATE_ID, _web_task("pdf", title="ещё PDF"), [jpeg_pdf.json()])
    assert not_pdf.status_code == 400 and not_pdf.json()["reason"] == "wrong_proof"

    legacy = _submit(client, DELEGATE_ID, _web_task("pdf", title="старый файл"), [
        _file_part(DELEGATE_ID, "document", "legacy-no-meta"),
    ])
    assert legacy.status_code == 200, legacy.text


# ── A: числовой ник в профиле и рейтинге чата ────────────────────────────────

def test_profile_hides_a_numeric_name_the_same_way_as_the_board(tmp_path):
    client = _app(tmp_path)

    def show(full, username, first="Тест"):
        _run(_exec(
            "UPDATE users SET full_name = ?, username = ? WHERE telegram_id = ?",
            (full, username, DELEGATE_ID),
        ))
        resp = client.get("/app/api/profile", headers=_hdr(DELEGATE_ID, first_name=first))
        assert resp.status_code == 200, resp.text
        return resp.json()["display_name"]

    assert show("424890", "nick") == "nick"
    assert show("424890", "@nick") == "@nick"
    assert show("User 900100", "424890") == "User 900100"
    assert show("Участник 59", "424890") == "Участник 59"
    assert show("424890", "424890") == "Тест"
    assert show("@424890", None) == "Тест"
    assert show("424890", "424890", first="900100") == "Привет!"
    assert profile_display_name("900", "900", "900", "Привет!") == "Привет!"
    assert profile_display_name(None, None, None, "Привет!") == "Привет!"


def test_chat_rating_does_not_print_a_numeric_nick(tmp_path):
    path = chat_db(tmp_path, "uat9_rating_mask.db")

    async def seed():
        async with db._connect() as conn:
            await conn.executemany(
                "INSERT INTO chat_usernames (telegram_id, username, first_name, updated_at) "
                "VALUES (?, ?, ?, '2026-01-01 00:00:00')",
                [
                    (1, "424890", "424890"),
                    (2, None, "User 900100"),
                    (3, "424890", "User 900100"),
                    (4, "@424890", "@900100"),
                ],
            )
            await conn.execute(
                "INSERT INTO users (telegram_id, username, full_name) VALUES (2, 'nick', 'x')",
            )
            await conn.commit()

    asyncio.run(seed())
    with dash_db.read_conn(path) as conn:
        names = chat_rating.display_names(conn, [1, 2, 3, 4])
    assert names[1] == "без ника"
    assert names[2] == "@nick"
    assert names[3] == "User 900100"
    assert names[4] == "без ника"
    wave = inspect.getsource(ua_mod._wave_rating_screen)
    assert "public_participant_name(row.get('name'), None)" in wave
    winners = inspect.getsource(send_wave_results)
    assert "public_participant_name(winner_names.get(int(w['user_id'])), None)" in winners


# ── B: кто видит свободный ответ ─────────────────────────────────────────────

def _question(qtype, **kw):
    base = {
        "id": 7, "qtype": qtype, "text": "Как дела?", "required": 1,
        "options": [], "rows": [], "scale_lo": None, "scale_hi": None,
        "na_label": None, "max_choices": None,
    }
    base.update(kw)
    return base


def test_free_text_says_who_can_see_it_before_the_answer():
    assert "аноним" not in NOTE.lower()
    text, _kb = sv.render_question(_question("text", text="Что улучшить?"), number=1, total=1)
    assert text.index(NOTE) < text.index("Напиши ответ одним сообщением.")
    more, _kb = sv.render_more_prompt(
        _question("single", options=[{"t": "Поезд", "more": "Какой?"}, {"t": "Автобус"}]), 0,
    )
    assert more.index(NOTE) < more.index("Напиши ответ одним сообщением.")
    preview = "\n".join(sv.render_survey_preview(
        {"title": "Анкета", "intro_text": "", "outro_text": ""},
        [
            _question("text", id=1, text="Что улучшить?"),
            _question("single", id=2, options=[{"t": "Поезд", "more": "Какой?"}]),
            _question("single", id=3, options=[{"t": "Да", "more": None}]),
            _question("scale", id=4, scale_lo="плохо", scale_hi="хорошо"),
        ],
    ))
    assert preview.count(NOTE) == 2
    assert "аноним" not in preview.lower()
    forum = (REPO_ROOT / "dashboard/templates/forum.html").read_text(encoding="utf-8")
    assert "{% if p.anonymous %}" in forum
    assert "{% if p.visibility_note %}" in forum
    assert forum.index("{% if p.anonymous %}") < forum.index("{% if p.visibility_note %}")


def test_free_text_extract_and_sheet_stay_inside_the_organizer_city(tmp_path):
    _ready(tmp_path)
    _run(_user(11, city="spb"))
    _run(_user(12, city="msk"))
    _run(_user(14, city="spb"))
    _run(_exec("UPDATE users SET event_city = NULL WHERE telegram_id = 14"))
    pid, questions = _run(_survey("Кто видит"))
    for uid in (11, 12, 14):
        _run(_progress(pid, uid, "done"))
    _run(sdb.upsert_survey_answer(pid, 11, questions["text"], "", "видно в спб"))
    _run(sdb.upsert_survey_answer(pid, 12, questions["text"], "", "секрет москвы"))
    _run(sdb.upsert_survey_answer(pid, 14, questions["text"], "", "без города"))

    scope = ("spb", ())
    page, _pages = _run(survey_report.render_text_answers_page(
        pid, questions["text"], 0, city_scope=scope,
    ))
    assert "видно в спб" in page
    assert "секрет москвы" not in page and "без города" not in page
    assert "Тест 11" not in page and "аноним" not in page.lower()

    headers, rows = _run(survey_report.build_survey_sheet(pid, city_scope=scope))
    assert headers[:6] == survey_report.SHEET_HEADERS_HEAD
    assert {row[1] for row in rows} == {11}
    flat = " ".join(str(cell) for row in rows for cell in row)
    assert "видно в спб" in flat and "секрет москвы" not in flat
    _all_headers, everyone = _run(survey_report.build_survey_sheet(pid))
    assert {row[1] for row in everyone} == {11, 12, 14}
    assert survey_report.survey_sheet_title(pid) == f"Опрос {pid}"
    titled = survey_report.survey_sheet_title(pid, scope)
    assert titled == f"Опрос {pid} spb"


def test_dashboard_survey_extract_is_named_and_city_bound(tmp_path):
    _ready(tmp_path)
    _run(_seed_cities())
    _run(_user(11, city="spb"))
    _run(_user(12, city="msk"))
    pid, questions = _run(_survey("После форума"))
    _run(_deliver(pid, [11, 12]))
    _run(_progress(pid, 11, "done"))
    _run(_progress(pid, 12, "done"))
    _run(sdb.upsert_survey_answer(pid, 11, questions["text"], "", "видно в спб"))
    _run(sdb.upsert_survey_answer(pid, 12, questions["text"], "", "секрет москвы"))

    block = _block(Scope(city="spb", season=SEASON))
    item = block["items"][0]
    assert item["kind_label"] == "Анкета"
    assert item["anonymous"] is False
    assert item["visibility_note"] == NOTE
    assert "аноним" not in item["visibility_note"].lower()
    texts = [piece["text"] for question in item["questions"] for piece in question["texts"]]
    assert texts == ["видно в спб"]
    assert "full_name" not in item and "username" not in item


# ── C: «одобрено» чата — выбранный сезон и город чата ────────────────────────

def test_chat_approved_count_excludes_another_season(tmp_path):
    path = chat_db(tmp_path, "uat9_chat_season.db")
    chat_seed(
        cities=[("msk", "Москва", 1, 0), ("spb", "Санкт-Петербург", 1, 1)],
        settings={"event_season": CURRENT},
        users=[
            {"telegram_id": 101, "full_name": "А", "status": "approved", "event_city": "spb",
             "season": None, "approved_at": "2026-02-01 10:00:00"},
            {"telegram_id": 102, "full_name": "Б", "status": "approved", "event_city": "spb",
             "season": CURRENT, "approved_at": "2026-02-02 10:00:00"},
            {"telegram_id": 103, "full_name": "В", "status": "approved", "event_city": "spb",
             "season": PAST, "approved_at": "2026-01-01 10:00:00"},
            {"telegram_id": 104, "full_name": "Г", "status": "approved", "event_city": "msk",
             "season": CURRENT, "approved_at": "2026-02-03 10:00:00"},
        ],
        chat_members=[
            {"chat_id": SPB_CHAT_ID, "telegram_id": 101, "status": "member", "source": "test",
             "updated_at": "2026-03-01 12:00:00"},
            {"chat_id": SPB_CHAT_ID, "telegram_id": 103, "status": "member", "source": "test",
             "updated_at": "2026-03-02 12:00:00"},
        ],
    )
    chat = {"city": "spb", "chat_id": SPB_CHAT_ID, "title": "СПб", "label": "СПб"}
    with dash_db.read_conn(path) as conn:
        current = chat_overview(conn, Scope(), chat)
        past = chat_overview(conn, Scope(season=PAST), chat)
        missing = chat_not_joined(conn, Scope(), chat)
        who = {row["key"]: row for row in chat_who_breakdown(conn, Scope(), chat)["rows"]}
    assert current == {"approved": 2, "in_chat": 1, "not_in_chat": 1, "unknown_members": 0}
    assert past == {"approved": 1, "in_chat": 1, "not_in_chat": 0, "unknown_members": 0}
    assert [row["telegram_id"] for row in missing] == [102]
    assert who["approved_here"]["count"] == 1
    assert who["approved_other"]["count"] == 1
    assert who["approved_other"]["label"] == "Одобрены, но другой город или сезон"
    page = (REPO_ROOT / "dashboard/templates/chat.html").read_text(encoding="utf-8")
    assert "Другие сезоны в эти числа не входят" in page
    assert "текущий сезон" in page and "город чата" in page


# ── D: answer_full и узкий список заглушки ───────────────────────────────────

def test_answer_full_does_not_claim_a_send_that_did_not_happen():
    short = "я" * 200
    out = _Out()
    cb = _Cb(out)
    asyncio.run(answer_full(cb, short))
    assert out.sent == []
    assert cb.alerts == [(short, True)]

    long = "я" * 201
    ok_out = _Out()
    ok = _Cb(ok_out)
    asyncio.run(answer_full(ok, long))
    assert ok_out.sent == [long]
    assert len(ok.alerts) == 1
    ack, shown = ok.alerts[0]
    assert shown is False and "отправил" in ack and "не доставился" not in ack

    failed = _Cb(_Out(boom=True))
    asyncio.run(answer_full(failed, long))
    text, shown = failed.alerts[0]
    assert shown is True and len(text) <= 200
    assert text.startswith("Полный текст не доставился. ")
    assert "я" in text and "отправил" not in text and text.endswith("…")

    missing = _Cb(None)
    asyncio.run(answer_full(missing, None))
    assert missing.alerts == [("", True)]
    asyncio.run(answer_full(missing, long))
    fallback, shown = missing.alerts[-1]
    assert shown is True and len(fallback) <= 200
    assert "не доставился" in fallback and "отправил" not in fallback


def test_broadcast_preview_counts_broadcast_mutes_only(monkeypatch):
    seen = []

    async def blocked(kind, now):
        seen.append(kind)
        return {11, 12}

    monkeypatch.setattr("services.comms.broadcast_preview.notice_blocked_ids", blocked)
    will, mute_n, dropped = asyncio.run(skip_counts(
        _State({"bc_scope_dropped": 2, "bc_important": False}), [11, 13, 12],
    ))
    assert (will, mute_n, dropped) == (1, 2, 2)
    assert seen == ["broadcasts"]

    seen.clear()
    will, mute_n, dropped = asyncio.run(skip_counts(
        _State({"bc_important": True, "bc_scope_dropped": 1}), [11, 12],
    ))
    assert (will, mute_n, dropped) == (2, 0, 1)
    assert seen == []

    preview = "services/comms/broadcast_preview.py"
    assert preview in _NOTICE_OWNERS
    assert preview not in _ALLOWED_OWNERS
    assert preview not in _ALWAYS_FILES
    personal = (REPO_ROOT / "services/applications/application_effects.py").read_text(encoding="utf-8")
    assert "broadcast_preview" not in personal
    assert "notice_blocked_ids" not in personal
