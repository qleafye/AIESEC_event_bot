"""Квик 260910-ro7 (DELU-01..08): скрытая команда /delete_user — удаление тестового делегата
одной транзакцией. Покрывает два слоя:

- БД (`database/db.py`): `USER_PURGE_TABLES`/`USER_PURGE_EXCLUDED`, `count_user_footprint`,
  `purge_user`, `find_user_id_by_username` — плюс сторож дрейфа схемы (регулярка по исходнику
  `database/db.py`, тот же приём, что `test_kinds_match_module_docstring` в
  `tests/test_miniapp_outbox.py`).
- Хендлер (`handlers/access/admin_purge.py`): карточка/подтверждение/отказ, права `config.ADMIN_IDS`.

pytest-asyncio недоступен в этом окружении (см. tests/test_db_phase5.py) — каждый async-вызов
обёрнут в `asyncio.run()`, `config.DB_PATH` указывает на файл в `tmp_path`. Фейки
сообщения/колбэка — по образцу `tests/test_roles_phase8.py` (запись текстов ответов,
`edit_text`, `answer`), хендлеры вызываются напрямую функцией (не через `router.propagate_
event`), как в большинстве admin-тестов проекта.
"""
from tests._paths import REPO_ROOT
import asyncio
import re
from datetime import datetime
from pathlib import Path

from config import config
from database import db
from tests._dbtpl import fast_init_db

ADMIN_ID = 900901
MANAGER_ID = 900902
STRANGER_ID = 900903
DELEGATE_ID = 900910
OTHER_DELEGATE_ID = 900911


def _ready(tmp_path, name="test_delete_user_260910.db"):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()
    config.ADMIN_IDS = [ADMIN_ID]


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


async def _seed_full_footprint(tid: int, *, username: str | None = None) -> int:
    """Заявка + монеты + черновик + сдача с двумя частями + вопрос делегата — тот же набор,
    что описан в <behavior> плана (application=1, coins=1, draft=1, game=3, questions=1)."""
    await db.add_user({
        "telegram_id": tid,
        "username": username,
        "full_name": "Тестовый Делегат",
        "registration_date": _now(),
        "event_city": None,
    })
    await db.add_coins(tid, 10, reason="тест", source="manual")
    await db.upsert_reg_draft(tid, kind="full", source="bot")
    submission_id = await db.create_submission(1, tid, "text", "ответ", _now())
    await db.add_submission_part(submission_id, 0, "text", "часть 1")
    await db.add_submission_part(submission_id, 1, "text", "часть 2")
    await db.create_question(tid, "Когда дедлайн?")
    return submission_id


# ── count_user_footprint / purge_user ───────────────────────────────────────────────────────

def test_footprint_on_empty_db_is_all_zeros(tmp_path):
    _ready(tmp_path)
    footprint = asyncio.run(db.count_user_footprint(DELEGATE_ID))
    assert footprint, "словарь не должен быть пустым — ключи групп присутствуют всегда"
    assert all(v == 0 for v in footprint.values())


def test_footprint_counts_seeded_delegate(tmp_path):
    _ready(tmp_path)
    asyncio.run(_seed_full_footprint(DELEGATE_ID, username="@seeded"))
    footprint = asyncio.run(db.count_user_footprint(DELEGATE_ID))
    assert footprint["application"] == 1
    assert footprint["coins"] == 1
    assert footprint["draft"] == 1
    assert footprint["game"] == 3  # сдача + две части
    assert footprint["questions"] == 1


def test_footprint_counts_referrals_kept_but_does_not_delete_them(tmp_path):
    _ready(tmp_path)
    asyncio.run(_seed_full_footprint(DELEGATE_ID))
    asyncio.run(db.add_user({
        "telegram_id": OTHER_DELEGATE_ID,
        "referrer_id": DELEGATE_ID,
        "full_name": "Приведённый делегат",
        "registration_date": _now(),
    }))
    footprint = asyncio.run(db.count_user_footprint(DELEGATE_ID))
    assert footprint["referrals_kept"] == 1
    asyncio.run(db.purge_user(DELEGATE_ID))
    referred = asyncio.run(db.get_user(OTHER_DELEGATE_ID))
    assert referred is not None, "заявка приведённого делегата не должна исчезнуть"


def test_purge_returns_same_counts_as_footprint(tmp_path):
    _ready(tmp_path)
    asyncio.run(_seed_full_footprint(DELEGATE_ID))
    before = asyncio.run(db.count_user_footprint(DELEGATE_ID))
    after = asyncio.run(db.purge_user(DELEGATE_ID))
    assert after == before


