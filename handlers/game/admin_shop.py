"""«🛍 Магазин баллов» (раздел «🎮 Геймификация») и команда /shop: витрина, стойка выдачи, рейтинг.

INVARIANT: каждый @router.* — декоратор в ОДНУ строку (golden-снапшот роутеров читает их построчно).

Стойка: «🛒 Выдать товар» → @username или фамилия делегата → карточка с балансом и кнопками
товаров → подтверждение → баллы и остаток списываются одной транзакцией (`shop_db.sell`),
делегату приходит чек. Ошибочную выдачу отменяют кнопкой «↩️ Отменить выдачу» с подтверждением.

Защита от двойного нажатия «✅ Выдать»: кнопка несёт одноразовый номер из FSM-данных, номер
забирается под замком — второй тап получает «уже выдано», а не второе списание.

Товары, цены, остатки, лимит в одни руки — кнопками; витрина у делегатов включается тумблером.
Рейтинг баллов по убыванию — только здесь, в админке, плюс выгрузки в CSV.

Право — `moderate_game` («🎮 Менеджер геймификации»): его и выдают людям на стойке. Шов той же
формы, что соседние: хендлеры на общем `admin.router`, импорт хвостом `handlers/admin.py`."""
from __future__ import annotations

import asyncio
import csv
import html
import io
import logging
import secrets

from aiogram import F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup

from database import shop_db
from database.db import _csv_safe, get_balance, get_user
from handlers.access.admin_caps import has_capability
from handlers.admin import router
from handlers.states import ShopAdmin
from services.access.person_search import search_people
from services.infra.ru_plural import points_word

logger = logging.getLogger(__name__)

_CAP = "moderate_game"
_NO_ACCESS = "Недостаточно прав: нужна роль «🎮 Менеджер геймификации»."
_PAGE = 25
# Строки витрины на главном экране. 12 штук с длинным названием остаются внутри 4096 символов.
_HOME_PAGE = 12
_sell_lock = asyncio.Lock()


def _chunk(items: list, page: int, size: int) -> tuple[list, int, int]:
    pages = max(1, (len(items) + size - 1) // size) if items else 1
    page = min(max(page, 0), pages - 1)
    start = page * size
    return items[start:start + size], page, pages


def _kb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows
    ])


# Компактное меню шлёт shp_work; полный раздел — admin_shop. Происхождение сидит в колбэке
# экрана (`:m` / shp_hm), а не в общем словаре: старая клавиатура без метки — это «геймификация».
# Текстовые шаги помнят метку в FSM того же чата, её перезаписывает явный вход.
_WORK = "shp_work"
_HM = "shp_hm"
_MARK = ":m"
_ORIGIN_KEY = "shp_origin"


def _origin_of(data: str) -> str:
    if data in (_WORK, _HM) or data.endswith(_MARK):
        return "menu"
    return "game"


def _plain(data: str) -> str:
    if data == _HM:
        return "shp_home"
    if data.endswith(_MARK):
        return data[: -len(_MARK)]
    return data


def _tag(cb: str, origin: str) -> str:
    if origin != "menu":
        return cb
    if cb == "shp_home":
        return _HM
    if cb.endswith(_MARK):
        return cb
    return cb + _MARK


def _tag_rows(rows: list, origin: str) -> list:
    if origin != "menu":
        return rows
    return [[(text, _tag(data, origin)) for text, data in row] for row in rows]


def _back(origin: str) -> str:
    return "admin_menu" if origin == "menu" else "admin_sec:game"


async def _keep(state: FSMContext | None, origin: str) -> str:
    if state is not None:
        await state.update_data(**{_ORIGIN_KEY: origin})
    return origin


async def _kept(state: FSMContext) -> str:
    data = await state.get_data()
    return "menu" if data.get(_ORIGIN_KEY) == "menu" else "game"


async def shop_title() -> str:
    from services.game.shop_card import shop_title as _title

    return await _title()


def _who(user: dict | None, tid: int) -> str:
    from services.game.shop_card import who

    return who(user, tid)


def _stock(item: dict) -> str:
    if item["stock_left"] is None:
        return "без ограничения"
    return f"осталось {item['stock_left']} из {item['stock_total']}"


