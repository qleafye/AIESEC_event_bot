"""Read the conference status as a delegate before and after payment review."""

import asyncio
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from database import db
from miniapp.routers import hub
from services.i18n import i18n_miniapp_manual
from tests.test_miniapp_routes import _cfg, _client, _hdr, _seed, _set, _use_tmp_db


PAYER, FREE = 706801, 706802


@pytest.fixture
def conference(tmp_path):
    path = _use_tmp_db(tmp_path, "conference-status.db")
    _seed(users=[(PAYER, "approved"), (FREE, "approved")], settings={
        "miniapp_enabled": "on", "reg_form_status_screen": "on", "registration_mode": "full",
        "event_type": "conference", "payment_enabled": "on", "payment_options": "Билет|2500\nБесплатный|0",
        "event_date": "30 октября", "event_place_name": "Петербурге",
        "reg_status_approved_step3_title_text": "Оплати участие повторно",
    })

    async def set_tariffs():
        async with db._connect() as conn:
            await conn.executemany("UPDATE users SET payment_option=?, payment_due=? WHERE telegram_id=?", [
                ("Билет", "31.12.2099 18:00", PAYER), ("Бесплатный", "31.12.2099 18:00", FREE),
            ])
            await conn.commit()

    asyncio.run(set_tariffs())
    with _client(_cfg(path)) as client:
        yield client


def _status(client, uid=PAYER):
    response = client.get("/app/api/hub/status", headers=_hdr(uid))
    assert response.status_code == 200, response.text
    return response.json()


def _assert_review(status):
    assert status["status"] == "approved"
    assert status["payment_confirmation_pending"] is True
    assert status["title"] == "Участие ещё не подтверждено"
    assert status["tile_text"] == "Чек на проверке" and status["screen_body"] == ""
    assert status["payment"] == {
        "status_label": "Чек на проверке", "next_step": "Чек получен и ожидает проверки.",
    }
    assert status["pay_button_text"] is None
    for step in status["next_steps"]:
        assert "оплат" not in f"{step['title']} {step['body']}".lower()


def test_conference_congratulates_only_after_payment(conference):
    unpaid = _status(conference)
    assert unpaid["payment_confirmation_pending"] is True
    assert unpaid["title"] == "Участие ещё не подтверждено" and unpaid["payment"]["amount"] == 2500
    free = _status(conference, FREE)
    assert free["title"] == f"Ты в деле, User {FREE}!" and free["payment"] is None
    assert free["screen_body"] == "Ждём тебя 30 октября в Петербурге."
    assert not free.get("payment_confirmation_pending")

    assert asyncio.run(db.submit_payment_receipt(PAYER, "synthetic-receipt", 101))
    _assert_review(_status(conference))
    _set("payment_enabled", "off")
    _assert_review(_status(conference))
    _set("payment_enabled", "on")
    _set("event_type", "forum")
    forum = _status(conference)
    assert forum["title"] == f"Ты в деле, User {PAYER}!"
    assert forum["screen_body"] == "Ждём тебя 30 октября в Петербурге."
    assert forum["payment"]["status_label"] == "Чек на проверке"
    assert not forum.get("payment_confirmation_pending")

    _set("event_type", "conference")
    assert asyncio.run(db.update_payment_status(PAYER, "paid")) == 1
    paid = _status(conference)
    assert paid["title"] == f"Ты в деле, User {PAYER}!"
    assert paid["screen_body"] == "Ждём тебя 30 октября в Петербурге."
    assert paid["payment"]["status_label"] == "Оплатил"
    assert not paid.get("payment_confirmation_pending")


def test_conference_keeps_review_card_when_payment_settings_fail(conference, monkeypatch):
    assert asyncio.run(db.submit_payment_receipt(PAYER, "synthetic-receipt", 101))
    read_setting = hub.get_setting_typed_for_city

    async def fail_payment_settings(key, city):
        if key in {"payment_enabled", "payment_options"}:
            raise sqlite3.OperationalError("synthetic payment setting failure")
        return await read_setting(key, city)

    monkeypatch.setattr(hub, "get_setting_typed_for_city", fail_payment_settings)
    _assert_review(_status(conference))

    _set("delegate_lang_enabled", "on")
    asyncio.run(db.set_user_lang(PAYER, "en"))
    asyncio.run(i18n_miniapp_manual.seed())
    english = _status(conference)
    assert english["title"] == "Participation is not confirmed yet" and english["screen_body"] == ""
    assert english["payment"] == {
        "status_label": "Receipt under review", "next_step": "We received your receipt. It is awaiting review.",
    }


def test_status_renderer_celebrates_only_when_payment_signal_is_clear():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required")
    subprocess.run([node, "--input-type=module", "-e", """
import assert from "node:assert/strict";
import { render } from "./miniapp/static/js/screens/status.js";

let canvases = 0;
globalThis.getComputedStyle = () => ({ position: "relative" });
globalThis.document = {
  documentElement: { dataset: { motion: "full" } },
  createElementNS: () => ({ setAttribute() {}, appendChild() {} }),
  createElement(tag) {
    assert.equal(tag, "canvas");
    canvases++;
    return { style: {}, getContext: () => null, remove() {} };
  },
};
let nodes = [];
const root = { append: (...items) => nodes.push(...items), replaceChildren: () => { nodes = []; } };
const status = { status: "approved", status_screen_enabled: true, title: "Test title" };
const ctx = {
  h: (tag, props, ...children) => ({
    tag, ...props, children, append: (...items) => children.push(...items), appendChild() {}, remove() {},
  }),
  api: async () => ({ ...status, payment_confirmation_pending: true }),
  setMainButton() {},
};
await render(root, {}, ctx);
assert.ok(nodes.some(node => node.class === "plate plate--status"));
assert.equal(canvases, 0);
ctx.api = async () => status;
await render(root, {}, ctx);
assert.ok(nodes.some(node => node.class === "plate plate--status"));
assert.equal(canvases, 1);
"""], cwd=Path(__file__).parents[1], check=True)
