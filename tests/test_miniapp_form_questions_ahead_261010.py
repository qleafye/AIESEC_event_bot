"""Приёмка 09.10 (Mini App): «Впереди ещё вопросов: 1» на шаге 9 из 12.

Окно вопросов мастера показывает два ближайших вопроса, а строка под ним подставляла в {n}
только те, что за окном (3 − 2 = 1). Делегат читает её как «сколько осталось до конца» —
и видел 1 при трёх оставшихся. Число теперь — все вопросы после текущего; строка, как и
раньше, появляется только когда за окном что-то есть.
"""
from __future__ import annotations

import shutil
import subprocess

from domain.settings.schema import SETTINGS_SCHEMA

from tests.test_miniapp_frontend import _js_without_comments
from tests.test_miniapp_resume_fork_edit_js_260927 import FORM_SCREEN_JS, _between

# Все вхождения {n}, не первое: делегат видит «Ещё N и N», а не «Ещё N и {n}».
_MORE_EXPR = '(d.more_questions_text || "").replaceAll("{n}", String(totalUpcoming))'


def _window() -> str:
    return _between(_js_without_comments(FORM_SCREEN_JS), "function drawQuestionWindow(specs)", "const FORK_BACK_STEPS")


def _node_stdout(script: str) -> str | None:
    """Тот же приём, что в test_miniapp_form_errors_js_260908: чистый скрипт в node.
    Без node статический сторож уже зелёный — поведенческая часть пропускается."""
    node = shutil.which("node")
    if not node:
        return None
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    return proc.stdout.strip()


def test_number_is_all_questions_after_current():
    body = _window()
    assert _MORE_EXPR in body
    assert 'replaceAll("{n}", String(remaining))' not in body
    assert 'replace("{n}", String(remaining))' not in body
    # Выражение из исходника, не копия: повтор {n} становится одним и тем же числом.
    out = _node_stdout(
        "const d = { more_questions_text: 'Ещё {n} и {n}' };\n"
        "const totalUpcoming = 7;\n"
        f"console.log({_MORE_EXPR});\n"
    )
    if out is not None:
        assert out == "Ещё 7 и 7"


def test_line_still_only_when_something_is_beyond_window():
    assert "remaining > 0" in _window()


def test_registry_prompt_says_until_the_end():
    assert "до конца анкеты" in SETTINGS_SCHEMA["reg_form_more_questions_text"]["prompt"]