def test_purge_deletes_all_footprint_tables_keeps_staff_and_other_delegate(tmp_path):
    _ready(tmp_path)
    submission_id = asyncio.run(_seed_full_footprint(DELEGATE_ID, username="@seeded"))
    asyncio.run(db.add_staff(DELEGATE_ID, "reg_manager", ADMIN_ID))
    asyncio.run(_seed_full_footprint(OTHER_DELEGATE_ID, username="@other"))

    asyncio.run(db.purge_user(DELEGATE_ID))

    assert asyncio.run(db.get_user(DELEGATE_ID)) is None
    assert asyncio.run(db.get_reg_draft(DELEGATE_ID)) is None
    assert asyncio.run(db.get_balance(DELEGATE_ID)) == 0
    assert asyncio.run(db.get_active_submission(1, DELEGATE_ID)) is None
    assert asyncio.run(db.list_submission_parts(submission_id)) == []

    async def _questions_left():
        async with db._connect() as conn:
            async with conn.execute(
                "SELECT COUNT(*) FROM delegate_questions WHERE user_id = ?", (DELEGATE_ID,)
            ) as cursor:
                row = await cursor.fetchone()
                return row[0]

    assert asyncio.run(_questions_left()) == 0

    # staff (роли менеджера) переживает удаление делегатских данных того же id
    assert asyncio.run(db.get_staff_roles(DELEGATE_ID)) == ["reg_manager"]

    # чужой делегат цел
    assert asyncio.run(db.get_user(OTHER_DELEGATE_ID)) is not None
    assert asyncio.run(db.get_balance(OTHER_DELEGATE_ID)) == 10


def test_purge_is_idempotent(tmp_path):
    _ready(tmp_path)
    asyncio.run(_seed_full_footprint(DELEGATE_ID))
    asyncio.run(db.purge_user(DELEGATE_ID))
    second = asyncio.run(db.purge_user(DELEGATE_ID))
    assert all(v == 0 for v in second.values())


def test_purge_deletes_only_that_users_shop_reserve_key(tmp_path):
    """shop_reserve_keys: count и purge снимают ключ удаляемого; чужой остаётся; повтор пуст."""
    _ready(tmp_path)

    async def _insert():
        async with db._connect() as conn:
            await conn.executemany(
                "INSERT INTO shop_reserve_keys "
                "(telegram_id, request_id, item_id, sale_id, response_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    (DELEGATE_ID, "rid-victim", 1, 11, '{"code":"VICT"}'),
                    (OTHER_DELEGATE_ID, "rid-other", 1, 22, '{"code":"KEEP"}'),
                ),
            )
            await conn.commit()

    async def _n(tid: int) -> int:
        async with db._connect() as conn:
            async with conn.execute(
                "SELECT COUNT(*) FROM shop_reserve_keys WHERE telegram_id = ?",
                (tid,),
            ) as cursor:
                row = await cursor.fetchone()
                return row[0]

    asyncio.run(_insert())
    before = asyncio.run(db.count_user_footprint(DELEGATE_ID))
    assert before["coins"] == 1
    assert asyncio.run(_n(DELEGATE_ID)) == 1
    assert asyncio.run(_n(OTHER_DELEGATE_ID)) == 1

    deleted = asyncio.run(db.purge_user(DELEGATE_ID))
    assert deleted["coins"] == 1
    assert asyncio.run(_n(DELEGATE_ID)) == 0
    assert asyncio.run(_n(OTHER_DELEGATE_ID)) == 1

    second = asyncio.run(db.purge_user(DELEGATE_ID))
    assert second["coins"] == 0
    assert asyncio.run(_n(DELEGATE_ID)) == 0
    assert asyncio.run(_n(OTHER_DELEGATE_ID)) == 1


# ── Phase 31/32: auto_reject_log, wave_results, referral_credits ───────────────────────────

