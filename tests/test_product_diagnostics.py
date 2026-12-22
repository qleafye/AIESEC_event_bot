"""Меню, сигналы и сравнение версий. Двойное нажатие не равно сетевому повтору."""
from __future__ import annotations

from datetime import date

from dashboard.product_diagnostics import compare_versions, diagnose, version_delta
from dashboard.product_paths import funnel
from dashboard.product_scope import make_scope
from tests.test_product_scope import insert, memory


def scope(**kwargs):
    base = dict(
        viewer_cities=("spb",),
        requested_city="spb",
        role="participant",
        season="Форум'26",
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 8),
        as_of=date(2026, 1, 10),
    )
    base.update(kwargs)
    return make_scope(**base)


def _add(conn, event_id, alias, at, **kwargs):
    insert(conn, event_id=event_id, actor_alias=alias, occurred_at=at, received_at=at, **kwargs)


def test_double_tap_is_not_a_network_repeat_and_missing_button_is_not_zero():
    conn = memory()
    who = "a" * 64
    _add(conn, "Evtd0000001", who, "2026-01-01T08:00:00Z",
         channel="telegram", entry_type="button", button="shop_open", step="start",
         goal="shop", outcome="started", flow_id="fd", ui_version="ui1")
    _add(conn, "Evtd0000002", who, "2026-01-01T08:00:03Z",
         channel="telegram", entry_type="button", button="shop_open", step="start",
         goal="shop", outcome="stepped", flow_id="fd", ui_version="ui1")
    _add(conn, "Evtd0000003", who, "2026-01-01T08:00:04Z",
         channel="telegram", entry_type="request_repeat", button="shop_open",
         goal="shop", outcome="already_processed", flow_id="fd", ui_version="ui1")
    _add(conn, "Evtd0000004", who, "2026-01-01T08:00:05Z",
         channel="telegram", entry_type="message_delivery", button="shop_open",
         goal="shop", outcome="stepped", flow_id="fd")
    report = diagnose(conn, scope(), "shop")
    taps = next(item for item in report.signals if item.code == "double_tap")
    assert taps.attempts == 1
    assert taps.base == 1
    assert taps.people == 1
    seen = report.button("shop_open")
    assert seen is not None and seen.presses == 2 and seen.people == 1
    assert report.button("approve") is None
    assert "a" * 64 not in repr(report)


def test_versions_differ_by_25_points_and_missing_is_not_zero():
    left = memory()
    right = memory()
    for index, outcome in enumerate(("succeeded", "cancelled"), start=1):
        who = f"{index:064x}"
        _add(left, f"Evtl{index:07d}", who, "2026-01-01T08:00:00Z",
             channel="telegram", entry_type="button", button="start", step="start",
             goal="registration", outcome="started", flow_id=f"l{index}", ui_version="ui1")
        if outcome == "succeeded":
            _add(left, f"Evtls{index:06d}", who, "2026-01-01T08:05:00Z",
                 channel="telegram", entry_type="server_result", step="submit",
                 goal="registration", outcome="succeeded", flow_id=f"l{index}", ui_version="ui1")
        else:
            _add(left, f"Evtlc{index:06d}", who, "2026-01-01T08:05:00Z",
                 channel="telegram", entry_type="button", button="back", step="cancel",
                 goal="registration", outcome="cancelled", flow_id=f"l{index}", ui_version="ui1")
    for index in range(4):
        who = f"{index + 10:064x}"
        done = index < 3
        _add(right, f"Evtr{index:07d}", who, "2026-01-03T08:00:00Z",
             channel="telegram", entry_type="button", button="start", step="start",
             goal="registration", outcome="started", flow_id=f"r{index}", ui_version="ui2")
        _add(
            right, f"Evtrs{index:06d}", who, "2026-01-03T08:02:00Z",
            channel="telegram",
            entry_type="server_result" if done else "button",
            button=None if done else "back",
            step="submit" if done else "cancel",
            goal="registration",
            outcome="succeeded" if done else "cancelled",
            flow_id=f"r{index}",
            ui_version="ui2",
        )
    one = funnel(left, scope(), "registration", start_channel="telegram")
    two = funnel(
        right,
        scope(period_start=date(2026, 1, 3), period_end=date(2026, 1, 10), as_of=date(2026, 1, 10)),
        "registration",
        start_channel="telegram",
    )
    assert (one.conversion_num, one.conversion_den) == (1, 2)
    assert (two.conversion_num, two.conversion_den) == (3, 4)
    delta = version_delta(one, two)
    assert delta.compatible is True
    assert delta.points == 25
    assert delta.left_people == 2 and delta.right_people == 4
    assert delta.seconds == 120 - 300
    empty = funnel(memory(), scope(), "registration", start_channel="telegram")
    absent = version_delta(one, empty)
    assert absent.compatible is False
    assert absent.reason == "missing"
    assert absent.points is None
    longer = funnel(left, scope(period_end=date(2026, 1, 3)), "registration", start_channel="telegram")
    hidden = version_delta(one, longer)
    assert hidden.compatible is False
    assert hidden.points is None


