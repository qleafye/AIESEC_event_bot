"""Шаблоны хаба и literal: порча на чтении падает на завод, город — на общий текст."""
import asyncio

from domain.settings.schema import SETTINGS_SCHEMA, get_setting_typed
from domain.settings.template_guard import after_translation, substitution_fault


def test_format_spec_and_literal_rules():
    invites = "miniapp_hub_referral_invites_text"
    assert substitution_fault(invites, "Счёт {count:02d}") is False
    assert substitution_fault(invites, "Счёт {count:012d}") is False
    assert substitution_fault(invites, "Счёт {count!s}") is False
    assert substitution_fault(invites, "Счёт {count!r}") is False
    assert substitution_fault(invites, "Счёт {count!a}") is False
    assert "Счёт {count:012d}".format(count=7) == "Счёт 000000000007"
    assert substitution_fault(invites, "Приглашено: {count}") is False
    assert substitution_fault(invites, "без подстановок") is False
    assert substitution_fault(invites, "") is False
    assert substitution_fault(invites, "{count") is True
    assert substitution_fault(invites, "{nope}") is True
    assert substitution_fault(invites, "{count.__class__}") is True
    assert substitution_fault(invites, "{count!z}") is True
    assert substitution_fault(invites, "{count:{w}d}") is True
    assert substitution_fault(invites, "{count:0129d}") is True
    assert substitution_fault(invites, "Счёт {count:²d}") is True
    assert substitution_fault(invites, "{count:１２８d}") is False
    assert substitution_fault(invites, "{count:１２９d}") is True
    assert substitution_fault(invites, "{count:.２５６f}") is False
    assert substitution_fault(invites, "{count:.２５７f}") is True
    assert substitution_fault(invites, "{count:١٢٩d}") is True
    assert after_translation(invites, "Счёт {count}", "Счёт {count:²d}") == "Счёт {count}"
    assert substitution_fault("miniapp_profile_submitted_text", "Отправлена {date:02d}") is True

    tasks = "miniapp_hub_tasks_fact_text"
    assert substitution_fault(tasks, "{totla}") is True
    assert substitution_fault(tasks, "Выполнено {done}/{total}") is False
    assert substitution_fault(tasks, "Готово {done:02d}/{total:02d}") is False
    assert "Готово {done:02d}/{total:02d}".format(done=0, total=0) == "Готово 00/00"
    assert substitution_fault("miniapp_hub_pending_body_text", "за {days:02d} дн.") is True
    assert substitution_fault("miniapp_hub_sections_eyebrow", "{totla}") is False

    progress = "reg_form_progress_text"
    assert substitution_fault(progress, "Шаг {step} из {total}") is False
    assert substitution_fault(progress, "Номер {step}/{total} и {step}/{total}") is False
    assert substitution_fault(progress, "Шаг {step:02d}") is True
    assert substitution_fault(progress, "Шаг {step:}") is True
    assert substitution_fault(progress, "Шаг {{step}} из {total}") is True
    assert substitution_fault("event_name", "{count:02d}") is False
    assert after_translation(progress, "Шаг {step} из {total}", "Step {step") == "Шаг {step} из {total}"
    assert after_translation("onsite_wrong_city_text", "Город {city}", "City {city}") == "City {city}"


def test_literal_keeps_human_braces():
    key = "recall_generic_prompt_text"
    note = "{label}: {display} {не плейсхолдер}"
    assert substitution_fault(key, note) is False
    assert substitution_fault(key, "{label}: {display} {human words}") is False
    assert note.replace("{label}", "Университет").replace("{display}", "МГУ").endswith(
        "МГУ {не плейсхолдер}"
    )
    assert substitution_fault(key, "{label}: {counts}") is True
    assert substitution_fault(key, "{step") is True
    assert substitution_fault("reg_form_progress_text", "Step { step }") is True
    assert substitution_fault("reg_form_progress_text", "Step { human words }") is False


def test_keyed_translation_drops_unknown_name():
    from handlers.i18n.reg_i18n import tr_fmt_keyed
    from services.i18n.i18n import src_hash

    source = "Заявка уже не в {city}."
    broken = tr_fmt_keyed(
        "regional_noshow_wrong_city_text", source, "en",
        {src_hash(source): "English {typo}"}, city="Москва",
    )
    assert broken == "Заявка уже не в Москва."
    kept = tr_fmt_keyed(
        "regional_noshow_wrong_city_text", source, "en",
        {src_hash(source): "English {city}"}, city="Москва",
    )
    assert kept == "English Москва"


def test_corrupt_global_raw_falls_back_to_factory(tmp_path, monkeypatch):
    from config import config
    from database import db
    from domain.cities import get_setting_typed_for_city, per_city_key
    from tests._dbtpl import fast_init_db

    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "guard.db"))
    fast_init_db()
    key = "miniapp_hub_referral_invites_text"
    factory = SETTINGS_SCHEMA[key]["default"]
    asyncio.run(db.set_setting(key, "Счёт {count"))
    assert asyncio.run(get_setting_typed(key)) == factory
    asyncio.run(db.set_setting(key, "Счёт {count:012d}"))
    assert asyncio.run(get_setting_typed(key)) == "Счёт {count:012d}"
    asyncio.run(db.set_setting(key, ""))
    assert asyncio.run(get_setting_typed(key)) == ""

    tasks = "miniapp_hub_tasks_fact_text"
    asyncio.run(db.set_setting(tasks, "{totla}"))
    assert asyncio.run(get_setting_typed(tasks)) == SETTINGS_SCHEMA[tasks]["default"]
    asyncio.run(db.set_setting(tasks, "Готово {done:02d}/{total:02d}"))
    assert asyncio.run(get_setting_typed(tasks)) == "Готово {done:02d}/{total:02d}"

    asyncio.run(db.set_setting(key, "Общий {count}"))
    asyncio.run(db.set_setting("event_city_enabled", "on"))
    city_key = per_city_key(key, "msk")
    assert city_key
    asyncio.run(db.set_setting(city_key, "Город {count"))
    assert asyncio.run(get_setting_typed_for_city(key, "msk")) == "Общий {count}"
    asyncio.run(db.set_setting(city_key, ""))
    assert asyncio.run(get_setting_typed_for_city(key, "msk")) == "Общий {count}"
