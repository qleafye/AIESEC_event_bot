"""Phase 28 Plan 09 (SU-09/SU-10): персональный остаток вопросов в догонялке + тумблер
имени файла резюме в облаке.

pytest-asyncio недоступен в этом окружении — async через `asyncio.run(...)`, временная БД —
`config.DB_PATH` на `tmp_path` (та же конвенция, что `tests/test_quiet_hours_260904.py` и
`tests/test_reg_finalize.py`).

Задача 1 (`services/scheduler.py::nudge_incomplete_registrations`/`_nudge_remaining_for`):
- без `{remaining}` текст уходит как есть; черновик джоба всё равно читает — сверить свежесть
  правки с городским порогом (широкое SQL-окно в 1 минуту само этого не делает);
- с `{remaining}` — свой остаток на каждого кандидата, `.replace`, не `.format`;
- черновик не прочитался -> человеческое слово вместо числа, никогда не голые фигурные скобки;
- `mark_nudged` (D-14, ровно один раз) и тихие часы (пропуск без пометки) не тронуты.

Задача 2 (`handlers/registration.py::_resume_file_stem` mode / `services/registration/reg_finalize.py`):
- реестровый тумблер `resume_filename_short_mode` включает режим "id" (только ID + дата) в
  `post_finalize`; сама `_resume_file_stem` остаётся чистой sync-функцией (Pitfall 4).
"""
import asyncio

from config import config
from database import db
from tests._dbtpl import fast_init_db


DELEGATE_A = 940901
DELEGATE_B = 940902
DELEGATE_MISSING = 940903
DELEGATE_ONESHOT = 940904
DELEGATE_QUIET = 940905
DELEGATE_PLAIN = 940906


def _ready(tmp_path, name):
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()


class _FakeMeBot:
    """Тот же приём, что `tests/test_quiet_hours_260904.py`: `get_me()` для `_nudge_keyboard`,
    `send_message` копит (chat_id, text) без реального похода в Telegram."""

    def __init__(self):
        self.sent = []

    async def get_me(self):
        class _Me:
            username = "test_bot"
        return _Me()

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        self.sent.append((chat_id, text))


def _patch_common(monkeypatch, sched, db_mod, *, candidates, nudge_text, marked_out):
    async def fake_get_candidates(_cutoff):
        return list(candidates)

    async def fake_mark_nudged(uid):
        marked_out.append(uid)

    async def fake_started(tid):
        return {"telegram_id": tid, "event_city": None, "started_at": "2020-01-01 00:00:00"}

    async def fake_city_setting(key, city_code=None):
        canned = {
            "nudge_enabled": "on",
            "nudge_after_minutes": "120",
            "nudge_text": nudge_text,
        }
        if key in canned:
            return canned[key]
        from domain.cities import get_setting_typed_for_city as real_for_city
        return await real_for_city(key, city_code)

    monkeypatch.setattr(db_mod, "get_nudge_candidates", fake_get_candidates)
    monkeypatch.setattr(db_mod, "mark_nudged", fake_mark_nudged)
    monkeypatch.setattr(db_mod, "get_reg_started_by_id", fake_started)
    monkeypatch.setattr(sched, "get_setting_typed_for_city", fake_city_setting)

    async def _seed():
        # Джоба заново читает reg_started и городские nudge_* (не модульный get_setting).
        await db_mod.set_setting("nudge_enabled", "on")
        await db_mod.set_setting("nudge_after_minutes", "120")
        await db_mod.set_setting("nudge_text", nudge_text)
        async with db_mod._connect() as conn:
            for tid in candidates:
                await conn.execute(
                    "INSERT OR REPLACE INTO reg_started (telegram_id, username, started_at) "
                    "VALUES (?, ?, ?)",
                    (tid, "@u", "2020-01-01 10:00:00"),
                )
            await conn.commit()

    asyncio.run(_seed())


# ── Задача 1: без {remaining} — текст как есть, черновик только для свежести правки ────────