async def _edit_or_answer(callback: types.CallbackQuery, text: str, kb: InlineKeyboardMarkup) -> None:
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            await callback.message.answer(text, parse_mode="HTML", reply_markup=kb)


# ── главный экран ──────────────────────────────────────────────────────────────────────

async def home_text_kb(page: int = 0, origin: str = "game") -> tuple[str, InlineKeyboardMarkup]:
    items = await shop_db.list_items()
    active = [i for i in items if i["active"]]
    shown, page, pages = _chunk(active, page, _HOME_PAGE)
    stats = await shop_db.sales_stats()
    is_open, reserve_on = await shop_db.is_open(), await shop_db.is_reserve_on()
    lines = [
        f"🛍 <b>{html.escape(await shop_title())}</b>", "",
        f"Витрина у делегатов: {'✅ видна' if is_open else '❌ скрыта'} (на экране «🪙 Мои баллы»)",
        f"Бронь делегатом: {'✅ включена' if reserve_on else '❌ выключена'}",
        f"Выдано: {stats['count']}, потрачено {stats['spent']} {points_word(stats['spent'])}", "",
    ]
    if stats["reserved"]:
        lines[-1:-1] = [f"Ждут выдачи броней: {stats['reserved']}"]
    if active:
        head = "<b>На витрине</b>"
        if pages > 1:
            head += f" · {page + 1} из {pages}"
        lines.append(head)
        for i in shown:
            lines.append(f"• {html.escape(i['title'])} — {i['price']} · {_stock(i)}")
    else:
        lines.append("Товаров пока нет — добавьте их в «📦 Товары».")
    lines += ["", "На стойке: «🛒 Выдать товар» → ник или фамилия делегата → товар. Быстрый вход — команда /shop."]
    rows = [
        [("🛒 Выдать товар", "shp_sell"), ("🎫 Выдать бронь по коду", "shp_code")],
        [("📦 Товары", "shp_items"), ("🏆 Рейтинг баллов", "shp_top:0")],
        [("🧾 Последние выдачи", "shp_sales:0")],
        [("🙈 Скрыть витрину у делегатов" if is_open else "👁 Показать витрину делегатам", "shp_open")],
        [("🚫 Выключить бронь делегатом" if reserve_on else "🎫 Включить бронь делегатом", "shp_resv")],
    ]
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(("◀️ Предыдущие", "shp_home" if page == 1 else f"shp_hp:{page - 1}"))
        if page + 1 < pages:
            nav.append(("▶️ Следующие", f"shp_hp:{page + 1}"))
        rows.append(nav)
    rows = _tag_rows(rows, origin)
    rows.append([("◀️ Назад", _back(origin))])
    return "\n".join(lines), _kb(rows)


@router.message(Command("shop"))
async def shop_command(message: types.Message, state: FSMContext):
    if not await has_capability(message.from_user.id, _CAP):
        await message.answer(_NO_ACCESS)
        return
    await state.set_state(None)
    await _keep(state, "game")
    text, kb = await home_text_kb()
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data.in_({"admin_shop", "shp_work"}))
async def shop_home(callback: types.CallbackQuery, state: FSMContext):
    origin = _origin_of(callback.data)
    await state.set_state(None)
    await _keep(state, origin)
    text, kb = await home_text_kb(origin=origin)
    await callback.message.answer(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.in_({"shp_home", "shp_hm"}))
async def shop_home_edit(callback: types.CallbackQuery, state: FSMContext):
    origin = _origin_of(callback.data)
    await state.set_state(None)
    await _keep(state, origin)
    text, kb = await home_text_kb(origin=origin)
    await _edit_or_answer(callback, text, kb)
    await callback.answer()


@router.callback_query(F.data.startswith("shp_hp:"))
async def shop_home_page(callback: types.CallbackQuery, state: FSMContext):
    origin = _origin_of(callback.data)
    await state.set_state(None)
    raw = _plain(callback.data).split(":", 1)[1]
    text, kb = await home_text_kb(int(raw) if raw.isdigit() else 0, origin)
    await _edit_or_answer(callback, text, kb)
    await callback.answer()


