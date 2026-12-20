"""CR-02 / WR-01 / WR-03: row order, VK-only cards, formula metadata."""
import json
from types import SimpleNamespace

import pytest

from scripts.youlead_reconcile import (
    _entered_grid,
    _ids,
    _vk_only_rows,
    plan_tab,
)


def _ws(**extra):
    base = dict(id=1, col_count=8, row_count=50, title="СПб")
    base.update(extra)
    return SimpleNamespace(**base)


def _grid(rows):
    return [list(row) for row in rows]


@pytest.mark.parametrize("old", [
    [["ID Telegram"], ["1"], ["1"]],
    [["ID Telegram"], ["2"]],
    [["ID Telegram", "Своя заметка"], ["1", "ручная правка"]],
    [["ID Telegram"], ["1", "extra"]],
    [["ID Telegram", "ФИО"], ["1", "=A1"]],
    [["ID Telegram"], [""]],
    [],
])
def test_guards_still_stop(old):
    grid = [["ID Telegram", "ФИО"], ["1", "Тест"]]
    with pytest.raises(ValueError):
        plan_tab(_ws(), "СПб", old, grid, grid[0], "stamp")


def test_column_shift_stops_and_trailing_column_does_not():
    known = ["ID Telegram", "ФИО", "Город"]
    shifted = [["ID Telegram", "Город", "ФИО"], ["123", "СПб", "Анна"]]
    target = [["ID Telegram", "ФИО", "Город"], ["123", "Анна", "СПб"]]
    with pytest.raises(ValueError, match="manual columns"):
        plan_tab(_ws(), "СПб", shifted, target, known, "stamp")

    header = ["ID Telegram", "ФИО", "Город"]
    old = [["ID Telegram", "ФИО"], ["123", "Анна"]]
    grown = [header, ["123", "Анна", "СПб"]]
    stats, requests = plan_tab(_ws(), "СПб", old, _grid(grown), header, "stamp")
    assert stats["changed"] is True
    assert requests[-1]["updateCells"]["fields"] == "userEnteredValue"


def test_missing_early_id_keeps_physical_order_and_metadata():
    header = ["ID Telegram", "ФИО", "Город"]
    # Sheet copy: 123 is row 2. Note and validation live on that coordinate.
    old = [header, ["123", "Анна", "СПб"]]
    note = {(1, 0): "заметка 123"}
    validation = {(1, 1): {"condition": {"type": "ONE_OF_LIST"}}}
    db_order = [header, ["456", "Борис", "Москва"], ["123", "Анна", "СПб"]]
    ws = _ws()
    stats, requests = plan_tab(ws, "СПб", old, _grid(db_order), header, "stamp")
    update = requests[-1]["updateCells"]
    assert update["fields"] == "userEnteredValue"
    assert "note" not in update["fields"] and "dataValidation" not in update["fields"]
    written = [[cell["userEnteredValue"]["stringValue"] for cell in row["values"]] for row in update["rows"]]
    assert [row[0] for row in written[1:]] == ["123", "456"]
    assert written[1] == ["123", "Анна", "СПб"]
    assert note[(1, 0)] == "заметка 123"
    assert validation[(1, 1)]["condition"]["type"] == "ONE_OF_LIST"
    assert stats["missing"] == 1 and stats["matched"] == 1

    ws.title = "СПб"
    again, requests = plan_tab(ws, "СПб", written, _grid(db_order), header, "stamp")
    assert requests == []
    assert again["changed"] is False
    assert note[(1, 0)] == "заметка 123"


def test_plan_tab_prepares_once(monkeypatch):
    import scripts.youlead_reconcile as mod

    calls = []
    real = mod._prepare

    def wrapped(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(mod, "_prepare", wrapped)
    header = ["ID Telegram", "ФИО"]
    grid = [header, ["123", "Анна"]]
    mod.plan_tab(_ws(), "СПб", _grid(grid), _grid(grid), header, "stamp")
    assert calls == [1]


def test_vk_only_split_before_telegram_check():
    rows = [
        {"telegram_id": 123, "vk_id": None},
        {"telegram_id": None, "vk_id": 555, "event_city": None},
        {"telegram_id": "", "vk_id": "556"},
    ]
    vk, sheet = _vk_only_rows(rows)
    assert [row["vk_id"] for row in vk] == [555, "556"]
    assert _ids([[row["telegram_id"]] for row in sheet]) == {"123"}

    with pytest.raises(ValueError, match="Telegram ID"):
        _vk_only_rows([
            {"telegram_id": None, "vk_id": 5},
            {"telegram_id": None, "vk_id": "5"},
        ])
    vk, sheet = _vk_only_rows([
        {"telegram_id": 1, "vk_id": None},
        {"telegram_id": None, "vk_id": 9},
        {"telegram_id": None, "vk_id": None},
    ])
    assert len(vk) == 1
    with pytest.raises(ValueError, match="Telegram ID"):
        _ids([[row["telegram_id"]] for row in sheet])


def test_equals_literal_is_text_and_formula_value_stops():
    header = ["ID Telegram", "ФИО"]

    class Book:
        def __init__(self, cell):
            self.cell = cell
            self.params = None

        def fetch_sheet_metadata(self, params):
            self.params = params
            return {"sheets": [{"data": [{"rowData": [
                {"values": [
                    {"userEnteredValue": {"stringValue": "ID Telegram"}},
                    {"userEnteredValue": {"stringValue": "ФИО"}},
                ]},
                {"values": [
                    {"userEnteredValue": {"stringValue": "123"}},
                    {"userEnteredValue": self.cell},
                ]},
            ]}]}]}

    text_book = Book({"stringValue": "=text"})
    ws = _ws(spreadsheet=text_book)
    entered = _entered_grid(ws)
    assert text_book.params["includeGridData"] is True
    assert "userEnteredValue" in text_book.params["fields"]
    grid = [header, ["123", "=text"]]
    stats, requests = plan_tab(ws, "СПб", grid, _grid(grid), header, "stamp", entered)
    assert requests == []
    assert stats["changed"] is False

    formula_book = Book({"formulaValue": "=A1"})
    ws = _ws(spreadsheet=formula_book)
    entered = _entered_grid(ws)
    grid = [header, ["123", "=A1"]]
    with pytest.raises(ValueError, match="formula"):
        plan_tab(ws, "СПб", grid, _grid(grid), header, "stamp", entered)

    bare = _ws()
    assert _entered_grid(bare) is None
    with pytest.raises(ValueError, match="formula"):
        plan_tab(bare, "СПб", grid, _grid(grid), header, "stamp")


def _install(tmp_path, monkeypatch):
    from config import config
    from domain import cities
    from tests._dbtpl import fast_init_db

    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "reconcile.db"))
    monkeypatch.setattr(config, "EVENT_CITY_DEFAULT", "spb")
    fast_init_db()
    return list(cities.CITIES), cities


