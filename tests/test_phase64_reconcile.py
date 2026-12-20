from types import SimpleNamespace

import pytest

from scripts.youlead_reconcile import plan_tab


def test_reconcile_three_cities_then_repeat():
    header = ["ID Telegram", "ФИО", "Амбассадор"]
    missing = 0
    for idx, (total, present) in enumerate([(22, 13), (9, 8), (12, 8)]):
        ws = SimpleNamespace(id=idx, col_count=2, row_count=100, title="city ")
        grid = [header] + [[str(100*idx+n+1), "Иван", "Да"] for n in range(total)]
        old = [row[:2] for row in grid[:present+1]]
        counts, changes = plan_tab(ws, "city", old, grid, header, "test")
        missing += counts["missing"]
        assert changes[0]["duplicateSheet"]["sourceSheetId"] == idx
        assert changes[-1]["updateCells"]["rows"][1]["values"][2]["userEnteredValue"] == {"stringValue":"Да"}
        ws.title = "city"
        assert not plan_tab(ws, "city", grid, grid, header, "test")[1]
    assert missing == 14


@pytest.mark.parametrize("old", [
    [["ID Telegram"],["1"],["1"]],
    [["ID Telegram"],["2"]],
    [["ID Telegram","Своя заметка"],["1","ручная правка"]],
    [["ID Telegram"],["1","extra"]],
    [["ID Telegram","ФИО"],["1","=A1"]],
    [["ID Telegram"],[""]],
    [],
])
def test_stop_before_writing(old):
    grid = [["ID Telegram","ФИО"], ["1","Тест"]]
    with pytest.raises(ValueError):
        plan_tab(None, "test", old, grid, grid[0], "test")


def test_spb_default_real_sqlite_roundtrip(tmp_path, monkeypatch):
    import asyncio
    import json
    import gspread
    from config import config
    from database import db
    from domain import cities
    from scripts.youlead_reconcile import run
    from tests._dbtpl import fast_init_db
    from services.sheets import sheet_target

    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "reconcile.db"))
    monkeypatch.setattr(config, "EVENT_CITY_DEFAULT", "spb")
    fast_init_db()
    old_cities = list(cities.CITIES)
    scope, calls = [], []

    class Tab:
        id, col_count, row_count = 1, 26, 1000
        title = "СПб "
        # A restore can extend a populated sheet only when existing headers stay in place.
        grid = [["ID Telegram", "Username"], ["1", "ivan"]]

        def get_all_values(self, value_render_option):
            assert value_render_option == "FORMULA"
            return self.grid

    tab = Tab()
    class Book:
        def worksheets(self):
            return [tab]

        def worksheet(self, title):
            assert title == tab.title
            return tab

        def batch_update(self, payload):
            requests = payload["requests"]
            calls.append(requests)
            assert requests[0]["duplicateSheet"]["sourceSheetId"] == 1
            tab.title = requests[-2]["updateSheetProperties"]["properties"]["title"]
            tab.grid = [[cell["userEnteredValue"]["stringValue"] for cell in row["values"]]
                        for row in requests[-1]["updateCells"]["rows"]]

    def client(**kw):
        scope.extend(kw["scopes"])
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
        for tid, year in enumerate(["2027", "2027", "2026"], 1):
            await db.add_user(dict(telegram_id=tid, full_name="Иван", registration_date="2026-12-20",
                                   participant_type="full", event_city="spb", age=19,
                                   season="YouLead " + year, activity_count="0"))
            await db.set_user_status(tid, "pending")
        args = SimpleNamespace(season="YouLead 2027", main="СПб", apply=False)
        await run(args)
        assert not calls and scope[0].endswith(".readonly")
        assert await db.get_setting("main_sheet_tab") == "Лист1"
        args.apply = True
        await run(args)
        assert await db.get_setting("main_sheet_tab") == "СПб"
        assert len(tab.grid) == 3 and tab.title == "СПб"
        header = json.loads(await db.get_setting("sheet_header_schema"))
        assert tab.grid[0] == header
        assert tab.grid[2][header.index("Возраст")] == "19"
        assert tab.grid[2][header.index("Число активностей")] == "0"
        await run(args)
        assert len(calls) == 1
    try:
        asyncio.run(drive())
    finally:
        cities.set_cities_for_test(old_cities)


def test_drift_blocks_header_replacement_and_live_edits(monkeypatch):
    from services.sheets import sheets

    actual = ["ID Telegram", "ФИО", "ВУЗ"]
    wanted = ["ID Telegram", "ВУЗ", "ФИО"]
    ws = SimpleNamespace(col_count=26, col_values=lambda _: ["ID Telegram", "15"],
                         row_values=lambda _: actual)
    monkeypatch.setattr(sheets, "_get_sheet", lambda: ws)
    monkeypatch.setattr(sheets, "_get_named_sheet", lambda _: ws)
    with pytest.raises(sheets.SheetSchemaMismatch):
        sheets._ensure_header_sync(wanted)
    with pytest.raises(sheets.SheetSchemaMismatch):
        sheets._ensure_named_header_sync("Тюмень", wanted)
    with pytest.raises(sheets.SheetSchemaMismatch):
        sheets._update_row_by_id_sync(None, 15, [15, "А", "Б"], wanted)


def test_season_drafts_and_no_messenger_id():
    from services.sheets.eligibility import submitted_for_season
    row = dict(telegram_id=2, registration_date="2026-12-18", season="2027", status="rejected")
    assert submitted_for_season(row, "2027")
    assert submitted_for_season(row, None)
    for key in ("telegram_id", "registration_date", "status", "season"):
        assert not submitted_for_season({**row, key: None}, "2027")
    assert not submitted_for_season(row, "2026")