@router.callback_query(F.data.in_({"shp_open", "shp_open:m"}))
async def shop_toggle_open(callback: types.CallbackQuery):
    origin = _origin_of(callback.data)
    now = not await shop_db.is_open()
    if now and not await shop_db.list_items(active_only=True):
        await callback.answer("Сначала добавьте хотя бы один товар в «📦 Товары».", show_alert=True)
        return
    await shop_db.set_open(now)
    text, kb = await home_text_kb(origin=origin)
    await _edit_or_answer(callback, text, kb)
    await callback.answer("Витрина видна делегатам" if now else "Витрина скрыта")


# ── стойка: найти делегата ─────────────────────────────────────────────────────────────

@router.callback_query(F.data.in_({"shp_sell", "shp_sell:m"}))
async def shop_sell_start(callback: types.CallbackQuery, state: FSMContext):
    if not await shop_db.list_items(active_only=True):
        await callback.answer("На витрине нет товаров — добавьте их в «📦 Товары».", show_alert=True)
        return
    origin = _origin_of(callback.data)
    await state.set_state(ShopAdmin.find)
    await _keep(state, origin)
    await callback.message.answer(
        "Кому выдаём? Пришлите текущий @ник Telegram, @ник из анкеты или фамилию.\n\nПример: <code>@ivanova</code> или <code>Иванова</code>",
        parse_mode="HTML", reply_markup=_kb([[("◀️ В магазин", _tag("shp_home", origin))]]),
    )
    await callback.answer()


@router.message(ShopAdmin.find, F.text)
async def shop_find_input(message: types.Message, state: FSMContext):
    query = message.text.strip()
    if len(query) < 2:
        await message.answer("Пришлите @username или фамилию — хотя бы 2 буквы.")
        return
    found = [p for p in await search_people(query, limit=10, include_started=False) if p["source"] == "users"]
    origin = await _kept(state)
    if not found:
        await message.answer(
            "Никого не нашёл. Проверьте написание или попросите показать @username в Телеграме.",
            reply_markup=_kb([[("◀️ В магазин", _tag("shp_home", origin))]]),
        )
        return
    if len(found) == 1:
        await state.set_state(None)
        text, kb = await card_text_kb(found[0]["user_id"], state, origin)
        await message.answer(text, parse_mode="HTML", reply_markup=kb)
        return
    rows = []
    for p in found:
        nick = f" · @{p['username'].lstrip('@')}" if p.get("username") else ""
        rows.append([(((p.get("full_name") or "—") + nick)[:60], _tag(f"shp_u:{p['user_id']}", origin))])
    rows.append([("◀️ В магазин", _tag("shp_home", origin))])
    await message.answer("Нашёл несколько — выберите:", reply_markup=_kb(rows))


async def card_text_kb(tid: int, state: FSMContext, origin: str = "game") -> tuple[str, InlineKeyboardMarkup]:
    from services.game.shop_card import card

    await state.update_data(shp_nonce=None, **{_ORIGIN_KEY: origin})
    text, rows = await card(tid)
    return text, _kb(_tag_rows(rows, origin))


@router.callback_query(F.data.startswith("shp_u:"))
async def shop_card(callback: types.CallbackQuery, state: FSMContext):
    origin = _origin_of(callback.data)
    tid = int(_plain(callback.data).split(":", 1)[1])
    await state.set_state(None)
    text, kb = await card_text_kb(tid, state, origin)
    await _edit_or_answer(callback, text, kb)
    await callback.answer()


# ── стойка: выбрать товар, подтвердить, выдать ─────────────────────────────────────────

@router.callback_query(F.data.startswith("shp_p:"))
async def shop_pick(callback: types.CallbackQuery, state: FSMContext):
    origin = await _keep(state, _origin_of(callback.data))
    _, tid_raw, item_raw = _plain(callback.data).split(":")
    tid, item_id = int(tid_raw), int(item_raw)
    await _quote_sale(callback, state, tid, item_id, origin)


