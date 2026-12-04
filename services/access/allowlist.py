"""Phase 3 (VERIF-01/02): pre-selection allowlist.

The allowlist of selected Telegram usernames lives in a Google-Sheet tab (D-09).
`/start` never calls gspread — it checks the RAM set (D-11/D-13). A successful read
is also stored in SQLite (`allowlist_snapshot`) so a restart can raise the last list
before the gate decides. Fail-open (admit everyone) only when that snapshot has
never been written: a sheet error keeps both the RAM set and the snapshot, and an
honest empty tab is a real empty snapshot, not "never stored".
"""
import asyncio
import json
import logging
import os

from config import config
from database.db import _connect, get_setting
from domain.settings.schema import get_setting_typed

logger = logging.getLogger(__name__)

# Quick 260815-3hw: source of truth for this default moved to the registry (preselect_tab,
# domain/settings/schema.py, "sheets" group) -- kept here only because tests/older callers may still
# reference the module-level constant; refresh_allowlist below no longer reads it directly.
DEFAULT_TAB = "Отобранные"

# Module-global cache. Rebuilt wholesale by refresh_allowlist (never mutated in place).
_allowlist: set[str] = set()
# Resolved against one DB file. None until the snapshot row has been read or written
# for that file. False = this file has no snapshot yet (fail-open). True = a snapshot
# exists, even when the stored list is empty.
_snapshot_db: str | None = None
_snapshot_present: bool = False


def _normalize(username: str) -> str:
    """Strip whitespace, drop a leading @, lowercase (D-10) — applied to both sides."""
    return username.strip().lstrip("@").lower()


def _parse_manual_ids(raw: str | None) -> set[int]:
    """Parse a CSV of telegram_ids (D-12); non-int tokens are skipped."""
    out: set[int] = set()
    if not raw:
        return out
    for token in raw.split(","):
        token = token.strip()
        try:
            out.add(int(token))
        except (TypeError, ValueError):
            continue
    return out


def is_allowed(username: str | None) -> bool:
    """True iff the normalized username is in the cached allowlist."""
    return bool(username) and _normalize(username) in _allowlist


def allowlist_size() -> int:
    return len(_allowlist)


def _db_key() -> str:
    return os.path.abspath(str(config.DB_PATH))


def _snapshot_known() -> bool:
    return _snapshot_db == _db_key()


async def _read_allowlist_snapshot() -> set[str] | None:
    """None = this database has never stored a list. A set (possibly empty) = it has."""
    async with _connect() as db:
        async with db.execute(
            "SELECT usernames FROM allowlist_snapshot WHERE id = 1"
        ) as cursor:
            row = await cursor.fetchone()
    if row is None:
        return None
    raw = json.loads(row[0])
    if not isinstance(raw, list):
        raise ValueError("allowlist snapshot is not a list")
    return {_normalize(str(v)) for v in raw if str(v).strip()}


async def _write_allowlist_snapshot(usernames: set[str]) -> None:
    """Replace the one snapshot row. An empty set is a real snapshot, not a missing one."""
    payload = json.dumps(sorted(usernames), ensure_ascii=False)
    async with _connect() as db:
        await db.execute(
            "INSERT INTO allowlist_snapshot (id, usernames) VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET usernames = excluded.usernames",
            (payload,),
        )
        await db.commit()


async def restore_allowlist_from_snapshot() -> None:
    """Raise the last successful list into RAM before the gate can admit anyone.

    No snapshot row leaves RAM as it is (a fresh process stays empty → fail-open).
    A read error leaves both RAM and the "never stored" flag untouched, so a later
    retry can still find the row. Idempotent for the current DB file.
    """
    global _allowlist, _snapshot_db, _snapshot_present
    if _snapshot_known():
        return
    key = _db_key()
    try:
        loaded = await _read_allowlist_snapshot()
    except Exception as e:
        logger.warning(f"Allowlist snapshot read failed (memory unchanged): {e}")
        return
    _snapshot_db = key
    if loaded is None:
        _snapshot_present = False
        return
    _allowlist = loaded
    _snapshot_present = True


async def preselect_fail_open() -> bool:
    """True only when this DB has never stored a list and the cache is empty.

    Restores the snapshot first, so an empty cache after restart is not mistaken
    for "never stored". An honest empty tab is stored and is not fail-open.
    """
    if not _snapshot_known():
        await restore_allowlist_from_snapshot()
    return _snapshot_known() and _snapshot_present is False and allowlist_size() == 0


async def refresh_allowlist():
    """Reload the RAM set from the allowlist tab and store that list.

    Fail-soft: a missing tab / quota error logs a warning and leaves both the
    previous RAM set and the snapshot untouched. An empty tab is a successful
    read of an empty list — it is stored, not treated as a failure.
    """
    global _allowlist, _snapshot_db, _snapshot_present
    if not _snapshot_known():
        await restore_allowlist_from_snapshot()
    try:
        from services.sheets.sheets import _get_allowlist_rows_sync  # local import avoids circular
        tab = await get_setting_typed("preselect_tab")
        rows = await asyncio.to_thread(_get_allowlist_rows_sync, tab)
        fresh = {_normalize(v) for v in rows[1:] if v and v.strip()}  # skip header
        await _write_allowlist_snapshot(fresh)
        _allowlist = fresh
        _snapshot_present = True
        _snapshot_db = _db_key()
        logger.info(f"Allowlist refreshed: {len(_allowlist)} usernames from tab {tab!r}")
    except Exception as e:
        logger.warning(f"Allowlist refresh failed (keeping previous {len(_allowlist)} entries): {e}")


async def warm_allowlist_if_gating_on():
    """Startup warm-up, gated on pre-selection actually being in use.

    `/start` only reads this cache while gating is ON, so warming it with gating OFF spends a
    Sheets API call to populate a set nobody reads — and logs a WARNING every single start when
    the allowlist tab does not exist (the production default: no «Отобранные» tab). The admin
    command /refresh_allowlist deliberately does NOT go through here: an explicit human request
    always refreshes."""
    if (await get_setting("preselect_enabled") or "off") != "on":
        logger.debug("Allowlist warm-up skipped: preselect gating is off")
        return
    await refresh_allowlist()
