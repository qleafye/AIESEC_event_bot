"""Lookup coverage through the Telegram results and Mini App registry."""
import asyncio
import json
import shutil
import subprocess

import pytest

from handlers.settings import admin_settings_search as telegram
from tests._paths import REPO_ROOT
from tests.test_miniapp_routes import ADMIN_ID, _set
from tests.test_miniapp_settings_registry import SETTINGS_MANAGER_SPB, _all, _setup

QUERIES = {
    "уведомления": "apps",
    "уведомления о новых заявках": "apps",
    "по каждой заявке": "apps",
    "полная анкета": "apps",
    "дайджест заявок": "apps",
    "сводка заявок": "apps",
    "раз в 15 минут": "form",
    "срок закрытия заявок": "form",
    "закрыть регистрацию": "form",
    "отбор заявок": "apps",
    "правила отбора": "apps",
    "приветствие": "event",
    "реквизиты": "row-pay",
    "срок оплаты": "row-pay",
    "сумма взноса": "row-pay",
    "волна": "game",
    "конкурс для приглашающих": "game",
    "проверить чек": "row-pay",
}

EXPECTED = {
    "уведомления": ("reg_submit_notify_mode", "pending_notify_mode"),
    "уведомления о новых заявках": ("reg_submit_notify_mode", "pending_notify_mode"),
    "по каждой заявке": ("reg_submit_notify_mode", "pending_notify_mode"),
    "полная анкета": ("reg_submit_notify_format",),
    "дайджест заявок": ("reg_submit_digest_minutes", "reg_submit_notify_mode"),
    "сводка заявок": ("reg_submit_notify_mode", "pending_notify_mode"),
    "раз в 15 минут": ("pending_reminder_interval",),
    "срок закрытия заявок": ("city_reg_close_date",),
    "закрыть регистрацию": ("city_reg_close_date",),
    "отбор заявок": ("reg_scoring_enabled", "preselect_enabled", "screen:admin_reg_scoring"),
    "правила отбора": ("reject_rules_enabled", "screen:admin_reject_rules"),
    "приветствие": ("start_text",),
    "реквизиты": ("payment_requisites",),
    "срок оплаты": ("payment_deadline",),
    "сумма взноса": ("payment_options",),
}

NODE_SEARCH = """
import { readFileSync } from 'node:fs';
const { searchFilter } = await import(process.argv[1]);
const { resolveSection, sectionItemsFlat } = await import(process.argv[2]);
const { payload, queries } = JSON.parse(readFileSync(0, 'utf8'));
const output = {};
for (const [q, section] of Object.entries(queries)) {
  const resolved = resolveSection(payload, section);
  const rows = resolved ? sectionItemsFlat(resolved, payload.city_header) : [];
  output[q] = searchFilter(rows, q).slice(0, 3).map((r) => r.item);
}
console.log(JSON.stringify(output));
"""


def _web_search(payload, queries=QUERIES):
    node = shutil.which("node")
    assert node, "Node is required for the Mini App search test"
    form = (REPO_ROOT / "miniapp/static/js/form.js").as_uri()
    screen = (REPO_ROOT / "miniapp/static/js/screens/settings.js").as_uri()
    result = subprocess.run(
        [node, "--input-type=module", "-e", NODE_SEARCH, form, screen],
        input=json.dumps({"payload": payload, "queries": queries}),
        capture_output=True, encoding="utf-8", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("event_type", ["forum", "conference"])
def test_yl_lookup_relevance(tmp_path, monkeypatch, event_type):
    from config import config
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID])
    client = _setup(tmp_path)
    _set("event_type", event_type)
    _set("event_city_enabled", "on")
    response = _all(client)
    assert response.status_code == 200
    web = _web_search(response.json())

    async def find_all():
        return {
            q: (await telegram.find(ADMIN_ID, q))[0][:3]
            for q in QUERIES
        }

    bot = asyncio.run(find_all())
    failures = []
    for query in QUERIES:
        bot_keys = [c.key for c in bot[query]]
        web_keys = [i.get("base_key") for i in web[query]]
        print(query, bot_keys, web_keys)
        if query in EXPECTED:
            if not set(EXPECTED[query]) & set(bot_keys):
                failures.append((query, "Telegram", bot_keys))
            if not set(EXPECTED[query]) & set(web_keys):
                failures.append((query, "Mini App", web_keys))
    assert not failures
    for query in ("волна", "конкурс для приглашающих", "проверить чек"):
        expected = "admin_receipts" if query == "проверить чек" else "admin_game_waves"
        assert bot[query][0].extra["cb"] == expected
        assert all(not item["key"].startswith("screen:") for item in web[query])