def test_parallel_cards_are_not_a_loop():
    conn = memory()
    who = "b" * 64
    for card, minute in (("card-1", "01"), ("card-2", "02")):
        _add(conn, f"Evt{card}", who, f"2026-01-01T08:00:{minute}Z",
             role_code="organizer", channel="telegram", entry_type="button",
             button="application_card", step="start", goal="application_decision",
             outcome="started", flow_id=card, session_id="same")
        _add(conn, f"Evtd{card}", who, f"2026-01-01T08:01:{minute}Z",
             role_code="organizer", channel="telegram", entry_type="server_result",
             step="decision", goal="application_decision", outcome="succeeded",
             flow_id=card, session_id="same")
    report = diagnose(conn, scope(role="organizer"), "application_decision")
    assert report.parallel_cards == 2
    assert report.parallel_people == 1
    assert report.attempts == 2
    loop = next(item for item in report.signals if item.code == "loop")
    assert loop.attempts == 0
    assert loop.people == 0


def test_period_presses_exposures_and_distinct_people_from_event_rows():
    conn = memory()
    who = "c" * 64
    other = "d" * 64
    _add(conn, "Evtl0000001", who, "2025-12-20T08:00:00Z",
         channel="telegram", entry_type="button", button="shop_open", step="start",
         goal="shop", outcome="started", flow_id="old", ui_version="ui1", screen="menu")
    _add(conn, "Evtp0000001", who, "2026-01-01T08:00:00Z",
         channel="telegram", entry_type="accepted_step", button="shop_open", step="start",
         goal="shop", outcome="stepped", flow_id="fd", ui_version="ui1", screen="menu")
    _add(conn, "Evtp0000002", who, "2026-01-01T08:00:00Z",
         channel="telegram", entry_type="button", button="shop_open", step="start",
         goal="shop", outcome="started", flow_id="fd", ui_version="ui1", screen="menu")
    _add(conn, "Evtp0000003", who, "2026-01-01T08:00:00Z",
         channel="telegram", entry_type="button", button="shop_open", step="start",
         goal="shop", outcome="stepped", flow_id="fd", ui_version="ui1", screen="menu")
    _add(conn, "Evtp0000004", who, "2026-01-01T08:00:04Z",
         channel="telegram", entry_type="request_repeat", button="shop_open",
         goal="shop", outcome="already_processed", flow_id="fd", ui_version="ui1", screen="menu")
    _add(conn, "Evtshow0001", who, "2026-01-01T07:59:00Z",
         channel="telegram", entry_type="button_shown", button="shop_open",
         goal=None, outcome="rendered", ui_version="ui1", screen="menu")
    _add(conn, "Evtshow0002", other, "2026-01-01T07:59:30Z",
         channel="telegram", entry_type="button_shown", button="approve",
         goal=None, outcome="rendered", ui_version="ui1", screen="menu")
    _add(conn, "Evtmax00001", who, "2026-01-01T08:10:00Z",
         channel="max", entry_type="button", button="shop_open", step="start",
         goal="shop", outcome="started", flow_id="mx", ui_version="ui1", screen="menu")
    _add(conn, "Evtf1000001", who, "2026-01-01T09:00:00Z",
         channel="telegram", entry_type="button", button="shop_take", step="fail",
         goal="shop", outcome="failed", flow_id="fail-1", ui_version="ui1", screen="menu")
    _add(conn, "Evtf2000001", who, "2026-01-01T09:05:00Z",
         channel="telegram", entry_type="button", button="shop_take", step="fail",
         goal="shop", outcome="failed", flow_id="fail-2", ui_version="ui1", screen="menu")
    _add(conn, "Evtexp00001", who, "2026-01-01T10:00:00Z",
         channel="telegram", entry_type="button", button="shop_open", step="start",
         goal="shop", outcome="started", flow_id="exp-1", ui_version="ui1", screen="menu")
    _add(conn, "Evtexp00002", who, "2026-01-01T10:05:00Z",
         channel="telegram", entry_type="button", button="shop_open", step="start",
         goal="shop", outcome="started", flow_id="exp-2", ui_version="ui1", screen="menu")
    _add(conn, "Evtp0000005", who, "2026-01-01T08:20:00Z",
         channel="telegram", entry_type="server_result", step="submit",
         goal="shop", outcome="succeeded", flow_id="fd", ui_version="ui1", screen="menu")
    report = diagnose(conn, scope(), "shop", channel="telegram")
    seen = report.button("shop_open")
    assert seen is not None and seen.presses == 4 and seen.people == 1
    assert report.button("approve") is not None and report.button("approve").presses == 0
    shown = report.exposure("shop_open", screen="menu", channel="telegram", version="ui1")
    assert shown is not None and shown.shown == 1 and shown.people == 1
    empty_press = report.exposure("shop_take", screen="menu", channel="telegram", version="ui1")
    assert empty_press is not None and empty_press.shown == 0 and empty_press.people == 0
    taps = next(item for item in report.signals if item.code == "double_tap")
    assert taps.attempts == 1 and taps.people == 1
    failed = next(item for item in report.signals if item.code == "error")
    assert failed.attempts == 2 and failed.people == 1
    expired = next(item for item in report.signals if item.code == "expiry")
    assert expired.attempts == 2 and expired.people == 1
    assert report.channel == "telegram"
    assert "c" * 64 not in repr(report)
    assert "d" * 64 not in repr(report)