async def _quote_sale(callback, state, tid: int, item_id: int, origin):
    item = await shop_db.get_item(item_id)
    balance = await get_balance(tid)
    if item is None or not item["active"]:
        await callback.answer("Этого товара уже нет на витрине.", show_alert=True)
        return
    if item["stock_left"] is not None and item["stock_left"] <= 0:
        await callback.answer(f"«{item['title']}» закончился.", show_alert=True)
        return
    if item["price"] > balance:
        await callback.answer(f"Не хватает баллов: нужно {item['price']}, на счету {balance}.", show_alert=True)
        return
    if item["per_person"]:
        bought = await shop_db.count_bought(tid, item_id)
        if bought >= item["per_person"]:
            await callback.answer(f"Не больше {item['per_person']} в одни руки — уже выдано {bought}.", show_alert=True)
            return
    nonce = secrets.token_hex(4)
    shown = int(item["price"])
    await state.update_data(shp_nonce=nonce, shp_tid=tid, shp_item=item_id)
    user = await get_user(tid)
    text = (
        f"Выдать сейчас <b>{html.escape(item['title'])}</b>\n{_who(user, tid)}\n\n"
        f"Это выдача на стойке, не бронь: спишем {shown} {points_word(shown)} сразу, "
        f"останется {balance - shown}."
    )
    await _edit_or_answer(callback, text, _kb([
        [("✅ Выдать и списать сразу", _tag(f"shp_go:{nonce}:{shown}", origin))],
        [("◀️ Назад", _tag(f"shp_u:{tid}", origin))],
    ]))
    await callback.answer()


def _shown_stand_price(data: str) -> tuple[str, int | None]:
    """`shp_go:{nonce}` — старая кнопка без цены. `shp_go:{nonce}:{price}` — цена на экране."""
    raw = _plain(data).split(":", 1)[1]
    nonce, sep, price = raw.partition(":")
    if sep and price.isdigit():
        return nonce, int(price)
    return nonce, None


@router.callback_query(F.data.startswith("shp_go:"))
async def shop_go(callback: types.CallbackQuery, state: FSMContext):
    origin = await _keep(state, _origin_of(callback.data))
    nonce, expected = _shown_stand_price(callback.data)
    async with _sell_lock:
        data = await state.get_data()
        if not nonce or data.get("shp_nonce") != nonce:
            await callback.answer("Эта выдача уже проведена или устарела — откройте карточку делегата заново.", show_alert=True)
            return
        await state.update_data(shp_nonce=None)
        tid, item_id = data["shp_tid"], data["shp_item"]
        sale = None
        if expected is not None:
            try:
                sale = await shop_db.sell(
                    item_id, tid, callback.from_user.id, expected_price=expected,
                )
            except shop_db.PriceChanged:
                sale = None
            except shop_db.SaleError as e:
                await callback.answer(e.human, show_alert=True)
                return
        if sale is None:
            await _quote_sale(callback, state, tid, item_id, origin)
            return
    user = await get_user(tid)
    text = (
        f"✅ Выдано: <b>{html.escape(sale['title'])}</b>\n{_who(user, tid)}\n\n"
        f"Списано {sale['price']}, на счету {sale['balance']} {points_word(sale['balance'])}."
    )
    await _edit_or_answer(callback, text, _kb(_tag_rows([
        [("🛒 Ещё товар ему же", f"shp_u:{tid}")],
        [("🔎 Следующий делегат", "shp_sell")],
        [("↩️ Отменить выдачу", f"shp_undo:{sale['id']}")],
    ], origin)))
    await callback.answer("Выдано")
    try:
        await callback.bot.send_message(
            tid,
            f"🛍 {html.escape(await shop_title())}: «{html.escape(sale['title'])}» — списано {sale['price']} {points_word(sale['price'])}.\n"
            f"На счету: {sale['balance']}.",
        )
    except Exception as e:
        logger.info(f"shop_go: чек делегату {tid} не ушёл: {type(e).__name__}")
    _resync()


def _resync() -> None:
    try:
        from services.game.game_sync import request_resync

        request_resync()
    except Exception as e:
        logger.warning(f"shop: пересборка вкладок геймы не запрошена: {type(e).__name__}")


@router.callback_query(F.data.startswith("shp_undo:"))
async def shop_undo(callback: types.CallbackQuery):
    origin = _origin_of(callback.data)
    sale = await shop_db.get_sale(int(_plain(callback.data).split(":", 1)[1]))
    if sale is None or sale["undone_at"]:
        await callback.answer("Эта выдача уже отменена.", show_alert=True)
        return
    user = await get_user(sale["telegram_id"])
    await callback.message.answer(
        f"Отменить выдачу <b>{html.escape(sale['title'])}</b> — {_who(user, sale['telegram_id'])}?\n\n"
        f"Вернём делегату {sale['price']} {points_word(sale['price'])}, товар вернётся в остаток.",
        parse_mode="HTML",
        reply_markup=_kb([[
            ("↩️ Да, отменить", _tag(f"shp_undogo:{sale['id']}", origin)),
            ("Не отменять", _tag("shp_home", origin)),
        ]]),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("shp_undogo:"))
