"""Phase 21 (gap closure, D-01/D-24/D-25): структурные сторожа входа в анкету Mini App.

- `screens/form.js`: развилки город/формат участия — интерактивные пикеры, построенные из
  ответа сервера (`pre_items[i].field/text/options`); экран не знает ни имён полей PATCH,
  ни типов развилок, ни человеческих текстов; после PATCH состояние пересобирается целиком
  (выбор трека меняет список шагов).
- `app.js` / `screens/hub.js` (Task 4): плитка «Анкета» видна по `me.form_access`, дом
  приложения — `#/form` при `me.form_first`; хаб для не-делегата с доступной анкетой —
  только плитки.

Хелперы — из read-only `tests/test_miniapp_frontend.py` (импорт, не правка).
"""
from __future__ import annotations

import re
import shutil
import subprocess

from tests.test_miniapp_frontend import (
    APP_JS,
    SCREENS_DIR,
    _HEX_OR_RGB_COLOR,
    _STRING_LITERAL,
    _js_without_comments,
)

FORM_SCREEN_JS = SCREENS_DIR / "form.js"
HUB_JS = SCREENS_DIR / "hub.js"
_CYRILLIC = re.compile(r"[А-Яа-яЁё]")


# ── screens/form.js: развилки из ответа сервера (Task 3) ─────────────────────────────────

def test_form_screen_forks_use_server_field_and_options():
    text = _js_without_comments(FORM_SCREEN_JS)
    assert "item.field" in text
    assert "item.options" in text
    assert "[item.field]" in text
    assert 'method: "PATCH"' in text
    for literal in ('"event_city"', '"participant_type"', '"city_fork"', '"party_fork"'):
        assert literal not in text, literal


def test_form_screen_still_has_no_human_literals_or_innerhtml():
    text = _js_without_comments(FORM_SCREEN_JS)
    for m in _STRING_LITERAL.finditer(text):
        assert not _CYRILLIC.search(m.group(0)), m.group(0)
    assert "innerHTML" not in text
    assert not _HEX_OR_RGB_COLOR.search(text)
    assert "https://" not in text


def test_form_screen_progress_label_from_server_template_not_hardcoded():
    """UAT 21-12 находка 2: подпись прогресса «N из M» — шаблон с сервера
    (`d.progress_text`, реестр `reg_form_progress_text`), подстановка {step}/{total} через
    `.replaceAll` (все вхождения; Pitfall 11 — `.format` падает на «{» в тексте менеджера);
    экран не собирает подпись сам строкой `${...}/${...}`."""
    text = _js_without_comments(FORM_SCREEN_JS)
    assert "d.progress_text" in text
    start = text.index("const progressLabel = ")
    expr = text[start + len("const progressLabel = "):].split(";", 1)[0].strip()
    assert "d.progress_text" in expr
    assert '.replaceAll("{step}"' in expr
    assert '.replaceAll("{total}"' in expr
    assert '.replace("{step}"' not in expr
    assert '.replace("{total}"' not in expr
    assert "}/${" not in text  # старый литеральный формат "N/M" в шаблонной строке
    node = shutil.which("node")
    if not node:
        return
    script = (
        "const d = { progress_text: 'Номер {step}/{total} и {step}/{total}' };\n"
        "const stepIndex = 0;\n"
        "const specs = { length: 8 };\n"
        f"const progressLabel = {expr};\n"
        "console.log(progressLabel);\n"
    )
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert proc.stdout.strip() == "Номер 1/8 и 1/8"


def test_form_screen_pre_screens_rebuilt_from_pre_items():
    text = _js_without_comments(FORM_SCREEN_JS)
    assert "preScreens" in text
    assert "pre_items" in text
    # Ветка успеха PATCH развилки пересобирает состояние целиком, не applyServer.
    fork = text[text.index("function drawFork("):text.index("function drawPre(")]
    assert "buildFormState(" in fork or "adoptDraft(" in fork
    assert "applyServer" not in fork
    adopt = text[text.index("function adoptDraft("):text.index("function drawFork(")]
    assert "buildFormState(" in adopt

# ── app.js / hub.js: плитка анкеты и дом приложения (Task 4, D-24/D-08) ──────────────────

def _function_body(text: str, name: str) -> str:
    start = text.index(name)
    rest = text[start + 1:]
    ends = [m.start() for m in re.finditer(r"^(export )?(async )?function ", rest, re.M)]
    return rest[:ends[0]] if ends else rest


def test_app_js_form_tile_visible_by_form_access_and_home_is_form_when_form_first():
    text = _js_without_comments(APP_JS)
    visible = _function_body(text, "export function visibleNav()")
    assert "me.form_access" in visible
    home = _function_body(text, "function homeHash()")
    assert "me.form_first" in home
    assert '"#/form"' in home
    nav_block = text[text.index("export const NAV = ["):]
    nav_block = nav_block[:nav_block.index("];")]
    assert "form_access" not in nav_block
    assert "formGate" not in nav_block


