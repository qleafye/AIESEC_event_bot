"""Вторая анкета NatCo’27. Только чат, без смены формата в первой анкете."""
import csv
import io
import json
import logging

import aiosqlite
from aiogram import F, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext

from database import db
from domain.settings.schema import get_setting_typed
from handlers.registration import router
from handlers.states import Registration
from keyboards.builders import get_main_menu_kb
from services.infra.timeutil import msk_now

SEASON = "NatCo’27"
LABELS = {"full": "NatCo’27", "elections": "MCP-выборы"}
FIELDS = ("telegram_id", "username", "full_name", "age", "phone", "alumni_status",
          "vk_username", "city", "english_level", "exp_organizers", "registration_date")
PARTIES = {"party_noovernight", "party_overnight", "party_breakfast"}


def prior_answers(user):
    return {k: user[k] for k in FIELDS if user.get(k) not in (None, "", "-")}


def own(message, uid):
    return message.chat.type == "private" and message.chat.id == uid


async def enabled():
    return (await get_setting_typed("event_season") == SEASON
            and await get_setting_typed("event_type") == "conference")


async def available(target):
    if not await enabled() or await get_setting_typed("registration_mode") != "full":
        return False
    if target == "elections":
        return (await get_setting_typed("party_enabled") == "on"
                and await get_setting_typed("party_approval") == "auto")
    return target == "full"


async def get_target(user):
    if not user or user["season"] != SEASON or user["status"] != "approved":
        return None
    if user["participant_type"] == "elections":
        return "full"
    if user["participant_type"] in PARTIES | {"full"}:
        async with db._connect() as conn:
            if await conn.execute_fetchall(
                "SELECT 1 FROM natco_mcp WHERE season=? AND telegram_id=?", (SEASON, user["telegram_id"])
            ):
                return "both"
        return "elections"
    return None


async def offer(message, uid):
    if not own(message, uid) or not await enabled():
        return
    user = await db.get_user(uid)
    target = await get_target(user)
    if target == "both":
        first = "NatCo’27" if user["participant_type"] == "full" else "патики"
        await message.answer(f"✅ Регистрация на {first} и на MCP-выборы подтверждена.")
        return
    if not target or not await available(target):
        return
    draft = await db.get_reg_draft(uid)
    if draft and not draft["meta"].get("natco_second"):
        return
    if draft:
        text = "Первая заявка сохранена. Можно продолжить вторую анкету."
        label = "Продолжить регистрацию на " + LABELS[target]
    elif target == "full":
        text = "Ты уже в списке на MCP-выборы. Хочешь также поехать на NatCo’27? У конференции отдельная оплата."
        label = "Зарегистрироваться на NatCo’27"
    else:
        text = "Хочешь также участвовать в MCP-выборах? Это бесплатно. Первая заявка и оплата сохранятся."
        label = "Зарегистрироваться на MCP-выборы"
    button = types.InlineKeyboardButton(text=label, callback_data="natco_add:" + target)
    await message.answer(text + "\nВернуться к выбору можно через /start.",
                         reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[[button]]))


@router.callback_query(F.data.in_({"natco_add:full", "natco_add:elections"}))
async def enter(callback: types.CallbackQuery, state: FSMContext):
    from handlers.registration import _start_registration_flow
    from handlers.reg.reg_resume import resume_from_draft
    uid = callback.from_user.id
    target = callback.data.split(":")[1]
    if not callback.message or not own(callback.message, uid):
        await callback.answer("Открой личный чат с ботом.", show_alert=True)
        return
    user = await db.get_user(uid)
    if target != await get_target(user) or not await available(target):
        await callback.answer("Проверь свои регистрации через /start.", show_alert=True)
        return
    current = await state.get_state()
    draft = await db.get_reg_draft(uid)
    if (current and current != Registration.receipt_upload.state) or (draft and (
        draft["meta"].get("natco_second") != target or draft["submitting_at"]
    )):
        await callback.answer("Сначала заверши текущий шаг или нажми /start.", show_alert=True)
        return
    await callback.answer()
    message = callback.message.model_copy(update={"from_user": callback.from_user})
    if draft:
        await resume_from_draft(message, state, callback.bot, draft)
        return
    now = msk_now().strftime("%Y-%m-%d %H:%M:%S")
    async with db._connect() as conn:
        cur = await conn.execute(
            "INSERT OR IGNORE INTO natco_drafts(telegram_id,kind,participant_type,event_city,"
            "answers,meta,version,updated_by,updated_at,created_at,active_surface) "
            "SELECT ?, 'new', ?, ?, '{}', ?, 0, 'bot', ?, ?, 'bot' "
            "WHERE NOT EXISTS (SELECT 1 FROM reg_drafts WHERE telegram_id=?)",
            (uid, target, user["event_city"], json.dumps({"natco_second": target}), now, now, uid),
        )
        await conn.commit()
        if cur.rowcount != 1:
            await message.answer("Анкета уже открыта. Нажми /start, чтобы продолжить.")
            return
    await state.clear()
    await state.update_data(_prior_answers=prior_answers(user),
                            _natco_second=target)
    hint = "Открыта вторая анкета — " + LABELS[target] + "."
    if current == Registration.receipt_upload.state:
        hint += " После анкеты вернись в «Оплата», чтобы отправить чек."
    await message.answer(hint)
    await _start_registration_flow(message, state, participant_type=target, event_city=user["event_city"])


