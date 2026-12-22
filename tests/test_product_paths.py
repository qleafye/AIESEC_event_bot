"""Пути и воронка: контрольная выборка 66-METRICS и крайние маршруты."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from dashboard.product_paths import funnel
from dashboard.product_scope import make_scope
from tests.test_product_scope import insert, memory

AS_OF = date(2026, 1, 10)


def scope(**kwargs):
    base = dict(
        viewer_cities=("spb",),
        requested_city="spb",
        role="participant",
        season="Форум'26",
        period_start=date(2026, 1, 1),
        period_end=AS_OF,
        as_of=AS_OF,
    )
    base.update(kwargs)
    return make_scope(**base)


def _add(conn, event_id, alias, at, **kwargs):
    insert(
        conn,
        event_id=event_id,
        actor_alias=alias,
        occurred_at=at,
        received_at=at,
        **kwargs,
    )


def registration_sample(conn):
    # A чат до успеха. B старт в чате, успех в Mini App и повтор доставки.
    # C отмена. D только старт — окно истекло. E старт в день среза.
    people = {
        "A": "a" * 64,
        "B": "b" * 64,
        "C": "c" * 64,
        "D": "d" * 64,
        "E": "e" * 64,
    }
    _add(conn, "Evta0000001", people["A"], "2026-01-01T07:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="registration", outcome="started", flow_id="fa", screen="registration")
    _add(conn, "Evta0000002", people["A"], "2026-01-01T07:10:00Z",
         channel="telegram", entry_type="accepted_step", step="confirm",
         goal="registration", outcome="stepped", flow_id="fa", screen="registration")
    _add(conn, "Evta0000003", people["A"], "2026-01-01T07:20:00Z",
         channel="telegram", entry_type="server_result", step="submit",
         goal="registration", outcome="succeeded", flow_id="fa", screen="registration")
    _add(conn, "Evtb0000001", people["B"], "2026-01-02T07:00:00Z",
         channel="telegram", entry_type="command", step="start",
         goal="registration", outcome="started", flow_id="fb", screen="registration")
    _add(conn, "Evtb0000002", people["B"], "2026-01-02T08:00:00Z",
         channel="miniapp", entry_type="accepted_step", step="confirm",
         goal="registration", outcome="stepped", flow_id="fb", screen="form", session_id="sb")
    _add(conn, "Evtb0000003", people["B"], "2026-01-02T08:05:00Z",
         channel="miniapp", entry_type="server_result", step="submit",
         goal="registration", outcome="succeeded", flow_id="fb", screen="form", session_id="sb")
    _add(conn, "Evtb0000004", people["B"], "2026-01-02T08:05:00Z",
         channel="miniapp", entry_type="request_repeat", step="submit",
         goal="registration", outcome="already_processed", flow_id="fb", session_id="sb")
    _add(conn, "Evtc0000001", people["C"], "2026-01-01T09:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="registration", outcome="started", flow_id="fc")
    _add(conn, "Evtc0000002", people["C"], "2026-01-01T09:05:00Z",
         channel="telegram", entry_type="button", button="back", step="cancel",
         goal="registration", outcome="cancelled", flow_id="fc")
    _add(conn, "Evtd0000001", people["D"], "2026-01-01T10:00:00Z",
         channel="miniapp", entry_type="accepted_step", step="start",
         goal="registration", outcome="started", flow_id="fd", session_id="sd", screen="form")
    _add(conn, "Evte0000001", people["E"], "2026-01-10T10:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="registration", outcome="started", flow_id="fe")
    _add(conn, "Evtorphan01", people["A"], "2026-01-03T10:00:00Z",
         channel="telegram", entry_type="server_result",
         goal="registration", outcome="succeeded", flow_id="orphan")


def test_registration_fixture_is_two_of_four():
    conn = memory()
    registration_sample(conn)
    conn.execute("PRAGMA query_only=ON")
    report = funnel(conn, scope(), "registration")
    again = funnel(conn, scope(), "registration")
    assert report.attempts == 5
    assert report.people == 5
    assert (report.succeeded, report.cancelled, report.expired, report.open) == (2, 1, 1, 1)
    assert (report.conversion_num, report.conversion_den) == (2, 4)
    assert report.late == 0
    assert report.unknown == 0
    assert report.orphan_successes == 1
    assert report.method_version == "pa66.1"
    assert report.median_steps == 3
    assert report.median_seconds == 2550
    assert again == report
    dumped = repr(report)
    assert "a" * 64 not in dumped
    assert "flow" not in dumped
    chat = funnel(conn, scope(), "registration", start_channel="telegram")
    assert chat.attempts == 4
    assert chat.succeeded == 2
    assert any(node.channel == "miniapp" and node.action == "confirm" for node in chat.nodes)
    app = funnel(conn, scope(), "registration", start_channel="miniapp")
    assert app.attempts == 1
    assert app.expired == 1


def test_reverse_switch_loop_unknown_and_fold_keep_attempts():
    conn = memory()
    alias = "f" * 64
    _add(conn, "Evtr0000001", alias, "2026-01-04T08:00:00Z",
         channel="miniapp", entry_type="accepted_step", step="start",
         goal="receipt", outcome="started", flow_id="fr", session_id="sr", screen="shop")
    _add(conn, "Evtr0000002", alias, "2026-01-04T08:01:00Z",
         channel="telegram", entry_type="server_result", step="submit",
         goal="receipt", outcome="succeeded", flow_id="fr")
    loop = "g" * 64
    for index, (step, button) in enumerate(
        (("start", "start"), ("confirm", "menu_item"), ("start", "start")), start=1
    ):
        _add(conn, f"Evtl000000{index}", loop, f"2026-01-04T09:00:0{index}Z",
             channel="telegram", entry_type="button", button=button, step=step,
             goal="receipt", outcome="started" if index == 1 else "stepped", flow_id="fl")
    _add(conn, "Evtu0000001", "h" * 64, "2026-01-04T11:00:00Z",
         channel="telegram", entry_type="button", button="start", step="not-a-stage",
         goal="receipt", outcome="started", flow_id="fu")
    tails = ("save", "search", "decision", "export", "open", "program_menu", "fail")
    for index, tail in enumerate(tails):
        who = f"{index:064x}"
        _add(conn, f"Evtp{index:07d}", who, "2026-01-04T12:00:00Z",
             channel="telegram", entry_type="button", button="start", step="start",
             goal="receipt", outcome="started", flow_id=f"p{index}")
        _add(conn, f"Evtq{index:07d}", who, "2026-01-04T12:00:01Z",
             channel="telegram", entry_type="accepted_step", step="confirm",
             goal="receipt", outcome="stepped", flow_id=f"p{index}")
        _add(conn, f"Evtw{index:07d}", who, "2026-01-04T12:00:02Z",
             channel="telegram", entry_type="accepted_step", step=tail,
             goal="receipt", outcome="stepped", flow_id=f"p{index}")
    report = funnel(conn, scope(), "receipt")
    assert any(node.channel == "telegram" and node.action == "submit" for node in report.nodes)
    assert any(node.action == "unknown" for node in report.nodes)
    assert report.loops == 1
    assert report.attempts == 1 + 1 + 1 + 7
    assert sum(route.attempts for route in report.routes) + report.other_attempts == report.attempts
    mid = next(node for node in report.nodes if node.action == "confirm" and node.position == 1)
    incoming = sum(edge.attempts for edge in report.edges if edge.target == mid.key)
    outgoing = sum(edge.attempts for edge in report.edges if edge.source == mid.key)
    assert incoming == outgoing == mid.attempts
    assert report.other_attempts > 0
    assert "not-a-stage" not in repr(report)


def test_same_second_follows_rowid_and_cards_stay_separate():
    conn = memory()
    alias = "i" * 64
    _add(conn, "Evtz-start", alias, "2026-01-05T08:00:00Z",
         role_code="organizer", channel="telegram", entry_type="button", button="application_card",
         step="start", goal="application_decision", outcome="started", flow_id="card-b",
         session_id="visit")
    _add(conn, "Evta-decision", alias, "2026-01-05T08:00:00Z",
         role_code="organizer", channel="telegram", entry_type="button", button="approve",
         step="decision", goal="application_decision", outcome="stepped", flow_id="card-b",
         session_id="visit")
    _add(conn, "Evtsuccess1", alias, "2026-01-05T08:00:01Z",
         role_code="organizer", channel="telegram", entry_type="server_result",
         step="decision", goal="application_decision", outcome="succeeded", flow_id="card-a",
         session_id="visit")
    report = funnel(
        conn,
        scope(role="organizer"),
        "application_decision",
    )
    assert report.attempts == 1
    assert report.orphan_successes == 1
    route = next(item for item in report.routes if item.attempts)
    assert route.actions[0] == "start"
    assert route.actions[1] == "decision"


def test_gap_is_not_a_false_edge_and_missing_store_has_no_denominator():
    conn = memory()
    _add(conn, "Evtg0000001", "j" * 64, "2026-01-02T08:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="shop", outcome="started", flow_id="fg")
    _add(conn, "Evtg0000002", "j" * 64, "2026-01-02T08:01:00Z",
         channel="telegram", entry_type="accepted_step", step="save",
         goal="shop", outcome="unknown", flow_id="fg")
    _add(conn, "Evtg0000003", "j" * 64, "2026-01-02T08:02:00Z",
         channel="telegram", entry_type="server_result", step="submit",
         goal="shop", outcome="succeeded", flow_id="fg")
    report = funnel(conn, scope(), "shop")
    assert report.unknown == 1
    assert report.conversion_den is None or report.unknown == 1
    assert not any(edge.source.endswith("|start") and edge.target.endswith("|submit") for edge in report.edges)
    assert any(node.action == "gap" for node in report.nodes)
    empty = memory(ddl=False)
    blocked = funnel(empty, scope(), "shop")
    assert blocked.conversion_den is None
    assert blocked.attempts == 0
    assert "missing_tables" in blocked.gaps


def test_same_step_success_uses_row_and_drops_immature_window():
    """Три потока: кнопка stepped/submit и успех с тем же шагом. День 10 ещё не досмотрен."""
    conn = memory()
    cases = (
        ("p1", "1" * 64, "2026-01-01T08:00:00Z", "server_result"),
        ("p2", "2" * 64, "2026-01-10T08:00:00Z", "server_result"),
        ("p3", "3" * 64, "2026-01-01T08:00:00Z", "accepted_step"),
    )
    for flow, alias, day, success_entry in cases:
        _add(conn, f"Evt{flow}a", alias, day,
             channel="telegram", entry_type="button", button="submit", step="submit",
             goal="registration", outcome="stepped", flow_id=flow)
        _add(conn, f"Evt{flow}b", alias, day[:11] + "08:01:00Z",
             channel="telegram", entry_type=success_entry, step="submit",
             goal="registration", outcome="succeeded", flow_id=flow)
    report = funnel(conn, scope(), "registration")
    assert report.attempts == 3
    assert report.succeeded == 3
    assert (report.conversion_num, report.conversion_den) == (2, 2)
    assert report.median_steps == 2
    assert report.succeeded_people == 3
    assert report.eligible_people == 2
    assert report.converted_people == 2
    assert report.routes[0].status == "succeeded"


def test_program_and_vk_accepted_step_and_clicked_button_name():
    conn = memory()
    _add(conn, "Evtp0000001", "k" * 64, "2026-01-03T08:00:00Z",
         channel="miniapp", entry_type="button", button="open_program", step="start",
         goal="program_open", outcome="started", flow_id="prog")
    _add(conn, "Evtp0000002", "k" * 64, "2026-01-03T08:01:00Z",
         channel="miniapp", entry_type="accepted_step", step="confirm",
         goal="program_open", outcome="succeeded", flow_id="prog")
    _add(conn, "Evtv0000001", "l" * 64, "2026-01-03T09:00:00Z",
         channel="vk", entry_type="accepted_step", step="decision",
         goal="registration", outcome="started", flow_id="vk1")
    _add(conn, "Evtv0000002", "l" * 64, "2026-01-03T09:01:00Z",
         channel="vk", entry_type="button", button="pay_now", step="submit",
         goal="registration", outcome="stepped", flow_id="vk1")
    _add(conn, "Evtv0000003", "l" * 64, "2026-01-03T09:02:00Z",
         channel="vk", entry_type="accepted_step", step="submit",
         goal="registration", outcome="succeeded", flow_id="vk1")
    program = funnel(conn, scope(), "program_open")
    assert program.succeeded == 1
    assert program.median_steps == 2
    vk = funnel(conn, scope(), "registration", start_channel="vk")
    assert vk.attempts == 1
    assert vk.succeeded == 1
    assert vk.start_channel == "vk"
    assert vk.routes[0].actions[0] == "decision"
    assert "pay_now" in vk.routes[0].actions
    assert vk.routes[0].status == "succeeded"


def test_long_route_keeps_success_and_lookback_start_is_not_a_cohort():
    conn = memory()
    alias = "m" * 64
    _add(conn, "Evtm0000000", alias, "2026-01-01T08:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="shop", outcome="started", flow_id="long")
    for index in range(1, 30):
        _add(conn, f"Evtm{index:07d}", alias, f"2026-01-01T08:00:{index:02d}Z",
             channel="telegram", entry_type="accepted_step", step="confirm",
             goal="shop", outcome="stepped", flow_id="long")
    _add(conn, "Evtm0000030", alias, "2026-01-01T08:01:00Z",
         channel="telegram", entry_type="server_result", step="submit",
         goal="shop", outcome="succeeded", flow_id="long")
    _add(conn, "Evtn0000001", "n" * 64, "2025-12-28T08:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="shop", outcome="started", flow_id="old")
    _add(conn, "Evtn0000002", "n" * 64, "2026-01-02T08:00:00Z",
         channel="telegram", entry_type="accepted_step", step="confirm",
         goal="shop", outcome="stepped", flow_id="old")
    report = funnel(conn, scope(), "shop")
    assert report.attempts == 1
    assert report.succeeded == 1
    assert report.median_steps == 31
    route = report.routes[0]
    assert route.status == "succeeded"
    assert "collapsed" in route.actions
    assert route.actions[-1] == "submit"
    assert not any(
        edge.source.endswith("|start") and edge.target.endswith("|submit")
        for edge in report.edges
    )


def test_period_end_cutoff_excludes_early_success_and_cancel_from_conversion():
    conn = memory()
    _add(conn, "Evto0000001", "o" * 64, "2026-01-01T08:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="registration", outcome="started", flow_id="early")
    _add(conn, "Evto0000002", "o" * 64, "2026-01-01T08:05:00Z",
         channel="telegram", entry_type="server_result", step="submit",
         goal="registration", outcome="succeeded", flow_id="early")
    _add(conn, "Evto0000003", "p" * 64, "2026-01-01T09:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="registration", outcome="started", flow_id="stop")
    _add(conn, "Evto0000004", "p" * 64, "2026-01-01T09:05:00Z",
         channel="telegram", entry_type="button", button="back", step="cancel",
         goal="registration", outcome="cancelled", flow_id="stop")
    report = funnel(
        conn,
        scope(period_start=date(2026, 1, 1), period_end=date(2026, 1, 1), as_of=date(2026, 1, 10)),
        "registration",
    )
    assert report.attempts == 2
    assert report.succeeded == 1
    assert report.cancelled == 1
    assert report.conversion_num is None
    assert report.conversion_den is None
    assert report.eligible_people == 0
    assert report.expired_people == 0
    assert report.nonconverted_people == 0


def test_two_thousand_same_steps_keep_full_count_and_are_not_a_loop():
    conn = memory()
    alias = "q" * 64
    start = datetime(2026, 1, 1, 5, 0, tzinfo=timezone.utc)
    for index in range(1999):
        stamp = (start + timedelta(seconds=index)).strftime("%Y-%m-%dT%H:%M:%SZ")
        _add(conn, f"Evlong{index:07d}", alias, stamp,
             channel="telegram", entry_type="button" if index == 0 else "accepted_step",
             button="start" if index == 0 else None,
             step="start" if index == 0 else "confirm",
             goal="shop", outcome="started" if index == 0 else "stepped", flow_id="bulk")
    done = (start + timedelta(seconds=1999)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _add(conn, "Evlong001999", alias, done,
         channel="telegram", entry_type="server_result", step="submit",
         goal="shop", outcome="succeeded", flow_id="bulk")
    report = funnel(conn, scope(), "shop")
    assert report.attempts == 1
    assert report.succeeded == 1
    assert report.loops == 0
    assert report.median_steps == 2000
    assert report.routes[0].actions[-1] == "submit"
    assert "collapsed" in report.routes[0].actions


def test_gap_hides_mature_conversion_and_one_person_is_counted_once():
    conn = memory()
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('bot', 'disabled', '2026-01-01T00:00:00Z', '2026-01-02T00:00:00Z', 0)"
    )
    conn.execute(
        "INSERT INTO analytics_loss (source, reason, started_at, ended_at, rows_lost) "
        "VALUES ('miniapp', 'disabled', '2026-01-01T00:00:00Z', '2026-01-02T00:00:00Z', 0)"
    )
    alias = "r" * 64
    for index in range(3):
        _add(conn, f"Evhs{index:07d}", alias, "2026-01-01T08:00:00Z",
             channel="telegram", entry_type="button", button="start", step="start",
             goal="registration", outcome="started", flow_id=f"ok{index}", ui_version="v1")
        _add(conn, f"Evhf{index:07d}", alias, "2026-01-01T08:05:00Z",
             channel="telegram", entry_type="server_result", step="submit",
             goal="registration", outcome="succeeded", flow_id=f"ok{index}", ui_version="v1")
    for index in range(2):
        _add(conn, f"Evhc{index:07d}", alias, "2026-01-01T09:00:00Z",
             channel="telegram", entry_type="button", button="start", step="start",
             goal="registration", outcome="started", flow_id=f"no{index}", ui_version="v1")
        _add(conn, f"Evhd{index:07d}", alias, "2026-01-01T09:05:00Z",
             channel="telegram", entry_type="button", button="back", step="cancel",
             goal="registration", outcome="cancelled", flow_id=f"no{index}", ui_version="v1")
    gapped = funnel(conn, scope(period_end=date(2026, 1, 10)), "registration")
    assert gapped.succeeded == 3
    assert gapped.cancelled == 2
    assert gapped.people == 1
    assert gapped.unknown == 0
    assert gapped.conversion_num is None
    assert gapped.conversion_den is None
    assert (gapped.eligible_people, gapped.converted_people, gapped.nonconverted_people) == (0, 0, 0)
    assert gapped.versions[0].conversion_den is None
    assert (
        gapped.versions[0].eligible_people,
        gapped.versions[0].converted_people,
        gapped.versions[0].nonconverted_people,
    ) == (0, 0, 0)

    clean = memory()
    for index in range(3):
        _add(clean, f"Evhs{index:07d}", alias, "2026-01-01T08:00:00Z",
             channel="telegram", entry_type="button", button="start", step="start",
             goal="registration", outcome="started", flow_id=f"ok{index}", ui_version="v1")
        _add(clean, f"Evhf{index:07d}", alias, "2026-01-01T08:05:00Z",
             channel="telegram", entry_type="server_result", step="submit",
             goal="registration", outcome="succeeded", flow_id=f"ok{index}", ui_version="v1")
    for index in range(2):
        _add(clean, f"Evhc{index:07d}", alias, "2026-01-01T09:00:00Z",
             channel="telegram", entry_type="button", button="start", step="start",
             goal="registration", outcome="started", flow_id=f"no{index}", ui_version="v1")
        _add(clean, f"Evhd{index:07d}", alias, "2026-01-01T09:05:00Z",
             channel="telegram", entry_type="button", button="back", step="cancel",
             goal="registration", outcome="cancelled", flow_id=f"no{index}", ui_version="v1")
    report = funnel(clean, scope(), "registration")
    assert report.attempts == 5
    assert report.people == 1
    assert (report.conversion_num, report.conversion_den) == (3, 5)
    assert (report.eligible_people, report.converted_people, report.nonconverted_people) == (1, 1, 0)
    cohort = report.versions[0]
    assert cohort.version == "v1"
    assert cohort.people == 1
    assert (cohort.conversion_num, cohort.conversion_den) == (3, 5)
    assert (cohort.eligible_people, cohort.converted_people, cohort.nonconverted_people) == (1, 1, 0)
