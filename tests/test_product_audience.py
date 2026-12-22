"""Формулы аудитории 66-METRICS на пяти людях и крайних случаях."""
from __future__ import annotations

import sqlite3
from datetime import date

from dashboard.product_audience import audience
from dashboard.product_scope import make_scope
from tests.test_product_scope import insert, memory

AS_OF = date(2026, 1, 10)
PERIOD = dict(
    viewer_cities=("spb",),
    requested_city="spb",
    role="participant",
    season="Форум'26",
    period_start=date(2026, 1, 1),
    period_end=AS_OF,
    as_of=AS_OF,
)


def people(conn):
    # A чат 1 января. B открытие без действия. C два полезных визита 1 и 5.
    # D два действия в одном визите 2 января. E 9 января, когорта ещё не зрелая.
    rows = [
        ("A", "telegram", "command", "stepped", None, "2026-01-01T07:00:00Z", None, None),
        ("B", "miniapp", "app_open", "opened", None, "2026-01-01T08:00:00Z", "sb", "shell"),
        ("Cchat", "telegram", "text_menu", "stepped", None, "2026-01-01T06:00:00Z", None, None),
        ("Copen1", "miniapp", "app_open", "opened", None, "2026-01-01T09:00:00Z", "sc1", "program"),
        ("Cuse1", "miniapp", "accepted_step", "succeeded", "program_open", "2026-01-01T09:05:00Z", "sc1", "program"),
        ("Copen5", "miniapp", "app_open", "opened", None, "2026-01-05T09:00:00Z", "sc5", "program"),
        ("Cuse5", "miniapp", "server_result", "succeeded", "program_open", "2026-01-05T09:10:00Z", "sc5", "program"),
        ("Dopen", "miniapp", "app_open", "opened", None, "2026-01-02T09:00:00Z", "sd", "shop"),
        ("D1", "miniapp", "accepted_step", "succeeded", "shop", "2026-01-02T09:05:00Z", "sd", "shop"),
        ("D2", "miniapp", "accepted_step", "stepped", "shop", "2026-01-02T09:06:00Z", "sd", "shop"),
        ("Echat", "telegram", "button", "stepped", None, "2026-01-09T09:00:00Z", None, None),
        ("Eopen", "miniapp", "app_open", "opened", None, "2026-01-09T10:00:00Z", "se", "form"),
        ("Euse", "miniapp", "accepted_step", "succeeded", "registration", "2026-01-09T10:05:00Z", "se", "form"),
    ]
    aliases = {
        "A": "1" * 64,
        "Cchat": "3" * 64,
        "Copen1": "3" * 64,
        "Cuse1": "3" * 64,
        "Copen5": "3" * 64,
        "Cuse5": "3" * 64,
        "B": "2" * 64,
        "Dopen": "4" * 64,
        "D1": "4" * 64,
        "D2": "4" * 64,
        "Echat": "5" * 64,
        "Eopen": "5" * 64,
        "Euse": "5" * 64,
    }
    for index, (name, channel, entry, outcome, goal, at, session, screen) in enumerate(rows, start=1):
        insert(
            conn,
            event_id=f"Evtperson{index:02d}",
            actor_alias=aliases[name],
            channel=channel,
            entry_type=entry,
            outcome=outcome,
            goal=goal,
            occurred_at=at,
            received_at=at,
            session_id=session,
            screen=screen,
            flow_id="flow" if outcome == "succeeded" else None,
        )


