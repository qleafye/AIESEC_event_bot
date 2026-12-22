import asyncio
import sqlite3
import sys
from contextlib import closing
from importlib import import_module
from types import ModuleType, SimpleNamespace

import pytest

from config import config
from dashboard.polls_block import polls_block
from dashboard.queries import Scope
from database import db, survey_db
from handlers.settings.admin_settings_history import export_history_text
from services.comms import msp_stats, survey_nudge, survey_report
from services.infra import miniapp_outbox
from services.sheets import sheets
from tests.test_polls_260822 import ADMIN_ID, FakeBot, _cb, _ready, _state
from tests.test_roles_phase8 import _flat_callback_data
from tests.test_survey_nudge_46 import _arrive

OWNER, CITY_OWNER, BROADCASTER = 901, 902, 903
SEASON = "Конференция <27>"
PAST = "Конференция 26"
FORMULA = "=1+2"
MSP_MODULE = "services.comms.msp_forms"


@pytest.fixture
def meetup(tmp_path, monkeypatch):
    _ready(tmp_path)
    try:
        import_module(MSP_MODULE)
    except ModuleNotFoundError as exc:
        if exc.name != MSP_MODULE:
            raise
        isolated = True
    else:
        isolated = False

    async def setup():
        await db.set_setting("event_type", "conference")
        await db.set_setting("event_season", f"  {SEASON}  ")
        await db.set_setting("google_sheet_id", "synthetic_msp_test_sheet")
        await db.add_staff(OWNER, "owner", added_by=ADMIN_ID)
        await db.add_staff(CITY_OWNER, "owner", added_by=ADMIN_ID, city="msk")
        await db.add_staff(BROADCASTER, "broadcast_manager", added_by=ADMIN_ID)
        pid = await survey_db.create_survey_draft("Регистрация на выборы", ADMIN_ID)
        ordinary = await survey_db.create_survey_draft("Обычная анкета", ADMIN_ID)
        qid = await survey_db.add_survey_question(
            pid, "multi", "Какие направления хотите поддержать? Выберите все подходящие.",
            options=[{"t": "А", "more": "Почему?"}, {"t": "Б", "more": None}],
        )
        table = await survey_db.add_survey_question(pid, "table", "Оценки", rows=["Зал", "Еда"])
        comment = await survey_db.add_survey_question(pid, "text", "Пожелания")
        await db.set_poll_status(pid, "open")
        await db.set_poll_status(ordinary, "open")
        async with db._connect() as conn:
            async with conn.execute(
                "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'msp_forms'"
            ) as cur:
                forms_schema = await cur.fetchone()
            if forms_schema is None:
                await conn.execute(
                    "CREATE TABLE msp_forms (poll_id INTEGER PRIMARY KEY, season TEXT NOT NULL, "
                    "created_by INTEGER NOT NULL, created_at TEXT NOT NULL)"
                )
            await conn.execute(
                "INSERT INTO msp_forms (poll_id, season, created_by, created_at) VALUES (?, ?, ?, '2026-12-22')",
                (pid, SEASON, ADMIN_ID),
            )
            submitted = "2026-12-20"
            await conn.executemany(
                "INSERT INTO users (telegram_id, vk_id, full_name, event_city, season, "
                "registration_date, status, payment_status) VALUES (?, ?, ?, 'msk', ?, ?, ?, ?)",
                [
                    (101, None, "Имя одного", SEASON, submitted, "approved", "paid"),
                    (102, None, "Имя второго", SEASON, submitted, "pending", "not_paid"),
                    (103, None, "Прошлый делегат", PAST, submitted, "approved", "paid"),
                    (104, None, "Автор черновика", SEASON, submitted, "approved", "receipt_sent"),
                    (105, None, "Отклонённая заявка", SEASON, submitted, "rejected", "not_paid"),
                    (106, None, "Пустой профиль", SEASON, None, "approved", "paid"),
                    (107, None, "Без сезона", None, submitted, "approved", "paid"),
                    (None, 108, "Заявка ВКонтакте", SEASON, submitted, "approved", "not_paid"),
                ],
            )
            await conn.commit()
        for uid in (101, 103, 104, 110):
            await survey_db.start_survey_progress(pid, uid, qid)
            if uid != 104:
                await survey_db.finish_survey(pid, uid, qid)
        await survey_db.upsert_survey_answer(pid, 110, qid, "", [0, 1])
        await survey_db.upsert_survey_answer(pid, 110, qid, "m0", "Свой ответ")
        await survey_db.upsert_survey_answer(pid, 110, table, "r0", 4)
        await survey_db.upsert_survey_answer(pid, 110, table, "r1", 0)
        await survey_db.upsert_survey_answer(pid, 110, comment, "", FORMULA)
        await survey_db.upsert_survey_answer(pid, 104, comment, "", "Черновой текст")
        return pid, ordinary, qid, comment

    if isolated:
        module = ModuleType(MSP_MODULE)

        async def is_msp(poll_id):
            async with db._connect() as conn:
                async with conn.execute("SELECT 1 FROM msp_forms WHERE poll_id = ?", (poll_id,)) as cur:
                    return await cur.fetchone() is not None

        async def active_msp():
            if await db.get_setting("event_type") != "conference":
                return None
            season = (await db.get_setting("event_season") or "").strip()
            async with db._connect() as conn:
                async with conn.execute(
                    "SELECT p.id FROM msp_forms f JOIN polls p ON p.id = f.poll_id "
                    "WHERE f.season = ? AND p.status = 'open'", (season,),
                ) as cur:
                    row = await cur.fetchone()
                    return row[0] if row else None

        module.is_msp = is_msp
        module.active_msp = active_msp
        monkeypatch.setitem(sys.modules, module.__name__, module)

    return SimpleNamespace(ids=asyncio.run(setup()))


