"""Клавиатура ВК: нет тупика. Пункт без ответа бота не рисуется."""
import asyncio
import json

import keyboards.vk_builders as vk_kb
from keyboards.builders import MENU_BUTTONS
from keyboards.vk_builders import vk_choice_keyboard, vk_main_menu_keyboard, vk_multi_keyboard, vk_start_keyboard


def _patch(monkeypatch, handled, values, captions):
    monkeypatch.setattr(vk_kb, "VK_HANDLED_MENU_KEYS", frozenset(handled))

    async def _setting(key, city):
        assert city == "msk"
        return values.get(key, "off")

    async def _caption(key, city, lang="ru", **_kwargs):
        assert city == "msk"
        assert lang == "ru"
        return captions[key]

    monkeypatch.setattr(vk_kb, "get_setting_typed_for_city", _setting)
    monkeypatch.setattr(vk_kb, "caption_for", _caption)


def _labels(raw: str) -> list[list[str]]:
    data = json.loads(raw)
    return [[button["action"]["label"] for button in row] for row in data["buttons"]]


def test_empty_until_vk_answers(monkeypatch):
    async def _boom(*_args, **_kwargs):
        raise AssertionError("настройки не читаются, пока отвечать не на что")

    monkeypatch.setattr(vk_kb, "get_setting_typed_for_city", _boom)
    raw = asyncio.run(vk_main_menu_keyboard(1))
    data = json.loads(raw)
    assert data == {"one_time": False, "buttons": []}


def test_miniapp_filtered(monkeypatch):
    _patch(
        monkeypatch,
        {"menu_miniapp", "menu_info"},
        {"menu_miniapp": "on", "menu_info": "on"},
        {"menu_info": "О форуме"},
    )
    raw = asyncio.run(vk_main_menu_keyboard(5, "msk"))
    data = json.loads(raw)
    assert data["one_time"] is False
    assert _labels(raw) == [["О форуме"]]
    assert "Приложение" not in raw
    assert data["buttons"][0][0]["action"]["type"] == "text"


def test_unhandled_button_hidden_even_if_on(monkeypatch):
    _patch(
        monkeypatch,
        {"menu_referral"},
        {"menu_referral": "on", "menu_contacts": "on"},
        {"menu_referral": "Ссылка"},
    )
    assert _labels(asyncio.run(vk_main_menu_keyboard(5, "msk"))) == [["Ссылка"]]


def test_keyboard_json_structure(monkeypatch):
    _patch(
        monkeypatch,
        {"menu_info"},
        {"menu_info": "on"},
        {"menu_info": "О форуме"},
    )
    data = json.loads(asyncio.run(vk_main_menu_keyboard(5, "msk")))
    assert set(data) == {"one_time", "buttons"}
    action = data["buttons"][0][0]["action"]
    assert action == {"type": "text", "label": "О форуме"}


def test_two_buttons_per_row(monkeypatch):
    handled = ["menu_referral", "menu_invites", "menu_info"]
    _patch(
        monkeypatch,
        handled,
        {key: "on" for key in handled},
        {
            "menu_referral": "Ссылка",
            "menu_invites": "Приглашённые",
            "menu_info": "О форуме",
        },
    )
    rows = _labels(asyncio.run(vk_main_menu_keyboard(5, "msk")))
    assert rows == [["Ссылка", "Приглашённые"], ["О форуме"]]
    order = [key for key, _text in MENU_BUTTONS if key in handled]
    assert order == handled


def _actions(raw: str) -> list[dict]:
    data = json.loads(raw)
    return [button["action"] for row in data["buttons"] for button in row]


def test_start_keyboard_is_inline_nachat():
    data = json.loads(vk_start_keyboard())
    assert data["inline"] is True
    assert "one_time" not in data
    assert _labels(vk_start_keyboard()) == [["Начать"]]
    action = data["buttons"][0][0]["action"]
    assert action["type"] == "text"
    assert json.loads(action["payload"]) == {"command": "start"}


