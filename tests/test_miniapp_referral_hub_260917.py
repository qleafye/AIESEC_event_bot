"""Приёмка 17.09 (п.1/2): постоянное место реф-ссылки в хабе делегата (`GET /app/api/hub` ->
`referral`) + пояснение под ссылкой амбассадора, упоминающее это место (`{section}` подставляет
`miniapp_hub_referral_label_text`).

Правило видимости — ТО ЖЕ, что у кнопки чата «🔗 Моя реферальная ссылка»
(`keyboards/builders.py::MENU_BUTTONS`, тумблер `menu_referral`): сам маршрут уже требует
`delegate_gate` (аналог `ensure_registered`), здесь дополнительно проверяется тот же тумблер.
Число приглашённых — второй, независимый тумблер `menu_invites` (кнопка «👥 Мои приглашённые»).

Харнесс — тот же приём, что `tests/test_miniapp_hub_status_260904.py`.
"""
from __future__ import annotations

import asyncio

import pytest

from database import db as bot_db

from tests.test_miniapp_routes import (
    DELEGATE_ID,
    PENDING_ID,
    REJECTED_ID,
    _cfg,
    _client,
    _hdr,
    _set,
    _standard_seed,
    _use_tmp_db,
)


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def client(tmp_path):
    db_path = _use_tmp_db(tmp_path, "miniapp_referral_hub.db")
    _standard_seed()
    return _client(_cfg(db_path))


def test_referral_present_by_default_and_uses_amb_link_format(client):
    """Формат ссылки — тот же, что у кнопки меню «🔗 Моя реферальная ссылка»
    (`handlers/user_actions.py::my_referral_link`): `?start=<telegram_id>`, БЕЗ префикса
    `amb_` — тот формат принадлежит отдельному потоку «Хочу свою ссылку» финального экрана
    анкеты (`handlers/reg/reg_ambassador.py`) и сюда не переносится."""
    body = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID)).json()
    referral = body["referral"]
    assert referral is not None
    assert referral["link"] == f"https://t.me/YouLead_test_bot?start=amb_{DELEGATE_ID}"
    assert referral["label"]
    assert referral["copy_button"]
    assert referral["copied_toast"]
    # Никто ещё не зарегистрировался по ссылке — count=0, строка всё равно есть (тумблер
    # menu_invites включён по умолчанию).
    assert referral["invites_text"]


def test_referral_hidden_when_menu_referral_toggle_off(client):
    """Тот же тумблер, что прячет кнопку в чате, прячет и постоянное место в приложении —
    одно правило видимости на обе поверхности."""
    _set("menu_referral", "off")
    body = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID)).json()
    assert body["referral"] is None


def test_referral_invites_text_hidden_when_menu_invites_toggle_off(client):
    """Второй, независимый тумблер (кнопка «👥 Мои приглашённые») — выключен -> ссылка
    остаётся, счётчика нет."""
    _set("menu_invites", "off")
    body = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID)).json()
    referral = body["referral"]
    assert referral is not None
    assert referral["link"]
    assert referral["invites_text"] is None


def _fill_city(telegram_id: int, city):
    async def write():
        async with bot_db._connect() as conn:
            await conn.execute(
                "UPDATE users SET event_city = ? WHERE telegram_id = ?",
                (city, telegram_id),
            )
            await conn.commit()

    _run(write())


