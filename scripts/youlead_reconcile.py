"""Audit YouLead's full registration tabs. Default is read-only. Run as a module.

For a maintenance window with all writers stopped, pass the exact --season,
--main and --apply. Backups and replacement cells share one Sheets batch.
Rerunning after a DB interruption verifies the grid and repairs the snapshots.
"""
import argparse
import asyncio
import json
from datetime import datetime, timezone


def _ids(rows):
    result = [str(r[0]).strip() if r else "" for r in rows]
    if any(not x.isdecimal() or int(x) <= 0 for x in result) or len(result) != len(set(result)):
        raise ValueError("Missing or duplicate Telegram ID. Resolve manually.")
    return set(result)


def _values(rows):
    return [[str(v) if v is not None else "" for v in row] for row in rows]


def _blank_id(value):
    return value is None or str(value).strip() == ""


def _is_vk_only(row):
    """Submitted VK card: season, status and date are set, Telegram is empty, vk_id is real."""
    if not isinstance(row, dict) or not _blank_id(row.get("telegram_id")):
        return False
    vk = row.get("vk_id")
    if _blank_id(vk):
        return False
    text = str(vk).strip()
    return text.isdecimal() and int(text) > 0


def _vk_only_rows(rows):
    vk_rows = [r for r in rows if _is_vk_only(r)]
    vk_ids = [str(r.get("vk_id")).strip() for r in vk_rows]
    if len(vk_ids) != len(set(vk_ids)):
        raise ValueError("Missing or duplicate Telegram ID. Resolve manually.")
    return vk_rows, [r for r in rows if not _is_vk_only(r)]


def _has_formula(old, entered):
    """formulaValue is a formula. Without metadata, a leading '=' still stops the run."""
    if entered is None:
        return any(str(v).startswith("=") for row in old for v in row)
    return any(
        isinstance(cell, dict) and "formulaValue" in cell
        for row in entered for cell in row
    )


def _entered_grid(ws):
    """userEnteredValue per cell. Fakes without a spreadsheet keep the legacy value check."""
    book = getattr(ws, "spreadsheet", None)
    if book is None:
        return None
    title = str(getattr(ws, "title", "") or "").replace("'", "''")
    meta = book.fetch_sheet_metadata({
        "includeGridData": True,
        "ranges": [f"'{title}'"],
        "fields": "sheets.data.rowData.values.userEnteredValue",
    }) or {}
    sheets = meta.get("sheets") or []
    data = (sheets[0].get("data") or []) if sheets else []
    row_data = (data[0].get("rowData") or []) if data else []
    grid = []
    for rd in row_data:
        values = (rd or {}).get("values") or []
        grid.append([(cell or {}).get("userEnteredValue") or {} for cell in values])
    return grid


def _prepare(old, target, known_headers, entered=None):
    """Validate the tab and return a grid that keeps existing participants in place.

    Missing ids are appended. A column that moves under an existing header stops the
    restore: notes and data validation would stay on the old field.
    """
    headers, rows = target[0], target[1:]
    if not rows or len(set(headers)) != len(headers) or headers[0] != "ID Telegram":
        raise ValueError("Invalid replacement grid")
    if any(len(r) != len(headers) for r in rows):
        raise ValueError("Row width differs from header")
    if not old or not old[0] or old[0][0] != headers[0] or set(old[0]) - set(known_headers):
        raise ValueError("Review header or manual columns before restoring")
    if list(old[0]) != list(headers)[:len(old[0])]:
        raise ValueError("Review header or manual columns before restoring")
    if any(len(r) > len(old[0]) for r in old):
        raise ValueError("Unlabelled cells on target sheet")
    if _has_formula(old, entered):
        raise ValueError("Review formulas on target sheet")
    have, want = _ids(old[1:]), _ids(rows)
    if have - want:
        raise ValueError("Unexpected rows outside the selected city or season")
    order = [str(r[0]).strip() if r else "" for r in old[1:]]
    by_id = {str(r[0]).strip(): r for r in rows}
    aligned = [by_id[i] for i in order]
    seen = set(order)
    aligned.extend(r for r in rows if str(r[0]).strip() not in seen)
    return [headers, *aligned], have, want


def plan_tab(ws, title, old, target, known_headers, stamp, entered=None):
    """Refuse unrelated tabs, additional rows, unrecognised columns and formulas."""
    aligned, have, want = _prepare(old, target, known_headers, entered)
    # Caller reads this same list back after a write (run). One prepare, physical order.
    target[:] = aligned
    headers = target[0]
    stats = dict(tab=title, matched=len(have), missing=len(want-have), total=len(want),
                 columns=len(headers), changed=old != target or ws.title != title)
    if not stats["changed"]:
        return stats, []
    sid = ws.id
    # Keep manual notes and formatting recoverable. Exclude backup from fallback
    # lookups by inserting a non-data first row in the hidden duplicate.
    backup_id = 1_000_000_000 + sid % 1_000_000_000
    backup = f"Архив {stamp} {title}"[:98]
    requests = [
        {"duplicateSheet": {"sourceSheetId": sid, "newSheetId": backup_id, "newSheetName": backup}},
        {"insertDimension": {"range": {"sheetId": backup_id, "dimension": "ROWS", "startIndex": 0, "endIndex": 1}}},
        {"updateSheetProperties": {"properties": {"sheetId": backup_id, "hidden": True}, "fields": "hidden"}},
    ]
    props = {"sheetId": sid, "title": title}
    fields = ["title"]
    for axis, required, current in (("columnCount",len(headers),ws.col_count),("rowCount",len(target),ws.row_count)):
        if required > current:
            props.setdefault("gridProperties", {})[axis] = required
            fields.append("gridProperties." + axis)
    requests.append({"updateSheetProperties": {"properties": props, "fields": ",".join(fields)}})
    requests.append({"updateCells": {
        "range": {"sheetId":sid, "startRowIndex":0, "endRowIndex":len(target),
                  "startColumnIndex":0, "endColumnIndex":max(len(headers),len(old[0]))},
        "rows": [{"values":[{"userEnteredValue":{"stringValue":v}} for v in r]} for r in target],
        "fields":"userEnteredValue",
    }})
    return stats, requests


