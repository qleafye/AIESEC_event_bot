"""Доска приёмки `tools/uat_board/app.py`: отметки шагов и сброс с бэкапом.

Сервер на stdlib, без фреймворка: проверяем функции состояния напрямую, HTTP-слой тонкий.
"""
from __future__ import annotations
from tests._paths import REPO_ROOT

import importlib
import json
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = REPO_ROOT


@pytest.fixture()
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("UAT_DATA", str(tmp_path / "data" / "state.json"))
    monkeypatch.syspath_prepend(str(ROOT / "tools" / "uat_board"))
    sys.modules.pop("app", None)
    mod = importlib.import_module("app")
    yield mod
    sys.modules.pop("app", None)


def test_mark_sets_and_clears_step(board):
    state = board._load()
    assert board._mark(state, {"key": "s1.scan.4", "s": "bad", "note": "плашка не появилась", "who": "Тимлид"})
    rec = state["steps"]["s1.scan.4"]
    assert rec["s"] == "bad" and rec["who"] == "Тимлид" and rec["at"]
    assert state["v"] == 1
    # Пустой статус без заметки — запись убирается, версия растёт.
    assert board._mark(state, {"key": "s1.scan.4", "s": "", "note": ""})
    assert "s1.scan.4" not in state["steps"] and state["v"] == 2


def test_mark_rejects_bad_payload(board):
    state = board._load()
    assert not board._mark(state, {"key": "", "s": "ok"})
    assert not board._mark(state, {"key": "s1.qr.1", "s": "maybe"})
    assert state["steps"] == {} and state["v"] == 0


def test_reset_backs_up_previous_state(board):
    state = board._load()
    board._mark(state, {"key": "s1.qr.1", "s": "ok", "note": "", "who": "Кристина"})
    assert board._mark_agent(state, {"key": "s1.qr.2", "commit": "f052465f"})
    board._store(state)
    data_dir = Path(board.DATA).parent

    fresh = board._reset()

    # Отметки агента привязаны к коммиту стенда — новый круг начинается и без них.
    assert fresh == {"v": 3, "steps": {}, "agent": {}}
    assert json.loads(Path(board.DATA).read_text(encoding="utf-8")) == fresh
    backups = sorted(p for p in data_dir.iterdir() if p.name.startswith("state.json.bak-"))
    assert len(backups) == 1
    saved = json.loads(backups[0].read_text(encoding="utf-8"))
    assert saved["steps"]["s1.qr.1"]["who"] == "Кристина"
    assert saved["agent"]["s1.qr.2"]["c"] == "f052465f"


def test_reset_without_file_creates_empty_state(board):
    assert not os.path.exists(board.DATA)
    assert board._reset() == {"v": 1, "steps": {}, "agent": {}}
    assert not [p for p in Path(board.DATA).parent.iterdir() if ".bak-" in p.name]


def test_board_page_is_served_with_three_blocks(board):
    html = board.HTML.decode("utf-8") if isinstance(board.HTML, bytes) else board.HTML
    blocks = html[html.index("const BLOCKS"):html.index("const SESS_TAG")]
    keys = re.findall(r'^\{ key:"(\w+)", icon:', blocks, flags=re.M)
    assert keys == ["nov", "chk", "msk"], keys
    for title in ("Новое с 13.10", "Перепроверка ❌ прошлого прогона", "Форум Москвы: генеральная репетиция"):
        assert title in blocks, title


def _deck_get(board, path):
    import threading
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer

    srv = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        conn = HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        conn.request("GET", path, headers={"Host": "deck.alekseev.info"})
        resp = conn.getresponse()
        return resp.status, resp.getheader("Content-Type"), resp.read()
    finally:
        srv.shutdown()
        srv.server_close()


def test_admin_guide_page_and_images_are_served(board):
    status, ctype, body = _deck_get(board, "/admin-guide")
    assert status == 200 and ctype.startswith("text/html")
    page = body.decode("utf-8")
    assert "Гайд менеджера бота мероприятий АЙСЕК" in page
    assert page.count("shots/admin/") >= 25

    status, ctype, body = _deck_get(board, "/shots/admin/b_app_card.png")
    assert status == 200 and ctype == "image/png" and body[1:4] == b"PNG"

    status, _, _ = _deck_get(board, "/shots/admin/net_takoy_kartinki.png")
    assert status == 404


def test_bot_overview_starts_yl_spb_2027(board):
    """Старт на обзоре: три примера ролей и набросок поста без чужих контактов."""
    status, ctype, body = _deck_get(board, "/bot")
    assert status == 200 and ctype.startswith("text/html"), (status, ctype)
    page = body.decode("utf-8")
    match = re.search(r'<section class="yl-start" id="yl-start".*?</section>', page, flags=re.S)
    assert match, "нет стартового блока"
    block = match.group(0)
    assert "Юлид Петербург · 12 марта 2027" in block
    assert "Один бот" in page and 'data-id="cover"' in page
    for href, title in (
        ("#example-anketa", "Пройти учебную анкету"),
        ("#example-task", "Посмотреть задание за баллы"),
        ("#example-org", "Открыть сценарий организатора"),
    ):
        assert f'href="{href}"' in block
        assert title in block
        assert f'id="{href[1:]}"' in block
    assert block.count("Пример") >= 3
    assert "Другая роль" in block
    assert "Делегат" in block and "Организатор" in block
    assert "вставьте сюда адрес своей формы" in block
    assert "12 марта 2027" in block
    for forbidden in ("t.me/", "YouLead2026", "mailto:", "+7", "@"):
        assert forbidden not in block, forbidden
    for name in ("example-form.png", "example-applications.png", "example-tasks.png"):
        assert f"shots/{name}" in block
        img_status, img_type, img = _deck_get(board, "/shots/" + name)
        assert img_status == 200 and img_type == "image/png" and img[1:4] == b"PNG", name


def test_delegations_deck_is_served(board):
    status, ctype, body = _deck_get(board, "/delegations")
    assert status == 200 and ctype.startswith("text/html")
    page = body.decode("utf-8")
    assert "Как работают делегации вузов в боте" in page
    assert page.count('class="unit"') >= 20

    status, ctype, body = _deck_get(board, "/delegations.pdf")
    assert status == 200 and ctype == "application/pdf" and body[:4] == b"%PDF"
