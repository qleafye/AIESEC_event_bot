"""Квик 260915-skg, Задача 1 (P1/P1b/P3): возраст числом в Mini App, общий guard не-строковых
ответов в `_validate_answer_core` (тумблер «Образование» шлёт bool -> AttributeError -> 500,
`<input type="number">` шлёт JSON-число), серверная спека карточки «Образование» отдаёт
`studying_option`/`not_studying_options`, человеческие дефолты трёх текстов реестра.

pytest-asyncio в окружении нет (см. шапку `tests/test_menu_i18n_260912.py`) — только
`asyncio.run()`.
"""
import asyncio

from config import config
from database.db import init_db, set_setting

from domain.regform.engine import (
    _composite_spec_for,
    parse_age,
    step_spec,
    validate_answer,
)
from domain.settings.schema import SETTINGS_SCHEMA
from tests._dbtpl import fast_init_db

AGE_ERROR = "Укажи корректный возраст числом от 10 до 120."
EDU_ERROR = "Выбери один из вариантов."

_ALL_ON_FLAGS = {
    "v2_enabled": True, "chips": True, "lookup_search": True, "edu_card": True,
    "repeatable": True, "limit_counter": True, "status_screen": True,
    "header_settings": True, "haptics": True,
}


def _ready(tmp_path, name="reg_composite_edu_260915.db"):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()


# ── parse_age: int/str/bool/None, границы 10..120 не двигаются ─────────────────────────────

def test_parse_age_accepts_int_and_str():
    assert parse_age(17) == 17
    assert parse_age("17") == 17


def test_parse_age_rejects_bool_explicitly():
    assert parse_age(True) is None
    assert parse_age(False) is None


def test_parse_age_rejects_none():
    assert parse_age(None) is None


def test_parse_age_boundaries_unchanged():
    assert parse_age(9) is None
    assert parse_age(10) == 10
    assert parse_age(120) == 120
    assert parse_age(121) is None


# ── validate_answer("age", ...): JSON-число даёт значение, bool -- штатную ошибку ──────────

def test_validate_answer_age_accepts_int():
    assert validate_answer("age", 17) == (17, None)


def test_validate_answer_age_bool_gives_soft_error_not_exception():
    value, error = validate_answer("age", True)
    assert value is None
    assert error == AGE_ERROR


# ── validate_answer("education_status", ...): bool/dict/list -- штатная ошибка, не 500 ─────

def test_validate_answer_education_status_bool_true_gives_soft_error():
    value, error = validate_answer("education_status", True)
    assert value is None
    assert error == EDU_ERROR


def test_validate_answer_education_status_bool_false_gives_soft_error():
    value, error = validate_answer("education_status", False)
    assert value is None
    assert error == EDU_ERROR


def test_validate_answer_education_status_dict_gives_soft_error():
    value, error = validate_answer("education_status", {})
    assert value is None
    assert error == EDU_ERROR


def test_validate_answer_education_status_list_gives_soft_error():
    value, error = validate_answer("education_status", [])
    assert value is None
    assert error == EDU_ERROR


# ── Guard не трогает multi/repeatable — байт-в-байт прежнее поведение ──────────────────────

def test_validate_answer_multi_step_list_untouched_by_guard():
    value, error = validate_answer("formats", ["Кейс-чемпионат", "Мастер-класс"])
    assert error is None
    assert value == "Кейс-чемпионат, Мастер-класс"


def test_validate_answer_multi_step_empty_list_still_errors_as_before():
    value, error = validate_answer("formats", [])
    assert value is None
    assert error == "Выбери хотя бы один вариант."


def test_validate_answer_mini_portfolio_list_of_blocks_untouched_by_guard():
    value, error = validate_answer(
        "mini_portfolio", [{"title": "Кейс", "description": "Описание"}],
    )
    assert error is None
    assert "Кейс" in value


# ── _composite_spec_for: studying_option / not_studying_options ────────────────────────────