def test_hub_renders_tiles_only_for_non_delegate_with_form():
    text = _js_without_comments(HUB_JS)
    assert "renderTilesOnlyHub" in text
    assert "form_status_label" in text
    body = _function_body(text, "async function renderHub(")
    assert "delegateItems" in body
    assert "renderTilesOnlyHub(" in body
    assert body.index("renderTilesOnlyHub(") < body.index("renderManagerHub(")
    assert "innerHTML" not in text
    assert not _HEX_OR_RGB_COLOR.search(text)
    assert "https://" not in text


# ── D1 (quick 260904-de4): подсказка формата не задваивается на плите мастера ────────────

def test_wizard_field_call_suppresses_duplicate_help():
    """Плита мастера (`plate-sub`) уже рисует `spec.help`; `field()` рисует то же самое как
    `.field-help` ВСЕГДА (см. `form.js::field`) — второй одинаковый абзац на экране, если не
    погасить подсказку в спеке, отдаваемой полю."""
    text = _js_without_comments(FORM_SCREEN_JS)
    # Квик 260911-2kb (пункт 2): та же спека теперь несёт ещё и `placeholder` для закрытого
    # списка (`d.not_set_text`) — `help: null` в ней остаётся, порядок ключей не важен.
    assert "help: null" in text
    assert "spec, help: null, placeholder: d.not_set_text" in text


# ── D9 (quick 260904-de4): резюме файлом реально загружается ────────────────────────────

def test_form_screen_uploads_resume_file_directly():
    text = _js_without_comments(FORM_SCREEN_JS)
    assert "target=resume" in text
    assert "instanceof File" in text
    assert "markServerDirty" in text


def test_wizard_go_next_never_puts_file_into_json_patch():
    """`JSON.stringify(File)` даёт `{}` — до этой правки мастер клал `liveValue` (сырой File)
    прямо в `patch[column]`, теперь файл-ветка пропускает и `state.setValue`, и `patch[column]`
    (уже отработал `uploadResume`/`markServerDirty` в колбэке выше)."""
    text = _js_without_comments(FORM_SCREEN_JS)
    start = text.index("async function goNext(")
    end = text.index("function goBack(", start)
    body = text[start:end]
    assert "isFileValue" in body
    assert "instanceof File" in body


# ── D13 (quick 260904-de4): «Поделиться номером» на шаге телефона ───────────────────────

def test_share_contact_gate_checks_version_and_requestContact_once():
    text = _js_without_comments(FORM_SCREEN_JS)
    assert 'spec.type !== "phone"' in text
    assert "requestContact" in text
    assert "isVersionAtLeast" in text
    # Проверка версии — в ОДНОЙ функции (canShareContact), не скопирована по обоим режимам.
    assert text.count('"6.9"') == 1


def test_share_contact_label_from_server_not_hardcoded():
    text = _js_without_comments(FORM_SCREEN_JS)
    assert "share_contact_text" in text
    for m in _STRING_LITERAL.finditer(text):
        assert not _CYRILLIC.search(m.group(0)), m.group(0)



# ── Phase 30 (30-05, задача 4, A2-08): настройки в шапке анкеты ──────────────────────────

def test_header_settings_gear_gated_by_flags_header_settings():
    """Шестерёнка строится ТОЛЬКО когда `flags.header_settings` истинен — выключенный тумблер
    не рендерит вовсе (не disabled-кнопку), `buildHeaderSettingsGear` возвращает `null`."""
    text = _js_without_comments(FORM_SCREEN_JS)
    assert "function buildHeaderSettingsGear(flags)" in text
    fn_start = text.index("function buildHeaderSettingsGear(flags)")
    fn_body = text[fn_start:fn_start + 400]
    assert "if (!flags || !flags.header_settings) return null;" in fn_body


def test_header_settings_theme_and_haptics_use_localstorage_not_server():
    text = _js_without_comments(FORM_SCREEN_JS)
    assert "aiesec_miniapp_form_haptics_override_v1" in text
    assert "themeOverride" in text and "setThemeOverride" in text


def test_wizard_haptic_checks_server_flag_before_personal_override():
    """T-30-13: менеджерский тумблер `reg_form_haptics` (`flags.haptics`) обязан проверяться
    ПЕРВЫМ — личный override решает только когда тумблер включён."""
    text = _js_without_comments(FORM_SCREEN_JS)
    fn_start = text.index("function wizardHaptic(flags)")
    fn_body = text[fn_start:fn_start + 200]
    haptics_pos = fn_body.index("flags.haptics")
    override_pos = fn_body.index("hapticsOverrideOn()")
    assert haptics_pos < override_pos


def test_lang_segment_only_appended_when_lang_module_enabled():
    text = _js_without_comments(FORM_SCREEN_JS)
    assert "d.lang_module_enabled" in text
    assert "/reg/lang" in text
