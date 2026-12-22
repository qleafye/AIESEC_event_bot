"""Путь YouLead от настроек оплаты до отметки входа через реальные роутеры."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest
from aiogram.methods import SendDocument
from aiogram.types import Document

from config import config
from database import db
from database.fsm_storage import SqliteStorage
from domain import cities
from handlers import payment
from handlers.states import Registration
from miniapp import telegram_api
from services.forum.checkin import build_checkin_payload
from tests._dbtpl import fast_init_db
from tests._forum_day_world import FrozenClock, RecordingBot, World, attached_dispatcher
from tests.test_miniapp_routes import _cfg, _client


OWNER, SPB_MANAGER, TYUMEN_MANAGER, VOLUNTEER = range(673001, 673005)
SPB_DELEGATE, TYUMEN_DELEGATE, PAST_DELEGATE = range(673101, 673104)
SPB, TYUMEN = "spb", "tyumen"
CITY_LABELS = {SPB: "Петербург", TYUMEN: "Тюмень"}
SEASON = "YL27"
NAME = "Тестов Делегат"
BANK = {SPB: "БАНК-ТЕСТ-СПБ", TYUMEN: "БАНК-ТЕСТ-ТЮМЕНЬ"}
REASON = "Не видна сумма синтетического платежа"
STATUS = "/app/api/hub/status"
PROFILE = "/app/api/profile"
SCAN = "/app/api/checkin/scan"
STATS = "/app/api/checkin/stats"


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "chain.sqlite"))
    monkeypatch.setattr(config, "ADMIN_IDS", [OWNER])
    monkeypatch.setattr(config, "GOOGLE_SHEET_ID", "")
    monkeypatch.setattr(config, "EVENT_CITIES", "spb|Петербург;tyumen|Тюмень")
    monkeypatch.setattr(config, "EVENT_CITY_DEFAULT", SPB)
    monkeypatch.setattr(payment, "_storage", None)
    monkeypatch.setattr(payment, "_last_receipt_upload", {})
    clock = SimpleNamespace(seconds=1000)
    monkeypatch.setattr(payment, "time", SimpleNamespace(monotonic=lambda: clock.seconds))

    from services.infra import timeutil
    from miniapp import timeutil as miniapp_timeutil
    from dashboard import timeutil as dashboard_timeutil

    monkeypatch.setattr(FrozenClock, "moment", FrozenClock.moment)
    FrozenClock.set_msk(2027, 4, 17, 12, 0)
    for module in (timeutil, miniapp_timeutil, dashboard_timeutil):
        monkeypatch.setattr(module, "datetime", FrozenClock.make_class())

    def telegram(request):
        assert request.url.host == "api.telegram.org"
        assert request.url.path.endswith("/getUserProfilePhotos"), request.url.path
        return httpx.Response(200, json={"ok": True, "result": {"photos": [], "total_count": 0}})

    monkeypatch.setattr(
        telegram_api, "_make_client",
        lambda cfg, timeout: httpx.AsyncClient(transport=httpx.MockTransport(telegram), timeout=timeout),
    )
    fast_init_db()
    previous = cities.all_cities()
    monkeypatch.setattr(cities, "_cities_loaded_at", 0.0)

    async def seed():
        await cities.seed_cities_if_empty()
        await cities.reload_cities()
        assert cities.city_codes() == [SPB, TYUMEN]
        settings = {
            "event_city_enabled": "on",
            "event_type": "conference",
            "event_season": SEASON,
            "registration_mode": "full",
            "full_approval": "auto",
            "consent_enabled": "on",
            "reg_form_status_screen": "on",
            "role_caps_reg_manager": "moderate_reg\nmoderate_receipts\nsettings",
            "checkin_qr_enabled": "on",
            "miniapp_enabled": "on",
            "quiet_hours_enabled": "off",
            "menu_payment": "on",
        }
        for city in CITY_LABELS:
            settings[cities.per_city_key("forum_date", city)] = "17.04.2027"
        for key, value in settings.items():
            await db.set_setting(key, value)
        assert await db.add_staff(SPB_MANAGER, "reg_manager", OWNER, city=SPB)
        assert await db.add_staff(TYUMEN_MANAGER, "reg_manager", OWNER, city=TYUMEN)
        assert await db.add_staff(VOLUNTEER, "volunteer", OWNER, city=SPB)

    def run(check):
        async def go():
            await seed()
            bot = RecordingBot()
            storage = SqliteStorage()
            try:
                with _client(_cfg(config.DB_PATH, admin_ids=(OWNER,), event_city_default=SPB)) as client:
                    with attached_dispatcher() as dispatcher:
                        dispatcher.fsm.storage = storage
                        payment.init_payment_module(storage)
                        await check(World(dispatcher, bot, None, client), clock)
            finally:
                await storage.close()
                await bot.session.close()
        asyncio.run(go())

    try:
        yield run
    finally:
        cities.set_cities_for_test(previous)


def inline_buttons(world, uid, since=0):
    return [
        button
        for call in world.bot.calls[since:]
        if getattr(call, "chat_id", None) == uid
        for row in getattr(getattr(call, "reply_markup", None), "inline_keyboard", ())
        for button in row
    ]


def callback(world, uid, label, since=0):
    matches = [
        button.callback_data for button in inline_buttons(world, uid, since)
        if button.text == label and button.callback_data
    ]
    assert matches, (label, world.bot.texts_to(uid)[-3:])
    return matches[-1]


def reply_button(world, uid, label):
    menu = world.bot.last_markup(uid)
    matches = [
        button.text
        for row in getattr(menu, "keyboard", ())
        for button in row
        if label in button.text
    ]
    assert len(matches) == 1, (label, menu, world.bot.texts_to(uid)[-3:])
    return matches[0]


def json_ok(response):
    assert response.status_code == 200, response.text
    return response.json()


async def configure_payment(world, actor, city, catalog, *, enabled="on"):
    values = {
        cities.per_city_key("payment_options", city): catalog,
        cities.per_city_key("payment_enabled", city): enabled,
        cities.per_city_key("payment_requisites", city): BANK[city],
        cities.per_city_key("payment_deadline", city): "18.04.2027 20:00",
    }
    result = json_ok(world.app_post(actor, "/app/api/admin/settings/batch", {
        "changes": [{"key": key, "value": value} for key, value in values.items()],
        "base_contract": "local",
        "base": {key: None for key in values},
    }))
    assert set(result["saved"]) == set(values), result
    assert {key: await db.get_setting(key) for key in values} == values


async def register(world, uid, city, *, track=None):
    assert await db.get_user(uid) is None
    await world.send(uid, "/start", username=f"synthetic_{uid}")
    assert {b.text for b in inline_buttons(world, uid) if (b.callback_data or "").startswith("city_pick:")} == set(CITY_LABELS.values())
    await world.tap(uid, callback(world, uid, CITY_LABELS[city]))
    if track:
        label = {
            "party_overnight": "🎉 Гости с ночёвкой",
            "party_noovernight": "🎉 Гости без ночёвки",
        }[track]
        await world.tap(uid, callback(world, uid, label))

    consent = [b for b in inline_buttons(world, uid) if (b.callback_data or "").startswith("consent_accept:")]
    assert len(consent) == 1 and "оглас" in consent[0].text
    await world.tap(uid, consent[0].callback_data)
    await world.send(uid, NAME, username=f"synthetic_{uid}")

    context = world.dp.fsm.get_context(bot=world.bot, chat_id=uid, user_id=uid)
    free_text = {
        Registration.age.state: "23",
        Registration.vk.state: "https://vk.com/id173001",
        Registration.university.state: "Синтетический университет",
        Registration.work_sphere.state: "Синтетическая аналитика",
        Registration.missing_skills.state: "Командные обсуждения",
        Registration.expectations.state: "Синтетические практические занятия",
    }
    select_labels = {
        Registration.education_status.state: "Да, в ВУЗе или колледже",
        Registration.course.state: "2",
        Registration.work_status.state: "Нет",
    }
    for _ in range(25):
        state = await context.get_state()
        if state == Registration.confirm.state:
            break
        if state in free_text:
            answer = free_text[state]
        elif state in select_labels:
            answer = reply_button(world, uid, select_labels[state])
        elif state in {Registration.source.state, Registration.select_input.state}:
            markup = world.bot.last_markup(uid)
            assert getattr(markup, "keyboard", None), (state, world.bot.texts_to(uid)[-3:])
            answer = markup.keyboard[0][0].text
        else:
            pytest.fail(f"Неожиданный шаг анкеты {state}: {world.bot.texts_to(uid)[-3:]}")
        await world.send(uid, answer, username=f"synthetic_{uid}")
    assert await context.get_state() == Registration.confirm.state
    await world.send(uid, reply_button(world, uid, "Всё верно"), username=f"synthetic_{uid}")
    row = await db.get_user(uid)
    assert row["event_city"] == city and row["season"] == SEASON
    assert row["participant_type"] == (track or "full") and row["full_name"] == NAME
    assert row["registration_date"]
    assert await db.get_user_consents(uid) == ["personal_data"]
    return context


async def upload(world, uid, file_id):
    await world.send(uid, document=Document(
        file_id=file_id, file_unique_id=file_id, file_name=f"{file_id}.pdf",
        file_size=140, mime_type="application/pdf",
    ))


async def open_admin_queue(world, actor, title):
    start = len(world.bot.calls)
    await world.send(actor, "/admin tools")
    section = "💳 Оплата" if title == "🧾 Чеки" else "📋 Заявки"
    section_button = callback(world, actor, section, start)
    start = len(world.bot.calls)
    await world.tap(actor, section_button)
    queue_button = callback(world, actor, title, start)
    start = len(world.bot.calls)
    await world.tap(actor, queue_button)
    return start


async def assert_payment(uid, financial, file_id=None):
    row = await db.get_user(uid)
    assert row["status"] == "approved"
    assert row["payment_status"] == financial
    if file_id is not None:
        assert row["receipt_file_id"] == file_id
    return row


def test_registration_to_entry_yl(scenario):
    async def check(world, clock):
        await configure_payment(world, SPB_MANAGER, SPB, "Полный|3000|full")
        await configure_payment(world, TYUMEN_MANAGER, TYUMEN, "Тюмень|3400|full")
        uid = SPB_DELEGATE
        ctx = await register(world, uid, SPB)
        row = await assert_payment(uid, "not_paid")
        assert row["payment_option"] == "Полный"
        assert row["payment_due"] == "18.04.2027 20:00"
        assert any(BANK[SPB] in text and "3000" in text for text in world.bot.texts_to(uid))
        assert await ctx.get_state() == Registration.receipt_upload.state
        assert not any((b.callback_data or "").startswith("pay_option:") for b in inline_buttons(world, uid))

        await upload(world, uid, "receipt-first")
        pending = await assert_payment(uid, "receipt_sent", "receipt-first")
        assert await ctx.get_state() is None
        assert await db.get_receipt_pending_count() == 1

        # Менеджер второго города и волонтёр не могут открыть чек из скопированной кнопки.
        start = await open_admin_queue(world, SPB_MANAGER, "🧾 Чеки")
        assert NAME in world.bot.texts_to(SPB_MANAGER)[-1]
        view = callback(world, SPB_MANAGER, "🧾 Чек", start)
        stale = callback(world, SPB_MANAGER, "✅ Подтвердить", start)
        for actor in (TYUMEN_MANAGER, VOLUNTEER):
            before = len(world.bot.alerts())
            await world.tap(actor, view)
            assert len(world.bot.alerts()) == before + 1
            assert not any(isinstance(c, SendDocument) and c.chat_id == actor for c in world.bot.calls)
        await world.tap(SPB_MANAGER, view)
        assert any(
            isinstance(c, SendDocument) and c.chat_id == SPB_MANAGER and c.document == "receipt-first"
            for c in world.bot.calls
        )
        await world.tap(SPB_MANAGER, callback(world, SPB_MANAGER, "❌ Отклонить", start))
        await world.send(SPB_MANAGER, REASON)
        rejected = await assert_payment(uid, "not_paid")
        assert not rejected["paid_at"]
        assert REASON in world.bot.texts_to(uid)[-1]
        assert await db.get_receipt_pending_count() == 0

        await world.send(uid, reply_button(world, uid, "Оплата"))
        assert await ctx.get_state() == Registration.receipt_upload.state
        clock.seconds += 4
        await upload(world, uid, "receipt-second")
        submitted = await assert_payment(uid, "receipt_sent", "receipt-second")
        assert pending["receipt_attempt_id"]
        assert submitted["receipt_attempt_id"] and submitted["receipt_attempt_id"] != pending["receipt_attempt_id"]

        await world.tap(SPB_MANAGER, stale)
        assert "старая карточка" in world.bot.alerts()[-1]
        await assert_payment(uid, "receipt_sent", "receipt-second")
        start = await open_admin_queue(world, SPB_MANAGER, "🧾 Чеки")
        confirm = callback(world, SPB_MANAGER, "✅ Подтвердить", start)
        assert confirm != stale
        await world.tap(SPB_MANAGER, confirm)
        paid = await assert_payment(uid, "paid", "receipt-second")
        assert paid["paid_at"]
        assert await db.get_receipt_pending_count() == 0
        assert any("Оплата подтверждена" in t for t in world.bot.texts_to(uid))

        start = len(world.bot.texts_to(uid))
        await world.tap(SPB_MANAGER, confirm)
        assert "уже обработан" in world.bot.alerts()[-1]
        assert len(world.bot.texts_to(uid)) == start

        status = json_ok(world.app_get(uid, STATUS))
        profile = json_ok(world.app_get(uid, PROFILE))
        assert status["status"] == profile["status"] == "approved"
        assert profile["payment_status"] == "paid"
        assert profile["full_name"] == NAME and profile["city_label"] == CITY_LABELS[SPB]

        await register(world, TYUMEN_DELEGATE, TYUMEN)
        await assert_payment(TYUMEN_DELEGATE, "not_paid")
        await db.add_user({
            "telegram_id": PAST_DELEGATE, "full_name": "Тестов Прошлогодний",
            "event_city": SPB, "season": "YL26", "registration_date": "2026-04-17 10:00:00",
        })
        await db.set_user_status(PAST_DELEGATE, "approved")

        qr = await build_checkin_payload(paid)
        assert qr
        initial = json_ok(world.app_get(OWNER, STATS))
        assert (initial["arrived"], initial["approved"]) == (0, 2)
        assert {c["code"]: (c["arrived"], c["approved"]) for c in initial["cities"]} == {
            SPB: (0, 1), TYUMEN: (0, 1),
        }
        assert await db.get_checkin_status(uid) is None
        entry = None
        for expected in ("new", "duplicate"):
            scan = json_ok(world.app_post(VOLUNTEER, SCAN, {"payload": qr}))
            assert scan["status"] == expected, scan
            assert scan["telegram_id"] == uid
            recorded = await db.get_checkin_status(uid)
            assert recorded["day"] == "2027-04-17" and recorded["is_today"]
            if entry is None:
                entry = recorded
            assert recorded == entry
        report = json_ok(world.app_get(OWNER, STATS))
        assert (report["arrived"], report["approved"]) == (1, 2)
        assert {c["code"]: (c["arrived"], c["approved"]) for c in report["cities"]} == {
            SPB: (1, 1), TYUMEN: (0, 1),
        }
        scoped = json_ok(world.app_get(VOLUNTEER, STATS))
        assert (scoped["arrived"], scoped["approved"], scoped["cities"]) == (1, 1, None)
        assert json_ok(world.app_get(OWNER, STATS)) == report
        assert json_ok(world.app_get(uid, PROFILE))["payment_status"] == "paid"
        assert (await db.get_user(uid))["paid_at"] == paid["paid_at"]

    scenario(check)

def test_manual_approval_unlocks_two_tariffs(scenario):
    async def check(world, _clock):
        from services.infra import background

        uid = TYUMEN_DELEGATE
        await db.set_setting("event_type", "forum")
        await db.set_setting(cities.per_city_key("full_approval", TYUMEN), "manual")
        await configure_payment(world, TYUMEN_MANAGER, TYUMEN,
                                "Обычный|3500|full\nРасширенный|5000|full")

        context = await register(world, uid, TYUMEN)
        row = await db.get_user(uid)
        assert row["status"] == "pending" and row["payment_status"] == "not_paid"
        assert not row["payment_option"]
        assert await context.get_state() is None
        assert BANK[TYUMEN] not in "\n".join(world.bot.texts_to(uid))
        assert not any((b.callback_data or "").startswith("pay_option:") for b in inline_buttons(world, uid))
        pending = json_ok(world.app_get(uid, STATUS))
        assert pending["status"] == "pending" and not pending.get("payment")
        assert world.app_get(uid, PROFILE).status_code == 403

        start = await open_admin_queue(world, TYUMEN_MANAGER, "📋 Заявки")
        await world.tap(TYUMEN_MANAGER, callback(world, TYUMEN_MANAGER, "✅ Одобрить", start))
        await asyncio.wait_for(_wait_for_background(background), timeout=30)
        assert (await db.get_user(uid))["status"] == "approved"
        tariffs = [
            b.text for b in inline_buttons(world, uid)
            if (b.callback_data or "").startswith("pay_option:")
        ]
        assert tariffs == ["Обычный — 3500 ₽", "Расширенный — 5000 ₽"]
        await world.tap(uid, callback(world, uid, "Расширенный — 5000 ₽"))
        row = await assert_payment(uid, "not_paid")
        assert row["payment_option"] == "Расширенный"
        assert BANK[TYUMEN] in world.bot.texts_to(uid)[-1]
        assert await context.get_state() == Registration.receipt_upload.state
        status = json_ok(world.app_get(uid, STATUS))
        assert status["status"] == "approved" and status["payment"]["amount"] == 5000

    scenario(check)


async def _wait_for_background(background):
    while background.pending_count():
        await asyncio.sleep(0.01)


@pytest.mark.parametrize(("track", "tariff", "price"), [
    ("party_overnight", "Ночь", 1800),
    ("party_noovernight", "Только вечер", 900),
])
def test_conference_party_tariffs(scenario, track, tariff, price):
    async def check(world, _clock):
        await db.set_setting("party_enabled", "on")
        await db.set_setting("party_fork_question", "on")
        await db.set_setting("party_approval", "auto")
        await configure_payment(
            world, SPB_MANAGER, SPB,
            "Полный|3000|full\nНочь|1800|party_overnight\nТолько вечер|900|party_noovernight",
        )
        uid = SPB_DELEGATE
        context = await register(world, uid, SPB, track=track)
        row = await assert_payment(uid, "not_paid")
        assert row["payment_option"] == tariff
        assert any(
            tariff in text and str(price) in text and BANK[SPB] in text
            for text in world.bot.texts_to(uid)
        )
        assert await context.get_state() == Registration.receipt_upload.state

    scenario(check)


@pytest.mark.parametrize("case", ["missing", "free", "disabled"])
def test_registration_without_payable_tariff(scenario, case):
    async def check(world, _clock):
        # Короткая анкета для граничных сценариев тарифов. Трек делегата остаётся full.
        for field in ("vk", "education", "university", "course", "study_field", "work",
                      "work_sphere", "skills", "expectations", "source"):
            await db.set_setting(f"reg_q_{field}", "off")
        catalog = {
            "missing": "Только вечеринка|1000|party_overnight",
            "free": "Свободный вход|0|full\nРасширенный|3000|full",
            "disabled": "Полный|3000|full",
        }[case]
        await configure_payment(world, SPB_MANAGER, SPB, catalog,
                                enabled="off" if case == "disabled" else "on")
        uid = SPB_DELEGATE
        context = await register(world, uid, SPB)
        if case == "free":
            await world.tap(uid, callback(world, uid, "Свободный вход — 0 ₽"))
            assert (await db.get_user(uid))["payment_option"] == "Свободный вход"
        else:
            assert BANK[SPB] not in "\n".join(world.bot.texts_to(uid))
            assert not any((b.callback_data or "").startswith("pay_option:") for b in inline_buttons(world, uid))
        row = await assert_payment(uid, "not_paid")
        assert not row["paid_at"] and not row["receipt_file_id"]
        assert await context.get_state() is None
        status = json_ok(world.app_get(uid, STATUS))
        assert status["status"] == "approved" and not status.get("payment")

    scenario(check)


def test_hidden_city_not_offered_at_start(scenario):
    async def check(world, _clock):
        await world.send(SPB_DELEGATE, "/start")
        previous = callback(world, SPB_DELEGATE, CITY_LABELS[TYUMEN])
        await db.set_setting("city_enabled__tyumen", "off")
        await world.tap(SPB_DELEGATE, previous)
        assert await db.get_reg_started_city(SPB_DELEGATE) is None
        assert world.bot.alerts()
        await world.send(TYUMEN_DELEGATE, "/start")
        options = {
            b.callback_data for b in inline_buttons(world, TYUMEN_DELEGATE)
            if (b.callback_data or "").startswith("city_pick:")
        }
        assert "city_pick:tyumen" not in options
        assert await db.get_reg_started_city(TYUMEN_DELEGATE) == SPB

    scenario(check)
