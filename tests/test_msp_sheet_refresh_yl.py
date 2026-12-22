import asyncio
from unittest.mock import create_autospec

import gspread
import pytest
from gspread.http_client import HTTPClient

from config import config
from services.sheets import sheets


TITLE = "Выборы МСП 42 · Сезон"
SHEET_ID = "synthetic_msp_refresh_sheet"
PRIVATE_ERROR = "synthetic private answer in a transport error"


class Worksheet:
    def __init__(self, rows, cols):
        self.row_count = rows
        self.col_count = cols
        self.cells = {}
        self.calls = []
        self.fail = None
        self.payload = None

    def request(self, name):
        self.calls.append(name)
        if name == self.fail:
            raise OSError(PRIVATE_ERROR)

    def get(self, *, value_render_option):
        self.request("read")
        assert value_render_option == "FORMULA"
        result = []
        for (r, c), value in sorted(self.cells.items()):
            while len(result) <= r:
                result.append([])
            result[r].extend([""] * (c + 1 - len(result[r])))
            result[r][c] = value
        return result

    def add_rows(self, amount):
        self.request("rows")
        self.row_count += amount

    def add_cols(self, amount):
        self.request("cols")
        self.col_count += amount

    def update(self, *, range_name, values, value_input_option):
        self.request("write")
        assert range_name == "A1" and value_input_option == "RAW"
        assert len(values) <= self.row_count
        assert all(len(row) <= self.col_count for row in values)
        self.payload = values
        for r, row in enumerate(values):
            for c, value in enumerate(row):
                if value == "":
                    self.cells.pop((r, c), None)
                elif value is not None:  # JSON null is skipped by Sheets
                    self.cells[r, c] = value


class Workbook:
    def __init__(self):
        self.ws = None

    def open_by_key(self, key):
        assert key == SHEET_ID
        return self

    def worksheet(self, title):
        assert title == TITLE
        if self.ws is None:
            raise gspread.WorksheetNotFound(title)
        return self.ws

    def add_worksheet(self, *, title, rows, cols):
        assert title == TITLE and self.ws is None
        self.ws = Worksheet(rows, cols)
        return self.ws


@pytest.fixture
def book(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "synthetic.db"))
    monkeypatch.setattr(config, "GOOGLE_SHEET_ID", SHEET_ID)
    monkeypatch.setattr(config, "GOOGLE_CREDENTIALS_FILE", "synthetic")
    workbook = Workbook()
    monkeypatch.setattr(sheets, "_gspread_client", lambda: workbook)
    return workbook


def refresh(headers, rows):
    return asyncio.run(sheets.sync_named_worksheet(TITLE, headers, rows, expand_grid=True))


def test_new_export_and_shrink_to_headers_only(book):
    assert refresh(["Имя", "Ответ"], [["первый"], ["второй", "", "=1+2", "", "хвост"]]) == 2
    ws = book.ws
    assert ws.calls == ["cols", "write"]
    assert ws.cells[2, 2] == "=1+2"

    ws.calls.clear()
    assert refresh(["Имя"], []) == 0
    assert ws.calls == ["read", "write"]
    assert ws.payload == [["Имя", ""], [""], [""] * 5]
    assert ws.cells == {(0, 0): "Имя"}


def test_gspread_sends_explicit_blanks_and_raw_to_values_api(book):
    transport = create_autospec(HTTPClient, instance=True)
    book.ws = gspread.Worksheet(
        book,
        {"title": TITLE, "sheetId": 1, "gridProperties": {"rowCount": 1000, "columnCount": 26}},
        spreadsheet_id=SHEET_ID, client=transport,
    )
    transport.values_get.return_value = {
        "range": f"'{TITLE}'!A1:C3", "majorDimension": "ROWS",
        "values": [["id", "Ответ", "Конец"], [1], [2, "хвост"]],
    }

    assert refresh(["Имя"], [["=literal"]]) == 1
    transport.values_get.assert_called_once()
    transport.values_update.assert_called_once()
    request = transport.values_update.call_args
    assert request.kwargs["params"]["valueInputOption"] == "RAW"
    assert request.kwargs["body"]["values"] == [["Имя", "", ""], ["=literal"], ["", ""]]
    transport.values_clear.assert_not_called()


@pytest.mark.parametrize("failure", ["read", "rows", "cols", "write"])
def test_failed_replacement_preserves_six_rows_and_retry_replaces_them(book, failure, caplog):
    ws = book.ws = Worksheet(rows=6, cols=4)
    assert refresh(["id", "Ответ"], [[n, f"ответ {n}"] for n in range(1, 6)]) == 5
    first = ws.cells.copy()
    ws.fail = failure
    ws.calls.clear()
    new_rows = [[1, None, "=1+1", "", "новая колонка"]] + [[n] for n in range(2, 7)]
    assert refresh(["id"], new_rows) == -1
    stages = ["read", "rows", "cols", "write"]
    assert ws.calls == stages[:stages.index(failure) + 1]
    assert ws.cells == first
    assert PRIVATE_ERROR not in caplog.text

    ws.fail = None
    assert refresh(["id"], new_rows) == 6
    assert ws.cells == {
        (0, 0): "id", (1, 2): "=1+1", (1, 4): "новая колонка",
        **{(n, 0): n for n in range(1, 7)},
    }