async def shop_undo_go(callback: types.CallbackQuery):
    origin = _origin_of(callback.data)
    sale = await shop_db.undo_sale(int(_plain(callback.data).split(":", 1)[1]), callback.from_user.id)
    if sale is None:
        await callback.answer("Эта выдача уже отменена.", show_alert=True)
        return
    balance = await get_balance(sale["telegram_id"])
    await _edit_or_answer(
        callback,
        f"↩️ Выдача «{html.escape(sale['title'])}» отменена, {sale['price']} {points_word(sale['price'])} вернули. На счету: {balance}.",
        _kb([[("◀️ В магазин", _tag("shp_home", origin))]]),
    )
    await callback.answer("Отменено")
    try:
        await callback.bot.send_message(
            sale["telegram_id"],
            f"🛍 {html.escape(await shop_title())}: выдачу «{html.escape(sale['title'])}» отменили, {sale['price']} {points_word(sale['price'])} вернулись. На счету: {balance}.",
        )
    except Exception as e:
        logger.info(f"shop_undo: сообщение делегату не ушло: {type(e).__name__}")
    _resync()


# ── товары ─────────────────────────────────────────────────────────────────────────────

@router.callback_query(F.data.in_({"shp_items", "shp_items:m"}))
async def shop_items(callback: types.CallbackQuery, state: FSMContext):
    origin = _origin_of(callback.data)
    await state.set_state(None)
    await _keep(state, origin)
    items = await shop_db.list_items()
    rows = [[(f"{'' if i['active'] else '🙈 '}{i['title']} · {i['price']}"[:60], f"shp_it:{i['id']}")] for i in items]
    rows.append([("➕ Добавить товар", "shp_new")])
    rows.append([("◀️ В магазин", "shp_home")])
    rows = _tag_rows(rows, origin)
    text = "📦 <b>Товары</b>\n\n" + ("Нажмите на товар, чтобы изменить." if items else "Пока пусто.") + "\n🙈 — снят с витрины."
    await _edit_or_answer(callback, text, _kb(rows))
    await callback.answer()


async def item_text_kb(item: dict, origin: str = "game") -> tuple[str, InlineKeyboardMarkup]:
    limit = f"{item['per_person']} в одни руки" if item["per_person"] else "без лимита"
    text = (
        f"📦 <b>{html.escape(item['title'])}</b>\n\n"
        f"Цена: {item['price']} {points_word(item['price'])}\n"
        f"Количество: {_stock(item)}\n"
        f"Лимит: {limit}\n"
        f"На витрине: {'✅ да' if item['active'] else '🙈 снят'}\n"
        f"Фото: {'✅ есть' if item.get('photo_file_id') else 'нет'}"
    )
    iid = item["id"]
    photo_row = (
        [("🖼 Заменить фото", f"shp_ph:{iid}"), ("🗑 Убрать фото", f"shp_phdel:{iid}")]
        if item.get("photo_file_id") else [("🖼 Загрузить фото", f"shp_ph:{iid}")]
    )
    kb = _kb(_tag_rows([
        [("✏️ Название", f"shp_ed:{iid}:title"), ("💰 Цена", f"shp_ed:{iid}:price")],
        [("📦 Количество", f"shp_ed:{iid}:stock"), ("👤 Лимит в одни руки", f"shp_ed:{iid}:per_person")],
        photo_row,
        [("🙈 Снять с витрины" if item["active"] else "👁 Вернуть на витрину", f"shp_act:{iid}")],
        [("🗑 Удалить", f"shp_del:{iid}")],
        [("◀️ К товарам", "shp_items")],
    ], origin))
    return text, kb


@router.callback_query(F.data.startswith("shp_it:"))
async def shop_item(callback: types.CallbackQuery, state: FSMContext):
    origin = _origin_of(callback.data)
    await state.set_state(None)
    await _keep(state, origin)
    item = await shop_db.get_item(int(_plain(callback.data).split(":", 1)[1]))
    if item is None:
        await callback.answer("Товар уже удалён.", show_alert=True)
        return
    text, kb = await item_text_kb(item, origin)
    await _edit_or_answer(callback, text, kb)
    await callback.answer()