async def store_election(conn, row):
    data = {key: row.get(key) for key in FIELDS}
    await conn.execute(
        "INSERT INTO natco_mcp(season,telegram_id,answers) VALUES (?,?,?)",
        (SEASON, row["telegram_id"], json.dumps(data, ensure_ascii=False)),
    )


async def validate_source(conn, uid, target):
    conn.row_factory = aiosqlite.Row
    rows = await conn.execute_fetchall(
        "SELECT u.* FROM users u JOIN natco_drafts d USING(telegram_id) "
        "WHERE u.telegram_id=? AND u.season=? AND u.status='approved' "
        "AND d.submitting_at IS NOT NULL AND d.participant_type=? "
        "AND NOT EXISTS (SELECT 1 FROM reg_drafts WHERE telegram_id=u.telegram_id) "
        "AND EXISTS (SELECT 1 FROM bot_settings WHERE key='event_season' AND value=u.season)",
        (uid, SEASON, target),
    )
    if not rows:
        raise ValueError("Second application is stale")
    return dict(rows[0])


async def archive_first(conn, data):
    """В одной транзакции с UPSERT полной регистрации."""
    await conn.execute("BEGIN IMMEDIATE")
    row = await validate_source(conn, data["telegram_id"], "full")
    if (row["participant_type"] != "elections" or data["participant_type"] != "full"
            or row["payment_status"] not in (None, "not_paid") or row["receipt_file_id"]
            or row["payment_option"] or row["paid_at"]):
        raise ValueError("Unexpected election or payment state")
    await store_election(conn, row)


async def finish_election(message, state, draft, username):
    uid = message.from_user.id
    record = dict(draft["answers"], telegram_id=uid, username=username,
                  registration_date=msk_now().strftime("%Y-%m-%d %H:%M:%S"))
    async with db._connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        row = await validate_source(conn, uid, "elections")
        if row["participant_type"] not in PARTIES | {"full"}:
            raise ValueError("Unexpected first track")
        await store_election(conn, record)
        await conn.execute("DELETE FROM natco_drafts WHERE telegram_id=?", (uid,))
        await conn.execute("DELETE FROM reg_started WHERE telegram_id=?", (uid,))
        await conn.commit()
    try:
        await state.clear()
        await message.answer("✅ Ты в списке на MCP-выборы. За выборы платить не нужно. "
                             "Первая заявка сохранена. Проверить обе регистрации можно через /start.",
                             reply_markup=await get_main_menu_kb(uid))
    except Exception:
        logging.exception("MCP registration saved, confirmation delivery failed")


async def roster():
    async with db._connect() as conn:
        conn.row_factory = aiosqlite.Row
        await conn.execute("BEGIN")
        originals = await conn.execute_fetchall(
            "SELECT * FROM users WHERE season=? AND participant_type='elections' AND status='approved'",
            (SEASON,),
        )
        extra = await conn.execute_fetchall("SELECT answers FROM natco_mcp WHERE season=?", (SEASON,))
    people = {row["telegram_id"]: dict(row) for row in originals}
    for item in extra:
        row = json.loads(item[0])
        people[row["telegram_id"]] = row
    return list(people.values())


@router.message(Command("mcp_list"), F.chat.type == "private")
async def export_mcp(message: types.Message):
    from handlers.comms.admin_msp import owner_error
    uid = message.from_user.id
    if not own(message, uid) or not await enabled() or await owner_error(uid):
        await message.answer("Список доступен владельцу в режиме «Все города».")
        return
    rows = await roster()
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter=";")
    writer.writerow(["Telegram ID", "Telegram", "ФИО", "Возраст", "Телефон", "Alumni",
                     "ВК", "Город", "Английский", "Ожидания", "Дата регистрации"])
    for row in rows:
        writer.writerow([db._csv_safe(row.get(k)) for k in FIELDS])
    await message.answer_document(
        types.BufferedInputFile(stream.getvalue().encode("utf-8-sig"), filename="NatCo27-MCP.csv"),
        caption=f"MCP-выборы · зарегистрировано {len(rows)}",
    )