def test_referral_invites_text_follows_delegate_city(client):
    """Своя строка числа приглашённых видна только городу делегата.

    Число подставляется в уже выбранный текст. Чужой город, пустое поле,
    отсутствие города, «все города» и выключенный модуль совпадают с общим.
    Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_referral_invites_text"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ {count}")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД {count}")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ {count}")

        def line(city):
            _fill_city(DELEGATE_ID, city)
            body = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID)).json()
            text = body["referral"]["invites_text"]
            return text.split("\n", 1)[0]

        assert line("msk") == "ГОРОД 0"
        assert "{count}" not in line("msk")
        assert line("spb") == "ОБЩАЯ 0"
        assert line("kzn") == "ВЫКЛ 0"
        assert line(None) == "ОБЩАЯ 0"
        assert line("*") == "ОБЩАЯ 0"

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert line("msk") == "ОБЩАЯ 0"
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД {count}")
        _set("event_city_enabled", "off")
        assert line("msk") == "ОБЩАЯ 0"
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_referral_label_follows_delegate_city(client):
    """Своя подпись раздела видна только городу делегата.

    Чужой город, пустое поле, отсутствие города, «все города» и выключенный
    модуль совпадают с общим. Выключенный город с заполненным полем видит своё.
    Пояснение в приложении подставляет ту же подпись.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_referral_label_text"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ")

        def shown(city):
            _fill_city(DELEGATE_ID, city)
            hub = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID)).json()
            note = client.post("/app/api/reg/ambassador", headers=_hdr(DELEGATE_ID)).json()["note"]
            return hub["referral"]["label"], note

        label, note = shown("msk")
        assert label == "ГОРОД"
        assert "ГОРОД" in note and "{section}" not in note
        label, note = shown("spb")
        assert label == "ОБЩАЯ"
        assert "ОБЩАЯ" in note and "ГОРОД" not in note
        assert shown("kzn")[0] == "ВЫКЛ"
        assert shown(None)[0] == "ОБЩАЯ"
        assert shown("*")[0] == "ОБЩАЯ"

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk")[0] == "ОБЩАЯ"
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set("event_city_enabled", "off")
        assert shown("msk")[0] == "ОБЩАЯ"
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_referral_copy_button_follows_delegate_city(client):
    """Своя кнопка «Скопировать» видна только городу делегата.

    Хаб и блок своей ссылки совпадают. Чужой город, пустое поле, отсутствие
    города, «все города» и выключенный модуль совпадают с общим. Выключенный
    город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_form_ambassador_copy_button_text"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ")

        def shown(city):
            _fill_city(DELEGATE_ID, city)
            hub = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID)).json()
            link = client.post("/app/api/reg/ambassador", headers=_hdr(DELEGATE_ID)).json()
            return hub["referral"]["copy_button"], link["copy_button"]

        assert shown("msk") == ("ГОРОД", "ГОРОД")
        assert shown("spb") == ("ОБЩАЯ", "ОБЩАЯ")
        assert shown("kzn") == ("ВЫКЛ", "ВЫКЛ")
        assert shown(None) == ("ОБЩАЯ", "ОБЩАЯ")
        assert shown("*") == ("ОБЩАЯ", "ОБЩАЯ")

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == ("ОБЩАЯ", "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set("event_city_enabled", "off")
        assert shown("msk") == ("ОБЩАЯ", "ОБЩАЯ")
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_ambassador_link_heading_follows_delegate_city(client):
    """Свой заголовок «Твоя ссылка» виден только городу делегата.

    Чужой город, пустое поле, отсутствие города, «все города» и выключенный
    модуль совпадают с общим. Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_form_ambassador_link_heading_text"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ")

        def shown(city):
            _fill_city(DELEGATE_ID, city)
            link = client.post("/app/api/reg/ambassador", headers=_hdr(DELEGATE_ID)).json()
            return link["heading"]

        assert shown("msk") == "ГОРОД"
        assert shown("spb") == "ОБЩАЯ"
        assert shown("kzn") == "ВЫКЛ"
        assert shown(None) == "ОБЩАЯ"
        assert shown("*") == "ОБЩАЯ"

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == "ОБЩАЯ"
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set("event_city_enabled", "off")
        assert shown("msk") == "ОБЩАЯ"
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_balance_eyebrow_follows_delegate_city(client):
    """Своя надпись над баллами видна только городу делегата.

    Чужой город, пустое поле, отсутствие города, «все города» и выключенный
    модуль совпадают с общим. Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_balance_eyebrow"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ")

        def shown(city):
            _fill_city(DELEGATE_ID, city)
            hub = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID)).json()
            return hub["balance_eyebrow"]

        assert shown("msk") == "ГОРОД"
        assert shown("spb") == "ОБЩАЯ"
        assert shown("kzn") == "ВЫКЛ"
        assert shown(None) == "ОБЩАЯ"
        assert shown("*") == "ОБЩАЯ"

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == "ОБЩАЯ"
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set("event_city_enabled", "off")
        assert shown("msk") == "ОБЩАЯ"
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_balance_unit_follows_delegate_city(client):
    """Своё слово после числа баллов видно только городу делегата.

    Хаб и рейтинг совпадают. Чужой город, пустое поле, отсутствие города,
    «все города» и выключенный модуль совпадают с общим. Выключенный город
    с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_balance_unit"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ")

        def shown(city):
            _fill_city(DELEGATE_ID, city)
            hub = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID)).json()
            board = client.get("/app/api/leaderboard", headers=_hdr(DELEGATE_ID))
            assert board.status_code == 200, board.text
            return hub["balance_unit"], board.json()["unit"]

        assert shown("msk") == ("ГОРОД", "ГОРОД")
        assert shown("spb") == ("ОБЩАЯ", "ОБЩАЯ")
        assert shown("kzn") == ("ВЫКЛ", "ВЫКЛ")
        assert shown(None) == ("ОБЩАЯ", "ОБЩАЯ")
        assert shown("*") == ("ОБЩАЯ", "ОБЩАЯ")

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == ("ОБЩАЯ", "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set("event_city_enabled", "off")
        assert shown("msk") == ("ОБЩАЯ", "ОБЩАЯ")
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_days_fact_follows_delegate_city(client):
    """Свой шаблон «дней до старта» виден только городу делегата.

    Число подставляется в уже выбранный текст. Чужой город, пустое поле,
    отсутствие города, «все города» и выключенный модуль совпадают с общим.
    Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_days_fact_text"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set("miniapp_hub_countdown_date", "12.03.2027")
        _set(key, "ОБЩАЯ {days}")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД {days}")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ {days}")

        def shown(city):
            _fill_city(DELEGATE_ID, city)
            hub = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID)).json()
            fact = hub["days_fact"]
            assert fact and " " in fact, fact
            word, days = fact.rsplit(" ", 1)
            assert days.isdigit(), fact
            return word, days

        word, days = shown("msk")
        assert word == "ГОРОД"
        assert shown("spb") == ("ОБЩАЯ", days)
        assert shown("kzn") == ("ВЫКЛ", days)
        assert shown(None) == ("ОБЩАЯ", days)
        assert shown("*") == ("ОБЩАЯ", days)

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == ("ОБЩАЯ", days)
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД {days}")
        _set("event_city_enabled", "off")
        assert shown("msk") == ("ОБЩАЯ", days)
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_next_eyebrow_follows_delegate_city(client):
    """Свой надзаголовок «Следующее» виден только городу делегата.

    Чужой город, пустое поле, отсутствие города, «все города» и выключенный
    модуль совпадают с общим. Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_next_eyebrow"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ")

        def shown(city):
            _fill_city(DELEGATE_ID, city)
            hub = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID)).json()
            return hub["next_eyebrow"]

        assert shown("msk") == "ГОРОД"
        assert shown("spb") == "ОБЩАЯ"
        assert shown("kzn") == "ВЫКЛ"
        assert shown(None) == "ОБЩАЯ"
        assert shown("*") == "ОБЩАЯ"

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == "ОБЩАЯ"
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set("event_city_enabled", "off")
        assert shown("msk") == "ОБЩАЯ"
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_pending_body_follows_applicant_city(client):
    """Свой текст «Анкета на проверке» виден только городу заявки.

    Число дней подставляется в уже выбранный текст. Чужой город, пустое поле,
    отсутствие города, «все города» и выключенный модуль совпадают с общим.
    Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_pending_body_text"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ {days}")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД {days}")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ {days}")

        def shown(city):
            _fill_city(PENDING_ID, city)
            plate = client.get("/app/api/hub/status", headers=_hdr(PENDING_ID))
            assert plate.status_code == 200, plate.text
            fact = plate.json()["body"]
            assert fact and " " in fact, fact
            word, days = fact.rsplit(" ", 1)
            assert days.isdigit(), fact
            return word, days

        word, days = shown("msk")
        assert word == "ГОРОД"
        assert shown("spb") == ("ОБЩАЯ", days)
        assert shown("kzn") == ("ВЫКЛ", days)
        assert shown(None) == ("ОБЩАЯ", days)
        assert shown("*") == ("ОБЩАЯ", days)

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == ("ОБЩАЯ", days)
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД {days}")
        _set("event_city_enabled", "off")
        assert shown("msk") == ("ОБЩАЯ", days)
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_pending_heading_follows_applicant_city(client):
    """Свой заголовок «Анкета на проверке» виден только городу заявки.

    Чужой город, пустое поле, отсутствие города, «все города» и выключенный
    модуль совпадают с общим. Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_pending_heading_text"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ")

        def shown(city):
            _fill_city(PENDING_ID, city)
            plate = client.get("/app/api/hub/status", headers=_hdr(PENDING_ID))
            assert plate.status_code == 200, plate.text
            return plate.json()["heading"]

        assert shown("msk") == "ГОРОД"
        assert shown("spb") == "ОБЩАЯ"
        assert shown("kzn") == "ВЫКЛ"
        assert shown(None) == "ОБЩАЯ"
        assert shown("*") == "ОБЩАЯ"

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == "ОБЩАЯ"
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set("event_city_enabled", "off")
        assert shown("msk") == "ОБЩАЯ"
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_rejected_body_follows_applicant_city(client):
    """Свой текст «Заявка отклонена» виден только городу заявки.

    Чужой город, пустое поле, отсутствие города, «все города» и выключенный
    модуль совпадают с общим. Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_rejected_body_text"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ")

        def shown(city):
            _fill_city(REJECTED_ID, city)
            plate = client.get("/app/api/hub/status", headers=_hdr(REJECTED_ID))
            assert plate.status_code == 200, plate.text
            return plate.json()["body"]

        assert shown("msk") == "ГОРОД"
        assert shown("spb") == "ОБЩАЯ"
        assert shown("kzn") == "ВЫКЛ"
        assert shown(None) == "ОБЩАЯ"
        assert shown("*") == "ОБЩАЯ"

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == "ОБЩАЯ"
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set("event_city_enabled", "off")
        assert shown("msk") == "ОБЩАЯ"
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_rejected_cta_follows_applicant_city(client):
    """Своя кнопка «Подать заново» видна только городу заявки.

    Чужой город, пустое поле, отсутствие города, «все города» и выключенный
    модуль совпадают с общим. Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_rejected_cta_text"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ")

        def shown(city):
            _fill_city(REJECTED_ID, city)
            plate = client.get("/app/api/hub/status", headers=_hdr(REJECTED_ID))
            assert plate.status_code == 200, plate.text
            return plate.json()["cta_text"]

        assert shown("msk") == "ГОРОД"
        assert shown("spb") == "ОБЩАЯ"
        assert shown("kzn") == "ВЫКЛ"
        assert shown(None) == "ОБЩАЯ"
        assert shown("*") == "ОБЩАЯ"

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == "ОБЩАЯ"
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set("event_city_enabled", "off")
        assert shown("msk") == "ОБЩАЯ"
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_rejected_heading_follows_applicant_city(client):
    """Свой заголовок «Заявка отклонена» виден только городу заявки.

    Чужой город, пустое поле, отсутствие города, «все города» и выключенный
    модуль совпадают с общим. Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_rejected_heading_text"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ")

        def shown(city):
            _fill_city(REJECTED_ID, city)
            plate = client.get("/app/api/hub/status", headers=_hdr(REJECTED_ID))
            assert plate.status_code == 200, plate.text
            return plate.json()["heading"]

        assert shown("msk") == "ГОРОД"
        assert shown("spb") == "ОБЩАЯ"
        assert shown("kzn") == "ВЫКЛ"
        assert shown(None) == "ОБЩАЯ"
        assert shown("*") == "ОБЩАЯ"

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == "ОБЩАЯ"
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set("event_city_enabled", "off")
        assert shown("msk") == "ОБЩАЯ"
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_rejected_reason_follows_applicant_city(client):
    """Своя строка причины отказа видна только городу заявки.

    Причина подставляется в уже выбранный шаблон. Чужой город, пустое поле,
    отсутствие города, «все города» и выключенный модуль совпадают с общим.
    Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_rejected_reason_text"
    assert cities_mod.is_per_city(key) is True

    async def seed():
        async with bot_db._connect() as conn:
            await conn.execute(
                "INSERT INTO application_decisions "
                "(telegram_id, decision, reason, decided_by, decided_at, effects_due_at, "
                "effects_sent_at) VALUES (?, 'rejected', ?, 999, '2026-01-01 00:00:00', "
                "'2026-01-01 00:00:00', '2026-01-01 00:00:00')",
                (REJECTED_ID, "ДЕЛО"),
            )
            await conn.commit()

    _run(seed())

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ {reason}")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД {reason}")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ {reason}")

        def shown(city):
            _fill_city(REJECTED_ID, city)
            plate = client.get("/app/api/hub/status", headers=_hdr(REJECTED_ID))
            assert plate.status_code == 200, plate.text
            fact = plate.json()["reason_line"]
            assert fact and fact.endswith(" ДЕЛО") and "{reason}" not in fact, fact
            return fact[: -len(" ДЕЛО")]

        assert shown("msk") == "ГОРОД"
        assert shown("spb") == "ОБЩАЯ"
        assert shown("kzn") == "ВЫКЛ"
        assert shown(None) == "ОБЩАЯ"
        assert shown("*") == "ОБЩАЯ"

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == "ОБЩАЯ"
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД {reason}")
        _set("event_city_enabled", "off")
        assert shown("msk") == "ОБЩАЯ"
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_sections_eyebrow_follows_delegate_city(client):
    """Свой надзаголовок «Разделы» виден только городу делегата.

    Чужой город, пустое поле, отсутствие города, «все города» и выключенный
    модуль совпадают с общим. Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_sections_eyebrow"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ")

        def shown(city):
            _fill_city(DELEGATE_ID, city)
            hub = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID))
            assert hub.status_code == 200, hub.text
            return hub.json()["sections_eyebrow"]

        assert shown("msk") == "ГОРОД"
        assert shown("spb") == "ОБЩАЯ"
        assert shown("kzn") == "ВЫКЛ"
        assert shown(None) == "ОБЩАЯ"
        assert shown("*") == "ОБЩАЯ"

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == "ОБЩАЯ"
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set("event_city_enabled", "off")
        assert shown("msk") == "ОБЩАЯ"
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_tasks_fact_follows_delegate_city(client):
    """Свой факт «заданий сдано» виден только городу делегата.

    Числа подставляются в уже выбранный шаблон. Чужой город, пустое поле,
    отсутствие города, «все города» и выключенный модуль совпадают с общим.
    Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_hub_tasks_fact_text"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ {done} {total}")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД {done} {total}")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ {done} {total}")

        def shown(city):
            _fill_city(DELEGATE_ID, city)
            hub = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID))
            assert hub.status_code == 200, hub.text
            fact = hub.json()["tasks_fact"]
            assert fact and fact.count(" ") == 2, fact
            word, done, total = fact.split(" ")
            assert done.isdigit() and total.isdigit(), fact
            return word, done, total

        word, done, total = shown("msk")
        assert word == "ГОРОД"
        assert shown("spb") == ("ОБЩАЯ", done, total)
        assert shown("kzn") == ("ВЫКЛ", done, total)
        assert shown(None) == ("ОБЩАЯ", done, total)
        assert shown("*") == ("ОБЩАЯ", done, total)

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == ("ОБЩАЯ", done, total)
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД {done} {total}")
        _set("event_city_enabled", "off")
        assert shown("msk") == ("ОБЩАЯ", done, total)
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_rank_eyebrow_follows_delegate_city(client):
    """Свои подписи плит хаба видны только городу делегата.

    Надзаголовок рейтинга, надзаголовок заданий и подпись места. Число
    участников подставляется в уже выбранный шаблон. Чужой город, пустое поле,
    отсутствие города, «все города» и выключенный модуль совпадают с общим.
    Выключенный город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    eyebrow = "miniapp_leaderboard_plate_eyebrow"
    tasks = "miniapp_tasks_plate_eyebrow"
    unit = "miniapp_leaderboard_plate_unit"
    assert cities_mod.is_per_city(eyebrow) is True
    assert cities_mod.is_per_city(tasks) is True
    assert cities_mod.is_per_city(unit) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(eyebrow, "ОБЩАЯ")
        _set(cities_mod.per_city_key(eyebrow, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(eyebrow, "kzn"), "ВЫКЛ")
        _set(tasks, "ОБЩЗАД")
        _set(cities_mod.per_city_key(tasks, "msk"), "ГОРЗАД")
        _set(cities_mod.per_city_key(tasks, "kzn"), "ВЫКЗАД")
        _set(unit, "ОБЩИЗ {total}")
        _set(cities_mod.per_city_key(unit, "msk"), "ГОРИЗ {total}")
        _set(cities_mod.per_city_key(unit, "kzn"), "ВЫКИЗ {total}")

        def shown(city):
            _fill_city(DELEGATE_ID, city)
            hub = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID))
            assert hub.status_code == 200, hub.text
            body = hub.json()
            fact = body["rank_unit"]
            assert fact and fact.count(" ") == 1, fact
            word, total = fact.split(" ")
            assert total.isdigit(), fact
            return body["rank_eyebrow"], body["tasks_eyebrow"], word, total

        rank, task, word, total = shown("msk")
        assert (rank, task, word) == ("ГОРОД", "ГОРЗАД", "ГОРИЗ")
        assert shown("spb") == ("ОБЩАЯ", "ОБЩЗАД", "ОБЩИЗ", total)
        assert shown("kzn") == ("ВЫКЛ", "ВЫКЗАД", "ВЫКИЗ", total)
        assert shown(None) == ("ОБЩАЯ", "ОБЩЗАД", "ОБЩИЗ", total)
        assert shown("*") == ("ОБЩАЯ", "ОБЩЗАД", "ОБЩИЗ", total)

        for key in (eyebrow, tasks, unit):
            _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == ("ОБЩАЯ", "ОБЩЗАД", "ОБЩИЗ", total)
        _set(cities_mod.per_city_key(eyebrow, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(tasks, "msk"), "ГОРЗАД")
        _set(cities_mod.per_city_key(unit, "msk"), "ГОРИЗ {total}")
        _set("event_city_enabled", "off")
        assert shown("msk") == ("ОБЩАЯ", "ОБЩЗАД", "ОБЩИЗ", total)
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_status_labels_follow_applicant_city(client):
    """Свои надписи экрана статуса видны только городу заявки.

    «Что дальше» на проверке и после одобрения, надпись причины, «Что поправить»,
    строка сохранённых ответов и заголовок листа ожидания. Чужой город, пустое
    поле, отсутствие города, «все города» и выключенный модуль совпадают с общим.
    Выключенный город с заполненным полем видит своё. Выключенный экран статуса
    не отдаёт надписи экрана. Текст письма листа ожидания остаётся общим.
    """
    import time

    import domain.cities as cities_mod

    waitlist_id = 900104
    nxt = "reg_status_next_eyebrow_text"
    reason = "reg_status_reason_eyebrow_text"
    fix = "reg_status_fix_eyebrow_text"
    saved_key = "reg_status_saved_answers_label_text"
    heading = "waitlist_heading_text"
    for key in (nxt, reason, fix, saved_key, heading):
        assert cities_mod.is_per_city(key) is True
    assert cities_mod.is_per_city("waitlist_delegate_text") is False
    assert cities_mod.is_per_city("start_returning_cta_text") is False

    async def seed_waitlist():
        async with bot_db._connect() as conn:
            await conn.execute(
                "INSERT INTO users (telegram_id, full_name, status, registration_date) "
                "VALUES (?, ?, 'waitlist', '2026-01-01 00:00:00')",
                (waitlist_id, "User waitlist"),
            )
            await conn.commit()

    _run(seed_waitlist())

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        pairs = (
            (nxt, "ОБЩДАЛ", "ГОРДАЛ", "ВЫКДАЛ"),
            (reason, "ОБЩПРИ", "ГОРПРИ", "ВЫКПР"),
            (fix, "ОБЩЧИН", "ГОРЧИН", "ВЫКЧИН"),
            (saved_key, "ОБЩСОХ", "ГОРСОХ", "ВЫКСОХ"),
            (heading, "ОБЩЛИСТ", "ГОРЛИСТ", "ВЫКЛИСТ"),
        )
        for key, common, own, off in pairs:
            _set(key, common)
            _set(cities_mod.per_city_key(key, "msk"), own)
            _set(cities_mod.per_city_key(key, "kzn"), off)
        _set("waitlist_delegate_text", "ОБЩТЕЛО")
        _set(cities_mod.per_city_key("waitlist_delegate_text", "msk"), "ГОРОДТЕЛО")

        def plate(user_id, city):
            _fill_city(user_id, city)
            resp = client.get("/app/api/hub/status", headers=_hdr(user_id))
            assert resp.status_code == 200, resp.text
            return resp.json()

        hidden = plate(PENDING_ID, "msk")
        assert hidden["status_screen_enabled"] is False
        assert hidden["next_steps_eyebrow"] is None
        assert plate(waitlist_id, "msk")["heading"] == "ГОРЛИСТ"
        assert plate(waitlist_id, "msk")["body"] == "ОБЩТЕЛО"

        _set("reg_form_status_screen", "on")

        def shown(city):
            pending = plate(PENDING_ID, city)
            approved = plate(DELEGATE_ID, city)
            rejected = plate(REJECTED_ID, city)
            waiting = plate(waitlist_id, city)
            assert pending["status_screen_enabled"] is True
            assert approved["status_screen_enabled"] is True
            assert rejected["status_screen_enabled"] is True
            assert waiting["body"] == "ОБЩТЕЛО"
            return (
                pending["next_steps_eyebrow"],
                approved["next_steps_eyebrow"],
                rejected["reason_eyebrow"],
                rejected["fix_eyebrow"],
                rejected["saved_answers_label"],
                waiting["heading"],
            )

        own = ("ГОРДАЛ", "ГОРДАЛ", "ГОРПРИ", "ГОРЧИН", "ГОРСОХ", "ГОРЛИСТ")
        common = ("ОБЩДАЛ", "ОБЩДАЛ", "ОБЩПРИ", "ОБЩЧИН", "ОБЩСОХ", "ОБЩЛИСТ")
        disabled = ("ВЫКДАЛ", "ВЫКДАЛ", "ВЫКПР", "ВЫКЧИН", "ВЫКСОХ", "ВЫКЛИСТ")
        assert shown("msk") == own
        assert shown("spb") == common
        assert shown("kzn") == disabled
        assert shown(None) == common
        assert shown("*") == common

        for key, _common, _own, _off in pairs:
            _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == common
        for key, _common, own_text, _off in pairs:
            _set(cities_mod.per_city_key(key, "msk"), own_text)
        _set("event_city_enabled", "off")
        assert shown("msk") == common
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_status_review_texts_follow_applicant_city(client):
    """Свои бейджи и тексты экрана заявки видны только городу заявки.

    На проверке: бейдж, заголовок, тело, кнопка правки и плита. У отклонённой:
    бейдж, заголовок и тело. Чужой город, пустое поле, отсутствие города,
    «все города» и выключенный модуль совпадают с общим. Выключенный город
    с заполненным полем видит своё. Выключенный экран статуса не отдаёт эти поля.
    """
    import time

    import domain.cities as cities_mod

    keys = (
        "reg_status_review_badge_text",
        "reg_status_review_title_text",
        "reg_status_review_body_text",
        "reg_status_edit_button_text",
        "reg_status_tile_review_text",
        "reg_status_rejected_badge_text",
        "reg_status_rejected_title_text",
        "reg_status_rejected_body_text",
    )
    for key in keys:
        assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        pairs = (
            (keys[0], "ОБЩБЕЙ", "ГОРБЕЙ", "ВЫКБЕЙ"),
            (keys[1], "ОБЩЗАГ", "ГОРЗАГ", "ВЫКЗАГ"),
            (keys[2], "ОБЩТЕЛ", "ГОРТЕЛ", "ВЫКТЕЛ"),
            (keys[3], "ОБЩКНП", "ГОРКНП", "ВЫККНП"),
            (keys[4], "ОБЩПЛИ", "ГОРПЛИ", "ВЫКПЛИ"),
            (keys[5], "ОБЩОТК", "ГОРОТК", "ВЫКОТК"),
            (keys[6], "ОБЩОЗГ", "ГОРОЗГ", "ВЫКОЗГ"),
            (keys[7], "ОБЩОТЛ", "ГОРОТЛ", "ВЫКОТЛ"),
        )
        for key, common, own, off in pairs:
            _set(key, common)
            _set(cities_mod.per_city_key(key, "msk"), own)
            _set(cities_mod.per_city_key(key, "kzn"), off)

        def plate(user_id, city):
            _fill_city(user_id, city)
            resp = client.get("/app/api/hub/status", headers=_hdr(user_id))
            assert resp.status_code == 200, resp.text
            return resp.json()

        hidden = plate(PENDING_ID, "msk")
        assert hidden["status_screen_enabled"] is False
        assert hidden["badge"] is None
        assert hidden["tile_text"] is None
        hidden_rejected = plate(REJECTED_ID, "msk")
        assert hidden_rejected["badge"] is None
        assert hidden_rejected["screen_body"] is None

        _set("reg_form_status_screen", "on")

        def shown(city):
            pending = plate(PENDING_ID, city)
            rejected = plate(REJECTED_ID, city)
            assert pending["status_screen_enabled"] is True
            assert rejected["status_screen_enabled"] is True
            return (
                pending["badge"],
                pending["title"],
                pending["screen_body"],
                pending["edit_button_text"],
                pending["tile_text"],
                rejected["badge"],
                rejected["title"],
                rejected["screen_body"],
            )

        own = tuple(item[2] for item in pairs)
        common = tuple(item[1] for item in pairs)
        disabled = tuple(item[3] for item in pairs)
        assert shown("msk") == own
        assert shown("spb") == common
        assert shown("kzn") == disabled
        assert shown(None) == common
        assert shown("*") == common

        for key, _common, _own, _off in pairs:
            _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == common
        for key, _common, own_text, _off in pairs:
            _set(cities_mod.per_city_key(key, "msk"), own_text)
        _set("event_city_enabled", "off")
        assert shown("msk") == common
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_status_decision_texts_follow_applicant_city(client):
    """Свои тексты решения видны только городу заявки.

    У отклонённой — кнопка повторной подачи и плита. У одобренной — бейдж,
    заголовок, тело и кнопка оплаты. Имя, дата и место подставляются в уже
    выбранный шаблон. Чужой город, пустое поле, отсутствие города, «все города»
    и выключенный модуль совпадают с общим. Выключенный город с заполненным
    полем видит своё. Выключенный экран статуса не отдаёт эти поля.
    """
    import time

    import domain.cities as cities_mod

    name = f"User {DELEGATE_ID}"
    when = "12.03.2027"
    place = "СПб"
    keys = (
        "reg_status_resubmit_button_text",
        "reg_status_tile_rejected_text",
        "reg_status_approved_badge_text",
        "reg_status_approved_title_text",
        "reg_status_approved_body_text",
        "reg_status_pay_button_text",
    )
    for key in keys:
        assert cities_mod.is_per_city(key) is True

    async def arm_payment():
        async with bot_db._connect() as conn:
            await conn.execute(
                "UPDATE users SET payment_option = ?, payment_due = ? WHERE telegram_id = ?",
                ("Билет", "2027-12-01", DELEGATE_ID),
            )
            await conn.commit()

    _run(arm_payment())
    _set("payment_enabled", "on")
    _set("payment_options", "Билет|1000")
    _set("event_date", when)
    _set("event_place_name", place)

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        pairs = (
            (keys[0], "ОБЩКНП", "ГОРКНП", "ВЫККНП"),
            (keys[1], "ОБЩПЛИ", "ГОРПЛИ", "ВЫКПЛИ"),
            (keys[2], "ОБЩБЕЙ", "ГОРБЕЙ", "ВЫКБЕЙ"),
            (keys[3], "ОБЩЗАГ {имя}", "ГОРЗАГ {имя}", "ВЫКЗАГ {имя}"),
            (keys[4], "ОБЩТЕЛ {дата} в {город}", "ГОРТЕЛ {дата} в {город}", "ВЫКТЕЛ {дата} в {город}"),
            (keys[5], "ОБЩОПЛ", "ГОРОПЛ", "ВЫКОПЛ"),
        )
        for key, common, own, off in pairs:
            _set(key, common)
            _set(cities_mod.per_city_key(key, "msk"), own)
            _set(cities_mod.per_city_key(key, "kzn"), off)

        def plate(user_id, city):
            _fill_city(user_id, city)
            resp = client.get("/app/api/hub/status", headers=_hdr(user_id))
            assert resp.status_code == 200, resp.text
            return resp.json()

        hidden_rejected = plate(REJECTED_ID, "msk")
        hidden_approved = plate(DELEGATE_ID, "msk")
        assert hidden_rejected["status_screen_enabled"] is False
        assert hidden_approved["status_screen_enabled"] is False
        assert hidden_rejected["resubmit_button_text"] is None
        assert hidden_rejected["tile_text"] is None
        assert hidden_approved["badge"] is None
        assert hidden_approved["title"] is None
        assert hidden_approved["screen_body"] is None
        assert hidden_approved["pay_button_text"] is None

        _set("reg_form_status_screen", "on")

        def shown(city):
            rejected = plate(REJECTED_ID, city)
            approved = plate(DELEGATE_ID, city)
            assert rejected["status_screen_enabled"] is True
            assert approved["status_screen_enabled"] is True
            assert approved["payment"] is not None
            title = approved["title"]
            body = approved["screen_body"]
            assert "{имя}" not in (title or "")
            assert name in (title or "")
            assert "{дата}" not in (body or "") and "{город}" not in (body or "")
            assert when in (body or "") and place in (body or "")
            return (
                rejected["resubmit_button_text"],
                rejected["tile_text"],
                approved["badge"],
                title,
                body,
                approved["pay_button_text"],
            )

        def expect(slot):
            return (
                pairs[0][slot],
                pairs[1][slot],
                pairs[2][slot],
                pairs[3][slot].replace("{имя}", name),
                pairs[4][slot].replace("{дата}", when).replace("{город}", place),
                pairs[5][slot],
            )

        assert shown("msk") == expect(2)
        assert shown("spb") == expect(1)
        assert shown("kzn") == expect(3)
        assert shown(None) == expect(1)
        assert shown("*") == expect(1)

        for key, _common, _own, _off in pairs:
            _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == expect(1)
        for key, _common, own_text, _off in pairs:
            _set(cities_mod.per_city_key(key, "msk"), own_text)
        _set("event_city_enabled", "off")
        assert shown("msk") == expect(1)
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_hub_status_payment_card_texts_follow_applicant_city(client):
    """Свои подпись срока и подсказка оплаты видны только городу заявки.

    Дата подставляется в уже выбранную подпись. Чужой город, пустое поле,
    отсутствие города, «все города» и выключенный модуль совпадают с общим.
    Выключенный город с заполненным полем видит своё. Выключенный экран
    статуса не отдаёт карточку оплаты.
    """
    import time

    import domain.cities as cities_mod

    when = "01.12.2027"
    keys = (
        "reg_status_payment_due_label_text",
        "reg_status_payment_reminder_note_text",
    )
    for key in keys:
        assert cities_mod.is_per_city(key) is True

    async def arm_payment():
        async with bot_db._connect() as conn:
            await conn.execute(
                "UPDATE users SET payment_option = ?, payment_due = ? WHERE telegram_id = ?",
                ("Билет", when, DELEGATE_ID),
            )
            await conn.commit()

    _run(arm_payment())
    _set("payment_enabled", "on")
    _set("payment_options", "Билет|1000")

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        pairs = (
            (keys[0], "ОБЩСРОК {дата}", "ГОРСРОК {дата}", "ВЫКСРОК {дата}"),
            (keys[1], "ОБЩПОД", "ГОРПОД", "ВЫКПОД"),
        )
        for key, common, own, off in pairs:
            _set(key, common)
            _set(cities_mod.per_city_key(key, "msk"), own)
            _set(cities_mod.per_city_key(key, "kzn"), off)

        def plate(city):
            _fill_city(DELEGATE_ID, city)
            resp = client.get("/app/api/hub/status", headers=_hdr(DELEGATE_ID))
            assert resp.status_code == 200, resp.text
            return resp.json()

        hidden = plate("msk")
        assert hidden["status_screen_enabled"] is False
        assert hidden["payment"] is None
        assert hidden["pay_button_text"] is None

        _set("reg_form_status_screen", "on")

        def shown(city):
            body = plate(city)
            assert body["status_screen_enabled"] is True
            payment = body["payment"]
            assert payment is not None
            assert payment["expired"] is False
            label = payment["due_label"]
            note = payment["reminder_note"]
            assert "{дата}" not in (label or "")
            assert when in (label or "")
            assert body["pay_button_text"]
            return label, note

        def expect(slot):
            return (
                pairs[0][slot].replace("{дата}", when),
                pairs[1][slot],
            )

        assert shown("msk") == expect(2)
        assert shown("spb") == expect(1)
        assert shown("kzn") == expect(3)
        assert shown(None) == expect(1)
        assert shown("*") == expect(1)

        for key, _common, _own, _off in pairs:
            _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == expect(1)
        for key, _common, own_text, _off in pairs:
            _set(cities_mod.per_city_key(key, "msk"), own_text)
        _set("event_city_enabled", "off")
        assert shown("msk") == expect(1)
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_referral_copied_toast_follows_delegate_city(client):
    """Своё подтверждение «Скопировано» видно только городу делегата.

    Хаб и блок своей ссылки совпадают. Чужой город, пустое поле, отсутствие
    города, «все города» и выключенный модуль совпадают с общим. Выключенный
    город с заполненным полем видит своё.
    """
    import time

    import domain.cities as cities_mod

    key = "miniapp_form_ambassador_copied_toast_text"
    assert cities_mod.is_per_city(key) is True

    saved = list(cities_mod.CITIES)
    loaded = cities_mod._cities_loaded_at
    try:
        cities_mod.set_cities_for_test([
            {"code": "msk", "label": "Москва", "tab_base": "", "enabled": 1, "sort_order": 0},
            {"code": "spb", "label": "СПб", "tab_base": "", "enabled": 1, "sort_order": 1},
            {"code": "kzn", "label": "Казань", "tab_base": "", "enabled": 0, "sort_order": 2},
        ])
        cities_mod._cities_loaded_at = time.monotonic()
        _set("event_city_enabled", "on")
        _set(key, "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set(cities_mod.per_city_key(key, "kzn"), "ВЫКЛ")

        def shown(city):
            _fill_city(DELEGATE_ID, city)
            hub = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID)).json()
            link = client.post("/app/api/reg/ambassador", headers=_hdr(DELEGATE_ID)).json()
            return hub["referral"]["copied_toast"], link["copied_toast"]

        assert shown("msk") == ("ГОРОД", "ГОРОД")
        assert shown("spb") == ("ОБЩАЯ", "ОБЩАЯ")
        assert shown("kzn") == ("ВЫКЛ", "ВЫКЛ")
        assert shown(None) == ("ОБЩАЯ", "ОБЩАЯ")
        assert shown("*") == ("ОБЩАЯ", "ОБЩАЯ")

        _set(cities_mod.per_city_key(key, "msk"), "")
        assert shown("msk") == ("ОБЩАЯ", "ОБЩАЯ")
        _set(cities_mod.per_city_key(key, "msk"), "ГОРОД")
        _set("event_city_enabled", "off")
        assert shown("msk") == ("ОБЩАЯ", "ОБЩАЯ")
    finally:
        cities_mod.set_cities_for_test(saved)
        cities_mod._cities_loaded_at = loaded


def test_referral_invites_text_counts_real_referrals(client):
    async def seed():
        await bot_db.add_user({
            "telegram_id": DELEGATE_ID + 500, "full_name": "Приглашённый",
            "registration_date": "2026-09-17", "referrer_id": DELEGATE_ID,
        })

    _run(seed())
    body = client.get("/app/api/hub", headers=_hdr(DELEGATE_ID)).json()
    tpl = body["referral"]["invites_text"]
    assert "1" in tpl


def test_referral_denied_for_pending_delegate_via_gate(client):
    """`delegate_gate` (аналог `ensure_registered`) уже отдаёт 403 всему маршруту — до чтения
    `menu_referral` дело не доходит, ровно как у соседних плиток хаба."""
    resp = client.get("/app/api/hub", headers=_hdr(PENDING_ID))
    assert resp.status_code == 403


# ── Ссылка + пояснение на финальном экране анкеты — упоминает постоянное место в приложении ──

def test_ambassador_note_mentions_hub_referral_section_label(client):
    from domain.settings.schema import SETTINGS_SCHEMA

    resp = client.post("/app/api/reg/ambassador", headers=_hdr(DELEGATE_ID))
    assert resp.status_code == 200, resp.text
    note = resp.json()["note"]
    assert note
    assert "{section}" not in note
    assert SETTINGS_SCHEMA["miniapp_hub_referral_label_text"]["default"] in note


# ── Структурные сторожа фронта: постоянное место переиспользует блок финального экрана ──────

def test_hub_js_renders_referral_block_via_shared_helper():
    from tests.test_miniapp_frontend import MINIAPP_STATIC, _js_without_comments

    text = _js_without_comments(MINIAPP_STATIC / "js" / "screens" / "hub.js")
    assert "ambassadorLinkBlock" in text
    assert "hub.referral" in text


def test_ui_js_exports_ambassador_link_block():
    from tests.test_miniapp_frontend import MINIAPP_STATIC, _js_without_comments

    text = _js_without_comments(MINIAPP_STATIC / "js" / "ui.js")
    assert "export function ambassadorLinkBlock(" in text
    assert 'h("div", { class: "ambassador-link-box", text: res.link' in text


def test_form_js_delegates_to_shared_ambassador_link_block():
    """`screens/form.js` больше не несёт вторую копию рендера — вызывает импортированную
    функцию (не дублирует `.ambassador-link-box`)."""
    from tests.test_miniapp_frontend import MINIAPP_STATIC, _js_without_comments

    text = _js_without_comments(MINIAPP_STATIC / "js" / "screens" / "form.js")
    assert "ambassadorLinkBlock(h, res, { haptic, say })" in text
    assert "ambassador-link-box" not in text
