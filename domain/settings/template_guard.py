"""Проверка шаблонов делегатских текстов перед показом.

Имена берутся из заводского `default`. Пустая строка и `None` — не порча.
Ключ без шаблона не разбирается: обычная строка возвращается сразу.

Явный набор — тексты, которые подставляются через `str.format` (профиль, срок
задания) или через `.replace("{имя}", ...)` (регформа, перенос, стойка).
Городские `miniapp_hub_*`, у которых в заводском значении уже есть именованные
поля, проверяются как format сами — новые строки хаба попадают сюда без списка.
`miniapp_hub_pending_body_text` и `miniapp_hub_rejected_reason_text` остаются
literal, даже если в default есть `{имя}`. Прочие городские тексты не судим.

Для format допустимы спецификатор и преобразования `!s` `!r` `!a`. Ширина до
128, точность до 256. В пределе считаются все десятичные цифры, включая
Unicode (`１２`, арабские): для них `isdecimal()` истинно и `int` определён.
Недесятичные символы вроде `²` пределом не читаются и не роняют проверку —
такой спецификатор просто негодный. Атрибуты, индексы, вложенные
спецификаторы и неограниченная ширина негодны. Спецификатор пробуется на
числе или строке по типу поля.

Literal сверяется с исходной строкой. `{имя}` из заводского набора подставляется.
Сбалансированная человеческая фраза в скобках (`{не плейсхолдер}`, `{human words}`)
остаётся текстом и не подменяет подпись заводской. Чужой идентификатор
(`{counts}`), `{step:}`, вложенные и удвоенные скобки и незакрытый `{step`
негодны: `.replace` их не заполняет или съедает токен внутри экранирования.
"""
import re
from string import Formatter

FORMAT_KEYS = frozenset({
    "miniapp_profile_approved_text",
    "miniapp_profile_edited_text",
    "miniapp_profile_form_progress_text",
    "miniapp_profile_submitted_text",
    "miniapp_task_deadline_left_text",
})

LITERAL_KEYS = frozenset({
    "interview_booked_text",
    "interview_moved_text",
    "miniapp_hub_pending_body_text",
    "miniapp_hub_rejected_reason_text",
    "onsite_wrong_city_text",
    "recall_generic_prompt_text",
    "reg_form_more_questions_text",
    "reg_form_multi_pick_min_text",
    "reg_form_progress_text",
    "reg_form_resume_wrong_type_text",
    "regional_noshow_confirm_question_text",
    "regional_noshow_done_text",
    "regional_noshow_wrong_city_text",
})

_INT_FIELDS = frozenset({
    "count", "days", "done", "filled", "min", "n", "step", "total",
})
_MAX_WIDTH = 128
_MAX_PRECISION = 256
_SAFE_CONV = frozenset("sra")
_formatter = Formatter()
_modes: dict[str, str] | None = None


def _factory(key: str) -> str:
    from domain.settings.schema import SETTINGS_SCHEMA

    default = (SETTINGS_SCHEMA.get(key) or {}).get("default")
    return default if isinstance(default, str) else ""


def allowed_names(key: str) -> frozenset[str]:
    names: set[str] = set()
    try:
        pieces = _formatter.parse(_factory(key))
    except ValueError:
        return frozenset()
    for _lit, field, spec, conv in pieces:
        if field and spec == "" and conv is None and field.isidentifier():
            names.add(field)
    return frozenset(names)


def _mode(key: str) -> str | None:
    """`format`, `literal` или None. Реестр читается один раз."""
    global _modes
    if _modes is None:
        from domain.settings.schema import SETTINGS_SCHEMA

        modes = {key: "literal" for key in LITERAL_KEYS}
        modes.update({key: "format" for key in FORMAT_KEYS})
        for name, entry in SETTINGS_SCHEMA.items():
            if name in modes or not name.startswith("miniapp_hub_"):
                continue
            if not entry.get("per_city") or not allowed_names(name):
                continue
            modes[name] = "format"
        _modes = modes
    return _modes.get(key)


def _sample(name: str):
    return 7 if name in _INT_FIELDS else "Москва"


def _max_decimal_number(part: str) -> int:
    best = 0
    digits = ""
    for ch in part:
        if ch.isdecimal():
            digits += ch
            if len(digits) > 6:
                return _MAX_PRECISION + 1
        elif digits:
            best = max(best, int(digits))
            digits = ""
    if digits:
        best = max(best, int(digits))
    return best


def _spec_limits_ok(spec: str) -> bool:
    width, _dot, precision = spec.partition(".")
    return _max_decimal_number(width) <= _MAX_WIDTH and _max_decimal_number(precision) <= _MAX_PRECISION


# Поле format: имя, затем атрибут, индекс, преобразование или спецификатор.
_MACHINE_FIELD = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:[.\[!\:].*)?$")


def _machine_field(inner: str) -> bool:
    inner = inner.strip()
    if not inner or inner[0] in ".[!:=0123456789":
        return True
    return _MACHINE_FIELD.fullmatch(inner) is not None


def _literal_fault(value: str, names: frozenset[str]) -> bool:
    """Голый `{имя}` в исходнике. Человеческая фраза в скобках — не порча."""
    i = 0
    size = len(value)
    while i < size:
        ch = value[i]
        if ch == "}":
            return True
        if ch != "{":
            i += 1
            continue
        end = value.find("}", i + 1)
        if end < 0:
            return True
        inner = value[i + 1:end]
        if "{" in inner or (inner not in names and _machine_field(inner)):
            return True
        i = end + 1
    return False


def substitution_fault(key: str, value) -> bool:
    """True — шаблон испорчен и его нельзя показывать."""
    mode = _mode(key)
    if mode is None:
        return False
    if value is None or value == "":
        return False
    if not isinstance(value, str):
        return True
    if "{" not in value and "}" not in value:
        return False
    names = allowed_names(key)
    if mode == "literal":
        return _literal_fault(value, names)
    try:
        pieces = list(_formatter.parse(value))
    except ValueError:
        return True
    try:
        for _lit, field, spec, conv in pieces:
            if field is None:
                continue
            if not field.isidentifier() or field not in names:
                return True
            if conv is not None and conv not in _SAFE_CONV:
                return True
            spec = spec or ""
            if "{" in spec or "}" in spec or not _spec_limits_ok(spec):
                return True
            probe = "{0" + ("!" + conv if conv else "") + (":" + spec if spec else "") + "}"
            probe.format(_sample(field))
    except (ValueError, TypeError, OverflowError):
        return True
    return False


def after_translation(key: str, source, translated):
    """Испорченный перевод не показываем: остаётся уже проверенный исходник."""
    if source is None or translated is None or translated == source:
        return translated
    if substitution_fault(key, translated):
        return source
    return translated
