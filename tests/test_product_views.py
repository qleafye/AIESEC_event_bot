"""Разметка /product: вкладки, фильтры целей и каналов, локальные файлы, без сырого кадра."""
from __future__ import annotations

import re

import tests.test_dashboard_render as tdr
from tests.test_product_access import PERIOD, _client


def _page(client, **extra):
    response = client.get("/product", params={**PERIOD, **extra})
    assert response.status_code == 200, response.text[:500]
    return response


def test_tabs_keep_period_and_drop_privilege_flags(tmp_path, monkeypatch):
    client, _path = _client(tmp_path, monkeypatch)
    audience = _page(client, channel="miniapp", organizer="1", collecting="1")
    text = audience.text
    assert "Аудитория" in text and "Пути к цели" in text and "Кнопки и версии" in text
    assert 'aria-disabled="true"' not in text
    assert "view=paths" in text and "view=menu" in text
    assert "organizer=" not in text and "collecting=" not in text
    assert "Только чат" in text
    assert "22 / 27" in text
    assert text.count("<script") == 1
    assert 'src="/static/product-filters.js"' in text
    assert "javascript:" not in text
    assert 'aria-label="Роль"' in text
    assert text.index('aria-label="Роль"') < text.index("<details")
    assert '<details class="product-fold" open>' in text
    assert audience.headers["x-frame-options"] == "DENY"
    assert "content-security-policy" not in {name.lower() for name in audience.headers}
    paths = _page(client, view="paths", city="spb", season="Форум'26", channel="telegram")
    body = paths.text
    assert "Регистрация" in body
    assert 'href="/static/product-paths.css"' in body
    assert '<script src="/static/product.js" defer></script>' in body
    assert "product-menu.css" not in body
    assert "goal=registration" in body and "channel=telegram" in body
    assert "city=spb" in body and "start=2026-01-01" in body and "end=2026-01-10" in body
    assert "actor_alias" not in body and "session_id" not in body and "424242" not in body
    assert "vault_x" not in body
    assert 'href="/static/app.css"' in body
    menu = _page(client, view="menu", goal="registration", channel="vk", menu="program", left="v1", right="v2")
    menu_body = menu.text
    assert "Кнопки и версии" in menu_body
    assert 'href="/static/product-menu.css"' in menu_body
    assert "product.js" not in menu_body
    assert "product-paths.css" not in menu_body
    assert menu_body.count("<script") == 1
    assert 'src="/static/product-filters.js"' in menu_body
    assert "channel=vk" in menu_body
    assert "Кто пользуется Mini App" not in menu_body


def test_invalid_filters_are_dropped_and_role_resets_the_goal(tmp_path, monkeypatch):
    client, path = _client(tmp_path, monkeypatch)
    junk = _page(
        client,
        view="paths",
        goal="<script>alert(1)</script>",
        channel="all",
        menu="https://evil.example",
        left="V2",
        right="../x",
    )
    text = junk.text
    assert "alert" not in text and "evil.example" not in text
    assert text.count("<script") == 2
    assert "channel=all" not in text
    assert "channel=telegram" in text
    assert 'aria-label="Канал старта"' in text
    assert "goal=registration" in text
    assert "menu=" not in text and "left=" not in text and "right=" not in text
    assert "Сохранение настройки" not in text
    kept = _page(client, view="paths", role="organizer", goal="setting_save", channel="miniapp", city="spb")
    assert "goal=setting_save" in kept.text
    assert "channel=miniapp" in kept.text
    assert "city=spb" in kept.text
    assert "organizer=" not in kept.text and "collecting=" not in kept.text
    lead = tdr._client(tdr._cfg(path))
    tdr._login_as(lead, tdr.ADMIN_ID)
    switched = _page(
        lead,
        view="menu",
        role="participant",
        goal="setting_save",
        channel="telegram",
        menu="settings",
        left="v1",
        right="v2",
    )
    page = switched.text
    assert "Администраторы" in page
    assert 'aria-current="true">Регистрация' in page
    assert "goal=registration" in page
    assert "channel=telegram" in page
    assert "https://evil.example" not in page
    admin = _page(
        lead, view="menu", role="organizer", goal="registration",
        channel="telegram", menu="settings", left="v1", right="v2",
    )
    assert "Сохранение настройки" in admin.text
    assert "goal=setting_save" in admin.text
    assert "organizer=" not in admin.text and "collecting=" not in admin.text
    participant = re.search(r'href="([^"]*)"[^>]*>Участники', admin.text)
    assert participant is not None
    href = participant.group(1)
    assert "goal=registration" in href
    assert "channel=telegram" in href
    assert "menu=" not in href and "left=" not in href and "right=" not in href


def test_version_pair_stays_on_validated_menu_choices(tmp_path, monkeypatch):
    client, path = _client(tmp_path, monkeypatch)
    from tests.test_product_scope import insert
    import sqlite3
    conn = sqlite3.connect(path)
    for index in range(2):
        insert(
            conn, event_id=f"tiny{index:04d}", actor_alias=f"{index:02d}" + "t" * 62,
            channel="telegram", entry_type="command", outcome="stepped",
            ui_version="underk1",
            occurred_at="2026-01-04T08:00:00Z", received_at="2026-01-04T08:00:00Z",
        )
    for index in range(5):
        alias = f"{index:02d}" + "v" * 62
        insert(
            conn, event_id=f"verp{index:04d}", actor_alias=alias,
            channel="telegram", entry_type="button", button="start", step="start",
            goal="registration", outcome="started", flow_id=f"vf{index}",
            screen="registration", ui_version="build66",
            occurred_at="2026-01-04T09:00:00Z", received_at="2026-01-04T09:00:00Z",
        )
        insert(
            conn, event_id=f"vers{index:04d}", actor_alias=alias,
            channel="telegram", entry_type="button_shown", button="start",
            screen="registration", ui_version="build66", outcome="rendered",
            occurred_at="2026-01-04T09:00:01Z", received_at="2026-01-04T09:00:01Z",
        )
    conn.commit()
    conn.close()
    outside = _page(
        client, view="paths", goal="registration", channel="telegram",
        left="secret_name", right="underk1",
    )
    assert "secret_name" not in outside.text
    assert "underk1" not in outside.text
    assert "left=" not in outside.text and "right=" not in outside.text
    menu = _page(
        client, view="menu", goal="registration", channel="telegram",
        left="build66", right="secret_name",
    )
    body = menu.text
    assert "secret_name" not in body
    assert "underk1" not in body
    assert "left=build66" in body
    assert "right=" not in body
    goal_nav = re.search(r'aria-label="Цель">(.*?)</nav>', body, re.S)
    channel_nav = re.search(r'aria-label="Канал старта">(.*?)</nav>', body, re.S)
    assert goal_nav and channel_nav
    assert "left=" not in goal_nav.group(1) and "right=" not in goal_nav.group(1)
    assert "secret_name" not in goal_nav.group(1)
    assert "left=" not in channel_nav.group(1) and "right=" not in channel_nav.group(1)
    switched = _page(
        client, view="menu", goal="receipt", channel="vk",
        left="build66", right="secret_name",
    )
    assert "left=" not in switched.text and "right=" not in switched.text
    assert "secret_name" not in switched.text