def test_composite_spec_exposes_studying_option_and_not_studying_options(tmp_path):
    _ready(tmp_path)
    spec = asyncio.run(step_spec("education_status", None, None, flags=_ALL_ON_FLAGS))
    comp = spec["composite"]
    assert comp["studying_option"], "studying_option не должен быть пустым при дефолтных опциях"
    assert comp["studying_option"].startswith("Да")
    assert isinstance(comp["not_studying_options"], list)
    assert comp["studying_option"] not in comp["not_studying_options"]
    assert len(comp["not_studying_options"]) >= 1
    for opt in comp["not_studying_options"]:
        assert not opt.startswith("Да")


def test_composite_spec_studying_option_none_when_options_list_empty(tmp_path, monkeypatch):
    _ready(tmp_path)

    async def _empty_options(step_key, event_city=None):
        return []

    import domain.regform.engine as reg_engine
    monkeypatch.setattr(reg_engine, "options", _empty_options)
    spec = asyncio.run(_composite_spec_for("education", None, None, _ALL_ON_FLAGS))
    assert spec["studying_option"] is None
    assert spec["not_studying_options"] == []


def test_composite_spec_respects_registry_studying_statuses(tmp_path):
    """D-06: правило «кто считается учащимся» живёт только в `is_studying`/`edu_studying_statuses`
    — не хардкод в _composite_spec_for."""
    _ready(tmp_path)
    asyncio.run(set_setting(
        "education_status_options",
        "Учусь очно\nУчусь заочно\nЗавершил обучение\nНе получал образование",
    ))
    asyncio.run(set_setting("edu_studying_statuses", "Учусь очно\nУчусь заочно"))
    spec = asyncio.run(step_spec("education_status", None, None, flags=_ALL_ON_FLAGS))
    comp = spec["composite"]
    assert comp["studying_option"] == "Учусь очно"
    assert "Учусь заочно" in comp["not_studying_options"]
    assert "Завершил обучение" in comp["not_studying_options"]
    assert "Не получал образование" in comp["not_studying_options"]


# ── Тексты реестра: человеческие, без слов дизайн-спеки ────────────────────────────────────

def test_composite_texts_defaults_are_human_not_design_spec_annotations():
    subtitle = SETTINGS_SCHEMA["reg_composite_edu_subtitle_text"]["default"]
    done_hint = SETTINGS_SCHEMA["reg_composite_edu_done_hint_text"]["default"]
    toggle_note = SETTINGS_SCHEMA["reg_composite_toggle_note_text"]["default"]

    for text in (subtitle, done_hint, toggle_note):
        assert "скипать" not in text.lower()
        assert "вопросов подряд" not in text.lower()
        assert "шагов просто нет" not in text.lower()

    assert toggle_note == ""
    assert subtitle.strip()
    assert done_hint.strip()


