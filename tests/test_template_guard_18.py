"""18 шаблонов: порча на чтении падает на завод, город — на общий текст."""
import asyncio

from domain.settings.schema import SETTINGS_SCHEMA, get_setting_typed
from domain.settings.template_guard import after_translation, substitution_fault


def test_format_spec_and_literal_rules():
    invites = "miniapp_hub_referral_invites_text"
    assert substitution_fault(invites, "Счёт {count:02d}") is False
    assert "Счёт {count:02d}".format(count=7) == "Счёт 07"
    assert substitution_fault(invites, "Приглашено: {count}") is False
    assert substitution_fault(invites, "без подстановок") is False
    assert substitution_fault(invites, "") is False
    assert substitution_fault(invites, "{count") is True
    assert substitution_fault(invites, "{nope}") is True
    assert substitution_fault(invites, "{count.__class__}") is True
    assert substitution_fault(invites, "{count!s}") is True
    assert substitution_fault(invites, "{count:{w}d}") is True
    assert substitution_fault(invites, "{count:099d}") is True
    assert substitution_fault("miniapp_profile_submitted_text", "Отправлена {date:02d}") is True
    progress = "reg_form_progress_text"
    assert substitution_fault(progress, "Шаг {step} из {total}") is False
    assert substitution_fault(progress, "Номер {step}/{total} и {step}/{total}") is False
    assert substitution_fault(progress, "Шаг {step:02d}") is True
    assert substitution_fault("event_name", "{count:02d}") is None
    assert after_translation(progress, "Шаг {step} из {total}", "Step {step") == "Шаг {step} из {total}"
    assert after_translation("onsite_wrong_city_text", "Город {city}", "City {city}") == "City {city}"


def test_corrupt_global_raw_falls_back_to_factory(tmp_path):
    from config import config
    from database import db
    from domain.cities import get_setting_typed_for_city, per_city_key
    from tests._dbtpl import fast_init_db

    config.DB_PATH = str(tmp_path / "guard.db")
    fast_init_db()
    key = "miniapp_hub_referral_invites_text"
    factory = SETTINGS_SCHEMA[key]["default"]
    asyncio.run(db.set_setting(key, "Счёт {count"))
    assert asyncio.run(get_setting_typed(key)) == factory
    asyncio.run(db.set_setting(key, "Счёт {count:02d}"))
    assert asyncio.run(get_setting_typed(key)) == "Счёт {count:02d}"
    asyncio.run(db.set_setting(key, ""))
    assert asyncio.run(get_setting_typed(key)) == ""

    asyncio.run(db.set_setting(key, "Общий {count}"))
    asyncio.run(db.set_setting("event_city_enabled", "on"))
    city_key = per_city_key(key, "msk")
    assert city_key
    asyncio.run(db.set_setting(city_key, "Город {count"))
    assert asyncio.run(get_setting_typed_for_city(key, "msk")) == "Общий {count}"
    asyncio.run(db.set_setting(city_key, ""))
    assert asyncio.run(get_setting_typed_for_city(key, "msk")) == "Общий {count}"
