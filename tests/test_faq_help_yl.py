from tests.test_miniapp_faq_260906 import client, DELEGATE_ID
from tests.test_miniapp_routes import _hdr, _set


def test_delegate_help_requires_real_contact_link(client):
    _set("menu_contacts", "on")
    _set("contact_person", "Организатор")
    _set("contact_vk", "")
    _set("contact_tg", "")
    page = client.get("/app/api/faq", headers=_hdr(DELEGATE_ID)).json()
    assert page["items"] == []
    assert page["manager"] is None
    assert page["help_texts"]["unavailable"]
    _set("contact_person", "https://t.me/organizer")
    page = client.get("/app/api/faq", headers=_hdr(DELEGATE_ID)).json()
    assert page["manager"]["href"] == "#/contacts"
    assert page["help_texts"]["contact_hint"]
    _set("menu_contacts", "off")
    assert client.get("/app/api/faq", headers=_hdr(DELEGATE_ID)).json()["manager"] is None


def test_delegate_cannot_use_manager_journal(client):
    assert client.get("/app/api/questions", headers=_hdr(DELEGATE_ID)).status_code == 403
