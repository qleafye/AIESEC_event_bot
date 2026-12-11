"""Экран языка черновика рассылки. Хендлеры на общем admin.router.

`admin_broadcasts` берётся лениво: этот модуль импортирует хвост швов, пока
`admin_broadcasts` ещё грузится.
"""
import logging

from aiogram import Bot, F, types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from handlers.admin import router
from handlers.states import Broadcast
from services.comms.broadcast_lang import event_base_lang, other_lang, prepare_translation

logger = logging.getLogger(__name__)

# INVARIANT (13-01 cap-test): каждый `@router.*` декоратор ниже — в ОДНУ строку.

_UNAVAILABLE = (
    "Перевод не получился. Можно нажать «Ещё раз», написать перевод самим "
    "или явно отправить всем исходный текст."
)


def _origin(data: dict) -> str:
    return "sched" if data.get("bc_lang_origin") == "sched" else "now"


def _source_text(data: dict) -> str:
    if _origin(data) == "sched":
        return data.get("sched_text") or ""
    return data.get("bc_content_html") or ""


def _alt_text(data: dict) -> str:
    if _origin(data) == "sched":
        return data.get("sched_text_alt") or ""
    return data.get("bc_alt_html") or ""


def _review_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="RU", callback_data="bc_lang_base:ru"),
            InlineKeyboardButton(text="EN", callback_data="bc_lang_base:en"),
        ],
        [InlineKeyboardButton(text="Подготовить перевод", callback_data="bc_lang_prepare")],
        [InlineKeyboardButton(text="Написать перевод", callback_data="bc_lang_edit")],
        [InlineKeyboardButton(text="Всем исходный текст", callback_data="bc_lang_original")],
        [InlineKeyboardButton(text="Одобрить оба языка", callback_data="bc_lang_approve")],
        [InlineKeyboardButton(text="Назад", callback_data="bc_lang_back")],
    ])


def _review_text(data: dict, note: str = "") -> str:
    base = data.get("bc_base_lang") or "ru"
    original = _source_text(data) or "(пусто)"
    alt = _alt_text(data)
    album = data.get("bc_album") or []
    lines = [
        f"Базовый язык черновика: {base.upper()}. Второй язык: {other_lang(base).upper()}.",
        "",
        "Исходный текст:",
        original[:1500],
    ]
    if alt:
        lines.extend(["", "Перевод:", alt[:1500]])
    elif any(isinstance(item, dict) and item.get("caption_alt") for item in album):
        lines.extend(["", "Перевод подписей альбома готов."])
    else:
        lines.extend(["", "Перевода пока нет. Получатели увидят исходный текст."])
    if note:
        lines.extend(["", note])
    return "\n".join(lines)[:3500]


async def _ensure_base(state: FSMContext) -> dict:
    data = await state.get_data()
    if data.get("bc_base_lang") not in ("ru", "en"):
        base = await event_base_lang()
        await state.update_data(bc_base_lang=base)
        data = await state.get_data()
    return data


async def _show(callback: types.CallbackQuery, state: FSMContext, note: str = "") -> None:
    data = await _ensure_base(state)
    text = _review_text(data, note)
    try:
        await callback.message.edit_text(text, reply_markup=_review_kb())
    except Exception:
        await callback.message.answer(text, reply_markup=_review_kb())
    await state.set_state(Broadcast.lang_review)


async def _open(callback: types.CallbackQuery, state: FSMContext, origin: str) -> None:
    await state.update_data(bc_lang_origin=origin)
    await _show(callback, state)
    await callback.answer()


@router.callback_query(F.data == "bc_lang", Broadcast.confirm)
async def bc_lang_open(callback: types.CallbackQuery, state: FSMContext):
    await _open(callback, state, "now")


@router.callback_query(F.data == "sched_lang", Broadcast.schedule_confirm)
async def sched_lang_open(callback: types.CallbackQuery, state: FSMContext):
    await _open(callback, state, "sched")


@router.callback_query(F.data.startswith("bc_lang_base:"), Broadcast.lang_review)
async def bc_lang_base(callback: types.CallbackQuery, state: FSMContext):
    base = callback.data.split(":", 1)[1]
    if base not in ("ru", "en"):
        await callback.answer("Неизвестный язык.", show_alert=True)
        return
    data = await state.get_data()
    origin = _origin(data)
    update = {
        "bc_base_lang": base,
        "bc_alt_html": None,
        "bc_alt_lang": None,
        "bc_lang_approved": False,
    }
    if origin == "sched":
        update.update(sched_text_alt=None, sched_alt_lang=None, sched_lang_approved=False)
    album = data.get("bc_album")
    if isinstance(album, list):
        update["bc_album"] = [
            {k: v for k, v in item.items() if k != "caption_alt"} if isinstance(item, dict) else item
            for item in album
        ]
    await state.update_data(**update)
    await _show(callback, state, "Язык черновика сменён. Прежний перевод сброшен.")
    await callback.answer()