def noise(conn):
    insert(
        conn, event_id="Evtvk000001", actor_alias="6" * 64, channel="vk",
        entry_type="accepted_step", outcome="succeeded", goal="registration",
        occurred_at="2026-01-03T08:00:00Z", received_at="2026-01-03T08:00:00Z",
        city="spb",
    )
    insert(
        conn, event_id="Evtcookie01", actor_alias="7" * 64, channel="miniapp",
        entry_type="cookie", outcome="opened", occurred_at="2026-01-03T08:00:00Z",
        received_at="2026-01-03T08:00:00Z", screen="shell",
    )
    insert(
        conn, event_id="Evtshown001", actor_alias="8" * 64, channel="telegram",
        entry_type="button_shown", outcome="rendered", occurred_at="2026-01-02T08:00:00Z",
        received_at="2026-01-02T08:00:00Z",
    )
    insert(
        conn, event_id="Evtmemb0001", actor_alias="8" * 64, channel="telegram",
        entry_type="membership", outcome="stepped", occurred_at="2026-01-02T08:01:00Z",
        received_at="2026-01-02T08:01:00Z",
    )
    insert(
        conn, event_id="Evtdeliv001", actor_alias="9" * 64, channel="telegram",
        entry_type="message_delivery", outcome="stepped", occurred_at="2026-01-02T08:00:00Z",
        received_at="2026-01-02T08:00:00Z",
    )
    insert(
        conn, event_id="Evthide0001", actor_alias="9" * 64, channel="miniapp",
        entry_type="hidden_screen", outcome="rendered", occurred_at="2026-01-02T08:00:00Z",
        received_at="2026-01-02T08:00:00Z", screen="hub",
    )
    insert(
        conn, event_id="Evtrep00001", actor_alias="1" * 64, channel="telegram",
        entry_type="request_repeat", outcome="already_processed",
        occurred_at="2026-01-01T07:05:00Z", received_at="2026-01-01T07:05:00Z",
    )
    insert(
        conn, event_id="Evtbtn00001", actor_alias="2" * 64, channel="miniapp",
        entry_type="button", outcome="stepped", occurred_at="2026-01-01T08:10:00Z",
        received_at="2026-01-01T08:10:00Z", session_id="sb", screen="shell", button="nav_hub",
    )
    insert(
        conn, event_id="Evtrender01", actor_alias="2" * 64, channel="miniapp",
        entry_type="render", outcome="rendered", occurred_at="2026-01-01T08:01:00Z",
        received_at="2026-01-01T08:01:00Z", session_id="sb", screen="shell",
    )
    insert(
        conn, event_id="Evtstaff001", actor_alias="4" * 64, channel="miniapp",
        entry_type="server_result", outcome="succeeded", goal="checkin",
        occurred_at="2026-01-02T11:00:00Z", received_at="2026-01-02T11:00:00Z",
        session_id="sd", screen="checkin", flow_id="staff",
    )
    insert(
        conn, event_id="Evtreward01", actor_alias="5" * 64, channel="miniapp",
        entry_type="server_result", outcome="succeeded", goal="reward",
        occurred_at="2026-01-09T12:00:00Z", received_at="2026-01-09T12:00:00Z",
        session_id="se", screen="shop", flow_id="staff",
    )
    insert(
        conn, event_id="Evtmsknoise", actor_alias="a" * 64, channel="telegram",
        entry_type="command", outcome="stepped", occurred_at="2026-01-04T08:00:00Z",
        received_at="2026-01-04T08:00:00Z", city="msk",
    )


