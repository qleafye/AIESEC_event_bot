"""Пресет нового форума для пустой базы.

Сезон и город внутри старой базы сюда не подходят: пресет не читает чужой файл.
Переносится только явный список без людей, ролей, контактов, ссылок и файлов.
Дату и место вызывающий вводит заново.
"""
from __future__ import annotations

import html

from database import db
from domain.regform.engine import MODULE_SWITCH_TOGGLES, REG_DEFAULTS
from domain.regform.presets import REG_PRESETS, apply_reg_preset
from domain.settings.schema import SETTINGS_SCHEMA
from services.settings.audit import write_setting_logged

# Подписи вопросов без контакта и без имени. Текст общий, не из прошлого события.
NEUTRAL_PROMPTS: dict[str, str] = {
    "reg_prompt_education_status": "Учишься ли ты сейчас?",
    "reg_prompt_course": "На каком ты курсе?",
    "reg_prompt_university": "В каком вузе учишься?",
    "reg_prompt_study_field": "Какое направление обучения?",
    "reg_prompt_expectations": "Чего ты ждёшь от форума?",
    "reg_prompt_work_status": "Работаешь ли ты сейчас?",
    "reg_prompt_work_sphere": "В какой сфере?",
    "reg_prompt_missing_skills": "Какие навыки хочешь прокачать?",
}

CONTACT_KEYS = ("contact_person", "contact_vk", "contact_tg")
NOT_CARRIED = (
    ("users", "Люди"),
    ("staff", "Роли и доступы"),
    ("coins", "Баллы"),
    ("game_tasks", "Примеры заданий"),
    ("jobs", "Задания доставки"),
)


def forum_preset_writes() -> list[tuple[str, str]]:
    """Те же ключи, что запишет штатный пресет «Форум», в том же порядке."""
    preset = REG_PRESETS["forum"]
    on_set = set(preset["on"])
    rows = [(key, "on" if key in on_set else "off") for key in REG_DEFAULTS]
    rows.extend((key, "on") for key in MODULE_SWITCH_TOGGLES if key in on_set)
    rows.append(("payment_enabled", preset["payment_enabled"]))
    rows.extend((key, value) for key, value in preset.get("settings", {}).items())
    return rows


def _label(key: str) -> str:
    meta = SETTINGS_SCHEMA.get(key) or {}
    return str(meta.get("label") or key)


def preview_new_forum(*, event_date: str, event_place: str) -> list[dict]:
    """Каждое переносимое поле и явный список того, что остаётся в старом событии."""
    date = event_date.strip()
    if not date:
        raise ValueError("Дату нужно ввести заново")
    place = event_place.strip()
    lines: list[dict] = [
        {"key": "event_date", "label": _label("event_date"), "value": date, "how": "заново"},
        {"key": "event_place_name", "label": _label("event_place_name"), "value": place, "how": "заново"},
    ]
    for key in CONTACT_KEYS:
        lines.append({"key": key, "label": _label(key), "value": "", "how": "не переносим"})
    for key, label in NOT_CARRIED:
        lines.append({"key": None, "label": label, "value": "пусто", "how": "не переносим", "table": key})
    for key, value in forum_preset_writes():
        lines.append({"key": key, "label": _label(key), "value": value, "how": "пресет"})
    for key, value in NEUTRAL_PROMPTS.items():
        lines.append({"key": key, "label": _label(key), "value": value, "how": "пресет"})
    return lines


def render_preview(lines: list[dict]) -> str:
    """Локальная страница предпросмотра. Ссылок и чужих контактов в ней нет."""
    blocks = []
    for line in lines:
        value = line["value"] if line["value"] else "пусто"
        blocks.append(
            "<li><b>" + html.escape(line["label"]) + "</b> "
            "<span>" + html.escape(line["how"]) + "</span> "
            "<span>" + html.escape(value) + "</span></li>"
        )
    return (
        "<!doctype html><html lang=\"ru\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<title>Новый форум</title><style>"
        "body{margin:0;font:16px/1.45 Arial,sans-serif;background:#F3F4F8;color:#1C1C1C}"
        "main{max-width:720px;margin:0 auto;padding:16px}"
        "h1{font-size:28px;line-height:1.2;margin:0 0 8px}"
        "p{margin:0 0 12px}"
        "ul{list-style:none;padding:0;margin:0;display:flex;flex-direction:column;gap:8px}"
        "li{background:#fff;border:1px solid #DDE1E8;border-radius:12px;padding:10px 12px}"
        "b{display:block}span{color:#52565E}"
        "</style></head><body><main>"
        "<h1>Новый форум</h1>"
        "<p>Дата и место вводятся заново. Контакты пустые. Люди, роли, баллы и задания прошлого события не переносятся.</p>"
        "<ul>" + "".join(blocks) + "</ul></main></body></html>"
    )


async def _count(table: str) -> int:
    async with db._connect() as conn:
        cursor = await conn.execute(f"SELECT COUNT(*) FROM {table}")
        row = await cursor.fetchone()
    return int(row[0])


async def apply_new_forum_instance(
    *, event_date: str, event_place: str, admin_id: int | None = None,
) -> list[dict]:
    """Записать пресет в текущую пустую базу. Если в ней уже есть люди или роли, отказ."""
    lines = preview_new_forum(event_date=event_date, event_place=event_place)
    if await _count("users") or await _count("staff"):
        raise RuntimeError(
            "Пресет только для пустой базы: в ней уже есть люди или роли. Старое событие не трогаю."
        )
    forum_keys = {key for key, _value in forum_preset_writes()}
    await apply_reg_preset("forum", admin_id)
    for line in lines:
        key = line["key"]
        if key is None or key in forum_keys:
            continue
        await write_setting_logged(admin_id, key, line["value"])
    return lines
