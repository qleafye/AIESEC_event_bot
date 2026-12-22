"""Контракт аналитики: поля, роли, цели, матрица источников и формулы 66-METRICS."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from services import product_analytics as pa
from tests._paths import REPO_ROOT
from tests.product_analytics_fixtures import (
    AS_OF,
    AS_OF_AT,
    CITY,
    EVENT_CODE,
    MOSCOW,
    OTHER_CITY,
    OTHER_SEASON,
    PERIOD_END,
    PERIOD_START,
    ROLE_ORGANIZER,
    ROLE_PARTICIPANT,
    SEASON,
    TEST_HMAC_KEY,
    UI_VERSION,
    continued_visit_person,
    disabled_external_sends,
    lost_open_person,
    metrics_sample,
    registration_cohort,
)

ALLOWED = frozenset({
    "role",
    "channel",
    "entry_type",
    "screen",
    "button",
    "step",
    "goal",
    "outcome",
    "ui_version",
    "method_version",
    "event_code",
    "city",
    "season",
    "occurred_at",
    "received_at",
    "event_id",
    "session_id",
    "flow_id",
    "actor_alias",
})

PARTICIPANT_GOALS = frozenset({
    "registration",
    "receipt",
    "program_open",
    "chat_join",
    "task_submit",
    "checkin",
    "shop",
    "reward",
})

ORGANIZER_GOALS = frozenset({
    "participant_search",
    "application_view",
    "application_decision",
    "payment",
    "broadcast",
    "setting_change",
    "setting_save",
    "task_create",
    "task_assign",
    "export",
})


def _base_event(**extra) -> dict:
    event = {
        "role": ROLE_PARTICIPANT,
        "channel": "telegram",
        "entry_type": "command",
        "step": "start",
        "goal": "registration",
        "outcome": "started",
        "ui_version": UI_VERSION,
        "method_version": pa.METHOD_VERSION,
        "event_code": EVENT_CODE,
        "city": CITY,
        "season": SEASON,
        "occurred_at": "2026-01-10T06:00:00Z",
        "received_at": "2026-01-10T06:00:01Z",
        "event_id": "evt-reg-start01",
        "session_id": "sess-1",
        "flow_id": "flow-1",
        "actor_alias": pa.actor_alias("telegram", "telegram-user-900001", key=TEST_HMAC_KEY),
    }
    event.update(extra)
    return event


def _report(people, **extra):
    completeness = extra.pop("completeness", pa.Completeness(
        window_start=PERIOD_START,
        window_end=PERIOD_END,
        complete=True,
        reasons=(),
        method_version=pa.METHOD_VERSION,
        loss_count=0,
        purged_before=None,
    ))
    return pa.audience_report(
        people,
        as_of=AS_OF,
        period_start=PERIOD_START,
        period_end=PERIOD_END,
        role=extra.pop("role", ROLE_PARTICIPANT),
        city=extra.pop("city", CITY),
        season=extra.pop("season", SEASON),
        completeness=completeness,
        **extra,
    )


def test_allowed_fields_are_closed_and_default_collection_is_off():
    assert pa.ALLOWED_FIELDS == ALLOWED
    assert pa.DEFAULT_ENABLED is False
    assert pa.enabled_from_env({}) is False
    assert pa.METHOD_VERSION
    assert pa.RETENTION_DAYS == 90
    assert pa.MAPPING_RETENTION_DAYS == 90


def test_contract_rejects_messages_search_url_payload_and_raw_ids():
    good = pa.validate_attributes(_base_event())
    assert good["actor_alias"] != "telegram-user-900001"
    for extra_key, extra_value in (
        ("message", "привет"),
        ("text", "поиск"),
        ("search", "иванов"),
        ("url", "https://example.test/a"),
        ("payload", "appr:1"),
        ("telegram_id", "900001"),
        ("vk_id", "42"),
        ("user_id", "7"),
        ("init_data", "query"),
        ("cookie", "yl_dash"),
    ):
        with pytest.raises(pa.ContractError):
            pa.validate_attributes(_base_event(**{extra_key: extra_value}))
    with pytest.raises(pa.ContractError):
        pa.validate_attributes(_base_event(screen="https://example.test/program"))
    with pytest.raises(pa.ContractError):
        pa.validate_attributes(_base_event(button="appr:900001"))
    with pytest.raises(pa.ContractError):
        pa.validate_attributes(_base_event(event_id="900001"))
    with pytest.raises(pa.ContractError):
        pa.validate_attributes(_base_event(actor_alias="telegram-user-900001"))
    with pytest.raises(pa.ContractError):
        pa.validate_attributes(_base_event(role="admin"))
    with pytest.raises(pa.ContractError):
        pa.validate_attributes(_base_event(role=ROLE_PARTICIPANT, goal="export"))
    with pytest.raises(pa.ContractError):
        pa.validate_attributes(_base_event(role=ROLE_ORGANIZER, goal="registration"))


def test_program_press_is_action_and_render_is_only_a_visit():
    button = next(
        point for point in pa.SOURCE_MATRIX
        if point.goal == "program_open" and point.kind == "button" and point.counts_as_action
    )
    screen = next(
        point for point in pa.SOURCE_MATRIX
        if point.goal == "program_open" and point.kind == "screen" and not point.counts_as_action
    )
    pressed = pa.validate_attributes(_base_event(
        channel=button.channel,
        entry_type="button",
        outcome="stepped",
        goal="program_open",
        screen=button.screen,
        button=button.button,
        step="program_menu",
        event_id="evt-program-btn1",
    ))
    rendered = pa.validate_attributes(_base_event(
        channel="miniapp",
        entry_type="render",
        outcome="rendered",
        goal="program_open",
        screen=screen.screen,
        step="render",
        event_id="evt-program-get1",
    ))
    opened = pa.validate_attributes(_base_event(
        channel="miniapp",
        entry_type="app_open",
        outcome="opened",
        goal="program_open",
        screen=screen.screen,
        step="open",
        event_id="evt-program-opn1",
    ))
    assert pa.is_meaningful_action(pressed)
    assert not pa.is_meaningful_action(rendered)
    assert not pa.is_meaningful_action(opened)
    assert pa.is_confirmed_open(opened)
    assert not pa.is_confirmed_open(rendered)
    assert not pa.is_confirmed_open(pressed)


def test_catalog_covers_both_roles_and_verified_sources():
    assert pa.PARTICIPANT_GOALS == PARTICIPANT_GOALS
    assert pa.ORGANIZER_GOALS == ORGANIZER_GOALS
    goals = {point.goal for point in pa.SOURCE_MATRIX}
    assert PARTICIPANT_GOALS <= goals
    assert ORGANIZER_GOALS <= goals
    kinds = {point.kind for point in pa.SOURCE_MATRIX}
    assert {"button", "screen", "result"} <= kinds
    for goal in PARTICIPANT_GOALS | ORGANIZER_GOALS:
        rows = [point for point in pa.SOURCE_MATRIX if point.goal == goal]
        assert rows, goal
        assert any(point.kind == "result" for point in rows)
    vk_receipt = [
        point for point in pa.SOURCE_MATRIX
        if point.goal == "receipt" and point.channel == "vk"
    ]
    assert vk_receipt
    assert all(point.available is False for point in vk_receipt)
    assert not list(REPO_ROOT.joinpath("handlers", "vk").glob("*pay*"))
    offer = next(point for point in pa.SOURCE_MATRIX if point.symbol == "open_miniapp_button")
    assert offer.kind == "button"
    assert offer.counts_as_action is False
    staff_scan = next(point for point in pa.SOURCE_MATRIX if point.symbol == "scan" and point.path.endswith("checkin_shop.py"))
    assert staff_scan.counts_for_subject_channel is False
    for point in pa.SOURCE_MATRIX:
        if not point.available:
            continue
        file_path = REPO_ROOT / point.path
        assert file_path.is_file(), point.path
        text = file_path.read_text(encoding="utf-8")
        assert f"def {point.symbol}(" in text, point.symbol
    for channel, profile in pa.CHANNEL_OBSERVATION.items():
        assert channel in {"telegram", "miniapp", "vk"}
        for key in ("start", "steps", "failure", "cancel", "result", "time", "limits"):
            assert profile[key].strip(), (channel, key)


def test_alias_is_stable_hmac_and_shared_only_after_confirmed_link():
    key = TEST_HMAC_KEY
    telegram = pa.actor_alias("telegram", "telegram-user-900001", key=key)
    miniapp = pa.actor_alias("miniapp", "telegram-user-900001", key=key)
    vk = pa.actor_alias("vk", "vk-user-42", key=key)
    assert telegram == miniapp
    assert vk != telegram
    assert "900001" not in telegram
    assert "vk-user-42" not in vk
    assert pa.actor_alias("telegram", "telegram-user-900001", key=key) == telegram
    assert pa.actor_alias("telegram", "telegram-user-900001", key=b"other-test-key") != telegram
    linked = pa.actor_alias(
        "vk",
        "vk-user-42",
        key=key,
        linked_telegram_id="telegram-user-900001",
        link_confirmed=True,
    )
    assert linked == telegram
    unlinked = pa.actor_alias(
        "vk",
        "vk-user-42",
        key=key,
        linked_telegram_id="telegram-user-900001",
        link_confirmed=False,
    )
    assert unlinked == vk
    with pytest.raises(pa.ContractError):
        pa.actor_alias("telegram", "telegram-user-900001", key=b"")


def test_metrics_sample_matches_the_pilot_definitions():
    sends = disabled_external_sends()
    assert sends.telegram is None and sends.sheets is None and sends.vk is None
    report = _report(metrics_sample())
    assert report.method_version == pa.METHOD_VERSION
    assert report.completeness.complete is True
    assert report.completeness.window_start == PERIOD_START
    assert report.completeness.window_end == PERIOD_END
    assert (report.window_1, report.window_7, report.window_30) == (
        (AS_OF, AS_OF),
        (date_minus(AS_OF, 6), AS_OF),
        (date_minus(AS_OF, 29), AS_OF),
    )
    assert report.base == 5
    assert report.reach == (4, 5)
    assert report.action_of_base == (3, 5)
    assert report.action_of_openers == (3, 4)
    assert report.chat_only == 1
    assert report.app_only == 2
    assert report.both == 2
    assert report.open_without_action == 1
    assert report.returns == (1, 2)
    assert report.return_immature == 1
    assert (report.active_1, report.active_7, report.active_30) == (0, 2, 3)
    assert report.repeat_opens == 1
    assert report.ui_versions == (UI_VERSION,)
    assert "vk" not in {report.chat_only, report.app_only}


def test_role_city_and_season_filters_drop_other_slices():
    people = metrics_sample() + [
        {
            "person": "org",
            "role": ROLE_ORGANIZER,
            "city": CITY,
            "season": SEASON,
            "ui_version": UI_VERSION,
            "events": [{"kind": "useful", "on": AS_OF, "visit_id": "org"}],
        },
        {
            "person": "other-city",
            "role": ROLE_PARTICIPANT,
            "city": OTHER_CITY,
            "season": SEASON,
            "ui_version": UI_VERSION,
            "events": [{"kind": "chat", "on": PERIOD_START, "visit_id": "oc"}],
        },
        {
            "person": "other-season",
            "role": ROLE_PARTICIPANT,
            "city": CITY,
            "season": OTHER_SEASON,
            "ui_version": UI_VERSION,
            "events": [{"kind": "chat", "on": PERIOD_START, "visit_id": "os"}],
        },
    ]
    assert _report(people).base == 5
    assert _report(people, role=ROLE_ORGANIZER).base == 0


def test_continued_visit_counts_in_period_but_old_open_is_not_new():
    report = _report([continued_visit_person()])
    assert report.base == 1
    assert report.reach == (1, 1)
    assert report.action_of_base == (1, 1)
    assert report.new_opens == 0
    lost = _report([lost_open_person()])
    assert lost.base == 0
    assert lost.lost_opens == 1


def test_registration_cohort_and_channel_switch_keep_one_success():
    report = pa.summarize_goals(
        registration_cohort(),
        as_of=AS_OF_AT,
        period_start=PERIOD_START,
        period_end=PERIOD_END,
        start_channel="telegram",
    )
    assert report.method_version == pa.METHOD_VERSION
    assert report.starts == 5
    assert report.successes == 2
    assert report.conversion == (2, 4)
    assert report.opened == 1
    assert report.cancelled == 1
    assert report.expired == 1
    kept = next(item for item in report.attempts if item["person"] == "B")
    assert any(step["channel"] == "miniapp" for step in kept["steps"])
    assert pa.GOAL_WINDOWS["registration"] == timedelta(days=7)
    assert pa.GOAL_WINDOWS["payment"] == timedelta(minutes=30)


def test_reverse_channel_late_result_and_two_admin_cards():
    reverse = {
        "person": "R",
        "goal": "registration",
        "flow_id": "reg-r",
        "session_id": "sr",
        "started_at": datetime(2026, 1, 1, 15, 0, tzinfo=MOSCOW),
        "steps": [
            {"at": datetime(2026, 1, 1, 15, 0, tzinfo=MOSCOW), "channel": "miniapp", "outcome": "started"},
            {"at": datetime(2026, 1, 3, 15, 0, tzinfo=MOSCOW), "channel": "telegram", "outcome": "succeeded"},
        ],
    }
    filtered = pa.summarize_goals(
        [reverse],
        as_of=AS_OF_AT,
        period_start=PERIOD_START,
        period_end=PERIOD_END,
        start_channel="miniapp",
    )
    assert filtered.successes == 1
    assert any(step["channel"] == "telegram" for step in filtered.attempts[0]["steps"])
    chat_only = pa.summarize_goals(
        [reverse],
        as_of=AS_OF_AT,
        period_start=PERIOD_START,
        period_end=PERIOD_END,
        start_channel="telegram",
    )
    assert chat_only.starts == 0
    late = {
        "person": "L",
        "goal": "registration",
        "flow_id": "reg-l",
        "session_id": "sl",
        "started_at": datetime(2026, 1, 1, 8, 0, tzinfo=MOSCOW),
        "steps": [
            {"at": datetime(2026, 1, 1, 8, 0, tzinfo=MOSCOW), "channel": "telegram", "outcome": "started"},
            {"at": datetime(2026, 1, 9, 8, 0, tzinfo=MOSCOW), "channel": "telegram", "outcome": "succeeded"},
        ],
    }
    late_report = pa.summarize_goals(
        [late],
        as_of=AS_OF_AT,
        period_start=PERIOD_START,
        period_end=PERIOD_END,
    )
    assert late_report.late == 1
    assert late_report.successes == 0
    assert late_report.conversion == (0, 1)
    cards = []
    for index in (1, 2):
        cards.append({
            "person": "manager",
            "goal": "application_decision",
            "flow_id": f"card-{index}",
            "session_id": "same-visit",
            "started_at": datetime(2026, 1, 10, 12, 0, tzinfo=MOSCOW),
            "steps": [
                {"at": datetime(2026, 1, 10, 12, 0, tzinfo=MOSCOW), "channel": "telegram", "outcome": "started"},
                {"at": datetime(2026, 1, 10, 12, index, tzinfo=MOSCOW), "channel": "telegram", "outcome": "succeeded"},
            ],
        })
    decisions = pa.summarize_goals(
        cards,
        as_of=AS_OF_AT,
        period_start=PERIOD_START,
        period_end=PERIOD_END,
    )
    assert decisions.starts == 2
    assert decisions.successes == 2
    immature = pa.summarize_goals(
        [{
            "person": "M",
            "goal": "payment",
            "flow_id": "pay-1",
            "session_id": "sp",
            "started_at": datetime(2026, 1, 10, 12, 0, tzinfo=MOSCOW),
            "steps": [
                {"at": datetime(2026, 1, 10, 12, 0, tzinfo=MOSCOW), "channel": "telegram", "outcome": "started"},
                {"at": datetime(2026, 1, 10, 12, 10, tzinfo=MOSCOW), "channel": "telegram", "outcome": "succeeded"},
            ],
        }],
        as_of=datetime(2026, 1, 10, 12, 10, tzinfo=MOSCOW),
        period_start=PERIOD_START,
        period_end=PERIOD_END,
    )
    assert immature.successes == 1
    assert immature.conversion == (0, 0)
    assert immature.opened == 0


def test_gap_is_unknown_and_not_an_expired_failure():
    report = pa.summarize_goals(
        [{
            "person": "G",
            "goal": "registration",
            "flow_id": "reg-g",
            "session_id": "sg",
            "started_at": datetime(2026, 1, 1, 9, 0, tzinfo=MOSCOW),
            "gap": True,
            "steps": [
                {"at": datetime(2026, 1, 1, 9, 0, tzinfo=MOSCOW), "channel": "telegram", "outcome": "started"},
            ],
        }],
        as_of=AS_OF_AT,
        period_start=PERIOD_START,
        period_end=PERIOD_END,
    )
    assert report.unknown == 1
    assert report.expired == 0
    assert report.conversion == (0, 0)


def date_minus(day, days: int):
    return day.fromordinal(day.toordinal() - days)
