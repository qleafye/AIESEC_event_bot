"""Регрессия мастера Mini App: явно сохранённый «Форум» остаётся выбранным.

Дефолт реестра event_type — forum, поэтому после записи is_default всё ещё true.
Прогресс шага при этом закрыт (step.done). Экран смотрит на шаг, а не только на
дефолт: подсказка «предложено» и пустой чип — пока тип не сохранён.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SETUP_JS = ROOT / "miniapp" / "static" / "js" / "screens" / "setup.js"
_JS_COMMENT = re.compile(r"/\*.*?\*/|^\s*//[^\n]*$|(?<=[;{}])[ \t]*//[^\n]*$", re.S | re.M)


def _source() -> str:
    return _JS_COMMENT.sub("", SETUP_JS.read_text(encoding="utf-8"))


def _draw_step(source: str) -> str:
    start = source.index("function drawStep()")
    end = source.index("function advanceFrom", start)
    return source[start:end]


def test_draw_step_uses_done_not_only_is_default():
    draw = _draw_step(_source())
    assert "eventTypeFieldView(step, typeField).proposed" in draw
    assert "eventTypeFieldView(step, item).shown" in draw
    assert "proposed_forum_text" in draw
    assert "is_default" not in draw


def test_saved_forum_stays_selected_and_unsaved_default_stays_blank():
    node = shutil.which("node")
    if not node:
        pytest.skip("node не найден в PATH")
    script = """
const m = await import(%s);
const view = m.eventTypeFieldView;
const savedForum = {
  key: "event_type",
  done: true,
  fields: [{ key: "event_type", is_default: true, value: "forum" }],
};
const unsaved = {
  key: "event_type",
  done: false,
  fields: [{ key: "event_type", is_default: true, value: "forum" }],
};
const savedConference = {
  key: "event_type",
  done: true,
  fields: [{ key: "event_type", is_default: false, value: "conference" }],
};
const otherStep = {
  key: "event_info",
  done: false,
  fields: [{ key: "event_name", is_default: true, value: "YouLead" }],
};
const forum = savedForum.fields[0];
const open = unsaved.fields[0];
const conference = savedConference.fields[0];
const name = otherStep.fields[0];
console.log(JSON.stringify({
  savedForum: view(savedForum, forum),
  unsaved: view(unsaved, open),
  savedConference: view(savedConference, conference),
  otherStep: view(otherStep, name),
  missingField: view(savedForum, null),
}));
""" % json.dumps(SETUP_JS.resolve().as_uri())
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout.strip().splitlines()[-1])
    assert got["savedForum"] == {"proposed": False, "shown": "forum"}
    assert got["unsaved"] == {"proposed": True, "shown": None}
    assert got["savedConference"] == {"proposed": False, "shown": "conference"}
    assert got["otherStep"] == {"proposed": False, "shown": "YouLead"}
    assert got["missingField"] == {"proposed": False, "shown": None}