def test_purge_deletes_auto_reject_log_and_wave_results_keeps_other_delegate(tmp_path):
    _ready(tmp_path)
    asyncio.run(db.upsert_auto_reject_log(DELEGATE_ID, "[1]", "[\"текст\"]", _now()))
    asyncio.run(db.upsert_auto_reject_log(OTHER_DELEGATE_ID, "[1]", "[\"текст\"]", _now()))
    asyncio.run(db.insert_wave_results(1, [(DELEGATE_ID, 1, 100), (OTHER_DELEGATE_ID, 2, 50)], _now()))

    footprint = asyncio.run(db.count_user_footprint(DELEGATE_ID))
    assert footprint["reject_log"] == 1
    assert footprint["waves"] == 1

    asyncio.run(db.purge_user(DELEGATE_ID))

    assert asyncio.run(db.get_live_auto_reject_log_entry(DELEGATE_ID)) is None
    # чужой след цел
    assert asyncio.run(db.get_live_auto_reject_log_entry(OTHER_DELEGATE_ID)) is not None
    other_wave_rows = asyncio.run(db.get_wave_results(1))
    assert len(other_wave_rows) == 1
    assert other_wave_rows[0]["user_id"] == OTHER_DELEGATE_ID


def test_purge_deletes_referral_credit_earned_as_referrer(tmp_path):
    """Удаляемый амбассадор сам заработал начисление за приглашённого — уходит вместе с ним,
    как и его "coins" (это его личный след)."""
    _ready(tmp_path)
    asyncio.run(db.claim_referral_credit(OTHER_DELEGATE_ID, DELEGATE_ID, 5, None))

    footprint = asyncio.run(db.count_user_footprint(DELEGATE_ID))
    assert footprint["referral_credits"] == 1

    asyncio.run(db.purge_user(DELEGATE_ID))

    assert asyncio.run(db.get_referral_credit(OTHER_DELEGATE_ID)) is None


def test_purge_keeps_referral_credit_row_where_deleted_person_was_invitee(tmp_path):
    """Удаляемый человек был ПРИГЛАШЁННЫМ — строка referral_credits остаётся: заработанные
    пригласившим баллы не отзываются, а сохранённый invitee_id физически (PRIMARY KEY) не
    даёт начислить повторно, если тот же Telegram-аккаунт зарегистрируется заново."""
    _ready(tmp_path)
    asyncio.run(db.claim_referral_credit(DELEGATE_ID, OTHER_DELEGATE_ID, 5, None))

    asyncio.run(db.purge_user(DELEGATE_ID))

    credit = asyncio.run(db.get_referral_credit(DELEGATE_ID))
    assert credit is not None
    assert credit["referrer_id"] == OTHER_DELEGATE_ID

    # повторная попытка начислить за того же приглашённого (например, он снова
    # зарегистрировался тем же Telegram-аккаунтом) не создаёт вторую строку/начисление
    claimed_again = asyncio.run(db.claim_referral_credit(DELEGATE_ID, OTHER_DELEGATE_ID, 5, None))
    assert claimed_again is False


# ── find_user_id_by_username ────────────────────────────────────────────────────────────────

def test_find_user_id_by_username_finds_in_users_case_insensitive_without_at(tmp_path):
    _ready(tmp_path)
    asyncio.run(db.add_user({
        "telegram_id": DELEGATE_ID, "username": "@SeededUser",
        "full_name": "Т", "registration_date": _now(),
    }))
    found = asyncio.run(db.find_user_id_by_username("seededuser"))
    assert found == DELEGATE_ID


def test_find_user_id_by_username_falls_back_to_reg_started(tmp_path):
    _ready(tmp_path)
    asyncio.run(db.mark_reg_started(DELEGATE_ID, "@Dropout"))
    found = asyncio.run(db.find_user_id_by_username("@dropout"))
    assert found == DELEGATE_ID


def test_find_user_id_by_username_unknown_returns_none(tmp_path):
    _ready(tmp_path)
    found = asyncio.run(db.find_user_id_by_username("@nobody"))
    assert found is None


# ── Сторож дрейфа схемы ─────────────────────────────────────────────────────────────────────

DB_SRC_PATH = REPO_ROOT / "database" / "db.py"
_TABLE_BLOCK_RE = re.compile(r"CREATE TABLE IF NOT EXISTS (\w+)(.*?)'''", re.S)
_ID_COLUMN_RE = re.compile(r"^\s*(user_id|telegram_id|chat_id)\b", re.M)


def _tables_with_delegate_id_column() -> set[str]:
    src = DB_SRC_PATH.read_text(encoding="utf-8")
    found = set()
    for name, body in _TABLE_BLOCK_RE.findall(src):
        if _ID_COLUMN_RE.search(body):
            found.add(name)
    return found


