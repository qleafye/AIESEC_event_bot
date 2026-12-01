"""Три отказа Mini App: разные следующие действия, код только в диагностике.

Серверный JSON не меняется. Клиент берёт `reason` ответа и рисует его через showState.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests._paths import REPO_ROOT

APP_JS = REPO_ROOT / "miniapp" / "static" / "js" / "app.js"

UNREGISTERED = "Сначала пройдите регистрацию в боте"
SECTION_OFF = "Организаторы пока не открыли программу"
NO_CAP = "Раздел доступен сотрудникам с соответствующим правом"


def _presentation_source() -> str:
    text = APP_JS.read_text(encoding="utf-8")
    start = text.index("const DENIAL_NEXT")
    end = text.index("export function showState")
    return text[start:end].replace("export function denialPresentation", "function denialPresentation")


def _run_cases() -> list[dict]:
    node = shutil.which("node")
    if not node:
        pytest.skip("node не установлен")
    script = _presentation_source() + """
const cases = [
  {reason: "delegate_gate", kind: "unregistered", text: "Иван Иванов"},
  {reason: "section_off", section: "program"},
  {reason: "no_cap", cap: "moderate_reg"},
  {reason: "delegate_gate", kind: "pending"},
  {reason: "delegate_gate", kind: "cookie", text: "(cookie)"},
  {reason: "Иван", kind: "unregistered"},
];
const out = cases.map((payload) => denialPresentation(payload));
process.stdout.write(JSON.stringify(out));
"""
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        check=False, capture_output=True, text=True, encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_three_denials_have_different_next_steps_and_no_personal_data():
    unregistered, section_off, no_cap, pending, cookie, dirty = _run_cases()
    assert [unregistered["text"], section_off["text"], no_cap["text"]] == [
        UNREGISTERED, SECTION_OFF, NO_CAP,
    ]
    assert unregistered["primary"] and section_off["primary"] and no_cap["primary"]
    assert unregistered["text"] != section_off["text"] != no_cap["text"]
    assert "Иван" not in unregistered["text"] and "Иван" not in unregistered["diag"]
    assert unregistered["diag"] == "delegate_gate:unregistered"
    assert section_off["diag"] == "section_off:program"
    assert no_cap["diag"] == "no_cap:moderate_reg"
    assert pending["text"] == "" and pending["primary"] is False
    assert pending["diag"] == "delegate_gate:pending"
    assert cookie["text"] == "" and "(cookie)" not in cookie["diag"]
    assert dirty["diag"] == "unregistered" and "Иван" not in dirty["diag"]


def test_screen_keeps_home_and_hides_kind_code():
    text = APP_JS.read_text(encoding="utf-8")
    assert "(${payload.kind})" not in text
    block = text[text.index('state === "no-access"'):text.index('state === "disabled"')]
    assert "На главную" in block
    assert "DENIAL_NEXT" in block
    assert "data-diag" in text
