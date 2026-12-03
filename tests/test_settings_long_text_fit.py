"""UX-LONG-TEXT: свободный текст настройки — растущее поле, без лишнего перевода строки.

Контракт `settingSpec` проверяется в node без браузера. Высоту и кадры снимает
отдельный прогон на странице с тем же `field()`.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from tests._paths import REPO_ROOT

ROOT = REPO_ROOT
FORM_JS = ROOT / "miniapp" / "static" / "js" / "form.js"

TITLE = (
    "YouLead Санкт-Петербург двенадцатое марта: длинное название без перевода строки, "
    "конец-названия-виден"
)
LETTER = (
    "Первый абзац письма делегату после одобрения.\n\n"
    "Второй абзац говорит, куда приходить и что взять с собой на форум.\n\n"
    "Последняя строка письма."
)

NODE_SCRIPT = """
const m = await import(%(url)s);
const title = m.settingSpec({
  key: "event_name", type: "text", label: "Название", max_len: 200, value: %(title)s,
});
const letter = m.settingSpec({
  key: "approve_text", type: "text", label: "Письмо", html: true, max_len: 4000, value: %(letter)s,
});
const inherited = m.settingSpec({
  key: "note", type: "text", label: "Заметка", max_len: 80, value: "строка\\nещё",
});
const date = m.settingSpec({ key: "event_date", type: "date", label: "Дата" });
const num = m.settingSpec({ key: "places", type: "int", label: "Мест" });
const onoff = m.settingSpec({ key: "party_enabled", type: "enum", options: ["on", "off"], label: "Party" });
const chips = m.settingSpec({
  key: "registration_mode", type: "enum", options: ["short", "full"], label: "Форма",
});
console.log(JSON.stringify({
  title: { type: title.type, single_line: Boolean(title.single_line), fit: Boolean(title.fit) },
  letter: { type: letter.type, single_line: Boolean(letter.single_line), fit: Boolean(letter.fit) },
  inherited: { type: inherited.type, single_line: Boolean(inherited.single_line) },
  date: date.type,
  num: num.type,
  onoff: onoff.type,
  chips: chips.type,
}));
"""


@pytest.fixture(scope="module")
def spec_result() -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node не найден в PATH — контракт settingSpec пропущен")
    script = NODE_SCRIPT % {
        "url": json.dumps(FORM_JS.resolve().as_uri()),
        "title": json.dumps(TITLE),
        "letter": json.dumps(LETTER),
    }
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_short_text_is_wrapping_single_line(spec_result):
    assert spec_result["title"] == {"type": "textarea", "single_line": True, "fit": True}


def test_letter_stays_multiline(spec_result):
    assert spec_result["letter"] == {"type": "textarea", "single_line": False, "fit": True}


def test_saved_newline_keeps_multiline_even_without_long_limit(spec_result):
    assert spec_result["inherited"] == {"type": "textarea", "single_line": False}


def test_date_int_enum_are_unchanged(spec_result):
    assert spec_result["date"] == "date"
    assert spec_result["num"] == "int"
    assert spec_result["onoff"] == "toggle"
    assert spec_result["chips"] == "choice-chips"