@router.callback_query(F.data.startswith("shp_act:"))
async def shop_item_toggle(callback: types.CallbackQuery):
    origin = _origin_of(callback.data)
    item = await shop_db.get_item(int(_plain(callback.data).split(":", 1)[1]))
    if item is None:
        await callback.answer("Товар уже удалён.", show_alert=True)
        return
    await shop_db.update_item(item["id"], active=0 if item["active"] else 1)
    text, kb = await item_text_kb(await shop_db.get_item(item["id"]), origin)
    await _edit_or_answer(callback, text, kb)
    await callback.answer()


@router.callback_query(F.data.startswith("shp_del:"))
async def shop_item_delete(callback: types.CallbackQuery):
    origin = _origin_of(callback.data)
    item = await shop_db.get_item(int(_plain(callback.data).split(":", 1)[1]))
    if item is None:
        await callback.answer("Товар уже удалён.", show_alert=True)
        return
    await callback.message.answer(
        f"Удалить «{html.escape(item['title'])}»? Он пропадёт из витрины и списка товаров.\n\n"
        "Если этот товар уже выдавали, удалить нельзя — только снять с витрины (выдачи остаются в истории).",
        parse_mode="HTML",
        reply_markup=_kb([[
            ("🗑 Да, удалить", _tag(f"shp_delgo:{item['id']}", origin)),
            ("Отмена", _tag(f"shp_it:{item['id']}", origin)),
        ]]),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("shp_delgo:"))
async def shop_item_delete_go(callback: types.CallbackQuery):
    origin = _origin_of(callback.data)
    item_id = int(_plain(callback.data).split(":", 1)[1])
    if not await shop_db.delete_item(item_id):
        await callback.answer("Этот товар уже выдавали — удалить нельзя. Снимите его с витрины.", show_alert=True)
        return
    await callback.answer("Удалено")
    await _edit_or_answer(callback, "🗑 Товар удалён.", _kb([[("◀️ К товарам", _tag("shp_items", origin))]]))


# ── добавление и правка товара (текстовый ввод) ────────────────────────────────────────

_PROMPTS = {
    "title": "Название товара — как его увидят делегаты.\n\nПример: Шоппер форума",
    "price": "Цена в баллах — целое число.\n\nПример: 150",
    "stock": "Сколько штук всего? Целое число, или «-» — без ограничения.\n\nПример: 30",
    "per_person": "Сколько штук можно одному человеку? Целое число, или «-» — без лимита.\n\nПример: 1",
}
_NEW_STEPS = ["title", "price", "stock", "per_person"]


def _parse(field: str, raw: str):
    """Значение поля или `ValueError` с текстом, что поправить."""
    raw = raw.strip()
    if field == "title":
        if not 2 <= len(raw) <= 60:
            raise ValueError("Название — от 2 до 60 символов.")
        return raw
    if field in ("stock", "per_person") and raw == "-":
        return None
    if not raw.isdigit() or int(raw) <= 0:
        raise ValueError("Нужно целое число больше нуля" + (", или «-»." if field != "price" else "."))
    return int(raw)


@router.callback_query(F.data.in_({"shp_new", "shp_new:m"}))
async def shop_new(callback: types.CallbackQuery, state: FSMContext):
    origin = _origin_of(callback.data)
    await state.set_state(ShopAdmin.new_item)
    await state.update_data(shp_new={}, shp_step=0, **{_ORIGIN_KEY: origin})
    await callback.message.answer(
        "➕ Новый товар, шаг 1 из 4.\n\n" + _PROMPTS["title"],
        reply_markup=_kb([[("◀️ Отмена", _tag("shp_items", origin))]]),
    )
    await callback.answer()


