"""Порядок ступеней после правок в общем и городском редакторах."""
from database.db import get_setting, settings_snapshot
from domain.cities import PER_CITY_SEP, city_codes, per_city_key
from domain.settings.schema import _parse_setting
from domain.settings.validation import AMB_THRESHOLD_KEYS, active_threshold_error


COUNT_KEY = "amb_tiers_count"
LADDER_KEYS = (COUNT_KEY, *AMB_THRESHOLD_KEYS)


def _active(raw: dict[str, str | None]) -> tuple[int, ...]:
    count = _parse_setting(COUNT_KEY, raw[COUNT_KEY])
    return tuple(_parse_setting(key, raw[key]) for key in AMB_THRESHOLD_KEYS[:count])


async def proposed_tier_errors(changes: dict[str, str | None]) -> dict[str, str]:
    """Проекция нормализованных правок, включая удаление строки (None)."""
    writes = {key: value for key, value in changes.items() if key.partition(PER_CITY_SEP)[0] in LADDER_KEYS}
    if not writes:
        return {}

    errors = {}
    async with settings_snapshot():
        common = {key: await get_setting(key) for key in LADDER_KEYS}
        after = {key: writes.get(key, raw) for key, raw in common.items()}
        cities_on = changes.get("event_city_enabled", await get_setting("event_city_enabled")) == "on"
        scopes = [None]
        if cities_on:
            scopes.extend(city_codes())
        for city in scopes:
            before, proposed = common.copy(), after.copy()
            contributors = {key: key for key in common if key in writes}
            if city:
                for base in LADDER_KEYS:
                    local = per_city_key(base, city)
                    stored = await get_setting(local)
                    before[base] = stored or common[base]
                    override = writes.get(local, stored)
                    proposed[base] = override or after[base]
                    if local in writes:
                        contributors[base] = local
                    elif override:
                        contributors.pop(base, None)
            active = _active(proposed)
            if active == _active(before):
                continue
            error = active_threshold_error(active)
            if error:
                # Код города проверен реестром, его можно показать и в HTML бота.
                for base in (COUNT_KEY, *AMB_THRESHOLD_KEYS[:len(active)]):
                    if base in contributors:
                        errors.setdefault(contributors[base], f"{city}: {error}" if city else error)
    return errors