def test_sample_five_people_and_noise_do_not_change_base():
    conn = memory()
    people(conn)
    noise(conn)
    before = conn.execute("SELECT COUNT(*) FROM interaction_events").fetchone()[0]
    conn.execute("PRAGMA query_only=ON")
    report = audience(conn, make_scope(**PERIOD))
    again = audience(conn, make_scope(**PERIOD))
    assert report.base == 5
    assert (report.reach.num, report.reach.den) == (4, 5)
    assert (report.action_of_base.num, report.action_of_base.den) == (3, 5)
    assert (report.action_of_openers.num, report.action_of_openers.den) == (3, 4)
    assert (report.chat_only, report.app_only, report.both) == (1, 2, 2)
    assert report.chat_only + report.app_only + report.both == report.base
    assert report.open_without_action == 1
    assert (report.returns.num, report.returns.den) == (1, 2)
    assert report.return_immature == 1
    assert (report.active_1, report.active_7, report.active_30) == (0, 2, 3)
    assert report.window_1 == (AS_OF, AS_OF)
    assert report.window_7[0] == date(2026, 1, 4)
    assert report.window_30[0] == date(2025, 12, 12)
    assert report.repeat_opens == 1
    assert report.repeat_open_people == 1
    assert report.goal_people == 3
    assert report.new_opens == 5
    assert report.lost_opens == 0
    assert report.complete is True
    assert report.empty is False
    assert report.method_version == "pa66.1"
    assert again == report
    assert conn.execute("SELECT COUNT(*) FROM interaction_events").fetchone()[0] == before
    dumped = repr(report)
    for alias in ("1" * 64, "2" * 64, "3" * 64, "6" * 64):
        assert alias not in dumped
    assert "sess" not in dumped
    channels = {item.channel: item for item in report.channels}
    assert channels["vk"].people == 1 and channels["vk"].in_base is False
    assert channels["cookie"].people == 1 and channels["cookie"].in_base is False
    assert channels["telegram"].people == 3 and channels["telegram"].in_base is True
    assert channels["miniapp"].people == 4
    sections = {item.screen: item for item in report.sections}
    assert sections["shell"].visitors == 1
    assert sections["shell"].acted == 0
    assert sections["program"].acted == 1
    assert sections["program"].reached == 1
    assert sections["shop"].acted == 1
    jan10 = report.trend[-1]
    assert jan10.day == AS_OF
    assert jan10.active == 0
    assert jan10.sliding_7 == 2
    assert len(report.trend) == 10
    assert report.visits >= 4
    assert report.visit_people == 4


def test_empty_database_has_no_ratio():
    conn = memory()
    report = audience(conn, make_scope(**PERIOD))
    assert report.empty is True
    assert report.base == 0
    assert report.reach.den is None
    assert report.action_of_base.den is None
    assert report.returns.den is None
    assert report.trend[0].active == 0


def test_midnight_visit_lost_open_and_prior_open():
    conn = memory()
    # Открытие 1 января 23:30 МСК, действие уже 2 января — человек в охвате 2-го дня.
    insert(
        conn, event_id="Evtmidopen1", actor_alias="b" * 64, channel="miniapp",
        entry_type="app_open", outcome="opened", screen="program",
        occurred_at="2026-01-01T20:30:00Z", received_at="2026-01-01T20:30:00Z",
        session_id="night",
    )
    insert(
        conn, event_id="Evtmiduse01", actor_alias="b" * 64, channel="miniapp",
        entry_type="accepted_step", outcome="succeeded", goal="program_open",
        screen="program", occurred_at="2026-01-01T21:10:00Z",
        received_at="2026-01-01T21:10:00Z", session_id="night", flow_id="night",
    )
    # Действие без открытия — пробел, не U.
    insert(
        conn, event_id="Evtlost0001", actor_alias="c" * 64, channel="miniapp",
        entry_type="accepted_step", outcome="succeeded", goal="shop",
        screen="shop", occurred_at="2026-01-02T10:00:00Z",
        received_at="2026-01-02T10:00:00Z", session_id="lost", flow_id="lost",
    )
    report = audience(
        conn,
        make_scope(
            **{
                **PERIOD,
                "period_start": date(2026, 1, 2),
                "period_end": date(2026, 1, 2),
                "as_of": date(2026, 1, 2),
            }
        ),
    )
    assert report.base == 1
    assert report.reach.num == 1
    assert report.action_of_base.num == 1
    assert report.lost_opens == 1
    assert report.new_opens == 0
    assert report.visits == 1
    assert report.visit_people == 1
    assert report.active_1 == 1


