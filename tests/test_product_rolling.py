"""Скользящие 7 суток: прогрев не снимает день, который в окно не входил."""
from __future__ import annotations

from datetime import date

from dashboard.product_audience import _activity, _span

D = date(2026, 1, 1)
START = date(2026, 1, 10)
END = date(2026, 1, 10)


def test_distant_day_inside_thirty_does_not_crash_or_count_in_week():
    # Единственный полезный день 1 января, окно — один день 10 января.
    # 1 января старше прогрева (с 4 января) и моложе 30 суток.
    useful = {1: [(D, 1, 1)]}
    daily, sliding, by_day = _activity(useful, START, END)
    assert daily[START] == 0
    assert sliding[START] == 0
    assert _span(by_day, date(2026, 1, 1), START) == 1


def test_returning_user_keeps_later_day_when_old_day_would_expire():
    # Тот же человек 1 января (вне окна) и 8 января (внутри [4, 10]).
    # Списание 1 января по факту присутствия в counts обнулило бы его.
    useful = {1: [(D, 1, 1), (date(2026, 1, 8), 2, 2)]}
    daily, sliding, _by_day = _activity(useful, START, END)
    assert daily[START] == 0
    assert sliding[START] == 1


def test_short_range_expires_only_after_warmup_day_was_added():
    # 4 января — первый день прогрева для старта 10 января.
    # 10-го человек ещё в семёрке, 11-го этот день уже вышел.
    useful = {7: [(date(2026, 1, 4), 1, 1)]}
    daily, sliding, _by_day = _activity(useful, START, date(2026, 1, 11))
    assert (daily[START], sliding[START]) == (0, 1)
    assert (daily[date(2026, 1, 11)], sliding[date(2026, 1, 11)]) == (0, 0)


def test_activity_on_start_and_end_of_short_range():
    start = START
    end = date(2026, 1, 12)
    useful = {3: [(start, 1, 1), (end, 2, 2)]}
    daily, sliding, _by_day = _activity(useful, start, end)
    assert daily[start] == 1 and sliding[start] == 1
    assert daily[date(2026, 1, 11)] == 0 and sliding[date(2026, 1, 11)] == 1
    assert daily[end] == 1 and sliding[end] == 1


def test_two_days_in_window_drop_one_at_a_time():
    # 4 и 5 января. 11-го выпадает только 4-е, человек остаётся из-за 5-го.
    useful = {4: [(date(2026, 1, 4), 1, 1), (date(2026, 1, 5), 2, 2)]}
    _daily, sliding, _by_day = _activity(useful, START, date(2026, 1, 12))
    assert sliding[START] == 1
    assert sliding[date(2026, 1, 11)] == 1
    assert sliding[date(2026, 1, 12)] == 0


def test_same_day_as_start_and_end_counts_once():
    day = START
    daily, sliding, _by_day = _activity({9: [(day, 1, 1), (day, 2, 2)]}, day, day)
    assert daily[day] == 1
    assert sliding[day] == 1
