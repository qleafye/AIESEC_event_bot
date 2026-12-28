"""Run with python -m tools.spb_registration_funnel inside the YouLead bot."""
import json
import os
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import config
from services.product_analytics import actor_alias
from services.registration.reg_flow_emit import ACTIVITY_STEPS


def summarize(rows, excluded, now):
    """First confirmed send per person and question. Match results to that attempt."""
    first = {}
    events = defaultdict(list)
    for actor, flow, step, entry, outcome, stamp in rows:
        at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if not flow or not actor or actor in excluded or at > now:
            continue
        events[actor, flow].append((at, step, entry, outcome))
        if step in ACTIVITY_STEPS and (entry, outcome) == ("render", "rendered"):
            key = actor, step
            if key not in first or at < first[key][0]:
                first[key] = (at, flow)

    report = {name: dict(sent=0, saved=0, invalid=0, repeat=0, mature=0,
                         completed_7d=0, saved_7d=0) for name in ACTIVITY_STEPS}
    for (actor, step), (start, flow) in first.items():
        stats = report[step]
        stats["sent"] += 1
        end = start + timedelta(days=7)
        relevant = [(code, entry, outcome)
                    for at, code, entry, outcome in events[actor, flow] if start <= at <= end]
        saved = (step, "accepted_step", "stepped") in relevant
        stats["saved"] += saved
        stats["invalid"] += (step, "server_result", "denied") in relevant
        stats["repeat"] += relevant.count((step, "render", "rendered")) > 1
        if end <= now:
            stats["mature"] += 1
            stats["saved_7d"] += saved
            stats["completed_7d"] += any(outcome == "succeeded" for _, _, outcome in relevant)
    return report


def main():
    key = os.environ["PRODUCT_ANALYTICS_HMAC_KEY"].encode()
    conn = sqlite3.connect(Path(config.DB_PATH).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        conn.execute("BEGIN")
        staff = set(config.ADMIN_IDS) | {r[0] for r in conn.execute("SELECT telegram_id FROM staff")}
        excluded = {actor_alias("telegram", str(uid), key=key) for uid in staff}
        rows = conn.execute("""
            SELECT actor_alias,flow_id,step,entry_type,outcome,occurred_at
            FROM interaction_events
            WHERE city='spb' AND season='YouLead 2027' AND goal='registration'
              AND role_code='participant' AND (channel='telegram' OR outcome='succeeded')
              AND (step LIKE 'activity_%' OR outcome='succeeded')
        """)
        print(json.dumps(summarize(rows, excluded, datetime.now(timezone.utc)), indent=2))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
