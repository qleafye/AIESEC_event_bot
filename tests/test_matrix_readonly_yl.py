"""Права на матрицу вопросов и состояние её тумблеров при повторном открытии."""

import asyncio
import json
import shutil
import subprocess

import pytest

from config import config
from database.db import set_setting
from domain.cities import ALL_CITIES, city_codes
from miniapp.routers.settings import _CityCtx, _reg_questions_matrix
from tests._dbtpl import fast_init_db
from tests._paths import REPO_ROOT


TRACKS = ("full", "party", "short")


@pytest.fixture
def settings_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "matrix_readonly.db"))
    fast_init_db()

    async def seed():
        await set_setting("event_city_enabled", "on")
        await set_setting("reg_q_age", "on")
        await set_setting("reg_q_age__city__spb", "off")
        await set_setting("reg_q_age__short__city__spb", "on")

    asyncio.run(seed())


def _age_matrix(ctx):
    matrix = asyncio.run(_reg_questions_matrix(ctx))
    age = next(row for row in matrix["rows"] if row["step_key"] == "age")
    return {**matrix, "rows": [age]}


@pytest.mark.parametrize(("cities_on", "selected", "visible", "common", "writable"), [
    (False, None, "all", False, False),
    (False, None, "all", True, True),
    (True, ALL_CITIES, "all", True, True),
    (True, ALL_CITIES, "all", False, False),
    (True, ALL_CITIES, ["spb"], False, False),
    (True, "spb", ["spb"], False, True),
    (True, "msk", ["spb"], False, False),
])
def test_matrix_cells_reflect_context(settings_db, cities_on, selected, visible, common, writable):
    codes = city_codes() if visible == "all" else visible
    matrix = _age_matrix(_CityCtx(cities_on, selected, codes, common))
    row, = matrix["rows"]
    city_suffix = f"__city__{selected}" if selected not in (None, ALL_CITIES) else ""
    for track in TRACKS:
        track_suffix = "" if track == "full" else f"__{track}"
        assert row[track]["key"] == f"reg_q_age{track_suffix}{city_suffix}"
        if writable:
            assert "editable" not in row[track]
        else:
            assert row[track]["editable"] is False
    assert bool(matrix.get("readonly_hint")) is not writable
    assert row["party"]["value"] == "on"
    assert row["party"]["is_inherited"] is True
    assert row["full"]["value"] == ("off" if selected == "spb" else "on")
    assert row["short"]["value"] == ("on" if selected == "spb" else "off")
    assert row["short"]["is_inherited"] is (selected != "spb")


def test_matrix_control_and_draft_on_reopen(settings_db):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js нужен для проверки тумблеров матрицы")

    allowed = _age_matrix(_CityCtx(True, "spb", ["spb"], False))
    locked = _age_matrix(_CityCtx(True, "spb", [], False))
    # У старой пустой строки есть собственный base, хотя значение берётся из общего ключа.
    asyncio.run(set_setting("reg_q_age__party__city__spb", ""))
    with_empty_raw = _age_matrix(_CityCtx(True, "spb", ["spb"], False))
    source = (REPO_ROOT / "miniapp/static/js/screens/settings.js").read_text(encoding="utf-8")
    pieces = (
        source[source.index("function batchBase("):source.index("function batchRequest(")],
        source[source.index("  function matrixCellValue("):source.index("  // ── превью оформления")],
        source[source.index("  function setPending("):source.index("  function onFieldChange(")],
        source[source.index("  function matrixColumnLabel("):source.index("  function appendFeatureStatus(")],
    )
    script = "\n".join(pieces) + "\n" + f"const matrices = {json.dumps([allowed, locked, with_empty_raw])};\n"
    script += """
const assert = require("node:assert/strict");
const [allowed, locked, withEmptyRaw] = matrices;
const pending = new Map(), fileNames = new Map(), originalItems = new Map();
const matrixCellPaint = new Map(), pendingResetKind = new Map(), delegateShownText = new Map();
const delegateShownStamp = new Map();
let registrationEditable = new Map(), busyBatch = false;
const setOriginal = (item) => originalItems.set(item.key, item);
const clearDelegateShown = () => {};
const delegateStamp = String;
const updateBatchBar = () => repaintMatrixCells();
const texts = { miniapp_settings_reg_matrix_party_label_text: "Своя подпись" };
const icon = () => ({});
function h(tag, attrs, ...children) {
  const classes = new Set();
  return {
    tag, attrs, children,
    setAttribute: (name, value) => { attrs[name] = value; },
    classList: { toggle: (name, on) => on ? classes.add(name) : classes.delete(name) },
    classes,
  };
}
function open(matrix, editable) {
  const full = matrix.rows[0].full;
  const group = {
    matrix, items: [{ key: full.key, value: full.value === "on", type: "toggle", editable }],
  };
  reconcileRegistrationDrafts([{ groups: [group] }]);
  const view = buildMatrix(group);
  return { hint: view.children[0], buttons: view.children.at(-1).children[1].children };
}

const partyKey = allowed.rows[0].party.key;
const [full, party, short] = open(allowed, true).buttons;
assert.ok([full, party, short].every((button) => !button.attrs.disabled && button.attrs.onClick));
assert.equal(party.attrs["aria-pressed"], "true");
assert.match(party.attrs["aria-label"], /Своя подпись/u);
assert.ok(party.classes.has("is-inherited"));
assert.equal(batchBase(originalItems.get(partyKey)), null);
party.attrs.onClick();
assert.equal(pending.get(partyKey), "off");
assert.ok(!party.classes.has("is-inherited"));
party.attrs.onClick();
assert.equal(pending.size, 0);
assert.ok(party.classes.has("is-inherited"));
party.attrs.onClick();
pending.set("event_name", "Несвязанная правка");

const blocked = open(locked, false);
assert.equal(blocked.hint.attrs.text, locked.readonly_hint);
assert.ok(blocked.buttons.every((button) => button.attrs.disabled && !button.attrs.onClick));
assert.deepEqual(blocked.buttons.map((button) => button.attrs["aria-pressed"]), ["false", "true", "true"]);
assert.deepEqual([...pending.keys()], ["event_name"]);
assert.equal(matrixCellPaint.size, 0);
assert.ok(open(allowed, false).buttons.every((button) => button.attrs.disabled));

const reopened = open(withEmptyRaw, true);
assert.equal(reopened.hint, null);
assert.equal(batchBase(originalItems.get(partyKey)), "");
reopened.buttons[1].attrs.onClick();
assert.equal(pending.get(partyKey), "off");
reconcileRegistrationDrafts([{ groups: [] }]);
assert.deepEqual([...pending.keys()], ["event_name"]);
const prompt = { key: "reg_prompt_age", editable: false };
pending.set(prompt.key, "Новый текст вопроса");
reconcileRegistrationDrafts([{ groups: [{ token: "reg_prompts", items: [prompt] }] }]);
assert.deepEqual([...pending.keys()], ["event_name"]);
"""
    proc = subprocess.run(
        [node, "-"], input=script, capture_output=True, encoding="utf-8", timeout=30, cwd=REPO_ROOT,
    )
    assert proc.returncode == 0, proc.stderr
