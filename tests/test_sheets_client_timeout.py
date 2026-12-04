"""Клиент таблицы не остаётся с бесконечным ожиданием HTTPClient.

gspread.service_account подменяется: ни сеть, ни файл ключа, ни таблица не нужны.
"""
from config import config
import services.sheets.sheets as sheets


def test_gspread_client_set_timeout_is_a_pair_of_seconds(monkeypatch):
    seen = {}

    class _Client:
        def set_timeout(self, timeout):
            seen.setdefault("timeouts", []).append(timeout)

        def open_by_key(self, key):
            raise AssertionError("реальную таблицу открывать нельзя")

    def service_account(filename):
        seen["filename"] = filename
        return _Client()

    monkeypatch.setattr(sheets.gspread, "service_account", service_account)
    monkeypatch.setattr(config, "GOOGLE_CREDENTIALS_FILE", "fake-creds.json")

    sheets._gspread_client()

    assert seen["filename"] == "fake-creds.json"
    assert seen["timeouts"] == [(30, 30)]
    timeout = seen["timeouts"][0]
    assert timeout is not None
    assert isinstance(timeout, tuple) and len(timeout) == 2
    assert all(isinstance(part, (int, float)) and part > 0 for part in timeout)
