"""Учебный стенд Юлид Петербург не делит имена, тома и роли с другим событием.

Манифест читается с диска. Демосервер с параметром выбора личности не публикуется.
Двое синтетических пользователей создаются штатным `_seed` и видят только свои роли.
"""
from __future__ import annotations

from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from dashboard.access import resolve_capabilities, staff_city, viewer_scope
from dashboard.db import read_conn
from dashboard.main import create_app as create_dashboard_app
from tests._paths import REPO_ROOT
from tests.test_miniapp_routes import (
    ADMIN_ID,
    _cfg,
    _client,
    _hdr,
    _seed,
    _use_tmp_db,
)

ROOT = REPO_ROOT
TRAINING = ROOT / "deploy" / "yl-spb-training"
COMPOSE = TRAINING / "compose.yml"
PRODUCTION = ROOT / "docker-compose.yml"

DELEGATE_ID = 900100
MANAGER_ID = 900601
GUEST_ID = 900777
EVENT_NAME = "Учебное мероприятие. Здесь можно попробовать регистрацию и задания"
OCCUPIED_PORTS = {8000, 8001, 8002, 8003, 8004}
OCCUPIED_CONTAINERS = {
    "youlead26-dashboard",
    "youlead26-miniapp",
    "realtalk26-dashboard",
    "skillup-dashboard",
    "superdashboard",
}


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _published_ports(service: dict) -> list[str]:
    return [str(item) for item in service.get("ports") or []]


def test_training_manifest_does_not_cross_another_event():
    training = _load(COMPOSE)
    production = _load(PRODUCTION)
    assert training["name"] == "yl-spb-training"
    services = training["services"]
    assert set(services) == {"bot", "dashboard", "miniapp"}

    names = {services[key]["container_name"] for key in services}
    assert names == {
        "yl-spb-training-bot",
        "yl-spb-training-dashboard",
        "yl-spb-training-miniapp",
    }
    production_names = {
        service.get("container_name")
        for service in production["services"].values()
        if service.get("container_name")
    }
    assert names.isdisjoint(production_names)
    assert names.isdisjoint(OCCUPIED_CONTAINERS)

    ports = []
    for service in services.values():
        ports.extend(_published_ports(service))
    assert ports == ["127.0.0.1:8005:8000", "127.0.0.1:8006:8001"]
    host_ports = {int(item.split(":")[1]) for item in ports}
    assert host_ports.isdisjoint(OCCUPIED_PORTS)
    assert "ports" not in services["bot"]

    for service in services.values():
        volumes = service["volumes"]
        assert volumes
        for volume in volumes:
            assert volume.startswith("./data:") or volume.startswith("./logs:")
            assert "YouLead" not in volume and "google_credentials" not in volume
        assert "edge" not in (service.get("networks") or [])
        env = service["environment"]
        assert env["GOOGLE_SHEET_ID"] == ""
        assert env["GOOGLE_CREDENTIALS_FILE"] == ""
        assert env["NEXTCLOUD_WEBDAV_URL"] == ""
        assert env["YANDEX_OAUTH_CLIENT_ID"] == ""
        assert env["DASHBOARD_PUBLIC_URL"] == ""
        assert env["EVENT_CITY_DEFAULT"] == "spb"
        assert "октября" not in env["EVENT_CITIES"]
        assert "YouLead" not in env["EVENT_CITIES"]
        assert service["env_file"] == [".env"]
        assert "BOT_TOKEN" not in env
        assert "DASHBOARD_SESSION_SECRET" not in env
        assert "ADMIN_IDS" not in env

    text = COMPOSE.read_text(encoding="utf-8")
    assert "demo_server" not in text and "?as=" not in text
    assert "training-not-a-token" not in text
    example = (TRAINING / ".env.example").read_text(encoding="utf-8")
    assert "BOT_TOKEN=" in example
    assert "DASHBOARD_SESSION_SECRET=" in example
    assert "000000000:" not in example
    assert not (TRAINING / "demo_server.py").exists()
    ready = (TRAINING / "READY.txt").read_text(encoding="utf-8")
    assert "не выдан" in ready
    assert "https://" not in ready
    folder_text = "\n".join(path.read_text(encoding="utf-8") for path in TRAINING.glob("*") if path.suffix != ".png")
    assert "YouLead2026_bot" not in folder_text
    assert "demo_as" not in "\n".join(
        path.read_text(encoding="utf-8") for path in (ROOT / "miniapp").rglob("*.py")
    )


def test_two_training_users_see_only_their_roles_and_stop_keeps_other_event(tmp_path):
    training_db = _use_tmp_db(tmp_path, "training.db")
    _seed(
        users=[(DELEGATE_ID, "approved")],
        staff=[(MANAGER_ID, "reg_manager", "spb")],
        settings={
            "event_name": EVENT_NAME,
            "event_name_genitive": "учебного мероприятия",
            "miniapp_enabled": "on",
            "registration_mode": "full",
            "uat_seed_enabled": "off",
            "google_sheet_id": "",
        },
    )
    other = tmp_path / "other-event.db"
    other.write_bytes(b"other-event-marker")

    admin_ids = (ADMIN_ID,)
    with read_conn(training_db) as conn:
        assert resolve_capabilities(conn, DELEGATE_ID, admin_ids) == set()
        assert staff_city(conn, DELEGATE_ID) is None
        assert resolve_capabilities(conn, MANAGER_ID, admin_ids) == {
            "moderate_reg",
            "moderate_receipts",
        }
        assert staff_city(conn, MANAGER_ID) == "spb"
        assert viewer_scope(conn, MANAGER_ID, admin_ids, requested_city="msk").city == "spb"
        assert resolve_capabilities(conn, GUEST_ID, admin_ids) == set()

    cfg = _cfg(training_db, public_url="", bot_username="", event_city_default="spb")
    mini = _client(cfg)
    delegate = mini.get("/app/api/me?as=1", headers=_hdr(DELEGATE_ID))
    manager = mini.get("/app/api/me?as=900001", headers=_hdr(MANAGER_ID))
    assert delegate.status_code == 200
    assert manager.status_code == 200
    delegate_body = delegate.json()
    manager_body = manager.json()
    assert delegate_body["telegram_id"] == DELEGATE_ID
    assert delegate_body["is_staff"] is False
    assert delegate_body["caps"] == []
    assert delegate_body["event_name"] == EVENT_NAME
    assert manager_body["telegram_id"] == MANAGER_ID
    assert manager_body["is_staff"] is True
    assert manager_body["city"] == "spb"
    assert manager_body["caps"] == ["moderate_receipts", "moderate_reg"]
    assert manager_body["dashboard_url"] is None

    guest = TestClient(create_dashboard_app(cfg=cfg), base_url="https://testserver")
    login = guest.get("/login")
    assert login.status_code == 200
    assert "Вход для организаторов" in login.text
    assert "telegram-widget" not in login.text
    home = guest.get("/", follow_redirects=False)
    assert home.status_code == 302
    assert home.headers["location"] == "/login"

    Path(training_db).unlink()
    assert not Path(training_db).exists()
    assert other.read_bytes() == b"other-event-marker"