def test_city_keyboard_sends_code_not_label():
    raw = vk_choice_keyboard("city_fork", [
        {"code": "msk", "label": "Москва"},
        {"code": "spb", "label": "Санкт-Петербург"},
        {"code": "ekb", "label": "Екатеринбург"},
    ])
    data = json.loads(raw)
    assert data["inline"] is True
    assert "one_time" not in data
    assert _labels(raw) == [["Москва", "Санкт-Петербург"], ["Екатеринбург"]]
    payloads = [json.loads(action["payload"]) for action in _actions(raw)]
    assert payloads == [
        {"step": "city_fork", "code": "msk"},
        {"step": "city_fork", "code": "spb"},
        {"step": "city_fork", "code": "ekb"},
    ]
    assert "Москва" not in payloads[0]["code"]


def test_question_choice_keeps_the_option_string_in_value():
    raw = vk_choice_keyboard("study_field", [{"code": "IT и технологии", "label": "IT и технологии"}])
    payload = json.loads(_actions(raw)[0]["payload"])
    assert payload == {"step": "study_field", "value": "IT и технологии"}


def test_long_label_is_short_and_payload_keeps_the_value():
    full = "Пообщаться с людьми из моей сферы, нетворкинг и ещё"
    assert len(full) > 40
    raw = vk_choice_keyboard("goal", [{"code": full, "label": full}, {"code": "а", "label": "а"}])
    actions = _actions(raw)
    assert actions[0]["label"] != full
    assert actions[0]["label"].endswith("…")
    assert len(actions[0]["label"]) <= 40
    assert json.loads(actions[0]["payload"]) == {"step": "goal", "value": full}
    assert actions[1]["label"] == "а"


def test_payload_over_255_bytes_is_left_out():
    huge = "Я" * 300
    assert vk_choice_keyboard("goal", [{"code": huge, "label": huge}]) is None
    raw = vk_choice_keyboard("goal", [
        {"code": huge, "label": huge},
        {"code": "а", "label": "а"},
    ])
    assert _labels(raw) == [["а"]]
    assert json.loads(_actions(raw)[0]["payload"])["value"] == "а"


def test_choice_stops_at_ten_buttons_and_six_rows():
    choices = [{"code": f"c{i}", "label": f"город {i}"} for i in range(15)]
    raw = vk_choice_keyboard("city_fork", choices)
    data = json.loads(raw)
    actions = _actions(raw)
    assert len(actions) == 10
    assert len(data["buttons"]) <= 6
    assert all(len(row) <= 2 for row in data["buttons"])
    assert json.loads(actions[-1]["payload"])["code"] == "c9"


def test_multi_keyboard_keeps_done_and_ignores_picks_in_labels():
    labels = [f"вар{i}" for i in range(20)]
    raw = vk_multi_keyboard("goal", labels, ["вар0"])
    data = json.loads(raw)
    actions = _actions(raw)
    assert data["inline"] is True
    assert len(actions) == 10
    assert len(data["buttons"]) == 6
    assert all(len(row) <= 2 for row in data["buttons"][:-1])
    assert data["buttons"][-1] == [data["buttons"][-1][0]]
    assert actions[-1]["label"] == "Готово"
    assert json.loads(actions[-1]["payload"]) == {"step": "goal", "done": True}
    assert actions[0]["label"] == "вар0"
    assert "выбрано" not in actions[0]["label"]
    assert json.loads(actions[0]["payload"]) == {"step": "goal", "pick": "вар0"}


def test_multi_done_stays_when_a_label_does_not_fit():
    huge = "Я" * 300
    raw = vk_multi_keyboard("goal", [huge, "а"])
    assert _labels(raw) == [["а"], ["Готово"]]
    payloads = [json.loads(action["payload"]) for action in _actions(raw)]
    assert payloads[0] == {"step": "goal", "pick": "а"}
    assert payloads[1] == {"step": "goal", "done": True}


def test_empty_choice_and_multi_are_none():
    assert vk_choice_keyboard("city_fork", []) is None
    assert vk_choice_keyboard("goal", [{"code": "", "label": "пусто"}]) is None
    assert vk_multi_keyboard("goal", []) is None
    assert vk_multi_keyboard("goal", ["", "  "], []) is None


def test_off_button_skipped(monkeypatch):
    _patch(
        monkeypatch,
        {"menu_referral", "menu_info"},
        {"menu_referral": "off", "menu_info": "on"},
        {"menu_info": "О форуме"},
    )
    assert _labels(asyncio.run(vk_main_menu_keyboard(5, "msk"))) == [["О форуме"]]