def test_yl_lookup_scope_and_routes(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from config import config
    from database import db
    from handlers.settings import admin_settings_notify
    from tests.test_admin_sections_ia20 import FakeCallback
    from tests.test_miniapp_routes import _hdr

    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID])
    client = _setup(tmp_path)
    _set("event_city_enabled", "on")
    _set("start_text__city__msk", "Уникальноесловомосквы")
    foreign = client.post(
        "/app/api/admin/settings/city", headers=_hdr(SETTINGS_MANAGER_SPB), json={"code": "msk"},
    )
    assert foreign.status_code == 400
    payload = _all(client, SETTINGS_MANAGER_SPB).json()
    assert payload["city_header"]["selected"] == "spb"
    outputs = _web_search(payload, {
        "привествие": "event",
        "уведомления": "row-pay",
        "уникальноесловомосквы": "event",
        "раз в 15 минут": "form",
        "!!!": "event",
        "   ": "event",
    })
    assert "start_text__city__spb" in [i["key"] for i in outputs["привествие"]]
    for q in ("уведомления", "уникальноесловомосквы", "раз в 15 минут", "!!!"):
        assert not outputs[q]
    assert outputs["   "]
    assert all(i["editable"] for i in outputs["   "])

    async def bot_routes():
        assert await telegram.results_screen(SETTINGS_MANAGER_SPB, "   ") is None
        text, keyboard = await telegram.results_screen(SETTINGS_MANAGER_SPB, "по каждой заявке")
        routes = [b.callback_data for row in keyboard.inline_keyboard for b in row]
        assert "settings_notify:change:spb" in routes
        assert "settings_notify:change:msk" not in routes
        assert routes[-2:] == ["settings_search", "settings_search_cancel"]
        assert "Санкт-Петербург" in text
        route = next(cb for cb in routes if cb.startswith("settings_notify:change:"))
        press = FakeCallback(route, user_id=SETTINGS_MANAGER_SPB)
        press.message.chat = SimpleNamespace(id=SETTINGS_MANAGER_SPB)
        press.message.message_id = 71
        before = await db.get_setting("pending_notify_mode__city__spb")
        await admin_settings_notify.handle_pending_notify_action(press)
        assert any(
            b.callback_data.startswith("settings_notify:apply:")
            for row in press.message.markup.inline_keyboard for b in row
        )
        assert await db.get_setting("pending_notify_mode__city__spb") == before
        assert (await telegram.find(SETTINGS_MANAGER_SPB, "раз в 15 минут"))[0] == []
        assert await telegram.results_screen(SETTINGS_MANAGER_SPB, "проверить чек") is None
        assert await telegram.results_screen(SETTINGS_MANAGER_SPB, "конкурс для приглашающих") is None
        await db.add_staff(900611, "reg_manager", ADMIN_ID)

    asyncio.run(bot_routes())
    _set("role_caps_reg_manager", "moderate_reg")
    assert _all(client, 900611).status_code == 403
    assert asyncio.run(telegram.results_screen(900611, "уведомления")) is None

    _set("event_city_enabled", "off")
    query = "срок закрытия заявок"
    outputs = _web_search(_all(client).json(), {query: "form"})
    assert "city_reg_close_date" not in [i["base_key"] for i in outputs[query]]
    bot, _ = asyncio.run(telegram.find(ADMIN_ID, query))
    assert bot[0].extra["cb"] == "admin_cities"