def test_probe_dedupes_open_counts_started_and_keeps_foreign_loss():
    conn = memory()
    people(conn)
    noise(conn)
    insert(
        conn, event_id="EvtdupE0001", actor_alias="5" * 64, channel="miniapp",
        entry_type="app_open", outcome="opened", screen="form",
        occurred_at="2026-01-09T10:01:00Z", received_at="2026-01-09T10:01:00Z",
        session_id="se",
    )
    insert(
        conn, event_id="EvtstartB01", actor_alias="2" * 64, channel="miniapp",
        entry_type="accepted_step", outcome="started", goal="registration",
        screen="form", occurred_at="2026-01-01T08:02:00Z",
        received_at="2026-01-01T08:02:00Z", session_id="sb", step="name", button="go",
        flow_id="form-b",
    )
    insert(
        conn, event_id="EvtlostF001", actor_alias="f" * 64, channel="miniapp",
        entry_type="accepted_step", outcome="started", goal="registration",
        screen="form", occurred_at="2026-01-09T11:00:00Z",
        received_at="2026-01-09T11:00:00Z", session_id="E9",
    )
    insert(
        conn, event_id="Evtnosess01", actor_alias="e" * 64, channel="miniapp",
        entry_type="app_open", outcome="opened", screen="shell",
        occurred_at="2026-01-03T08:00:00Z", received_at="2026-01-03T08:00:00Z",
        session_id=None,
    )
    insert(
        conn, event_id="Evttgsec001", actor_alias="1" * 64, channel="telegram",
        entry_type="render", outcome="rendered", screen="tg_only",
        occurred_at="2026-01-03T08:00:00Z", received_at="2026-01-03T08:00:00Z",
    )
    report = audience(conn, make_scope(**PERIOD))
    assert report.base == 5
    assert report.new_opens == 5
    assert report.reach.num == 4
    assert report.action_of_base.num == 4
    assert report.lost_opens == 1
    assert report.repeat_opens == 1
    assert "tg_only" not in {item.screen for item in report.sections}


def test_lost_open_survives_another_good_visit_and_staff_is_neither():
    conn = memory()
    people(conn)
    insert(
        conn, event_id="EvtlostC001", actor_alias="3" * 64, channel="miniapp",
        entry_type="accepted_step", outcome="succeeded", goal="shop",
        screen="shop", occurred_at="2026-01-06T10:00:00Z",
        received_at="2026-01-06T10:00:00Z", session_id="missing", flow_id="x",
    )
    insert(
        conn, event_id="Evtstaffonly", actor_alias="s" * 64, channel="miniapp",
        entry_type="app_open", outcome="opened", screen="checkin",
        occurred_at="2026-01-04T10:00:00Z", received_at="2026-01-04T10:00:00Z",
        session_id="staff",
    )
    insert(
        conn, event_id="Evtcheckin1", actor_alias="s" * 64, channel="miniapp",
        entry_type="server_result", outcome="succeeded", goal="checkin",
        screen="checkin", occurred_at="2026-01-04T10:05:00Z",
        received_at="2026-01-04T10:05:00Z", session_id="staff", flow_id="staff",
    )
    report = audience(conn, make_scope(**PERIOD))
    assert report.lost_opens == 1
    assert report.action_of_base.num == 3
    assert report.base == 6