def test_vk_without_city_does_not_block_read_and_blank_id_stops(tmp_path, monkeypatch, capsys):
    import asyncio

    import gspread
    from database import db
    from scripts.youlead_reconcile import run
    from services.sheets import sheet_target

    old_cities, cities = _install(tmp_path, monkeypatch)
    opened = []

    class Tab:
        id, col_count, row_count = 3, 26, 1000
        title = "СПб "

        def get_all_values(self, value_render_option):
            assert value_render_option == "FORMULA"
            return [["ID Telegram"], ["1"]]

    class Book:
        def worksheets(self):
            return [Tab()]

        def worksheet(self, title):
            return Tab()

        def batch_update(self, payload):
            raise AssertionError("read mode must not write")

    def client(**kwargs):
        opened.append(kwargs["scopes"])
        return SimpleNamespace(set_timeout=lambda _: None, open_by_key=lambda _: Book())

    monkeypatch.setattr(gspread, "service_account", client)
    monkeypatch.setattr(sheet_target, "sheet_id", lambda: "fake")

    async def drive():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("reg_q_age", "off")
        await db.set_setting("reg_q_age__city__spb", "on")
        await db.set_setting("reg_q_activity_count__city__spb", "on")
        await db.set_setting("main_sheet_tab", "Лист1")
        await db.set_setting("event_season", "YouLead 2027")
        await db.add_user(dict(
            telegram_id=1, full_name="Иван", registration_date="2026-12-20",
            participant_type="full", event_city="spb", age=19,
            season="YouLead 2027", activity_count="0",
        ))
        await db.set_user_status(1, "pending")
        await db.create_vk_user(555, dict(
            status="pending",
            registration_date="2026-12-19 08:00:00",
            season="YouLead 2027",
        ))
        args = SimpleNamespace(season="YouLead 2027", main="СПб", apply=False)
        await run(args)
        payloads = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
        assert payloads[0] == {"vk_only": 1}
        assert payloads[1]["total"] == 1
        assert payloads[1]["matched"] == 1
        assert opened and opened[0][0].endswith(".readonly")
        opened.clear()
        async with db._connect() as conn:
            await conn.execute(
                "INSERT INTO users (telegram_id, vk_id, registration_date, participant_type, "
                "event_city, season, status) VALUES (NULL, NULL, ?, 'full', 'spb', ?, 'pending')",
                ("2026-12-20 12:00:00", "YouLead 2027"),
            )
            await conn.commit()
        with pytest.raises(ValueError, match="Telegram ID"):
            await run(args)
        assert opened == []

    try:
        asyncio.run(drive())
    finally:
        cities.set_cities_for_test(old_cities)


def test_short_telegram_still_stops_when_vk_has_no_city(tmp_path, monkeypatch):
    import asyncio

    import gspread
    from database import db
    from scripts.youlead_reconcile import run

    old_cities, cities = _install(tmp_path, monkeypatch)
    opened = []

    def client(**kwargs):
        opened.append(kwargs["scopes"])
        raise AssertionError("city guard must stop before Google")

    monkeypatch.setattr(gspread, "service_account", client)

    async def drive():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("event_season", "YouLead 2027")
        await db.add_user(dict(
            telegram_id=2, full_name="Короткий", registration_date="2026-12-20",
            participant_type="short", event_city="spb", season="YouLead 2027",
        ))
        await db.set_user_status(2, "pending")
        await db.create_vk_user(777, dict(
            status="pending",
            registration_date="2026-12-19 08:00:00",
            season="YouLead 2027",
        ))
        args = SimpleNamespace(season="YouLead 2027", main="СПб", apply=False)
        with pytest.raises(ValueError, match="known cities"):
            await run(args)
        assert opened == []

    try:
        asyncio.run(drive())
    finally:
        cities.set_cities_for_test(old_cities)
