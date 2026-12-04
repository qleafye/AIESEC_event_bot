"""Повтор append после ошибки не пишет вторую строку, если первая уже легла на лист.

Лист подменён. Сеть и файл учётных данных не используются.
"""
import asyncio

from config import config
import services.sheets.sheets as sheets


class _FakeSheet:
    def __init__(self, *, fail_writes=True, read_error=None):
        self.rows = [["ID Telegram"]]
        self.appends = 0
        self.reads = 0
        self.fail_writes = fail_writes
        self.read_error = read_error

    def append_row(self, data, value_input_option=None):
        self.rows.append(list(data))
        self.appends += 1
        if self.fail_writes:
            raise RuntimeError("google accepted, client saw an error")

    def col_values(self, col):
        self.reads += 1
        if self.read_error is not None:
            raise self.read_error
        if col != 1:
            raise AssertionError(col)
        return [row[0] if row else "" for row in self.rows]


def _bind(monkeypatch, sheet):
    monkeypatch.setattr(config, "GOOGLE_SHEET_ID", "fake-id")
    monkeypatch.setattr(config, "GOOGLE_CREDENTIALS_FILE", "fake-creds.json")

    async def fast_sleep(_delay):
        return None

    monkeypatch.setattr(sheets.asyncio, "sleep", fast_sleep)
    monkeypatch.setattr(sheets, "_get_sheet", lambda: sheet)

    def no_client():
        raise AssertionError("файл учётных данных и сеть не нужны")

    monkeypatch.setattr(sheets, "_gspread_client", no_client)


def test_append_retry_sees_landed_id_and_does_not_write_a_second_row(monkeypatch):
    sheet = _FakeSheet()
    _bind(monkeypatch, sheet)

    asyncio.run(sheets.append_to_sheet([123, "Test"]))

    assert sheet.appends == 1
    assert sheet.rows == [["ID Telegram"], [123, "Test"]]
    assert sheet.reads == 1


def test_append_retry_without_id_still_appends_again(monkeypatch):
    sheet = _FakeSheet()
    _bind(monkeypatch, sheet)

    asyncio.run(sheets.append_to_sheet(["-", "черновик"]))

    assert sheet.appends == sheets.MAX_RETRIES
    assert sheet.reads == 0
    assert sheet.rows[1:] == [["-", "черновик"]] * sheets.MAX_RETRIES


def test_successful_first_append_does_not_look_up_the_id(monkeypatch):
    sheet = _FakeSheet(fail_writes=False)
    _bind(monkeypatch, sheet)

    asyncio.run(sheets.append_to_sheet([123, "Test"]))

    assert sheet.appends == 1
    assert sheet.reads == 0


def test_append_retry_still_writes_when_id_check_itself_fails(monkeypatch):
    sheet = _FakeSheet(read_error=RuntimeError("col read failed"))
    _bind(monkeypatch, sheet)

    asyncio.run(sheets.append_to_sheet([123, "Test"]))

    assert sheet.appends == sheets.MAX_RETRIES
    assert sheet.reads == sheets.MAX_RETRIES - 1
