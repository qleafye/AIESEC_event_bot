"""Порядок доставки Mini App и показ кнопок рабочего стола."""
import asyncio
import json
import subprocess
import time
from types import SimpleNamespace

from aiogram.types import InlineKeyboardButton as Button

from handlers.access import workspace as desk_ui

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]

NODE = r"""
import { createVisit, controlOf } from "./miniapp/static/js/interaction.js";
import { readFileSync } from "node:fs";

function flush() {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

const calls = [];
const hang = [];
globalThis.window = { Telegram: { WebApp: { initData: "auth-a" } } };
globalThis.document = {
  body: { dataset: { analyticsEnabled: "on" } },
  querySelector: () => null,
};
globalThis.fetch = (url, opts) => {
  const row = { url, body: opts.body, auth: opts.headers["X-Telegram-Init-Data"] || "", signal: opts.signal };
  calls.push(row);
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  row.resolve = resolve;
  row.reject = reject;
  if (opts.signal) {
    opts.signal.addEventListener("abort", () => reject(new Error("aborted")));
  }
  return promise;
};

const api = await import("./miniapp/static/js/api.js");
const visit = createVisit({ prefix: "orderpre", uiVersion: "build-66" });
const button = controlOf("#/program");
const press = visit.press({
  hash: "#/program",
  button,
  visibility: "visible",
  now: 1000,
});
const shown = visit.render({
  hash: "#/program",
  currentHash: "#/program",
  visibility: "visible",
  rendered: true,
  now: 2000,
  uiVersion: "build-66",
});
for (const row of press.post) api.postInteraction(row);
for (const row of shown.post) api.postInteraction(row);
const started = calls.map((row) => JSON.parse(row.body).kind);
calls[0].resolve({ ok: true });
await flush();
await flush();
const afterButton = calls.map((row) => JSON.parse(row.body).kind);
calls[1].reject(new Error("down"));
await flush();
await flush();
const afterFailure = calls.map((row) => JSON.parse(row.body).kind);

document.body.dataset.analyticsEnabled = "off";
api.postInteraction({ kind: "screen", screen: "hub", event_id: "off1", ui_version: "v" });
document.body.dataset.analyticsEnabled = "on";
const beforePreview = calls.length;
document.querySelector = (sel) => (sel === "[data-staff-preview]" ? { preview: true } : null);
api.postInteraction({ kind: "button", screen: "program", button: "nav_program", event_id: "prev1", ui_version: "v" });
document.querySelector = () => null;
api.postInteraction({ kind: "button", screen: "program", button: "nav_program", event_id: "auth1", ui_version: "v" });
api.postInteraction({ kind: "screen", screen: "program", event_id: "auth2", ui_version: "v" });
window.Telegram.WebApp.initData = "auth-b";
api.postInteraction({ kind: "screen", screen: "hub", event_id: "auth3", ui_version: "v" });
const auths = calls.slice(beforePreview).map((row) => ({
  kind: JSON.parse(row.body).kind,
  auth: row.auth,
  event: JSON.parse(row.body).event_id,
}));
if (calls[beforePreview]) calls[beforePreview].resolve({ ok: true });
await flush();
await flush();
const afterAuth = calls.slice(beforePreview).map((row) => JSON.parse(row.body).event_id);

document.body.dataset.analyticsEnabled = "off";
api.postInteraction({ kind: "screen", screen: "hub", event_id: "drop", ui_version: "v" });
document.body.dataset.analyticsEnabled = "on";
window.Telegram.WebApp.initData = "auth-c";
const hangFetch = globalThis.fetch;
globalThis.fetch = (url, opts) => {
  const row = { event: JSON.parse(opts.body).event_id };
  hang.push(row);
  return new Promise((resolve, reject) => {
    if (opts.signal) opts.signal.addEventListener("abort", () => reject(new Error("aborted")));
  });
};
api.postInteraction({ kind: "button", screen: "program", button: "nav_program", event_id: "hang", ui_version: "v" });
api.postInteraction({ kind: "screen", screen: "program", event_id: "next", ui_version: "v" });
await new Promise((resolve) => setTimeout(resolve, 500));
const released = hang.map((row) => row.event);

const app = readFileSync("./miniapp/static/js/app.js", "utf8");
const clickAt = app.indexOf("visit.press");
const renderAt = app.indexOf("publishVisit(hash)");
const controlAt = app.indexOf('"data-control": controlOf(item.hash)');

console.log(JSON.stringify({
  button,
  press: press.post.map((row) => [row.kind, row.button, row.screen]),
  shown: shown.post.map((row) => [row.kind, row.screen]),
  started,
  afterButton,
  afterFailure,
  beforePreview,
  auths,
  afterAuth,
  released,
  clickWired: clickAt !== -1 && renderAt !== -1,
  navUsesControl: controlAt !== -1,
  pressUsesControl: app.includes('node.getAttribute("data-control")'),
}));
"""


def test_interaction_order_preview_and_program_click():
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", NODE],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["button"] == "nav_program"
    assert report["press"] == [["button", "nav_program", "program"]]
    assert report["shown"] == [["app_open", "program"], ["screen", "program"]]
    assert report["started"] == ["button"]
    assert report["afterButton"] == ["button", "app_open"]
    assert report["afterFailure"] == ["button", "app_open", "screen"]
    assert report["auths"] == [
        {"kind": "button", "auth": "auth-a", "event": "auth1"},
        {"kind": "screen", "auth": "auth-b", "event": "auth3"},
    ]
    assert report["afterAuth"] == ["auth1", "auth3"]
    assert "auth2" not in report["afterAuth"]
    assert report["released"] == ["hang", "next"]
    assert report["clickWired"] is True
    assert report["navUsesControl"] is True
    assert report["pressUsesControl"] is True


