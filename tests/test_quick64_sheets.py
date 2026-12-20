"""Архив восстановления не участвует в поиске и удалении. Другая шапка анкеты с тем же id
не разрешает вторую строку."""
import asyncio

import gspread
import pytest

from config import config
import services.sheets.sheets as sheets

ARCHIVE = "Архив 20261220-110511 СПб"
NEW = ["ID Telegram", "Имя", "Возраст"]
OLD = ["ID Telegram", "Имя"]


class _Ws:
    def __init__(self, title, rows):
        self.title = title
        self.rows = [list(r) for r in rows]
        self.deleted: list[int] = []
        self.updates: list = []
        self.spreadsheet = None

    def row_values(self, n):
        if n < 1 or n > len(self.rows):
            return []
        return list(self.rows[n - 1])

    def col_values(self, n):
        return [row[n - 1] if len(row) >= n else "" for row in self.rows]

    def delete_rows(self, idx):
        self.deleted.append(idx)

    def update(self, values, range_name, value_input_option=None):
        self.updates.append((values, range_name))


class _Book:
    def __init__(self, tabs):
        self._tabs = dict(tabs)
        for ws in self._tabs.values():
            ws.spreadsheet = self

    def worksheet(self, title):
        if title not in self._tabs:
            raise gspread.WorksheetNotFound(title)
        return self._tabs[title]

    def worksheets(self):
        return list(self._tabs.values())


class _Client:
    def __init__(self, book):
        self._book = book

    def open_by_key(self, _key):
        return self._book

    def set_timeout(self, _timeout):
        return None


def _run(coro):
    return asyncio.run(coro)


def _enable(monkeypatch, book):
    monkeypatch.setattr(sheets._sheet_target, "sheets_enabled", lambda: True)
    monkeypatch.setattr(sheets._sheet_target, "sheet_id", lambda: "fake-id")
    monkeypatch.setattr(config, "GOOGLE_CREDENTIALS_FILE", "fake.json")
    monkeypatch.setattr(sheets.gspread, "service_account", lambda filename: _Client(book))


@pytest.fixture(autouse=True)
def _reset():
    sheets._reset_sheet_cache()
    sheets._row_ambiguous_alert_at.clear()
    yield
    sheets._reset_sheet_cache()
    sheets._row_ambiguous_alert_at.clear()


def test_archive_title_is_exact_generated_name():
    assert sheets.is_generated_archive_title(ARCHIVE)
    assert sheets.is_generated_archive_title("Архив 20261220-110511 СПб Акция")
    assert not sheets.is_generated_archive_title("Архив СПб")
    assert not sheets.is_generated_archive_title("Архив 20261220-110511")
    assert not sheets.is_generated_archive_title("Архив 2026-12-20 110511 СПб")
    assert not sheets.is_generated_archive_title("Архив " + "1" * 90)


def test_archive_is_hidden_from_titles_and_not_deleted(monkeypatch):
    archive = _Ws(ARCHIVE, [["", ""], ["ID Telegram", "Имя"], ["123", "Анна"]])
    live = _Ws("СПб", [NEW, ["9", "Борис", "21"]])
    near = _Ws("Архив СПб", [NEW, ["4", "Вера", "20"]])
    _enable(monkeypatch, _Book({ARCHIVE: archive, "СПб": live, "Архив СПб": near}))

    assert _run(sheets.list_worksheet_titles()) == ["СПб", "Архив СПб"]
    assert _run(sheets.find_rows_by_id(ARCHIVE, 123)) is None
    assert _run(sheets.delete_all_rows_by_id(ARCHIVE, 123)) == "not_found_tab"
    assert _run(sheets.delete_row_by_id(ARCHIVE, 123)) == "not_found_tab"
    assert archive.deleted == []
    assert archive.rows[2][0] == "123"
    assert _run(sheets.find_rows_by_id("СПб", 9)) == [2]


