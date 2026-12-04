"""Импорт прошлого события по ссылке на таблицу: тот же экран, что и файл базы.

Чтение таблицы подменено. Google не открывается, файл учётных данных не читается.
"""
import asyncio
from pathlib import Path

from config import config
from database import db
from handlers.cities import admin_cities
from handlers.states import SeasonImport
from tests.test_season_import_073 import (
    ADMIN_ID,
    _FakeCallback,
    _FakeMessage,
    _db_ready,
    _new_state,
    _seed_user,
    _snapshot_row,
)
from tools import import_past_delegates

EXISTING_ID = 5550001
NEW_ID = 5550002
SKIPPED_ID = 5550003
SHEET_ID = "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms"
SECRETS = (
    "Анна", "Петрова", "Борис", "Сидоров", "Вера", "Смирнова", "Глеб", "Орлов",
    "79001111111", "79002222222", "79003333333", "79004444444",
    str(EXISTING_ID), str(NEW_ID), str(SKIPPED_ID),
    "@anna_old", "@boris_new", "Тула", "Омск", "Казань",
)


def _values():
    header = ["user id", "Статус", "Телеграм", "ФИО", "Phone", "Город"]
    return [
        header,
        [str(EXISTING_ID), "Отклонено", "@anna_old", "Анна Петрова", "79001111111", "Тула"],
        [str(NEW_ID), "Принято", "@boris_new", "Борис Сидоров", "79002222222", "Омск"],
        ["", "Принято", "", "Вера Смирнова", "79003333333", "Псков"],
        [str(SKIPPED_ID), "На рассмотрении", "", "Глеб Орлов", "79004444444", "Сочи"],
    ]


def _ready(tmp_path):
    _db_ready(tmp_path)
    config.GOOGLE_CREDENTIALS_FILE = str(tmp_path / "missing-google-credentials.json")
    _seed_user(
        EXISTING_ID,
        full_name="Анна Петрова",
        city="Казань",
        phone="79001111111",
        event_city="spb",
        payment_status="paid",
        referrer_id=4242,
    )
    asyncio.run(db.add_coins(EXISTING_ID, 7, reason="было"))
    before = _snapshot_row(EXISTING_ID)
    assert before["city"] == "Казань"
    assert before["status"] == "approved"
    assert before["payment_status"] == "paid"
    return before


def _patch(monkeypatch, values, calls):
    def fake(sheet_id, tab=None):
        assert tab is None
        calls.append(sheet_id)
        if isinstance(values, Exception):
            raise values
        return values

    monkeypatch.setattr(import_past_delegates, "fetch_sheet_values", fake)


def _send(state, text):
    msg = _FakeMessage(ADMIN_ID, text=text)
    asyncio.run(state.set_state(SeasonImport.waiting_file))
    asyncio.run(admin_cities.season_import_file_invalid(msg, state))
    return msg


def _assert_no_secrets(text):
    for secret in SECRETS:
        assert secret not in (text or ""), secret


def _assert_preview(text):
    assert "Будет добавлено: <b>1</b>" in text
    assert "Уже есть: <b>1</b>" in text
    assert "не трону" in text
    assert "Пропущено строк: <b>2</b>" in text
    _assert_no_secrets(text)


def _assert_untouched(before):
    assert _snapshot_row(EXISTING_ID) == before
    assert _snapshot_row(NEW_ID) is None
    assert _snapshot_row(SKIPPED_ID) is None
    assert asyncio.run(db.get_balance(EXISTING_ID)) == 7
    total, _ = asyncio.run(db.get_stats())
    assert total == 1


def test_sheet_network_is_one_replaceable_call():
    root = Path(__file__).resolve().parents[1]
    handler = (root / "handlers" / "cities" / "admin_cities.py").read_text(encoding="utf-8")
    tool = (root / "tools" / "import_past_delegates.py").read_text(encoding="utf-8")
    assert "gspread" not in handler
    assert "service_account" not in handler
    assert tool.count("import gspread") == 1
    assert tool.count("service_account") == 1


def test_import_start_offers_file_or_sheet_link(tmp_path):
    _db_ready(tmp_path)
    state = _new_state(ADMIN_ID)
    cb = _FakeCallback("admin_season_import", ADMIN_ID)

    asyncio.run(admin_cities.season_import_start(cb, state))

    text = cb.message.sent[-1][0]
    assert "файл базы" in text
    assert "ссылку на таблицу" in text
    assert "https://docs.google.com/spreadsheets/d/" in text
    assert "user id" not in text
    assert "telegram_id" not in text
    assert asyncio.run(state.get_state()) == SeasonImport.waiting_file.state


def test_sheet_link_and_bare_id_preview_counts_without_writing(tmp_path, monkeypatch):
    before = _ready(tmp_path)
    calls = []
    _patch(monkeypatch, _values(), calls)
    state = _new_state(ADMIN_ID)
    texts = [
        f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit?usp=sharing",
        f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/",
        f"docs.google.com/spreadsheets/d/{SHEET_ID}",
        SHEET_ID,
    ]

    for text in texts:
        calls.clear()
        msg = _send(state, text)
        assert calls == [SHEET_ID], text
        _assert_preview(msg.sent[-1][0])
        assert asyncio.run(state.get_state()) == SeasonImport.naming.state
        _assert_untouched(before)