def _click(data, uid=OWNER, bot=None):
    return _cb(data, _state(uid), bot or FakeBot(), user_id=uid)[1]


def test_current_and_archived_msp_cards_use_submissions_and_people(meetup):
    pid, ordinary, _, _ = meetup.ids
    card = _click(f"poll_card:{pid}").message
    assert "Конференция &lt;27&gt; · Регистрация открыта" in card.text
    assert "Зарегистрированы на выборы: 3" in card.text and "Черновики: 1" in card.text
    assert "Анкеты конференции: 5" in card.text
    assert "Одобрены: 3 · оплаты подтверждены: 1" in card.text
    assert "Оба мероприятия: 1" in card.text and "Уникальных людей: 7" in card.text
    assert "Имя одного" not in card.text
    callbacks = _flat_callback_data(card.markup)
    assert f"poll_export:{pid}" in callbacks
    assert f"poll_close:{pid}" not in callbacks and f"poll_del:{pid}" not in callbacks
    bootstrap_card = _click(f"poll_card:{pid}", ADMIN_ID).message
    bootstrap_callbacks = _flat_callback_data(bootstrap_card.markup)
    assert f"poll_close:{pid}" in bootstrap_callbacks and f"poll_del:{pid}" not in bootstrap_callbacks
    asyncio.run(db.set_poll_status(pid, "closed"))
    assert "Регистрация закрыта" in _click(f"poll_card:{pid}").message.text

    asyncio.run(db.set_setting("event_season", "Конференция 28"))
    archive = _click(f"poll_card:{pid}").message
    assert "Архив прошлого сезона" in archive.text and "Зарегистрированы на выборы: 3" in archive.text
    assert "Анкеты конференции:" not in archive.text and "Оба мероприятия:" not in archive.text
    assert f"poll_export:{pid}" in _flat_callback_data(archive.markup)

    asyncio.run(db.set_setting("event_type", "forum"))
    assert _click(f"poll_card:{pid}").message.text is None
    assert _click(f"poll_export:{pid}:yes").answers[-1][1]
    assert "Начали: 0 · Закончили: 0" in _click(f"poll_card:{ordinary}").message.text


def test_scope_and_rights_protect_list_card_results_and_sheet(meetup):
    pid, ordinary, _, comment = meetup.ids
    for uid in (CITY_OWNER, BROADCASTER):
        listing = _click("admin_polls", uid).message
        assert f"poll_card:{pid}" not in _flat_callback_data(listing.markup)
        assert f"poll_card:{ordinary}" in _flat_callback_data(listing.markup)
        for callback in (f"poll_card:{pid}", f"poll_export:{pid}", f"poll_export:{pid}:yes",
                         f"psv_res:{pid}:0", f"psv_txt:{comment}:0"):
            denied = _click(callback, uid)
            assert denied.answers[-1][1] and denied.message.edit_calls == 0

    async def enter_city():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting(f"admin_city__{OWNER}", "msk")

    asyncio.run(enter_city())
    assert _click(f"poll_export:{pid}:yes").answers[-1][1]
    asyncio.run(db.set_setting(f"admin_city__{OWNER}", "*"))
    assert "Зарегистрированы на выборы: 3" in _click(f"poll_card:{pid}").message.text
    asyncio.run(db.set_setting("role_caps_owner", "stats"))
    denied = _click(f"poll_export:{pid}:yes")
    assert denied.message.edit_calls == 0 and not denied.message.answers


