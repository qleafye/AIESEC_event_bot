"""Версия мастера из настоящего назначения и действующие проверки batch."""
import asyncio
import json
import shutil
import subprocess

import pytest

from config import config
from database import db
from domain.access.assignments import Assignment, load_access
from tests._paths import REPO_ROOT
from tests.test_miniapp_form_state_js import _FAKE_DOM_PRELUDE
from tests.test_miniapp_routes import ADMIN_ID, _cfg, _client, _hdr, _set, _use_tmp_db
from tests.test_staff_assignments_phase63 import USER, change


SETUP = "/app/api/admin/setup"
BATCH = "/app/api/admin/settings/batch"
CITY = "/app/api/admin/settings/city"
KEY = "city_reg_close_date__city__spb"
HIDE = "setup_wizard_dismissed"
DATE = "01.12.2099"
OWNER = USER + 1
NO_SETTINGS = USER + 2
SPB_ONLY = USER + 3


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN_ID])
    monkeypatch.setattr(config, "DB_PATH", config.DB_PATH)
    path = _use_tmp_db(tmp_path)
    _set("miniapp_enabled", "on")
    _set("event_city_enabled", "on")
    _set("role_caps_reg_manager", "moderate_reg\nsettings")
    asyncio.run(db.migrate_staff_assignments())
    change(USER, Assignment("reg_manager", "*"), actor=ADMIN_ID)
    change(OWNER, Assignment("owner", "*"), actor=ADMIN_ID)
    change(NO_SETTINGS, Assignment("stats_manager", "*"), actor=ADMIN_ID)
    change(SPB_ONLY, Assignment("reg_manager", "spb"), actor=ADMIN_ID)
    return _client(_cfg(path))


def get_setup(client, user, mode="city"):
    resp = client.get(SETUP, params={"mode": mode}, headers=_hdr(user))
    assert resp.status_code == 200, resp.text
    return resp.json()


def select_city(client, user, code):
    response = client.post(CITY, json={"code": code}, headers=_hdr(user))
    assert response.status_code == 200, response.text
    assert response.json()["selected"] == code


def batch(client, user, body):
    return client.post(BATCH, json=body, headers=_hdr(user))