def test_yl_search_input_clear_result_hash_and_empty_navigation():
    from tests.test_miniapp_error_states_js_260911 import _FAKE_DOM_PRELUDE

    node = shutil.which("node")
    assert node, "Node is required for the Mini App search test"
    screen = (REPO_ROOT / "miniapp/static/js/screens/settings.js").as_uri()
    script = _FAKE_DOM_PRELUDE + """
import assert from "node:assert/strict";
const screen = await import(process.argv[2]);
globalThis.window = { addEventListener() {}, removeEventListener() {} };
document.removeEventListener = () => {};
globalThis.HTMLElement = FakeElement;
const appendChild = FakeElement.prototype.appendChild;
FakeElement.prototype.appendChild = function (node) {
  return appendChild.call(this, typeof node === "string" ? document.createTextNode(node) : node);
};
FakeElement.prototype.contains = function (node) {
  return this === node || this.children.some((c) => c.contains && c.contains(node));
};
Object.defineProperties(FakeElement.prototype, {
  style: { get() { return this._style ||= {}; } },
  dataset: { get() { return this._dataset ||= {}; } },
});
document.body.dataset.sectionLabels = JSON.stringify({ settings: "Параметры" });
const item = {
  key: "start_text__city__spb", base_key: "start_text", type: "text",
  label: "Ручная подпись Ёлка", value: "", raw: "", editable: true, search_terms: ["приветствие"],
};
const payload = {
  sections: [
    { token: "event", label: "Событие", toggles: [item], groups: [] },
    { token: "apps", label: "Заявки", toggles: [{
      key: "notify", label: "Уведомления", editable: true
    }], groups: [] },
    { token: "amb", label: "Недоступный раздел", toggles: [{
      key: "locked", label: "Недоступная настройка", editable: false
    }], groups: [] },
  ],
  texts: {
    miniapp_settings_search_count_text: "Показано {shown} из {total}",
    miniapp_settings_search_empty_heading_text: "Ничего не нашлось",
  },
};
const root = document.createElement("main");
const nav = [];
const api = async (path) => { assert.equal(path, "/admin/settings/all"); return payload; };
const ctx = { h, api, me: {}, navigate: (url) => nav.push(url) };
await screen.render(root, { code: "event" }, ctx);
const input = root.querySelector(".input");
const clear = root.querySelector(".settings-search-clear");
const count = root.querySelector(".settings-search-count");
const empty = root.querySelector(".settings-search-empty");
function search(q) { input.value = q; input.dispatch("input"); }
search("   ");
assert.equal(count.textContent, "");
search("елка");
assert.equal(count.textContent, "Показано 1 из 1");
search("привествие");
assert.equal(count.textContent, "Показано 1 из 1");
const result = root.querySelector(".flat-row");
assert.equal(result.getAttribute("aria-label"), item.label);
result.dispatch("click");
assert.equal(nav.pop(), "#/settings/event/start_text__city__spb");
clear.dispatch("click");
assert.equal(input.value, "");
assert.equal(count.textContent, "");
search("уведомления");
assert.equal(count.textContent, "Показано 0 из 1");
assert.ok(!empty.classList.contains("hidden"));
assert.ok(empty.children.some((e) => e.textContent === "Событие"));
const directory = empty.children.find((e) => e.tagName === "DETAILS");
const [heading, options] = directory.children;
assert.equal(heading.textContent, "Параметры");
assert.deepEqual(options.children.map((e) => e.textContent), ["Заявки"]);
options.children[0].dispatch("click");
assert.equal(nav.pop(), "#/settings/apps");
const target = document.createElement("main");
await screen.render(target, { code: "event", key: item.key }, ctx);
assert.ok(target.querySelector(".settings-row").classList.contains("is-flash"));
assert.equal(target.querySelector(".input").value, "");
screen.unmount();
"""
    proc = subprocess.run(
        [node, "--input-type=module", "-", screen],
        input=script, capture_output=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