async def _store_alt(state: FSMContext, text: str, captions: list[dict] | None) -> None:
    data = await state.get_data()
    base = data.get("bc_base_lang") or "ru"
    alt_lang = other_lang(base)
    origin = _origin(data)
    update = {"bc_alt_html": text or None, "bc_alt_lang": alt_lang, "bc_lang_approved": False}
    if origin == "sched":
        update.update(sched_text_alt=text or None, sched_alt_lang=alt_lang, sched_lang_approved=False)
    if captions is not None:
        update["bc_album"] = captions
    await state.update_data(**update)


@router.callback_query(F.data == "bc_lang_prepare", Broadcast.lang_review)
async def bc_lang_prepare(callback: types.CallbackQuery, state: FSMContext):
    data = await _ensure_base(state)
    base = data.get("bc_base_lang") or "ru"
    try:
        translated = await prepare_translation(_source_text(data), base)
        captions = None
        album = data.get("bc_album")
        if isinstance(album, list) and album:
            captions = []
            for item in album:
                if not isinstance(item, dict):
                    captions.append(item)
                    continue
                cap = await prepare_translation(item.get("caption") or "", base)
                copied = dict(item)
                if cap:
                    copied["caption_alt"] = cap
                captions.append(copied)
            if not translated:
                for item in captions:
                    if isinstance(item, dict) and item.get("caption_alt"):
                        translated = item["caption_alt"]
                        break
    except Exception:
        logger.warning("подготовка перевода черновика не удалась", exc_info=True)
        translated = ""
        captions = None
    if not translated:
        await _show(callback, state, _UNAVAILABLE)
        await callback.answer()
        return
    await _store_alt(state, translated, captions)
    await _show(callback, state, "Перевод подготовлен. Одобрите оба языка или поправьте текст.")
    await callback.answer()


@router.callback_query(F.data == "bc_lang_edit", Broadcast.lang_review)
async def bc_lang_edit(callback: types.CallbackQuery, state: FSMContext):
    data = await _ensure_base(state)
    other = other_lang(data.get("bc_base_lang") or "ru").upper()
    await state.set_state(Broadcast.lang_edit)
    await callback.message.answer(
        f"Пришлите перевод на {other} одним сообщением. Разметку, упоминания и "
        "плейсхолдеры сохраните как в исходном тексте."
    )
    await callback.answer()


@router.message(Broadcast.lang_edit)
async def lang_edit_message(message: types.Message, state: FSMContext):
    text = message.html_text if (message.text or message.caption) else ""
    if not text.strip():
        await message.answer("Пустой перевод не сохранён. Пришлите текст или вернитесь назад.")
        return
    data = await state.get_data()
    await _store_alt(state, text, data.get("bc_album"))
    data = await state.get_data()
    await message.answer(_review_text(data, "Текст перевода сохранён. Одобрите оба языка."), reply_markup=_review_kb())
    await state.set_state(Broadcast.lang_review)


@router.callback_query(F.data == "bc_lang_original", Broadcast.lang_review)
async def bc_lang_original(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    update = {
        "bc_alt_html": None, "bc_alt_lang": None, "bc_lang_approved": False,
        "sched_text_alt": None, "sched_alt_lang": None, "sched_lang_approved": False,
    }
    album = data.get("bc_album")
    if isinstance(album, list):
        update["bc_album"] = [
            {k: v for k, v in item.items() if k != "caption_alt"} if isinstance(item, dict) else item
            for item in album
        ]
    await state.update_data(**update)
    await _show(callback, state, "Оба языка получат исходный текст. Это явный выбор, не сбой перевода.")
    await callback.answer()


def _has_alt(data: dict) -> bool:
    if _alt_text(data).strip():
        return True
    return any(isinstance(item, dict) and item.get("caption_alt") for item in (data.get("bc_album") or []))


@router.callback_query(F.data == "bc_lang_approve", Broadcast.lang_review)
async def bc_lang_approve(callback: types.CallbackQuery, state: FSMContext):
    data = await _ensure_base(state)
    if not _has_alt(data):
        await callback.answer(_UNAVAILABLE[:200], show_alert=True)
        return
    if _origin(data) == "sched":
        await state.update_data(sched_lang_approved=True, bc_lang_approved=False)
    else:
        await state.update_data(bc_lang_approved=True)
    await _show(callback, state, "Оба языка одобрены. Каждому уйдёт один текст на его языке.")
    await callback.answer()


@router.callback_query(F.data == "bc_lang_back", Broadcast.lang_review)
async def bc_lang_back(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await callback.answer()
    if _origin(data) == "sched":
        from handlers.comms.admin_broadcasts import _send_schedule_confirm_prompt
        await _send_schedule_confirm_prompt(callback.message, state)
        return
    from handlers.comms.admin_broadcasts import _send_confirm_prompt
    users = data.get("bc_users") or []
    try:
        await callback.message.delete()
    except Exception:
        pass
    await _send_confirm_prompt(bot, callback.message.chat.id, state, len(users), users)