def test_export_confirm_refresh_and_audit_use_real_sheet_writer(meetup, monkeypatch):
    pid, _, qid, _ = meetup.ids
    title = f"Выборы МСП {pid} · {SEASON}"
    writes = []
    added_rows = []
    added_cols = []

    def write(**kwargs):
        assert len(kwargs["values"]) <= ws.row_count
        assert all(len(row) <= ws.col_count for row in kwargs["values"])
        writes.append(kwargs)

    def add_rows(amount):
        added_rows.append(amount)
        ws.row_count += amount

    def add_cols(amount):
        added_cols.append(amount)
        ws.col_count += amount

    ws = SimpleNamespace(
        clear=lambda: None, update=write, row_count=4, col_count=2, add_rows=add_rows, add_cols=add_cols,
    )
    book = SimpleNamespace(worksheet=lambda name: ws if name == title else pytest.fail(name))
    client = SimpleNamespace(open_by_key=lambda key: book if key == "synthetic_msp_test_sheet" else pytest.fail(key))
    monkeypatch.setattr(sheets, "_gspread_client", lambda: client)

    ask = _click(f"poll_export:{pid}")
    assert _flat_callback_data(ask.message.markup) == [f"poll_export:{pid}:yes", f"poll_card:{pid}"]
    assert "Конференция &lt;27&gt;" in ask.message.text
    _click(f"poll_card:{pid}")  # Отмена
    assert not writes
    done = _click(f"poll_export:{pid}:yes")
    assert "Завершённых регистраций: 3" in done.message.answers[-1][0]
    assert writes[0]["value_input_option"] == "RAW"
    headers, *rows = writes[0]["values"]
    assert "Город из профиля" in headers and "поддержать? Выберите все подходящие." in headers[6]
    assert {row[1] for row in rows} == {101, 103, 110}
    no_profile = next(row for row in rows if row[1] == 110)
    assert no_profile[2:6] == ["", "", "", "Зарегистрирован на выборы"]
    assert no_profile[6:] == ["А; Б", "Свой ответ", "4", "Не могу оценить", FORMULA]
    assert added_rows == [] and added_cols == [len(headers) - 2]

    asyncio.run(survey_db.finish_survey(pid, 104, qid))
    asyncio.run(db.set_poll_status(pid, "closed"))
    asyncio.run(db.set_setting("event_season", "Конференция 28"))
    repeated = _click(f"poll_export:{pid}:yes")
    assert "Завершённых регистраций: 4" in repeated.message.answers[-1][0]
    assert {row[1] for row in writes[1]["values"][1:]} == {101, 103, 104, 110}
    assert added_rows == [1] and added_cols == [len(headers) - 2]
    assert "Конференция &lt;27&gt;" in repeated.message.answers[-1][0]

    def disconnected(**kwargs):
        raise OSError("synthetic transport failure")

    ws.update = disconnected
    failure = _click(f"poll_export:{pid}:yes")
    assert "Не удалось подтвердить выгрузку" in failure.message.answers[-1][0]
    asyncio.run(db.set_setting("role_caps_owner", "stats"))
    assert not _click(f"poll_export:{pid}:yes").message.answers

    async def audit_rows():
        async with db._connect() as conn:
            async with conn.execute(
                "SELECT admin_id, setting_key, outcome FROM staff_audit WHERE action = 'export' ORDER BY id"
            ) as cur:
                return await cur.fetchall()

    assert asyncio.run(audit_rows()) == [
        (OWNER, f"msp_survey_sheet:{pid}", outcome) for outcome in ("success", "success", "unknown")
    ]
    history = asyncio.run(export_history_text())
    assert f"Таблица выборов МСП · анкета №{pid}" in history
    assert "Таблица обновлена" in history and "Результат записи в таблицу неизвестен" in history


def test_sheet_title_distinguishes_seasons_and_fits_the_grid_api():
    assert survey_report.msp_sheet_title(11, "МСП [2027]/Весна: *Москва*") == "Выборы МСП 11 · МСП 2027 Весна Москва"
    assert survey_report.msp_sheet_title(12, "МСП 2028").endswith("МСП 2028")
    assert len(survey_report.msp_sheet_title(12, "Сезон " * 50)) <= 100


