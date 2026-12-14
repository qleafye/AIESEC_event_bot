"""Клавиатура делегата во ВК. Пункт без ответа бота не показывается.

Анкета — inline text-кнопки. Подпись длиннее лимита ВК укорачивается,
исходное значение остаётся в payload. Пустой набор — None, не пустой JSON.
"""
from __future__ import annotations

import json

from domain.cities import get_setting_typed_for_city
from keyboards.builders import MENU_BUTTONS
from keyboards.menu_dynamic import caption_for

# messages.send: подпись text-кнопки до 40 символов, payload до 255 байт.
# Inline: не больше 6 рядов и 10 кнопок. В ряд кладём две.
_LABEL_MAX = 40
_PAYLOAD_MAX = 255
_PER_ROW = 2
_MAX_ROWS = 6
_MAX_BUTTONS = 10
_ELLIPSIS = "…"

# Ключ попадает сюда, когда слушатель реально отвечает на этот пункт.
# Пока список пуст, клавиатура пустая. Mini App не добавлять:
# приложения во ВК нет, отдельная отписка «только в Telegram» не рисуется.
VK_HANDLED_MENU_KEYS: frozenset[str] = frozenset()


async def vk_main_menu_keyboard(vk_id: int, event_city: str | None = None) -> str:
    """JSON для messages.send: живые ответы, в порядке меню Telegram, по две в ряд.

    vk_id оставлен в подписи: город кнопки пока приходит аргументом, карточка ВК
    здесь не читается. Выключенная кнопка и кнопка без ответа скрыты.
    """
    del vk_id
    labels: list[str] = []
    for key, _default in MENU_BUTTONS:
        if key == "menu_miniapp" or key not in VK_HANDLED_MENU_KEYS:
            continue
        if await get_setting_typed_for_city(key, event_city) != "on":
            continue
        labels.append(await caption_for(key, event_city, "ru"))
    rows = [
        [{"action": {"type": "text", "label": label}} for label in labels[i:i + 2]]
        for i in range(0, len(labels), 2)
    ]
    return json.dumps({"one_time": False, "buttons": rows}, ensure_ascii=False)


def _payload_json(payload: dict) -> str | None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(raw.encode("utf-8")) > _PAYLOAD_MAX:
        return None
    return raw


def _visible_label(label: str) -> str:
    if len(label) <= _LABEL_MAX:
        return label
    return label[: _LABEL_MAX - 1] + _ELLIPSIS


def _text_button(label: str, payload: dict) -> dict | None:
    shown = _visible_label(label).strip()
    if not shown:
        return None
    encoded = _payload_json(payload)
    if encoded is None:
        return None
    return {"action": {"type": "text", "label": shown, "payload": encoded}}


def _rows(buttons: list[dict]) -> list[list[dict]]:
    return [buttons[index:index + _PER_ROW] for index in range(0, len(buttons), _PER_ROW)]


def _dump(rows: list[list[dict]]) -> str | None:
    if not rows or not any(rows):
        return None
    return json.dumps({"inline": True, "buttons": rows}, ensure_ascii=False)


def vk_start_keyboard() -> str:
    """Одна inline-кнопка «Начать». Системной кнопки с компьютера нет."""
    button = _text_button("Начать", {"command": "start"})
    return _dump([[button]]) or ""


def vk_consent_keyboard(url: str, label: str, offer: str) -> tuple[str, str]:
    """Вернуть клавиатуру и видимую подпись для истории подтверждений."""
    link = {"action": {"type": "open_link", "link": url, "label": "Открыть PDF"}}
    accept = _text_button(label, {"step": "consent", "accept": offer})
    return _dump([[link], [accept]]) or "", accept["action"]["label"]


def vk_choice_keyboard(step: str, choices: list[dict]) -> str | None:
    """Город, формат или один вариант. В payload код или исходная строка, не подпись."""
    use_code = step in ("city_fork", "party_fork")
    buttons: list[dict] = []
    for item in choices:
        code = str(item.get("code") or "").strip()
        label = str(item.get("label") or "").strip()
        if not code or not label:
            continue
        payload = {"step": step, "code": code} if use_code else {"step": step, "value": code}
        button = _text_button(label, payload)
        if button is None:
            continue
        buttons.append(button)
        if len(buttons) >= _MAX_BUTTONS:
            break
    return _dump(_rows(buttons))


def vk_multi_keyboard(step: str, labels: list[str], picks: list[str] | None = None) -> str | None:
    """Варианты и последним рядом «Готово». Отмеченные picks подпись кнопки не меняют."""
    del picks
    texts = [str(label or "").strip() for label in labels]
    texts = [text for text in texts if text]
    if not texts:
        return None
    # Последний ряд занят «Готово», иначе 10-я кнопка вытеснит сдачу.
    option_limit = min(_MAX_BUTTONS - 1, (_MAX_ROWS - 1) * _PER_ROW)
    buttons: list[dict] = []
    for text in texts:
        button = _text_button(text, {"step": step, "pick": text})
        if button is None:
            continue
        buttons.append(button)
        if len(buttons) >= option_limit:
            break
    done = _text_button("Готово", {"step": step, "done": True})
    rows = _rows(buttons)
    if done is not None:
        rows.append([done])
    return _dump(rows)