def test_every_table_with_delegate_id_column_is_classified():
    """Каждая таблица из DDL init_db с колонкой user_id/telegram_id/chat_id обязана попасть
    либо в USER_PURGE_TABLES, либо в USER_PURGE_EXCLUDED — иначе новая таблица с делегатским
    следом молча остаётся неудаляемой."""
    covered = {t for t, _, _ in db.USER_PURGE_TABLES} | set(db.USER_PURGE_EXCLUDED)
    drifted = _tables_with_delegate_id_column() - covered
    assert not drifted, (
        f"Таблицы с колонкой user_id/telegram_id/chat_id вне USER_PURGE_TABLES и "
        f"USER_PURGE_EXCLUDED: {sorted(drifted)}. Добавь их в один из двух списков в "
        "database/db.py (USER_PURGE_TABLES — если это делегатский след, который нужно "
        "стирать, USER_PURGE_EXCLUDED — если сознательно не трогаем, с комментарием-причиной)."
    )


def test_purge_table_columns_exist_in_schema(tmp_path):
    """Каждая пара (таблица, колонка) из USER_PURGE_TABLES реально существует в схеме после
    init_db — опечатка в имени таблицы/колонки ловится здесь, а не в проде."""
    _ready(tmp_path)

    async def _check():
        async with db._connect() as conn:
            for table, column, _group in db.USER_PURGE_TABLES:
                assert await db._column_exists(conn, table, column), (
                    f"USER_PURGE_TABLES ссылается на {table}.{column}, но такой колонки нет "
                    "в схеме после init_db"
                )

    asyncio.run(_check())


def test_user_purge_tables_is_the_single_list():
    """USER_PURGE_TABLES объявлен ровно один раз в database/db.py (второго списка троек нет)."""
    src = DB_SRC_PATH.read_text(encoding="utf-8")
    assert src.count("USER_PURGE_TABLES: tuple[tuple[str, str, str], ...] = (") == 1


# ── Хендлер handlers/access/admin_purge.py ─────────────────────────────────────────────────────────
# Фейки — по образцу tests/test_roles_phase8.py (запись текстов ответов, edit_text, answer),
# хендлеры вызываются напрямую функцией, как в большинстве admin-тестов проекта.

class _FakeUser:
    def __init__(self, uid):
        self.id = uid


class _FakeEditableMessage:
    def __init__(self):
        self.edits = []

    async def edit_text(self, text, parse_mode=None, reply_markup=None):
        self.edits.append((text, parse_mode, reply_markup))


class _FakeMessage:
    def __init__(self, text, user_id):
        self.text = text
        self.from_user = _FakeUser(user_id)
        self.answers = []

    async def answer(self, text, parse_mode=None, reply_markup=None):
        self.answers.append((text, parse_mode, reply_markup))


class _FakeCallback:
    def __init__(self, data, user_id):
        self.data = data
        self.from_user = _FakeUser(user_id)
        self.message = _FakeEditableMessage()
        self.answer_calls = []

    async def answer(self, text=None, show_alert=False):
        self.answer_calls.append((text, show_alert))


def _import_handlers():
    # Ленивый импорт: handlers.access.admin_purge тянет aiogram + весь пакет handlers, тестам БД-
    # слоя выше он не нужен.
    from handlers.access import admin_purge
    return admin_purge


def test_stranger_without_admin_ids_gets_insufficient_rights_and_nothing_deleted(tmp_path):
    _ready(tmp_path)
    admin_purge = _import_handlers()
    asyncio.run(_seed_full_footprint(DELEGATE_ID, username="@seeded"))
    config.ADMIN_IDS = [ADMIN_ID]  # MANAGER_ID сознательно не суперадмин

    message = _FakeMessage("/delete_user @seeded", MANAGER_ID)
    asyncio.run(admin_purge.cmd_delete_user(message))

    assert message.answers == [("Недостаточно прав.", None, None)]
    assert asyncio.run(db.get_user(DELEGATE_ID)) is not None


def test_delete_user_without_argument_shows_both_format_examples(tmp_path):
    _ready(tmp_path)
    admin_purge = _import_handlers()

    message = _FakeMessage("/delete_user", ADMIN_ID)
    asyncio.run(admin_purge.cmd_delete_user(message))

    text = message.answers[0][0]
    assert "/delete_user 123456789" in text
    assert "@username" in text


def test_delete_user_unknown_username_reports_not_found(tmp_path):
    _ready(tmp_path)
    admin_purge = _import_handlers()

    message = _FakeMessage("/delete_user @нет_такого", ADMIN_ID)
    asyncio.run(admin_purge.cmd_delete_user(message))

    text = message.answers[0][0]
    assert text.startswith("Не нашёл пользователя")