def test_sheet_confirm_adds_only_new_and_repeat_does_not_duplicate(tmp_path, monkeypatch):
    before = _ready(tmp_path)
    calls = []
    _patch(monkeypatch, _values(), calls)
    state = _new_state(ADMIN_ID)
    link = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit"

    msg = _send(state, link)
    _assert_preview(msg.sent[-1][0])
    _assert_untouched(before)

    asyncio.run(db.set_setting("event_season", "YL'26"))
    name = _FakeMessage(ADMIN_ID, text="YL'25")
    asyncio.run(admin_cities.season_import_name_step(name, state))
    _assert_no_secrets(name.sent[-1][0])
    _assert_untouched(before)

    cb = _FakeCallback("season_import_go", ADMIN_ID)
    asyncio.run(admin_cities.season_import_go(cb, state))

    assert _snapshot_row(EXISTING_ID) == before
    assert asyncio.run(db.get_balance(EXISTING_ID)) == 7
    added = _snapshot_row(NEW_ID)
    assert added is not None
    assert added["city"] == "Омск"
    assert added["status"] == "approved"
    assert added["season"] == "YL'25"
    assert added["full_name"] == "Борис Сидоров"
    assert added["payment_status"] != "paid"
    assert added["referrer_id"] is None
    assert asyncio.run(db.get_balance(NEW_ID)) == 0
    assert _snapshot_row(SKIPPED_ID) is None
    total, _ = asyncio.run(db.get_stats())
    assert total == 2
    assert any("Импортировано: 1" in (t or "") for t, _ in cb.message.sent)

    again = _send(state, link)
    repeat = again.sent[-1][0]
    assert "Будет добавлено: <b>0</b>" in repeat
    assert "Уже есть: <b>2</b>" in repeat
    assert "не трону" in repeat
    assert "Пропущено строк: <b>2</b>" in repeat
    _assert_no_secrets(repeat)
    assert _snapshot_row(EXISTING_ID) == before
    total, _ = asyncio.run(db.get_stats())
    assert total == 2

    name = _FakeMessage(ADMIN_ID, text="YL'25")
    asyncio.run(admin_cities.season_import_name_step(name, state))
    cb = _FakeCallback("season_import_go", ADMIN_ID)
    asyncio.run(admin_cities.season_import_go(cb, state))

    assert _snapshot_row(EXISTING_ID) == before
    assert asyncio.run(db.get_balance(EXISTING_ID)) == 7
    assert asyncio.run(db.get_balance(NEW_ID)) == 0
    total, _ = asyncio.run(db.get_stats())
    assert total == 2
    assert any("Импортировано: 0" in (t or "") for t, _ in cb.message.sent)


def test_sheet_cancel_writes_nothing(tmp_path, monkeypatch):
    before = _ready(tmp_path)
    _patch(monkeypatch, _values(), [])
    state = _new_state(ADMIN_ID)
    _send(state, SHEET_ID)

    msg = _FakeMessage(ADMIN_ID, text="Отмена")
    asyncio.run(admin_cities.cancel_season_import(msg, state))

    assert any("Ничего не импортировано" in (t or "") for t, _ in msg.sent)
    _assert_untouched(before)
    assert asyncio.run(state.get_state()) is None


def test_foreign_address_writes_nothing(tmp_path, monkeypatch):
    before = _ready(tmp_path)
    calls = []
    _patch(monkeypatch, _values(), calls)
    state = _new_state(ADMIN_ID)
    addresses = [
        "https://example.com/sheet",
        f"https://drive.google.com/file/d/{SHEET_ID}",
        f"https://docs.google.com/document/d/{SHEET_ID}",
    ]

    for address in addresses:
        msg = _send(state, address)
        assert msg.sent[-1][0] == "Пришлите файл базы или ссылку на таблицу Google"
        assert asyncio.run(state.get_state()) == SeasonImport.waiting_file.state

    assert calls == []
    _assert_untouched(before)

    plain = _send(state, "hello")
    assert any("документом" in (t or "") for t, _ in plain.sent)
    _assert_untouched(before)


def test_sheet_open_failure_hides_service_error(tmp_path, monkeypatch):
    before = _ready(tmp_path)
    _patch(monkeypatch, RuntimeError("403 permission PERM-TOKEN-9981"), [])
    state = _new_state(ADMIN_ID)

    msg = _send(state, f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit")

    text = msg.sent[-1][0]
    assert "не открылась" in text
    assert "Ничего не записано" in text
    assert "PERM-TOKEN-9981" not in text
    assert "403" not in text
    assert "import_rows" not in asyncio.run(state.get_data())
    assert asyncio.run(state.get_state()) == SeasonImport.waiting_file.state
    _assert_untouched(before)
