"""Поведение клика и видимого экрана Mini App. Серверные тесты не трогает."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE = r"""
import { controlOf, createVisit, screenOf } from "./miniapp/static/js/interaction.js";

const idle = 30 * 60 * 1000;
const visit = createVisit({ prefix: "clickpre", uiVersion: "build-66" });

function kinds(result) {
  return result.post.map((row) => row.kind);
}

const programClick = visit.press({
  hash: "#/program",
  visibility: "visible",
  now: 1000,
});
const again = visit.press({
  hash: "#/program",
  visibility: "visible",
  now: 1000,
});
const explicit = visit.press({
  button: "open_program",
  hash: "#/hub?token=secret",
  visibility: "visible",
  now: 1100,
});
const sensitive = visit.press({
  button: "#/settings?token=secret",
  hash: "#/settings?token=secret&initData=1",
  visibility: "visible",
  now: 1200,
});
const unknownClick = visit.press({
  hash: "#/not-a-screen?token=secret",
  visibility: "visible",
  now: 1300,
});
const hiddenClick = visit.press({
  hash: "#/tasks",
  visibility: "hidden",
  now: 1400,
});

const rendered = visit.render({
  hash: "#/program",
  currentHash: "#/program",
  visibility: "visible",
  rendered: true,
  now: 2000,
});
const stale = visit.render({
  hash: "#/program",
  currentHash: "#/hub",
  visibility: "visible",
  rendered: true,
  now: 2100,
});
const wrong = visit.render({
  hash: "#/missing",
  currentHash: "#/missing",
  visibility: "visible",
  rendered: true,
  now: 2200,
});
const failed = visit.render({
  hash: "#/shop",
  currentHash: "#/shop",
  visibility: "visible",
  rendered: true,
  error: true,
  now: 2300,
});
const preview = visit.render({
  hash: "#/shop",
  currentHash: "#/shop",
  visibility: "visible",
  rendered: true,
  preview: true,
  now: 2400,
});
const hidden = visit.render({
  hash: "#/tasks",
  currentHash: "#/tasks",
  visibility: "hidden",
  rendered: true,
  now: 2500,
});
const early = visit.reveal({
  hash: "#/tasks",
  currentHash: "#/tasks",
  visibility: "hidden",
  now: 2600,
});
const shown = visit.reveal({
  hash: "#/hub",
  currentHash: "#/tasks",
  visibility: "visible",
  now: 3000,
});
const still = visit.reveal({
  hash: "#/tasks",
  currentHash: "#/tasks",
  visibility: "visible",
  now: 3000 + idle - 1,
});
const returned = visit.reveal({
  hash: "#/tasks",
  currentHash: "#/tasks",
  visibility: "visible",
  now: 3000 + idle,
});

const other = createVisit({ uiVersion: "build-66" });
const third = createVisit({ uiVersion: "build-66" });

const calls = [];
globalThis.window = { Telegram: { WebApp: {} } };
globalThis.document = { body: { dataset: {} } };
globalThis.fetch = () => { throw new Error("network"); };
const api = await import("./miniapp/static/js/api.js");
let threw = false;
try { api.postInteraction({ kind: "button", screen: "program", button: "nav_program", event_id: "clickpre1", ui_version: "build-66" }); }
catch (_) { threw = true; }
document.body.dataset.analyticsEnabled = "on";
globalThis.fetch = (url, opts) => {
  calls.push({ url, body: opts.body });
  return Promise.reject(new Error("down"));
};
api.postInteraction({
  kind: "button",
  screen: "program",
  button: "nav_program",
  event_id: "clickpre1",
  ui_version: "build-66",
  hash: "#/settings?token=secret",
});
document.body.dataset.analyticsEnabled = "off";
api.postInteraction({
  kind: "button",
  screen: "hub",
  button: "nav_hub",
  event_id: "clickpre2",
  ui_version: "build-66",
});
const bare = { body: {} };
const previous = document.body;
document.body = bare;
try { api.postInteraction({ kind: "screen", screen: "hub", event_id: "clickpre3", ui_version: "v" }); }
catch (_) { threw = true; }
document.body = previous;

const app = await import("node:fs").then((fs) => fs.readFileSync("./miniapp/static/js/app.js", "utf8"));

console.log(JSON.stringify({
  control: controlOf("#/program"),
  screen: screenOf("#/program"),
  programClick,
  again,
  explicit,
  sensitive,
  unknownClick,
  hiddenClick,
  rendered,
  stale,
  wrong,
  failed,
  preview,
  hidden,
  early,
  shown,
  still,
  returned,
  prefixes: [other.prefix(), third.prefix()],
  calls,
  threw,
  wiresClick: app.includes("visit.press") && app.includes('closest("[data-control], a[href]")'),
  wiresReveal: app.includes("visit.reveal") && app.includes("visit.render"),
  noCurrentScreen: !app.includes("screenOf(location.hash)"),
}));
"""


def test_nav_click_render_and_hidden_screens():
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", NODE],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["control"] == "nav_program"
    assert report["screen"] == "program"
    assert report["wiresClick"] is True
    assert report["wiresReveal"] is True
    assert report["noCurrentScreen"] is True
    assert report["threw"] is False

    click = report["programClick"]["post"]
    assert [(row["button"], row["screen"], row["kind"]) for row in click] == [
        ("nav_program", "program", "button"),
    ]
    assert "token" not in json.dumps(click)
    assert report["again"]["post"] == []
    assert report["programClick"]["activity"] == 1000

    explicit = report["explicit"]["post"][0]
    assert explicit["button"] == "open_program"
    assert explicit["screen"] == "program"
    assert "secret" not in json.dumps(explicit)

    sensitive = report["sensitive"]["post"][0]
    assert sensitive["button"] == "nav_settings"
    assert sensitive["screen"] == "settings"
    assert "secret" not in json.dumps(sensitive)
    assert "initData" not in json.dumps(sensitive)

    assert report["unknownClick"]["post"] == []
    assert report["hiddenClick"]["post"] == []
    assert report["hiddenClick"]["activity"] == report["sensitive"]["activity"]

    rendered = report["rendered"]["post"]
    assert [row["kind"] for row in rendered] == ["app_open", "screen"]
    assert {row["screen"] for row in rendered} == {"program"}
    assert report["rendered"]["activity"] == 2000

    for name in ("stale", "wrong", "failed", "preview", "hidden", "early"):
        assert report[name]["post"] == [], name
        assert report[name]["activity"] == 2000, name

    shown = report["shown"]["post"]
    assert [row["kind"] for row in shown] == ["screen"]
    assert shown[0]["screen"] == "tasks"
    assert report["shown"]["activity"] == 3000
    assert report["still"]["post"] == []
    assert report["still"]["activity"] == 3000

    opened = report["returned"]["post"]
    assert [row["kind"] for row in opened] == ["app_open", "screen"]
    assert opened[0]["screen"] == "tasks"
    ids = [row["event_id"] for row in click + [explicit] + rendered + shown + opened]
    assert len(ids) == len(set(ids))
    assert all(item.startswith("clickpre") or len(item) >= 8 for item in ids)
    assert report["prefixes"][0] != report["prefixes"][1]
    assert all(item.startswith("e") and len(item) >= 8 for item in report["prefixes"])

    assert report["calls"][0]["url"] == "/app/api/interaction"
    body = json.loads(report["calls"][0]["body"])
    assert body == {
        "kind": "button",
        "screen": "program",
        "button": "nav_program",
        "event_id": "clickpre1",
        "ui_version": "build-66",
    }
    assert len(report["calls"]) == 1
