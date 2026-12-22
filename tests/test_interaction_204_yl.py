from unittest.mock import Mock

import pytest

from miniapp import interaction
from tests.test_miniapp_routes import DELEGATE_ID, _cfg, _client, _hdr, _standard_seed, _use_tmp_db


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PRODUCT_ANALYTICS_ENABLED", "0")
    db_path = _use_tmp_db(tmp_path)
    _standard_seed()
    interaction.reset_runtime()
    try:
        with _client(_cfg(db_path)) as app_client:
            yield app_client
    finally:
        interaction.reset_runtime()


def _post(client, kind, event_id):
    return client.post(
        "/app/api/interaction",
        headers=_hdr(DELEGATE_ID),
        json={"kind": kind, "screen": "hub", "event_id": event_id},
    )


def _assert_empty(response):
    assert response.status_code == 204, response.text
    assert response.content == b""


def test_open_and_validation(client, monkeypatch):
    write = Mock()
    monkeypatch.setattr(interaction, "_write", write)
    _assert_empty(_post(client, "app_open", "evt-open-001"))
    _assert_empty(_post(client, "app_open", "evt-open-002"))
    write.assert_called_once()
    fields = write.call_args.args[1]
    assert (fields["entry_type"], fields["outcome"]) == ("app_open", "opened")

    invalid = _post(client, "unknown", "evt-invalid")
    assert invalid.status_code == 400
    assert invalid.json() == {"reason": "bad_event"}
    duplicate = _post(client, "app_open", "evt-open-001")
    assert duplicate.status_code == 409
    assert duplicate.json() == {"reason": "duplicate"}
    write.assert_called_once()


def test_collection_failure(client, monkeypatch):
    write = Mock(side_effect=RuntimeError("test writer unavailable"))
    monkeypatch.setattr(interaction, "_write", write)
    _assert_empty(_post(client, "screen", "evt-write-001"))
    write.assert_called_once()

    monkeypatch.setattr(interaction, "_base", lambda *args, **kwargs: None)
    _assert_empty(_post(client, "screen", "evt-skip-001"))
    write.assert_called_once()
    assert client.get("/app").status_code == 200