def _install(monkeypatch, tasks):
    async def effective_scope(uid, access):
        return "kzn"

    async def stage(scope):
        return "Идёт набор"

    async def city_label(scope):
        return "Казань"

    async def admin_keyboard(uid, full=False):
        from aiogram.types import InlineKeyboardMarkup
        return InlineKeyboardMarkup(inline_keyboard=[
            [Button(text="Найти", callback_data="admin_lookup")],
            [Button(text="Сырой", callback_data="admin_legacy")],
            [Button(text="Внешняя", url="https://example.test/doc")],
        ])

    monkeypatch.setattr(desk_ui.desk, "effective_scope", effective_scope)
    monkeypatch.setattr(desk_ui.desk, "tasks", tasks)
    monkeypatch.setattr(desk_ui.desk, "stage", stage)
    monkeypatch.setattr(desk_ui, "city_label", city_label)
    monkeypatch.setattr(desk_ui, "build_admin_keyboard", admin_keyboard)


def _task(callback, title, group="Настройки", tags="поиск"):
    return dict(group=group, title=title, callback=callback, path="", tags=tags, count=None)


def _message():
    sent = {}

    class Message:
        from_user = SimpleNamespace(id=7)

        async def answer(self, **payload):
            sent["payload"] = payload
            sent["answered"] = True
            return payload

    return Message(), sent


def test_desk_emits_known_buttons_only_after_send(monkeypatch):
    events = []
    order = []

    async def tasks(caps, scope):
        rows = []
        if "settings" in caps:
            rows.append(_task("admin_settings", "Все настройки"))
        if "program" in caps:
            rows.append(_task("admin_program", "Программа", "День форума", "сессии"))
        return rows

    async def track(**kwargs):
        order.append("track")
        events.append(kwargs)

    _install(monkeypatch, tasks)
    monkeypatch.setattr("services.product_chat._recording_on", lambda: True)
    monkeypatch.setattr("services.product_chat.track", track)

    message, sent = _message()

    async def answer(**payload):
        order.append("send")
        sent["answered"] = True
        return payload

    message.answer = answer
    asyncio.run(desk_ui.open_desk(message, None, {"settings", "program"}, False, ""))
    assert order[0] == "send"
    assert [row["button"] for row in events] == ["settings_menu"]
    assert events[0]["entry_type"] == "button_shown"
    assert events[0]["surface"] == "organizer_menu"
    assert events[0]["screen"] == "admin_menu"
    assert "buttons_shown" not in [row["button"] for row in events]
    assert "admin_program" not in json.dumps(events)
    assert "program_day" not in json.dumps(events)

    events.clear()
    order.clear()
    asyncio.run(desk_ui.open_desk(message, None, {"settings"}, True, ""))
    assert [row["button"] for row in events] == ["settings_menu", "lookup"]
    assert all(row["entry_type"] == "button_shown" for row in events)
    dumped = json.dumps(events)
    assert "admin_legacy" not in dumped
    assert "example.test" not in dumped
    assert "Все настройки" not in dumped

    events.clear()
    asyncio.run(desk_ui.open_desk(message, None, {"program"}, False, ""))
    assert events == []


def test_desk_skips_failed_send_and_disabled_recording(monkeypatch):
    events = []

    async def tasks(caps, scope):
        return [_task("admin_settings", "Все настройки")]

    async def track(**kwargs):
        await asyncio.sleep(2)
        events.append(kwargs)

    _install(monkeypatch, tasks)
    monkeypatch.setattr("services.product_chat.track", track)
    monkeypatch.setattr("services.product_chat._recording_on", lambda: True)
    message, _sent = _message()

    async def fail(**payload):
        raise RuntimeError("telegram down")

    message.answer = fail
    try:
        asyncio.run(desk_ui.open_desk(message, None, {"settings"}, False, ""))
    except RuntimeError:
        pass
    else:
        raise AssertionError("send failure must surface")
    assert events == []

    monkeypatch.setattr("services.product_chat._recording_on", lambda: False)

    async def ok(**payload):
        return payload

    message.answer = ok
    started = time.perf_counter()
    asyncio.run(desk_ui.open_desk(message, None, {"settings"}, False, ""))
    assert time.perf_counter() - started < 0.3
    assert events == []


def test_desk_edit_failure_and_action_are_separate(monkeypatch):
    events = []

    async def tasks(caps, scope):
        return [_task("admin_settings", "Все настройки")]

    async def track(**kwargs):
        events.append(kwargs["entry_type"] + ":" + str(kwargs["button"]))

    _install(monkeypatch, tasks)
    monkeypatch.setattr("services.product_chat._recording_on", lambda: True)
    monkeypatch.setattr("services.product_chat.track", track)

    access = SimpleNamespace(workspace=True, version="0123456789", caps=lambda scope: {"settings"})

    async def load_access(uid):
        return access

    monkeypatch.setattr(desk_ui, "load_access", load_access)
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=7),
        data="desk:exit",
        message=SimpleNamespace(),
    )

    async def edit_text(**payload):
        raise RuntimeError("edit failed")

    async def answer(*args, **kwargs):
        return None

    callback.message.edit_text = edit_text
    callback.message.answer = answer

    async def ack():
        return None

    callback.answer = ack
    try:
        asyncio.run(desk_ui.return_to_desk(callback))
    except RuntimeError:
        pass
    else:
        raise AssertionError("edit failure must surface")
    assert events == []

    async def edit_ok(**payload):
        return payload

    callback.message.edit_text = edit_ok
    assert asyncio.run(desk_ui.return_to_desk(callback)) is True
    assert events == ["button_shown:settings_menu"]

    events.clear()
    access.workspace = False
    asyncio.run(desk_ui.action(callback))
    assert events == ["text_menu:menu_item"]