def test_nudge_without_placeholder_unchanged(tmp_path, monkeypatch):
    _ready(tmp_path, "nudge_plain.db")
    from services import scheduler as sched
    from database import db as db_mod

    marked = []
    _patch_common(
        monkeypatch, sched, db_mod,
        candidates=[DELEGATE_PLAIN], nudge_text="Продолжите анкету, пожалуйста",
        marked_out=marked,
    )

    async def fake_get_reg_draft(_tid):
        return {"updated_at": "2020-01-01 00:00:00"}
    monkeypatch.setattr(db_mod, "get_reg_draft", fake_get_reg_draft)

    bot = _FakeMeBot()
    sched._bot = bot
    asyncio.run(sched.nudge_incomplete_registrations())

    assert bot.sent == [(DELEGATE_PLAIN, "Продолжите анкету, пожалуйста")]
    assert marked == [DELEGATE_PLAIN]


# ── Задача 1: с {remaining} — свой остаток на КАЖДОГО кандидата ───────────────────────────

def test_nudge_substitutes_per_candidate(tmp_path, monkeypatch):
    _ready(tmp_path, "nudge_per_candidate.db")
    from services import scheduler as sched
    from database import db as db_mod
    import domain.regform.engine as reg_engine

    marked = []
    _patch_common(
        monkeypatch, sched, db_mod,
        candidates=[DELEGATE_A, DELEGATE_B], nudge_text="Осталось {remaining} вопросов",
        marked_out=marked,
    )

    drafts = {
        DELEGATE_A: {"answers": {"age": "20"}, "event_city": None},   # 2 из 3 не отвечены
        DELEGATE_B: {"answers": {}, "event_city": None},              # 3 из 3 не отвечены
    }

    async def fake_get_reg_draft(tid):
        return drafts.get(tid)

    async def fake_enabled_steps(_answers, _city=None):
        return ["age", "phone", "email"]

    monkeypatch.setattr(db_mod, "get_reg_draft", fake_get_reg_draft)
    monkeypatch.setattr(reg_engine, "enabled_steps", fake_enabled_steps)

    bot = _FakeMeBot()
    sched._bot = bot
    asyncio.run(sched.nudge_incomplete_registrations())

    sent_by_id = dict(bot.sent)
    assert sent_by_id[DELEGATE_A] == "Осталось 2 вопросов"
    assert sent_by_id[DELEGATE_B] == "Осталось 3 вопросов"
    assert sent_by_id[DELEGATE_A] != sent_by_id[DELEGATE_B]
    assert sorted(marked) == [DELEGATE_A, DELEGATE_B]


# ── Задача 1: черновика нет — человеческое слово, НИКОГДА не голые скобки ─────────────────

def test_nudge_fallback_when_draft_missing(tmp_path, monkeypatch):
    _ready(tmp_path, "nudge_fallback.db")
    from services import scheduler as sched
    from database import db as db_mod

    marked = []
    _patch_common(
        monkeypatch, sched, db_mod,
        candidates=[DELEGATE_MISSING], nudge_text="Осталось {remaining} вопросов",
        marked_out=marked,
    )

    async def fake_get_reg_draft(_tid):
        return None
    monkeypatch.setattr(db_mod, "get_reg_draft", fake_get_reg_draft)

    bot = _FakeMeBot()
    sched._bot = bot
    asyncio.run(sched.nudge_incomplete_registrations())

    assert len(bot.sent) == 1
    text = bot.sent[0][1]
    assert "{" not in text and "}" not in text
    # дефолт реестрового ключа nudge_remaining_fallback_text — «несколько»
    assert text == "Осталось несколько вопросов"


# ── Задача 1: mark_nudged по-прежнему ровно один раз (D-14) ───────────────────────────────

