"""msk_day rejects stamps that are not fixed ASCII YYYY-MM-DDTHH:MM:SSZ."""
from datetime import date

from dashboard.product_scope import msk_day


def test_signed_or_spaced_clock_fields_are_none():
    assert msk_day("2026-01-02T-1:00:00Z") is None
    assert msk_day("2026-01-02T12:+1:00Z") is None
    assert msk_day("2026-01-02T12:00: 0Z") is None


def test_moscow_shift_past_year_limit_is_none():
    assert msk_day("9999-12-31T23:59:59Z") is None
    assert msk_day("9999-12-31T21:00:00Z") is None


def test_fixed_utc_stamp_still_lands_on_moscow_date():
    assert msk_day("2026-01-02T20:59:59Z") == date(2026, 1, 2)
    assert msk_day("2026-01-02T21:00:00Z") == date(2026, 1, 3)
    assert msk_day("2014-10-25T21:59:59Z") == date(2014, 10, 26)