@router.message(ShopAdmin.new_item, F.text)
async def shop_new_input(message: types.Message, state: FSMContext):
    data = await state.get_data()
    origin = await _kept(state)
    step, draft = data.get("shp_step", 0), dict(data.get("shp_new") or {})
    field = _NEW_STEPS[step]
    try:
        draft[field] = _parse(field, message.text)
    except ValueError as e:
        await message.answer(f"Не получилось: {e}\n\n{_PROMPTS[field]}")
        return
    step += 1
    if step < len(_NEW_STEPS):
        await state.update_data(shp_new=draft, shp_step=step)
        await message.answer(
            f"Шаг {step + 1} из 4.\n\n{_PROMPTS[_NEW_STEPS[step]]}",
            reply_markup=_kb([[("◀️ Отмена", _tag("shp_items", origin))]]),
        )
        return
    await state.set_state(None)
    item_id = await shop_db.add_item(draft["title"], draft["price"], draft["stock"], draft["per_person"])
    text, kb = await item_text_kb(await shop_db.get_item(item_id), origin)
    await message.answer("✅ Товар добавлен.\n\n" + text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data.startswith("shp_ed:"))
async def shop_edit(callback: types.CallbackQuery, state: FSMContext):
    origin = _origin_of(callback.data)
    _, item_raw, field = _plain(callback.data).split(":")
    if field not in _PROMPTS:
        await callback.answer("Не понял, что меняем — откройте товар заново.", show_alert=True)
        return
    await state.set_state(ShopAdmin.edit_item)
    await state.update_data(shp_item=int(item_raw), shp_field=field, **{_ORIGIN_KEY: origin})
    await callback.message.answer(_PROMPTS[field], reply_markup=_kb([[("◀️ Отмена", _tag(f"shp_it:{item_raw}", origin))]]))
    await callback.answer()


@router.message(ShopAdmin.edit_item, F.text)
async def shop_edit_input(message: types.Message, state: FSMContext):
    data = await state.get_data()
    origin = await _kept(state)
    item_id, field = data.get("shp_item"), data.get("shp_field")
    item = await shop_db.get_item(item_id) if item_id else None
    if item is None or field not in _PROMPTS:
        await state.set_state(None)
        await message.answer("Товар не найден — откройте «📦 Товары» заново.")
        return
    try:
        value = _parse(field, message.text)
    except ValueError as e:
        await message.answer(f"Не получилось: {e}\n\n{_PROMPTS[field]}")
        return
    if field == "stock":
        await shop_db.set_stock(item_id, value)
    else:
        await shop_db.update_item(item_id, **{field: value})
    await state.set_state(None)
    text, kb = await item_text_kb(await shop_db.get_item(item_id), origin)
    await message.answer("✅ Сохранено.\n\n" + text, parse_mode="HTML", reply_markup=kb)


# ── рейтинг и выдачи ───────────────────────────────────────────────────────────────────

@router.callback_query(F.data.startswith("shp_top:"))
async def shop_top(callback: types.CallbackQuery):
    origin = _origin_of(callback.data)
    offset = max(0, int(_plain(callback.data).split(":", 1)[1]))
    total = await shop_db.leaderboard_count()
    rows = await shop_db.leaderboard(_PAGE, offset)
    from services.game.ranking_notes import season_name, season_sentence
    lines = [f"🏆 <b>Рейтинг баллов</b> — {total} чел.", "Баланс = задания + чат + перенос из таблицы − покупки.", ""]
    lines.insert(2, html.escape(season_sentence(await season_name())))
    for n, r in enumerate(rows, start=offset + 1):
        nick = f" @{html.escape(r['username'].lstrip('@'))}" if r.get("username") else ""
        spent = f" (потратил {r['spent']})" if r["spent"] else ""
        lines.append(f"{n}. {html.escape(r.get('full_name') or str(r['telegram_id']))}{nick} — <b>{r['balance']}</b>{spent}")
    nav = []
    if offset > 0:
        nav.append(("← Выше", _tag(f"shp_top:{max(0, offset - _PAGE)}", origin)))
    if offset + _PAGE < total:
        nav.append(("Ниже →", _tag(f"shp_top:{offset + _PAGE}", origin)))
    kb_rows = [nav] if nav else []
    kb_rows += [[("📥 Весь рейтинг в CSV", _tag("shp_topcsv", origin))], [("◀️ В магазин", _tag("shp_home", origin))]]
    await _edit_or_answer(callback, "\n".join(lines), _kb(kb_rows))
    await callback.answer()


