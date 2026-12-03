"""Проверка 18 делегатских шаблонов перед показом.

Имена берутся из заводского `default`. Пустая строка и `None` — не порча:
пустое поле по-прежнему значит «значения нет». Прочие ключи реестра не судим.

Семь ключей уходят в `str.format`. Для них допустим один спецификатор
(`Счёт {count:02d}`), без атрибутов, преобразований `!` и вложенных скобок.
Ширина и точность не больше 8. Спецификатор пробуется на значении того типа,
которым поле реально подставляют (число или строка).

Остальные одиннадцать ключей подставляются через `.replace("{имя}", ...)`.
Там годен только голый `{имя}` из заводского набора. Незакрытая скобка и
чужое имя негодны в обоих режимах. Поле можно не использовать: текст без
подстановок нормален.
"""
from string import Formatter

FORMAT_KEYS = frozenset({
    "miniapp_hub_days_fact_text",
    "miniapp_hub_referral_invites_text",
    "miniapp_profile_approved_text",
    "miniapp_profile_edited_text",
    "miniapp_profile_form_progress_text",
    "miniapp_profile_submitted_text",
    "miniapp_task_deadline_left_text",
})

LITERAL_KEYS = frozenset({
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

GUARDED_KEYS = FORMAT_KEYS | LITERAL_KEYS

_INT_FIELDS = frozenset({"count", "days", "filled", "min", "n", "step", "total"})
_MAX_WIDTH = 8
_formatter = Formatter()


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


def _sample(name: str):
    return 7 if name in _INT_FIELDS else "Москва"


def _spec_width_ok(spec: str) -> bool:
    digits = ""
    for ch in spec:
        if ch.isdigit():
            digits += ch
            if int(digits) > _MAX_WIDTH:
                return False
        else:
            digits = ""
    return True


def substitution_fault(key: str, value) -> bool | None:
    """None — ключ не из 18. False — строка годится. True — испорчена."""
    if key not in GUARDED_KEYS:
        return None
    if value is None or value == "":
        return False
    if not isinstance(value, str):
        return True
    try:
        pieces = list(_formatter.parse(value))
    except ValueError:
        return True
    names = allowed_names(key)
    formatting = key in FORMAT_KEYS
    for _lit, field, spec, conv in pieces:
        if field is None:
            continue
        if conv is not None or not field.isidentifier() or field not in names:
            return True
        if not formatting:
            if spec:
                return True
            continue
        if spec is None:
            spec = ""
        if "{" in spec or "}" in spec or not _spec_width_ok(spec):
            return True
        try:
            format(_sample(field), spec)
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