def test_different_registration_header_blocks_second_row(monkeypatch):
    target = _Ws("Москва", [NEW])
    old = _Ws("СПб", [OLD, ["123", "Анна"]])
    archive = _Ws(ARCHIVE, [NEW, ["123", "Анна", "22"]])
    service = _Ws("Незавершённые", [["ID Telegram", "Username"], ["123", "ann"]])
    book = _Book({"Москва": target, "СПб": old, ARCHIVE: archive, "Незавершённые": service})
    _enable(monkeypatch, book)
    monkeypatch.setattr(sheets, "_get_sheet", lambda: target)

    async def _service():
        return {"Незавершённые"}

    alerts: list[str] = []

    async def _alert(text):
        alerts.append(text)

    monkeypatch.setattr(sheets, "_service_tab_titles", _service)
    monkeypatch.setattr(sheets, "_send_admin_alert", _alert)

    result = _run(sheets.update_row_by_id("Москва", 123, ["123", "Анна", "22"], NEW))

    assert result is True
    assert target.updates == []
    assert old.updates == []
    assert archive.updates == []
    assert service.updates == []
    assert alerts and "СПб" in alerts[0]
    assert "другой шапкой" in alerts[0]
    assert "нескольких вкладках" not in alerts[0]
    assert ARCHIVE not in alerts[0]
    assert "Незавершённые" not in alerts[0]


def test_missing_id_on_other_header_still_not_found(monkeypatch):
    target = _Ws("Москва", [NEW])
    old = _Ws("СПб", [OLD, ["999", "Анна"]])
    _enable(monkeypatch, _Book({"Москва": target, "СПб": old}))
    monkeypatch.setattr(sheets, "_get_sheet", lambda: target)

    async def _service():
        return set()

    monkeypatch.setattr(sheets, "_service_tab_titles", _service)
    assert _run(sheets.update_row_by_id("Москва", 123, ["123", "Анна", "22"], NEW)) is False
    assert old.updates == []


def test_service_title_read_failure_still_blocks_conflicting_header(monkeypatch):
    target = _Ws("Москва", [NEW])
    old = _Ws("СПб", [OLD, ["123", "Анна"]])
    _enable(monkeypatch, _Book({"Москва": target, "СПб": old}))
    monkeypatch.setattr(sheets, "_get_sheet", lambda: target)

    async def _service():
        return None

    alerts: list[str] = []

    async def _alert(text):
        alerts.append(text)

    monkeypatch.setattr(sheets, "_service_tab_titles", _service)
    monkeypatch.setattr(sheets, "_send_admin_alert", _alert)

    assert _run(sheets.update_row_by_id("Москва", 123, ["123", "Анна", "22"], NEW)) is True
    assert old.updates == []
    assert alerts and "СПб" in alerts[0] and "другой шапкой" in alerts[0]


def test_inconsistent_and_compatible_tabs_refuse_write(monkeypatch):
    target = _Ws("Москва", [NEW])
    old = _Ws("СПб", [OLD, ["123", "Анна"]])
    same = _Ws("Казань", [NEW, ["123", "Анна", "21"]])
    book = _Book({"Москва": target, "СПб": old, "Казань": same})
    _enable(monkeypatch, book)
    monkeypatch.setattr(sheets, "_get_sheet", lambda: target)

    async def _service():
        return set()

    monkeypatch.setattr(sheets, "_service_tab_titles", _service)
    assert _run(sheets.update_row_by_id("Москва", 123, ["123", "Анна", "22"], NEW)) is True
    assert old.updates == []
    assert same.updates == []
    assert target.updates == []


def test_service_tab_with_same_id_does_not_block_append(monkeypatch):
    target = _Ws("Москва", [NEW])
    service = _Ws("Незавершённые", [["ID Telegram", "Username"], ["123", "ann"]])
    _enable(monkeypatch, _Book({"Москва": target, "Незавершённые": service}))
    monkeypatch.setattr(sheets, "_get_sheet", lambda: target)

    async def _service():
        return {"Незавершённые"}

    alerts: list[str] = []

    async def _alert(text):
        alerts.append(text)

    monkeypatch.setattr(sheets, "_service_tab_titles", _service)
    monkeypatch.setattr(sheets, "_send_admin_alert", _alert)

    assert _run(sheets.update_row_by_id("Москва", 123, ["123", "Анна", "22"], NEW)) is False
    assert alerts == []
    assert service.updates == []


def test_same_registration_header_still_updates_other_tab(monkeypatch):
    target = _Ws("Москва", [NEW])
    old = _Ws("СПб", [NEW, ["123", "Анна", "21"]])
    archive = _Ws(ARCHIVE, [NEW, ["123", "Анна", "21"]])
    book = _Book({"Москва": target, "СПб": old, ARCHIVE: archive})
    _enable(monkeypatch, book)
    monkeypatch.setattr(sheets, "_get_sheet", lambda: target)

    async def _service():
        return set()

    monkeypatch.setattr(sheets, "_service_tab_titles", _service)
    row = ["123", "Анна", "22"]
    assert _run(sheets.update_row_by_id("Москва", 123, row, NEW)) is True
    assert old.updates
    assert archive.updates == []
    assert target.updates == []