def test_nudge_still_one_shot(tmp_path, monkeypatch):
    _ready(tmp_path, "nudge_oneshot.db")
    from services import scheduler as sched
    from database import db as db_mod
    import domain.regform.engine as reg_engine

    marked = []
    _patch_common(
        monkeypatch, sched, db_mod,
        candidates=[DELEGATE_ONESHOT], nudge_text="Осталось {remaining} вопросов",
        marked_out=marked,
    )

    async def fake_get_reg_draft(_tid):
        return {"answers": {}, "event_city": None}

    async def fake_enabled_steps(_answers, _city=None):
        return ["age"]

    monkeypatch.setattr(db_mod, "get_reg_draft", fake_get_reg_draft)
    monkeypatch.setattr(reg_engine, "enabled_steps", fake_enabled_steps)

    bot = _FakeMeBot()
    sched._bot = bot
    asyncio.run(sched.nudge_incomplete_registrations())

    assert marked == [DELEGATE_ONESHOT]
    assert marked.count(DELEGATE_ONESHOT) == 1


# ── Задача 1: тихие часы — пропуск без mark_nudged (старт уже есть, дело в окне) ─────────

def test_nudge_respects_quiet_hours(tmp_path, monkeypatch):
    _ready(tmp_path, "nudge_quiet.db")
    from services import scheduler as sched
    from database import db as db_mod
    from services.comms import quiet_hours

    marked = []
    _patch_common(
        monkeypatch, sched, db_mod,
        candidates=[DELEGATE_QUIET], nudge_text="Осталось {remaining} вопросов",
        marked_out=marked,
    )

    from datetime import datetime

    quiet_seen = []

    async def fake_defer_until(_now, uid):
        quiet_seen.append(uid)
        return datetime(2026, 9, 8, 9, 0, 0)  # «спит» -- конец окна тихих часов
    monkeypatch.setattr(quiet_hours, "defer_until", fake_defer_until)

    async def fake_get_reg_draft(_tid):
        return {"updated_at": "2020-01-01 00:00:00", "answers": {}, "event_city": None}
    monkeypatch.setattr(db_mod, "get_reg_draft", fake_get_reg_draft)

    bot = _FakeMeBot()
    sched._bot = bot
    asyncio.run(sched.nudge_incomplete_registrations())

    assert quiet_seen == [DELEGATE_QUIET]
    assert bot.sent == []
    assert marked == []