async def run(args):
    import gspread
    from config import config
    from database import db
    from domain import cities
    from handlers import admin  # register shared routers before importing their handlers
    from handlers.sheets.admin_sheets import build_sheet_batches
    from handlers.reg.reg_schema import SHEET_HEADERS, active_sheet_headers
    from services.sheets import sheet_target
    await cities.reload_cities()
    if not args.season.strip() or args.season != await db.get_setting("event_season"):
        raise ValueError("Wrong season")
    if not args.main or args.main != args.main.strip() or not await cities.cities_module_on():
        raise ValueError("Check main tab and cities")
    async with db._connect() as conn:
        import aiosqlite
        conn.row_factory = aiosqlite.Row
        rows = [dict(r) for r in await conn.execute_fetchall(
            "SELECT * FROM users WHERE season=? AND status IS NOT NULL AND COALESCE(registration_date, '') != '' ORDER BY registration_date, telegram_id",
            (args.season,))]
    if not rows:
        raise ValueError("This repair is only for full applications with known cities")
    # VK cards are not sheet rows. Split them before the city guard: a real VK
    # application can have no event_city and must not stop Telegram cities.
    vk_rows, sheet_rows = _vk_only_rows(rows)
    if any(r["participant_type"] != "full" or not cities.get_city(r["event_city"]) for r in sheet_rows):
        raise ValueError("This repair is only for full applications with known cities")
    if not sheet_rows:
        raise ValueError("Missing or duplicate Telegram ID. Resolve manually.")
    _ids([[r["telegram_id"]] for r in sheet_rows])
    print(json.dumps({"vk_only": len(vk_rows)}, ensure_ascii=False))
    async with db.settings_snapshot():
        batches = await build_sheet_batches(sheet_rows)
        if sum(len(b.rows) for b in batches) != len(sheet_rows):
            raise ValueError("Incomplete export")
        for b in batches:
            code = b.city_code or cities.default_city_code()
            if b.headers != await active_sheet_headers(code) or any(u['event_city'] != code for u in b.users):
                raise ValueError("City headers differ from the registration schema")
    scope = "https://www.googleapis.com/auth/spreadsheets" + ("" if args.apply else ".readonly")
    gc = gspread.service_account(filename=config.GOOGLE_CREDENTIALS_FILE, scopes=[scope])
    gc.set_timeout(30)
    book = gc.open_by_key(sheet_target.sheet_id())
    sheets = book.worksheets()
    pinned = (await db.get_setting("main_sheet_tab") or "").strip()
    if pinned and pinned != args.main and any(w.title.strip() == pinned for w in sheets):
        raise ValueError("Existing main tab points elsewhere")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    changes, targets, settings = [], {}, {"main_sheet_tab":args.main}
    used = {w.id for w in sheets}
    for b in batches:
        title = b.tab or args.main
        matches = [w for w in sheets if w.title.strip() == title]
        if len(matches) != 1 or title in targets:
            raise ValueError("Missing or ambiguous target")
        ws = matches[0]
        old = ws.get_all_values(value_render_option="FORMULA")
        entered = _entered_grid(ws)
        target = _values([b.headers, *b.rows])
        stats, requests = plan_tab(ws, title, old, target, SHEET_HEADERS, stamp, entered)
        print(json.dumps(stats,ensure_ascii=False))
        if requests:
            dup = requests[0]["duplicateSheet"]
            while dup["newSheetId"] in used:
                dup["newSheetId"] += 1
            used.add(dup["newSheetId"])
            requests[1]["insertDimension"]["range"]["sheetId"] = dup["newSheetId"]
            requests[2]["updateSheetProperties"]["properties"]["sheetId"] = dup["newSheetId"]
        changes.extend(requests)
        targets[title] = (ws, old, target)
        key = cities.per_city_key("sheet_header_schema",b.city_code) if b.tab else "sheet_header_schema"
        if not key:
            raise ValueError("Unknown schema key")
        settings[key] = json.dumps(b.headers,ensure_ascii=False)
    if not args.apply:
        return
    if changes:
        if any(ws.get_all_values(value_render_option="FORMULA") != old for ws,old,_ in targets.values()):
            raise ValueError("Concurrent edit detected")
        book.batch_update({"requests":changes})
    for title, (_, _, expected) in targets.items():
        if book.worksheet(title).get_all_values(value_render_option="FORMULA") != expected:
            raise RuntimeError("Read-back failed. Keep writers stopped and inspect backups.")
    settings = {key: value for key, value in settings.items() if await db.get_setting(key) != value}
    async with db._connect() as conn:
        await conn.executemany("INSERT INTO bot_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                               list(settings.items()))
        await conn.commit()
    print("Verified",len(sheet_rows),"applications")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--main", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--apply", action="store_true")
    asyncio.run(run(parser.parse_args()))