def test_delete_user_card_shows_delegate_summary_and_confirm_keyboard(tmp_path):
    _ready(tmp_path)
    admin_purge = _import_handlers()
    asyncio.run(_seed_full_footprint(DELEGATE_ID, username="@seeded"))

    message = _FakeMessage("/delete_user @seeded", ADMIN_ID)
    asyncio.run(admin_purge.cmd_delete_user(message))

    text, parse_mode, kb = message.answers[0]
    assert "Тестовый Делегат" in text
    assert "@seeded" in text
    assert str(DELEGATE_ID) in text
    assert "Одобрена" in text  # STATUS_LABELS["approved"] — дефолтный статус новой заявки
    assert "Город" in text
    assert "заявка" in text
    assert "сдачи заданий" in text
    assert "Google-таблице" in text
    assert "Вернуть нельзя" in text
    buttons = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert f"delu_go:{DELEGATE_ID}" in buttons
    assert "delu_no" in buttons


def test_delete_user_card_warns_about_staff_roles(tmp_path):
    _ready(tmp_path)
    admin_purge = _import_handlers()
    asyncio.run(_seed_full_footprint(DELEGATE_ID, username="@seeded"))
    asyncio.run(db.add_staff(DELEGATE_ID, "reg_manager", ADMIN_ID))

    message = _FakeMessage("/delete_user @seeded", ADMIN_ID)
    asyncio.run(admin_purge.cmd_delete_user(message))

    text = message.answers[0][0]
    assert "роль" in text.lower()


def test_delete_user_confirm_deletes_and_reports_same_numbers(tmp_path):
    _ready(tmp_path)
    admin_purge = _import_handlers()
    asyncio.run(_seed_full_footprint(DELEGATE_ID, username="@seeded"))
    asyncio.run(db.add_staff(DELEGATE_ID, "reg_manager", ADMIN_ID))

    message = _FakeMessage("/delete_user @seeded", ADMIN_ID)
    asyncio.run(admin_purge.cmd_delete_user(message))
    card_text = message.answers[0][0]

    callback = _FakeCallback(f"delu_go:{DELEGATE_ID}", ADMIN_ID)
    asyncio.run(admin_purge.delete_user_confirm(callback))

    edit_text = callback.message.edits[0][0]
    assert edit_text.startswith("🗑")
    assert "Удалено" in edit_text
    assert "сдачи заданий: 3" in edit_text
    assert "сдачи заданий: 3" in card_text  # те же числа, что показала карточка до удаления

    assert asyncio.run(db.get_user(DELEGATE_ID)) is None
    assert asyncio.run(db.get_staff_roles(DELEGATE_ID)) == ["reg_manager"]


def test_delete_user_confirm_repeated_reports_already_deleted(tmp_path):
    _ready(tmp_path)
    admin_purge = _import_handlers()
    asyncio.run(_seed_full_footprint(DELEGATE_ID, username="@seeded"))

    first = _FakeCallback(f"delu_go:{DELEGATE_ID}", ADMIN_ID)
    asyncio.run(admin_purge.delete_user_confirm(first))

    second = _FakeCallback(f"delu_go:{DELEGATE_ID}", ADMIN_ID)
    asyncio.run(admin_purge.delete_user_confirm(second))

    assert second.message.edits[0][0] == "Уже удалено."


def test_delete_user_cancel_deletes_nothing(tmp_path):
    _ready(tmp_path)
    admin_purge = _import_handlers()
    asyncio.run(_seed_full_footprint(DELEGATE_ID, username="@seeded"))

    callback = _FakeCallback("delu_no", ADMIN_ID)
    asyncio.run(admin_purge.delete_user_cancel(callback))

    assert callback.message.edits[0][0].startswith("Отменено")
    assert asyncio.run(db.get_user(DELEGATE_ID)) is not None


def test_delete_user_confirm_refuses_non_admin_and_keeps_data(tmp_path):
    _ready(tmp_path)
    admin_purge = _import_handlers()
    asyncio.run(_seed_full_footprint(DELEGATE_ID, username="@seeded"))
    config.ADMIN_IDS = [ADMIN_ID]

    callback = _FakeCallback(f"delu_go:{DELEGATE_ID}", MANAGER_ID)
    asyncio.run(admin_purge.delete_user_confirm(callback))

    assert callback.answer_calls == [("Недостаточно прав.", True)]
    assert callback.message.edits == []
    assert asyncio.run(db.get_user(DELEGATE_ID)) is not None