def test_composite_recap_labels_follow_form_city(tmp_path, monkeypatch):
    """Свой заголовок, кнопки и сноска видны только городу анкеты.

    Пустое поле, чужой город, отсутствие города и выключенный модуль совпадают с общим.
    Подписи повторяемого блока остаются общими.
    """
    import domain.cities as cities_mod
    from domain.cities import get_setting_typed_for_city
    from domain.regform.engine import _v2_texts_for
    from handlers.reg.reg_types_composite import _send_recap

    flagged = (
        "reg_composite_chat_check_heading_text",
        "reg_composite_chat_confirm_button_text",
        "reg_composite_chat_fix_button_text",
        "reg_composite_toggle_note_text",
    )
    for key in flagged:
        assert cities_mod.is_per_city(key) is True, key
    for key in (
        "reg_repeatable_edit_action_text",
        "reg_repeatable_chat_parity_note_text",
        "quiet_hours_enabled",
    ):
        assert cities_mod.is_per_city(key) is False, key

    _ready(tmp_path)
    asyncio.run(set_setting("event_city_enabled", "on"))
    own, other = cities_mod.city_codes()[:2]
    assert own and other and own != other

    shared = {
        "reg_composite_chat_check_heading_text": "ОБЩИЙ ЗАГОЛОВОК",
        "reg_composite_chat_confirm_button_text": "ОБЩАЯ ВЕРНО",
        "reg_composite_chat_fix_button_text": "ОБЩАЯ ПРАВКА",
        "reg_composite_toggle_note_text": "ОБЩАЯ СНОСКА",
    }
    own_text = {
        "reg_composite_chat_check_heading_text": "ГОРОД ЗАГОЛОВОК",
        "reg_composite_chat_confirm_button_text": "ГОРОД ВЕРНО",
        "reg_composite_chat_fix_button_text": "ГОРОД ПРАВКА",
        "reg_composite_toggle_note_text": "ГОРОД СНОСКА",
    }
    for key, value in shared.items():
        asyncio.run(set_setting(key, value))
        asyncio.run(set_setting(cities_mod.per_city_key(key, own), own_text[key]))

    async def _no_draft(*_args, **_kwargs):
        return None

    monkeypatch.setattr("handlers.reg.reg_types_composite._sync_draft_out", _no_draft)

    class _Chat:
        id = 941241

    class _Msg:
        def __init__(self):
            self.chat = _Chat()
            self.answers = []

        async def answer(self, text, **kwargs):
            self.answers.append((text, kwargs.get("reply_markup")))

    class _State:
        def __init__(self, data):
            self.data = dict(data)

        async def update_data(self, **kwargs):
            self.data.update(kwargs)

        async def get_data(self):
            return dict(self.data)

        async def set_state(self, state):
            self.state = state

    def shown(city):
        payload = {"university": "МГУ"}
        if city is not None:
            payload["event_city"] = city
        msg = _Msg()
        asyncio.run(_send_recap(
            "education", ["university"], msg, _State(payload), payload, "study_field", 4, 9,
        ))
        text, markup = msg.answers[0]
        buttons = [button.text for row in markup.inline_keyboard for button in row]
        note = asyncio.run(_v2_texts_for("composite", "education_status", city))["toggle_note"]
        return text.splitlines()[0], buttons, note

    heading, buttons, note = shown(own)
    assert heading == "ГОРОД ЗАГОЛОВОК"
    assert buttons == ["ГОРОД ВЕРНО", "ГОРОД ПРАВКА"]
    assert note == "ГОРОД СНОСКА"

    heading, buttons, note = shown(other)
    assert heading == "ОБЩИЙ ЗАГОЛОВОК"
    assert buttons == ["ОБЩАЯ ВЕРНО", "ОБЩАЯ ПРАВКА"]
    assert note == "ОБЩАЯ СНОСКА"

    heading, buttons, note = shown(None)
    assert heading == "ОБЩИЙ ЗАГОЛОВОК"
    assert buttons == ["ОБЩАЯ ВЕРНО", "ОБЩАЯ ПРАВКА"]
    assert note == "ОБЩАЯ СНОСКА"

    for key in flagged:
        asyncio.run(set_setting(cities_mod.per_city_key(key, own), ""))
    heading, buttons, note = shown(own)
    assert heading == "ОБЩИЙ ЗАГОЛОВОК"
    assert buttons == ["ОБЩАЯ ВЕРНО", "ОБЩАЯ ПРАВКА"]
    assert note == "ОБЩАЯ СНОСКА"

    for key, value in own_text.items():
        asyncio.run(set_setting(cities_mod.per_city_key(key, own), value))
    asyncio.run(set_setting("event_city_enabled", "off"))
    heading, buttons, note = shown(own)
    assert heading == "ОБЩИЙ ЗАГОЛОВОК"
    assert buttons == ["ОБЩАЯ ВЕРНО", "ОБЩАЯ ПРАВКА"]
    assert note == "ОБЩАЯ СНОСКА"

    asyncio.run(set_setting("event_city_enabled", "on"))
    for key, value in shared.items():
        assert asyncio.run(get_setting_typed_for_city(key, None)) == value
        assert asyncio.run(get_setting_typed_for_city(key, "*")) == value