def test_dashboard_hides_msp_even_with_recorded_deliveries(meetup):
    pid, ordinary, _, _ = meetup.ids
    for poll_id in (pid, ordinary):
        asyncio.run(db.record_poll_message(poll_id, 104, None, 1, True))
    with sqlite3.connect(config.DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        for scope in (Scope(), Scope(city="msk")):
            block = polls_block(conn, scope)
            assert [item["title"] for item in block["items"]] == ["Обычная анкета"]


def test_msp_is_absent_from_arrival_reminders_even_in_a_queued_job(meetup):
    pid, ordinary, _, _ = meetup.ids
    bot = FakeBot()

    async def check_queue():
        for poll_id in (pid, ordinary):
            await db.record_poll_message(poll_id, 104, None, 1, True)
        await _arrive(104)
        assert await survey_nudge.nudge_ids(ordinary) == [104]
        assert await survey_nudge.nudge_ids(pid) == []
        assert {item["id"] for item in (await survey_nudge.screen(OWNER))["surveys"]} == {ordinary}
        assert not (await survey_nudge.invite_decision(OWNER, pid, confirm=True))["ok"]
        await miniapp_outbox._handle_row(bot, "survey_nudge", {"admin_id": OWNER, "poll_id": pid})
        assert await survey_nudge.send_nudge(bot, await db.get_poll(pid), [104]) == (0, 0)

    asyncio.run(check_queue())
    card = _click(f"poll_card:{pid}", bot=bot).message
    assert f"psv_nudge:{pid}" not in _flat_callback_data(card.markup)
    assert f"psv_nudge:{ordinary}" in _flat_callback_data(_click(f"poll_card:{ordinary}").message.markup)
    for prefix in ("psv_nudge", "psv_nudge_go"):
        assert "Рассылки" in _click(f"{prefix}:{pid}", bot=bot).answers[-1][0]
    assert not bot.sent_messages and not bot.sent_polls


def test_missing_classifier_preserves_closed_archive_and_owner_rights(meetup, monkeypatch):
    pid, ordinary, _, comment = meetup.ids
    monkeypatch.setitem(sys.modules, MSP_MODULE, None)

    active_card = _click(f"poll_card:{pid}").message
    callbacks = _flat_callback_data(active_card.markup)
    assert "Регистрация недоступна" in active_card.text
    assert f"psv_link:{pid}" not in callbacks
    assert f"psv_nudge:{pid}" not in callbacks
    assert "Рассылки" in _click(f"psv_nudge_go:{pid}").answers[-1][0]
    asyncio.run(db.set_poll_status(pid, "closed"))
    assert "Регистрация закрыта" in _click(f"poll_card:{pid}").message.text
    asyncio.run(db.set_setting("event_season", "Конференция 28"))

    assert asyncio.run(msp_stats.is_msp_survey(pid))
    assert not asyncio.run(msp_stats.is_msp_survey(ordinary))
    assert f"poll_card:{pid}" in _flat_callback_data(_click("admin_polls_closed").message.markup)
    archive = _click(f"poll_card:{pid}").message
    assert "Архив прошлого сезона" in archive.text and "Зарегистрированы на выборы: 3" in archive.text
    assert "Анкеты конференции:" not in archive.text
    assert FORMULA in _click(f"psv_txt:{comment}:0").message.text
    for uid in (CITY_OWNER, BROADCASTER):
        closed = _click("admin_polls_closed", uid).message
        assert f"poll_card:{pid}" not in _flat_callback_data(closed.markup)
        assert _click(f"psv_txt:{comment}:0", uid).answers[-1][1]
        assert _click(f"poll_export:{pid}:yes", uid).answers[-1][1]
        assert "Начали: 0 · Закончили: 0" in _click(f"poll_card:{ordinary}", uid).message.text

    written = []

    async def transport(title, headers, rows, **kwargs):
        written.append((title, len(rows), kwargs))
        return len(rows)

    monkeypatch.setattr(sheets, "sync_named_worksheet", transport)
    _click(f"poll_export:{ordinary}", BROADCASTER)
    _click(f"poll_export:{pid}:yes", OWNER)
    assert written == [
        (f"Опрос {ordinary}", 0, {}),
        (f"Выборы МСП {pid} · {SEASON}", 3, {"expand_grid": True}),
    ]


def test_legacy_schema_without_msp_table_is_an_ordinary_poll(tmp_path, monkeypatch):
    path = tmp_path / "old-polls.db"
    monkeypatch.setattr(config, "DB_PATH", str(path))
    monkeypatch.setitem(sys.modules, MSP_MODULE, None)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE polls (id INTEGER PRIMARY KEY, kind TEXT)")
        conn.execute("INSERT INTO polls VALUES (1, 'survey')")
        conn.commit()
    assert not asyncio.run(msp_stats.is_msp_survey(1))