def _csv(header: list[str], rows: list[list]) -> bytes:
    """`;`, utf-8-sig. Строка с `= + - @` в начале — текст, не формула Excel."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow([_csv_safe(cell) for cell in header])
    writer.writerows([[_csv_safe(cell) for cell in row] for row in rows])
    return buf.getvalue().encode("utf-8-sig")


@router.callback_query(F.data.in_({"shp_topcsv", "shp_topcsv:m"}))
async def shop_top_csv(callback: types.CallbackQuery):
    rows = await shop_db.leaderboard(100_000, 0)
    data = _csv(
        ["Место", "Имя", "Username", "Telegram ID", "Баланс", "Потрачено в магазине"],
        [[n, r.get("full_name") or "", r.get("username") or "", r["telegram_id"], r["balance"], r["spent"]]
         for n, r in enumerate(rows, start=1)],
    )
    await callback.message.answer_document(BufferedInputFile(data, filename="rating.csv"), caption="🏆 Рейтинг баллов")
    await callback.answer()


@router.callback_query(F.data.startswith("shp_sales:"))
async def shop_sales(callback: types.CallbackQuery):
    origin = _origin_of(callback.data)
    offset = max(0, int(_plain(callback.data).split(":", 1)[1]))
    sales = await shop_db.list_sales(20, offset)
    lines = ["🧾 <b>Последние выдачи</b>", ""]
    if not sales:
        lines.append("Пока ничего не выдавали.")
    for s in sales:
        when = (s["sold_at"] or "")[5:16].replace("-", ".")
        who = html.escape(s.get("full_name") or str(s["telegram_id"]))
        mark = " ↩️ отменена" if s["undone_at"] else (f" 🎫 бронь {s['pickup_code']}" if s["status"] == "reserved" else "")
        lines.append(f"{when} · {who} — {html.escape(s['title'])} ({s['price']}){mark}")
    nav = []
    if offset > 0:
        nav.append(("← Новее", _tag(f"shp_sales:{max(0, offset - 20)}", origin)))
    if len(sales) == 20:
        nav.append(("Старше →", _tag(f"shp_sales:{offset + 20}", origin)))
    kb_rows = [nav] if nav else []
    kb_rows += [[
        ("📥 Все выдачи в CSV", _tag("shp_salescsv", origin)),
        ("📄 В таблицу", _tag("shp_salessheet", origin)),
    ], [("◀️ В магазин", _tag("shp_home", origin))]]
    await _edit_or_answer(callback, "\n".join(lines), _kb(kb_rows))
    await callback.answer()


@router.callback_query(F.data.in_({"shp_salescsv", "shp_salescsv:m"}))
async def shop_sales_csv(callback: types.CallbackQuery):
    sales = await shop_db.list_sales(100_000, 0)
    data = _csv(
        ["Когда", "Имя", "Username", "Telegram ID", "Товар", "Баллов", "Выдал (ID)", "Отменена", "Статус", "Код"],
        [[s["sold_at"], s.get("full_name") or "", s.get("username") or "", s["telegram_id"], s["title"],
          s["price"], s["issued_by"] or "", s["undone_at"] or "", "бронь" if s["status"] == "reserved" else "выдано",
          s["pickup_code"] or ""] for s in sales],
    )
    await callback.message.answer_document(BufferedInputFile(data, filename="shop_sales.csv"), caption="🧾 Выдачи магазина")
    await callback.answer()


@router.callback_query(F.data.in_({"shp_salessheet", "shp_salessheet:m"}))
async def shop_sales_sheet(callback: types.CallbackQuery):
    from services.sheets.shop_sheet import rebuild_shop_sheet

    n = await rebuild_shop_sheet()
    if n < 0:
        await callback.answer("Таблица не подключена. Выдача в боте на месте.", show_alert=True)
    else:
        await callback.answer(f"Вкладка обновлена. Строк: {n}", show_alert=True)


# Брони делегатов на стойке (тумблер, выдача по коду, отмена) — отдельный шов, импорт хвостом.
from handlers.game import admin_shop_reserve  # noqa: E402,F401
# Фото товара (загрузить / заменить / убрать) — отдельный шов, импорт хвостом.
from handlers.game import admin_shop_photo  # noqa: E402,F401
from services.sheets.shop_sheet import enable_shop_sheet_sync

enable_shop_sheet_sync()
