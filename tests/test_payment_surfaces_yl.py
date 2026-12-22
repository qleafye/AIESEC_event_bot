"""Read payment state through the endpoints used by the Mini App."""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from database import db
from domain.cities import per_city_key
from miniapp.routers.hub import _payment_card
from services.i18n.i18n import src_hash
from services.i18n.i18n_miniapp_manual import MANUAL_EN
from tests.test_miniapp_routes import _cfg, _client, _hdr, _seed, _set, _use_tmp_db


@pytest.mark.parametrize("event_type,event_name,season", [
    ("conference", "NatCo 26", "NatCo 26"),
    ("forum", "YouLead 27", "YL'27"),
])
def test_payment_surfaces_reopen(tmp_path, event_type, event_name, season):
    db_path = _use_tmp_db(tmp_path, "payment_surfaces.db")
    cases = {
        "single": ("approved", "msk", "Билет", None, None),
        "selected": ("approved", "spb", "Билет", "not_paid", None),
        "no_tariff": ("approved", "spb", None, "not_paid", None),
        "review": ("approved", "spb", "Билет", "receipt_sent", "review_file"),
        "confirmed": ("approved", "spb", "Билет", "receipt_sent", "paid_file"),
        "retry": ("approved", "spb", "Билет", "receipt_sent", "old_file"),
        "off": ("approved", "msk", "Билет", "not_paid", None),
        "pending": ("pending", "spb", "Билет", "not_paid", None),
        "delegation": ("approved", "spb", "Билет", "not_paid", None),
    }
    ids = {case: 900200 + i for i, case in enumerate(cases)}
    _seed(users=[(ids[case], row[0]) for case, row in cases.items()], settings={
        "miniapp_enabled": "on", "reg_form_status_screen": "on", "registration_mode": "full",
        "event_type": event_type, "event_name": event_name, "event_season": season,
        "event_city_enabled": "on", "payment_enabled": "on", "payment_options": "Билет|2500",
        per_city_key("payment_options", "spb"): "Участие|2000\nБилет|3500",
        per_city_key("reg_status_tile_approved_text", "spb"): "Делегат СПб · оплата до {дата}",
        per_city_key("menu_payment_label", "spb"): "Взнос и документы",
        per_city_key("reg_status_approved_body_text", "spb"): "Встречаемся у главного входа.",
        per_city_key("reg_status_approved_step1_title_text", "spb"): "Подготовьте документы для чек-ина",
        per_city_key("reg_status_approved_step2_title_text", "spb"): "Оплатите взнос повторно",
        per_city_key("reg_status_review_step3_title_text", "spb"): "Проверьте программу",
    })

    async def set_payment_rows():
        async with db._connect() as conn:
            for case, (_, city, option, status, file_id) in cases.items():
                await conn.execute(
                    "UPDATE users SET event_city=?, season=?, payment_option=?, payment_due=?, "
                    "payment_status=?, receipt_file_id=?, avatar_file_id='local_avatar' WHERE telegram_id=?",
                    (city, season, option, "31.12.2099 18:00", status, file_id, ids[case]),
                )
            await conn.execute(
                "UPDATE users SET delegation_answer_id=? WHERE telegram_id=?",
                (1234, ids["delegation"]),
            )
            await conn.commit()
        assert await db.update_payment_status(
            ids["confirmed"], "paid", require_status="receipt_sent", require_receipt_file_id="paid_file",
        ) == 1
        assert await db.update_payment_status(
            ids["retry"], "not_paid", require_status="receipt_sent", require_receipt_file_id="old_file",
        ) == 1

    asyncio.run(set_payment_rows())
    client = _client(_cfg(db_path))

    def read_case(case):
        uid = ids[case]
        before = asyncio.run(db.get_user(uid))
        headers = _hdr(uid)
        result = []
        for _ in range(2):
            status = client.get("/app/api/hub/status", headers=headers)
            hub = client.get("/app/api/hub", headers=headers)
            profile = client.get("/app/api/profile", headers=headers)
            assert status.status_code == 200, status.text
            expected_code = 403 if case == "pending" else 200
            assert hub.status_code == profile.status_code == expected_code, (hub.text, profile.text)
            result.append((status.json(), profile.json().get("payment_status_label")))
        after = asyncio.run(db.get_user(uid))
        assert before == after
        assert result[0] == result[1]
        status, label = result[1]
        print(json.dumps({
            "event": event_name, "case": case, "city": after["event_city"],
            "db_status": after["payment_status"], "receipt": after["receipt_file_id"],
            "same_db_after_reopen": before == after, "hub_tile": status["tile_text"],
            "profile": label, "card": status["payment"], "button": status["pay_button_text"],
            "body": status["screen_body"], "steps": status["next_steps"],
        }, ensure_ascii=False))
        return status, label

    seen = {case: read_case(case) for case in cases if case != "off"}
    _set(per_city_key("payment_enabled", "msk"), "off")
    seen["off"] = read_case("off")
    assert asyncio.run(db.update_payment_status(
        ids["retry"], "receipt_sent", receipt_file_id="new_file",
    )) == 1
    retry_review, retry_label = read_case("retry")

    for case, amount in (("single", 2500), ("selected", 3500), ("retry", 3500)):
        status, label = seen[case]
        assert status["payment"]["amount"] == amount
        assert status["payment"]["bot_url"] == "https://t.me/YouLead_test_bot"
        assert "Если в меню бота" in status["payment"]["next_step"]
        assert status["payment"]["reminder_note"] is None
        assert all("подтвердит за день" not in step["body"] for step in status["next_steps"])
        assert "31.12.2099" in status["tile_text"]
        assert label == "Не оплатил"
    assert seen["selected"][0]["tile_text"].startswith("Делегат СПб")
    assert "Взнос и документы" in seen["selected"][0]["payment"]["next_step"]

    settled = (
        (seen["review"], "Чек на проверке"),
        (seen["confirmed"], "Оплатил"),
        ((retry_review, retry_label), "Чек на проверке"),
    )
    for (status, label), expected in settled:
        assert label == expected
        assert label in status["tile_text"]
        assert status["payment"]["status_label"] == label
        assert not {"amount", "due_date", "bot_url"} & status["payment"].keys()
        assert status["screen_body"] == "Встречаемся у главного входа."
        assert status["next_steps"][0]["title"] == "Подготовьте документы для чек-ина"
        assert all("оплат" not in step["title"].lower() for step in status["next_steps"])
    assert "ожидает проверки" in seen["review"][0]["payment"]["next_step"]
    assert "Оплата подтверждена" in seen["confirmed"][0]["payment"]["next_step"]

    for case in ("no_tariff", "off", "pending", "delegation"):
        status, label = seen[case]
        assert status["payment"] is None
        assert "оплатить участие" not in (status["screen_body"] or "").lower()
    assert all("оплат" not in step["title"].lower() for step in seen["pending"][0]["next_steps"])
    assert seen["pending"][0]["next_steps"][2]["title"] == "Проверьте программу"
    assert "реквизиты" not in seen["pending"][0]["next_steps"][2]["body"].lower()
    assert seen["off"][1] == seen["delegation"][1] == ""
    assert all(status["pay_button_text"] is None for status, _ in seen.values())

    async def direct_card_reads():
        en = {src_hash(source): translated for source, translated in MANUAL_EN.items()}
        reviewed = await db.get_user(ids["review"])
        off = await db.get_user(ids["off"])
        delegation = await db.get_user(ids["delegation"])
        selected = await db.get_user(ids["selected"])
        assert await _payment_card({**off, "payment_status": "paid"}, "ru", {}) is None
        assert await _payment_card({**delegation, "payment_status": "receipt_sent"}, "ru", {}) is None
        assert await _payment_card(reviewed, "en", en) == {
            "status_label": "Receipt under review",
            "next_step": "We received your receipt. It is awaiting review.",
        }
        for username in (None, "invalid?start=other"):
            hint_only = await _payment_card(selected, "en", en, bot_username=username)
            assert "If you see" in hint_only["next_step"]
            assert "bot_url" not in hint_only

    asyncio.run(direct_card_reads())


def test_payment_status_has_no_action_without_telegram_sdk():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required")
    subprocess.run(
        [node, "tests/payment_surfaces_yl.mjs"], cwd=Path(__file__).parents[1], check=True,
    )
