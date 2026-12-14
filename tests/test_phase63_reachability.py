import asyncio

from database import db
from handlers.access.admin_caps import ANY_CAPABILITY, required_capability
from services.access.workspace import tasks
from shared.staff_access import ROLES, ALL_CAPABILITIES
from tests.test_staff_assignments_phase63 import roster


def test_examples_match_each_profile(roster):
    async def verify():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("payment_enabled", "on")
        profiles = [set(meta["default_caps"]) for meta in ROLES.values()]
        for caps in [*profiles, set(ALL_CAPABILITIES), {"checkin", "stats"}, {"program"}, set()]:
            live = await tasks(caps, "spb")
            sample = await tasks(caps, "spb", example=True)
            def routes(rows):
                return [(r["group"], r["path"], r["callback"]) for r in rows]
            assert routes(live) == routes(sample)
            for row in live:
                needed = required_capability(callback_data=row["callback"])
                if needed == ANY_CAPABILITY:
                    continue
                assert caps.intersection(needed if isinstance(needed, tuple) else [needed]), row
    asyncio.run(verify())