def test_metrics_use_period_end_and_keep_earlier_useful():
    conn = memory()
    insert(
        conn, event_id="Evtearlyop", actor_alias="u" * 64, channel="miniapp",
        entry_type="app_open", outcome="opened", screen="program",
        occurred_at="2025-12-15T09:00:00Z", received_at="2025-12-15T09:00:00Z",
        session_id="old",
    )
    insert(
        conn, event_id="Evtearlyus", actor_alias="u" * 64, channel="miniapp",
        entry_type="accepted_step", outcome="succeeded", goal="program_open",
        screen="program", occurred_at="2025-12-15T09:05:00Z",
        received_at="2025-12-15T09:05:00Z", session_id="old", flow_id="old",
    )
    insert(
        conn, event_id="Evtslideop1", actor_alias="v" * 64, channel="miniapp",
        entry_type="app_open", outcome="opened", screen="program",
        occurred_at="2026-01-03T09:00:00Z", received_at="2026-01-03T09:00:00Z",
        session_id="slide",
    )
    insert(
        conn, event_id="Evtslideus1", actor_alias="v" * 64, channel="miniapp",
        entry_type="accepted_step", outcome="succeeded", goal="program_open",
        screen="program", occurred_at="2026-01-03T09:05:00Z",
        received_at="2026-01-03T09:05:00Z", session_id="slide", flow_id="slide",
    )
    insert(
        conn, event_id="Evtendopen1", actor_alias="w" * 64, channel="miniapp",
        entry_type="app_open", outcome="opened", screen="form",
        occurred_at="2026-01-08T09:00:00Z", received_at="2026-01-08T09:00:00Z",
        session_id="end",
    )
    insert(
        conn, event_id="Evtenduse01", actor_alias="w" * 64, channel="miniapp",
        entry_type="accepted_step", outcome="succeeded", goal="registration",
        screen="form", occurred_at="2026-01-08T09:05:00Z",
        received_at="2026-01-08T09:05:00Z", session_id="end", flow_id="end",
    )
    report = audience(
        conn,
        make_scope(
            **{
                **PERIOD,
                "period_start": date(2026, 1, 8),
                "period_end": date(2026, 1, 8),
                "as_of": date(2026, 1, 20),
            }
        ),
    )
    assert report.window_1 == (date(2026, 1, 8), date(2026, 1, 8))
    assert report.window_30[0] == date(2025, 12, 10)
    assert report.active_1 == 1
    assert report.active_30 == 3
    assert report.trend[0].day == date(2026, 1, 8)
    assert report.trend[0].sliding_7 == 2
    assert report.return_immature == 1
    assert report.returns.den is None
    assert report.base == 1


def test_future_and_other_person_open_do_not_link():
    conn = memory()
    insert(
        conn, event_id="Evtfutuse01", actor_alias="p" * 64, channel="miniapp",
        entry_type="accepted_step", outcome="succeeded", goal="shop",
        screen="shop", occurred_at="2026-01-02T09:00:00Z",
        received_at="2026-01-02T09:00:00Z", session_id="later", flow_id="later",
    )
    insert(
        conn, event_id="Evtfutopen1", actor_alias="p" * 64, channel="miniapp",
        entry_type="app_open", outcome="opened", screen="shop",
        occurred_at="2026-01-02T10:00:00Z", received_at="2026-01-02T10:00:00Z",
        session_id="later",
    )
    insert(
        conn, event_id="Evtotherop1", actor_alias="q" * 64, channel="miniapp",
        entry_type="app_open", outcome="opened", screen="shop",
        occurred_at="2026-01-02T08:00:00Z", received_at="2026-01-02T08:00:00Z",
        session_id="shared",
    )
    insert(
        conn, event_id="Evtotherus1", actor_alias="r" * 64, channel="miniapp",
        entry_type="accepted_step", outcome="succeeded", goal="shop",
        screen="shop", occurred_at="2026-01-02T08:30:00Z",
        received_at="2026-01-02T08:30:00Z", session_id="shared", flow_id="shared",
    )
    report = audience(
        conn,
        make_scope(**{**PERIOD, "period_start": date(2026, 1, 2), "period_end": date(2026, 1, 2), "as_of": date(2026, 1, 2)}),
    )
    assert report.action_of_base.num == 0
    assert report.lost_opens == 2
    assert report.new_opens == 2
    assert report.base == 2


def test_missing_store_is_not_an_empty_ratio():
    conn = sqlite3.connect(":memory:")
    report = audience(conn, make_scope(**PERIOD))
    assert report.empty is True
    assert "missing_tables" in report.gaps
    assert report.complete is False
    assert report.reach.den is None