def test_parallel_cards_same_second_are_not_a_double_tap():
    conn = memory()
    who = "e" * 64
    for card in ("card-a", "card-b"):
        _add(conn, f"Evt{card}", who, "2026-01-01T08:00:00Z",
             role_code="organizer", channel="telegram", entry_type="button",
             button="application_card", step="start", goal="application_decision",
             outcome="started", flow_id=card, ui_version="ui1")
    report = diagnose(conn, scope(role="organizer"), "application_decision")
    taps = next(item for item in report.signals if item.code == "double_tap")
    assert taps.attempts == 0 and taps.people == 0
    assert report.parallel_cards == 2 and report.parallel_people == 1


def test_compare_versions_slices_one_channel_and_rejects_bad_pairs():
    conn = memory()
    for index, outcome in enumerate(("succeeded", "cancelled"), start=1):
        who = f"{index:064x}"
        _add(conn, f"Evtl{index:07d}", who, "2026-01-01T08:00:00Z",
             channel="telegram", entry_type="button", button="start", step="start",
             goal="registration", outcome="started", flow_id=f"l{index}", ui_version="ui1")
        _add(
            conn, f"Evtls{index:06d}", who, "2026-01-01T08:05:00Z",
            channel="telegram",
            entry_type="server_result" if outcome == "succeeded" else "button",
            button=None if outcome == "succeeded" else "back",
            step="submit" if outcome == "succeeded" else "cancel",
            goal="registration", outcome=outcome, flow_id=f"l{index}", ui_version="ui1",
        )
    for index in range(4):
        who = f"{index + 10:064x}"
        done = index < 3
        _add(conn, f"Evtr{index:07d}", who, "2026-01-01T09:00:00Z",
             channel="telegram", entry_type="button", button="start", step="start",
             goal="registration", outcome="started", flow_id=f"r{index}", ui_version="ui2")
        _add(
            conn, f"Evtrs{index:06d}", who, "2026-01-01T09:02:00Z",
            channel="telegram",
            entry_type="server_result" if done else "button",
            button=None if done else "back",
            step="submit" if done else "cancel",
            goal="registration",
            outcome="succeeded" if done else "cancelled",
            flow_id=f"r{index}", ui_version="ui2",
        )
    _add(conn, "Evtmaxver01", f"{80:064x}", "2026-01-01T09:00:00Z",
         channel="max", entry_type="button", button="start", step="start",
         goal="registration", outcome="started", flow_id="mx", ui_version="ui9")
    report = funnel(conn, scope(), "registration", start_channel="telegram")
    delta = compare_versions(report, "ui1", "ui2")
    assert delta.compatible is True
    assert delta.points == 25
    assert delta.left_people == 2 and delta.right_people == 4
    assert delta.left_den == 2 and delta.right_den == 4
    mixed = version_delta(report, report, left_channel="telegram", right_channel="telegram")
    assert mixed.compatible is False and mixed.reason == "mixed" and mixed.points is None
    crossed = version_delta(report, report, left_channel="telegram", right_channel="max")
    assert crossed.reason == "channel" and crossed.points is None
    assert compare_versions(report, "unknown", "ui2").reason == "unknown"
    assert compare_versions(report, "mixed", "ui2").reason == "mixed"
    assert compare_versions(report, "ui1", "ui9").reason == "missing"
    open_conn = memory()
    _add(open_conn, "Evtopn00001", f"{3:064x}", "2026-01-02T08:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="registration", outcome="started", flow_id="open", ui_version="ui1")
    hanging = funnel(
        open_conn,
        scope(period_end=date(2026, 1, 2), as_of=date(2026, 1, 2)),
        "registration",
        start_channel="telegram",
    )
    assert hanging.conversion_den is None
    assert compare_versions(hanging, "ui1", "ui1").reason == "incomplete"
    assert version_delta(hanging, hanging, left_channel="telegram", right_channel="telegram").reason == "incomplete"
    unscoped = funnel(conn, scope(), "registration")
    assert compare_versions(unscoped, "ui1", "ui2").reason == "channel"


def test_two_day_window_has_no_registration_denominator():
    """Два дня не закрывают окно регистрации в 7 суток: нет знаменателя и нет сравнения."""
    conn = memory()
    who = f"{7:064x}"
    _add(conn, "Evtwod00001", who, "2026-01-01T08:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="registration", outcome="started", flow_id="short", ui_version="ui1")
    _add(conn, "Evtwod00002", who, "2026-01-01T08:05:00Z",
         channel="telegram", entry_type="server_result", step="submit",
         goal="registration", outcome="succeeded", flow_id="short", ui_version="ui1")
    short = scope(period_start=date(2026, 1, 1), period_end=date(2026, 1, 2), as_of=date(2026, 1, 2))
    report = funnel(conn, short, "registration", start_channel="telegram")
    assert report.attempts == 1
    assert report.succeeded == 1
    assert report.open == 0
    assert report.conversion_num is None
    assert report.conversion_den is None
    delta = compare_versions(report, "ui1", "ui1")
    assert delta.compatible is False
    assert delta.reason == "incomplete"
    assert delta.points is None
    assert delta.left_den is None and delta.right_den is None
    same = version_delta(report, report)
    assert same.compatible is False and same.points is None and same.reason == "incomplete"