def test_city_setup_uses_version_and_local_base(client):
    select_city(client, USER, "spb")
    setup = get_setup(client, USER)
    assert setup["city_header"]["selected"] == "spb"
    assert setup["steps"][-1]["key"] == "readiness"
    step = next(step for step in setup["steps"] if step["key"] == "registration_close")
    field, = step["fields"]
    assert field["key"] == KEY and field["editable"] and field["local_raw"] is None
    body = {"changes": [{"key": KEY, "value": DATE}], "base": {KEY: field["local_raw"]},
            "base_contract": "local", "confirm": []}

    missing = batch(client, USER, body)
    assert (missing.status_code, missing.json()["reason"]) == (409, "assignment_changed")
    assert asyncio.run(db.get_setting(KEY)) is None

    assert setup["assignment_version"] == asyncio.run(load_access(USER)).version
    body["assignment_version"] = setup["assignment_version"]
    saved = batch(client, USER, body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["saved"] == [KEY]
    assert saved.json()["items"][0]["local_raw"] == DATE
    assert asyncio.run(db.get_setting(KEY)) == DATE
    assert asyncio.run(db.get_setting("city_reg_close_date")) is None
    assert get_setup(client, USER)["done_count"] == setup["done_count"] + 1

    select_city(client, USER, "msk")
    other = get_setup(client, USER)
    assert other["city_header"]["selected"] == "msk"
    assert other["assignment_version"] != body["assignment_version"]
    changed = batch(client, USER, body)
    assert (changed.status_code, changed.json()["reason"]) == (409, "assignment_changed")
    rejected = batch(client, USER, {**body, "assignment_version": other["assignment_version"]})
    assert rejected.status_code == 200 and KEY in rejected.json()["errors"]
    assert rejected.json()["saved"] == []

    scoped = get_setup(client, SPB_ONLY)
    assert [city["code"] for city in scoped["city_header"]["cities"]] == ["spb"]
    assert client.post(CITY, headers=_hdr(SPB_ONLY), json={"code": "msk"}).status_code == 400
    foreign_key = "city_reg_close_date__city__msk"
    foreign = batch(client, SPB_ONLY, {
        **body, "assignment_version": scoped["assignment_version"],
        "changes": [{"key": foreign_key, "value": DATE}], "base": {foreign_key: None},
    })
    assert foreign.status_code == 200 and foreign_key in foreign.json()["errors"]
    assert foreign.json()["saved"] == []


def test_dismissal_keeps_common_right_and_existing_assignment_check(client):
    body = {"changes": [{"key": HIDE, "value": "on"}], "base": {}, "confirm": []}
    owner_setup = get_setup(client, OWNER, "full")
    assert owner_setup["show_tile"]
    assert batch(client, OWNER, body).status_code == 409

    manager_setup = get_setup(client, USER, "full")
    denied = batch(client, USER, {**body, "assignment_version": manager_setup["assignment_version"]})
    assert (denied.status_code, denied.json()["reason"]) == (403, "common_denied")
    assert asyncio.run(db.get_setting(HIDE)) is None

    old_version = owner_setup["assignment_version"]
    change(OWNER, Assignment("stats_manager", "spb"), actor=ADMIN_ID)
    stale = batch(client, OWNER, {**body, "assignment_version": old_version})
    assert (stale.status_code, stale.json()["reason"]) == (409, "assignment_changed")
    assert asyncio.run(db.get_setting(HIDE)) is None

    fresh = get_setup(client, OWNER, "full")
    saved = batch(client, OWNER, {**body, "assignment_version": fresh["assignment_version"]})
    assert saved.status_code == 200 and saved.json()["saved"] == [HIDE]
    assert not get_setup(client, OWNER, "full")["show_tile"]
    assert get_setup(client, ADMIN_ID, "full")["assignment_version"] is None
    assert batch(client, ADMIN_ID, {**body, "assignment_version": None}).json()["saved"] == [HIDE]

    denied = client.get(SETUP, headers=_hdr(NO_SETTINGS))
    assert (denied.status_code, denied.json()["reason"]) == (403, "no_cap")


# Исполняем обычный render и api.js. Fetch переносит запросы в TestClient через stdin/stdout.
WIZARD_SCRIPT = _FAKE_DOM_PRELUDE + r"""
const assert = (await import('node:assert/strict')).default;
const { createInterface } = await import('node:readline');
const reader = createInterface({ input: process.stdin });
const input = reader[Symbol.asyncIterator]();
setTimeout(() => { throw new Error('wizard test timed out'); }, 45000).unref();
FakeElement.prototype.replaceChildren = function (...nodes) { this.children = nodes; };
function find(node, match) {
  if (match(node)) return node;
  for (const child of node.children || []) {
    const result = find(child, match);
    if (result) return result;
  }
  return null;
}
FakeElement.prototype.querySelector = function (selector) {
  const matches = selector.startsWith('.')
    ? (el) => selector.slice(1).split('.').every((part) => el.classList?.contains(part))
    : (el) => el.tagName === selector.toUpperCase();
  return find(this, matches);
};
function create(tag, attrs, ...children) {
  const el = h(tag, attrs, ...children);
  el.style = {};
  el.dataset = { value: attrs?.['data-value'] };
  return el;
}
async function bridge(command) {
  console.log(JSON.stringify(command));
  return JSON.parse((await input.next()).value);
}

globalThis.window = {};
let actor = 'manager';
let snapshot;
let failGet = false;
const posts = [];
globalThis.fetch = async (path, { method, body }) => {
  if (failGet && method === 'GET') throw new TypeError('offline');
  const request = { actor, path, method, body: body && JSON.parse(body) };
  const { status, data } = await bridge(request);
  if (path.startsWith('/app/api/admin/setup') && status === 200) snapshot = data;
  if (path.endsWith('/batch')) posts.push({ ...request, status, data });
  return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } });
};
const { api } = await import(%(api)s);
const { render } = await import(%(screen)s);
const { labelText } = await import(%(ui)s);
let root = create('div');
const navigation = [];
const ctx = { h: create, api, navigate: (hash) => navigation.push(hash), setMainButton() {} };
const button = (text) => find(root, (el) => el.tagName === 'BUTTON' && el.textContent === text);
const press = (node) => {
  assert.ok(node, 'button exists');
  return node._listeners.click[0]();
};
async function waitFor(ready) {
  while (!ready()) await new Promise((ok) => setTimeout(ok, 10));
  await new Promise((ok) => setImmediate(ok));
}
function chooseStep(key) {
  press(button(snapshot.texts.all_steps_text));
  const title = labelText(snapshot.steps.find((step) => step.key === key).title);
  const row = find(root, (el) => el.tagName === 'BUTTON' && el.querySelector('.flat-row-title')?.textContent === title);
  press(row);
}
function dateInput(key) {
  return find(root, (el) => el.getAttribute?.('data-key') === key)._nodes.control;
}
function enterDate(input, value) { input.value = value; input.dispatch('input', {}); }

await render(root, {}, ctx);
press(button(snapshot.texts.city_mode_text));
await waitFor(() => snapshot.mode === 'city');
const spbVersion = snapshot.assignment_version;
const spbKey = 'city_reg_close_date__city__spb';
chooseStep('registration_close');
enterDate(dateInput(spbKey), '01.12.2099');
const save = button(snapshot.texts.save_next_text);
await Promise.all([press(save), press(save)]);
assert.equal(posts.length, 1);
assert.deepEqual(posts[0].body, {
  assignment_version: spbVersion, changes: [{ key: spbKey, value: '01.12.2099' }],
  base: { [spbKey]: null }, base_contract: 'local', confirm: [],
});
assert.deepEqual(posts[0].data.saved, [spbKey]);

press(button(snapshot.city_header.cities.find(({ code }) => code === 'msk').label));
await waitFor(() => snapshot.city_header.selected === 'msk');
const mskVersion = snapshot.assignment_version;
assert.notEqual(mskVersion, spbVersion);
const mskKey = 'city_reg_close_date__city__msk';
chooseStep('registration_close');
enterDate(dateInput(mskKey), '02.12.2099');
await press(button(snapshot.texts.save_next_text));
assert.equal(posts[1].body.assignment_version, mskVersion);
assert.deepEqual(posts[1].data.saved, [mskKey]);

chooseStep('registration_close');
const draft = dateInput(mskKey);
enterDate(draft, '03.12.2099');
await bridge({ changeAssignment: true });
await press(button(snapshot.texts.save_next_text));
assert.equal(posts[2].status, 409);
assert.equal(posts[2].data.reason, 'assignment_changed');
assert.equal(draft.value, '03.12.2099');
assert.equal(root.querySelector('.confirm-box').classList.contains('hidden'), false);
assert.equal(find(root, (el) => el.getAttribute?.('role') === 'alert').textContent,
             snapshot.texts.assignment_changed_text);
await press(button(snapshot.texts.save_next_text));
assert.equal(posts.length, 3);
assert.equal(snapshot.assignment_version, mskVersion);
failGet = true;
await press(button(snapshot.texts.assignment_reload_text));
assert.equal(dateInput(mskKey), draft);
failGet = false;
await press(button(snapshot.texts.assignment_reload_text));
const stored = snapshot.steps.find(({ key }) => key === 'registration_close').fields[0];
assert.equal(stored.local_raw, '02.12.2099');
assert.equal(dateInput(mskKey).value, stored.value);
assert.notEqual(snapshot.assignment_version, mskVersion);
assert.equal(posts.length, 3);

actor = 'owner';
root = create('div');
await render(root, {}, ctx);
press(button(snapshot.texts.full_mode_text));
await waitFor(() => snapshot.mode === 'full');
const ownerVersion = snapshot.assignment_version;
press(find(root, (el) => el.tagName === 'BUTTON' && el.dataset?.value === 'forum'));
await press(button(snapshot.texts.save_continue_text));
const confirmation = root.querySelector('.confirm-box');
assert.equal(confirmation.classList.contains('hidden'), false);
assert.deepEqual(posts[3].data.needs_confirm.map(({ key }) => key), ['event_type']);
press(confirmation.querySelector('.btn.ghost'));
assert.equal(button(snapshot.texts.save_continue_text).disabled, false);
assert.equal(posts.length, 4);
await press(button(snapshot.texts.save_continue_text));
assert.deepEqual(posts[4].body.confirm, []);
const confirm = confirmation.querySelector('.btn.danger');
press(confirm);
press(confirm);
await waitFor(() => posts.length === 6 && !root.querySelector('.task-actions').querySelector('.btn').disabled);
assert.deepEqual(posts[5].body.confirm, ['event_type']);
assert.deepEqual(posts[5].data.saved, ['event_type']);
assert.ok(posts.slice(3).every(({ body }) => body.assignment_version === ownerVersion));

press(button(snapshot.texts.all_steps_text));
const hide = find(root, (el) => el.tagName === 'BUTTON' &&
  el.querySelector('.flat-row-title')?.textContent === snapshot.texts.hide_tile_text);
await Promise.all([press(hide), press(hide)]);
assert.equal(posts.length, 7);
assert.equal(posts[6].body.assignment_version, ownerVersion);
assert.deepEqual(posts[6].data.saved, ['setup_wizard_dismissed']);
assert.deepEqual(navigation, ['#/hub']);
reader.close();
"""


def test_wizard_clicks_send_version_through_api(client):
    node = shutil.which("node")
    if not node:
        pytest.skip("node нужен для запуска экрана мастера")
    select_city(client, USER, "spb")
    js = REPO_ROOT / "miniapp" / "static" / "js"
    script = WIZARD_SCRIPT % {
        "api": json.dumps((js / "api.js").as_uri()),
        "screen": json.dumps((js / "screens" / "setup.js").as_uri()),
        "ui": json.dumps((js / "ui.js").as_uri()),
    }
    with subprocess.Popen(
        [node, "--input-type=module", "-e", script], cwd=REPO_ROOT,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8",
    ) as proc:
        for line in proc.stdout:
            request = json.loads(line)
            if request.get("changeAssignment"):
                change(USER, Assignment("stats_manager", "spb"), actor=ADMIN_ID)
                result = {}
            else:
                user = {"manager": USER, "owner": OWNER}[request["actor"]]
                response = client.request(request["method"], request["path"],
                                          headers=_hdr(user), json=request.get("body"))
                result = {"status": response.status_code, "data": response.json()}
            try:
                proc.stdin.write(json.dumps(result) + "\n")
                proc.stdin.flush()
            except OSError:
                proc.wait(timeout=10)
                pytest.fail(proc.stderr.read())
        assert proc.wait(timeout=10) == 0, proc.stderr.read()
    assert get_setup(client, OWNER, "full")["show_tile"] is False