def _useful_pair(conn, alias, day, session, *, back=None):
    stamp = f"2026-01-{day:02d}T09:00:00Z"
    insert(
        conn, event_id=f"Evt{session}open", actor_alias=alias, channel="miniapp",
        entry_type="app_open", outcome="opened", screen="program",
        occurred_at=stamp, received_at=stamp, session_id=session,
    )
    use = f"2026-01-{day:02d}T09:05:00Z"
    insert(
        conn, event_id=f"Evt{session}use", actor_alias=alias, channel="miniapp",
        entry_type="accepted_step", outcome="succeeded", goal="program_open",
        screen="program", occurred_at=use, received_at=use, session_id=session, flow_id=session,
    )
    if back is None:
        return
    back_open = f"2026-01-{back:02d}T09:00:00Z"
    insert(
        conn, event_id=f"Evt{session}bopen", actor_alias=alias, channel="miniapp",
        entry_type="app_open", outcome="opened", screen="program",
        occurred_at=back_open, received_at=back_open, session_id=session + "b",
    )
    back_use = f"2026-01-{back:02d}T09:05:00Z"
    insert(
        conn, event_id=f"Evt{session}buse", actor_alias=alias, channel="miniapp",
        entry_type="accepted_step", outcome="succeeded", goal="program_open",
        screen="program", occurred_at=back_use, received_at=back_use,
        session_id=session + "b", flow_id=session + "b",
    )


def _return_scope():
    return make_scope(
        **{
            **PERIOD,
            "period_end": date(2026, 1, 20),
            "as_of": date(2026, 1, 20),
        }
    )


def _cohort(conn):
    # Грязный якорь 1 января: follow-up 2–8. Чистый якорь 10 января, возврат 12-го: follow-up 11–17.
    _useful_pair(conn, "d" * 64, 1, "dirty")
    _useful_pair(conn, "c" * 64, 10, "clean", back=12)


def test_return_denominator_skips_only_a_contaminated_follow_up():
    # Простой бота в чужом окне не режет Mini App. Дыра 3 января попадает только в грязную семёрку.
    reasons = (
        ("disabled", "2026-01-03T00:00:00Z", "2026-01-03T01:00:00Z"),
        ("overflow", "2026-01-03T00:00:00Z", "2026-01-03T01:00:00Z"),
        ("write_failure", "2026-01-03T00:00:00Z", "2026-01-03T01:00:00Z"),
    )
    for reason, started, ended in reasons:
        conn = memory()
        _cohort(conn)
        conn.execute(
            "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
            "VALUES ('miniapp', ?, ?, ?, 2)",
            (reason, started, ended),
        )
        conn.execute(
            "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
            "VALUES ('bot', 'overflow', '2026-01-12T00:00:00Z', '2026-01-12T01:00:00Z', 9)"
        )
        report = audience(conn, _return_scope())
        assert (report.returns.num, report.returns.den) == (1, 1), reason
        assert report.return_immature == 0

    outside = memory()
    _cohort(outside)
    outside.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('miniapp', 'overflow', '2026-01-18T00:00:00Z', '2026-01-18T01:00:00Z', 1)"
    )
    kept = audience(outside, _return_scope())
    assert (kept.returns.num, kept.returns.den) == (1, 2)
    assert kept.return_immature == 0


def test_return_denominator_skips_truncated_and_missing_miniapp_source():
    purged = memory()
    _cohort(purged)
    purged.execute(
        "UPDATE analytics_observation SET purged_before = '2026-01-08T21:00:00Z' WHERE id = 1"
    )
    report = audience(purged, _return_scope())
    assert (report.returns.num, report.returns.den) == (1, 1)
    assert report.return_immature == 0

    late = memory()
    _cohort(late)
    late.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('bot', 'enabled', '2025-12-01T00:00:00Z', NULL, 0)"
    )
    late.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('miniapp', 'enabled', '2026-01-09T21:00:00Z', NULL, 0)"
    )
    sourced = audience(late, _return_scope())
    assert "sources" in sourced.gaps
    assert (sourced.returns.num, sourced.returns.den) == (1, 1)
    assert sourced.return_immature == 0
