import asyncio
import sqlite3

from config import config
from database import db
from domain.access.assignments import Assignment
from tests.test_miniapp_routes import _hdr
from tests.test_staff_assignments_phase63 import USER, ADMIN, change, roster
from tests.test_miniapp_staff_roles_phase63 import BASE, client63
from tests.test_roles_phase8 import FakeMessage
from tests.test_marketing_role_261001 import _command_passes
from handlers.admin import cmd_preview


def test_preview_is_read_only(client63):
    uid = USER+6
    change(uid, Assignment("content_manager", "spb"))
    asyncio.run(db.set_setting("reg_channel_enabled__city__spb", "on"))
    asyncio.run(db.set_setting("reg_channel_url__city__spb", "https://t.me/futurewave_career"))
    with sqlite3.connect(config.DB_PATH) as conn:
        def counts():
            return [conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                    for table in ("users","reg_drafts","staff_audit","bot_settings","staff_drafts")]
        before = counts()
        result = client63.get(BASE+"/preview?track=full&season=YL27", headers=_hdr(uid))
        assert result.status_code == 200, result.text
        steps = result.json()["steps"]
        assert {"first", "registered","past","approved","denied","again","closed"} <= {s["id"] for s in steps}
        assert [s["id"] for s in steps if s.get("channel")] == ["sent"]
        assert next(s for s in steps if s["id"] == "sent")["channel"]["url"] == "https://t.me/futurewave_career"
        assert steps[0]["edit"] and not steps[0]["edit_media"]
        assert _command_passes("/preview", uid)[0]
        msg = FakeMessage("/preview", user_id=uid)
        asyncio.run(cmd_preview(msg))
        assert msg.answers and "Пробный режим" in msg.answers[0][0]
        assert counts() == before