def test_nudge_remaining_fallback_follows_candidate_city(tmp_path, monkeypatch):
    """Слово вместо числа берётся из города кандидата и подставляется в уже выбранный текст.

    Свой город, чужой, пустое поле, отсутствие города, «все города», выключенный город
    и выключенный модуль. Если остаток — число, слово не используется. Без {remaining}
    этот ключ не читается.
    """
    import time

    import domain.cities as cities_mod
    import domain.regform.engine as reg_engine
    from services import scheduler as sched

    key = "nudge_remaining_fallback_text"
    own, foreign, noch, allc, offc = 941001, 941002, 941003, 941004, 941005
    empty_id, module_id, number_id, plain_id = 941006, 941007, 941008, 941009
    common, msk_word, kzn_word = "ОБЩСЛОВО", "МОССЛОВО", "КАЗСЛОВО"
    template = "Осталось {remaining}"
    assert cities_mod.is_per_city(key) is True

    _ready(tmp_path, "nudge_fallback_city.db")
    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    seen: list[tuple[str, str | None]] = []
    real = cities_mod.get_setting_typed_for_city

    async def wrapped(setting_key, city_code=None):
        seen.append((setting_key, city_code))
        return await real(setting_key, city_code)

    monkeypatch.setattr(sched, "get_setting_typed_for_city", wrapped)

    async def seed(tid, city):
        async with db._connect() as conn:
            await conn.execute(
                "INSERT INTO reg_started (telegram_id, username, started_at, event_city) "
                "VALUES (?, ?, ?, ?)",
                (tid, "@u", "2020-01-01 10:00:00", city),
            )
            await conn.commit()

    async def seed_draft(tid):
        async with db._connect() as conn:
            await conn.execute(
                "INSERT INTO reg_drafts "
                "(telegram_id, kind, answers, updated_by, updated_at, created_at) "
                "VALUES (?, 'bot', '{}', 'bot', '2020-01-01 00:00:00', '2020-01-01 00:00:00')",
                (tid,),
            )
            await conn.commit()

    def run():
        bot = _FakeMeBot()
        sched._bot = bot
        asyncio.run(sched.nudge_incomplete_registrations())
        return dict(bot.sent)

    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        asyncio.run(db.set_setting("event_city_enabled", "on"))
        asyncio.run(db.set_setting("nudge_enabled", "on"))
        asyncio.run(db.set_setting("nudge_after_minutes", "120"))
        asyncio.run(db.set_setting("nudge_text", template))
        asyncio.run(db.set_setting(key, common))
        asyncio.run(db.set_setting(cities_mod.per_city_key(key, "msk"), msk_word))
        asyncio.run(db.set_setting(cities_mod.per_city_key(key, "kzn"), kzn_word))

        for tid, city in (
            (own, "msk"), (foreign, "spb"), (noch, None), (allc, "*"), (offc, "kzn"),
        ):
            asyncio.run(seed(tid, city))
        sent = run()
        assert sent[own] == f"Осталось {msk_word}"
        assert sent[foreign] == f"Осталось {common}"
        assert sent[noch] == f"Осталось {common}"
        assert sent[allc] == f"Осталось {common}"
        assert sent[offc] == f"Осталось {kzn_word}"
        assert {city for setting_key, city in seen if setting_key == key} == {
            "msk", "spb", None, "*", "kzn",
        }

        asyncio.run(db.set_setting(cities_mod.per_city_key(key, "msk"), ""))
        asyncio.run(seed(empty_id, "msk"))
        assert run()[empty_id] == f"Осталось {common}"
        asyncio.run(db.set_setting(cities_mod.per_city_key(key, "msk"), msk_word))

        asyncio.run(db.set_setting("event_city_enabled", "off"))
        asyncio.run(seed(module_id, "msk"))
        assert run()[module_id] == f"Осталось {common}"
        asyncio.run(db.set_setting("event_city_enabled", "on"))

        async def two_steps(_answers, _city=None):
            return ["age", "phone"]

        monkeypatch.setattr(reg_engine, "enabled_steps", two_steps)
        asyncio.run(seed(number_id, "msk"))
        asyncio.run(seed_draft(number_id))
        seen.clear()
        number_text = run()[number_id]
        assert number_text == "Осталось 2"
        assert msk_word not in number_text and common not in number_text
        assert not any(setting_key == key for setting_key, _city in seen)

        asyncio.run(db.set_setting("nudge_text", "Продолжите анкету"))
        asyncio.run(seed(plain_id, "msk"))
        seen.clear()
        assert run()[plain_id] == "Продолжите анкету"
        assert not any(setting_key == key for setting_key, _city in seen)
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


# ── Задача 2: тумблер имени файла резюме — post_finalize читает реестр ────────────────────

def test_finalize_passes_mode_from_registry(tmp_path, monkeypatch):
    _ready(tmp_path, "resume_mode_finalize.db")
    from services.registration import reg_finalize as rf
    from services.registration import nextcloud as nextcloud_mod

    UID = 940950

    async def scenario():
        await db.add_user({
            "telegram_id": UID, "full_name": "Иван Петров", "username": "@qleafye",
            "registration_date": "2026-09-07 10:00:00", "event_city": None,
            "participant_type": "full",
        })
        await db.set_user_status(UID, "approved")
        await db.set_setting("resume_filename_short_mode", "on")

        upload_calls = []

        async def fake_upload_resume(bot, file_id, filename):
            upload_calls.append(filename)
            return "https://cloud.example.org/s/TOK/download?path=%2F&files=x.pdf"

        monkeypatch.setattr(nextcloud_mod, "upload_resume", fake_upload_resume)

        class _FakeBot:
            async def send_message(self, *a, **kw):
                pass

        await rf.post_finalize(
            _FakeBot(), UID, "new",
            resume_file_id="FILE1", resume_file_name="resume.pdf",
        )
        return upload_calls

    calls = asyncio.run(scenario())
    assert calls, "upload_resume должен быть вызван"
    filename = calls[0]
    # режим "id" -- ни ФИО, ни ник в имени файла, только id + дата
    assert "Иван" not in filename
    assert "qleafye" not in filename
    assert filename.startswith(f"{UID}_")
    assert filename.endswith(".pdf")
